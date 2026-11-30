#!/usr/bin/python3
"""AI Providers Meter: what is used of the subscriptions the coding agents
run on, for the bar's card of that name.

Prints one JSON object, the `usage` variable of the bar. Its `rows` are
the card's, ready to show: for each provider with a subscription a row
that names it and its plan (class `provider`), then one for each of its
limits, with the percent for its meter, when it starts again, and `alert`
as its class when it is nearly spent:

    {"rows": [{"title": "Anthropic · Max 20x", "percent": "", "detail": "", "class": "provider"},
              {"title": "Weekly · 69%", "percent": 69, "detail": "ends Wed 20:40 at this pace · again Fri 04:59", "class": ""},
              {"title": "Extra usage · $108.32 of $799 (14%)", "percent": 14, "detail": "again in 9d 11h · 1 Jan", "class": ""},
              ...],
     "shown": ["anthropic", "ollama"], "worst": 100, "class": "alert"}

A row says when its limit ends at this pace, when it is not spent yet
and that comes before it starts again: that end first, and the moment it
starts again after it, each a moment alone, so that the row fits the
card; a limit with no time to start again, how long from now and the
day, when that is within 60 days (HORIZON). An end that has passed is
"now" from a measure the card shows as current, and not said from one it
shows as old (as of …). A percent under 100 is not shown as 100. A
collector's note comes last: it is what the card cuts of a row too long.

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
they cover, from half an hour (a quarter for a session). A window that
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
The bar runs this when the card opens (the `hover` trigger), and every
ten minutes (`timer:600`) for the samples: the times are counted then,
and a provider is not asked again within its own minute (`--force` asks
anyway).

    usage.py [--force] [--all] [PROVIDER ...]
        --all       every provider's record too: configured or not,
                    subscribed or not, and why
        PROVIDER    anthropic, openai, ollama, codex, kimi, zai
"""

import json
import sys
import time

# no __pycache__ beside the scripts
sys.dont_write_bytecode = True

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import NamedTuple

import usage_anthropic
import usage_codex
import usage_kimi
import usage_ollama
import usage_openai
import usage_zai
from usage_lib import Record, collect, described, sample

# in the order they are shown
PROVIDERS = [usage_anthropic, usage_openai, usage_codex, usage_ollama, usage_kimi, usage_zai]
# from here a limit is nearly spent: its meter in red
ALERT = 90
# the span of samples a pace is measured over, and the least that gives
# one (seconds): a day of work and rest for a long window and for credits,
# an hour for a session (a window shorter than a day)
SPAN, LEAST = 86400, 30 * 60
SESSION_SPAN, SESSION_LEAST = 3600, 15 * 60
# how far the time a window starts again may wander between two answers
# and still be the same window's
SAME_WINDOW = 10 * 60
# the furthest end said of a limit with no time to start again (seconds):
# beyond it, a pace too small to count
HORIZON = 60 * 86400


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


def from_now(at, now):
    """How long from now to a moment, and the moment: "5d 14h · Fri 04:59";
    "" when it has passed."""
    left = (at - now).total_seconds()
    if left <= 0:
        return ""
    left = int(left)
    days, hours, minutes = left // 86400, left % 86400 // 3600, left % 3600 // 60
    if days:
        span = f"{days}d {hours}h" if hours else f"{days}d"
    elif hours:
        span = f"{hours}h {minutes}m" if minutes else f"{hours}h"
    else:
        span = f"{max(1, minutes)}m"
    return f"{span} · {when(at, now)}"


def again(at, now):
    """When a window starts again: how long from now, and the moment."""
    left = from_now(at, now)
    return f"again in {left}" if left else "starts again now"


def moments(limit, samples, now, old=False):
    """When a limit starts again, and when it ends at this pace if that
    comes first, in words: the end first, then the moment it starts again;
    with no time to start again, the end alone. An end that has passed is
    "now", unless the measure is `old` (shown as old: as of …)."""
    starts_again = moment(limit.resets_at)
    end = ends_at(limit, samples, now, old)
    if end is None:
        return [again(starts_again, now)] if starts_again else []
    if starts_again is None:
        left = from_now(end, now)
        return [f"ends in {left} at this pace" if left else "ends now at this pace"]
    return [f"ends {when(end, now) if end > now else 'now'} at this pace", f"again {when(starts_again, now)}"]


def ends_at(limit, samples, now, old=False):
    """When a limit ends at the pace of its samples, as a local time, which
    may have passed; None when there is no pace, or it comes no sooner than
    it starts again, or than HORIZON with no time to start again, or it has
    passed and the measure is `old` (the card shows it as old: as of …);
    None too when the estimate fails, whatever the reason: the row is said
    without it."""
    try:
        starts_again = timestamp(limit.resets_at)
        if starts_again is not None and starts_again <= now.timestamp():
            return None
        end = spent_at(since_start(samples, limit.label), limit.length, 0 < limit.length < 86400)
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
    back that far; from the least span on."""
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


def limit_row(limit, samples, now, old=False):
    """A limit as the card's row: its meter, when it starts again and when
    it ends at the pace of the `samples` (an end passed not said when the
    measure is `old`, shown as old: as of …), then its note: the note is
    what the card cuts. A percent under 100 is never shown as 100: what is
    nearly spent is not spent."""
    used = round(limit.percent) if limit.percent >= 100 else min(round(limit.percent), 99)
    return {
        "title": f"{limit.label} · " + (f"{limit.used} ({used}%)" if limit.used else f"{used}%"),
        "percent": used,
        "detail": " · ".join(filter(None, moments(limit, samples, now, old) + [limit.note])),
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
    link = {
        "openai": "https://chatgpt.com/settings/usage",
        "codex": "https://chatgpt.com/codex/settings/usage",
        "anthropic": "https://claude.ai/settings/usage",
        "ollama": "https://ollama.com/settings",
    }.get(record.id)
    if link:
        rows[0]["link"] = link
    if record.id == "openai" and not record.limits:
        rows[0]["detail"] = "Plan limits: see ChatGPT usage ↗"
    samples = measured(record)
    rows += [limit_row(limit, samples, now, record.stale) for limit in record.limits]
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
    worst = max((r["percent"] for r in rows if isinstance(r["percent"], int)), default=0)
    out = {"rows": rows, "shown": [r.id for r in shown], "worst": worst, "class": "alert" if worst >= ALERT else ""}
    if everything:
        out["providers"] = {r.id: described(r) for r in records}
    print(json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    main(sys.argv[1:])
