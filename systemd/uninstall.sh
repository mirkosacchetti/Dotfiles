#!/bin/bash
# Uninstallation script for ThinkPad system services

set -e

echo "=== ThinkPad System Setup - Uninstallation ==="
echo ""

if [ "$EUID" -eq 0 ]; then
    echo "Error: Do not run this script as root. It will use sudo when needed."
    exit 1
fi

# Stop and disable service
echo "[1/4] Stopping and disabling service..."
sudo systemctl stop thinkpad.service 2>/dev/null || true
sudo systemctl disable thinkpad.service 2>/dev/null || true
sudo rm -f /etc/systemd/system/thinkpad.service

# Remove logind lid drop-in (restores default lid-close suspend).
# Reload, not restart: a restart drops the session sway holds its DRM and
# input devices through, and kills the running desktop. See install.sh.
echo "[2/4] Removing logind lid drop-in..."
sudo rm -f /etc/systemd/logind.conf.d/logind-lid.conf
sudo systemctl reload systemd-logind

# Remove udev wakeup rules
echo "[3/4] Removing udev wakeup rules..."
sudo rm -f /etc/udev/rules.d/99-thinkpad-wakeup.rules
sudo udevadm control --reload

# Remove program
echo "[4/4] Removing thinkpad..."
sudo rm -f /usr/local/bin/thinkpad

sudo systemctl daemon-reload

echo ""
echo "=== Uninstallation completed ==="
