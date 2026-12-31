#!/usr/bin/python3
"""AI Providers Meter: what is used of the subscriptions the coding agents
run on, for the bar's card of that name.

Prints one JSON object, the `usage` variable of the bar. Its `rows` are
the card's, ready to show: for each provider with a subscription a row
that names it, with its plan and, when it could not be asked now, since
when the rest is known (class `provider`), then its limits two to a
row, as `cells`: the session (a window shorter than a day) on the left,
the longer window on the right, each with its percent, its meter, the
time it starts again and `alert` as its class when it is all spent:

    {"rows": [{"title": "Anthropic", "plan": "Max 20x", "percent": "", "detail": "", "class": "provider"},
              {"title": "", "percent": "", "detail": "", "class": "", "cells": [
                  {"label": "5h", "value": "12%", "detail": "23:22", "percent": 12, "class": "", "until": ""},
                  {"label": "7d", "value": "69%", "detail": "Fri 04:59", "percent": 69, "class": "", "until": "Wed 20:40"}]},
              ...],
     "shown": ["anthropic", "ollama"], "worst": 100, "class": "alert"}

The limits of one bucket (Gemini, Fable) share a row under its name, a
window alone filling the row; the plan's own windows are
titled "All models" beside a named bucket, untitled alone (the provider's
row names them). Credits and budgets (a limit with amounts, or with no window in its
name) fill a row alone. A cell's `until` is when it runs out at this pace,
when that comes before it starts again (or within 60 days, HORIZON, with
no reset known). The card shows it above the meter while usage is below
100%. A past estimate appears as "now" unless the measure is marked
old (as of …), in which case the estimate is omitted. A percent under
100 is not shown as 100.

The pace is what was spent over the latest day (a day of work and rest),
the latest hour for a session: since what was spent a day before now,
read between the two samples around that moment (usage_lib.py keeps
them). What is spent is the amount, of a limit whose service gives the
amounts (the credits' dollars: what is spent and the cap), and the end
is when it reaches the cap as it is now: a cap the account moves is no
spend; else, and in a sample from before the amounts, it is the percent.
A window whose length its collector knows had nothing spent when it
began: that is its first point, while the samples do not reach back so
far. Points that do not reach back the whole day give the pace over what
they cover, from a quarter of the span on (six hours, a quarter of an hour
for a session). The samples come only when the card is opened: a point
more than two spans old is not counted, and a last measure older than
that quarter gives no pace. A window that
started again (what is spent fell, or the time it starts again moved, of
a limit with no amounts: with them, the fall alone says it) is measured
from then. No pace, or a pace of nothing: no estimate; and
whatever fails in an estimate, the row is said without it.

A provider is a collector beside this file, `usage_NAME.py`: how it is
set up on this machine (its `credential()`) and what its service says of
the subscription behind that (its `ask()`); usage_lib.py asks them all the
same way and gives each one's Record. Only a subscribed provider is shown:
one that is configured here, and whose service gave limits or whose plan
is known. One with no sign-in on this machine, or with no plan behind its
key, has no rows. One that cannot be asked now shows what was last known
of it, and since when.
The bar runs this only when the card opens (the `hover` trigger): the
times are counted then, and a provider is not asked again within ten
minutes, answered or not (`--force` asks anyway).

    usage.py [--force] [--all] [PROVIDER ...]
        --all       every provider's record too: configured or not,
                    subscribed or not, and why
        PROVIDER    anthropic, openai, codex, agy, ollama, kimi, zai
"""

import json
import math
import re
import sys
import time

# no __pycache__ beside the scripts
sys.dont_write_bytecode = True

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import NamedTuple

import usage_agy
import usage_anthropic
import usage_codex
import usage_kimi
import usage_ollama
import usage_openai
import usage_zai
from usage_lib import Record, collect, described, sample

# in the order they are shown
PROVIDERS = [usage_anthropic, usage_openai, usage_codex, usage_agy, usage_ollama, usage_kimi, usage_zai]
# a limit all spent: its meter in red
ALERT = 100
# the span of samples a pace is measured over, and the least that gives
# one (seconds): a day of work and rest for a long window and for credits,
# an hour for a session (a window shorter than a day)
SPAN, LEAST = 86400, 6 * 3600
SESSION_SPAN, SESSION_LEAST = 3600, 15 * 60
# how far the time a window starts again may wander between two answers
# and still be the same window's
SAME_WINDOW = 10 * 60
# the furthest end said of a limit with no time to start again (seconds):
# beyond it, a pace too small to count
HORIZON = 60 * 86400
# the window in a limit's label; what is before it names its bucket
WINDOW = re.compile(r"\s*\b(session \(5h\)|weekly|monthly|\d+[mhd] window)$", re.IGNORECASE)


def moment(iso):
    """A collector's ISO time as a local one; None when there is none."""
    try:
        return datetime.fromisoformat(str(iso)).astimezone() if iso else None
    except (ValueError, OverflowError):
        return None


def timestamp(iso):
    """A collector's ISO time in seconds since 1970; None when there is none."""
    at = moment(iso)
    return at.timestamp() if at else None


def when(at, now):
    """A moment's hour on the same day, its day and hour within a week, its
    date after: "17:57", "Fri 04:59", "9 Dec"."""
    if at.date() == now.date():
        return at.strftime("%H:%M")
    if (at - now).total_seconds() < 7 * 86400:
        return at.strftime("%a %H:%M")
    return at.strftime("%-d %b")


def at_or_now(at, now):
    """A moment as `when` says it; "now" when it has passed."""
    return when(at, now) if at > now else "now"


def ends_at(limit, samples, now, old=False):
    """When a limit ends at the pace of its samples, as a local time, which
    may have passed; None when there is no pace, or it comes no sooner than
    it starts again, or than HORIZON with no time to start again, or it has
    passed and the measure is `old` (the card shows it as old: as of …), or
    the last sample is too old to say the pace of now;
    None too when the estimate fails, whatever the reason: the row is said
    without it."""
    try:
        starts_again = timestamp(limit.resets_at)
        if starts_again is not None and starts_again <= now.timestamp():
            return None
        points, session = since_start(samples, limit.label), short(limit)
        if points and now.timestamp() - points[-1].at > (SESSION_LEAST if session else LEAST):
            return None
        end = spent_at(points, limit.length, session)
        bound = now.timestamp() + HORIZON if starts_again is None else starts_again
        if end is None or end >= bound:
            return None
        at = datetime.fromtimestamp(end).astimezone()
        return None if old and at <= now else at
    except Exception:  # an estimate's fault is not the row's
        return None


# ---- the pace -----------------------------------------------------------------


class Point(NamedTuple):
    """A limit as one sample has it."""

    at: float
    percent: float
    resets_at: str
    # what is spent and the cap, when the sample has them
    amount: float | None = None
    cap: float | None = None


def since_start(samples, label):
    """One limit's points in the samples, oldest first, from the last time
    its window started again: what is spent fell (its amount, when both
    points have one, else its percent: a cap that moves is no fall), or,
    when either point has no amount, the time it starts again moved. With
    amounts the fall alone says it: a collector's guess of when the window
    turns, wrong, moves that time with nothing spent anew."""
    points = []
    for kept in samples:
        if label not in kept["limits"]:
            continue
        point = Point(kept["at"], *kept["limits"][label])
        if points and (fell(points[-1], point) or (not counted(points[-1], point) and moved(points[-1].resets_at, point.resets_at))):
            points = []
        points.append(point)
    return points


def counted(before, after):
    """Both points have the amount spent."""
    return before.amount is not None and after.amount is not None


def fell(before, after):
    """What is spent is less at one point than at the one before."""
    if counted(before, after):
        return after.amount < before.amount
    return after.percent < before.percent


def moved(before, after):
    """Two answers' times a window starts again are not the same window's."""
    before_at, after_at = timestamp(before), timestamp(after)
    if before_at is None or after_at is None:
        return before_at != after_at
    return abs(before_at - after_at) > SAME_WINDOW


def spent_at(points, length=0, session=False):
    """When a limit is all used at its pace (seconds since 1970); None when
    it is already, or there is no pace, or a pace of nothing.

    `points` are its window's since it began (Point), oldest first, the
    last one the measure now; what is spent at each is read by `spending`.
    A window whose `length` is known has its beginning as its first point,
    with nothing spent, when the points do not reach back to it. The pace is
    what was spent since a span before the last point, read between the two
    points around that moment; since the first point when they do not reach
    back that far; from the least span on. Points more than two spans
    before the last are left out: when it was spent, in so long a gap, is
    not known."""
    if not points:
        return None
    line, ceiling = spending(points)
    at, used = line[-1]
    if used >= ceiling:
        return None
    starts_again = timestamp(points[-1].resets_at)
    if length and starts_again is not None and starts_again - length < line[0][0]:
        line.insert(0, (starts_again - length, 0.0))
    span, least = (SESSION_SPAN, SESSION_LEAST) if session else (SPAN, LEAST)
    then = at - span
    line = [p for p in line if p[0] >= then - span]
    if line[0][0] >= then:
        base_at, base = line[0]
    else:
        # the last point at `then` or before, and the one after it
        i = next(k for k in range(len(line) - 1, -1, -1) if line[k][0] <= then)
        (before_at, before), (after_at, after) = line[i], line[i + 1]
        base_at, base = then, before + (after - before) * (then - before_at) / (after_at - before_at)
    gained, over = used - base, at - base_at
    if over < least or gained <= 0:
        return None
    return at + (ceiling - used) * over / gained


def spending(points):
    """What is spent at each point, (when, how much), and how much there is
    to spend: the amounts, and the cap as it is at the last point, when the
    last point has them; a point with none before it is its percent of the
    next cap known. Else the percents, and 100."""
    if points[-1].amount is None:
        return [(p.at, p.percent) for p in points], 100.0
    line, cap = [], points[-1].cap
    for p in reversed(points):
        if p.amount is not None:
            cap = p.cap
        line.append((p.at, p.percent * cap / 100 if p.amount is None else p.amount))
    return line[::-1], points[-1].cap


# ---- the card -----------------------------------------------------------------


def span(limit):
    """A limit's window, short: "5h", "7d", "30d"."""
    if limit.label.lower().endswith("monthly"):
        return "30d"
    if not limit.length:
        return ""
    if limit.length < 3600:
        return f"{limit.length // 60}m"
    return f"{round(limit.length / 3600)}h" if limit.length < 86400 else f"{round(limit.length / 86400)}d"


def short(limit):
    return 0 < limit.length < 86400


def cell(limit, samples, now, old=False, label=None):
    """A limit as one of a row's cells. The percent to a tenth, never
    rounded up: under 100 it is never shown as 100, what is nearly spent
    is not spent."""
    used = 100 if limit.percent >= 100 else min(math.floor(limit.percent * 10) / 10, 99.9)
    resets = moment(limit.resets_at)
    end = ends_at(limit, samples, now, old) if used < 100 else None
    return {
        "label": span(limit) if label is None else label,
        "value": f"{used:.1f}".removesuffix(".0") + "%",
        "detail": at_or_now(resets, now) if resets else "",
        "percent": used,
        "class": "alert" if used >= ALERT else "",
        "until": at_or_now(end, now) if end else "",
    }


def limit_rows(limits, samples, now, old=False):
    """A provider's limits as the card's rows: a session and a longer
    window of one bucket side by side, credits and budgets alone."""
    groups = []
    for limit in limits:
        bucket = WINDOW.sub("", limit.label)
        if limit.used or limit.note or bucket == limit.label:
            groups.append((limit.label, {"alone": limit}))
            continue
        side = "short" if short(limit) else "long"
        group = next((g for b, g in reversed(groups) if b == bucket and side not in g and "alone" not in g), None)
        if group is None:
            groups.append((bucket, group := {}))
        group[side] = limit
    named = any(bucket for bucket, group in groups if "alone" not in group)
    rows = []
    for bucket, group in groups:
        if "alone" in group:
            alone = group["alone"]
            label = f"{alone.label} · {alone.note}" if alone.note else alone.label
            title, cells = "", [cell(alone, samples, now, old, label)]
        else:
            title = bucket or ("All models" if named else "")
            cells = [cell(group[side], samples, now, old) for side in ("short", "long") if side in group]
        rows.append({"title": title, "percent": "", "detail": "", "class": "", "cells": cells})
    return rows


def rows_of(record, now):
    """A subscribed provider as the card shows it: a row that names it and
    its plan, then its limits; or, with none known yet, why."""
    notes = []
    if record.stale:
        # what was last known, and since when
        since = datetime.fromtimestamp(record.fetched).astimezone().strftime("%H:%M" if now.timestamp() - record.fetched < 86400 else "%-d %b %H:%M")
        notes.append(f"as of {since} ({record.status})")
    rows = [{"title": record.name, "plan": record.plan, "percent": "", "detail": "", "class": "provider"}]
    link = {
        "openai": "https://chatgpt.com/settings/usage",
        "codex": "https://chatgpt.com/codex/settings/usage",
        "anthropic": "https://claude.ai/settings/usage",
        "agy": "https://one.google.com/ai/credits",
        "ollama": "https://ollama.com/settings",
    }.get(record.id)
    if link:
        rows[0]["link"] = link
    if record.id == "openai" and not record.limits:
        notes.append("Plan limits: see ChatGPT usage ↗")
    rows[0]["detail"] = "\n".join(notes)
    samples = measured(record)
    rows += limit_rows(record.limits, samples, now, record.stale)
    if record.summary:
        rows.append({"title": record.summary, "percent": "", "detail": record.detail, "class": ""})
    elif not record.limits:
        rows.append({"title": record.status or "no limits known yet", "percent": "", "detail": "", "class": ""})
    return rows


def measured(record):
    """A record's samples, and its measure shown as the last of them; none
    when the measure is no sample (a kept answer not of usage_lib.py's
    writing): the rows are said with no estimate."""
    try:
        return [s for s in record.samples if s["at"] < record.fetched] + [sample(record.fetched, record.limits)]
    except Exception:  # an estimate's fault is not the row's
        return []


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
    if any(r.id == "codex" and r.limits for r in shown):
        # the same ChatGPT plan: Codex's meters say it, OpenCode's tokens are no more
        shown = [r for r in shown if r.id != "openai"]
    rows = [row for record in shown for row in rows_of(record, now)]
    percents = [p for r in rows for p in [r["percent"], *(c["percent"] for c in r.get("cells", []))]]
    worst = max((p for p in percents if isinstance(p, (int, float)) and not isinstance(p, bool)), default=0)
    out = {"rows": rows, "shown": [r.id for r in shown], "worst": worst, "class": "alert" if worst >= ALERT else ""}
    if everything:
        out["providers"] = {r.id: described(r) for r in records}
    print(json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    main(sys.argv[1:])
