#!/bin/bash
# Ender-3 V3 SE Klipper kit installer
# https://github.com/jobe1022/ender3-v3-se-klipper-kit
#
#   ./install.sh                 install / update the screen UI only
#   ./install.sh --full          fresh setup: also printer.cfg, prtouch.cfg,
#                                macros.cfg (existing files are backed up)
#   ./install.sh --build-firmware  build the mainboard firmware for the SD card
#   ./install.sh --uninstall     remove the screen UI
#
# Run as your normal user (not with sudo). Override paths with
# KLIPPER_DIR=... CONFIG_DIR=... if yours are not the KIAUH defaults.
set -e

KIT="$(cd "$(dirname "$0")" && pwd)"
KLIPPER_DIR="${KLIPPER_DIR:-$HOME/klipper}"
CONFIG_DIR="${CONFIG_DIR:-$HOME/printer_data/config}"
EXTRAS="$KLIPPER_DIR/klippy/extras"
MODULES="v3se_screen.py v3se_icons.py v3se_thumbs.py"
STAMP="$(date +%Y%m%d-%H%M%S)"

say()  { printf '\033[1;32m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33mWARNING:\033[0m %s\n' "$*"; }
die()  { printf '\033[1;31mERROR:\033[0m %s\n' "$*"; exit 1; }

[ "$(id -u)" = "0" ] && die "run this as your normal user, not with sudo"

check_klipper() {
    [ -d "$EXTRAS" ] || die "Klipper not found at $KLIPPER_DIR (set KLIPPER_DIR=...)"
    if [ ! -f "$EXTRAS/serial_bridge.py" ] || [ ! -f "$EXTRAS/prtouch.py" ]; then
        warn "$KLIPPER_DIR is not the jpcurti/ender3-v3-se-klipper-with-display fork."
        warn "The screen needs its serial bridge and PRTouch needs its prtouch module."
        warn "Install the fork with KIAUH first (README, step 3)."
        [ "$FORCE" = "1" ] || die "stopping (use --force to install anyway)"
    fi
    [ -d "$CONFIG_DIR" ] || die "config folder not found at $CONFIG_DIR (set CONFIG_DIR=...)"
}

backup() {  # backup <file>
    [ -e "$1" ] || return 0
    cp -L "$1" "$1.bak-$STAMP"
    say "backed up $(basename "$1") -> $(basename "$1").bak-$STAMP"
}

link_modules() {
    for m in $MODULES; do
        ln -sf "$KIT/klippy/$m" "$EXTRAS/$m"
    done
    # keep Klipper's git tree clean so Moonraker doesn't report it as dirty
    if [ -d "$KLIPPER_DIR/.git" ]; then
        EXCL="$KLIPPER_DIR/.git/info/exclude"
        mkdir -p "$(dirname "$EXCL")"
        for m in $MODULES; do
            grep -qxF "klippy/extras/$m" "$EXCL" 2>/dev/null || \
                echo "klippy/extras/$m" >> "$EXCL"
        done
    fi
    say "linked screen modules into $EXTRAS"
}

install_screen_cfg() {
    ln -sf "$KIT/config/v3se_screen.cfg" "$CONFIG_DIR/v3se_screen.cfg"
    if [ ! -e "$CONFIG_DIR/v3se_screen_custom.cfg" ]; then
        cp "$KIT/config/v3se_screen_custom.cfg.example" \
           "$CONFIG_DIR/v3se_screen_custom.cfg"
        say "created v3se_screen_custom.cfg (your own changes go here)"
    fi
    say "linked v3se_screen.cfg into $CONFIG_DIR"
}

# Comment out [e3v3se_display ...] and [display] sections (they would fight
# over the screen and knob) and make sure printer.cfg includes the screen.
patch_printer_cfg() {
    local cfg="$CONFIG_DIR/printer.cfg"
    [ -f "$cfg" ] || { warn "no printer.cfg yet - add [include v3se_screen.cfg] to it"; return; }
    if grep -qE '^\[(e3v3se_display|display)( |\])' "$cfg" || \
       ! grep -qE '^\[include v3se_screen\.cfg\]' "$cfg"; then
        backup "$cfg"
        python3 - "$cfg" <<'PY'
import re, sys
p = sys.argv[1]
lines = open(p).read().split('\n')
out, skip = [], False
for line in lines:
    if line.startswith('['):
        skip = bool(re.match(r'\[(e3v3se_display|display)( |\])', line))
        if skip:
            out.append('# disabled by ender3-v3-se-klipper-kit: ' + line)
            continue
    if skip and line.strip() and not line.startswith('#*#'):
        out.append('#' + line)
        continue
    out.append(line)
text = '\n'.join(out)
if not re.search(r'(?m)^\[include v3se_screen\.cfg\]', text):
    # first line that is not a comment or blank: put the include before it
    m = re.search(r'(?m)^(?!#|\s*$)', text)
    pos = m.start() if m else 0
    text = text[:pos] + '[include v3se_screen.cfg]\n' + text[pos:]
open(p, 'w').write(text)
PY
        say "printer.cfg: screen included, old screen sections commented out"
    fi
    grep -rlE '^\[(e3v3se_display|display)( |\])' "$CONFIG_DIR"/*.cfg 2>/dev/null \
        | grep -v "printer.cfg" | while read -r f; do
        warn "$(basename "$f") has an [e3v3se_display]/[display] section - remove it"
    done || true
}

install_printer_cfg() {
    local cfg="$CONFIG_DIR/printer.cfg"
    local saved=""
    # keep calibration that SAVE_CONFIG stored at the bottom of the old file
    [ -f "$cfg" ] && saved=$(sed -n '/^#\*# <-* SAVE_CONFIG/,$p' "$cfg")
    for f in printer.cfg prtouch.cfg macros.cfg; do
        if [ -e "$CONFIG_DIR/$f" ]; then backup "$CONFIG_DIR/$f"; fi
        cp "$KIT/config/$f" "$CONFIG_DIR/$f"
    done
    if [ -n "$saved" ]; then
        printf '\n%s\n' "$saved" >> "$cfg"
        say "kept the SAVE_CONFIG calibration block from your old printer.cfg"
    fi
    # web interface include
    if [ ! -e "$CONFIG_DIR/mainsail.cfg" ] && [ -e "$CONFIG_DIR/fluidd.cfg" ]; then
        sed -i 's/^\[include mainsail\.cfg\]/[include fluidd.cfg]/' "$cfg"
        say "using fluidd.cfg"
    elif [ ! -e "$CONFIG_DIR/mainsail.cfg" ]; then
        warn "neither mainsail.cfg nor fluidd.cfg found - install Mainsail or Fluidd with KIAUH"
    fi
    # mainboard serial port
    local ports
    ports=$(ls /dev/serial/by-id/ 2>/dev/null | grep -i -E '1a86|usb-serial|ch340|klipper' || true)
    if [ "$(echo "$ports" | grep -c .)" = "1" ]; then
        sed -i "s|^serial: /dev/serial/by-id/.*|serial: /dev/serial/by-id/$ports|" "$cfg"
        say "mainboard serial: /dev/serial/by-id/$ports"
    else
        warn "couldn't pick the mainboard port automatically. Run: ls /dev/serial/by-id/"
        warn "and put the right one under [mcu] serial: in printer.cfg"
    fi
    say "installed printer.cfg, prtouch.cfg, macros.cfg"
}

add_update_manager() {
    local conf="$CONFIG_DIR/moonraker.conf"
    local origin
    origin=$(git -C "$KIT" remote get-url origin 2>/dev/null || true)
    [ -f "$conf" ] && [ -n "$origin" ] || return 0
    grep -q '^\[update_manager ender3-v3-se-klipper-kit\]' "$conf" && return 0
    cat >> "$conf" <<EOF

[update_manager ender3-v3-se-klipper-kit]
type: git_repo
path: $KIT
origin: $origin
primary_branch: main
managed_services: klipper
EOF
    say "added the kit to Moonraker's update manager"
}

build_firmware() {
    [ -d "$KLIPPER_DIR" ] || die "Klipper not found at $KLIPPER_DIR"
    [ -f "$KLIPPER_DIR/src/stm32/serial_bridge.c" ] || \
        die "this Klipper has no serial bridge - install the jpcurti fork first"
    say "building mainboard firmware (STM32F103, 28KiB bootloader, USART1, serial bridge USART2)"
    cp "$KIT/firmware/ender3_v3_se.config" "$KLIPPER_DIR/.config"
    make -C "$KLIPPER_DIR" olddefconfig >/dev/null
    make -C "$KLIPPER_DIR" clean >/dev/null
    make -C "$KLIPPER_DIR" -j"$(nproc)"
    # the bootloader skips a file name it has already flashed: use a new one
    local name="fw$(date +%m%d%H%M).bin"
    cp "$KLIPPER_DIR/out/klipper.bin" "$HOME/$name"
    say "firmware ready: $HOME/$name"
    say "copy it to a FAT32 microSD card, put the card in the printer, power on, wait 2 min"
}

uninstall() {
    for m in $MODULES; do rm -f "$EXTRAS/$m"; done
    rm -f "$CONFIG_DIR/v3se_screen.cfg"
    if [ -f "$CONFIG_DIR/printer.cfg" ]; then
        backup "$CONFIG_DIR/printer.cfg"
        sed -i 's/^\[include v3se_screen\.cfg\]/#[include v3se_screen.cfg]/' \
            "$CONFIG_DIR/printer.cfg"
    fi
    say "screen UI removed (v3se_screen_custom.cfg kept). Restart Klipper."
}

FULL=0; FORCE=0; ACTION=install
for a in "$@"; do
    case "$a" in
        --full) FULL=1 ;;
        --force) FORCE=1 ;;
        --build-firmware) ACTION=firmware ;;
        --uninstall) ACTION=uninstall ;;
        -h|--help) sed -n '2,13p' "$0"; exit 0 ;;
        *) die "unknown option $a (see --help)" ;;
    esac
done

case "$ACTION" in
    firmware) build_firmware; exit 0 ;;
    uninstall) check_klipper; uninstall; exit 0 ;;
esac

check_klipper
link_modules
install_screen_cfg
[ "$FULL" = "1" ] && install_printer_cfg
patch_printer_cfg
add_update_manager
echo
say "done. Restart Klipper to load it:  sudo systemctl restart klipper"
