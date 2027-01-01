#!/usr/bin/python3
"""Tests of what the Operator's bar shows, on databases made here: operator_now_test.py"""

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

SCRIPT = Path(__file__).with_name("operator-now.py")
RUNNING = -62135596800000


def ms(clock, days=0):
    today = time.strftime("%Y-%m-%d", time.localtime(time.time() - days * 86400))
    return int(time.mktime(time.strptime(f"{today} {clock}", "%Y-%m-%d %H:%M"))) * 1000


def unit(name, active="inactive", sub="dead", load="loaded", file="disabled"):
    return (f"Id=lintel-{name}.service\nActiveState={active}\nSubState={sub}\n"
            f"LoadState={load}\nUnitFileState={file}\n\n")


class Now(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.data, self.run = self.root / "data", self.root / "run"
        (self.data / "lintel-operator").mkdir(parents=True)
        (self.data / "lintel").mkdir()
        self.run.mkdir()
        self.asked = self.run / "asked"
        self.systemctl("")
        self.opened = []
        self.addCleanup(lambda: [db.close() for db in self.opened])

    def database(self, place, schema):
        db = sqlite3.connect(self.data / place, autocommit=True)
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript(schema)
        self.opened.append(db)
        return db

    def operator(self):
        return self.database("lintel-operator/conversation.db", """
            CREATE TABLE needs (n INTEGER PRIMARY KEY, kind TEXT, project TEXT, title TEXT, asked INTEGER, state TEXT);
            CREATE TABLE jobs (n INTEGER PRIMARY KEY, project TEXT, about TEXT, text TEXT, state TEXT, began INTEGER);""")

    def project(self, name, served=True):
        db = self.database(f"lintel/{name}.db", """
            CREATE TABLE tasks (id INTEGER PRIMARY KEY, title TEXT);
            CREATE TABLE seats (id INTEGER PRIMARY KEY, name TEXT);
            CREATE TABLE turns (id INTEGER PRIMARY KEY, task INTEGER, seat INTEGER, started INTEGER, ended INTEGER);
            INSERT INTO tasks VALUES (7, 'Paint the door'), (8, 'Count the keys');
            INSERT INTO seats VALUES (1, 'painter'), (2, 'counter');""")
        if served:
            self.serve(name)
        return db

    def serve(self, name):
        (self.run / "lintel").mkdir(exist_ok=True)
        (self.run / "lintel" / f"{name}.sock").touch()

    def systemctl(self, reply, end="exit 0"):
        command = self.root / "systemctl"
        command.write_text('#!/bin/sh\necho "$@" >> "$XDG_RUNTIME_DIR/asked"\n'
                           f"printf '%s' '{reply}'\n{end}\n")
        command.chmod(0o755)

    def start(self):
        env = {**os.environ, "PATH": str(self.root), "XDG_DATA_HOME": str(self.data), "XDG_RUNTIME_DIR": str(self.run)}
        child = subprocess.Popen([sys.executable, "-IB", SCRIPT], env=env, stdout=subprocess.PIPE)
        os.set_blocking(child.stdout.fileno(), False)
        self.addCleanup(lambda: (child.stdout.close(), child.kill(), child.wait()))
        self.child = child
        return self.next()

    def lines(self, wait):
        time.sleep(wait)
        return [json.loads(line) for line in (self.child.stdout.read() or b"").splitlines()]

    def next(self):
        for _ in range(60):
            if lines := self.lines(0.1):
                self.assertEqual(len(lines), 1)
                return lines[0]
        self.fail("no line in 6 seconds")

    def test_nothing_there_is_three_zeros(self):
        said = self.start()
        self.assertEqual([said[name]["count"] for name in ("waits", "jobs", "teams")], [0, 0, 0])

    def test_open_points_to_answer_are_counted_and_the_newest_five_to_try_are_named(self):
        db = self.operator()
        db.execute("INSERT INTO needs VALUES (3, 'decide', 'door', 'Red or blue', 5, 'open')")
        db.execute("INSERT INTO needs VALUES (4, 'do', 'keys', 'Turn the key', 6, 'open')")
        db.execute("INSERT INTO needs VALUES (5, 'decide', 'keys', 'Old', 7, 'answered')")
        for n in range(10, 17):
            db.execute("INSERT INTO needs VALUES (?, 'try', 'door', ?, ?, 'open')", (n, f"Try {n}", n))
        waits = self.start()["waits"]
        self.assertEqual(waits["count"], 2)
        self.assertEqual(waits["rows"], [
            {"n": 3, "project": "door", "title": "Red or blue"}, {"n": 4, "project": "keys", "title": "Turn the key"}])
        self.assertEqual((waits["try"], [row["n"] for row in waits["newest"]]), (7, [16, 15, 14, 13, 12]))

    def test_paused_projects_are_left_out_before_counting_and_taking_the_newest_five(self):
        db = self.operator()
        self.project("door", served=False)
        self.project("bell", served=False)
        folders = self.data / "lintel/folders"
        folders.mkdir()
        (folders / "keys").write_text(str(self.root))
        db.execute("INSERT INTO needs VALUES (1, 'decide', 'door', 'Colour', 1, 'open')")
        db.execute("INSERT INTO needs VALUES (2, 'do', 'keys', 'Count', 2, 'open')")
        for n, name in enumerate(["general"] * 5 + ["keys", "door", "bell"], 3):
            db.execute("INSERT INTO needs VALUES (?, 'try', ?, 'Look', ?, 'open')", (n, name, n))
        self.systemctl(unit("door") + unit("keys", load="not-found", file="") + unit("bell", file="linked"), "exit 4")
        waits = self.start()["waits"]
        self.assertEqual((waits["count"], waits["rows"]), (0, []))
        self.assertEqual((waits["try"], [row["n"] for row in waits["newest"]]), (5, [7, 6, 5, 4, 3]))
        call, = self.asked.read_text().splitlines()
        self.assertEqual(call.split()[:4], [
            "--user", "show", "--all", "--property=Id,ActiveState,SubState,LoadState,UnitFileState"])
        self.assertCountEqual(call.split()[4:], ["lintel-door.service", "lintel-keys.service", "lintel-bell.service"])

    def test_enabled_failed_and_restarting_projects_still_wait(self):
        db = self.operator()
        for name in ("door", "keys", "bell", "lock"):
            self.project(name, served=False)
            db.execute("INSERT INTO needs VALUES (NULL, 'do', ?, 'Look', 1, 'open')", (name,))
        self.systemctl(unit("door", file="enabled") + unit("keys", "failed", "failed")
                       + unit("bell", "activating", "auto-restart") + unit("lock", load="masked", file="masked"))
        waits = self.start()["waits"]
        self.assertEqual([row["project"] for row in waits["rows"]], ["door", "keys", "bell"])

    def test_only_open_points_of_lintel_projects_ask_systemctl(self):
        db = self.operator()
        for name in ("general", "Door", "done"):
            self.project(name, served=False)
        folders = self.data / "lintel/folders"
        folders.mkdir()
        (folders / "gone").write_text(str(self.root / "missing"))
        db.execute("INSERT INTO needs VALUES (1, 'do', 'done', 'Look', 1, 'answered')")
        for name in ("general", "", "Door", "gone", "lintel-book"):
            db.execute("INSERT INTO needs VALUES (NULL, 'do', ?, 'Look', 1, 'open')", (name,))
        self.assertEqual(self.start()["waits"]["count"], 5)
        self.assertFalse(self.asked.exists())

    def test_in_doubt_the_point_stays(self):
        self.project("door", served=False)
        self.operator().execute("INSERT INTO needs VALUES (1, 'do', 'door', 'Knock', 1, 'open')")
        door = unit("door")
        for reply, end in ((door, "exit 1"), (door, "exit 4"), (door, "exec /bin/sleep 10"),
                           (door + "bad line", "exit 0"), ("SubState=dead\n" + door, "exit 0"),
                           (door + unit("keys"), "exit 0"), (door + door, "exit 0")):
            with self.subTest(reply=reply, end=end):
                self.systemctl(reply, end)
                self.assertEqual(self.start()["waits"]["count"], 1)
                self.asked.unlink()
        (self.root / "systemctl").unlink()
        self.assertEqual(self.start()["waits"]["count"], 1)

    def test_a_socket_brings_the_point_back_until_it_goes_again(self):
        self.project("door", served=False)
        (self.run / "lintel").mkdir()
        self.operator().execute("INSERT INTO needs VALUES (1, 'do', 'door', 'Knock', 1, 'open')")
        self.systemctl(unit("door"))
        self.assertEqual(self.start()["waits"]["count"], 0)
        self.systemctl(unit("door", "active", "running"))
        self.serve("door")
        self.assertEqual(self.next()["waits"]["count"], 1)
        self.systemctl(unit("door"))
        (self.run / "lintel/door.sock").unlink()
        self.assertEqual(self.next()["waits"]["count"], 0)

    def test_a_running_job_has_its_project_its_first_line_and_its_time(self):
        db = self.operator()
        db.execute("INSERT INTO jobs VALUES (1, 'door', 'keys', ?, 'running', ?)", ("\n  Count them\nall", ms("09:05")))
        db.execute("INSERT INTO jobs VALUES (2, 'door', '', ?, 'running', ?)", ("long " * 60, ms("08:00", days=2)))
        db.execute("INSERT INTO jobs VALUES (3, 'door', 'door', 'Over', 'done', 1)")
        jobs = self.start()["jobs"]
        day = time.strftime("%d %b", time.localtime(ms("08:00", days=2) / 1000))
        self.assertEqual(jobs["count"], 2)
        self.assertEqual(jobs["rows"][0], {"project": "keys", "text": "Count them", "since": "09:05"})
        self.assertEqual((jobs["rows"][1]["project"], jobs["rows"][1]["since"]), ("door", f"{day} 08:00"))
        self.assertLessEqual(len(jobs["rows"][1]["text"]), 100)
        self.assertTrue(jobs["rows"][1]["text"].endswith("long…"))

    def test_a_team_is_a_served_project_with_a_running_turn(self):
        for name, served in (("door", True), ("asleep", True), ("left", False)):
            db = self.project(name, served)
            db.execute("INSERT INTO turns VALUES (1, 7, 1, ?, ?)", (ms("09:05"), 5 if name == "asleep" else RUNNING))
            if name == "door":
                db.execute("INSERT INTO turns VALUES (2, 8, 2, ?, ?)", (ms("09:10"), RUNNING))
        (self.data / "lintel" / "door.db.before-paint").write_text("not a database")
        teams = self.start()["teams"]
        self.assertEqual(teams["count"], 1)
        self.assertEqual(teams["rows"], [
            {"project": "door", "task": 7, "title": "Paint the door", "seat": "painter", "since": "09:05"},
            {"project": "door", "task": 8, "title": "Count the keys", "seat": "counter", "since": "09:10"}])

    def test_a_burst_is_one_line_and_what_shows_nothing_new_is_none(self):
        db = self.operator()
        self.start()
        for n in range(5):
            db.execute("INSERT INTO needs VALUES (?, 'do', 'door', 'Knock', 1, 'open')", (n,))
        lines = self.lines(1)
        self.assertEqual([line["waits"]["count"] for line in lines], [5])
        db.execute("INSERT INTO needs VALUES (9, 'do', 'door', 'Past', 1, 'dropped')")
        self.assertEqual(self.lines(1), [])

    def test_a_project_served_and_a_folder_made_after_the_start_are_seen(self):
        db = self.project("door", served=False)
        db.execute("INSERT INTO turns VALUES (1, 7, 1, ?, ?)", (ms("09:05"), RUNNING))
        self.assertEqual(self.start()["teams"]["count"], 0)
        self.serve("door")
        self.assertEqual(self.next()["teams"]["count"], 1)
        (self.run / "lintel" / "door.sock").unlink()
        self.assertEqual(self.next()["teams"]["count"], 0)
        (self.run / "lintel").rmdir()
        self.serve("door")
        self.assertEqual(self.next()["teams"]["count"], 1)

    def test_a_database_that_cannot_be_read_now_keeps_what_was_said(self):
        db = self.project("door")
        db.execute("INSERT INTO turns VALUES (1, 7, 1, ?, ?)", (ms("09:05"), RUNNING))
        self.assertEqual(self.start()["teams"]["count"], 1)
        db.execute("ALTER TABLE tasks RENAME TO gone")
        self.assertEqual(self.lines(1), [])

    def test_a_project_with_the_name_of_the_operators_database_is_a_team(self):
        own = self.operator()
        db = self.project("conversation")
        db.execute("INSERT INTO turns VALUES (1, 7, 1, ?, ?)", (ms("09:05"), RUNNING))
        self.assertEqual(self.start()["teams"]["rows"][0]["project"], "conversation")
        own.execute("INSERT INTO needs VALUES (1, 'do', 'door', 'Knock', 1, 'open')")
        said = self.next()
        self.assertEqual((said["waits"]["count"], said["teams"]["count"]), (1, 1))
        db.execute("INSERT INTO turns VALUES (2, 8, 2, ?, ?)", (ms("09:10"), RUNNING))
        self.assertEqual(len(self.next()["teams"]["rows"]), 2)

    def test_without_the_operators_database_nothing_waits_until_there_is_one_again(self):
        self.operator().execute("INSERT INTO needs VALUES (1, 'do', 'door', 'Knock', 1, 'open')")
        self.assertEqual(self.start()["waits"]["count"], 1)
        self.opened.pop().close()
        for path in (self.data / "lintel-operator").glob("conversation.db*"):
            path.unlink()
        self.assertEqual(self.next()["waits"]["count"], 0)
        self.operator().execute("INSERT INTO needs VALUES (2, 'do', 'door', 'Knock', 1, 'open')")
        self.assertEqual(self.next()["waits"]["count"], 1)

    def test_it_ends_with_the_one_who_reads_and_writes_in_no_database(self):
        db = self.operator()
        before = (self.data / "lintel-operator/conversation.db").read_bytes()
        self.start()
        db.execute("INSERT INTO needs VALUES (1, 'do', 'door', 'Knock', 1, 'open')")
        self.next()
        self.assertEqual((self.data / "lintel-operator/conversation.db").read_bytes(), before)
        self.child.stdout.close()
        self.child.wait(timeout=2)


if __name__ == "__main__":
    unittest.main()
