# Aero 15 Control Center (GUI)

`aero_control_center.py` is a graphical front end for `p37ec-aero`. It reads and writes the same embedded controller (EC) registers as the command-line tool, so you don't have to type `sudo ./bin/p37ec-aero 0x0D.0 1` by hand.

> **Warning.** This writes to the laptop's embedded controller. The register map is unofficial and comes without warranty. Wrong values can damage hardware. Use at your own risk, and read [Aero 15 Fan Control Registers.md](Aero%2015%20Fan%20Control%20Registers.md) first.
>
> The upstream author also recommends a safer kernel-driver approach: [gigabyte-laptop-wmi](https://github.com/tangalbert919/gigabyte-laptop-wmi).

**Tested on:** _<fill in your model and distro, e.g. Aero 15 KD, Ubuntu 24.04>_

---

## Requirements

- Linux with the `ec_sys` kernel module available (`sudo modprobe ec_sys` must work). The CLI tool loads it automatically.
- Python 3 with Tk: `sudo apt install python3-tk` (Debian/Ubuntu) or `sudo dnf install python3-tkinter` (Fedora).
- The `p37ec-aero` binary (`bin/p37ec-aero` in this repo).
- `pkexec` (polkit) if you want the app to ask for root itself. Otherwise run it with `sudo`.
- If the tool reports permission errors even as root, the upstream README says you may need to disable Secure Boot / trusted computing in UEFI.

No other Python packages are needed.

## Installation

Put `aero_control_center.py` in the root of the repo, next to `bin/`:

```
p37-ec-aero-15/
├── bin/p37ec-aero
├── aero_control_center.py
└── ...
```

The script looks for the tool in this order:

1. The path in the `P37EC` environment variable
2. `bin/p37ec-aero` next to the script
3. `~/AeroControlCenter/p37-ec-aero-15/bin/p37ec-aero`

## Running

```bash
python3 aero_control_center.py        # asks for your password via pkexec
sudo python3 aero_control_center.py   # or run as root directly
P37EC=/path/to/p37ec-aero python3 aero_control_center.py   # custom tool path
```

### Optional desktop launcher

Save as `~/.local/share/applications/aero-control-center.desktop` and fix the path:

```ini
[Desktop Entry]
Type=Application
Name=Aero 15 Control Center
Exec=python3 /path/to/p37-ec-aero-15/aero_control_center.py
Icon=preferences-system
Terminal=false
Categories=System;Settings;
```

---

## Features

The window refreshes from the EC every 2 seconds.

### Dashboard
Live CPU, GPU and motherboard temperatures (MLB = main logic board), both fan RPMs, the detected fan mode, the custom speed setting, the charge mode, and a temperature graph covering about the last 5 minutes.

### Fan
Choose a mode and click **Apply**.

| Mode | What it does | Registers written |
|---|---|---|
| Normal | EC default | `08.6=0`, `0C.4=0`, `0D.0=0` |
| Quiet | Slower fans and no CPU turbo | `08.6=1`, `0C.4=0`, `0D.0=0` |
| Gaming | Faster, louder fans | `08.6=0`, `0C.4=1`, `0D.0=0` |
| Custom - auto max | Fans follow temperature, capped at your ceiling | `08.6=0`, `0C.4=0`, `0D.0=1`, `06.4=0`, `B0`, `B1` |
| Custom - fixed | Constant speed | `08.6=0`, `0C.4=0`, `0D.0=1`, `06.4=1`, `B0`, `B1` |
| Deep control (experimental) | Gigabyte's curve mode | `0D.0=1`, `06.4=1`, `0D.7=1` |

- The speed sliders (30-100%) apply to the two custom modes. "Link both fans" keeps Fan 0 and Fan 1 identical, which the register doc requires.
- The preset buttons (30 / 50 / 70 / 100%) switch to Custom - fixed and apply immediately.
- **The minimum is 30%.** The repo notes that the fans use PWM and lower values are unsafe, so the GUI does not allow them.
- Percent is converted to the register value with `int(pct * 229 / 100)`, which reproduces the repo's table exactly (30% = `0x44` ... 100% = `0xE5`).
- Deep control is unverified: the repo doc says it is unclear where the curve is stored.

### Fan curve (software)
A temperature-to-speed table with five editable points. While the window is open and the curve is enabled:

- Every 2 seconds it takes the hotter of CPU and GPU (a GPU reading of 0 is ignored, since the dGPU may be asleep).
- It interpolates linearly between your points and writes the result to `B0` and `B1` in Custom - fixed mode.
- **Hysteresis:** speed goes up immediately, but only comes down after the temperature drops at least 3 °C.
- **Safety:** at 90 °C or above, or if no valid temperature can be read, it sets 100%. If a write fails, the curve stops and an error is shown.
- If you turn the curve off or close the app, it returns the laptop to Normal mode (`08.6=0`, `0C.4=0`, `0D.0=0`).

Because the curve is run by the app, it stops working if the app is closed, the machine is suspended, or the process is killed. In a hard kill (for example `kill -9`) the fans may stay at their last fixed speed until you set another mode.

Default points: 40 °C → 30%, 55 °C → 40%, 65 °C → 55%, 75 °C → 75%, 85 °C → 100%.

### Battery

| Mode | Registers written |
|---|---|
| Default (charge to 97%) | `0F.2=0`, `C6.0=0`, `A9=0x61` |
| Express charge | `0F.2=1`, `C6.0=0`, `A9=0x61` |
| Custom limit (50-100%) | `0F.2=1`, `C6.0=1`, `A9=<limit as hex>` |

Limiting the charge to around 80% reduces battery wear. Express charge follows the repo notes, which say additional registers may be needed.

### Devices (experimental)
Toggles for camera (`01.6`), Bluetooth (`01.7`), WiFi (`02.6`), touchpad (`03.5`), screen disable (`09.3`) and keyboard backlight (`D7`, values 0-2).

The repo's register notes say these may **not** actually control the hardware on the Aero 15. The tab shows what the EC reports, and writes may have no visible effect. Disabling the screen asks for confirmation first.

### Advanced
Shows the raw output of `p37ec-aero` and lets you write any register by hand. The offset must look like `0x0D.0` or `0xB0`, and the value must be `0`/`1` for a bit or a hex byte like `0xE5`. Each write needs confirmation.

---

## Settings file

Slider positions, the charge limit and the fan curve points are saved on apply and on exit to:

```
~/.config/aero-control/config.json
```

The path is resolved for the user who launched the app (even when it runs as root). Delete the file to reset to defaults. The app does not apply any settings at startup: it only reads the current EC state.

## Command-line equivalents

| GUI action | Command |
|---|---|
| Enable custom mode | `sudo ./bin/p37ec-aero 0x0D.0 1` |
| Fixed speed (not auto-max) | `sudo ./bin/p37ec-aero 0x06.4 1` |
| Set fan 0 / fan 1 to 100% | `sudo ./bin/p37ec-aero 0xB0 0xE5` and `0xB1 0xE5` |
| Back to Normal | `sudo ./bin/p37ec-aero 0x0D.0 0` |

---

## Troubleshooting

| Problem | Fix |
|---|---|
| `No module named 'tkinter'` | Install `python3-tk` (see Requirements). |
| `p37ec-aero not found` | Run from the repo folder, or set `P37EC=/path/to/p37ec-aero`. |
| "No EC values returned" | Check `sudo modprobe ec_sys`. Disable Secure Boot if you get permission errors. Run `sudo ./bin/p37ec-aero` alone to see its error. |
| Window doesn't open via `pkexec` | Run with `sudo python3 aero_control_center.py` instead. |
| Temperatures show `?` | The tool's output format differs from the expected `Name [0xNN]: value`. Check the Advanced tab. |
| Changes seem ignored | The EC or a Windows/BIOS utility may be overriding them. Check the Dashboard's "Fan mode" and "Custom speed setting" after applying. |
| Device toggles do nothing | Expected on the Aero 15; see Devices above. |

## Limitations

- Developed against the register layout in `Aero 15 Fan Control Registers.md` and the output of `bin/p37ec-aero` on an Aero 15. Other models may use different registers and are unsupported.
- The GUI polls by running `p37ec-aero` every 2 seconds, so it is not meant to run unattended for long periods.
- The fan curve is a software loop, not an EC feature (see above).

## Credits and license

Built on top of this repository, itself derived from [jertel/p37-ec](https://github.com/jertel/p37-ec) and [christiansteinert/p37-ec-aero-14](https://github.com/christiansteinert/p37-ec-aero-14). The GUI is released under the same MIT license as the rest of the repo. Not affiliated with GIGA-BYTE Technology Co. Ltd.
