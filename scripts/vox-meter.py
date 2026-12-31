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
COLUMNS = 5
# The levels Vox gives of speech, in decibels: nothing up to the first, a full column from the second.
SOFT, LOUD = -30, -6
STATES = {"idle", "working", "dropped", "failed"}
# What --sides adds, all or nothing. Without it a loss is taken as the Creator's.
SIDES = {"calling", "faults", "end"}
FAULTS = {"answer", "microphone", "sentence"}
# The voice of the call: full at its loudest so far, in decibels, empty so far below that.
VOICE_LOUD, VOICE_RANGE = -24, 20
# A figure stays as long as this, so that no dot goes on and off three times in a second.
VOICE_STAYS = 400_000_000
# It stays through the pauses between words.
VOICE_PAUSE = 700_000_000
# The rows of the figure light one by one from the feet while a call starts, and go gray so at its end.
RISE, FALL = 400_000_000, 1_000_000_000 // 6


def now():
    return time.clock_gettime_ns(CLOCK)


def fields(pairs):
    data = dict(pairs)
    told = data.keys() & SIDES
    # A Vox older than the states gives none, and one older than the voice no voice.
    if len(pairs) != len(data) or (data.keys() - told) | {"state", "voice"} != {"connected", "level", "state", "voice"}:
        raise ValueError
    if told and (told != SIDES or type(data["faults"]) is not list):
        raise ValueError
    return {"state": "idle", "voice": Decimal(0), "calling": False, "faults": None, "end": "", **data}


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
    if type(data["state"]) is not str or data["state"] not in STATES:
        raise ValueError
    calling, faults, end = data["calling"], data["faults"], data["end"]
    if type(calling) is not bool or type(end) is not str or end not in {"", "wanted", "broken"}:
        raise ValueError
    if any(type(fault) is not str or fault not in FAULTS for fault in faults or []):
        raise ValueError
    # Validate exact tokens before rounding, so that subnormal speech stays above zero.
    level = float(max(level, Decimal("0.001"))) if level else 0
    return data["connected"], level, float(voice), data["state"], (calling, faults, end)


def height(level):
    return max(1, min(100, round(100 * (20 * math.log10(level) - SOFT) / (LOUD - SOFT)))) if level else 0


class Voice:
    """How loud the voice of the call is, from 0 to 100, and None when it is not speaking."""

    def __init__(self):
        self.loud = VOICE_LOUD
        self.past = []
        self.now = self.until = self.next = 0
        self.level = None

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
        if at >= self.until:
            self.level = None
        elif self.level is None or at >= self.next:
            self.level = max((height for _, height in self.past), default=0)
            self.next = at + VOICE_STAYS
        return self.level


def sides(connected, state, facts, levels, voice, rows):
    calling, faults, end = facts
    if state == "failed" or connected is False and end == "broken":
        return ["problem", "problem"]
    if connected is None:
        return ["unknown", "unknown"]
    if not connected:
        return ["free", rows or "free"]
    if calling:
        return ["free", rows]
    if faults is None:
        faults = ["sentence"] if state == "dropped" else []
    own = "problem" if {"sentence", "microphone"} & set(faults) else levels if any(levels) else "here"
    other = voice if voice is not None else "work" if state == "working" else "here"
    if "answer" in faults:
        other = "problem"
    return [own, other]


class Meter:
    def __init__(self):
        self.last = None
        self.reset()

    def reset(self):
        self.connected = None
        self.state = "idle"
        self.facts = False, None, ""
        self.level = self.peak = 0
        self.levels = [0] * COLUMNS
        self.draw_at = self.end_at = self.call_at = 0
        self.voice = Voice()
        self.spoken = None

    def show(self, state, call):
        frame = json.dumps({"state": state, "call": call})
        if frame != self.last:
            self.last = None  # TERM during the write must not suppress the final down.
            os.write(1, (frame + "\n").encode("utf-8"))
            self.last = frame

    def down(self):
        self.reset()
        self.show("down", sides(None, self.state, self.facts, self.levels, None, None))

    def sample(self, connected, level, voice, state, facts, at):
        if not connected:
            end = at + 5 * FALL if self.connected else self.end_at
            self.reset()
            self.end_at = 0 if state == "failed" or facts[2] == "broken" else end
        elif facts[0] and not self.facts[0]:
            self.call_at = at
        if self.facts[0] and not facts[0]:
            self.draw_at = 0
        self.connected, self.state, self.facts = connected, state, facts
        self.level = level
        self.peak = max(self.peak, level)
        self.voice.take(voice)
        if not connected or self.spoken is None and self.voice.now:
            self.draw_at = 0
        self.draw(at)

    def draw(self, at):
        rows = None
        if not self.connected:
            self.draw_at = 0
            if at < self.end_at:
                left = -((at - self.end_at) // FALL)
                rows = [0, left]
                self.draw_at = self.end_at - (left - 1) * FALL
        elif self.facts[0]:
            step = (at - self.call_at) // RISE
            rows = [5 - step % 6, 5]
            self.draw_at = self.call_at + (step + 1) * RISE
        elif at >= self.draw_at:
            # Vox writes only what changes: a level holds until the next one.
            self.levels = [*self.levels[1:], height(max(self.level, self.peak))]
            self.peak = 0
            self.spoken = self.voice.shown(at)
            moving = any(self.levels) or self.spoken is not None
            self.draw_at = at + INTERVAL if moving else 0
        self.show("live" if self.connected else "idle",
                  sides(self.connected, self.state, self.facts, self.levels, self.spoken, rows))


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
        wake = min(deadline, meter.draw_at) if meter.draw_at else deadline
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
                connected, level, voice, state, facts = snapshot(line)
                if now() >= deadline:
                    return
                deadline = at + TIMEOUT
                meter.sample(connected, level, voice, state, facts, at)
        at = now()
        if at >= deadline:
            return
        if meter.draw_at and at >= meter.draw_at:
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
    # A Vox older than an option does not name it here, and would refuse it.
    usage = subprocess.run(
        ["lintel-vox-live", "--help"], stdin=subprocess.DEVNULL, capture_output=True, timeout=2, check=False,
    ).stdout
    options = [name for name in ("--voice", "--sides") if name.encode() in usage]
    return ["lintel-vox-live", "follow", *options]


def main():
    stopping = False

    def defer_stop(signum, frame):
        nonlocal stopping
        stopping = True

    meter = Meter()
    meter.down()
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
                meter.down()
            finally:
                stop(child)
    finally:
        os.close(timer)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, InvalidOperation, subprocess.TimeoutExpired):
        pass
