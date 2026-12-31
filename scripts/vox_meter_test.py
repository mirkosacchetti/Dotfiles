#!/usr/bin/python3
"""Tests of the meter of the call; no call is followed: vox_meter_test.py"""

import importlib.util
import io
import json
import os
import signal
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

# no __pycache__ beside the scripts
sys.dont_write_bytecode = True

spec = importlib.util.spec_from_file_location("vox_meter", Path(__file__).with_name("vox-meter.py"))
vox_meter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vox_meter)
STEP = vox_meter.INTERVAL
OLD = (False, None, "")


class Meter(unittest.TestCase):
    def setUp(self):
        self.shown, self.at, self.meter = [], STEP, vox_meter.Meter()
        patch = mock.patch.object(vox_meter.os, "write", lambda _, frame: self.shown.append(json.loads(frame)))
        patch.start()
        self.addCleanup(patch.stop)

    def sample(self, connected, level, state="idle", voice=0, facts=OLD):
        self.meter.sample(connected, level, voice, state, facts, self.at)

    def tick(self, times=1, step=STEP):
        for _ in range(times):
            self.at += step
            if self.meter.draw_at and self.at >= self.meter.draw_at:
                self.meter.draw(self.at)

    def call(self):
        return self.shown[-1]["call"]


class Columns(Meter):
    def test_silence_is_here_and_written_once(self):
        for _ in range(3):
            self.sample(True, 0)
            self.tick()
        self.assertEqual(self.shown, [{"state": "live", "call": ["here", "here"]}])
        self.assertEqual(self.meter.draw_at, 0)

    def test_each_column_is_the_loudest_of_its_moment_and_moves_left(self):
        self.sample(True, 1)
        self.assertEqual(self.call()[0], [0, 0, 0, 0, 100])
        for loud in (0.2, 0.1):
            self.sample(True, loud)
            self.sample(True, loud / 10)
            self.tick()
        self.assertEqual(self.call()[0], [0, 0, 100, 67, 42])

    def test_a_level_that_does_not_change_holds(self):
        self.sample(True, 1)
        self.tick(8)
        self.assertEqual(self.call()[0], [100] * 5)

    def test_the_columns_run_out_after_the_voice_and_sleep(self):
        self.sample(True, 1)
        self.sample(True, 0)
        self.tick(2)
        self.assertEqual(self.call()[0], [0, 0, 100, 0, 0])
        self.tick(9)
        self.assertEqual(self.call()[0], "here")
        self.assertEqual(self.meter.draw_at, 0)

    def test_no_more_than_fifteen_a_second(self):
        self.sample(True, 1)
        count = len(self.shown)
        self.at += STEP // 2
        self.sample(True, 0.5)
        self.assertEqual(len(self.shown), count)

    def test_the_softest_speech_is_not_silence(self):
        self.assertEqual((vox_meter.height(0), vox_meter.height(0.001)), (0, 1))


class Voices(Meter):
    def test_each_voice_moves_its_own_square(self):
        self.sample(True, 1, voice=0.063)
        self.tick(2)
        self.assertEqual(self.call(), [[0, 0, 100, 100, 100], 100])
        self.sample(True, 0, voice=0.063)
        self.tick(5)
        self.assertEqual(self.call(), ["here", 100])
        self.sample(True, 1, voice=0)
        self.tick(20)
        self.assertEqual(self.call(), [[100] * 5, "here"])

    def test_the_microphone_does_not_end_a_pause_of_the_voice(self):
        self.sample(True, 0, voice=0.063)
        self.tick()
        self.sample(True, 1, voice=0)
        self.tick(4)
        self.assertEqual(self.call()[1], 100)

    def test_a_pause_between_words_is_low_and_then_the_figure_rests(self):
        self.sample(True, 0, voice=0.063)
        self.sample(True, 0, voice=0)
        seen = [self.call()[1]]
        for _ in range(14):
            self.tick()
            seen.append(self.call()[1])
        self.assertEqual([seen.count(100) > 0, seen.count(0) > 0, seen[-1]], [True, True, "here"])
        self.assertEqual(seen, sorted(seen, key=(100, 0, "here").index))
        self.assertEqual(self.meter.draw_at, 0)

    def test_operator_figure_holds_each_pose_at_least_0_4_s_under_repeated_speech(self):
        changes = []
        last = None
        for turn in range(60):
            self.sample(True, 0, voice=0.007 if turn % 2 else 0.063)
            now_val = self.call()[1]
            if now_val != last:
                changes.append((self.at, now_val))
                last = now_val
            self.tick()
        self.assertEqual(set(v for _, v in changes), {100})

        # Vary loudness slowly across 3 seconds; every pose transition is >= 0.4 s apart.
        changes = []
        last = None
        pattern = [0.063, 0.015, 0.063, 0.005, 0.03, 0.005]
        for idx, loud in enumerate(pattern):
            for _ in range(8):
                self.sample(True, 0, voice=loud)
                now_val = self.call()[1]
                if now_val != last:
                    changes.append((self.at, now_val))
                    last = now_val
                self.tick()
        self.assertGreaterEqual(len(changes), 3)
        for (t1, _), (t2, _) in zip(changes, changes[1:]):
            self.assertGreaterEqual(t2 - t1, vox_meter.VOICE_STAYS)

    def test_a_voice_is_as_high_as_it_is_loud_against_its_loudest(self):
        heights = []
        for loud in (0.5, 0.25, 0.05, 0.001):
            self.sample(True, 0, voice=loud)
            self.tick(7)
            heights.append(self.call()[1])
        self.assertEqual(heights, [100, 70, 1, 1])

    def test_the_end_of_a_call_forgets_the_loudest(self):
        self.sample(True, 1, voice=1)
        self.tick(3)
        self.sample(False, 0, facts=(False, [], "wanted"))
        self.tick(6, step=vox_meter.FALL)
        self.assertEqual(self.shown[-1], {"state": "idle", "call": ["free", "free"]})
        self.sample(True, 0, voice=0.063, facts=(False, [], ""))
        self.assertEqual(self.call()[1], 100)


class SidesAndStates(Meter):
    def test_sides_with_new_vox_fields(self):
        self.assertEqual(
            vox_meter.sides(True, "idle", (True, [], ""), [0] * 5, None, [3, 5]),
            ["free", [3, 5]],
        )
        self.assertEqual(
            vox_meter.sides(True, "dropped", (False, ["sentence"], ""), [0] * 5, None, None),
            ["problem", "here"],
        )
        self.assertEqual(
            vox_meter.sides(True, "dropped", (False, ["microphone"], ""), [0] * 5, None, None),
            ["problem", "here"],
        )
        self.assertEqual(
            vox_meter.sides(True, "dropped", (False, ["answer"], ""), [0] * 5, 50, None),
            ["here", "problem"],
        )
        self.assertEqual(
            vox_meter.sides(True, "dropped", (False, ["answer", "sentence"], ""), [0] * 5, None, None),
            ["problem", "problem"],
        )
        self.assertEqual(
            vox_meter.sides(True, "working", (False, [], ""), [0] * 5, None, None),
            ["here", "work"],
        )
        self.assertEqual(
            vox_meter.sides(True, "working", (False, [], ""), [0] * 5, 60, None),
            ["here", 60],
        )
        self.assertEqual(
            vox_meter.sides(False, "idle", (False, ["microphone"], "broken"), [0] * 5, None, None),
            ["problem", "problem"],
        )
        self.assertEqual(
            vox_meter.sides(False, "idle", (False, [], "wanted"), [0] * 5, None, [0, 3]),
            ["free", [0, 3]],
        )
        self.assertEqual(
            vox_meter.sides(False, "idle", (False, [], "wanted"), [0] * 5, None, None),
            ["free", "free"],
        )
        self.assertEqual(
            vox_meter.sides(None, "idle", OLD, [0] * 5, None, None),
            ["unknown", "unknown"],
        )

    def test_sides_without_sides_option_falls_back_to_creator_on_dropped(self):
        self.assertEqual(
            vox_meter.sides(True, "dropped", OLD, [0] * 5, None, None),
            ["problem", "here"],
        )
        self.assertEqual(
            vox_meter.sides(False, "failed", OLD, [0] * 5, None, None),
            ["problem", "problem"],
        )

    def test_calling_lights_rows_from_the_feet_in_a_loop(self):
        self.sample(True, 0, facts=(True, [], ""))
        rows = [self.call()]
        for _ in range(6):
            self.tick(step=vox_meter.RISE)
            rows.append(self.call())
        self.assertEqual(
            rows,
            [
                ["free", [5, 5]],
                ["free", [4, 5]],
                ["free", [3, 5]],
                ["free", [2, 5]],
                ["free", [1, 5]],
                ["free", [0, 5]],
                ["free", [5, 5]],
            ],
        )
        self.sample(True, 0, facts=(False, [], ""))
        self.assertEqual(self.call(), ["here", "here"])

    def test_wanted_end_grays_rows_from_the_feet_while_broken_shows_both_problems_at_once(self):
        self.sample(True, 0, facts=(False, [], ""))
        self.sample(False, 0, facts=(False, [], "wanted"))
        rows = [self.shown[-1]]
        for _ in range(5):
            self.tick(step=vox_meter.FALL)
            rows.append(self.shown[-1])
        self.assertEqual(
            rows,
            [
                {"state": "idle", "call": ["free", [0, 5]]},
                {"state": "idle", "call": ["free", [0, 4]]},
                {"state": "idle", "call": ["free", [0, 3]]},
                {"state": "idle", "call": ["free", [0, 2]]},
                {"state": "idle", "call": ["free", [0, 1]]},
                {"state": "idle", "call": ["free", "free"]},
            ],
        )
        self.assertEqual(self.meter.draw_at, 0)

        self.sample(True, 0, facts=(False, [], ""))
        self.sample(False, 0, facts=(False, ["microphone"], "broken"))
        self.assertEqual(self.shown[-1], {"state": "idle", "call": ["problem", "problem"]})
        self.assertEqual(self.meter.draw_at, 0)

    def test_old_vox_failed_three_seconds_after_end_shows_both_problems(self):
        self.sample(True, 0)
        self.sample(False, 0)
        self.tick(5, step=vox_meter.FALL)
        self.assertEqual(self.shown[-1], {"state": "idle", "call": ["free", "free"]})
        self.sample(False, 0, state="failed")
        self.assertEqual(self.shown[-1], {"state": "idle", "call": ["problem", "problem"]})


class Lines(unittest.TestCase):
    def test_real_vox_lines_with_sides(self):
        for line, want in {
            b'{"connected":true,"level":0,"state":"idle","voice":0,"calling":true,"faults":[],"end":""}': (
                True, 0, 0.0, "idle", (True, [], ""),
            ),
            b'{"connected":true,"level":0,"state":"dropped","voice":0,"calling":false,"faults":["answer","sentence"],"end":""}': (
                True, 0, 0.0, "dropped", (False, ["answer", "sentence"], ""),
            ),
            b'{"connected":false,"level":0,"state":"idle","calling":false,"faults":["microphone"],"end":"broken"}': (
                False, 0, 0.0, "idle", (False, ["microphone"], "broken"),
            ),
            b'{"connected":false,"level":0,"state":"idle","calling":false,"faults":[],"end":"wanted"}': (
                False, 0, 0.0, "idle", (False, [], "wanted"),
            ),
        }.items():
            self.assertEqual(vox_meter.snapshot(line), want)

    def test_older_vox_and_tutor_lines_without_sides(self):
        for line, want in {
            b'{"connected":false,"level":0}': (False, 0, 0.0, "idle", OLD),
            b'{"connected":true,"level":0.5}': (True, 0.5, 0.0, "idle", OLD),
            b'{"connected":true,"level":0,"state":"idle","voice":0.25}': (True, 0, 0.25, "idle", OLD),
            b'{"connected":true,"level":0,"state":"working"}': (True, 0, 0.0, "working", OLD),
            b'{"connected":true,"level":0,"state":"dropped"}': (True, 0, 0.0, "dropped", OLD),
            b'{"connected":false,"level":0,"state":"failed"}': (False, 0, 0.0, "failed", OLD),
        }.items():
            self.assertEqual(vox_meter.snapshot(line), want)

    def test_options_are_asked_only_when_help_names_them(self):
        for usage, want in {
            b"usage: lintel-vox-live {follow [--voice] [--sides]}": ["lintel-vox-live", "follow", "--voice", "--sides"],
            b"usage: lintel-vox-live {follow [--voice]}": ["lintel-vox-live", "follow", "--voice"],
            b"usage: lintel-vox-live {follow}": ["lintel-vox-live", "follow"],
            b"": ["lintel-vox-live", "follow"],
        }.items():
            with mock.patch.object(vox_meter.subprocess, "run", return_value=mock.Mock(stdout=usage)) as run:
                self.assertEqual(vox_meter.command(), want)
                self.assertEqual(run.call_args.args[0], ["lintel-vox-live", "--help"])

    def test_invalid_and_player_control_lines_are_refused(self):
        for line in (
            b"@unknown",
            b"@reset",
            b'{"connected":true,"level":0,"state":"asleep"}',
            b'{"connected":true,"level":0,"state":1}',
            b'{"connected":true,"level":0,"text":"x"}',
            b'{"connected":true,"state":"idle"}',
            b'{"connected":true,"level":0,"level":0}',
            b'{"connected":true,"level":0,"voice":1.5}',
            b'{"connected":true,"level":0,"voice":-0.1}',
            b'{"connected":true,"level":0,"voice":"1"}',
            b'{"connected":true,"level":0,"voice":null}',
            b'{"connected":false,"level":0,"voice":0.5}',
            b'{"connected":true,"level":0,"calling":true}',
            b'{"connected":true,"level":0,"state":"idle","calling":false,"faults":null,"end":""}',
            b'{"connected":true,"level":0,"state":"idle","calling":false,"faults":["other"],"end":""}',
            b'{"connected":true,"level":0,"state":"idle","calling":false,"faults":[],"end":"other"}',
            b'{"connected":true,"level":0,"state":"idle","calling":"yes","faults":[],"end":""}',
        ):
            with self.assertRaises(ValueError, msg=line):
                vox_meter.snapshot(line)


class Lifecycle(unittest.TestCase):
    def test_timeout_emits_unknown_and_exits(self):
        meter = vox_meter.Meter()
        shown = []
        r_fd, w_fd = os.pipe()
        timer = os.timerfd_create(vox_meter.CLOCK, flags=os.TFD_CLOEXEC)
        try:
            child = mock.Mock()
            child.stdout = os.fdopen(r_fd, "rb", buffering=0)
            child.poll.return_value = None
            with mock.patch.object(vox_meter, "TIMEOUT", 20_000_000), \
                 mock.patch.object(vox_meter.os, "write", lambda _, frame: shown.append(json.loads(frame))):
                meter.down()
                vox_meter.follow(child, timer, meter)
                meter.down()
            self.assertEqual(shown, [{"state": "down", "call": ["unknown", "unknown"]}])
        finally:
            child.stdout.close()
            os.close(w_fd)
            os.close(timer)

    def test_shutdown_on_sigterm_emits_down_and_stops_child(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "lintel-vox-live"
            pid_file = Path(tmp) / "child.pid"
            fake.write_text(
                f"#!/usr/bin/python3\n"
                f"import os, sys, time\n"
                f"if '--help' in sys.argv:\n"
                f"    print('follow [--voice] [--sides]')\n"
                f"    sys.exit(0)\n"
                f"open({str(pid_file)!r}, 'w').write(str(os.getpid()))\n"
                f"print('{{\"connected\":true,\"level\":0,\"state\":\"idle\",\"voice\":0,\"calling\":false,\"faults\":[],\"end\":\"\"}}', flush=True)\n"
                f"time.sleep(30)\n"
            )
            fake.chmod(0o700)
            env = {**os.environ, "PATH": f"{tmp}:{os.environ.get('PATH', '')}"}
            with subprocess.Popen(
                [sys.executable, "-IB", str(Path(__file__).with_name("vox-meter.py"))],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
            ) as proc:
                try:
                    first = json.loads(proc.stdout.readline())
                    second = json.loads(proc.stdout.readline())
                    self.assertEqual(first, {"state": "down", "call": ["unknown", "unknown"]})
                    self.assertEqual(second, {"state": "live", "call": ["here", "here"]})
                    child_pid = int(pid_file.read_text().strip())
                    proc.terminate()
                    tail = [json.loads(line) for line in proc.stdout.read().splitlines() if line]
                    proc.wait(timeout=5)
                    self.assertEqual(tail[-1], {"state": "down", "call": ["unknown", "unknown"]})
                    with self.assertRaises(ProcessLookupError):
                        os.kill(child_pid, 0)
                finally:
                    if proc.poll() is None:
                        proc.kill()
                        proc.wait()


if __name__ == "__main__":
    unittest.main()
