#!/usr/bin/python3
"""Anthropic: the subscription Claude Code is signed in with.

Configured: Claude Code has a sign-in (~/.claude/.credentials.json). Its
plan is in Claude Code's own files too: the tier in its profile
(~/.claude.json, kept up to date with the account), else the one the
sign-in was made with, and the subscription there.

Subscribed: Anthropic's OAuth usage endpoint, asked with that sign-in's
token, gives the windows: a 5-hour session (when one is open), the week,
and a week of its own for some models; each with the percent used and
when it starts again. The token is Claude Code's to renew: when it has
lapsed the last limits known stand until Claude Code runs again.
"""

import os
import re
import sys
import time
from pathlib import Path

# no __pycache__ beside the scripts
sys.dont_write_bytecode = True

from usage_lib import Answer, Credential, Failed, Limit, fetch, main, moment, number, percent, read_json

ID = "anthropic"
NAME = "Anthropic"
TTL = 60
ENDPOINT = "https://api.anthropic.com/api/oauth/usage"


def profile(home):
    """Claude Code's own account of who is signed in: a legacy file inside
    its home, else ~/.claude.json for the default home and one inside it
    for a home it was pointed at."""
    legacy = home / ".config.json"
    if legacy.exists():
        path = legacy
    elif os.environ.get("CLAUDE_CONFIG_DIR"):
        path = home / ".claude.json"
    else:
        path = Path.home() / ".claude.json"
    account = (read_json(path) or {}).get("oauthAccount")
    return account if isinstance(account, dict) else {}


def plan_label(tier, subscription):
    """The subscription, and the tier's multiplier as its qualifier: the
    tier names a ceiling, not a plan (a Team seat on `max_5x` is Team 5x)."""
    plan = subscription.capitalize()
    times = re.search(r"max_(\d+x)", tier, re.IGNORECASE)
    return f"{plan or 'Max'} {times.group(1)}" if times else plan


def credential():
    home = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude").expanduser()
    oauth = (read_json(home / ".credentials.json") or {}).get("claudeAiOauth")
    oauth = oauth if isinstance(oauth, dict) else {}
    token = str(oauth.get("accessToken") or "")
    if not token:
        return Credential(missing="not signed in: run claude")
    account = profile(home)
    # the profile's tier first: an upgrade does not restamp the sign-in's
    tier = next((str(account.get(k)) for k in ("userRateLimitTier", "organizationRateLimitTier") if account.get(k)), "")
    if not re.search(r"max_\d+x", tier, re.IGNORECASE):
        tier = str(oauth.get("rateLimitTier") or "")
    # a lapsed token is routine: it lives some hours, and Claude Code mints
    # the next from its renewal when it runs. Only a lapsed renewal is a
    # sign-in to redo; neither is done from here
    now_ms, paused = time.time() * 1000, ""
    if 0 < (number(oauth.get("expiresAt")) or 0) <= now_ms:
        renews = (number(oauth.get("refreshTokenExpiresAt")) or 0) > now_ms
        paused = "paused: claude renews its token when it runs" if renews else "sign-in expired: run claude to sign in again"
    return Credential(
        found=True,
        source="Claude Code's sign-in",
        token=token,
        who=str(account.get("accountUuid") or ""),
        paused=paused,
        plan=plan_label(tier, str(oauth.get("subscriptionType") or "")),
    )


def window(kind):
    """What a limit's kind says of its window."""
    kind = kind.lower()
    if "month" in kind:
        return "monthly"
    if "week" in kind or "day" in kind:
        return "weekly"
    if "hour" in kind or "session" in kind:
        return "session"
    return ""


def limits_of(payload):
    """The session and the week from their own windows (`five_hour`,
    `seven_day`, what Claude Code's /usage shows), and each model's own
    from the `limits` array, the only place they are."""
    out = []

    def add(label, used, resets_at):
        used = percent(used)
        if used is not None and not any(l.label == label for l in out):
            out.append(Limit(label, used, moment(resets_at)))

    entries = [e for e in payload.get("limits") or [] if isinstance(e, dict)] if isinstance(payload.get("limits"), list) else []

    def unscoped(which):
        return next((e for e in entries if not isinstance(e.get("scope"), dict) and window(str(e.get("kind") or e.get("group") or "")) == which), None)

    for key, which, label in (("five_hour", "session", "Session (5h)"), ("seven_day", "weekly", "Weekly")):
        bucket = payload.get(key)
        if isinstance(bucket, dict):
            add(label, bucket.get("utilization"), bucket.get("resets_at"))
        elif unscoped(which):
            add(label, unscoped(which).get("percent"), unscoped(which).get("resets_at"))
    for entry in entries:
        scope = entry.get("scope") if isinstance(entry.get("scope"), dict) else {}
        model = scope.get("model") if isinstance(scope.get("model"), dict) else {}
        name = str(model.get("display_name") or model.get("id") or "").strip()
        if name:
            add(f"{name} {window(str(entry.get('kind') or ''))}".strip(), entry.get("percent"), entry.get("resets_at"))
    # the windows a model had before the array: null on an account that has it
    for key, name in (("seven_day_opus", "Opus weekly"), ("seven_day_sonnet", "Sonnet weekly")):
        bucket = payload.get(key)
        if isinstance(bucket, dict):
            add(name, bucket.get("utilization"), bucket.get("resets_at"))
    # usage paid beyond the plan, when the account has turned it on
    extra = payload.get("extra_usage")
    if isinstance(extra, dict) and extra.get("is_enabled"):
        add("Extra usage", extra.get("utilization"), "")
    return out


def ask(credential):
    try:
        payload = fetch(ENDPOINT, credential.token, {"anthropic-beta": "oauth-2025-04-20"})
    except Failed as why:
        if why.kind == "refused":
            raise Failed("sign-in refused: run claude to sign in again", "refused") from None
        raise
    limits = limits_of(payload if isinstance(payload, dict) else {})
    if not limits:
        raise Failed("no limits in the answer")
    return Answer(limits)


if __name__ == "__main__":
    main(sys.modules[__name__])
