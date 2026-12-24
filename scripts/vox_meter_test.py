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


class Bars(unittest.TestCase):
    def setUp(self):
        self.shown, self.at, self.meter = [], STEP, vox_meter.Meter()
        patch = mock.patch.object(vox_meter.os, "write", lambda _, frame: self.shown.append(json.loads(frame)))
        patch.start()
        self.addCleanup(patch.stop)

    def tick(self, times=1):
        for _ in range(times):
            self.meter.draw(self.at)
            self.at += STEP

    def levels(self):
        return self.shown[-1]["levels"]

    def test_silence_is_flat_and_written_once(self):
        for _ in range(3):
            self.meter.sample(True, 0)
            self.tick()
        self.assertEqual(self.shown, [{"state": "live", "levels": [0] * 5}])

    def test_each_bar_is_the_loudest_of_its_moment_and_moves_left(self):
        for loud in (1, 0.2, 0.1):
            self.meter.sample(True, loud)
            self.meter.sample(True, loud / 10)
            self.tick()
        self.assertEqual(self.levels(), [0, 0, 100, 67, 42])

    def test_a_level_that_does_not_change_holds(self):
        self.meter.sample(True, 1)
        self.tick(8)
        self.assertEqual(self.levels(), [100] * 5)

    def test_the_bars_run_out_after_the_voice(self):
        self.meter.sample(True, 1)
        self.tick()
        self.meter.sample(True, 0)
        self.tick(2)
        self.assertEqual(self.levels(), [0, 0, 100, 0, 0])
        self.tick(9)
        self.assertEqual(self.levels(), [0] * 5)
        self.assertFalse(self.meter.moves())

    def test_no_more_than_fifteen_a_second(self):
        self.meter.sample(True, 1)
        self.tick()
        count = len(self.shown)
        self.meter.sample(True, 0.5)
        self.meter.draw(self.at - STEP // 2)
        self.assertEqual(len(self.shown), count)

    def test_the_end_of_a_call_is_flat_at_once(self):
        self.meter.sample(True, 1)
        self.tick(3)
        self.meter.sample(False, 0)
        self.assertEqual(self.shown[-1], {"state": "idle", "levels": [0] * 5})

    def test_the_softest_speech_is_not_silence(self):
        self.assertEqual((vox_meter.height(0), vox_meter.height(0.001)), (0, 1))


if __name__ == "__main__":
    unittest.main()
