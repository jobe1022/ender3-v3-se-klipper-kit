# Ender-3 V3 SE Klipper Kit

Everything you need to run a **Creality Ender-3 V3 SE** on Klipper, including the
**stock screen and knob** with a KlipperScreen-style interface:

- **Printer config** with Creality's stock values (2500 mm/s² acceleration,
  250 mm/s, stock probe offsets and extruder steps). It has no personal tuning,
  so it's a safe starting point.
- **PRTouch** (the load cell under the bed) for automatic Z offset
- **Macros**: `PRINT_START` (heat, home, adaptive mesh, purge), `PRINT_END`,
  load/unload filament
- **Screen UI** on the original 2.8" display: icons, live temperatures, file list
  sorted by date with thumbnails, print status with preview, exclude object,
  bed mesh colour map, jog, preheat, filament load/unload, every macro
- **Mainboard firmware build settings** and an installer

<p align="center"><img src="docs/screen_preview.png" width="720"></p>

> Works with the Ender-3 V3 SE mainboard (CR4NS200320C13, GD32F303/STM32F103).
> The screen runs through the mainboard's serial bridge, so it needs the
> [jpcurti/ender3-v3-se-klipper-with-display](https://github.com/jpcurti/ender3-v3-se-klipper-with-display)
> Klipper fork. That fork is also where PRTouch support comes from.

---

## What you need

- The printer (stock mainboard, stock screen)
- A Raspberry Pi (3B or newer, Zero 2 W works) with a microSD card of 8 GB or more, and its power supply
- A USB cable from the Pi to the printer's USB port
- A second microSD card, 32 GB or smaller, formatted **FAT32**, to flash the printer
- A computer on the same network

No changes to the screen firmware are needed: the UI draws everything itself.

---

## 1. Prepare the Raspberry Pi

1. Install **Raspberry Pi Imager** on your computer.
2. Choose your Pi model, then **Raspberry Pi OS Lite (64-bit)**.
3. Open the settings (the gear icon, or *Edit settings*) and set:
   - hostname, e.g. `v3se`
   - a username (e.g. `pi`) and password
   - your Wi-Fi network (skip this if you'll use Ethernet)
   - **Services → Enable SSH**
4. Write the card, put it in the Pi and power it on. Wait about 2 minutes.
5. Connect from your computer:
   ```
   ssh pi@v3se.local
   ```
   (Windows: use PowerShell or Command Prompt. If `v3se.local` isn't found, use the
   Pi's IP address from your router.)
6. Update the Pi and install git:
   ```bash
   sudo apt-get update && sudo apt-get full-upgrade -y
   sudo apt-get install git -y
   ```

## 2. Install KIAUH

[KIAUH](https://github.com/dw-0/kiauh) installs Klipper, Moonraker and the web interface.

```bash
cd ~ && git clone https://github.com/dw-0/kiauh.git
```

Tell KIAUH about the Ender-3 V3 SE fork **before** installing Klipper:

```bash
echo "https://github.com/Klipper3d/klipper" > ~/kiauh/klipper_repos.txt
echo "https://github.com/jpcurti/ender3-v3-se-klipper-with-display" >> ~/kiauh/klipper_repos.txt
```

## 3. Install Klipper (the fork), Moonraker and Mainsail

```bash
./kiauh/kiauh.sh
```

1. **Settings** (6) → **Set custom Klipper repository** (1) → pick
   `jpcurti/ender3-v3-se-klipper-with-display`, branch `main`. Go back to the main menu.
2. **Install** (1) → **Klipper** (Python 3, 1 instance)
3. **Install** → **Moonraker**
4. **Install** → **Mainsail** (or Fluidd). Say yes to the macros config
   (`mainsail.cfg` / `fluidd.cfg`).
5. Quit KIAUH.

Already running Klipper from upstream? Do step 1 the same way and KIAUH will switch
your existing install to the fork.

## 4. Get this kit

```bash
cd ~ && git clone https://github.com/jobe1022/ender3-v3-se-klipper-kit.git
```

## 5. Build and flash the mainboard firmware

This replaces Creality's Marlin firmware on the printer's mainboard with Klipper.
The settings are in `firmware/ender3_v3_se.config`; the installer builds it:

```bash
~/ender3-v3-se-klipper-kit/install.sh --build-firmware
```

It prints the name of the new file, e.g. `~/fw12141530.bin`. Copy it to your computer:

```
scp pi@v3se.local:~/fw*.bin .
```

Then:

1. Copy the `.bin` file onto the FAT32 microSD card (only that file on the card).
2. Power the printer **off**, put the card into the printer, power it **on**.
3. Wait **2 minutes**. The screen stays blank or shows the boot logo; that's normal.
4. Power off, remove the card, connect the printer to the Pi with USB, power on.

> The bootloader skips a file name it has flashed before. The installer gives
> each build a new name; if you build by hand, rename the file each time.

<details>
<summary>Building by hand with <code>make menuconfig</code></summary>

```bash
cd ~/klipper && make menuconfig
```

- [x] Enable extra low-level configuration options
- Micro-controller Architecture: **STMicroelectronics STM32**
- Processor model: **STM32F103**
- Bootloader offset: **28KiB bootloader**
- Communication interface: **Serial (on USART1 PA10/PA9)**
- Baud rate: **250000**
- [x] **Enable serial bridge**, then [x] **USART2** (this is what reaches the screen)

`make clean && make`, and the file is `~/klipper/out/klipper.bin`.
</details>

## 6. Install the printer config and screen

For a **fresh setup** (installs printer.cfg, prtouch.cfg, macros.cfg and the screen;
any existing files are backed up with a date suffix):

```bash
~/ender3-v3-se-klipper-kit/install.sh --full
```

**Already have a working printer.cfg** and only want the screen:

```bash
~/ender3-v3-se-klipper-kit/install.sh
```

This links the screen modules into Klipper, adds `[include v3se_screen.cfg]` to
your printer.cfg and comments out any old `[e3v3se_display]` / `[display]` section.
If you're not using the kit's printer.cfg, check that yours has the PRTouch
sections (`prtouch.cfg`), `[exclude_object]` and a `[virtual_sdcard]`
(from mainsail.cfg/fluidd.cfg).

The installer also finds the printer's USB port and writes it into
`[mcu] serial:`. If it can't, run `ls /dev/serial/by-id/` and copy the
result into printer.cfg yourself.

Restart Klipper:

```bash
sudo systemctl restart klipper
```

Open `http://v3se.local` in a browser. The screen shows the home page within a
few seconds of Klipper starting.

## 7. First start checks

Do these in order. The console in Mainsail/Fluidd accepts every command below,
and most are on the screen too.

| Check | How |
|---|---|
| Screen draws cleanly | `TJC_SCREEN_TEST` shows font sizes and colours. Garbage or stripes: see Troubleshooting. |
| Knob | Turning moves the selection, a click opens it, a **long press goes back**. |
| Endstops | `QUERY_ENDSTOPS`, then press each switch by hand and run it again. |
| Motors go the right way | Move each axis 10 mm from the screen (**Prepare → Move**) before homing. |
| Home | `G28` (screen: **Prepare → Auto home**). |
| PID tune nozzle | `PID_CALIBRATE HEATER=extruder TARGET=210`, then `SAVE_CONFIG` |
| PID tune bed | `PID_CALIBRATE HEATER=heater_bed TARGET=60`, then `SAVE_CONFIG` |
| Z offset | Screen **Leveling → Auto Z (PRTouch)**, or run `PRTOUCH_PROBE_ZOFFSET`. It heats, wipes the nozzle and measures; then `SAVE_CONFIG`. Prefer paper? **Leveling → Paper test Z**. |
| Bed mesh | **Leveling → Mesh at 60C**, then `SAVE_CONFIG`. **Mesh map** shows it. |
| Bed screws (optional) | **Leveling → Measure screws**, then **Screw results** tells you how far to turn each knob. |
| Extruder steps (optional) | Mark the filament 120 mm above the extruder, extrude 100 mm, measure. New `rotation_distance` = 7.53 × actual / 100. |

## 8. Slicer settings

**Start G-code**

- OrcaSlicer / PrusaSlicer / SuperSlicer:
  ```
  PRINT_START BED=[bed_temperature_initial_layer_single] EXTRUDER=[nozzle_temperature_initial_layer]
  ```
- Cura:
  ```
  PRINT_START BED={material_bed_temperature_layer_0} EXTRUDER={material_print_temperature_layer_0}
  ```

**End G-code:** `PRINT_END`

**Also turn on:**

- **Label objects** (Orca: *Others → Label objects*, Prusa: *Output options → Label
  objects: Firmware-specific*, Cura: Moonraker/Klipper plugin or the
  *Label objects* post-processing script). This makes the adaptive mesh only probe
  where the parts are, and lets you cancel one part from the screen.
- **Thumbnails**, so the file list and print screen show a preview:
  - Orca: *Printer settings → Basic information → G-code thumbnails*: `96x96/PNG`
  - PrusaSlicer: *Printer settings → General → G-code thumbnails*: `96x96/PNG`
  - Cura: *Extensions → Post Processing → Create Thumbnail*, 96 × 96
- Printer: bed 220 × 220, height 250, G-code flavour **Klipper**.
- Max acceleration 2500, retraction about 0.8 mm at 40 mm/s to start with
  (direct drive).

## Using the screen

| Page | What's there |
|---|---|
| **Home** | Print, Prepare, Temperature, Control, Leveling, Macros |
| **Print** | Files, newest first, with thumbnails. Pick one to see a preview, then Print. |
| **Print status** | Preview, progress, time left, temperatures, speed. Click for Pause / Resume / Cancel, Tune (speed, flow, fan, temperatures, Z offset) and **Exclude object**. |
| **Prepare** | Home, Move (jog), Load / Unload filament (50 mm), motors off |
| **Temperature** | Nozzle / bed targets, Preheat PLA / PETG / ABS, Cool down |
| **Leveling** | Auto Z (PRTouch), Paper test Z, Mesh at 60C, quick cold mesh, mesh map, mesh data, measure screws |
| **Macros** | Every macro that doesn't start with `_` |

Knob: turn = move, click = select, **long press = back** (or cancel an edit).
Long press on Home redraws the whole screen.

## Customising

Put your changes in **`v3se_screen_custom.cfg`** in your config folder. The installer
creates it once and never overwrites it. `v3se_screen.cfg` is a link into this
repository and gets replaced on updates, so don't edit it.

The example file shows how to:

- change preheat temperatures, load/unload length and mesh temperature
- add a tile for your own macro, or a value you adjust with the knob
- hide a built-in tile
- change printer name, brightness and drawing speed

Restart Klipper after editing.

### Screen commands

| Command | Does |
|---|---|
| `TJC_SCREEN_REDRAW` | Repaint everything |
| `TJC_SCREEN_BRIGHTNESS VALUE=0..64` | Backlight |
| `TJC_SCREEN_TEST` | Font and colour test page |
| `TJC_SCREEN_OPEN SCREEN=files` | Jump to files, objects, macros, move or mesh |

## Updating

The installer adds this kit to Moonraker's update manager, so it appears in
Mainsail/Fluidd under **Machine → Update Manager** next to Klipper. Or by hand:

```bash
cd ~/ender3-v3-se-klipper-kit && git pull && ./install.sh
sudo systemctl restart klipper
```

Your `printer.cfg`, `macros.cfg` and `v3se_screen_custom.cfg` are never changed by
an update.

## Troubleshooting

**The screen stays dark or shows the Creality logo.**
Check `klippy.log` for `v3se_screen`. "the mainboard firmware has no serial
bridge" means the firmware was built without *Enable serial bridge / USART2*:
rebuild it (step 5). Also check there's no leftover `[e3v3se_display]` section.

**Stripes, coloured blocks or random symbols.**
The screen was sent data faster than it can draw. In `v3se_screen_custom.cfg`:
```
[v3se_screen]
screen_speed: 300000
```
(the default is 400000; lower is slower but safer). If it draws cleanly, you can
try 600000 for faster page changes.

**`mcu 'mcu': Unable to connect`.**
Wrong serial path, or the firmware wasn't flashed. `ls /dev/serial/by-id/`, put
the result in `[mcu] serial:`. If nothing is listed, re-flash with a new file name.

**`Unknown config section 'prtouch'` / `'hx711s'`.**
Klipper is upstream, not the fork. Redo step 3, part 1.

**Filament sensor says empty with filament loaded.**
In printer.cfg, change `switch_pin: !PC15` to `switch_pin: ^PC15`.

**PRTouch fails or gives odd offsets.**
Clean the nozzle tip and the bed corner it wipes on. Don't touch the printer
while it measures. `PRTOUCH_ACCURACY` checks repeatability.

**No thumbnails.**
Turn on PNG thumbnails in the slicer (section 8). Files sliced before that won't
have one.

**Moonraker shows Klipper as "dirty".**
Run `./install.sh` again. It hides the linked files from Klipper's git.

## Uninstall the screen UI

```bash
~/ender3-v3-se-klipper-kit/install.sh --uninstall
sudo systemctl restart klipper
```

To go back to Creality's firmware, flash the official V3 SE firmware from
Creality's website the same way as step 5.

## Credits and licences

- [Klipper](https://github.com/Klipper3d/klipper) (GPLv3)
- [jpcurti/ender3-v3-se-klipper-with-display](https://github.com/jpcurti/ender3-v3-se-klipper-with-display):
  serial bridge and PRTouch support for this printer (GPLv3)
- [0xD34D/ender3-v3-se-klipper-config](https://github.com/0xD34D/ender3-v3-se-klipper-config):
  pin mapping and PRTouch settings
- Stock motion values from Creality's
  [Ender-3 V3 SE Marlin source](https://github.com/CrealityOfficial/Ender-3V3-SE)
- Icons from [KlipperScreen](https://github.com/KlipperScreen/KlipperScreen)'s
  z-bolt theme, converted to drawing commands (`klippy/v3se_icons.py`), AGPLv3:
  see `LICENSE-AGPL-ICONS`
- Everything else in this repository: GPLv3 (`LICENSE`)
