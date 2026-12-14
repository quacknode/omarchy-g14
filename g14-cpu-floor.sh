#!/bin/sh
# Zen 4 parks near 400 MHz. Waking from that floor stalls the desktop for a
# moment, and the fan curve then steps on. The kernel's lowest non-linear
# frequency is the floor AMD expects for a responsive core.
set -eu
for policy in /sys/devices/system/cpu/cpufreq/policy*; do
  [ -e "$policy/amd_pstate_lowest_nonlinear_freq" ] || continue
  [ -e "$policy/scaling_min_freq" ] || continue
  floor=$(cat "$policy/amd_pstate_lowest_nonlinear_freq")
  cur=$(cat "$policy/scaling_min_freq")
  if [ "$cur" -lt "$floor" ]; then
    echo "$floor" >"$policy/scaling_min_freq"
  fi
  chmod a+w "$policy/scaling_min_freq" 2>/dev/null || true
done
