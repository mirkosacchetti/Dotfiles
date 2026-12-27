#!/usr/bin/env python3
"""What operator-show and operator-notify have an open call say. Sway, systemd and the desktop are stand-ins."""
import os
import pathlib
import subprocess
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
STANDINS = {
    "systemd-run": 'printf "%s\\n" "$@" >>"$LOG"',
    "systemctl": 'echo 1',
    "swaymsg": 'case "$*" in '
    '*get_tree*) [ -e "$LOG" ] && echo \'{"type":"workspace","name":"O8","nodes":[{"id":7,"pid":1,"marks":[]}]}\' || echo "{}" ;; '
    '*get_workspaces*|*get_outputs*) echo "[]" ;; esac',
}


class Voice(unittest.TestCase):
    def run_it(self, script, *args):
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            (root / "bin").mkdir()
            (root / "run").mkdir()
            for name, body in STANDINS.items():
                f = root / "bin" / name
                f.write_text(f"#!/bin/sh\n{body}\n")
                f.chmod(0o755)
            log = root / "log"
            env = {**os.environ, "PATH": f"{root}/bin:/usr/bin", "LOG": str(log),
                   "XDG_RUNTIME_DIR": str(root / "run"), "XDG_CACHE_HOME": str(root)}
            r = subprocess.run([HERE / script, *args], env=env, capture_output=True, text=True, timeout=20)
            text = log.read_text() if log.exists() else ""
            said = [l.split("voice:", 1)[1] for l in text.splitlines() if "x-lintel-voice:" in l]
            return r.returncode, said, "notify-send" in text

    def test_show_after_the_option_is_the_command(self):
        code, said, is_notified = self.run_it("operator-show", "-v", "show", "O8", "A page", "true")
        self.assertEqual((code, said, is_notified), (0, [], False))

    def test_words_and_title_are_said(self):
        self.assertEqual(self.run_it("operator-show", "-v", "The page is there.", "O8", "A page", "true")[:2], (0, ["The page is there."]))
        self.assertEqual(self.run_it("operator-show", "-v", "O8", "A page", "true")[:2], (0, [" "]))
        self.assertEqual(self.run_it("operator-notify", "-v", "The page is there.", "O8", "A page")[:2], (0, ["The page is there."]))

    def test_nothing_is_said_without_the_option(self):
        self.assertEqual(self.run_it("operator-show", "O8", "A page", "true"), (0, [], True))

    def test_one_word_is_refused(self):
        for script in ("operator-show", "operator-notify"):
            self.assertEqual(self.run_it(script, "-v", "open", "O8", "A page", "true"), (2, [], False))
        self.assertEqual(self.run_it("operator-notify", "-v", "show", "O8", "A page"), (2, [], False))


if __name__ == "__main__":
    unittest.main()
