# KlipperScreen-style UI for the Creality Ender-3 V3 SE stock screen
# (TJC3224T132_011N, 240x320, DWIN T5-style serial protocol).
#
# Menus come from Klipper's own [menu] system (klippy/extras/display/menu.py);
# this module draws them the way KlipperScreen's default "z-bolt" theme looks:
# icon tiles with coloured underlines, a temperature/clock top bar and a
# job-status screen while printing. Icons are KlipperScreen's z-bolt set,
# pre-rasterised into rectangles (v3se_icons.py) because the screen can only
# draw primitives.
#
# The screen hangs off the mainboard UART (PA2/PA3) through the jpcurti fork's
# MCU "serial_bridge"; the knob and button are mainboard pins.
#
# This file may be distributed under the terms of the GNU GPLv3 license.
import logging, collections, time, threading, os, ast
from .display import menu as kmenu
from .display import menu_keys
from .v3se_icons import ICONS
from . import v3se_thumbs

######################################################################
# Protocol
######################################################################

FRAME_HEAD = b'\xAA'
FRAME_TAIL = b'\xCC\x33\xC3\x3C'
CMD_HANDSHAKE = 0x00
CMD_SET_PALETTE = 0x40
CMD_CLEAR_SCREEN = 0x52
CMD_DRAW_RECT = 0x59
CMD_FILL_RECT = 0x5B
CMD_BACKLIGHT = 0x5F
CMD_DRAW_TEXT = 0x98

W, H = 240, 320
QUERY_TIME = 0.2
DRAIN_INTERVAL = 0.020
MAX_CHUNK = 48
RENDER_INTERVAL = 0.25

def rgb(hexstr):
    v = int(hexstr.lstrip('#'), 16)
    r, g, b = (v >> 16) & 0xff, (v >> 8) & 0xff, v & 0xff
    return ((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3)

def _w(v):
    return int(v).to_bytes(2, 'big')

######################################################################
# Look (KlipperScreen z-bolt theme)
######################################################################

C_BG = rgb('#13181C')
C_ACTIVE = rgb('#404E57')
C_PANEL = rgb('#1F272D')
C_TEXT = rgb('#FFFFFF')
C_DIM = rgb('#9AA5AD')
C_LINES = rgb('#CCCCCC')
C_WARN = rgb('#F9A825')
C_ERROR = rgb('#981E1F')
C_HEAT = rgb('#ED6500')
ACCENTS = [rgb('#ED6500'), rgb('#B10080'), rgb('#009384'), rgb('#A7E100')]

TOP_H = 22
TITLE_Y, TITLE_H = 22, 20
CONTENT_Y = 42
TILE_W, TILE_H = 120, 92
GRID_COLS, GRID_ROWS = 2, 3
ROW_H = 46
LIST_ROWS = 6

# Menu item (last namespace word) -> KlipperScreen icon name
ICON_MAP = {
    '..': 'back',
    # root
    '__files': 'printer', '__prepare': 'move', '__control': 'settings',
    '__level': 'bed-level', '__macros': 'custom-script',
    '__printctl': 'pause', '__tune': 'fine-tune', '__manual_probe': 'z-farther',
    '__heat': 'heat-up', '__exclude': 'delete', '__all': 'custom-script',
    '__map': 'bed-mesh', '__moveto': 'move', '__mesh_hot': 'bed-mesh',
    # print control
    '__pause': 'pause', '__resume': 'resume', '__graceful': 'shutdown',
    '__cancel': 'cancel', '__yes': 'complete', '__start': 'resume',
    # tune / temperature
    '__speed': 'speed+', '__flow': 'flow+', '__zoff': 'z-farther',
    '__nozzle': 'extruder', '__bed': 'bed', '__fan': 'fan', '__pa': 'extrude',
    '__temp': 'heat-up', '__pid': 'heater', '__nozzle_vals': 'extruder',
    '__bed_vals': 'bed', '__tune_nozzle': 'extruder', '__tune_bed': 'bed',
    # prepare
    '__home': 'home', '__move': 'move', '__disable': 'motor-off',
    '__load': 'load', '__unload': 'retract', '__pla': 'heat-up',
    '__petg': 'heat-up', '__abs': 'heat-up', '__cool': 'cool-down',
    '__x': 'arrow-right', '__y': 'arrow-up', '__z': 'z-farther',
    '__e10': 'extrude', '__r10': 'retract', '__needhome': 'home',
    # motion
    '__motion': 'fine-tune', '__vel': 'speed+', '__accel': 'speed+',
    '__scv': 'fine-tune', '__mcr': 'fine-tune', '__rd': 'hashtag',
    '__shaper': 'move', '__run': 'move', '__e': 'extrude',
    # system
    '__save': 'sd', '__restart': 'refresh', '__fw': 'refresh',
    '__host': 'refresh', '__screen': 'light', '__redraw': 'refresh',
    '__dim': 'light', '__full': 'light', '__test': 'console',
    '__info': 'info', '__size': 'info', '__probe': 'z-closer',
    '__mcu': 'info',
    # leveling
    '__zoffset': 'z-farther', '__mesh_pla': 'bed-mesh',
    '__mesh_petg': 'bed-mesh', '__mesh_abs': 'bed-mesh',
    '__mesh_cold': 'bed-mesh', '__mesh': 'bed-mesh', '__profile': 'bed-mesh',
    '__range': 'bed-mesh', '__min': 'z-closer', '__max': 'z-farther',
    '__clear': 'cancel', '__prtouch_acc': 'z-closer',
    '__probe_acc': 'z-closer', '__paper': 'z-farther', '__apply': 'complete',
    '__screws': 'bed-level', '__screw_results': 'bed-level',
    '__s1': 'bed-level', '__s2': 'bed-level', '__s3': 'bed-level',
    '__s4': 'bed-level',
    # manual probe
    '__pos': 'info', '__up1': 'z-farther', '__down1': 'z-closer',
    '__up025': 'z-farther', '__down025': 'z-closer', '__accept': 'complete',
    '__abort': 'cancel',
    # macros
    '__gresume': 'resume', '__gpause': 'shutdown', '__sweep': 'heat-up',
    '__park': 'cool-down',
}


class _KeylessConfig:
    """Config proxy for MenuManager: hides the knob pins so only this
    module registers them (we route key events ourselves)."""
    HIDDEN = ('encoder_pins', 'click_pin', 'back_pin', 'up_pin', 'down_pin',
              'kill_pin')
    def __init__(self, config):
        self._config = config
    def get(self, option, default=None, *args, **kw):
        if option in self.HIDDEN or option.startswith('analog_range_'):
            return default
        return self._config.get(option, default, *args, **kw)
    def __getattr__(self, name):
        return getattr(self._config, name)


######################################################################
# Main class
######################################################################

class V3SEScreen:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.reactor = self.printer.get_reactor()
        self.gcode = self.printer.lookup_object('gcode')
        self.printer.load_object(config, 'display_status')
        # --- UART through the MCU serial bridge ---
        ppins = self.printer.lookup_object('pins')
        tx = ppins.lookup_pin(config.get('tx_pin', 'PA2'))
        ppins.lookup_pin(config.get('rx_pin', 'PA3'))
        self.mcu = tx['chip']
        self.oid = self.mcu.create_oid()
        self.baud = config.getint('baud', 115200)
        self.bridge_config = config.getint('serial_bridge_config', 3)
        self.mcu.register_config_callback(self._build_config)
        self.send_cmd = None
        # --- fonts (TJC built-in font size registers) ---
        widths = [int(v) for v in
                  config.get('font_widths', '8,8,10,12,14,16').split(',')]
        heights = [int(v) for v in
                   config.get('font_heights', '16,16,20,24,28,32').split(',')]
        self.fw = dict(enumerate(widths))
        self.fh = dict(enumerate(heights))
        self.f_small = config.getint('font_small', 1)
        self.f_label = config.getint('font_label', 1)
        self.f_value = config.getint('font_value', 3)
        self.f_big = config.getint('font_big', 5)
        # --- behaviour ---
        self.printer_name = config.get('printer_name', 'V3 SE')
        self.brightness = config.getint('brightness', 64, minval=0, maxval=64)
        # bytes/s for the screen while printing (idle uses the full UART)
        self.print_rate = config.getint('print_rate', 3000, minval=500)
        # how fast the screen paints (pixels/s); while it executes a big fill
        # it does not read its serial input, so we wait for it to finish
        self.screen_speed = config.getint('screen_speed', 400000,
                                          minval=50000)
        self.tune_menu = config.get('tune_menu', '__v3se __tune')
        self.manual_probe_menu = config.get('manual_probe_menu',
                                            '__v3se __manual_probe')
        for line in config.get('icon_map', '').split('\n'):
            if ':' in line:
                k, v = [s.strip() for s in line.split(':', 1)]
                ICON_MAP[k] = v
        # --- Klipper menu engine (knob pins hidden from it) ---
        self.menu = kmenu.MenuManager(_KeylessConfig(config), self)
        menu_keys.MenuKeys(config, self.key_event)
        # --- render state ---
        self.urgent = collections.deque()
        self.pending = collections.OrderedDict()
        self.outframes = collections.deque()  # frames taken, not yet sent
        self.writer_active = False
        self.cache = {}
        self.view = None
        self.ready = False
        self.render_pending = False
        self.job_sel = 0
        self.job_done = False
        self.last_state = None
        self.msg_text, self.msg_until = '', 0.
        self.manual_probe_opened = False
        self.hold_until = 0.
        self.preview = None          # file confirm screen: {'file', 'sel'}
        self.thumbs = collections.OrderedDict()
        self.thumb_q = collections.deque()
        self.thumb_cv = threading.Condition()
        self.thumb_thread = None
        self.screen = None           # custom screen: files/objects/macros/
        self.sstate = {}             #   move/mesh, with its own state
        self.ask = None              # yes/no dialog
        self.toast_text, self.toast_until = '', 0.
        self.render_timer = self.reactor.register_timer(self._render_event)
        self.printer.register_event_handler('klippy:ready', self._ready)
        self.printer.register_event_handler('klippy:disconnect',
                                            self._disconnect)
        self.gcode.register_command('TJC_SCREEN_REDRAW', self.cmd_REDRAW,
                                    desc="Redraw the V3 SE screen")
        self.gcode.register_command('TJC_SCREEN_BRIGHTNESS',
                                    self.cmd_BRIGHTNESS,
                                    desc="Set screen backlight VALUE=0-64")
        self.gcode.register_command('TJC_SCREEN_TEST', self.cmd_TEST,
                                    desc="Draw font samples on the screen")
        self.gcode.register_command(
            'TJC_SCREEN_OPEN', self.cmd_OPEN,
            desc="Open a screen: SCREEN=files|objects|macros|move|mesh")

    # ------------------------------------------------------------------
    # display interface expected by MenuManager
    def get_dimensions(self):
        return (20, 6)
    def request_redraw(self):
        if self.ready:
            self.reactor.update_timer(self.render_timer, self.reactor.NOW)
    def draw_text(self, *args, **kw):
        return 0

    # ------------------------------------------------------------------
    # serial bridge plumbing and paced output
    def _build_config(self):
        consts = self.mcu.get_constants()
        if not any(k.startswith('SERIAL_BRIDGE_CONFIG') for k in consts):
            raise self.printer.config_error(
                "v3se_screen: the mainboard firmware has no serial bridge, so "
                "the screen can't be reached. Rebuild the firmware from the "
                "jpcurti/ender3-v3-se-klipper-with-display Klipper with "
                "'Enable serial bridge' and 'USART2' turned on (see the "
                "README), flash it from the SD card and restart.")
        rest_ticks = self.mcu.seconds_to_clock(QUERY_TIME)
        clock = self.mcu.get_query_slot(self.oid)
        self.mcu.add_config_cmd(
            "command_config_serial_bridge oid=%d clock=%d rest_ticks=%d "
            "config=%d baud=%d" % (self.oid, clock, rest_ticks,
                                   self.bridge_config, self.baud))
        cq = self.mcu.alloc_command_queue()
        self.mcu.register_serial_response(
            lambda params: None, "serial_bridge_response oid=%c text=%*s",
            self.oid)
        self.send_cmd = self.mcu.lookup_command(
            "serial_bridge_send oid=%c text=%*s", cq=cq)

    # The fork's MCU serial bridge copies each message into a 192-byte
    # buffer and silently DROPS the whole message if it doesn't fit, and the
    # Pi->MCU link (250000 baud) is faster than the screen UART (115200).
    # Pacing by time alone fails whenever the link stalls and then bursts,
    # so output uses flow control: send a batch of at most TX_BATCH bytes,
    # wait for the MCU to acknowledge it (so it has arrived), and start a
    # batch only once the batch before the previous one has had time to
    # drain. At most two batches (192 bytes) can then ever be buffered.
    TX_BATCH = 96
    TX_CHUNK = 48

    def _write(self, data, wait_ack=False):
        if wait_ack:
            self.send_cmd.send_wait_ack([self.oid, bytes(data)])
        else:
            self.send_cmd.send([self.oid, bytes(data)])

    def _kick(self):
        if self.ready and not self.writer_active:
            self.writer_active = True
            self.reactor.register_callback(self._writer)

    def _printing(self):
        st = self.printer.lookup_object('print_stats').get_status(
            self.reactor.monotonic())['state']
        return st in ('printing', 'paused')

    def _frame_cost(self, frame):
        """Seconds the screen needs to execute one frame."""
        cmd = frame[1] if len(frame) > 1 else 0
        px = 0
        if cmd == CMD_CLEAR_SCREEN:
            px = W * H
        elif cmd in (CMD_FILL_RECT, CMD_DRAW_RECT) and len(frame) >= 14:
            x0, y0, x1, y1 = (int.from_bytes(frame[i:i + 2], 'big')
                              for i in (2, 4, 6, 8))
            w, h = abs(x1 - x0) + 1, abs(y1 - y0) + 1
            px = w * h if cmd == CMD_FILL_RECT else 2 * (w + h)
        elif cmd == CMD_DRAW_TEXT and len(frame) > 17:
            # AA 98 x(2) y(2) 00 mode font fg(2) bg(2) text... CC 33 C3 3C
            font = frame[8]
            n = len(frame) - 17
            px = n * self.fw.get(font, 8) * self.fh.get(font, 16)
        return 0.00005 + px / float(self.screen_speed)

    def _next_batch(self):
        """Whole frames only, at most TX_BATCH bytes; a batch ends right
        after any slow frame so nothing arrives while the screen paints."""
        frames, size = [], 0
        while True:
            if not self.outframes:
                if self.urgent:
                    self.outframes.append(self.urgent.popleft())
                elif self.pending:
                    key, fr = self.pending.popitem(last=False)
                    self.outframes.extend(fr)
                else:
                    break
                continue
            f = self.outframes[0]
            if frames and size + len(f) > self.TX_BATCH:
                break
            self.outframes.popleft()
            frames.append(f)
            size += len(f)
            if self._frame_cost(f) > 0.001:
                break
        return frames

    TX_CAPACITY = 176     # usable part of the MCU's 192-byte buffer

    def _writer(self, eventtime):
        drain = 10. / self.baud * 1.10          # seconds per byte, margin
        uart_free = 0.      # when the MCU UART has sent everything acked
        screen_free = 0.    # when the screen has executed everything
        last_ack = 0.
        try:
            while self.ready and self.send_cmd is not None:
                frames = self._next_batch()
                if not frames:
                    break
                batch = b''.join(frames)
                # 1) the MCU buffer must have room (earlier batches acked:
                #    at most (uart_free - t)/drain bytes still buffered)
                # 2) the screen must have finished painting
                ready_at = max(uart_free - (self.TX_CAPACITY - len(batch))
                               * drain, screen_free)
                if self._printing():
                    # gentler while printing: leave the link to the steppers
                    ready_at = max(ready_at, last_ack + len(batch)
                                   / float(self.print_rate))
                if ready_at > self.reactor.monotonic():
                    self.reactor.pause(ready_at)
                chunks = [batch[i:i + self.TX_CHUNK]
                          for i in range(0, len(batch), self.TX_CHUNK)]
                for c in chunks[:-1]:
                    self._write(c)
                self._write(chunks[-1], wait_ack=True)
                # arrival was no later than the ack: conservative estimates
                last_ack = self.reactor.monotonic()
                t = max(uart_free, last_ack)
                for f in frames:
                    t += len(f) * drain
                    screen_free = max(screen_free, t) + self._frame_cost(f)
                uart_free = t
        except Exception:
            logging.exception("v3se_screen: output error")
        self.writer_active = False
        if self.ready and (self.urgent or self.pending or self.outframes):
            self._kick()

    def _ready(self):
        self.ready = True
        self.urgent.append(self._frame([CMD_HANDSHAKE]))
        self.urgent.append(self._frame([CMD_BACKLIGHT, self.brightness]))
        self._full_clear()
        self.reactor.update_timer(self.render_timer, self.reactor.NOW)
        self._kick()

    def _disconnect(self):
        self.ready = False

    # ------------------------------------------------------------------
    # frame builders
    def _frame(self, payload):
        return FRAME_HEAD + bytes(payload) + FRAME_TAIL

    def palette(self, color):
        return self._frame(bytes([CMD_SET_PALETTE]) + _w(color) + _w(C_BG))

    def rect(self, x0, y0, x1, y1):
        return self._frame(bytes([CMD_FILL_RECT]) + _w(x0) + _w(y0)
                           + _w(x1) + _w(y1))

    def fill(self, color, x0, y0, x1, y1):
        return [self.palette(color), self.rect(x0, y0, x1, y1)]

    def frame_rect(self, color, x0, y0, x1, y1, thick=2):
        out = [self.palette(color)]
        for t in range(thick):
            out.append(self._frame(bytes([CMD_DRAW_RECT]) + _w(x0 + t)
                                   + _w(y0 + t) + _w(x1 - t) + _w(y1 - t)))
        return out

    def text(self, x, y, s, fg=C_TEXT, bg=C_BG, font=None):
        font = self.f_label if font is None else font
        data = s.encode('ascii', 'replace')[:40]
        if not data:
            return []
        return [self._frame(bytes([CMD_DRAW_TEXT]) + _w(x) + _w(y)
                            + bytes([0x00, 0x02 | 0x40, font])
                            + _w(fg) + _w(bg) + data)]

    def ptext(self, x, y, s, width, fg=C_TEXT, bg=C_BG, font=None,
              center=False):
        """Text padded to 'width' characters and drawn with its own
        background, so a changing value replaces the old one in a single
        command instead of erase + redraw (which blinks)."""
        s = s[:width]
        if center:
            pad = width - len(s)
            s = ' ' * (pad // 2) + s + ' ' * (pad - pad // 2)
        else:
            s = s.ljust(width)
        return self.text(x, y, s, fg, bg, font)

    def text_c(self, cx, y, s, fg=C_TEXT, bg=C_BG, font=None):
        font = self.f_label if font is None else font
        s = s[:W // self.fw[font]]
        return self.text(max(0, cx - len(s) * self.fw[font] // 2), y, s,
                         fg, bg, font)

    def icon(self, name, size, x, y, color=C_TEXT):
        rects = ICONS.get((name, size)) or ICONS.get(('custom-script', size))
        out = [self.palette(color)]
        for rx, ry, rw, rh in rects:
            out.append(self.rect(x + rx, y + ry, x + rx + rw - 1,
                                 y + ry + rh - 1))
        return out

    def degree(self, x, y, color):
        return [self.palette(color),
                self._frame(bytes([CMD_DRAW_RECT]) + _w(x) + _w(y)
                            + _w(x + 3) + _w(y + 3))]

    # ------------------------------------------------------------------
    # region cache: only regions whose content changed are re-sent
    def region(self, key, sig, build):
        if self.cache.get(key) == sig:
            return
        self.cache[key] = sig
        self.pending.pop(key, None)
        self.pending[key] = build()

    def _full_clear(self):
        self.pending.clear()
        self.cache.clear()
        self.urgent.append(self._frame(bytes([CMD_SET_PALETTE]) + _w(C_TEXT)
                                       + _w(C_BG)))
        self.urgent.append(self._frame([CMD_CLEAR_SCREEN]))
        self.just_cleared = True

    def _set_view(self, view):
        # Clear the content area whenever the kind of page changes
        if view == self.view:
            return
        self.view = view
        keep = ('top',)
        for k in list(self.cache):
            if k not in keep:
                del self.cache[k]
        for k in list(self.pending):
            if k not in keep:
                del self.pending[k]
        # the content area is already background after a full clear
        if not getattr(self, 'just_cleared', False):
            self.pending['clear'] = self.fill(C_BG, 0, TITLE_Y, W - 1, H - 1)
        self.just_cleared = False
        self.fresh = True

    # ------------------------------------------------------------------
    # status helpers
    def _status(self, name, eventtime):
        obj = self.printer.lookup_object(name, None)
        return obj.get_status(eventtime) if obj is not None else {}

    # ------------------------------------------------------------------
    # g-code thumbnails (decoded off the reactor thread)
    BG_RGB = (0x13, 0x18, 0x1C)

    THUMB_SIZES = ((40, 6), (72, 8), (120, 8))
    THUMB_CACHE = 40

    def _thumb(self, fname):
        if not fname:
            return None
        entry = self.thumbs.get(fname)
        if entry is not None:
            self.thumbs.move_to_end(fname)
            return entry
        sd = self.printer.lookup_object('virtual_sdcard', None)
        if sd is None:
            return None
        path = os.path.join(sd.sdcard_dirname, fname)
        entry = self.thumbs[fname] = {'state': 'loading', 'info': {},
                                      'prev': {}}
        while len(self.thumbs) > self.THUMB_CACHE:
            self.thumbs.popitem(last=False)
        with self.thumb_cv:
            self.thumb_q.append((fname, path))
            self.thumb_cv.notify()
        if self.thumb_thread is None:
            self.thumb_thread = threading.Thread(target=self._thumb_loop,
                                                 daemon=True)
            self.thumb_thread.start()
        return entry

    def _thumb_loop(self):
        # One background worker; newest request first so the page on
        # screen fills in before ones that were scrolled past.
        while True:
            with self.thumb_cv:
                while not self.thumb_q:
                    self.thumb_cv.wait()
                fname, path = self.thumb_q.pop()
            res = {'state': 'none', 'info': {}, 'prev': {}}
            try:
                info = v3se_thumbs.read_gcode_info(path)
                img = info.pop('thumb', None)
                prev = {}
                if img is not None:
                    for size, colors in self.THUMB_SIZES:
                        prev[size] = v3se_thumbs.build_preview(
                            img, size, self.BG_RGB, colors)[0]
                res = {'state': 'ready' if prev else 'none', 'info': info,
                       'prev': prev}
            except Exception:
                logging.exception("v3se_screen: thumbnail for %s", fname)
            self.reactor.register_async_callback(
                lambda et, f=fname, r=res: self._thumb_done(f, r))

    def _thumb_done(self, fname, res):
        if fname in self.thumbs:
            self.thumbs[fname] = res
        self.request_redraw()

    def _thumb_frames(self, entry, size, x, y):
        out = self.fill(C_BG, x, y, x + size - 1, y + size - 1)
        layers = entry['prev'].get(size) if entry else None
        if not layers:
            ic = 40 if size >= 72 else 28 if size >= 40 else 16
            off = (size - ic) // 2
            out += self.icon('file', ic, x + off, y + off,
                             C_DIM if entry and entry['state'] == 'loading'
                             else C_TEXT)
            return out
        for color, rects in layers:
            out.append(self.palette(color))
            for rx, ry, rw, rh in rects:
                out.append(self.rect(x + rx, y + ry, x + rx + rw - 1,
                                     y + ry + rh - 1))
        return out

    # ------------------------------------------------------------------
    # key handling
    def key_event(self, key, eventtime):
        turn = 1 if key in ('down', 'fast_down') else \
            -1 if key in ('up', 'fast_up') else 0
        if self.ask is not None:
            if turn:
                self.ask['sel'] ^= 1
            elif key == 'click':
                if self.ask['sel'] == 0:
                    self.menu.queue_gcode(self.ask['gcode'])
                self.ask = None
                self.view = None
            elif key == 'long_click':
                self.ask = None
                self.view = None
            self.request_redraw()
            return
        if self.preview is not None:
            self._preview_key(key, eventtime)
            self.request_redraw()
            return
        if self.screen is not None:
            if key == 'long_click':
                self._close_screen()
            else:
                getattr(self, '_key_' + self.screen)(turn, key, eventtime)
            self.request_redraw()
            return
        if self.job_done:
            self.job_done = False
            self.view = None
            self.request_redraw()
            return
        if self.menu.is_running():
            cont = self.menu.stack_peek()
            cur = cont.selected_item() if cont is not None else None
            if key == 'click' and isinstance(cur, kmenu.MenuVSDList):
                # Print tile: our own date-sorted browser with thumbnails
                self._open_screen('files')
                self.request_redraw()
                return
            if key == 'long_click':
                # No back button on the V3 SE: long press = back / cancel edit
                if isinstance(cur, kmenu.MenuInput) and cur.is_editing():
                    cur.stop_editing()
                elif self._at_idle_root():
                    # long press on Home: full redraw (recovers a garbled screen)
                    self.view = None
                    self._full_clear()
                else:
                    self.menu.back()
            else:
                self.menu.key_event(key, eventtime)
            self._skip_root_back()
            self.request_redraw()
            return
        # job status screen
        if turn:
            self.job_sel = max(0, min(3, self.job_sel + turn))
        elif key == 'click':
            self._job_action(eventtime)
        self.request_redraw()

    def _ask(self, title, text, gcode, icon='warning'):
        self.ask = {'title': title, 'text': text, 'gcode': gcode,
                    'icon': icon, 'sel': 1}
        self.view = None

    def toast(self, text, secs=4.):
        self.toast_text = text
        self.toast_until = self.reactor.monotonic() + secs
        self.cache.pop('title', None)

    # --- custom screens ---------------------------------------------------
    def _open_screen(self, name):
        self.screen = name
        self.sstate = {'sel': 0}
        if name == 'files':
            self.sstate['files'] = self._scan_files()
        elif name == 'move':
            self.sstate['step'] = 1
        self.view = None

    def _close_screen(self):
        self.screen = None
        self.sstate = {}
        self.view = None

    def _scan_files(self):
        sd = self.printer.lookup_object('virtual_sdcard', None)
        if sd is None:
            return []
        root = sd.sdcard_dirname
        out = []
        for dirpath, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if not d.startswith('.')]
            for f in files:
                if f.startswith('.') or not f.lower().endswith(
                        ('.gcode', '.g', '.gco')):
                    continue
                full = os.path.join(dirpath, f)
                try:
                    mtime = os.path.getmtime(full)
                except OSError:
                    continue
                out.append((mtime, os.path.relpath(full, root)))
        out.sort(reverse=True)
        return out

    def _list_move(self, turn, count):
        st = self.sstate
        st['sel'] = max(0, min(count - 1, st['sel'] + turn))

    def _key_files(self, turn, key, eventtime):
        files = self.sstate['files']
        if turn:
            self._list_move(turn, len(files) + 1)
        elif key == 'click':
            sel = self.sstate['sel']
            if sel == 0:
                self._close_screen()
            else:
                fname = files[sel - 1][1]
                self.preview = {'file': fname, 'sel': 0}
                self._thumb(fname)
                self.view = None

    def _objects(self, eventtime):
        ex = self._status('exclude_object', eventtime)
        names = [o.get('name', '?') for o in ex.get('objects', [])]
        return names, set(ex.get('excluded_objects', [])), \
            ex.get('current_object')

    def _key_objects(self, turn, key, eventtime):
        names, excluded, cur = self._objects(eventtime)
        if turn:
            self._list_move(turn, len(names) + 1)
        elif key == 'click':
            sel = self.sstate['sel']
            if sel == 0:
                self._close_screen()
            elif sel - 1 < len(names) and names[sel - 1] not in excluded:
                name = names[sel - 1]
                self._ask('Exclude object', "Exclude %s?" % name[:18],
                          'EXCLUDE_OBJECT NAME=%s' % name, 'cancel')

    def _macros(self):
        out = []
        for name, obj in self.printer.lookup_objects('gcode_macro'):
            m = name.split(None, 1)[-1]
            if m.startswith('_'):
                continue
            desc = getattr(obj, 'cmd_desc', '') or ''
            if desc == 'G-Code macro':
                desc = ''
            out.append((m.upper(), desc))
        return sorted(out)

    def _key_macros(self, turn, key, eventtime):
        macros = self._macros()
        if turn:
            self._list_move(turn, len(macros) + 1)
        elif key == 'click':
            sel = self.sstate['sel']
            if sel == 0:
                self._close_screen()
            elif sel - 1 < len(macros):
                m = macros[sel - 1][0]
                self._ask('Run macro', "Run %s?" % m[:20], m,
                          'custom-script')

    MOVE_STEPS = (0.1, 1., 10., 25., 50.)
    MOVE_ITEMS = (('back', 'Back', None), ('hashtag', 'Step', 'step'),
                  ('arrow-left', 'X-', ('x', -1)), ('arrow-right', 'X+',
                                                     ('x', 1)),
                  ('arrow-down', 'Y-', ('y', -1)), ('arrow-up', 'Y+',
                                                    ('y', 1)),
                  ('z-closer', 'Z-', ('z', -1)), ('z-farther', 'Z+',
                                                  ('z', 1)),
                  ('home', 'Home all', 'home'), ('motor-off', 'Motor off',
                                                 'off'))

    def _key_move(self, turn, key, eventtime):
        st = self.sstate
        if turn:
            self._list_move(turn, len(self.MOVE_ITEMS))
            return
        if key != 'click':
            return
        act = self.MOVE_ITEMS[st['sel']][2]
        if act is None:
            self._close_screen()
        elif act == 'step':
            st['step'] = (st['step'] + 1) % len(self.MOVE_STEPS)
        elif act == 'home':
            self.menu.queue_gcode('G28')
        elif act == 'off':
            self.menu.queue_gcode('M84')
        else:
            axis, sign = act
            th = self._status('toolhead', eventtime)
            if axis not in th.get('homed_axes', ''):
                self.toast("Home %s first" % axis.upper())
                return
            dist = self.MOVE_STEPS[st['step']] * sign
            feed = 600 if axis == 'z' else 6000
            self.menu.queue_gcode(
                "SAVE_GCODE_STATE NAME=_v3se_jog\nG91\nG1 %s%.3f F%d\n"
                "RESTORE_GCODE_STATE NAME=_v3se_jog"
                % (axis.upper(), dist, feed))

    def _mesh(self, eventtime):
        bm = self._status('bed_mesh', eventtime)
        m = bm.get('probed_matrix') or [[]]
        if not m or not m[0]:
            return None
        return bm, m

    def _key_mesh(self, turn, key, eventtime):
        data = self._mesh(eventtime)
        if data is None:
            if key == 'click':
                self._close_screen()
            return
        n = len(data[1]) * len(data[1][0])
        if turn:
            self._list_move(turn, n)
        elif key == 'click':
            self._close_screen()

    def _file_of(self, item):
        # vsdlist file entries are generated items named repr(filename)
        ns = item.get_ns().split()[-1] if item.get_ns() else ''
        name = self.menu.asflat(item.render_name(False)).strip()
        if not ns.startswith('__menu_') or name == '..':
            return None
        try:
            return ast.literal_eval(name)
        except Exception:
            return name.strip("'")

    def _file_click(self):
        cont = self.menu.stack_peek()
        if not isinstance(cont, kmenu.MenuVSDList):
            return False
        item = cont.selected_item()
        fname = self._file_of(item) if item is not None else None
        if not fname:
            return False
        self.preview = {'file': fname, 'sel': 0}
        self._thumb(fname)
        self.view = None
        return True

    def _preview_key(self, key, eventtime):
        if key in ('up', 'fast_up', 'down', 'fast_down'):
            self.preview['sel'] ^= 1
        elif key == 'long_click' or (key == 'click'
                                     and self.preview['sel'] == 1):
            self.preview = None
            self.view = None
        elif key == 'click':
            fname = self.preview['file'].replace('"', '')
            self.preview = None
            self.view = None
            self.menu.queue_gcode('SDCARD_PRINT_FILE FILENAME="%s"' % fname)
            if self.menu.is_running():
                self.menu.exit(force=True)

    def _job_action(self, eventtime):
        state = self._status('print_stats', eventtime).get('state')
        if self.job_sel == 0:
            self.menu.queue_gcode('RESUME' if state == 'paused' else 'PAUSE')
        elif self.job_sel == 1:
            self._ask('Cancel print?', "Cancel this print?", 'CANCEL_PRINT')
        elif self.job_sel == 2:
            self._open_menu(eventtime, self.tune_menu)
        else:
            self._open_menu(eventtime, None)

    def _open_menu(self, eventtime, path):
        if not self.menu.is_running():
            self.menu.begin(eventtime)
        if path:
            item = self.menu.lookup_menuitem(path, None)
            if item is not None:
                self.menu.push_container(item)

    def _at_idle_root(self):
        return (self.menu.stack_size() == 1 and not self._printing())

    def _skip_root_back(self):
        # On the idle home screen there is nothing to go "back" to
        cont = self.menu.stack_peek()
        if cont is not None and self._at_idle_root() and len(cont) > 1:
            if cont.selected == 0:
                cont.select_at(1)

    # ------------------------------------------------------------------
    # rendering
    def _render_event(self, eventtime):
        if not self.ready:
            return self.reactor.NEVER
        if self.hold_until:
            if eventtime < self.hold_until:
                return self.hold_until
            self.hold_until = 0.
            self.view = None
            self._full_clear()
        try:
            self._render(eventtime)
        except Exception:
            logging.exception("v3se_screen: render error")
        self._kick()
        return eventtime + RENDER_INTERVAL

    def _render(self, eventtime):
        ps = self._status('print_stats', eventtime)
        state = ps.get('state', 'standby')
        printing = state in ('printing', 'paused')
        if (self.last_state in ('printing', 'paused')
                and state in ('complete', 'cancelled', 'error')):
            self.job_done = True
            if self.menu.is_running():
                self.menu.exit(force=True)
        if printing and self.last_state not in ('printing', 'paused'):
            # A print just started (from here, Mainsail or a macro):
            # show Print Status like KlipperScreen does
            self.preview = None
            self.job_sel = 0
            if self.screen != 'objects':
                self.screen = None
            if self.menu.is_running():
                self.menu.exit(force=True)
        self.last_state = state
        # Manual probe (PROBE_CALIBRATE): jump straight to its menu
        mp = self._status('manual_probe', eventtime)
        if mp.get('is_active'):
            if not self.manual_probe_opened:
                self.manual_probe_opened = True
                if self.menu.is_running():
                    self.menu.exit(force=True)
                self._open_menu(eventtime, self.manual_probe_menu)
        else:
            self.manual_probe_opened = False
        self._draw_top(eventtime)
        if self.ask is not None:
            self._draw_ask()
        elif self.preview is not None:
            self._draw_preview()
        elif self.screen is not None:
            getattr(self, '_draw_' + self.screen)(eventtime)
        elif printing and not self.menu.is_running() or self.job_done:
            self._draw_job(eventtime, ps)
        else:
            if not self.menu.is_running():
                self.menu.begin(eventtime)
                self._skip_root_back()
            self._draw_menu(eventtime)

    # --- top bar: temperatures + clock (KlipperScreen header) ---
    def _draw_top(self, eventtime):
        ext = self._status('extruder', eventtime)
        bed = self._status('heater_bed', eventtime)
        clock = time.strftime('%H:%M')
        f = self.f_small
        fw, fh = self.fw[f], self.fh[f]
        ty = (TOP_H - fh) // 2
        self.region('top_bg', 1, lambda: self.fill(C_BG, 0, 0, W - 1,
                                                   TOP_H - 1))
        for i, (name, st) in enumerate((('extruder', ext), ('bed', bed))):
            t, tgt = int(st.get('temperature', 0) + .5), int(st.get('target',
                                                                    0))
            col = C_HEAT if tgt else C_TEXT
            x = 4 + i * 88
            self.region(('top_icon', i), col, lambda x=x, n=name, c=col:
                        self.icon(n, 16, x, 3, c))
            txt = "%d" % t if not tgt else "%d/%d" % (t, tgt)
            # fixed 8-char field: new value overwrites the old one in place
            self.region(('top_txt', i), (txt, col), lambda x=x, s=txt, c=col:
                        self.ptext(x + 18, ty, s, 8, c, C_BG, f)
                        + self.degree(x + 18 + len(s) * fw + 1, ty, c))
        self.region('top_clock', clock, lambda: self.ptext(
            W - 4 - 5 * fw, ty, clock, 5, C_TEXT, C_BG, f))

    def _draw_title(self, title, right=''):
        now = self.reactor.monotonic()
        msg = self._status('display_status', now).get('message') or ''
        if msg != self.msg_text:
            self.msg_text = msg
            self.msg_until = now + 8. if msg else 0.
        if self.toast_text and now < self.toast_until:
            title, color, right = self.toast_text, C_WARN, ''
        elif self.msg_text and now < self.msg_until:
            title, color, right = self.msg_text, C_WARN, ''
        else:
            title, color = "%s | %s" % (self.printer_name, title), C_DIM
        def build():
            f = self.f_small
            ty = TITLE_Y + (TITLE_H - self.fh[f]) // 2
            out = self.fill(C_BG, 0, TITLE_Y, W - 1, TITLE_Y + TITLE_H - 1)
            out += self.text_c(W // 2, ty, title[:38], color, C_BG, f)
            if right:
                out += self.text(W - 4 - len(right) * self.fw[f], ty, right,
                                 C_DIM, C_BG, f)
            out += self.fill(rgb('#2A3238'), 8, TITLE_Y + TITLE_H - 1, W - 9,
                             TITLE_Y + TITLE_H - 1)
            return out
        self.region('title', (title, right, color), build)

    # --- menu pages ---
    def _item_info(self, item, index, selected):
        name = self.menu.asflat(item.render_name(selected)).strip()
        ns = item.get_ns().split()[-1] if item.get_ns() else ''
        if name == '..':
            label, value, icon = 'Back', '', 'back'
        else:
            if name.startswith("'") and name.endswith("'"):
                name = name[1:-1].split('/')[-1]
            label, value = name, ''
            if isinstance(item, kmenu.MenuInput) and ':' in name:
                label, value = [s.strip() for s in name.split(':', 1)]
            icon = ICON_MAP.get(ns)
            if icon is None:
                if ns.startswith('__menu_'):
                    icon = 'file'
                elif isinstance(item, kmenu.MenuContainer):
                    icon = 'folder'
                elif isinstance(item, kmenu.MenuInput):
                    icon = 'fine-tune'
                else:
                    icon = 'custom-script'
        kind = ('list' if isinstance(item, kmenu.MenuContainer) else
                'input' if isinstance(item, kmenu.MenuInput) else 'cmd')
        return label, value, icon, kind

    def _draw_menu(self, eventtime):
        menu = self.menu
        menu.update_context(eventtime)
        cont = menu.stack_peek()
        if cont is None:
            return
        # refresh enabled items (homed, printing ...) keeping the selection
        editing = cont.is_editing()
        if not editing:
            sel_item = cont.selected_item()
            cont.update_items()
            if sel_item is not None and sel_item in cont._items:
                cont.select_item(sel_item)
            elif cont.selected is not None and cont.selected >= len(cont):
                cont.select_at(max(0, len(cont) - 1))
            self._skip_root_back()
        current = cont.selected_item()
        if current is not None:
            current.heartbeat(eventtime)
        start = 1 if self._at_idle_root() else 0
        indices = list(range(start, len(cont)))
        sel = cont.selected if cont.selected is not None else start
        is_root = menu.stack_size() == 1
        title = 'Home' if is_root else menu.asflat(cont.render_name()).strip()
        if isinstance(cont, kmenu.MenuVSDList):
            self._draw_list(cont, indices, sel, title)
        else:
            self._draw_grid(cont, indices, sel, title, editing)

    def _draw_grid(self, cont, indices, sel, title, editing):
        per_page = GRID_COLS * GRID_ROWS
        pos = indices.index(sel) if sel in indices else 0
        page = pos // per_page
        pages = max(1, (len(indices) + per_page - 1) // per_page)
        self._set_view(('grid', cont.get_ns()))
        self._draw_title(title, "%d/%d" % (page + 1, pages) if pages > 1
                         else '')
        for slot in range(per_page):
            k = page * per_page + slot
            col, row = slot % GRID_COLS, slot // GRID_COLS
            x, y = col * TILE_W, CONTENT_Y + row * TILE_H
            if k >= len(indices):
                self.region(('tile', slot), None, lambda x=x, y=y: self.fill(
                    C_BG, x, y, x + TILE_W - 1, y + TILE_H - 1))
                self.region(('sel', slot), None, lambda: [])
                continue
            idx = indices[k]
            item = cont[idx]
            is_sel = idx == sel
            label, value, icon, kind = self._item_info(item, idx, is_sel)
            accent = ACCENTS[k % 4]
            sig = (label, icon, kind, accent)
            clean = ('tile', slot) not in self.cache
            self.region(('tile', slot), sig, lambda x=x, y=y, s=sig, c=clean:
                        self._build_tile(x, y, s[0], '', s[1], s[2], s[3],
                                         clean=c))
            # a changing value (temperature, speed...) redraws only itself
            self.region(('tval', slot), (sig, value), lambda x=x, y=y,
                        v=value, k=kind: self._build_tile_value(x, y, v, k))
            # selection outline (cheap: no icon redraw)
            self.region(('sel', slot), (is_sel, sig), lambda x=x, y=y,
                        on=is_sel: self.frame_rect(
                            C_LINES if on else C_BG, x + 2, y + 2,
                            x + TILE_W - 3, y + TILE_H - 3))
        if editing:
            item = cont.selected_item()
            label, value, icon, kind = self._item_info(item, sel, True)
            self.region('editor', (label, icon), lambda: self._build_editor(
                label, icon))
            self.region('editor_val', (label, icon, value),
                        lambda: self._build_editor_value(value))
        elif 'editor' in self.cache:
            # editor closed: redraw the page underneath
            self.view = None
            self.request_redraw()

    def _wrap(self, s, n):
        if len(s) <= n:
            return [s]
        cut = s.rfind(' ', 0, n + 1)
        cut = cut if cut > 0 else n
        return [s[:cut].strip(), s[cut:].strip()[:n]]

    def _build_tile(self, x, y, label, value, icon, kind, accent,
                    clean=False):
        out = [] if clean else self.fill(C_BG, x + 4, y + 4, x + TILE_W - 5,
                                         y + TILE_H - 5)
        f = self.f_label
        maxc = (TILE_W - 10) // self.fw[f]
        cx = x + TILE_W // 2
        if kind == 'input':
            out += self.icon(icon, 28, cx - 14, y + 7)
            out += self.text_c(cx, y + 38, label[:maxc], C_DIM, C_BG, f)
        else:
            out += self.icon(icon, 40, cx - 20, y + 8)
            lines = self._wrap(label, maxc)
            ly = y + 52 if len(lines) == 1 else y + 50
            for i, line in enumerate(lines):
                out += self.text_c(cx, ly + i * (self.fh[f] + 1), line,
                                   C_TEXT, C_BG, f)
        out += self.fill(accent, x + 8, y + TILE_H - 9, x + TILE_W - 9,
                         y + TILE_H - 6)
        return out

    def _build_tile_value(self, x, y, value, kind):
        if kind != 'input':
            return []
        fv = self.f_value
        if len(value) * self.fw[fv] > TILE_W - 10:
            fv = self.f_label
        n = (TILE_W - 10) // self.fw[fv]
        return self.ptext(x + (TILE_W - n * self.fw[fv]) // 2, y + 56, value,
                          n, C_TEXT, C_BG, fv, center=True)

    EDIT_Y0 = CONTENT_Y + TILE_H + 2

    def _build_editor(self, label, icon):
        y0, y1 = self.EDIT_Y0, H - 1
        out = self.fill(C_ACTIVE, 0, y0, W - 1, y1)
        out += self.fill(ACCENTS[0], 0, y0, W - 1, y0 + 3)
        out += self.icon(icon, 40, 12, y0 + 16)
        out += self.text(64, y0 + 28, label[:20], C_TEXT, C_ACTIVE,
                         self.f_label)
        out += self.text_c(W // 2, y1 - 22, "turn: adjust   click: set",
                           C_DIM, C_ACTIVE, self.f_small)
        out += self.text_c(W // 2, y1 - 40, "long press: cancel",
                           C_DIM, C_ACTIVE, self.f_small)
        return out

    def _build_editor_value(self, value):
        y = self.EDIT_Y0 + 76
        fb = self.f_big
        if len(value) * self.fw[fb] > W - 20:
            fb = self.f_value
        n = (W - 16) // self.fw[fb]
        return self.ptext((W - n * self.fw[fb]) // 2, y, value, n, C_WARN,
                          C_ACTIVE, fb, center=True)

    def _draw_list(self, cont, indices, sel, title):
        pos = indices.index(sel) if sel in indices else 0
        top = (pos // LIST_ROWS) * LIST_ROWS
        self._set_view(('list', cont.get_ns(), top))
        pages = max(1, (len(indices) + LIST_ROWS - 1) // LIST_ROWS)
        self._draw_title(title, "%d/%d" % (top // LIST_ROWS + 1, pages)
                         if pages > 1 else '')
        f = self.f_label
        maxc = (W - 52) // self.fw[f]
        for r in range(LIST_ROWS):
            k = top + r
            y = CONTENT_Y + r * ROW_H
            if k >= len(indices):
                self.region(('row', r), None, lambda y=y: self.fill(
                    C_BG, 0, y, W - 1, y + ROW_H - 1))
                continue
            idx = indices[k]
            item = cont[idx]
            is_sel = idx == sel
            label, value, icon, kind = self._item_info(item, idx, is_sel)
            sig = (label, icon, is_sel, ACCENTS[k % 4])
            def build(y=y, label=label, icon=icon, is_sel=is_sel,
                      accent=ACCENTS[k % 4]):
                bg = C_ACTIVE if is_sel else C_BG
                out = self.fill(bg, 0, y + 1, W - 1, y + ROW_H - 2)
                out += self.fill(accent, 0, y + 6, 3, y + ROW_H - 7)
                out += self.icon(icon, 28, 12, y + 9)
                out += self.text(50, y + (ROW_H - self.fh[f]) // 2,
                                 label[:maxc], C_TEXT, bg, f)
                return out
            self.region(('row', r), sig, build)

    # --- job status (KlipperScreen "Print Status") ---
    def _draw_job(self, eventtime, ps):
        self._set_view(('job',))
        state = ps.get('state', '')
        names = {'printing': 'Printing', 'paused': 'Paused',
                 'complete': 'Complete', 'cancelled': 'Cancelled',
                 'error': 'Error'}
        self._draw_title('Print Status')
        ds = self._status('display_status', eventtime)
        vs = self._status('virtual_sdcard', eventtime)
        prog = ds.get('progress') or vs.get('progress') or 0.
        if state == 'complete':
            prog = 1.
        fpath = ps.get('filename') or ''
        fname = fpath.split('/')[-1]
        f_s, f_l = self.f_small, self.f_label
        y0 = CONTENT_Y
        # header: thumbnail | percent, file, state ; progress bar
        pct = "%d%%" % int(prog * 100)
        st_col = {'paused': C_WARN, 'error': C_ERROR,
                  'complete': ACCENTS[3]}.get(state, C_DIM)
        tx = 86
        sx = tx + 4 * self.fw[self.f_big] + 4
        self.region('job_pct', pct, lambda: self.ptext(
            tx, y0 + 4, pct, 4, C_TEXT, C_BG, self.f_big))
        st = names.get(state, state)
        self.region('job_state', (st, st_col), lambda: self.ptext(
            sx, y0 + 4 + (self.fh[self.f_big] - self.fh[f_s]) // 2, st,
            (W - sx - 2) // self.fw[f_s], st_col, C_BG, f_s))
        def build_head():
            out = self.fill(C_BG, tx, y0 + 6 + self.fh[self.f_big], W - 1,
                            y0 + 79)
            maxc = (W - tx - 4) // self.fw[f_l]
            lines = self._wrap(fname, maxc)
            ly = y0 + 8 + self.fh[self.f_big]
            for i, line in enumerate(lines[:2]):
                out += self.text(tx, ly + i * (self.fh[f_l] + 1), line,
                                 C_TEXT, C_BG, f_l)
            return out
        self.region('job_head', fname, build_head)
        bx0, bx1, by = 8, W - 9, y0 + 82
        fx = bx0 + int((bx1 - bx0) * prog)
        def build_bar():
            out = []
            if fx > bx0:
                out += self.fill(ACCENTS[0], bx0, by, fx, by + 5)
            if fx < bx1:
                out += self.fill(rgb('#2A3238'), max(bx0, fx + 1), by, bx1,
                                 by + 5)
            return out
        self.region('job_bar', fx, build_bar)
        # chips
        ext = self._status('extruder', eventtime)
        bed = self._status('heater_bed', eventtime)
        gm = self._status('gcode_move', eventtime)
        th = self._status('toolhead', eventtime)
        fan = self._status('fan', eventtime)
        chips = [
            ('extruder', "%d/%d" % (ext.get('temperature', 0) + .5,
                                    ext.get('target', 0)), True),
            ('bed', "%d/%d" % (bed.get('temperature', 0) + .5,
                               bed.get('target', 0)), True),
            ('speed+', "%d%%" % (gm.get('speed_factor', 1.) * 100 + .5),
             False),
            ('z-farther', "Z %.2f" % th.get('position', [0, 0, 0])[2], False),
            ('fan', "%d%%" % (fan.get('speed', 0.) * 100 + .5), False),
            ('flow+', "%d%%" % (gm.get('extrude_factor', 1.) * 100 + .5),
             False),
        ]
        for i, (ic, txt, deg) in enumerate(chips):
            cx = 6 + (i % 2) * 117
            cy = y0 + 94 + (i // 2) * 28
            self.region(('chip', i), ic, lambda cx=cx, cy=cy, ic=ic:
                        self.fill(C_PANEL, cx, cy, cx + 110, cy + 24)
                        + self.icon(ic, 16, cx + 6, cy + 4))
            ty = cy + (25 - self.fh[f_l]) // 2
            def build_val(cx=cx, ty=ty, txt=txt, deg=deg):
                out = self.ptext(cx + 28, ty, txt, 10, C_TEXT, C_PANEL, f_l)
                if deg:
                    out += self.degree(cx + 29 + len(txt) * self.fw[f_l], ty,
                                       C_TEXT)
                return out
            self.region(('chipv', i), (ic, txt), build_val)
        # elapsed / left
        el = ps.get('print_duration', 0.)
        left = (el / prog - el) if prog > 0.01 and state == 'printing' else 0
        def hms(t):
            t = int(t)
            return "%d:%02d:%02d" % (t // 3600, (t // 60) % 60, t % 60)
        tl = (hms(el), hms(left) if left else '--')
        ty = y0 + 178
        self.region('job_times', 1, lambda: self.icon('clock', 16, 8, ty + 2)
                    + self.icon('hourglass', 16, 116, ty + 2))
        self.region('job_el', tl[0], lambda: self.ptext(
            28, ty + 2, tl[0], 10, C_TEXT, C_BG, f_s))
        self.region('job_left', tl[1], lambda: self.ptext(
            134, ty + 2, "Left " + tl[1], 13, C_TEXT, C_BG, f_s))
        # buttons: Pause/Resume, Cancel, Fine Tuning, Menu
        btns = [('resume', 'Resume') if state == 'paused' else
                ('pause', 'Pause'), ('cancel', 'Cancel'),
                ('fine-tune', 'Tune'), ('settings', 'Menu')]
        bw = W // 4
        by = y0 + 200
        for i, (ic, lab) in enumerate(btns):
            bx = i * bw
            sig = (ic, lab, ACCENTS[i % 4])
            def build_btn(bx=bx, ic=ic, lab=lab, accent=ACCENTS[i % 4]):
                out = self.fill(C_BG, bx + 3, by + 3, bx + bw - 4, H - 4)
                out += self.icon(ic, 28, bx + bw // 2 - 14, by + 8)
                out += self.text_c(bx + bw // 2, by + 42, lab, C_TEXT, C_BG,
                                   f_s)
                out += self.fill(accent, bx + 6, H - 10, bx + bw - 7, H - 7)
                return out
            self.region(('btn', i), sig, build_btn)
            on = (i == self.job_sel and not self.job_done)
            self.region(('btnsel', i), (on, sig), lambda bx=bx, on=on:
                        self.frame_rect(C_LINES if on else C_BG, bx + 1,
                                        by + 1, bx + bw - 2, H - 2))
        # thumbnail last: it is the biggest region, everything else first
        entry = self._thumb(fpath)
        self.region('job_thumb', (fpath, entry and entry['state']),
                    lambda: self._thumb_frames(entry, 72, 6, y0 + 4))

    # --- file confirm screen (KlipperScreen "Print" dialog) ---
    def _draw_preview(self):
        fname = self.preview['file']
        self._set_view(('preview', fname))
        entry = self._thumb(fname) or {'state': 'none', 'info': {},
                                       'prev': {}}
        self._draw_title('Print file')
        base = fname.split('/')[-1]
        self.region('pv_thumb', (fname, entry['state']),
                    lambda: self._thumb_frames(entry, 120, 60, CONTENT_Y + 6))
        info = entry.get('info', {})
        f, fs = self.f_label, self.f_small
        maxc = (W - 12) // self.fw[f]
        lines = self._wrap(base, maxc)
        meta1 = "  ".join(x for x in (
            info.get('time') and "Time %s" % info['time'],
            info.get('layer') and "Layer %smm" % info['layer']) if x)
        meta2 = "  ".join(x for x in (
            info.get('filament_g') and "%sg" % info['filament_g'],
            info.get('filament_m') and "%sm" % info['filament_m'],
            info.get('material')) if x)
        def build_text():
            y = CONTENT_Y + 130
            out = self.fill(C_BG, 0, y, W - 1, y + 74)
            for i, line in enumerate(lines[:2]):
                out += self.text_c(W // 2, y + i * (self.fh[f] + 2), line,
                                   C_TEXT, C_BG, f)
            out += self.text_c(W // 2, y + 38, meta1, C_DIM, C_BG, fs)
            out += self.text_c(W // 2, y + 56, meta2, C_DIM, C_BG, fs)
            return out
        self.region('pv_text', (tuple(lines), meta1, meta2), build_text)
        sel = self.preview['sel']
        for i, (ic, lab, accent) in enumerate((('printer', 'Print',
                                                ACCENTS[2]),
                                               ('back', 'Back',
                                                ACCENTS[0]))):
            bx, by, bw = i * (W // 2), CONTENT_Y + 208, W // 2
            def build_btn(bx=bx, by=by, bw=bw, ic=ic, lab=lab, accent=accent):
                out = self.fill(C_BG, bx + 3, by + 3, bx + bw - 4, H - 4)
                out += self.icon(ic, 28, bx + 14, by + 16)
                out += self.text(bx + 50, by + 22, lab, C_TEXT, C_BG, f)
                out += self.fill(accent, bx + 8, H - 10, bx + bw - 9, H - 7)
                return out
            self.region(('pv_btn', i), (ic, lab), build_btn)
            on = i == sel
            self.region(('pv_sel', i), (on,), lambda bx=bx, by=by, bw=bw,
                        on=on: self.frame_rect(C_LINES if on else C_BG,
                                               bx + 1, by + 1, bx + bw - 2,
                                               H - 2))

    # --- yes/no dialog ---
    def _draw_ask(self):
        a = self.ask
        self._set_view(('ask', a['title'], a['text']))
        self._draw_title(a['title'])
        sel = a['sel']
        def build():
            y0, y1 = 100, 230
            out = self.fill(C_PANEL, 10, y0, W - 11, y1)
            out += self.fill(ACCENTS[1], 10, y0, W - 11, y0 + 3)
            out += self.icon(a['icon'], 40, W // 2 - 20, y0 + 12)
            maxc = (W - 28) // self.fw[self.f_label]
            lines = self._wrap(a['text'], maxc)
            for k, line in enumerate(lines[:2]):
                out += self.text_c(W // 2, y0 + 58 + k * 18, line, C_TEXT,
                                   C_PANEL, self.f_label)
            for i, lab in enumerate(('Yes', 'No')):
                bx = 26 + i * 100
                on = i == sel
                bg = C_ACTIVE if on else C_BG
                out += self.fill(bg, bx, y0 + 96, bx + 88, y0 + 122)
                out += self.text_c(bx + 44, y0 + 101, lab, C_TEXT, bg,
                                   self.f_label)
                if on:
                    out += self.frame_rect(C_LINES, bx, y0 + 96, bx + 88,
                                           y0 + 122, 1)
            return out
        self.region('ask', sel, build)

    # --- generic list (files, objects, macros) ---
    def _draw_rows(self, key, title, rows, sel):
        """rows: dicts with label, sub, icon, icolor, thumb (fname|None).
        The selection is an outline, so moving it redraws two outlines; a
        new page replaces each row in place (no blank screen)."""
        top = (sel // LIST_ROWS) * LIST_ROWS
        pages = max(1, (len(rows) + LIST_ROWS - 1) // LIST_ROWS)
        self._set_view((key,))
        self._draw_title(title, "%d/%d" % (top // LIST_ROWS + 1, pages)
                         if pages > 1 else '')
        f, fs = self.f_label, self.f_small
        maxc = (W - 54) // self.fw[f]
        maxs = (W - 54) // self.fw[fs]
        thumbs = []
        for r in range(LIST_ROWS):
            k = top + r
            y = CONTENT_Y + r * ROW_H
            if k >= len(rows):
                self.region(('row', r), None, lambda y=y: self.fill(
                    C_BG, 0, y, W - 1, y + ROW_H - 1))
                self.region(('rthumb', r), None, lambda: [])
                self.region(('rsel', r), None, lambda: [])
                continue
            row = rows[k]
            on = k == sel
            sig = (row['label'], row.get('sub', ''), row.get('icon'),
                   row.get('icolor'), row.get('thumb'), k % 4)
            def build(y=y, row=row, k=k):
                out = self.fill(C_BG, 0, y + 3, W - 1, y + ROW_H - 4)
                out += self.fill(ACCENTS[k % 4], 3, y + 7, 4, y + ROW_H - 8)
                if not row.get('thumb'):
                    out += self.icon(row.get('icon', 'file'), 28, 12, y + 9,
                                     row.get('icolor', C_TEXT))
                sub = row.get('sub', '')
                if sub:
                    out += self.text(52, y + 5, row['label'][:maxc], C_TEXT,
                                     C_BG, f)
                    out += self.text(52, y + 25, sub[:maxs], C_DIM, C_BG, fs)
                else:
                    out += self.text(52, y + (ROW_H - self.fh[f]) // 2,
                                     row['label'][:maxc], C_TEXT, C_BG, f)
                return out
            self.region(('row', r), sig, build)
            self.region(('rsel', r), (on, sig), lambda y=y, on=on:
                        self.frame_rect(C_LINES if on else C_BG, 0, y + 1,
                                        W - 1, y + ROW_H - 2))
            if row.get('thumb'):
                thumbs.append((r, y, row['thumb'], sig))
            else:
                self.region(('rthumb', r), None, lambda: [])
        # thumbnails after all text so the list appears instantly
        for r, y, fname, sig in thumbs:
            entry = self._thumb(fname)
            self.region(('rthumb', r), (sig, fname, entry and entry['state']),
                        lambda y=y, e=entry: self._thumb_frames(e, 40, 7,
                                                                y + 3))

    def _draw_files(self, eventtime):
        files = self.sstate['files']
        rows = [{'label': 'Back', 'icon': 'back'}]
        for mtime, rel in files:
            entry = self.thumbs.get(rel)
            when = time.strftime('%d %b %H:%M', time.localtime(mtime))
            est = entry and entry.get('info', {}).get('time')
            rows.append({'label': rel.split('/')[-1], 'thumb': rel,
                         'sub': when + ("  " + est if est else '')})
        if not files:
            rows.append({'label': 'No G-code files', 'icon': 'info'})
        self._draw_rows('files', 'Print', rows, self.sstate['sel'])

    def _draw_objects(self, eventtime):
        names, excluded, cur = self._objects(eventtime)
        rows = [{'label': 'Back', 'icon': 'back'}]
        for n in names:
            if n in excluded:
                rows.append({'label': n, 'sub': 'excluded', 'icon': 'cancel',
                             'icolor': C_ERROR})
            else:
                rows.append({'label': n, 'icon': 'printer',
                             'sub': 'printing now' if n == cur else ''})
        if not names:
            rows.append({'label': 'No objects in file', 'icon': 'info'})
        self._draw_rows('objects', 'Exclude object', rows,
                        self.sstate['sel'])

    def _draw_macros(self, eventtime):
        rows = [{'label': 'Back', 'icon': 'back'}]
        for m, desc in self._macros():
            rows.append({'label': m, 'sub': desc, 'icon': 'custom-script'})
        self._draw_rows('macros', 'Macros', rows, self.sstate['sel'])

    def _draw_move(self, eventtime):
        st = self.sstate
        self._set_view(('move',))
        th = self._status('toolhead', eventtime)
        homed = th.get('homed_axes', '')
        pos = th.get('position', [0, 0, 0, 0])
        def p(i, ax, fmt):
            return ax.upper() + (fmt % pos[i] if ax in homed else '?')
        self._draw_title("%s %s %s" % (p(0, 'x', '%.1f'), p(1, 'y', '%.1f'),
                                       p(2, 'z', '%.2f')))
        th_h = 55
        f = self.f_label
        for i, (ic, lab, act) in enumerate(self.MOVE_ITEMS):
            x, y = (i % 2) * TILE_W, CONTENT_Y + (i // 2) * th_h
            if act == 'step':
                v = self.MOVE_STEPS[st['step']]
                lab = "Step %smm" % ('%g' % v)
            disabled = isinstance(act, tuple) and act[0] not in homed
            color = C_DIM if disabled else C_TEXT
            sig = (lab, ic, color, ACCENTS[i % 4])
            def build(x=x, y=y, ic=ic, lab=lab, color=color,
                      accent=ACCENTS[i % 4]):
                out = self.fill(C_BG, x + 4, y + 4, x + TILE_W - 5,
                                y + th_h - 4)
                out += self.icon(ic, 28, x + 10, y + 11, color)
                out += self.text(x + 44, y + (th_h - self.fh[f]) // 2 - 2,
                                 lab[:9], color, C_BG, f)
                out += self.fill(accent, x + 8, y + th_h - 6, x + TILE_W - 9,
                                 y + th_h - 5)
                return out
            self.region(('mv', i), sig, build)
            on = i == st['sel']
            self.region(('mvsel', i), (on, sig), lambda x=x, y=y, on=on:
                        self.frame_rect(C_LINES if on else C_BG, x + 2, y + 2,
                                        x + TILE_W - 3, y + th_h - 2))

    def _mesh_color(self, v, lim):
        # blue (low) -> green (zero) -> red (high), like Mainsail's map
        t = max(-1., min(1., v / lim)) if lim else 0.
        if t < 0:
            a = -t
            c = (int(0x00 * (1 - a) + 0x29 * a), int(0xC8 * (1 - a) + 0x62 * a),
                 int(0x53 * (1 - a) + 0xFF * a))
        else:
            c = (int(0x00 * (1 - t) + 0xFF * t), int(0xC8 * (1 - t) + 0x17 * t),
                 int(0x53 * (1 - t) + 0x44 * t))
        return ((c[0] >> 3) << 11) | ((c[1] >> 2) << 5) | (c[2] >> 3)

    def _draw_mesh(self, eventtime):
        data = self._mesh(eventtime)
        if data is None:
            self._set_view(('mesh', None))
            self._draw_title('Bed mesh')
            self.region('mesh_empty', 1, lambda: (
                self.icon('bed-mesh', 40, W // 2 - 20, 110)
                + self.text_c(W // 2, 160, "No mesh loaded", C_TEXT, C_BG)
                + self.text_c(W // 2, 184, "Run a mesh from Leveling", C_DIM,
                              C_BG, self.f_small)))
            return
        bm, m = data
        ny, nx = len(m), len(m[0])
        flat = [v for row in m for v in row]
        lo, hi = min(flat), max(flat)
        lim = max(abs(lo), abs(hi)) or 1e-6
        self._set_view(('mesh', nx, ny, bm.get('profile_name')))
        self._draw_title("%s  range %.3f" % (bm.get('profile_name') or
                                             'mesh', hi - lo))
        cell = min(228 // nx, 200 // ny)
        gx = (W - cell * nx) // 2
        gy = CONTENT_Y + 6
        sel = min(self.sstate['sel'], nx * ny - 1)
        for idx in range(nx * ny):
            # index walks the display row by row, back of the bed on top
            dr, c = idx // nx, idx % nx
            r = ny - 1 - dr
            v = m[r][c]
            on = idx == sel
            col = self._mesh_color(v, lim)
            x, y = gx + c * cell, gy + dr * cell
            self.region(('mc', idx), (col, on, cell), lambda x=x, y=y,
                        col=col, on=on:
                        self.frame_rect(C_TEXT if on else C_BG, x - 1, y - 1,
                                        x + cell - 1, y + cell - 1, 2)
                        + self.fill(col, x + (1 if on else 0),
                                    y + (1 if on else 0),
                                    x + cell - (3 if on else 2),
                                    y + cell - (3 if on else 2)))
        dr, c = sel // nx, sel % nx
        r = ny - 1 - dr
        mn, mx = bm.get('mesh_min', (0, 0)), bm.get('mesh_max', (0, 0))
        px = mn[0] + (mx[0] - mn[0]) * c / max(1, nx - 1)
        py = mn[1] + (mx[1] - mn[1]) * r / max(1, ny - 1)
        info = ("X%.0f Y%.0f  %+.3f" % (px, py, m[r][c]),
                "low %+.3f  high %+.3f" % (lo, hi))
        y0 = gy + ny * cell + 6
        def build_info():
            out = self.fill(C_BG, 0, y0, W - 1, H - 1)
            out += self.text_c(W // 2, y0 + 2, info[0], C_TEXT, C_BG,
                               self.f_label)
            out += self.text_c(W // 2, y0 + 22, info[1], C_DIM, C_BG,
                               self.f_small)
            # colour scale
            for k in range(20):
                v = -lim + 2 * lim * k / 19.
                xx = 20 + k * 10
                out += self.fill(self._mesh_color(v, lim), xx, y0 + 40,
                                 xx + 9, y0 + 46)
            return out
        self.region('mesh_info', (info, y0), build_info)

    # ------------------------------------------------------------------
    # g-code commands
    def cmd_REDRAW(self, gcmd):
        self.view = None
        self._full_clear()
        self.request_redraw()

    def cmd_OPEN(self, gcmd):
        name = gcmd.get('SCREEN').lower()
        if name not in ('files', 'objects', 'macros', 'move', 'mesh'):
            raise gcmd.error("Unknown screen '%s'" % name)
        self._open_screen(name)
        self.request_redraw()

    def cmd_BRIGHTNESS(self, gcmd):
        self.brightness = gcmd.get_int('VALUE', minval=0, maxval=64)
        self.urgent.append(self._frame([CMD_BACKLIGHT, self.brightness]))
        self._kick()

    def cmd_TEST(self, gcmd):
        hold = gcmd.get_float('HOLD', 20., minval=1.)
        self._full_clear()
        y = 2
        for font in range(0, 6):
            self.urgent.extend(self.text(0, y, "%d:0123456789ABCDEFGHIJKLMNOP"
                                         % font, C_TEXT, C_BG, font))
            y += self.fh.get(font, 16) + 2
            for px in range(0, W, 10):
                tick = 4 if px % 50 else 8
                self.urgent.extend(self.fill(ACCENTS[0], px, y, px, y + tick))
            y += 12
            if y > H - 40:
                break
        self.hold_until = self.reactor.monotonic() + hold
        self.pending.clear()
        self._kick()
        gcmd.respond_info(
            "Font samples shown for %.0fs (ticks every 10px). Set font_widths"
            " / font_heights in [v3se_screen] to what you measure." % hold)


def load_config(config):
    return V3SEScreen(config)
