#!/usr/bin/python3
"""Exercise power-mode on a private bus with both power services."""

import os
import signal
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from gi.repository import Gio, GLib

SCRIPT = Path(__file__).with_name("power-mode")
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


class PowerMode(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(folder.cleanup)
        self.state = Path(folder.name) / "power-mode"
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
        self.script = None
        self.addCleanup(self.stop)

    def start(self):
        self.assertEqual(self.env["DBUS_SYSTEM_BUS_ADDRESS"].split(",guid=")[0], self.address)
        reads = self.power.reads
        self.script = subprocess.Popen([SCRIPT], env=self.env, start_new_session=True)
        self.wait_for(lambda: self.power.reads > reads)
        self.pump(0.15)

    def stop(self):
        if self.script is not None:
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


if __name__ == "__main__":
    unittest.main()
