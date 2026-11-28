#!/usr/bin/python3
"""Kimi: a Kimi Code plan.

Configured: there is KIMI_API_KEY, else the sign-in Kimi Code keeps
(~/.kimi-code/credentials/kimi-code.json, or the older ~/.kimi).

Subscribed: Kimi's usage endpoint, asked with it, gives what is used of
the plan's 5-hour session, of its week and of its month; an account with
no plan has no windows. The answer names no plan. A sign-in's token is
Kimi Code's to renew: when it has lapsed the last limits known stand
until Kimi Code runs again.
"""

import os
import sys
import time
import urllib.parse
from pathlib import Path

# no __pycache__ beside the scripts
sys.dont_write_bytecode = True

from usage_lib import Answer, Credential, Failed, Limit, fetch, main, moment, number, percent, read_json

ID = "kimi"
NAME = "Kimi"
TTL = 60
ENDPOINT = "https://api.kimi.com/coding/v1/usages"


def endpoint():
    """Where the usage is asked: Kimi's own, or the one the environment
    names for Kimi Code, when that is Kimi's too (the credential goes to no
    other host)."""
    base = os.environ.get("KIMI_CODE_BASE_URL", "").rstrip("/")
    named = os.environ.get("KIMI_USAGE_URL") or (base + "/usages" if base else "")
    try:
        parts = urllib.parse.urlsplit(named)
        host = (parts.hostname or "").lower()
    except ValueError:
        return ENDPOINT
    ours = any(host == d or host.endswith("." + d) for d in ("kimi.com", "kimi.ai"))
    return named if parts.scheme == "https" and ours and parts.username is None else ENDPOINT


def credential():
    key = os.environ.get("KIMI_API_KEY", "").strip()
    if key:
        return Credential(found=True, source="KIMI_API_KEY", token=key, where=endpoint())
    home = os.environ.get("KIMI_CODE_HOME")
    places = [Path(home).expanduser()] if home else [Path.home() / ".kimi-code", Path(os.environ.get("KIMI_SHARE_DIR") or Path.home() / ".kimi")]
    for place in places:
        kept = read_json(place / "credentials" / "kimi-code.json")
        if isinstance(kept, dict) and kept.get("access_token"):
            lapses = number(kept.get("expires_at")) or 0
            return Credential(
                found=True,
                source="Kimi Code's sign-in",
                token=str(kept["access_token"]),
                who=str(kept.get("user_id") or kept.get("refresh_token") or ""),
                paused="paused: kimi renews its token when it runs" if 0 < lapses <= time.time() else "",
                where=endpoint(),
            )
    return Credential(missing="not signed in: KIMI_API_KEY, or kimi login")


def window_label(entry, detail, window):
    """A window's name: the one it is given, else its span."""
    for key in ("name", "title", "scope"):
        if entry.get(key) or detail.get(key):
            return str(entry.get(key) or detail.get(key))
    span = number(window.get("duration") or entry.get("duration") or detail.get("duration"))
    unit = str(window.get("timeUnit") or entry.get("timeUnit") or detail.get("timeUnit") or "").upper()
    if not span:
        return "Limit"
    span = int(span)
    if "MINUTE" in unit:
        return "Session (5h)" if span == 300 else f"{span}m window"
    if "HOUR" in unit:
        return "Session (5h)" if span == 5 else f"{span}h window"
    if "DAY" in unit:
        return "Weekly" if span == 7 else f"{span}d window"
    return "Limit"


def again(detail):
    return next((moment(detail[k]) for k in ("reset_at", "resetAt", "reset_time", "resetTime") if detail.get(k)), "")


def counted(detail, label):
    """A window given as how much of how much."""
    limit, used = number(detail.get("limit")), number(detail.get("used"))
    if used is None and limit is not None and number(detail.get("remaining")) is not None:
        used = limit - number(detail.get("remaining"))
    if not limit or limit <= 0 or used is None:
        return None
    return Limit(str(detail.get("name") or detail.get("title") or label), percent(100 * used / limit), again(detail))


def limits_of(body):
    """The windows of either shape Kimi answers with: `usages`, each with
    its share used; or `usage` and `limits`, each counted."""
    usages = body.get("usages")
    if isinstance(usages, dict):
        out = []
        for key, label in (("limit_5h", "Session (5h)"), ("limit_7d", "Weekly"), ("limit_month_total", "Monthly"), ("limit_month_code", "Code monthly")):
            detail = usages.get(key) if isinstance(usages.get(key), dict) else {}
            share = None if isinstance(detail.get("used_ratio"), str) else number(detail.get("used_ratio"))
            if share is not None:
                out.append(Limit(label, percent(100 * share), again(detail)))
        return out
    out = []
    if isinstance(body.get("usage"), dict):
        out.append(counted(body["usage"], "Weekly"))
    for entry in body.get("limits") if isinstance(body.get("limits"), list) else []:
        if isinstance(entry, dict):
            detail = entry.get("detail") if isinstance(entry.get("detail"), dict) else entry
            window = entry.get("window") if isinstance(entry.get("window"), dict) else {}
            out.append(counted(detail, window_label(entry, detail, window)))
    return [l for l in out if l]


def ask(credential):
    body = fetch(credential.where, credential.token, timeout=15)
    if not isinstance(body, dict) or not any(k in body for k in ("usages", "usage", "limits")):
        raise Failed("answer not understood")
    limits = limits_of(body)
    if not limits:
        raise Failed("no plan with limits on this sign-in", "none")
    return Answer(limits)


if __name__ == "__main__":
    main(sys.modules[__name__])
