#!/bin/sh
want_gpu=0
[ "$1" = "--gpu" ] && want_gpu=1

cpu=0
igpu=0
cpu_rpm=0
gpu_rpm=0
mid_rpm=0

for h in /sys/class/hwmon/hwmon*; do
  name=$(cat "$h/name" 2>/dev/null) || continue
  case "$name" in
    k10temp)
      cpu=$(cat "$h/temp1_input" 2>/dev/null || echo 0)
      ;;
    amdgpu)
      igpu=$(cat "$h/temp1_input" 2>/dev/null || echo 0)
      ;;
    asus)
      i=1
      while [ -e "$h/fan${i}_input" ]; do
        label=$(cat "$h/fan${i}_label" 2>/dev/null)
        rpm=$(cat "$h/fan${i}_input" 2>/dev/null || echo 0)
        case "$label" in
          cpu_fan) cpu_rpm=$rpm ;;
          gpu_fan) gpu_rpm=$rpm ;;
          mid_fan) mid_rpm=$rpm ;;
        esac
        i=$((i + 1))
      done
      ;;
  esac
done

nvjson=null
dgpu="off"
for pci in /sys/bus/pci/devices/*; do
  [ "$(cat "$pci/vendor" 2>/dev/null)" = "0x10de" ] || continue
  case $(cat "$pci/class" 2>/dev/null) in
    0x0300*) ;;
    *) continue ;;
  esac
  status=$(cat "$pci/power/runtime_status" 2>/dev/null || echo unknown)
  case "$status" in
    active) dgpu="active" ;;
    suspended) dgpu="suspended" ;;
    *) dgpu="$status" ;;
  esac
  if [ "$want_gpu" = 1 ] && [ "$status" = "active" ]; then
    nv=$(timeout 1 nvidia-smi --query-gpu=temperature.gpu --format=csv,noheader,nounits 2>/dev/null | head -1 | tr -cd '0-9')
    [ -n "$nv" ] && nvjson=$nv
  fi
  break
done

boost=$(cat /sys/devices/system/cpu/cpufreq/boost 2>/dev/null || echo 1)
ac=$(cat /sys/class/power_supply/ACAD/online 2>/dev/null || echo 0)
raw=$(cat /sys/firmware/acpi/platform_profile 2>/dev/null || echo quiet)
profile=$(printf '%s' "$raw" | awk '{ print toupper(substr($0,1,1)) substr($0,2) }')

bat_dir=""
for candidate in /sys/class/power_supply/BAT*; do
  [ -d "$candidate" ] || continue
  bat_dir=$candidate
  break
done

capacity=0
bat_status="Unknown"
watts=null
avg_watts=null
if [ -n "$bat_dir" ]; then
  capacity=$(cat "$bat_dir/capacity" 2>/dev/null || echo 0)
  bat_status=$(cat "$bat_dir/status" 2>/dev/null || echo Unknown)
  voltage=$(cat "$bat_dir/voltage_now" 2>/dev/null || echo 0)
  current=$(cat "$bat_dir/current_now" 2>/dev/null || echo 0)
  power=$(cat "$bat_dir/power_now" 2>/dev/null || echo "")
  if [ -n "$power" ] && [ "$power" -gt 0 ] 2>/dev/null; then
    watts=$(awk -v p="$power" 'BEGIN { printf "%.2f", p / 1000000 }')
  elif [ "$voltage" -gt 0 ] 2>/dev/null && [ "$current" -gt 0 ] 2>/dev/null; then
    watts=$(awk -v v="$voltage" -v c="$current" 'BEGIN { printf "%.2f", (v * c) / 1000000000000 }')
  fi
fi

state_dir=${XDG_STATE_HOME:-$HOME/.local/state}/g14
mkdir -p "$state_dir" 2>/dev/null
state_file=$state_dir/power-avg
if [ -n "$watts" ] && [ "$watts" != "null" ]; then
  signed=$watts
  case "$bat_status" in
    Discharging|Not\ charging) ;;
    Charging) signed=$(awk -v w="$watts" 'BEGIN { printf "%.2f", w }') ;;
    *) ;;
  esac
  {
    echo "$signed"
    [ -f "$state_file" ] && head -n 4 "$state_file"
  } >"$state_file.tmp" 2>/dev/null
  mv "$state_file.tmp" "$state_file" 2>/dev/null
  avg_watts=$(awk '
    NF {
      n += 1
      sum += $1
    }
    END {
      if (n > 0) printf "%.2f", sum / n
    }
  ' "$state_file" 2>/dev/null)
  [ -z "$avg_watts" ] && avg_watts=$watts
else
  rm -f "$state_file" 2>/dev/null
fi

refresh=$(hyprctl -j monitors 2>/dev/null | awk '
  BEGIN { refresh = 0 }
  /"name": "eDP-/ { hit = 1 }
  hit && /"refreshRate":/ {
    gsub(/[^0-9.]/, "", $2)
    refresh = $2
    exit
  }
  END { if (refresh == 0) print "null"; else printf "%.0f", refresh + 0.1 }
')
[ -z "$refresh" ] && refresh=null

brightness=null
for bl in /sys/class/backlight/amdgpu_bl* /sys/class/backlight/intel_backlight /sys/class/backlight/*; do
  [ -e "$bl/brightness" ] || continue
  cur=$(cat "$bl/brightness" 2>/dev/null || echo 0)
  max=$(cat "$bl/max_brightness" 2>/dev/null || echo 0)
  if [ "$max" -gt 0 ] 2>/dev/null; then
    brightness=$(awk -v c="$cur" -v m="$max" 'BEGIN { printf "%d", (c * 100) / m }')
    break
  fi
done

cpu=$(( ${cpu:-0} / 1000 ))
igpu=$(( ${igpu:-0} / 1000 ))

watts_json=${watts:-null}
avg_json=${avg_watts:-null}
[ -z "$watts_json" ] && watts_json=null
[ -z "$avg_json" ] && avg_json=null

logical=$(cat "$state_dir/profile" 2>/dev/null || true)
case "$logical" in
  Quiet|Balanced|Performance|Battery) ;;
  *) logical=$profile ;;
esac

printf '{"ok":true,"cpu":%s,"igpu":%s,"gpu":%s,"fans":[%s,%s,%s],"boost":%s,"ac":%s,"profile":"%s","logical":"%s","capacity":%s,"batStatus":"%s","watts":%s,"avgWatts":%s,"dgpu":"%s","refresh":%s,"brightness":%s}\n' \
  "${cpu:-0}" "${igpu:-0}" "$nvjson" \
  "${cpu_rpm:-0}" "${gpu_rpm:-0}" "${mid_rpm:-0}" \
  "${boost:-1}" "${ac:-0}" "$profile" "$logical" \
  "${capacity:-0}" "$bat_status" "$watts_json" "$avg_json" \
  "$dgpu" "$refresh" "${brightness:-null}"
