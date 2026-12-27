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
# What Vox does, as the square before the bars says it. The states: docs/call.md of lintel-vox.
SIGNS = {"idle": "", "working": "strip", "dropped": "warning", "failed": "needs-you"}
# The voice of the call: full at its loudest so far, in decibels, empty so far below that.
VOICE_LOUD, VOICE_RANGE = -24, 20
# A level stays as long as this, so that no line goes on and off three times in a second.
VOICE_STAYS = 340_000_000
# Its columns stay through the pauses between words.
VOICE_PAUSE = 700_000_000


def now():
    return time.clock_gettime_ns(CLOCK)


def fields(pairs):
    data = dict(pairs)
    # A Vox older than the states gives none, and one older than the voice no voice.
    if len(pairs) != len(data) or data.keys() | {"state", "voice"} != {"connected", "level", "state", "voice"}:
        raise ValueError
    return {"state": "idle", "voice": Decimal(0), **data}


def snapshot(line):
    data = json.loads(
        line.decode("utf-8"), object_pairs_hook=fields, parse_float=Decimal, parse_int=Decimal,
    )
    if type(data) is not dict or type(data["connected"]) is not bool:
        raise ValueError
    level, voice = data["level"], data["voice"]
    for part in level, voice:
        if type(part) is not Decimal or not part.is_finite() or not 0 <= part <= 1:
            raise ValueError
        if not data["connected"] and part != 0:
            raise ValueError
    if type(data["state"]) is not str or data["state"] not in SIGNS:
        raise ValueError
    # Validate exact tokens before rounding, so that subnormal speech stays above zero.
    return data["connected"], float(max(level, Decimal("0.001"))) if level else 0, float(voice), SIGNS[data["state"]]


def height(level):
    return max(1, min(100, round(100 * (20 * math.log10(level) - SOFT) / (LOUD - SOFT)))) if level else 0


class Voice:
    """How loud the voice of the call is, from 0 to 100, and None when it is not speaking."""

    def __init__(self):
        self.loud = VOICE_LOUD
        self.past = []
        self.now = self.until = 0

    def take(self, voice):
        if voice >= 0.001:
            loud = 20 * math.log10(voice)
            self.loud = max(self.loud, loud)
            self.now = max(1, round(100 * (1 - (self.loud - loud) / VOICE_RANGE)))
        else:
            self.now = 0

    def shown(self, at):
        if self.now:
            self.past.append((at, self.now))
            self.until = at + VOICE_PAUSE
        self.past = [(since, height) for since, height in self.past if at - since < VOICE_STAYS]
        return max((height for _, height in self.past), default=0) if at < self.until else None


class Meter:
    """Five bars, each the loudest moment of one interval, the newest at the right."""

    def __init__(self):
        self.last = None
        self.level = self.peak = 0
        self.levels = [0] * BARS
        self.draw_at = 0
        self.sign = ""
        self.voice = Voice()
        self.spoken = None

    def show(self, state):
        if (state, self.levels, self.sign, self.spoken) != self.last:
            frame = json.dumps({"state": state, "levels": self.levels, "sign": self.sign, "voice": self.spoken})
            self.last = None  # TERM during the write must not suppress the final down.
            os.write(1, (frame + "\n").encode("utf-8"))
            self.last = state, self.levels, self.sign, self.spoken

    def flat(self, state, sign=""):
        self.sign = sign
        self.level = self.peak = self.draw_at = 0
        self.levels = [0] * BARS
        self.voice, self.spoken = Voice(), None
        self.show(state)

    def moves(self):
        return bool(self.level or self.peak or any(self.levels) or self.spoken is not None)

    def sample(self, connected, level, voice, sign, at):
        if not connected:
            self.flat("idle", sign)
            return
        self.voice.take(voice)
        if (sign, self.voice.shown(at)) != (self.sign, self.spoken):
            self.sign, self.spoken = sign, self.voice.shown(at)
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
            self.spoken = self.voice.shown(at)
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
                connected, level, voice, sign = snapshot(line)
                if now() >= deadline:
                    return
                deadline = at + TIMEOUT
                meter.sample(connected, level, voice, sign, at)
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


def command():
    # A Vox older than the voice does not know the option and says so at once.
    usage = subprocess.run(
        ["lintel-vox-live", "--help"], stdin=subprocess.DEVNULL, capture_output=True, timeout=2, check=False,
    ).stdout
    return ["lintel-vox-live", "follow", *(["--voice"] if b"--voice" in usage else [])]


def main():
    stopping = False

    def defer_stop(signum, frame):
        nonlocal stopping
        stopping = True

    meter = Meter()
    meter.flat("down", "failed")
    program = command()
    timer = os.timerfd_create(CLOCK, flags=os.TFD_CLOEXEC)
    try:
        # A TERM during Popen must wait until we can reap the follower.
        signal.signal(signal.SIGTERM, defer_stop)
        child = subprocess.Popen(
            program,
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
