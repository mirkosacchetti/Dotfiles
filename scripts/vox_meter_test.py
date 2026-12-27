#!/usr/bin/python3
"""Tests of the meter of the call; no call is followed: vox_meter_test.py"""

import importlib.util
import json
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


class Meter(unittest.TestCase):
    def setUp(self):
        self.shown, self.at, self.meter = [], STEP, vox_meter.Meter()
        patch = mock.patch.object(vox_meter.os, "write", lambda _, frame: self.shown.append(json.loads(frame)))
        patch.start()
        self.addCleanup(patch.stop)

    def sample(self, connected, level, sign="", voice=0):
        self.meter.sample(connected, level, voice, sign, self.at)

    def tick(self, times=1):
        for _ in range(times):
            self.meter.draw(self.at)
            self.at += STEP

    def levels(self):
        return self.shown[-1]["levels"]


class Bars(Meter):
    def test_silence_is_flat_and_written_once(self):
        for _ in range(3):
            self.sample(True, 0)
            self.tick()
        self.assertEqual(self.shown, [{"state": "live", "levels": [0] * 5, "sign": "", "voice": None}])

    def test_each_bar_is_the_loudest_of_its_moment_and_moves_left(self):
        for loud in (1, 0.2, 0.1):
            self.sample(True, loud)
            self.sample(True, loud / 10)
            self.tick()
        self.assertEqual(self.levels(), [0, 0, 100, 67, 42])

    def test_a_level_that_does_not_change_holds(self):
        self.sample(True, 1)
        self.tick(8)
        self.assertEqual(self.levels(), [100] * 5)

    def test_the_bars_run_out_after_the_voice(self):
        self.sample(True, 1)
        self.tick()
        self.sample(True, 0)
        self.tick(2)
        self.assertEqual(self.levels(), [0, 0, 100, 0, 0])
        self.tick(9)
        self.assertEqual(self.levels(), [0] * 5)
        self.assertFalse(self.meter.moves())

    def test_no_more_than_fifteen_a_second(self):
        self.sample(True, 1)
        self.tick()
        count = len(self.shown)
        self.sample(True, 0.5)
        self.meter.draw(self.at - STEP // 2)
        self.assertEqual(len(self.shown), count)

    def test_the_end_of_a_call_is_flat_at_once(self):
        self.sample(True, 1)
        self.tick(3)
        self.sample(False, 0)
        self.assertEqual(self.shown[-1], {"state": "idle", "levels": [0] * 5, "sign": "", "voice": None})

    def test_the_softest_speech_is_not_silence(self):
        self.assertEqual((vox_meter.height(0), vox_meter.height(0.001)), (0, 1))

    def test_a_sign_shows_at_once_and_leaves_the_bars(self):
        self.sample(True, 1, "strip")
        self.tick(2)
        self.sample(True, 1, "warning")
        self.assertEqual(self.shown[-1], {"state": "live", "levels": [0, 0, 0, 100, 100], "sign": "warning", "voice": None})
        self.sample(False, 0, "needs-you")
        self.assertEqual(self.shown[-1], {"state": "idle", "levels": [0] * 5, "sign": "needs-you", "voice": None})
        self.sample(True, 0)
        self.assertEqual(self.shown[-1], {"state": "live", "levels": [0] * 5, "sign": "", "voice": None})


class Voices(Meter):
    def voice(self):
        return self.shown[-1]["voice"]

    def test_each_voice_moves_its_own_spot(self):
        self.sample(True, 1, voice=0.063)
        self.tick(3)
        self.assertEqual((self.levels(), self.voice()), ([0, 0, 100, 100, 100], 100))
        self.sample(True, 0, voice=0.063)
        self.tick(5)
        self.assertEqual((self.levels(), self.voice()), ([0] * 5, 100))
        self.sample(True, 1, voice=0)
        self.tick(20)
        self.assertEqual((self.levels(), self.voice()), ([100] * 5, None))

    def test_the_microphone_does_not_end_a_pause_of_the_voice(self):
        self.sample(True, 0, voice=0.063)
        self.tick()
        self.sample(True, 1, voice=0)
        self.tick(4)
        self.assertEqual(self.voice(), 100)

    def test_a_pause_between_words_is_low_and_then_the_spot_rests(self):
        self.sample(True, 0, voice=0.063)
        self.tick()
        self.sample(True, 0, voice=0)
        seen = []
        for _ in range(14):
            self.tick()
            seen.append(self.voice())
        self.assertEqual([seen.count(100) > 0, seen.count(0) > 0, seen[-1]], [True, True, None])
        self.assertEqual(seen, sorted(seen, key=(100, 0, None).index))
        self.assertFalse(self.meter.moves())

    def test_no_height_goes_on_and_off_three_times_in_a_second(self):
        said = []
        for turn in range(60):
            self.sample(True, 0, voice=0.007 if turn % 2 else 0.063)
            self.tick()
            said.append(self.voice())
        self.assertEqual(set(said), {100})

    def test_a_voice_is_as_high_as_it_is_loud_against_its_loudest(self):
        heights = []
        for loud in (0.5, 0.25, 0.05, 0.001):
            self.sample(True, 0, voice=loud)
            self.tick(8)
            heights.append(self.voice())
        self.assertEqual(heights, [100, 70, 1, 1])

    def test_the_end_of_a_call_rests_both_and_forgets_the_loudest(self):
        self.sample(True, 1, voice=1)
        self.tick(3)
        self.sample(False, 0)
        self.assertEqual(self.shown[-1], {"state": "idle", "levels": [0] * 5, "sign": "", "voice": None})
        self.sample(True, 0, voice=0.063)
        self.tick()
        self.assertEqual(self.voice(), 100)


class Lines(unittest.TestCase):
    def test_vox_with_and_without_a_voice(self):
        for line, voice in {
            b'{"connected":true,"level":0,"state":"idle","voice":0.25}': 0.25,
            b'{"connected":true,"level":0,"state":"idle","voice":0}': 0,
            b'{"connected":true,"level":0,"state":"idle"}': 0,
        }.items():
            self.assertEqual(vox_meter.snapshot(line), (True, 0, voice, ""))

    def test_the_voice_is_asked_only_of_a_vox_that_knows_it(self):
        for usage, want in {
            b"usage: lintel-vox {hang-up|follow [--voice]}": ["lintel-vox-live", "follow", "--voice"],
            b"usage: lintel-vox {hang-up|follow}": ["lintel-vox-live", "follow"],
            b"": ["lintel-vox-live", "follow"],
        }.items():
            with mock.patch.object(vox_meter.subprocess, "run", return_value=mock.Mock(stdout=usage)):
                self.assertEqual(vox_meter.command(), want)

    def test_vox_with_and_without_states(self):
        for line, want in {
            b'{"connected":false,"level":0}': (False, 0, 0, ""),
            b'{"connected":true,"level":0.5}': (True, 0.5, 0, ""),
            b'{"connected":true,"level":0,"state":"idle"}': (True, 0, 0, ""),
            b'{"connected":true,"level":0,"state":"working"}': (True, 0, 0, "strip"),
            b'{"connected":true,"level":0,"state":"dropped"}': (True, 0, 0, "warning"),
            b'{"connected":false,"level":0,"state":"failed"}': (False, 0, 0, "needs-you"),
        }.items():
            self.assertEqual(vox_meter.snapshot(line), want)

    def test_any_other_line_is_refused(self):
        for line in (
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
        ):
            with self.assertRaises(ValueError, msg=line):
                vox_meter.snapshot(line)


if __name__ == "__main__":
    unittest.main()
