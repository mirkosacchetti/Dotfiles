#!/usr/bin/python3
"""Anthropic: the subscription Claude Code is signed in with.

Configured: Claude Code's own sign-in (~/.claude/.credentials.json) while
it can be renewed, else the long-lived token lintel's seats run with
(~/.local/share/lintel/claude-token.env, from `claude setup-token`). The
plan is in Claude Code's files: the tier in its profile (~/.claude.json,
kept up to date with the account), else the one the sign-in was made with,
and the subscription there.

Subscribed: with the sign-in, Anthropic's OAuth usage endpoint gives the
windows: a 5-hour session (when one is open), the week, and a week of its
own for some models (Fable's); each with the percent used and when it
starts again; and the usage paid beyond the plan, when the account has
turned it on: the percent of its monthly cap, and the amounts (what is
spent and the cap, in words and as numbers: a cap the account moves is no
spend), a window of a month that this collector takes to turn on the first
day at 00:00 UTC (CREDITS_MONTH). The sign-in's token lives some hours and
Claude Code renews it only when it runs: when it has lapsed, the collector
runs a request of a few tokens on Haiku through `claude -p` on the
sign-in first. With the seats' token the same request's rate_limit_event
gives the windows open now and what is used of each (no model's own week,
no credits).
"""

import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

# no __pycache__ beside the scripts
sys.dont_write_bytecode = True

from usage_lib import Answer, Credential, Failed, Limit, cache_dir, fetch, main, moment, number, percent, read_json, seconds_between

ID = "anthropic"
NAME = "Anthropic"
ENDPOINT = "https://api.anthropic.com/api/oauth/usage"
# renews the sign-in; and the usage endpoint answers the seats' long-lived
# token only `429`: its windows come with any answer, as Claude Code's
# rate_limit_event
PROBE = ["claude", "-p", "Reply with OK.", "--model", "claude-haiku-5-5", "--output-format", "stream-json",
         "--verbose", "--no-session-persistence", "--tools", ""]
WINDOW_LABELS = {"five_hour": "Session (5h)", "seven_day": "Weekly"}
# the zone whose calendar month the usage credits are counted in: they
# start again on its first day at 00:00. An assumption, not Anthropic's
# word: its page says a cap "each month" and "month-to-date" costs, and its
# answer carries no date for them
CREDITS_MONTH = timezone.utc
# how long a window of each kind is (seconds)
LENGTHS = {"session": 5 * 3600, "weekly": 7 * 86400}
# lintel.service's EnvironmentFile; kept outside the public Dotfiles
SEATS_TOKEN = Path.home() / ".local/share/lintel/claude-token.env"
SEATS_SOURCE = "lintel's seats' token"
SIGN_IN_SOURCE = "Claude Code's sign-in"
# renewed this long before it lapses, so that no ask meets a lapsed token
RENEW_AHEAD_MS = 5 * 60 * 1000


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


def seats_token():
    """The long-lived token lintel's service gives its Claude Code seats."""
    try:
        lines = SEATS_TOKEN.read_text(encoding="utf-8").splitlines()
    except OSError:
        return ""
    for line in lines:
        key, _, value = line.partition("=")
        if key.strip() == "CLAUDE_CODE_OAUTH_TOKEN":
            return value.strip().strip("'\"")
    return ""


def sign_in():
    oauth = (read_json(Path.home() / ".claude/.credentials.json") or {}).get("claudeAiOauth")
    return oauth if isinstance(oauth, dict) else {}


def lapsed(oauth, ahead_ms=0):
    return 0 < (number(oauth.get("expiresAt")) or 0) <= time.time() * 1000 + ahead_ms


def renewable(oauth):
    return bool(oauth.get("refreshToken")) and (number(oauth.get("refreshTokenExpiresAt")) or 0) > time.time() * 1000


def credential():
    home = Path.home() / ".claude"
    oauth = sign_in()
    seats, token = seats_token(), str(oauth.get("accessToken") or "")
    if not seats and not token:
        return Credential(missing="not signed in: run claude")
    account = profile(home)
    # the profile's tier first: an upgrade does not restamp the sign-in's
    tier = next((str(account.get(k)) for k in ("userRateLimitTier", "organizationRateLimitTier") if account.get(k)), "")
    if not re.search(r"max_\d+x", tier, re.IGNORECASE):
        tier = str(oauth.get("rateLimitTier") or "")
    plan = plan_label(tier, str(oauth.get("subscriptionType") or ""))
    who = str(account.get("accountUuid") or "")
    # the sign-in first: only the endpoint gives a model's own week and the credits
    if token and (renewable(oauth) or not lapsed(oauth)):
        return Credential(found=True, source=SIGN_IN_SOURCE, token=token, who=who, plan=plan)
    if seats:
        return Credential(found=True, source=SEATS_SOURCE, token=seats, who=who, plan=plan)
    return Credential(found=True, source=SIGN_IN_SOURCE, token=token, who=who, plan=plan,
                      paused="sign-in expired: run claude to sign in again")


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


def money_entry(entry, default_currency="USD", default_places=2):
    if not isinstance(entry, dict):
        return None
    nested_found = None
    for nested in ("credits", "money"):
        if isinstance(entry.get(nested), dict):
            parsed = money_entry(entry[nested], default_currency, default_places)
            if parsed is not None:
                if parsed[0] > 0:
                    return parsed
                nested_found = nested_found or parsed
    if nested_found is not None:
        return nested_found
    currency = str(entry.get("currency") or default_currency).strip().upper()[:8]
    exp = number(entry.get("exponent") if entry.get("exponent") is not None else entry.get("decimal_places"))
    places = int(abs(exp)) if exp is not None and 0 <= abs(exp) <= 4 else default_places
    minor = number(entry.get("amount_minor"))
    if minor is not None:
        return minor, places, currency
    major = number(entry.get("amount"))
    if major is not None:
        return major * (10**places), places, currency
    return None


def credit_balance(payload):
    extra = payload.get("extra_usage") if isinstance(payload.get("extra_usage"), dict) else {}
    spend = payload.get("spend") if isinstance(payload.get("spend"), dict) else {}
    used_meta = money_entry(spend.get("used")) or money_entry(spend.get("limit"))
    default_currency = str(extra.get("currency") or (used_meta[2] if used_meta else "USD")).strip().upper()[:8]
    default_places = places_of(extra) if extra.get("decimal_places") is not None else (used_meta[1] if used_meta else 2)
    for candidate in (spend.get("balance"), extra.get("balance"), payload.get("promo_credits")):
        parsed = money_entry(candidate, default_currency, default_places)
        if parsed is not None:
            return parsed
    for key in ("balance", "remaining_credits"):
        minor = number(extra.get(key))
        if minor is not None:
            return minor, default_places, default_currency
    return None


def remaining_of(extra, payload):
    balance = credit_balance(payload)
    if balance is not None:
        minor, places, currency = balance
        return f"{money(max(0.0, minor), places, currency)} left"
    if not isinstance(extra, dict):
        return ""
    if extra.get("disabled_reason") == "out_of_credits" or str(extra.get("credits_can_pay") or "").lower() == "no":
        return ""
    used, cap, places = number(extra.get("used_credits")), number(extra.get("monthly_limit")), places_of(extra)
    if used is None or not cap or cap <= 0:
        return ""
    currency = str(extra.get("currency") or "USD").strip().upper()[:8]
    return f"{money(max(0.0, cap - used), places, currency)} left"


def credits_summary(payload, limits):
    if any(l.label == "Extra usage" for l in limits):
        return ""
    balance = credit_balance(payload)
    if balance is None:
        return ""
    minor, places, currency = balance
    return f"Usage credits · {money(minor, places, currency)} left" if minor > 0 else ""


def limits_of(payload, now=None):
    """The session and the week from their own windows (`five_hour`,
    `seven_day`, what Claude Code's /usage shows), and each model's own
    from the `limits` array, the only place they are; the credits' month
    the one `now` is in."""
    out = []

    def add(label, used, resets_at, length, words="", note="", amount=None, cap=None):
        used = percent(used)
        if used is not None and not any(l.label == label for l in out):
            out.append(Limit(label, used, moment(resets_at), words, note, length=length, amount=amount, cap=cap))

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
        add("Extra usage", extra.get("utilization"), ends, seconds_between(began, ends), spent(extra), remaining_of(extra, payload), *amounts(extra))
    else:
        spend = payload.get("spend")
        if isinstance(spend, dict) and spend.get("enabled"):
            used_m, cap_m = money_entry(spend.get("used")), money_entry(spend.get("limit"))
            synth = {}
            if used_m and cap_m and used_m[1] == cap_m[1]:
                synth = {"used_credits": used_m[0], "monthly_limit": cap_m[0], "decimal_places": used_m[1], "currency": used_m[2], "disabled_reason": spend.get("disabled_reason")}
            began, ends = month_of(now or datetime.now(timezone.utc))
            add("Extra usage", spend.get("percent"), ends, seconds_between(began, ends), spent(synth), remaining_of(synth, payload), *amounts(synth))
    return out


def probe_limits(events):
    """The windows of the rate_limit_events in Claude Code's stream-json."""
    windows = {}
    for line in events.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        info = event.get("rate_limit_info") if isinstance(event, dict) and event.get("type") == "rate_limit_event" else None
        if isinstance(info, dict) and isinstance(info.get("unifiedWindows"), dict):
            windows.update(info["unifiedWindows"])
    out = []
    for key, entry in windows.items():
        used = percent((number(entry.get("utilization")) or 0) * 100) if isinstance(entry, dict) else None
        if used is not None:
            which = window(key.replace("_", " "))
            label = WINDOW_LABELS.get(key, key.replace("_", " ").capitalize())
            out.append(Limit(label, used, moment(entry.get("resetsAt")), length=LENGTHS.get(which, 0)))
    return out


def probe(token=""):
    """The windows of a request through claude: on `token`, else on the
    sign-in, which claude renews when it has lapsed."""
    env = {k: v for k, v in os.environ.items() if k not in ("CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")}
    if token:
        env["CLAUDE_CODE_OAUTH_TOKEN"] = token
    # one folder for every run: claude keeps a folder of its own for each one it runs in
    cwd = cache_dir() / "claude-probe"
    try:
        cwd.mkdir(parents=True, exist_ok=True)
        run = subprocess.run(PROBE, cwd=cwd, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=90)
    except (OSError, subprocess.TimeoutExpired) as why:
        raise Failed(f"claude did not answer: {why}") from None
    limits = probe_limits(run.stdout)
    if not limits:
        raise Failed(f"no limits in claude's answer (exit {run.returncode})")
    return Answer(limits)


def renewed():
    """The sign-in's token after claude has run on it."""
    try:
        probe()
    except Failed:
        if lapsed(sign_in()):
            raise
    oauth = sign_in()
    if lapsed(oauth):
        raise Failed("claude ran but did not renew its sign-in")
    return str(oauth.get("accessToken") or "")


def ask(credential):
    if credential.source == SEATS_SOURCE:
        return probe(credential.token)
    token = renewed() if lapsed(sign_in(), RENEW_AHEAD_MS) else credential.token
    try:
        payload = fetch(ENDPOINT, token, {"anthropic-beta": "oauth-2025-04-20"})
    except Failed as why:
        if why.kind == "refused":
            raise Failed("sign-in refused: run claude to sign in again", "refused") from None
        raise
    body = payload if isinstance(payload, dict) else {}
    limits = limits_of(body)
    summary = credits_summary(body, limits)
    if not limits and not summary:
        raise Failed("no limits in the answer")
    return Answer(limits, summary=summary)


if __name__ == "__main__":
    main(sys.modules[__name__])
