"""What waits for the Creator, the Operator's jobs and the teams at work, for a lintel-bar listen source.

It reads the databases of the Operator and of lintel, never writes in them, and says a line when what it says is new.
"""

import ctypes
import json
import os
import select
import sqlite3
import struct
import time
from pathlib import Path

DATA = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
OPERATOR = DATA / "lintel-operator" / "conversation.db"
PROJECTS = DATA / "lintel"
SERVED = Path(os.environ["XDG_RUNTIME_DIR"]) / "lintel"
FOLDERS = OPERATOR.parent, PROJECTS, SERVED
GATHER = 0.3
WORDS = 80
MODIFY, MOVED_FROM, MOVED_TO, CREATE, DELETE = 0x2, 0x40, 0x80, 0x100, 0x200
GONE = 0x2000 | 0x4000 | 0x8000  # unmounted, more events than it holds, the watch is over
MOVE_SELF = 0x800
EVENT = struct.Struct("iIII")
libc = ctypes.CDLL(None, use_errno=True)


def since(ms):
    at = time.localtime(ms / 1000)
    return time.strftime("%H:%M" if at[:3] == time.localtime()[:3] else "%d %b %H:%M", at)


def first_line(text):
    line = next(iter(text.strip().splitlines()), "")
    return line if len(line) <= WORDS else line[: WORDS - 1].rsplit(" ", 1)[0] + "…"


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
        "SELECT iif(about = '', project, about) AS project, text, began FROM jobs WHERE state = 'running' ORDER BY n",
    )
    rows = [{"project": job["project"], "text": first_line(job["text"]), "since": since(job["began"])} for job in jobs]
    return {
        "waits": {"count": len(needs), "rows": needs, "try": len(tries), "newest": tries[:5]},
        "jobs": {"count": len(rows), "rows": rows},
    }


def team(name):
    turns, = ask(
        PROJECTS / f"{name}.db",
        "SELECT tasks.id AS task, title, name AS seat, started FROM turns JOIN tasks ON tasks.id = turns.task"
        " JOIN seats ON seats.id = turns.seat WHERE ended < 0 ORDER BY turns.id",
    )
    for turn in turns:
        turn.update(project=name, since=since(turn.pop("started")))
    return turns


class Now:
    def __init__(self):
        self.own = {"waits": {"count": 0, "rows": [], "try": 0, "newest": []}, "jobs": {"count": 0, "rows": []}}
        self.teams = {}
        self.stale = set()
        self.said = None

    def touched(self, name):
        self.stale.add(name.removesuffix("-wal").removesuffix(".db").removesuffix(".sock"))

    def everything(self):
        self.stale = {OPERATOR.stem, *(path.stem for path in PROJECTS.glob("*.db"))}

    def read(self):
        for name in sorted(self.stale):
            try:
                if name == OPERATOR.stem:
                    self.own = operator() if OPERATOR.exists() else self.own
                elif (SERVED / f"{name}.sock").exists():
                    self.teams[name] = team(name)
            except sqlite3.Error:
                continue  # What was known stays, and it is read again with the next change.
            self.stale.discard(name)
        self.teams = {name: turns for name, turns in self.teams.items() if (SERVED / f"{name}.sock").exists()}

    def say(self):
        at_work = {name: turns for name, turns in sorted(self.teams.items()) if turns}
        rows = [turn for turns in at_work.values() for turn in turns]
        line = json.dumps({**self.own, "teams": {"count": len(at_work), "rows": rows}})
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
        self.folders, self.parents = set(), {}
        for folder in FOLDERS:
            wd = self.follow(folder)
            if wd < 0:
                parent = self.add(folder.parent, CREATE | MOVED_TO)
                if parent < 0:
                    raise OSError(ctypes.get_errno(), "inotify", str(folder.parent))
                self.parents.setdefault(parent, set()).add(folder.name)
                wd = self.follow(folder)  # It may have been made meanwhile.
            if wd >= 0:
                self.folders.add(wd)

    def changes(self):
        """The files that changed, and whether the folders must be followed anew."""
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
                if wd in self.folders and name.endswith((".db", ".db-wal", ".sock")):
                    names.add(name)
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
    while 1 not in dict(poll.poll()):
        names, anew = watch.changes()
        if not names and not anew:
            continue
        time.sleep(GATHER)
        more, again = watch.changes()
        for name in names | more:
            now.touched(name)
        if anew or again:
            watch.start()
            now.everything()
        now.read()
        now.say()


if __name__ == "__main__":
    try:
        main()
    except (BrokenPipeError, KeyboardInterrupt):
        pass
