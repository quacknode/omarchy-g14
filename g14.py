#!/usr/bin/env python3

import json
import os
import re
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.abspath(__file__))
PRESETS = os.path.join(ROOT, "presets.json")
AUTOSTART = os.path.expanduser("~/.config/autostart/g14.desktop")
STATE_DIR = os.path.join(os.environ.get("XDG_STATE_HOME", os.path.expanduser("~/.local/state")), "g14")
POWER_MODE_FILE = os.path.join(STATE_DIR, "power-mode")
PROFILE_FILE = os.path.join(STATE_DIR, "profile")
LAST_AC_FILE = os.path.join(STATE_DIR, "last-ac")
LAPTOP_REFRESH_MODES = (60, 120)
BATTERY_PRESET = "Battery"
# GA403 starting points. Slider edits are kept per profile.
# Silent stays quiet via the fan curve, but the CPU must still ramp for UI and games.
# Battery is its own profile: cooler sustained watts, same full slider range.
DEFAULT_PRESETS = {
    # Desk + gaming. Fans stay on the Silent curve; GPU can still go to the firmware ceiling.
    "Quiet": {"spl": 40, "sppt": 60, "fppt": 80, "tgp": 65, "gboost": 25, "gtemp": 87},
    # More sustained power for AC work and longer loads.
    "Balanced": {"spl": 65, "sppt": 80, "fppt": 80, "tgp": 65, "gboost": 25, "gtemp": 87},
    # Firmware ceiling.
    "Performance": {"spl": 80, "sppt": 80, "fppt": 80, "tgp": 65, "gboost": 25, "gtemp": 87},
    # Cooler on DC, with a short spike so the desktop stays smooth. GPU is not pinned at 0.
    BATTERY_PRESET: {"spl": 28, "sppt": 35, "fppt": 60, "tgp": 55, "gboost": 5, "gtemp": 84},
}
USER_UNIT_DIR = os.path.expanduser("~/.config/systemd/user")


def autostart_entry():
    exe = os.path.join(ROOT, "g14.py")
    return (
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Version=1.0\n"
        "Name=G14 controls\n"
        "Comment=Re-apply Zephyrus G14 curves and power limits at login\n"
        f"Exec=/usr/bin/python3 {exe} boot\n"
        "X-GNOME-Autostart-enabled=true\n"
        "NoDisplay=true\n"
    )
PROFILES = ("Quiet", "Balanced", "Performance")
LOGICAL_PROFILES = ("Quiet", "Balanced", "Performance", "Battery")
FANS = ("cpu", "gpu", "mid")
DEFAULT_CURVE = "20c:0,55c:0,63c:40,70c:84,77c:128,85c:176,90c:209,95c:242"
ATTRS = {
    "spl": "ppt_pl1_spl",
    "sppt": "ppt_pl2_sppt",
    "fppt": "ppt_pl3_fppt",
    "tgp": "nv_tgp",
    "gboost": "nv_dynamic_boost",
    "gtemp": "nv_temp_target",
}
CPU_KEYS = ("spl", "sppt", "fppt")
GPU_KEYS = ("tgp", "gboost", "gtemp")
# Full slider capacity. Firmware may temporarily lock GPU attrs to 0..0 on battery.
FULL_LIMIT_BOUNDS = {
    "spl": (15, 80),
    "sppt": (25, 80),
    "fppt": (35, 80),
    "tgp": (0, 65),
    "gboost": (0, 25),
    "gtemp": (75, 87),
}


class CmdError(Exception):
    pass


def run(args):
    # asusctl aborts if it is still printing when its stdout pipe loses the
    # reader. Login builds this panel twice and kills the spare mid-command.
    # A temp file has no reader to hang up, so that write finishes instead.
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        proc = subprocess.run(args, stdout=out, stderr=err)
        out.seek(0)
        err.seek(0)
        return proc.returncode, out.read().decode(errors="replace"), err.read().decode(errors="replace")


def clean(text):
    lines = []
    for line in (text or "").splitlines():
        if line.startswith("[WARN"):
            continue
        stripped = line.strip()
        if stripped:
            lines.append(stripped)
    return lines


def run_ok(args):
    code, out, err = run(args)
    text = "\n".join(part for part in (out, err) if part)
    # asusctl often exits 0 while still printing Error: on dbus failures
    if code != 0 or re.search(r"(?m)^Error:", text):
        lines = clean(err) or clean(out)
        detail = next((line for line in lines if line.startswith("Error:")), None)
        raise CmdError(detail or (lines[-1] if lines else "command failed"))
    return out


def ensure_tuning():
    # asusd "profile tuning" reapplies its saved DC packs, which pin GPU watts at 0.
    # The plugin owns the sliders, so that switch stays off.
    code, out, err = run(["asusctl", "profile", "tuning"])
    text = f"{out}\n{err}".lower()
    if "true" in text and "false" not in text:
        run(["asusctl", "profile", "tuning", "false"])


def canon(name):
    key = str(name or "").strip().lower()
    for profile in PROFILES:
        if profile.lower() == key:
            return profile
    raise CmdError("unknown profile")


def logical_canon(name):
    key = str(name or "").strip().lower()
    for profile in LOGICAL_PROFILES:
        if profile.lower() == key:
            return profile
    raise CmdError("unknown profile")


def preset_slot(name):
    """Profile pack the sliders save into. Battery is its own pack."""
    return logical_canon(name)


def fan_profile(name):
    """Battery shares the Silent fan curve and never writes its own."""
    profile = logical_canon(name)
    return "Quiet" if profile == BATTERY_PRESET else profile


def write_state(path, text):
    os.makedirs(STATE_DIR, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as handle:
        handle.write(text)
    os.replace(tmp, path)


def logical_profile():
    saved = read_text(PROFILE_FILE, "")
    if saved in LOGICAL_PROFILES:
        return saved
    if read_text(POWER_MODE_FILE, "") == "battery":
        return BATTERY_PRESET
    try:
        active, _, _ = read_profiles()
        return active
    except CmdError:
        return "Quiet"


def set_logical_profile(name):
    name = logical_canon(name)
    write_state(PROFILE_FILE, name)
    write_state(POWER_MODE_FILE, "battery" if name == BATTERY_PRESET else "normal")


def last_ac_profile():
    saved = read_text(LAST_AC_FILE, "Quiet")
    return saved if saved in PROFILES else "Quiet"


def set_last_ac_profile(name):
    if name in PROFILES:
        write_state(LAST_AC_FILE, name)


def parse_curves(text):
    fans = {}
    pattern = re.compile(
        r"fan:\s*(\w+),\s*pwm:\s*\(([^)]*)\),\s*temp:\s*\(([^)]*)\),\s*enabled:\s*(true|false)",
        re.I,
    )
    for match in pattern.finditer(text or ""):
        temps = [int(part.strip()) for part in match.group(3).split(",") if part.strip()]
        pwms = [int(part.strip()) for part in match.group(2).split(",") if part.strip()]
        fans[match.group(1).lower()] = {
            "temp": temps,
            "pwm": pwms,
            "enabled": match.group(4).lower() == "true",
        }
    return fans


def parse_armoury(text):
    result = {}
    name = None
    for line in (text or "").splitlines():
        if line and not line.startswith(" ") and line.endswith(":"):
            name = line[:-1].strip()
            result[name] = {}
            continue
        if not name:
            continue
        ranged = re.search(r"current:\s*(\d+)\.\.\[(\d+)\]\.\.(\d+)", line)
        if ranged:
            result[name] = {
                "min": int(ranged.group(1)),
                "value": int(ranged.group(2)),
                "max": int(ranged.group(3)),
            }
            continue
        enum = re.search(r"current:\s*\[(.*)\]", line)
        if enum:
            selected = None
            for part in enum.group(1).split(","):
                part = part.strip()
                if part.startswith("(") and part.endswith(")"):
                    selected = part[1:-1]
            result[name] = {"value": selected}
            continue
        scalar = re.search(r"current:\s*(\d+)\s*$", line)
        if scalar and "value" not in result[name]:
            result[name] = {"value": int(scalar.group(1))}
    return result


def limit_block(armoury, attr):
    info = armoury.get(attr, {})
    value = int(info.get("value", 0) or 0)
    key = next((name for name, armoury_name in ATTRS.items() if armoury_name == attr), None)
    full = FULL_LIMIT_BOUNDS.get(key)
    if full:
        lo, hi = full
    else:
        lo = int(info.get("min", value))
        hi = int(info.get("max", value))
        if hi <= lo:
            hi = lo + 1
    return {
        # Always expose full AC capacity so every profile's sliders stay usable,
        # even when firmware temporarily locks or narrows ranges on battery.
        "min": lo,
        "max": hi,
        "value": value,
    }


def read_profiles():
    out = run_ok(["asusctl", "profile", "get"])
    active = ac = battery = "Quiet"
    for line in out.splitlines():
        match = re.search(r"Active profile:\s*(\w+)", line)
        if match:
            active = canon(match.group(1))
        match = re.search(r"AC profile\s+(\w+)", line)
        if match:
            ac = canon(match.group(1))
        match = re.search(r"Battery profile\s+(\w+)", line)
        if match:
            battery = canon(match.group(1))
    return active, ac, battery


def read_curves():
    curves = {}
    for profile in PROFILES:
        out = run_ok(["asusctl", "fan-curve", "--mod-profile", profile])
        curves[profile] = parse_curves(out)
    return curves


def read_charge():
    out = run_ok(["asusctl", "battery", "info"])
    match = re.search(r"(\d+)\s*%", out)
    return int(match.group(1)) if match else 100


def read_leds():
    raw = read_text("/sys/class/leds/asus::kbd_backlight/brightness", "")
    return {"0": "off", "1": "low", "2": "med", "3": "high"}.get(raw, "med")


SLASH_MODES = (
    "Static",
    "Bounce",
    "Slash",
    "Loading",
    "BitStream",
    "Transmission",
    "Flow",
    "Flux",
    "Phantom",
    "Spectrum",
    "Hazard",
    "Interfacing",
    "Ramp",
    "GameOver",
    "Start",
    "Buzzer",
)

SLASH_SHOW = {
    "boot": ("-B", "showOnBoot"),
    "shutdown": ("-S", "showOnShutdown"),
    "sleep": ("-s", "showOnSleep"),
    "battery": ("-b", "showOnBattery"),
    "warning": ("-w", "showBatteryWarning"),
}


def parse_slash(text):
    state = {
        "enabled": False,
        "brightness": 0,
        "interval": 0,
        "mode": "Bounce",
        "modes": list(SLASH_MODES),
        "showOnBoot": True,
        "showOnShutdown": True,
        "showOnSleep": True,
        "showOnBattery": True,
        "showBatteryWarning": True,
    }
    for line in (text or "").splitlines():
        key, _, value = line.partition(":")
        key = key.strip().lower()
        value = value.strip()
        if not key or not value:
            continue
        if key == "slash led":
            state["enabled"] = value.lower() == "enabled"
        elif key == "brightness":
            state["brightness"] = max(0, min(255, int(value)))
        elif key == "interval":
            state["interval"] = max(0, min(5, int(value)))
        elif key == "mode":
            state["mode"] = value
        elif key == "show on boot":
            state["showOnBoot"] = value.lower() == "true"
        elif key == "show on shutdown":
            state["showOnShutdown"] = value.lower() == "true"
        elif key == "show on sleep":
            state["showOnSleep"] = value.lower() == "true"
        elif key == "show on battery":
            state["showOnBattery"] = value.lower() == "true"
        elif key == "show battery warning":
            state["showBatteryWarning"] = value.lower() == "true"
    return state


def read_slash():
    try:
        modes = clean(run_ok(["asusctl", "slash", "list"]))
        state = parse_slash(run_ok(["asusctl", "slash", "get"]))
        if modes:
            state["modes"] = modes
        state["available"] = True
        return state
    except (CmdError, ValueError):
        return {
            "enabled": False,
            "brightness": 0,
            "interval": 0,
            "mode": "Bounce",
            "modes": list(SLASH_MODES),
            "showOnBoot": False,
            "showOnShutdown": False,
            "showOnSleep": False,
            "showOnBattery": False,
            "showBatteryWarning": False,
            "available": False,
        }


def read_text(path, default=""):
    try:
        with open(path) as handle:
            return handle.read().strip()
    except OSError:
        return default


def on_ac():
    return read_text("/sys/class/power_supply/ACAD/online", "1") == "1"


def gpu_mode(armoury):
    disabled = str(armoury.get("dgpu_disable", {}).get("value", "0"))
    mux = str(armoury.get("gpu_mux_mode", {}).get("value", "1"))
    if disabled == "1":
        return "eco"
    if mux == "0":
        return "ultimate"
    return "hybrid"


def build_snapshot():
    ensure_quiet_gaming_preset()
    active, ac, battery = read_profiles()
    armoury_text = run_ok(["asusctl", "armoury", "list"])
    armoury = parse_armoury(armoury_text)
    limits = {key: limit_block(armoury, attr) for key, attr in ATTRS.items()}
    logical = logical_profile()
    saved = preset_values(logical)
    # Show this profile's saved watts. Firmware often reports GPU 0..0 on DC;
    # the slider range stays at full capacity either way.
    for key, value in saved.items():
        if key not in limits:
            continue
        lo, hi = FULL_LIMIT_BOUNDS.get(key, (limits[key]["min"], limits[key]["max"]))
        limits[key]["min"] = lo
        limits[key]["max"] = hi
        limits[key]["value"] = int(value)
    return {
        "ok": True,
        "profile": logical,
        "firmwareProfile": active,
        "acProfile": ac,
        "batteryProfile": battery,
        "ac": 1 if on_ac() else 0,
        "curves": read_curves(),
        "limits": limits,
        "charge": read_charge(),
        "leds": read_leds(),
        "slash": read_slash(),
        "boost": 1 if read_text("/sys/devices/system/cpu/cpufreq/boost", "1") == "1" else 0,
        "gpuMode": gpu_mode(armoury),
        "reboot": read_text("/sys/devices/virtual/firmware-attributes/asus-armoury/pending_reboot", "0") == "1",
        "autostart": autostart_on(),
        "powerMode": "battery" if logical == BATTERY_PRESET else "normal",
    }


def emit(extra=None):
    snap = build_snapshot()
    if extra:
        snap.update(extra)
    print(json.dumps(snap))


def load_presets():
    if not os.path.exists(PRESETS):
        return {}
    try:
        with open(PRESETS) as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def save_presets(data):
    os.makedirs(os.path.dirname(PRESETS), exist_ok=True)
    tmp = PRESETS + ".tmp"
    with open(tmp, "w") as handle:
        json.dump(data, handle)
    os.replace(tmp, PRESETS)


def power_mode():
    return read_text(POWER_MODE_FILE, "normal") or "normal"


def set_power_mode(mode):
    os.makedirs(STATE_DIR, exist_ok=True)
    tmp = POWER_MODE_FILE + ".tmp"
    with open(tmp, "w") as handle:
        handle.write(mode)
    os.replace(tmp, POWER_MODE_FILE)


def ensure_default_presets():
    """Seed any missing profile pack. Existing slider edits are left alone."""
    presets = load_presets()
    changed = False
    for name, defaults in DEFAULT_PRESETS.items():
        slot = presets.get(name)
        if not isinstance(slot, dict) or not slot:
            presets[name] = dict(defaults)
            changed = True
            continue
        for key, value in defaults.items():
            if key not in slot:
                slot[key] = value
                changed = True
        presets[name] = slot
    if changed:
        save_presets(presets)
    return changed


def ensure_quiet_gaming_preset():
    return ensure_default_presets()


def install_power_watcher():
    """Install a user service that polls AC online.

    systemd.path + PathModified cannot watch sysfs power_supply attrs: the
    kernel does not emit inotify MODIFY for those files, so the old path unit
    never started g14-power.service on plug/unplug.
    """
    os.makedirs(USER_UNIT_DIR, exist_ok=True)
    oneshot_dst = os.path.join(USER_UNIT_DIR, "g14-power.service")
    watch_dst = os.path.join(USER_UNIT_DIR, "g14-power-watch.service")
    path_dst = os.path.join(USER_UNIT_DIR, "g14-power.path")
    exe = os.path.join(ROOT, "g14.py")
    oneshot = (
        "[Unit]\n"
        "Description=G14 apply AC or battery power mode\n"
        "After=graphical-session.target\n"
        "\n"
        "[Service]\n"
        "Type=oneshot\n"
        f"ExecStart=/usr/bin/python3 {exe} power-source auto\n"
    )
    watch = (
        "[Unit]\n"
        "Description=G14 watch AC adapter and switch Silent/Battery mode\n"
        "After=graphical-session.target\n"
        "PartOf=graphical-session.target\n"
        "\n"
        "[Service]\n"
        "Type=simple\n"
        "Restart=on-failure\n"
        "RestartSec=2\n"
        f"ExecStart=/usr/bin/python3 {exe} watch-power\n"
        "\n"
        "[Install]\n"
        "WantedBy=default.target\n"
    )
    with open(oneshot_dst, "w") as handle:
        handle.write(oneshot)
    with open(watch_dst, "w") as handle:
        handle.write(watch)
    run(["systemctl", "--user", "daemon-reload"])
    # Drop the broken inotify path unit if a previous install left it around.
    run(["systemctl", "--user", "disable", "--now", "g14-power.path"])
    try:
        os.remove(path_dst)
    except FileNotFoundError:
        pass
    run(["systemctl", "--user", "enable", "--now", "g14-power-watch.service"])


def soft(fn, notes, *args):
    try:
        fn(*args)
    except (CmdError, OSError) as exc:
        notes.append(str(exc))


def preset_values(profile):
    ensure_default_presets()
    defaults = dict(DEFAULT_PRESETS.get(profile, {}))
    values = dict(defaults)
    saved = load_presets().get(profile)
    if isinstance(saved, dict) and saved:
        for key in ATTRS:
            if key not in saved:
                continue
            values[key] = int(saved[key])
    return values


def apply_preset(profile):
    values = preset_values(profile)
    pairs = [(key, values[key]) for key in ATTRS if key in values]
    if not pairs:
        return False
    apply_limits(pairs, profile, remember=False)
    return True


def range_locked(info):
    if "min" not in info or "max" not in info:
        return False
    return int(info["max"]) <= int(info["min"])


def current_limits():
    armoury = parse_armoury(run_ok(["asusctl", "armoury", "list"]))
    values = {}
    for key, attr in ATTRS.items():
        info = armoury.get(attr, {})
        if "value" in info:
            values[key] = int(info["value"])
        values.setdefault("_ranges", {})[key] = info
    return values


def set_attr(key, value):
    run_ok(["asusctl", "armoury", "set", ATTRS[key], str(int(value))])


def apply_limits(pairs, profile, remember=True):
    ensure_tuning()
    current = current_limits()
    ranges = current.get("_ranges", {})
    intended = {}
    wanted = {}
    for key, value in pairs:
        if key not in ATTRS:
            raise CmdError("unknown limit")
        value = int(value)
        info = ranges.get(key, {})
        intended[key] = value
        # A locked 0..0 GPU range is temporary (dGPU asleep). Still try the write,
        # and always remember the requested watts so the slider does not collapse.
        if not range_locked(info):
            if "min" in info:
                value = max(int(info["min"]), value)
            if "max" in info:
                value = min(int(info["max"]), value)
        wanted[key] = value

    if all(key in wanted for key in CPU_KEYS):
        if wanted["sppt"] < wanted["spl"]:
            wanted["sppt"] = wanted["spl"]
        if wanted["fppt"] < wanted["sppt"]:
            wanted["fppt"] = wanted["sppt"]

    order_up = ("fppt", "sppt", "spl", "tgp", "gboost", "gtemp")
    order_down = ("spl", "sppt", "fppt", "tgp", "gboost", "gtemp")
    raised = [key for key in order_up if key in wanted and wanted[key] > current.get(key, wanted[key])]
    lowered = [key for key in order_down if key in wanted and wanted[key] < current.get(key, wanted[key])]
    for key in raised + lowered:
        try:
            set_attr(key, wanted[key])
        except CmdError:
            continue

    if remember:
        presets = load_presets()
        slot = presets.get(profile, {})
        if not isinstance(slot, dict):
            slot = {}
        for key, value in intended.items():
            if key in FULL_LIMIT_BOUNDS:
                lo, hi = FULL_LIMIT_BOUNDS[key]
                value = max(lo, min(hi, value))
            slot[key] = value
        presets[profile] = slot
        save_presets(presets)


def profile_enabled(profile):
    fans = parse_curves(run_ok(["asusctl", "fan-curve", "--mod-profile", profile]))
    return any(info.get("enabled") for info in fans.values())


def cmd_apply(profile, fan, data):
    profile = fan_profile(profile)
    fan = fan.lower()
    if fan not in ("cpu", "gpu", "mid"):
        raise CmdError("unknown fan")
    points = [part.strip() for part in data.split(",") if part.strip()]
    if len(points) != 8:
        raise CmdError("a curve needs 8 points")
    keep = profile_enabled(profile)
    run_ok(["asusctl", "fan-curve", "--mod-profile", profile, "--fan", fan, "--data", ",".join(points)])
    if keep:
        run_ok(["asusctl", "fan-curve", "--mod-profile", profile, "--enable-fan-curves", "true"])


def autostart_on():
    return os.path.isfile(AUTOSTART)


def cmd_autostart(flag):
    on = str(flag).lower() in ("1", "true", "on", "yes")
    if on:
        os.makedirs(os.path.dirname(AUTOSTART), exist_ok=True)
        tmp = AUTOSTART + ".tmp"
        with open(tmp, "w") as handle:
            handle.write(autostart_entry())
        os.replace(tmp, AUTOSTART)
        return
    try:
        os.remove(AUTOSTART)
    except FileNotFoundError:
        pass


def cmd_boot():
    last = None
    for _ in range(5):
        try:
            ensure_quiet_gaming_preset()
            install_power_watcher()
            cmd_power_source("auto")
            active, _, _ = read_profiles()
            if profile_enabled(active):
                run_ok(["asusctl", "fan-curve", "--mod-profile", active, "--enable-fan-curves", "true"])
            return
        except CmdError as exc:
            last = exc
            time.sleep(1)
    if last:
        raise last


def cmd_default(profile):
    profile = fan_profile(profile)
    for fan in FANS:
        run_ok(["asusctl", "fan-curve", "--mod-profile", profile, "--fan", fan, "--data", DEFAULT_CURVE])
    run_ok(["asusctl", "fan-curve", "--mod-profile", profile, "--enable-fan-curves", "true"])


def cmd_enable(profile, flag):
    value = "true" if str(flag).lower() in ("1", "true", "on", "yes") else "false"
    run_ok(["asusctl", "fan-curve", "--mod-profile", fan_profile(profile), "--enable-fan-curves", value])


def hold_cpu_floor():
    """Raise scaling_min_freq to AMD's lowest non-linear clock when permitted."""
    base = "/sys/devices/system/cpu/cpufreq"
    try:
        policies = sorted(
            name for name in os.listdir(base) if name.startswith("policy")
        )
    except OSError:
        return
    for name in policies:
        policy = os.path.join(base, name)
        floor = read_text(os.path.join(policy, "amd_pstate_lowest_nonlinear_freq"), "")
        path = os.path.join(policy, "scaling_min_freq")
        cur = read_text(path, "")
        if not floor.isdigit() or not cur.isdigit():
            continue
        if int(cur) >= int(floor):
            continue
        try:
            with open(path, "w") as handle:
                handle.write(floor)
        except OSError:
            return


def reassert_epp():
    """Quiet's firmware default EPP is Power, which parks cores around 400 MHz."""
    if read_text("/sys/devices/system/cpu/cpu0/cpufreq/energy_performance_preference", "") != "power":
        return
    try:
        run_ok(["asusctl", "profile", "set", fan_profile(logical_profile())])
    except CmdError:
        pass


def cmd_use(profile):
    """Select one profile. Battery is exclusive with Silent, Balanced, and Turbo."""
    profile = logical_canon(profile)
    notes = []
    firmware = fan_profile(profile)
    # Record the choice first so a later watt-limit error cannot leave the
    # cable watcher thinking the switch already happened.
    set_logical_profile(profile)
    try:
        # Always re-set, even when the name is unchanged, so EPP is pushed again.
        # A power event puts Quiet back on EPP=power without renaming the profile.
        run_ok(["asusctl", "profile", "set", firmware])
    except CmdError as exc:
        notes.append(str(exc))
    try:
        apply_preset(profile)
    except CmdError as exc:
        notes.append(str(exc))
    # Boost stays on in every profile. Turning it off parks the CPU and makes
    # typing stutter (a freeze, then the held key repeating).
    soft(cmd_boost, notes, 1)
    if profile == BATTERY_PRESET:
        soft(cmd_leds, notes, "off")
        soft(cmd_slash, notes, ["off"])
        soft(cmd_slash, notes, ["show", "battery", "false"])
    elif on_ac():
        set_last_ac_profile(profile)


def cmd_remember(which, profile):
    flag = {"ac": "-a", "battery": "-b"}.get(which)
    if not flag:
        raise CmdError("say ac or battery")
    run_ok(["asusctl", "profile", "set", flag, canon(profile)])


def cmd_gpu(mode):
    mode = mode.lower()
    if mode == "hybrid":
        writes = (("dgpu_disable", "0"), ("gpu_mux_mode", "1"))
    elif mode == "eco":
        writes = (("dgpu_disable", "1"),)
    elif mode == "ultimate":
        writes = (("dgpu_disable", "0"), ("gpu_mux_mode", "0"))
    else:
        raise CmdError("unknown gpu mode")
    for attr, value in writes:
        run_ok(["asusctl", "armoury", "set", attr, value])


def cmd_battery(limit):
    limit = int(limit)
    if limit < 20 or limit > 100:
        raise CmdError("charge limit is 20 to 100")
    run_ok(["asusctl", "battery", "limit", str(limit)])


def cmd_battery_oneshot():
    run_ok(["asusctl", "battery", "oneshot"])


def cmd_leds(level):
    level = level.lower()
    if level not in ("off", "low", "med", "high"):
        raise CmdError("brightness is off, low, med, or high")
    run_ok(["asusctl", "leds", "set", level])


def flag_bool(value):
    text = str(value).lower()
    if text in ("1", "true", "on", "yes"):
        return True
    if text in ("0", "false", "off", "no"):
        return False
    raise CmdError("say true or false")


def cmd_slash(args):
    if not args:
        raise CmdError("slash needs an action")
    action = args[0].lower()
    if action in ("on", "enable", "true", "1"):
        run_ok(["asusctl", "slash", "set", "--enable"])
        return
    if action in ("off", "disable", "false", "0"):
        run_ok(["asusctl", "slash", "set", "--disable"])
        return
    if action == "brightness" and len(args) == 2:
        value = int(args[1])
        if value < 0 or value > 255:
            raise CmdError("slash brightness is 0 to 255")
        run_ok(["asusctl", "slash", "set", "-l", str(value)])
        return
    if action == "interval" and len(args) == 2:
        value = int(args[1])
        if value < 0 or value > 5:
            raise CmdError("slash interval is 0 to 5")
        run_ok(["asusctl", "slash", "set", "--interval", str(value)])
        return
    if action == "mode" and len(args) == 2:
        mode = args[1]
        known = {name.lower(): name for name in SLASH_MODES}
        try:
            listed = {name.lower(): name for name in clean(run_ok(["asusctl", "slash", "list"]))}
            known.update(listed)
        except CmdError:
            pass
        canon_mode = known.get(mode.lower())
        if not canon_mode:
            raise CmdError("unknown slash mode")
        run_ok(["asusctl", "slash", "set", "--mode", canon_mode])
        return
    if action == "show" and len(args) == 3:
        flag = SLASH_SHOW.get(args[1].lower())
        if not flag:
            raise CmdError("show target is boot, shutdown, sleep, battery, or warning")
        run_ok(["asusctl", "slash", "set", flag[0], "true" if flag_bool(args[2]) else "false"])
        return
    raise CmdError("slash action is on, off, brightness, interval, mode, or show")


def install_boost_perms():
    helper = os.path.join(ROOT, "g14-install-perms.sh")
    code, out, err = run(["pkexec", helper])
    if code != 0:
        lines = clean(err) or clean(out)
        raise CmdError(lines[-1] if lines else "could not install boost permissions")


def write_boost(bit):
    path = "/sys/devices/system/cpu/cpufreq/boost"
    with open(path, "w") as handle:
        handle.write(bit)


def cmd_boost(value):
    bit = "1" if str(value) in ("1", "true", "on") else "0"
    try:
        write_boost(bit)
        return
    except OSError:
        pass
    install_boost_perms()
    try:
        write_boost(bit)
    except OSError as exc:
        raise CmdError(str(exc)) from exc


def laptop_monitor():
    code, out, err = run(["hyprctl", "-j", "monitors"])
    if code != 0:
        raise CmdError(clean(err)[-1] if clean(err) else "hyprctl monitors failed")
    try:
        monitors = json.loads(out)
    except json.JSONDecodeError as exc:
        raise CmdError("could not read monitors") from exc
    for monitor in monitors:
        name = str(monitor.get("name") or "")
        if name.startswith("eDP-"):
            return monitor
    raise CmdError("laptop panel not found")


def persist_laptop_refresh(width, height, rate):
    path = os.path.expanduser("~/.config/hypr/hyprmoncfg-monitors.lua")
    if not os.path.isfile(path):
        return
    try:
        with open(path) as handle:
            text = handle.read()
    except OSError:
        return
    pattern = re.compile(
        rf'(output\s*=\s*"desc:Samsung Display Corp\.[^"]*"\s*,\s*\n\s*mode\s*=\s*")'
        rf"\d+x\d+@\d+(?:\.\d+)?"
        rf'(")',
        re.M,
    )
    replacement = rf"\g<1>{width}x{height}@{rate:.2f}\2"
    updated, count = pattern.subn(replacement, text, count=1)
    if count != 1:
        return
    tmp = path + ".tmp"
    try:
        with open(tmp, "w") as handle:
            handle.write(updated)
        os.replace(tmp, path)
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass


def cmd_refresh(rate):
    rate = int(rate)
    if rate not in LAPTOP_REFRESH_MODES:
        raise CmdError("refresh is 60 or 120")
    monitor = laptop_monitor()
    name = monitor["name"]
    width = int(monitor["width"])
    height = int(monitor["height"])
    x = int(monitor["x"])
    y = int(monitor["y"])
    scale = monitor.get("scale", 1)
    vrr = 1 if monitor.get("vrr") else 0
    sdr_min = monitor.get("sdrMinLuminance", 0.2)
    sdr_max = monitor.get("sdrMaxLuminance", 80)
    # Glacier/Omarchy uses Hyprland's Lua config path; keyword monitors are rejected.
    lua = (
        "hl.monitor({"
        f' output = "{name}",'
        f' mode = "{width}x{height}@{rate:.2f}",'
        f' position = "{x}x{y}",'
        f" scale = {scale},"
        f" vrr = {vrr},"
        f" sdr_min_luminance = {sdr_min},"
        f" sdr_max_luminance = {sdr_max},"
        " })"
    )
    run_ok(["hyprctl", "eval", lua])
    persist_laptop_refresh(width, height, rate)


def cmd_brightness(percent):
    percent = max(1, min(100, int(percent)))
    code, out, err = run(["brightnessctl", "-d", "amdgpu_bl2", "set", f"{percent}%"])
    if code != 0:
        code, out, err = run(["brightnessctl", "set", f"{percent}%"])
    if code != 0:
        lines = clean(err) or clean(out)
        raise CmdError(lines[-1] if lines else "brightnessctl failed")


def cmd_power_source(which):
    """On unplug select Battery; on plug restore the last AC profile.

    A manual profile pick stays until the cable actually changes.
    """
    mode = which.lower()
    if mode == "auto":
        mode = "ac" if on_ac() else "battery"
    if mode == "battery":
        cmd_use(BATTERY_PRESET)
    elif mode in ("ac", "off"):
        cmd_use(last_ac_profile())
    else:
        raise CmdError("power-source is auto, ac, battery, or off")
    return ""


def _watch_log(line):
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        with open(os.path.join(STATE_DIR, "watch.log"), "a") as handle:
            handle.write(f"{time.strftime('%H:%M:%S')} {line}\n")
    except OSError:
        pass


def cmd_watch_power():
    """Poll AC online. sysfs does not emit inotify, so systemd.path never fired.

    Switches only when the cable changes, and retries if that switch fails.
    A manual profile pick stays until the next plug or unplug.
    """
    last = None
    while True:
        now = on_ac()
        time.sleep(0.6)
        hold_cpu_floor()
        reassert_epp()
        if on_ac() != now:
            continue
        if now == last:
            continue
        try:
            cmd_power_source("auto")
        except CmdError as exc:
            _watch_log(f"ac={int(now)} failed: {exc}")
            continue
        last = now
        _watch_log(f"ac={int(now)} profile={logical_profile()}")


def cmd_optimize():
    # Manual kick of the same preservative battery mode (also used by the AC watcher).
    return cmd_power_source("battery")

def main():
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help", "help"):
        print(
            "usage: g14.py snapshot|use|remember|apply|enable|default|limits|"
            "battery|battery-oneshot|leds|slash|boost|gpu|refresh|brightness|"
            "power-source|watch-power|optimize|autostart|boot"
        )
        return
    cmd = args[0]
    if cmd == "snapshot":
        emit()
        return
    if cmd == "watch-power" and len(args) == 1:
        cmd_watch_power()
        return
    note = None
    if cmd == "use" and len(args) == 2:
        cmd_use(args[1])
    elif cmd == "remember" and len(args) == 3:
        cmd_remember(args[1], args[2])
    elif cmd == "apply" and len(args) == 4:
        cmd_apply(args[1], args[2], args[3])
    elif cmd == "enable" and len(args) == 3:
        cmd_enable(args[1], args[2])
    elif cmd == "default" and len(args) == 2:
        cmd_default(args[1])
    elif cmd == "limits" and len(args) >= 4 and len(args) % 2 == 0:
        pairs = list(zip(args[2::2], args[3::2]))
        apply_limits(pairs, preset_slot(args[1]))
    elif cmd == "battery" and len(args) == 2:
        cmd_battery(args[1])
    elif cmd == "battery-oneshot" and len(args) == 1:
        cmd_battery_oneshot()
    elif cmd == "leds" and len(args) == 2:
        cmd_leds(args[1])
    elif cmd == "slash" and len(args) >= 2:
        cmd_slash(args[1:])
    elif cmd == "boost" and len(args) == 2:
        cmd_boost(args[1])
    elif cmd == "gpu" and len(args) == 2:
        cmd_gpu(args[1])
        note = "GPU mode is stored for the next boot."
    elif cmd == "refresh" and len(args) == 2:
        cmd_refresh(args[1])
    elif cmd == "brightness" and len(args) == 2:
        cmd_brightness(args[1])
    elif cmd == "power-source" and len(args) == 2:
        note = cmd_power_source(args[1])
    elif cmd == "optimize" and len(args) == 1:
        note = cmd_optimize()
    elif cmd == "autostart" and len(args) == 2:
        cmd_autostart(args[1])
        if str(args[1]).lower() in ("1", "true", "on", "yes"):
            install_power_watcher()
    elif cmd == "boot" and len(args) == 1:
        cmd_boot()
    else:
        raise CmdError("unknown command")
    emit({"note": note} if note else None)


if __name__ == "__main__":
    try:
        main()
    except CmdError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
