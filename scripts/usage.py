#!/usr/bin/python3
"""AI Providers Meter: what is used of the subscriptions the coding agents
run on, for the bar's card of that name.

Prints one JSON object, the `usage` variable of the bar. Its `rows` are
the card's, ready to show: for each provider with a subscription a row
that names it and its plan (class `provider`), then one for each of its
limits, with the percent for its meter, when it starts again, and `alert`
as its class when it is nearly spent:

    {"rows": [{"title": "Anthropic · Max 20x", "percent": "", "detail": "", "class": "provider"},
              {"title": "Weekly · 36%", "percent": 36, "detail": "again in 5d 14h · Fri 04:59", "class": ""},
              ...],
     "shown": ["anthropic", "ollama"], "worst": 100, "class": "alert"}

A provider is a collector beside this file, `usage_NAME.py`: how it is
set up on this machine (its `credential()`) and what its service says of
the subscription behind that (its `ask()`); usage_lib.py asks them all the
same way and gives each one's Record. Only a subscribed provider is shown:
one that is configured here, and whose service gave limits or whose plan
is known. One with no sign-in on this machine, or with no plan behind its
key, has no rows. One that cannot be asked now shows what was last known
of it, and since when.
The bar runs this when the card opens (the `hover` trigger): the times
are counted then, and a provider is not asked again within its own
minute (`--force` asks anyway).

    usage.py [--force] [--all] [PROVIDER ...]
        --all       every provider's record too: configured or not,
                    subscribed or not, and why
        PROVIDER    anthropic, ollama, codex, kimi, zai
"""

import json
import sys
import time

# no __pycache__ beside the scripts
sys.dont_write_bytecode = True

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from datetime import datetime

import usage_anthropic
import usage_codex
import usage_kimi
import usage_ollama
import usage_zai
from usage_lib import Record, collect

# in the order they are shown
PROVIDERS = [usage_anthropic, usage_codex, usage_ollama, usage_kimi, usage_zai]
# from here a limit is nearly spent: its meter in red
ALERT = 90


def moment(iso):
    """A collector's ISO time as a local one; None when there is none."""
    try:
        return datetime.fromisoformat(str(iso)).astimezone() if iso else None
    except ValueError:
        return None


def again(iso, now):
    """When a window starts again: how long from now, and the day or hour."""
    at = moment(iso)
    if at is None:
        return ""
    left = int((at - now).total_seconds())
    if left <= 0:
        return "starts again now"
    days, hours, minutes = left // 86400, left % 86400 // 3600, left % 3600 // 60
    if days:
        span = f"{days}d {hours}h" if hours else f"{days}d"
    elif hours:
        span = f"{hours}h {minutes}m" if minutes else f"{hours}h"
    else:
        span = f"{max(1, minutes)}m"
    if at.date() == now.date():
        when = at.strftime("%H:%M")
    elif days < 7:
        when = at.strftime("%a %H:%M")
    else:
        when = at.strftime("%-d %b")
    return f"again in {span} · {when}"


def limit_row(limit, now):
    """A limit as the card's row: its meter, and when it starts again."""
    used = round(limit.percent)
    return {
        "title": f"{limit.label} · " + (f"{limit.used} ({used}%)" if limit.used else f"{used}%"),
        "percent": used,
        "detail": " · ".join(filter(None, [again(limit.resets_at, now), limit.note])),
        "class": "alert" if used >= ALERT else "",
    }


def rows_of(record, now):
    """A subscribed provider as the card shows it: a row that names it and
    its plan, then its limits; or, with none known yet, why."""
    heading = [record.name, record.plan]
    if record.stale:
        # what was last known, and since when
        since = datetime.fromtimestamp(record.fetched).astimezone().strftime("%H:%M" if now.timestamp() - record.fetched < 86400 else "%-d %b %H:%M")
        heading.append(f"as of {since} ({record.status})")
    rows = [{"title": " · ".join(filter(None, heading)), "percent": "", "detail": "", "class": "provider"}]
    rows += [limit_row(limit, now) for limit in record.limits]
    if not record.limits:
        rows.append({"title": record.status or "no limits known yet", "percent": "", "detail": "", "class": ""})
    return rows


def asked(provider, force):
    try:
        return collect(provider, force)
    except Exception as error:  # a collector's own fault is not the card's
        return Record(provider.ID, provider.NAME, status=f"collector failed: {error}")


def main(args):
    force, everything = "--force" in args, "--all" in args
    providers = [p for p in PROVIDERS if p.ID in args] or PROVIDERS
    now = datetime.fromtimestamp(time.time()).astimezone()
    with ThreadPoolExecutor(len(providers)) as pool:
        records = list(pool.map(lambda p: asked(p, force), providers))
    shown = [r for r in records if r.subscribed]
    rows = [row for record in shown for row in rows_of(record, now)]
    worst = max((r["percent"] for r in rows if isinstance(r["percent"], int)), default=0)
    out = {"rows": rows, "shown": [r.id for r in shown], "worst": worst, "class": "alert" if worst >= ALERT else ""}
    if everything:
        out["providers"] = {r.id: {**asdict(r), "subscribed": r.subscribed} for r in records}
    print(json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    main(sys.argv[1:])
