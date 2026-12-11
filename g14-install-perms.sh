#!/bin/sh
# Makes CPU boost writable without root so the G14 panel can toggle it.
# G-Helper used to ship a similar udev rule; this replaces that piece only.
set -eu

RULE=/etc/udev/rules.d/99-g14-sysfs.rules
cat >"$RULE" <<'EOF'
# omarchy-g14: allow the desktop user to toggle AMD CPU boost
ACTION=="add", SUBSYSTEM=="cpufreq", KERNEL=="boost", MODE="0666"
EOF

chmod 644 "$RULE"
udevadm control --reload-rules 2>/dev/null || true
if [ -e /sys/devices/system/cpu/cpufreq/boost ]; then
  chmod a+w /sys/devices/system/cpu/cpufreq/boost
fi
