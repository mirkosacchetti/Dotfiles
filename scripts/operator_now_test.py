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


class Now(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.data, self.run = self.root / "data", self.root / "run"
        (self.data / "lintel-operator").mkdir(parents=True)
        (self.data / "lintel").mkdir()
        self.run.mkdir()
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

    def start(self):
        env = {**os.environ, "XDG_DATA_HOME": str(self.data), "XDG_RUNTIME_DIR": str(self.run)}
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

    def write(self, job, *said, end="\n", **more):
        """What a job wrote, and its tools, as one line of its file."""
        content = [{"type": "text", "text": text} for text in said] or [{"type": "tool_use", "input": {"text": "no"}}]
        with open(self.data / "lintel-operator/jobs" / f"job-{job}", "a") as file:
            file.write(json.dumps({"type": "assistant", "message": {"content": content}, **more}, separators=(",", ":")) + end)

    def working(self, *jobs):
        (self.data / "lintel-operator/jobs").mkdir()
        db = self.operator()
        for n, clock in jobs:
            db.execute("INSERT INTO jobs VALUES (?, 'door', '', ?, 'running', ?)", (n, f"Job {n}\nall of it", ms(clock)))
        return db

    def test_the_moment_is_the_last_sentence_of_a_job_or_its_first_line(self):
        db = self.working((1, "09:05"), (2, "09:01"))
        self.write(1, "I look at it. Then I paint.", "- The **door** is `red` now. It dries, e.g. in the sun.\n\n```\n")
        self.write(1)
        moment = self.start()["moment"]
        self.assertEqual(moment["count"], 2)
        self.assertEqual(moment["rows"], [
            {"who": "door", "project": "door", "text": "It dries, e.g. in the sun.", "since": "09:05"},
            {"who": "door", "project": "door", "text": "Job 2", "since": "09:01"}])
        self.assertEqual(moment["line"], "door  09:05  It dries, e.g. in the sun.")
        db.execute("UPDATE jobs SET state = 'done'")
        self.assertEqual(self.next()["moment"], {"count": 0, "line": "", "rows": []})

    def test_only_what_a_job_wrote_itself_and_to_its_end_is_said_and_a_burst_is_one_line(self):
        self.working((1, "09:05"))
        self.write(1, "One.")
        self.start()
        self.write(1, "Of a helper.", parent_tool_use_id="x")
        self.write(1)
        self.assertEqual(self.lines(2.5), [])
        for text in ("Two.", "Three.", "Four."):
            self.write(1, text)
            time.sleep(0.2)
        self.write(1, "Half.", end="")
        self.assertEqual([line["moment"]["rows"][0]["text"] for line in self.lines(2.5)], ["Four."])
        with open(self.data / "lintel-operator/jobs/job-1", "a") as file:
            file.write("\n")
        self.assertEqual(self.next()["moment"]["rows"][0]["text"], "Half.")

    def test_the_end_of_a_large_file_is_enough_and_one_begun_anew_is_read_again(self):
        self.working((1, "09:05"))
        self.write(1, "Early.")
        self.write(1, junk="x" * 3_000_000)
        self.write(1, "Late.")
        self.assertEqual(self.start()["moment"]["rows"][0]["text"], "Late.")
        (self.data / "lintel-operator/jobs/job-1").write_text("")
        self.write(1, "Anew.")
        self.assertEqual(self.next()["moment"]["rows"][0]["text"], "Anew.")

    def test_a_turn_of_a_team_stands_among_the_jobs_the_newest_first(self):
        self.working((1, "09:05"))
        db = self.project("keys")
        db.execute("INSERT INTO turns VALUES (1, 7, 1, ?, ?)", (ms("09:10"), RUNNING))
        moment = self.start()["moment"]
        self.assertEqual([row["who"] for row in moment["rows"]], ["keys, painter", "door"])
        self.assertEqual(moment["line"], "keys  09:10  painter: Paint the door")

    def test_two_moments_follow_each_other_every_ten_seconds_and_one_stands_still(self):
        db = self.working((1, "09:05"), (2, "09:01"))
        self.assertIn("Job 1", self.start()["moment"]["line"])
        self.assertEqual(self.lines(8), [])
        self.assertEqual([line["moment"]["line"] for line in self.lines(4)], ["door  09:01  Job 2"])
        db.execute("UPDATE jobs SET state = 'done' WHERE n = 2")
        self.assertIn("Job 1", self.next()["moment"]["line"])
        self.assertEqual(self.lines(11), [])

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
