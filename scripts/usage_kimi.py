#!/usr/bin/python3
"""Kimi: a Kimi Code plan.

Configured: Kimi Code has a sign-in
(~/.kimi-code/credentials/kimi-code.json, or the older ~/.kimi).

Subscribed: Kimi's usage endpoint, asked with it, gives what is used of
the plan's 5-hour session, of its week and of its month; an account with
no plan has no windows. The answer names no plan. A sign-in's token is
Kimi Code's to renew: when it has lapsed the last limits known stand
until Kimi Code runs again.
"""

import sys
import time
from pathlib import Path

# no __pycache__ beside the scripts
sys.dont_write_bytecode = True

from usage_lib import Answer, Credential, Failed, Limit, fetch, main, moment, number, percent, read_json

ID = "kimi"
NAME = "Kimi"
TTL = 60
ENDPOINT = "https://api.kimi.com/coding/v1/usages"


def credential():
    for place in (Path.home() / ".kimi-code", Path.home() / ".kimi"):
        kept = read_json(place / "credentials" / "kimi-code.json")
        if isinstance(kept, dict) and kept.get("access_token"):
            lapses = number(kept.get("expires_at")) or 0
            return Credential(
                found=True,
                source="Kimi Code's sign-in",
                token=str(kept["access_token"]),
                who=str(kept.get("user_id") or kept.get("refresh_token") or ""),
                paused="paused: kimi renews its token when it runs" if 0 < lapses <= time.time() else "",
            )
    return Credential(missing="not signed in: kimi login")


# the seconds in each unit Kimi counts a window in
UNITS = {"MINUTE": 60, "HOUR": 3600, "DAY": 86400}


def window_of(entry, detail, window):
    """A window's name, the one it is given else its span, and its length
    in seconds (0 when it does not say)."""
    span = number(window.get("duration") or entry.get("duration") or detail.get("duration"))
    unit = str(window.get("timeUnit") or entry.get("timeUnit") or detail.get("timeUnit") or "").upper()
    seconds = next((n for name, n in UNITS.items() if name in unit), 0)
    length = int(span) * seconds if span and span > 0 else 0
    for key in ("name", "title", "scope"):
        if entry.get(key) or detail.get(key):
            return str(entry.get(key) or detail.get(key)), length
    if not length:
        return "Limit", 0
    span = int(span)
    if seconds == 60:
        return ("Session (5h)" if span == 300 else f"{span}m window"), length
    if seconds == 3600:
        return ("Session (5h)" if span == 5 else f"{span}h window"), length
    return ("Weekly" if span == 7 else f"{span}d window"), length


def again(detail):
    return next((moment(detail[k]) for k in ("reset_at", "resetAt", "reset_time", "resetTime") if detail.get(k)), "")


def of_counts(detail, label, length):
    """A window given as how much of how much: those counts are its
    amounts."""
    limit, used = number(detail.get("limit")), number(detail.get("used"))
    if used is None and limit is not None and number(detail.get("remaining")) is not None:
        used = limit - number(detail.get("remaining"))
    if not limit or limit <= 0 or used is None:
        return None
    return Limit(str(detail.get("name") or detail.get("title") or label), percent(100 * used / limit), again(detail), length=length, amount=max(0.0, used), cap=limit)


def limits_of(body):
    """The windows of either shape Kimi answers with: `usages`, each with
    its share used; or `usage` and `limits`, each counted."""
    usages = body.get("usages")
    if isinstance(usages, dict):
        out = []
        # a month's length is not known: its days are not said
        for key, label, length in (("limit_5h", "Session (5h)", 5 * 3600), ("limit_7d", "Weekly", 7 * 86400), ("limit_month_total", "Monthly", 0), ("limit_month_code", "Code monthly", 0)):
            detail = usages.get(key) if isinstance(usages.get(key), dict) else {}
            share = None if isinstance(detail.get("used_ratio"), str) else number(detail.get("used_ratio"))
            if share is not None:
                out.append(Limit(label, percent(100 * share), again(detail), length=length))
        return out
    out = []
    if isinstance(body.get("usage"), dict):
        out.append(of_counts(body["usage"], "Weekly", 7 * 86400))
    for entry in body.get("limits") if isinstance(body.get("limits"), list) else []:
        if isinstance(entry, dict):
            detail = entry.get("detail") if isinstance(entry.get("detail"), dict) else entry
            window = entry.get("window") if isinstance(entry.get("window"), dict) else {}
            out.append(of_counts(detail, *window_of(entry, detail, window)))
    return [l for l in out if l]


def ask(credential):
    body = fetch(ENDPOINT, credential.token, timeout=15)
    if not isinstance(body, dict) or not any(k in body for k in ("usages", "usage", "limits")):
        raise Failed("answer not understood")
    limits = limits_of(body)
    if not limits:
        raise Failed("no plan with limits on this sign-in", "none")
    return Answer(limits)


if __name__ == "__main__":
    main(sys.modules[__name__])
