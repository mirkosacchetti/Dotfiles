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
CELLS = 6


def now():
    return time.clock_gettime_ns(CLOCK)


def fields(pairs):
    if len(pairs) != 2 or {key for key, _ in pairs} != {"connected", "level"}:
        raise ValueError
    return dict(pairs)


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
    # Validate exact tokens before rounding, keeping subnormal speech in the first cell.
    return data["connected"], float(max(level, Decimal("0.001"))) if level else 0


class Meter:
    def __init__(self):
        self.last = None
        self.peak = 0
        self.draw_at = 0

    def show(self, state, bars=""):
        if (state, bars) != self.last:
            frame = json.dumps({"state": state, "bars": bars}, ensure_ascii=False)
            self.last = None  # TERM during the write must not suppress the final down.
            os.write(1, (frame + "\n").encode("utf-8"))
            self.last = state, bars

    def sample(self, connected, level):
        if level == 0:
            self.peak = self.draw_at = 0
            if connected:
                self.show("live", "·" * CELLS)
            else:
                self.show("idle")
        else:
            self.peak = max(self.peak, level)

    def draw(self, at):
        if self.peak and at >= self.draw_at:
            # Eight dB per cell, with one lit cell even for very soft speech.
            count = max(1, CELLS + math.ceil(20 * math.log10(self.peak) / 8))
            self.show("live", "▮" * count + "·" * (CELLS - count))
            self.peak = 0
            self.draw_at = at + INTERVAL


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
        wake = min(deadline, meter.draw_at) if meter.peak else deadline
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
                connected, level = snapshot(line)
                if now() >= deadline:
                    return
                deadline = at + TIMEOUT
                meter.sample(connected, level)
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
    meter.show("down")
    timer = os.timerfd_create(CLOCK, flags=os.TFD_CLOEXEC)
    try:
        # A TERM during Popen must wait until we can reap the follower.
        signal.signal(signal.SIGTERM, defer_stop)
        child = subprocess.Popen(
            ["lintel-vox", "follow"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        )
        try:
            signal.signal(signal.SIGTERM, terminate)
            if not stopping:
                follow(child, timer, meter)
        finally:
            try:
                signal.signal(signal.SIGTERM, signal.SIG_IGN)
                meter.show("down")
            finally:
                stop(child)
    finally:
        os.close(timer)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, InvalidOperation, subprocess.TimeoutExpired):
        pass
