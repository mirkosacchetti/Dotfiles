#!/usr/bin/python3
"""Kimi: a Kimi Code plan.

Configured: a key of the plan in ~/.config/keys/kimi_code_api_key (the
folder fish exports, one file a key; a key of Kimi Platform,
api.moonshot.ai, is another thing and is not read), which does not
lapse; else Kimi Code's sign-in. Kimi Code 2.x keeps it where its
~/.kimi-code/config.toml says (the provider `managed:kimi-code`: its
oauth key names the file under credentials/, its base_url the region's
endpoint, api.kimi.ai for the global one and api.kimi.com for China);
an older one kept credentials/kimi-code.json in ~/.kimi-code or ~/.kimi,
on api.kimi.com.

Subscribed: Kimi's usage endpoint, asked with it, gives what is used of
the plan's 5-hour session, of its week and of its month; an account with
no plan has no windows. The answer names no plan. A sign-in's token is
Kimi Code's to renew (it lasts 15 minutes): when it has lapsed the last
limits known stand until Kimi Code runs again.
"""

import sys
import time
import tomllib
from pathlib import Path

# no __pycache__ beside the scripts
sys.dont_write_bytecode = True

from usage_lib import Answer, Credential, Failed, Limit, fetch, main, moment, number, percent, read_json

ID = "kimi"
NAME = "Kimi"
TTL = 60
# the endpoints of Kimi Code's plan, China's and the global one: a token
# goes to one of them and nowhere else
CHINA = "https://api.kimi.com/coding/v1"
GLOBAL = "https://api.kimi.ai/coding/v1"


def signins():
    """Kimi Code's sign-ins, newest layout first: (its file, its endpoint)."""
    home = Path.home() / ".kimi-code"
    try:
        provider = tomllib.loads((home / "config.toml").read_text(encoding="utf-8"))["providers"]["managed:kimi-code"]
        key = Path(str(provider["oauth"]["key"])).name
        base = str(provider.get("base_url") or CHINA).rstrip("/")
        if key and not key.startswith(".") and base in (CHINA, GLOBAL):
            yield home / "credentials" / f"{key}.json", base
    except (OSError, ValueError, KeyError, TypeError):
        pass
    for place in (home, Path.home() / ".kimi"):
        yield place / "credentials" / "kimi-code.json", CHINA


def credential():
    try:
        key = (Path.home() / ".config" / "keys" / "kimi_code_api_key").read_text(encoding="utf-8").strip()
    except OSError:
        key = ""
    if key:
        return Credential(found=True, source="a key of the plan", token=key, where=GLOBAL)
    for path, base in signins():
        kept = read_json(path)
        if isinstance(kept, dict) and kept.get("access_token"):
            lapses = number(kept.get("expires_at")) or 0
            return Credential(
                found=True,
                source="Kimi Code's sign-in",
                token=str(kept["access_token"]),
                who=str(kept.get("user_id") or kept.get("refresh_token") or ""),
                paused="paused: kimi renews its token when it runs" if 0 < lapses <= time.time() else "",
                where=base,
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
        # a month's length is not known: its days are not said. Its part
        # spent through Kimi Code (`limit_month_code`) is a share of the
        # month, no limit of its own: not shown
        for key, label, length in (("limit_5h", "Session (5h)", 5 * 3600), ("limit_7d", "Weekly", 7 * 86400), ("limit_month_total", "Monthly", 0)):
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
    body = fetch(credential.where + "/usages", credential.token, timeout=15)
    if not isinstance(body, dict) or not any(k in body for k in ("usages", "usage", "limits")):
        raise Failed("answer not understood")
    limits = limits_of(body)
    if not limits:
        raise Failed("no plan with limits on this sign-in", "none")
    return Answer(limits)


if __name__ == "__main__":
    main(sys.modules[__name__])
