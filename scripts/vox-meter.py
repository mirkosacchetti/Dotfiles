"""Render one read-only Vox subscription for a lintel-bar listen source."""

import json
import math
import os
import select
import signal
import subprocess
import time
from decimal import Decimal, InvalidOperation

CLOCK = time.CLOCK_BOOTTIME
TIMEOUT = 3_000_000_000
INTERVAL = 1_000_000_000 // 15
MAX_LINE = 512
BARS = 5
# The levels Vox gives of speech, in decibels: a flat bar up to the first, a full one from the second.
SOFT, LOUD = -30, -6
# What Vox does, as the square beside the bars says it. The states: docs/call.md of lintel-vox.
SIGNS = {"idle": "", "working": "working", "dropped": "warning", "failed": "needs-you"}


def now():
    return time.clock_gettime_ns(CLOCK)


def fields(pairs):
    data = dict(pairs)
    # A Vox older than the states gives none.
    if len(pairs) != len(data) or data.keys() | {"state"} != {"connected", "level", "state"}:
        raise ValueError
    return {"state": "idle", **data}


def snapshot(line):
    data = json.loads(
        line.decode("utf-8"), object_pairs_hook=fields, parse_float=Decimal, parse_int=Decimal,
    )
    if type(data) is not dict or type(data["connected"]) is not bool:
        raise ValueError
    level = data["level"]
    if type(level) is not Decimal or not level.is_finite() or not 0 <= level <= 1:
        raise ValueError
    if not data["connected"] and level != 0:
        raise ValueError
    if type(data["state"]) is not str or data["state"] not in SIGNS:
        raise ValueError
    # Validate exact tokens before rounding, so that subnormal speech stays above zero.
    return data["connected"], float(max(level, Decimal("0.001"))) if level else 0, SIGNS[data["state"]]


def height(level):
    return max(1, min(100, round(100 * (20 * math.log10(level) - SOFT) / (LOUD - SOFT)))) if level else 0


class Meter:
    """Five bars, each the loudest moment of one interval, the newest at the right."""

    def __init__(self):
        self.last = None
        self.level = self.peak = 0
        self.levels = [0] * BARS
        self.draw_at = 0
        self.sign = ""

    def show(self, state):
        if (state, self.levels, self.sign) != self.last:
            frame = json.dumps({"state": state, "levels": self.levels, "sign": self.sign})
            self.last = None  # TERM during the write must not suppress the final down.
            os.write(1, (frame + "\n").encode("utf-8"))
            self.last = state, self.levels, self.sign

    def flat(self, state, sign=""):
        self.sign = sign
        self.level = self.peak = self.draw_at = 0
        self.levels = [0] * BARS
        self.show(state)

    def moves(self):
        return bool(self.level or self.peak or any(self.levels))

    def sample(self, connected, level, sign=""):
        if not connected:
            self.flat("idle", sign)
            return
        if sign != self.sign:
            self.sign = sign
            self.show("live")
        self.level = level
        self.peak = max(self.peak, level)
        if not self.moves():
            self.show("live")

    def draw(self, at):
        if self.moves() and at >= self.draw_at:
            # Vox writes only what changes: a level holds until the next one.
            self.levels = [*self.levels[1:], height(max(self.peak, self.level))]
            self.peak = 0
            self.draw_at = at + INTERVAL
            self.show("live")


def follow(child, timer, meter):
    pipe = child.stdout.fileno()
    os.set_blocking(pipe, False)
    poll = select.poll()
    poll.register(pipe, select.POLLIN)
    poll.register(timer, select.POLLIN)
    poll.register(1, 0)
    deadline = now() + TIMEOUT
    pending = b""
    while True:
        wake = min(deadline, meter.draw_at) if meter.moves() else deadline
        os.timerfd_settime_ns(timer, flags=os.TFD_TIMER_ABSTIME, initial=wake)
        events = dict(poll.poll())
        # Discard even readable bytes when the deadline passed during suspend.
        at = now()
        if at >= deadline or 1 in events or child.poll() is not None:
            return
        if pipe in events:
            if events[pipe] & (select.POLLHUP | select.POLLERR | select.POLLNVAL):
                return
            chunk = os.read(pipe, 4096)
            if not chunk:
                return
            *lines, pending = (pending + chunk).split(b"\n")
            if len(pending) > MAX_LINE:
                return
            for line in lines:
                if len(line) > MAX_LINE:
                    return
                connected, level, sign = snapshot(line)
                if now() >= deadline:
                    return
                deadline = at + TIMEOUT
                meter.sample(connected, level, sign)
        at = now()
        if at >= deadline:
            return
        meter.draw(at)


def stop(child):
    child.stdout.close()
    if child.poll() is None:
        child.terminate()
        try:
            child.wait(timeout=0.25)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait(timeout=0.5)


def terminate(signum, frame):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    raise SystemExit


def main():
    stopping = False

    def defer_stop(signum, frame):
        nonlocal stopping
        stopping = True

    meter = Meter()
    meter.flat("down", "failed")
    timer = os.timerfd_create(CLOCK, flags=os.TFD_CLOEXEC)
    try:
        # A TERM during Popen must wait until we can reap the follower.
        signal.signal(signal.SIGTERM, defer_stop)
        child = subprocess.Popen(
            ["lintel-vox-live", "follow"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        )
        try:
            signal.signal(signal.SIGTERM, terminate)
            if not stopping:
                follow(child, timer, meter)
        finally:
            try:
                signal.signal(signal.SIGTERM, signal.SIG_IGN)
                meter.flat("down", "failed")
            finally:
                stop(child)
    finally:
        os.close(timer)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, InvalidOperation, subprocess.TimeoutExpired):
        pass
