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

# Next to this installer, in the git checkout or the installed plugin directory.
FLOOR_SH=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)/g14-cpu-floor.sh
chmod 755 "$FLOOR_SH"
install -m 755 "$FLOOR_SH" /usr/local/libexec/g14-cpu-floor.sh 2>/dev/null || true
# Call the plugin copy. A 400 MHz park stalls the desktop when a core wakes.
cat >/etc/systemd/system/g14-cpu-floor.service <<EOF
[Unit]
Description=Keep the G14 CPU above the 400 MHz park floor
After=multi-user.target

[Service]
Type=oneshot
ExecStart=$FLOOR_SH
RemainAfterExit=yes

[Install]
WantedBy=multi-user.target
EOF
cat >/usr/lib/systemd/system-sleep/g14-cpu-floor <<EOF
#!/bin/sh
case "\$1" in
  post) $FLOOR_SH ;;
esac
EOF
chmod 755 /usr/lib/systemd/system-sleep/g14-cpu-floor
systemctl daemon-reload
systemctl enable --now g14-cpu-floor.service
"$FLOOR_SH"
