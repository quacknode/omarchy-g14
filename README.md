Lightweight toolbar plugin for fan curves, live battery wattage, power limits, charge control, and slash lighting on the ASUS ROG Zephyrus G14.

Needs [asusctl](https://gitlab.com/asus-linux/asusctl). Written for the GA403, which has CPU, GPU, and mid fans.

Matches your system theme. The panel shows discharge/charge watts like G-Helper.

**Silent on AC** stays your quiet day-to-day profile (fans can still ramp when gaming heats up). **Battery mode** auto-applies on unplug: Quiet fans, coding-friendly PPT (30/40/50), boost off, lights down, 60 Hz — without rewriting Silent’s AC limits. Plug back in to return to Silent at 120 Hz. The Battery mode button turns that mode on or off.

**Charge to 100% once** charges past the saved limit for a single charge, then leaves that limit in place.

The first CPU-boost toggle may ask for a password once; that installs `/etc/udev/rules.d/99-g14-sysfs.rules` so boost stays writable afterward. Eco GPU mode still needs a reboot for best battery life.

## Install

```sh
omarchy plugin add https://github.com/quacknode/omarchy-g14.git --enable
```

## Use

Click the fan icon. Silent, Balanced, and Turbo are the firmware profiles Quiet, Balanced, and Performance. Draw a curve, then turn on "Use these curves". At high temperature the firmware can still hold a fan above a curve if the chip is overheating.

The M4 key (Armoury) is not part of the install. To bind it, add this to `~/.config/hypr/bindings.lua`:

```lua
o.bind("code:156", "G14 controls", os.getenv("HOME") .. "/.config/omarchy/plugins/io.github.quacknode.g14/g14-toggle.sh")
```

"Start with the desktop" writes `~/.config/autostart/g14.desktop`.

## Remove

```sh
omarchy plugin remove io.github.quacknode.g14
```

Delete `~/.config/autostart/g14.desktop` if it is there, and remove the key binding if you added one.


<img width="766" height="1800" alt="image" src="https://github.com/user-attachments/assets/b93ac1f4-9cf7-4978-be39-237a4489169f" />

