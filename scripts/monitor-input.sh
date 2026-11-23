#!/bin/bash
# The Dell's input, switched from the machine instead of its joystick. The
# monitor has the ThinkPad on Thunderbolt and the CachyOS desktop on
# DisplayPort, and it answers DDC/CI on both cables, the one it is not
# showing included: so the same script runs on either machine (a button in
# the Display card of lintel there, a Plasma widget here). It reads the
# input in use, VCP code 0x60, and sets the other one.
# The bus is the AUX channel of the connector that has the Dell's EDID (the
# kernel's copy in sysfs: nothing is asked to the monitor to find it); its
# I2C adapter is a child of the connector. With --bus ddcutil skips its own
# detection.
MODEL='DELL U2725QE'
THINKPAD=0x19 CACHYOS=0x0f     # Thunderbolt and DisplayPort; the HDMI (0x11) is free

for c in /sys/class/drm/card*-DP-* /sys/class/drm/card*-HDMI-*; do
    grep -qa "$MODEL" "$c/edid" 2>/dev/null && bus=$(echo "$c"/i2c-*) && break
done
bus=${bus##*i2c-}
[[ $bus =~ ^[0-9]+$ ]] || { echo "${0##*/}: no $MODEL on a DisplayPort or HDMI connector" >&2; exit 1; }

# "VCP 60 SNC x19"
cur=$(ddcutil --bus "$bus" --terse getvcp 60) || exit
old=0x${cur##*x}
(( old == THINKPAD )) && new=$CACHYOS || new=$THINKPAD

# Between two live sources the scaler of this Dell deadlocks: the input
# changes and the new machine's audio plays through the monitor, but the
# panel stays black — not even the OSD answers — and only removing power
# revives it. Through the empty input the jump becomes two steps the
# scaler takes reliably (a source lost, then one found: the everyday
# auto-detect path), so the deadlock never happens. The second write
# comes over the cable the monitor has stopped showing, which it accepts:
# it answers on both. If it should refuse after all, the input goes back
# to where it was: better the machine you sit at than a black panel.
for try in 1 2 3; do
    ddcutil --bus "$bus" --noverify setvcp 60 0x11      # the empty input: nothing is on HDMI
    sleep 2
    ddcutil --bus "$bus" --noverify setvcp 60 "$new"
    sleep 3
    cur=$(ddcutil --bus "$bus" --terse getvcp 60) || exit
    [[ 0x${cur##*x} -eq $new ]] && break
done
[[ 0x${cur##*x} -eq $new ]] || ddcutil --bus "$bus" --noverify setvcp 60 "$old"
