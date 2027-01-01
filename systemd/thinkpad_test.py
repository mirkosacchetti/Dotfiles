#!/usr/bin/python3
"""Exercise thinkpad on a private bus with UPower, PowerProfiles and login1."""

import os
import shutil
import signal
import subprocess
import tempfile
import time
import unittest
import warnings
from pathlib import Path

warnings.filterwarnings("ignore", category=DeprecationWarning)
from gi.repository import Gio, GLib

SCRIPT = Path(__file__).with_name("thinkpad")
LOGIN = "org.freedesktop.login1"
DELAY = 0.4
UPOWER = "org.freedesktop.UPower"
PATH = "/org/freedesktop/UPower"
PROFILES = UPOWER + ".PowerProfiles"


class PowerServices:
    battery = False
    reads = 0
    active = "performance"
    fail = False

    def __init__(self, bus):
        self.bus = bus
        self.attempts = []
        for name, path, prop, kind, access in [
            (UPOWER, PATH, "OnBattery", "b", "read"),
            (PROFILES, PATH + "/PowerProfiles", "ActiveProfile", "s", "readwrite"),
        ]:
            info = Gio.DBusNodeInfo.new_for_xml(f"""
                <node><interface name="{name}">
                    <property name="{prop}" type="{kind}" access="{access}"/>
                </interface></node>""")
            bus.register_object(path, info.interfaces[0], None, self.get, self.set)
        for name in (UPOWER, PROFILES, LOGIN):
            bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus",
                          "org.freedesktop.DBus", "RequestName", GLib.Variant("(su)", (name, 0)),
                          None, Gio.DBusCallFlags.NONE, 3000, None)

    def get(self, bus, sender, path, interface, name):
        if name == "OnBattery":
            self.reads += 1
            return GLib.Variant("b", self.battery)
        return GLib.Variant("s", self.active)

    def set(self, bus, sender, path, interface, name, value):
        self.attempts.append(value.unpack())
        if self.fail:
            return False
        self.active = value.unpack()
        return True

    def signal(self, name, value):
        changes = {name: GLib.Variant("b", value)}
        self.bus.emit_signal(None, PATH, "org.freedesktop.DBus.Properties", "PropertiesChanged",
                             GLib.Variant("(sa{sv}as)", (UPOWER, changes, [])))

    def change(self, battery):
        self.battery = battery
        self.signal("OnBattery", battery)

    def close_lid(self):
        self.signal("LidIsClosed", True)


class ThinkPad(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.state = root / "charger"
        self.calls = root / "calls"
        self.calls.touch()
        self.stub = root / "systemctl"
        self.stub.write_text('#!/bin/sh\necho "$@" >> "$RUNTIME_DIRECTORY/calls"\n')
        self.stub.chmod(0o755)
        self.lid = root / "lid"
        self.lid.write_text("closed")
        sys = root / "sys"
        self.leds = [sys / "class/leds" / name / "brightness" for name in
                     ("tpacpi::power", "tpacpi::lid_logo_dot", "platform::micmute")]
        for led in self.leds:
            led.parent.mkdir(parents=True)
            led.write_text("1")
        self.monitor = sys / "class/drm/card1-HDMI-A-1/status"
        self.monitor.parent.mkdir(parents=True)
        self.monitor.write_text("disconnected")
        panel = sys / "class/drm/card1-eDP-1/status"
        panel.parent.mkdir()
        panel.write_text("connected")
        self.address = "unix:path=" + folder.name + "/bus"
        self.env = dict(os.environ, XDG_RUNTIME_DIR=folder.name)
        daemon = subprocess.Popen(
            ["dbus-daemon", "--session", "--nofork", "--nopidfile",
             "--address=" + self.address, "--print-address=1"],
            stdout=subprocess.PIPE, text=True, env=self.env)
        self.addCleanup(daemon.wait, timeout=3)
        self.addCleanup(daemon.terminate)
        self.addCleanup(daemon.stdout.close)
        address = daemon.stdout.readline().strip()
        self.assertRegex(address, "^" + self.address + ",guid=[0-9a-f]{32}$")
        self.env["DBUS_SYSTEM_BUS_ADDRESS"] = address
        flags = Gio.DBusConnectionFlags
        bus = Gio.DBusConnection.new_for_address_sync(
            address, flags.AUTHENTICATION_CLIENT | flags.MESSAGE_BUS_CONNECTION, None, None)
        self.addCleanup(bus.close_sync, None)
        self.power = PowerServices(bus)
        # Only the stub is reachable, even if it goes missing mid-test.
        for command in ("busctl", "stdbuf", "gdbus", "grep", "cat", "sleep"):
            (root / command).symlink_to(shutil.which(command))
        self.env.update(PATH=folder.name, RUNTIME_DIRECTORY=folder.name,
                        THINKPAD_SYS=str(sys), LID_STATE=str(self.lid), RESUSPEND_DELAY=str(DELAY))
        self.script = None
        self.addCleanup(self.stop)

    def start(self):
        self.assertEqual(self.env["DBUS_SYSTEM_BUS_ADDRESS"].split(",guid=")[0], self.address)
        reads = self.power.reads
        self.assertEqual(shutil.which("systemctl", path=self.env["PATH"]), str(self.stub))
        self.script = subprocess.Popen([SCRIPT], env=self.env, start_new_session=True)
        self.wait_for(lambda: self.power.reads > reads)
        self.pump(0.15)

    def stop(self):
        if self.script is not None:
            if self.script.poll() is None:
                os.killpg(self.script.pid, signal.SIGTERM)
            self.script.wait(timeout=3)
            self.script = None

    def pump(self, seconds):
        context = GLib.MainContext.default()
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            while context.iteration(False):
                pass
            time.sleep(0.001)

    def wait_for(self, condition):
        end = time.monotonic() + 3
        while not condition():
            self.assertIsNone(self.script.poll())
            if time.monotonic() >= end:
                self.fail(f"Timed out after {self.power.reads} reads and {self.power.attempts} sets")
            self.pump(0.01)

    def check_mode(self, profile):
        self.wait_for(lambda: self.state.exists() and
                      self.state.read_text().strip() == str(self.power.battery).lower())
        self.assertEqual(self.power.active, profile)

    def test_start_on_battery_then_plug_and_unplug(self):
        self.power.battery = True
        self.start()
        self.check_mode("power-saver")
        self.power.change(False)
        self.check_mode("balanced")
        self.power.change(True)
        self.check_mode("power-saver")

    def test_manual_choice_survives_lid_and_restart(self):
        self.start()
        self.check_mode("balanced")
        self.power.active = "performance"
        reads = self.power.reads
        self.power.close_lid()
        self.wait_for(lambda: self.power.reads > reads)
        self.pump(0.1)
        self.assertEqual(self.power.active, "performance")
        self.stop()
        self.start()
        self.assertEqual(self.power.active, "performance")
        self.assertEqual(self.power.attempts, ["balanced"])

    def test_quick_unplug_and_plug(self):
        self.start()
        self.check_mode("balanced")
        reads = self.power.reads
        self.power.change(True)
        self.pump(0.05)
        self.power.change(False)
        self.wait_for(lambda: self.power.reads >= reads + 2)
        self.pump(0.1)
        self.check_mode("balanced")

    def test_change_while_stopped(self):
        self.start()
        self.check_mode("balanced")
        self.stop()
        self.power.change(True)
        self.start()
        self.check_mode("power-saver")

    def test_failed_set_retried_on_lid_signal(self):
        self.start()
        self.check_mode("balanced")
        self.power.fail = True
        self.power.change(True)
        self.wait_for(lambda: len(self.power.attempts) == 2)
        self.pump(0.1)
        self.assertEqual(self.state.read_text().strip(), "false")
        self.power.fail = False
        self.power.close_lid()
        self.check_mode("power-saver")
        self.assertEqual(self.power.attempts, ["balanced", "power-saver", "power-saver"])

    def sleep_signal(self, sleeping=False):
        reads = self.power.reads
        self.power.bus.emit_signal(None, "/org/freedesktop/login1", LOGIN + ".Manager",
                                   "PrepareForSleep", GLib.Variant("(b)", (sleeping,)))
        self.wait_for(lambda: self.power.reads > reads)

    def no_suspend(self):
        self.pump(DELAY + 0.15)
        self.assertIsNone(self.script.poll())
        self.assertEqual(self.calls.read_text(), "")

    def suspended_once(self):
        self.wait_for(lambda: self.calls.stat().st_size)
        self.pump(DELAY + 0.1)
        self.assertEqual(self.calls.read_text(), "suspend\n")

    def test_leds_at_start_and_wake(self):
        self.start()
        for led in self.leds:
            self.assertEqual(led.read_text().strip(), "0")
            led.write_text("1")
        self.sleep_signal()
        for led in self.leds:
            self.assertEqual(led.read_text().strip(), "0")

    def test_closed_at_start_then_wake(self):
        self.start()
        self.no_suspend()
        wake = time.monotonic()
        self.sleep_signal()
        self.wait_for(lambda: self.calls.stat().st_size)
        self.assertGreaterEqual(time.monotonic() - wake, DELAY)
        self.suspended_once()

    def test_open_at_wake(self):
        self.lid.write_text("open")
        self.start()
        self.sleep_signal()
        self.pump(0.1)
        self.lid.write_text("closed")
        self.no_suspend()

    def test_connected_at_wake(self):
        self.monitor.write_text("connected")
        self.start()
        self.sleep_signal()
        self.pump(0.1)
        self.monitor.write_text("disconnected")
        self.no_suspend()

    def test_open_during_delay(self):
        self.start()
        self.sleep_signal()
        self.pump(0.1)
        self.lid.write_text("open")
        self.no_suspend()

    def test_connect_during_delay(self):
        self.start()
        self.sleep_signal()
        self.pump(0.1)
        self.monitor.write_text("connected")
        self.no_suspend()

    def test_power_during_delay(self):
        self.start()
        wake = time.monotonic()
        self.sleep_signal()
        self.power.change(True)
        self.check_mode("power-saver")
        self.assertLess(time.monotonic() - wake, DELAY)
        self.suspended_once()

    def test_sleep_cancels_check(self):
        self.start()
        self.sleep_signal()
        self.pump(0.1)
        self.sleep_signal(True)
        self.no_suspend()

    def test_second_wake_replaces_check(self):
        self.start()
        self.sleep_signal()
        self.pump(0.15)
        wake = time.monotonic()
        self.sleep_signal()
        self.wait_for(lambda: self.calls.stat().st_size)
        self.assertGreaterEqual(time.monotonic() - wake, DELAY)
        self.suspended_once()

    def test_wake_on_battery_then_plug(self):
        self.lid.write_text("open")
        self.start()
        self.power.battery = True
        self.sleep_signal()
        self.check_mode("power-saver")
        self.power.change(False)
        self.check_mode("balanced")

    def test_manual_choice_survives_wake(self):
        self.lid.write_text("open")
        self.start()
        self.power.active = "performance"
        self.sleep_signal()
        self.pump(0.1)
        self.assertEqual(self.power.active, "performance")
        self.assertEqual(self.power.attempts, ["balanced"])

    def test_monitor_exit(self):
        for name in (LOGIN, UPOWER):
            with self.subTest(name=name):
                self.start()
                monitors = {}
                for proc in Path("/proc").glob("[0-9]*"):
                    try:
                        if os.getsid(int(proc.name)) != self.script.pid:
                            continue
                        args = (proc / "cmdline").read_bytes().split(b"\0")
                    except OSError:
                        continue
                    if b"monitor" in args and b"--dest" in args:
                        monitors[args[args.index(b"--dest") + 1].decode()] = proc
                self.assertEqual(set(monitors), {LOGIN, UPOWER})
                os.kill(int(monitors[name].name), signal.SIGTERM)
                self.assertNotEqual(self.script.wait(timeout=2), 0)
                for proc in monitors.values():
                    self.assertFalse(proc.exists())
                self.script = None


if __name__ == "__main__":
    unittest.main(warnings="ignore")
