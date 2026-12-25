"""What waits for the Creator, the Operator's jobs, the teams at work and the work of the moment, for a lintel-bar listen source.

It reads the databases of the Operator and of lintel and what the running jobs write, never writes in them, and says a line
when what it says is new.
"""

import ctypes
import json
import os
import re
import select
import sqlite3
import struct
import time
from pathlib import Path

DATA = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
OPERATOR = DATA / "lintel-operator" / "conversation.db"
JOBS = OPERATOR.parent / "jobs"
PROJECTS = DATA / "lintel"
SERVED = Path(os.environ["XDG_RUNTIME_DIR"]) / "lintel"
FOLDERS = OPERATOR.parent, JOBS, PROJECTS, SERVED
GATHER, GATHER_WRITTEN = 0.3, 1.5
STEP = 10
WORDS, SENTENCE = 80, 240
TAIL = 1 << 20  # read of a file that a job had begun before
MODIFY, MOVED_FROM, MOVED_TO, CREATE, DELETE = 0x2, 0x40, 0x80, 0x100, 0x200
GONE = 0x2000 | 0x4000 | 0x8000  # unmounted, more events than it holds, the watch is over
MOVE_SELF, MASK_ADD = 0x800, 0x20000000
EVENT = struct.Struct("iIII")
libc = ctypes.CDLL(None, use_errno=True)


def since(ms):
    at = time.localtime(ms / 1000)
    return time.strftime("%H:%M" if at[:3] == time.localtime()[:3] else "%d %b %H:%M", at)


def short(line, most):
    return line if len(line) <= most else line[: most - 1].rsplit(" ", 1)[0] + "…"


def first_line(text):
    return short(next(iter(text.strip().splitlines()), ""), WORDS)


def last_sentence(text):
    """The last one outside of code, without the signs of Markdown."""
    text = re.sub(r"```.*?(```|\Z)", "", text, flags=re.S)
    lines = [line for line in text.splitlines() if re.search(r"\w", line)]
    if not lines:
        return ""
    line = re.sub(r"^\s*([#>]+|[-*+]|\d+\.)\s+", "", lines[-1])
    line = re.sub(r"\[([^]]*)\]\([^)]*\)", r"\1", line).replace("**", "").replace("`", "")
    return short(re.split(r"(?<=[.!?])\s+(?=[^\Wa-z])", " ".join(line.split()))[-1], SENTENCE)


def ask(path, *questions):
    db = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=1)
    db.row_factory = sqlite3.Row
    try:
        return [[dict(row) for row in db.execute(question)] for question in questions]
    finally:
        db.close()


def operator():
    needs, tries, jobs = ask(
        OPERATOR,
        "SELECT n, project, title FROM needs WHERE state = 'open' AND kind IN ('decide', 'do') ORDER BY n",
        "SELECT n, project, title FROM needs WHERE state = 'open' AND kind = 'try' ORDER BY asked DESC, n DESC",
        "SELECT n, iif(about = '', project, about) AS project, text, began FROM jobs WHERE state = 'running' ORDER BY n",
    )
    for job in jobs:
        job["text"] = first_line(job["text"])
    return {"count": len(needs), "rows": needs, "try": len(tries), "newest": tries[:5]}, jobs


def team(name):
    turns, = ask(
        PROJECTS / f"{name}.db",
        "SELECT tasks.id AS task, title, name AS seat, started FROM turns JOIN tasks ON tasks.id = turns.task"
        " JOIN seats ON seats.id = turns.seat WHERE ended < 0 ORDER BY turns.id",
    )
    for turn in turns:
        turn["project"] = name
    return turns


class Written:
    """What a job wrote, read on from where the last look ended."""

    def __init__(self, job):
        self.path, self.read, self.said = JOBS / f"job-{job}", None, ""

    def read_on(self):
        try:
            with open(self.path, "rb") as file:
                size = file.seek(0, os.SEEK_END)
                if self.read is None or self.read > size:
                    self.read = max(0, size - TAIL)
                file.seek(self.read)
                new = file.read(size - self.read)
        except OSError:
            return
        whole = new[: new.rfind(b"\n") + 1]
        self.read += len(whole)
        for line in reversed(whole.splitlines()):
            if sentence := self.sentence(line):
                self.said = sentence
                return

    @staticmethod
    def sentence(line):
        if b'"assistant"' not in line or b'"text"' not in line:
            return ""
        try:
            said = json.loads(line)
            if said["type"] != "assistant" or said.get("parent_tool_use_id"):
                return ""
            texts = [part["text"] for part in said["message"]["content"] if part["type"] == "text"]
        except (ValueError, KeyError, TypeError, AttributeError):
            return ""  # Also the first line, when it begins in its middle.
        return last_sentence(texts[-1]) if texts else ""


class Now:
    def __init__(self):
        self.nothing()
        self.teams = {}
        self.stale = set()
        self.said = None
        self.order, self.at, self.next = [], 0, 0

    def nothing(self):
        self.waits, self.jobs = {"count": 0, "rows": [], "try": 0, "newest": []}, []
        self.written = {}

    def touched(self, folder, name):
        if folder == OPERATOR.parent:
            self.stale |= {OPERATOR} if name.startswith(OPERATOR.name) else set()
        elif folder != JOBS:
            self.stale.add(PROJECTS / (name.removesuffix("-wal").removesuffix(".db").removesuffix(".sock") + ".db"))

    def everything(self):
        self.stale = {OPERATOR, *PROJECTS.glob("*.db")}

    @staticmethod
    def served(name):
        return (SERVED / f"{name}.sock").exists()

    def read(self):
        for path in list(self.stale):
            try:
                if path != OPERATOR:
                    if self.served(path.stem):
                        self.teams[path.stem] = team(path.stem)
                elif OPERATOR.exists():
                    self.waits, self.jobs = operator()
                    self.written = {job["n"]: self.written.get(job["n"]) or Written(job["n"]) for job in self.jobs}
                else:
                    self.nothing()
            except sqlite3.Error:
                continue  # What was known stays, and it is read again with the next change.
            self.stale.discard(path)
        self.teams = {name: turns for name, turns in self.teams.items() if self.served(name)}
        for written in self.written.values():
            written.read_on()

    def moments(self):
        """The running jobs and turns, each with its key, the newest first."""
        jobs = [
            (job["began"], ("", job["n"]), {
                "who": job["project"], "project": job["project"], "text": self.written[job["n"]].said or job["text"],
            }, "")
            for job in self.jobs
        ]
        turns = [
            (turn["started"], (name, turn["task"], turn["seat"]), {
                "who": f"{name}, {turn['seat']}", "project": name, "text": turn["title"],
            }, f"{turn['seat']}: ")
            for name, turns in self.teams.items() for turn in turns
        ]
        return [
            (key, {**row, "since": since(began)}, before)
            for began, key, row, before in sorted(jobs + turns, key=lambda moment: moment[:2], reverse=True)
        ]

    def moment(self):
        """One of them at a time; a new one comes at once."""
        moments = self.moments()
        order = [key for key, _, _ in moments]
        if order != self.order:
            self.order, self.at, self.next = order, 0, time.monotonic() + STEP
        elif len(order) > 1 and time.monotonic() >= self.next:
            self.at, self.next = (self.at + 1) % len(order), time.monotonic() + STEP
        line = ""
        if moments:
            _, row, before = moments[self.at]
            line = f"{row['project']}  {row['since']}  {before}{row['text']}"
        return {"count": len(moments), "line": line, "rows": [row for _, row, _ in moments]}

    def rest(self):
        """The milliseconds to the next step, None while there is nothing to step to."""
        return max(0, (self.next - time.monotonic()) * 1000) if len(self.order) > 1 else None

    def say(self):
        def shown(row, began, *keys):
            return {**{key: row[key] for key in keys}, "since": since(row[began])}

        at_work = {name: turns for name, turns in sorted(self.teams.items()) if turns}
        teams = [shown(turn, "started", "project", "task", "title", "seat") for turns in at_work.values() for turn in turns]
        line = json.dumps({
            "waits": self.waits,
            "jobs": {"count": len(self.jobs), "rows": [shown(job, "began", "project", "text") for job in self.jobs]},
            "teams": {"count": len(at_work), "rows": teams},
            "moment": self.moment(),
        })
        if line != self.said:
            os.write(1, line.encode() + b"\n")
            self.said = line


class Watch:
    def __init__(self):
        self.fd = libc.inotify_init1(os.O_CLOEXEC | os.O_NONBLOCK)
        if self.fd < 0:
            raise OSError(ctypes.get_errno(), "inotify")
        self.start()

    def add(self, folder, mask):
        return libc.inotify_add_watch(self.fd, os.fsencode(folder), mask)

    def follow(self, folder):
        return self.add(folder, MODIFY | MOVED_FROM | MOVED_TO | CREATE | DELETE | MOVE_SELF)

    def start(self):
        """Follows each folder, or the one it will be made in."""
        self.folders, self.parents = {}, {}
        for folder in FOLDERS:
            wd = self.follow(folder)
            if wd < 0:
                parent = self.add(folder.parent, CREATE | MOVED_TO | MASK_ADD)
                if parent < 0:
                    raise OSError(ctypes.get_errno(), "inotify", str(folder.parent))
                self.parents.setdefault(parent, set()).add(folder.name)
                wd = self.follow(folder)  # It may have been made meanwhile.
            if wd >= 0:
                self.folders[wd] = folder

    def changes(self):
        """The files that changed, each with its folder, and whether the folders must be followed anew."""
        names, anew = set(), False
        while True:
            try:
                data = os.read(self.fd, 65536)
            except BlockingIOError:
                return names, anew
            at = 0
            while at < len(data):
                wd, mask, _, size = EVENT.unpack_from(data, at)
                at += EVENT.size + size
                name = os.fsdecode(data[at - size : at].rstrip(b"\0"))
                folder = self.folders.get(wd)
                if folder and (folder == JOBS or name.endswith((".db", ".db-wal", ".sock"))):
                    names.add((folder, name))
                anew |= bool(mask & GONE and (wd < 0 or wd in self.folders))
                anew |= bool(mask & MOVE_SELF and wd in self.folders) or name in self.parents.get(wd, ())


def main():
    watch, now = Watch(), Now()
    now.everything()
    now.read()
    now.say()
    poll = select.poll()
    poll.register(watch.fd, select.POLLIN)
    poll.register(1, 0)
    while 1 not in dict(poll.poll(now.rest())):
        names, anew = watch.changes()
        if names or anew:
            time.sleep(GATHER if anew or any(folder != JOBS for folder, _ in names) else GATHER_WRITTEN)
            more, again = watch.changes()
            for folder, name in names | more:
                now.touched(folder, name)
            if anew or again:
                watch.start()
                now.everything()
            now.read()
        elif now.rest() != 0:
            continue
        now.say()


if __name__ == "__main__":
    try:
        main()
    except (BrokenPipeError, KeyboardInterrupt):
        pass
