#!/usr/bin/python3
"""Anthropic: the subscription Claude Code is signed in with.

Configured: Claude Code has a sign-in (~/.claude/.credentials.json). Its
plan is in Claude Code's own files too: the tier in its profile
(~/.claude.json, kept up to date with the account), else the one the
sign-in was made with, and the subscription there.

Subscribed: Anthropic's OAuth usage endpoint, asked with that sign-in's
token, gives the windows: a 5-hour session (when one is open), the week,
and a week of its own for some models; each with the percent used and
when it starts again; and the usage paid beyond the plan, when the
account has turned it on: the percent of its monthly cap, and the amounts
(what is spent and the cap, in words and as numbers: a cap the account
moves is no spend), a window of a month that this collector takes to turn
on the first day at 00:00 UTC (CREDITS_MONTH).
The token is Claude Code's to renew: when it has lapsed the last limits
known stand until Claude Code runs again.
"""

import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

# no __pycache__ beside the scripts
sys.dont_write_bytecode = True

from usage_lib import Answer, Credential, Failed, Limit, fetch, main, moment, number, percent, read_json, seconds_between

ID = "anthropic"
NAME = "Anthropic"
TTL = 60
ENDPOINT = "https://api.anthropic.com/api/oauth/usage"
# the zone whose calendar month the usage credits are counted in: they
# start again on its first day at 00:00. An assumption, not Anthropic's
# word: its page says a cap "each month" and "month-to-date" costs, and its
# answer carries no date for them
CREDITS_MONTH = timezone.utc
# how long a window of each kind is (seconds)
LENGTHS = {"session": 5 * 3600, "weekly": 7 * 86400}


def profile(home):
    """Claude Code's own account of who is signed in: a legacy file inside
    its home, else ~/.claude.json."""
    legacy = home / ".config.json"
    path = legacy if legacy.exists() else Path.home() / ".claude.json"
    account = (read_json(path) or {}).get("oauthAccount")
    return account if isinstance(account, dict) else {}


def plan_label(tier, subscription):
    """The subscription, and the tier's multiplier as its qualifier: the
    tier names a ceiling, not a plan (a Team seat on `max_5x` is Team 5x)."""
    plan = subscription.capitalize()
    times = re.search(r"max_(\d+x)", tier, re.IGNORECASE)
    return f"{plan or 'Max'} {times.group(1)}" if times else plan


def credential():
    home = Path.home() / ".claude"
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


def month_of(now):
    """The month of the credits `now` is in: when it began and when the
    next begins, as ISO times."""
    first = now.astimezone(CREDITS_MONTH).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    following = (first + timedelta(days=32)).replace(day=1)
    return first.isoformat(), following.isoformat()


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


# the sign of a currency the service names, written before the amount; any
# other is written after it, by its code
CURRENCIES = {"USD": "$", "EUR": "€", "GBP": "£"}


def money(minor, places, currency):
    """An amount given in the currency's least unit, in words: "$108.32";
    whole when it is whole ("$799")."""
    amount = minor / 10**places
    text = f"{amount:,.0f}" if amount == int(amount) else f"{amount:,.{places}f}"
    sign = CURRENCIES.get(currency)
    return f"{sign}{text}" if sign else f"{text} {currency}".strip()


def places_of(extra):
    """How many of the currency's least units make one."""
    places = number(extra.get("decimal_places"))
    return int(places) if places is not None and 0 <= places <= 4 else 2


def spent(extra):
    """What is spent of the usage paid beyond the plan, and of how much,
    in words ("$108.32 of $799"); "" when the service does not say."""
    used, cap, places = number(extra.get("used_credits")), number(extra.get("monthly_limit")), places_of(extra)
    if used is None:
        return ""
    currency = str(extra.get("currency") or "").strip().upper()[:8]
    of = f" of {money(cap, places, currency)}" if cap else ""
    return money(used, places, currency) + of


def amounts(extra):
    """What is spent and the monthly cap, as numbers in the currency
    (108.32, 799.0); (None, None) when the service does not give both."""
    used, cap, unit = number(extra.get("used_credits")), number(extra.get("monthly_limit")), 10 ** places_of(extra)
    return (used / unit, cap / unit) if used is not None and cap else (None, None)


def limits_of(payload, now=None):
    """The session and the week from their own windows (`five_hour`,
    `seven_day`, what Claude Code's /usage shows), and each model's own
    from the `limits` array, the only place they are; the credits' month
    the one `now` is in."""
    out = []

    def add(label, used, resets_at, length, words="", amount=None, cap=None):
        used = percent(used)
        if used is not None and not any(l.label == label for l in out):
            out.append(Limit(label, used, moment(resets_at), words, length=length, amount=amount, cap=cap))

    def precise(of, key):
        """The unrounded value beside the rounded one, when it is there
        (`utilization_precise`, `percent_precise`): 99.7 is not 100."""
        value = of.get(f"{key}_precise")
        return value if number(value) is not None else of.get(key)

    entries = [e for e in payload.get("limits") or [] if isinstance(e, dict)] if isinstance(payload.get("limits"), list) else []

    def unscoped(which):
        return next((e for e in entries if not isinstance(e.get("scope"), dict) and window(str(e.get("kind") or e.get("group") or "")) == which), None)

    for key, which, label in (("five_hour", "session", "Session (5h)"), ("seven_day", "weekly", "Weekly")):
        bucket = payload.get(key)
        if isinstance(bucket, dict):
            add(label, precise(bucket, "utilization"), bucket.get("resets_at"), LENGTHS[which])
        elif unscoped(which):
            add(label, precise(unscoped(which), "percent"), unscoped(which).get("resets_at"), LENGTHS[which])
    for entry in entries:
        scope = entry.get("scope") if isinstance(entry.get("scope"), dict) else {}
        model = scope.get("model") if isinstance(scope.get("model"), dict) else {}
        name = str(model.get("display_name") or model.get("id") or "").strip()
        which = window(str(entry.get("kind") or ""))
        if name:
            add(f"{name} {which}".strip(), precise(entry, "percent"), entry.get("resets_at"), LENGTHS.get(which, 0))
    # the windows a model had before the array: null on an account that has it
    for key, name in (("seven_day_opus", "Opus weekly"), ("seven_day_sonnet", "Sonnet weekly")):
        bucket = payload.get(key)
        if isinstance(bucket, dict):
            add(name, precise(bucket, "utilization"), bucket.get("resets_at"), LENGTHS["weekly"])
    # usage paid beyond the plan, when the account has turned it on: a
    # month's
    extra = payload.get("extra_usage")
    if isinstance(extra, dict) and extra.get("is_enabled"):
        began, ends = month_of(now or datetime.now(timezone.utc))
        add("Extra usage", extra.get("utilization"), ends, seconds_between(began, ends), spent(extra), *amounts(extra))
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
