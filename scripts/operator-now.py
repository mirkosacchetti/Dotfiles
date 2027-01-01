"""What waits for the Creator, the Operator's jobs and the teams at work, for a lintel-bar listen source.

It reads the databases of the Operator and of lintel, never writes in them, and says a line when
what it says is new.
"""

import ctypes
import json
import os
import re
import select
import sqlite3
import struct
import subprocess
import time
from pathlib import Path

DATA = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
OPERATOR = DATA / "lintel-operator" / "conversation.db"
PROJECTS = DATA / "lintel"
SERVED = Path(os.environ["XDG_RUNTIME_DIR"]) / "lintel"
FOLDERS = OPERATOR.parent, PROJECTS, SERVED
GATHER = 0.3
WORDS = 80
PAUSED = {
    "loaded": {"disabled", "linked", "linked-runtime", "static", "indirect", "generated", "transient"},
    "masked": {"masked", "masked-runtime"},
    "not-found": {"", "not-found"},
}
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


def ask(path, *questions):
    db = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=1)
    db.row_factory = sqlite3.Row
    try:
        return [[dict(row) for row in db.execute(question)] for question in questions]
    finally:
        db.close()


def project(name):
    if not name or name == "general" or not re.fullmatch("[a-z0-9][a-z0-9_-]*", name):
        return False
    if (PROJECTS / f"{name}.db").is_file():
        return True
    try:
        return os.path.isdir((PROJECTS / "folders" / name).read_bytes())
    except OSError:
        return False


def paused(names):
    wanted = {f"lintel-{name}.service": name for name in names if project(name)}
    if not wanted:
        return set()
    args = ["systemctl", "--user", "show", "--all", "--property=Id,ActiveState,SubState,LoadState,UnitFileState", *wanted]
    try:
        reply = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=0.5)
    except (OSError, subprocess.TimeoutExpired, UnicodeError):
        return set()
    if reply.returncode not in (0, 4):
        return set()
    found, missing = set(), False
    for block in reply.stdout.strip().split("\n\n"):
        fields = {}
        for line in block.split("\n"):
            key, sep, value = line.partition("=")
            if not sep or key in fields:
                return set()
            fields[key] = value
        name = wanted.pop(fields.get("Id"), None)
        if not name:
            return set()
        load = fields.get("LoadState")
        missing |= load == "not-found"
        if fields.get("ActiveState") == "inactive" and fields.get("SubState") == "dead":
            if fields.get("UnitFileState", "") in PAUSED.get(load, ()):
                found.add(name)
    return found if reply.returncode == 0 or missing else set()


def operator():
    [[known]] = ask(OPERATOR, "SELECT count(*) AS research FROM pragma_table_info('jobs') WHERE name = 'research'")
    name = "iif(research AND about = '', 'research', iif(about = '', project, about))" if known["research"] else "iif(about = '', project, about)"
    needs, tries, jobs = ask(
        OPERATOR,
        "SELECT n, project, title FROM needs WHERE state = 'open' AND kind IN ('decide', 'do') ORDER BY n",
        "SELECT n, project, title FROM needs WHERE state = 'open' AND kind = 'try' ORDER BY asked DESC, n DESC",
        f"SELECT n, {name} AS project, text, began FROM jobs WHERE state = 'running' ORDER BY n",
    )
    hidden = paused({row["project"] for row in needs + tries})
    needs = [row for row in needs if row["project"] not in hidden]
    tries = [row for row in tries if row["project"] not in hidden]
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


class Now:
    def __init__(self):
        self.nothing()
        self.teams = {}
        self.stale = set()
        self.said = None

    def nothing(self):
        self.waits, self.jobs = {"count": 0, "rows": [], "try": 0, "newest": []}, []

    def touched(self, folder, name):
        if folder == OPERATOR.parent:
            self.stale |= {OPERATOR} if name.startswith(OPERATOR.name) else set()
        else:
            if folder == SERVED and name.endswith(".sock"):
                self.stale.add(OPERATOR)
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
                else:
                    self.nothing()
            except sqlite3.Error:
                continue  # What was known stays, and it is read again with the next change.
            self.stale.discard(path)
        self.teams = {name: turns for name, turns in self.teams.items() if self.served(name)}

    def say(self):
        def shown(row, began, *keys):
            return {**{key: row[key] for key in keys}, "since": since(row[began])}

        at_work = {name: turns for name, turns in sorted(self.teams.items()) if turns}
        teams = [shown(turn, "started", "project", "task", "title", "seat") for turns in at_work.values() for turn in turns]
        line = json.dumps({
            "waits": self.waits,
            "jobs": {"count": len(self.jobs), "rows": [shown(job, "began", "project", "text") for job in self.jobs]},
            "teams": {"count": len(at_work), "rows": teams},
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
                if folder and name.endswith((".db", ".db-wal", ".sock")):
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
    while 1 not in dict(poll.poll()):
        names, anew = watch.changes()
        if not names and not anew:
            continue
        time.sleep(GATHER)
        more, again = watch.changes()
        for folder, name in names | more:
            now.touched(folder, name)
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
