# G-code thumbnail extraction and reduction for the V3 SE screen.
#
# Slicers (Orca, Prusa, Cura plugin...) embed base64 thumbnails as
#   ; thumbnail begin 96x96 1234      (PNG)
#   ; thumbnail_QOI begin 96x96 1234  (QOI)
# This module finds the best one, decodes it with the standard library only
# (no Pillow in klippy-env), scales it, reduces it to a small palette and
# converts it into filled rectangles the screen can draw. It also reads the
# slicer's time / filament / layer-height comments.
#
# This file may be distributed under the terms of the GNU GPLv3 license.
import base64, os, re, struct, zlib

HEAD_BYTES = 1024 * 1024
TAIL_BYTES = 96 * 1024

THUMB_RE = re.compile(
    rb'; thumbnail(?:_(PNG|QOI|JPG))? begin (\d+)x(\d+) \d+\s*\n(.*?)'
    rb'; thumbnail(?:_(?:PNG|QOI|JPG))? end', re.S)

######################################################################
# Decoders
######################################################################

def _paeth(a, b, c):
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    return b if pb <= pc else c

def decode_png(data):
    """8-bit RGB/RGBA/greyscale(+alpha)/palette, non-interlaced PNG ->
    (w, h, rows of (r, g, b, a))."""
    if data[:8] != b'\x89PNG\r\n\x1a\n':
        raise ValueError("not a PNG")
    pos, idat, plte, trns = 8, b'', None, None
    w = h = depth = ctype = interlace = None
    while pos < len(data):
        length, = struct.unpack('>I', data[pos:pos + 4])
        ctype_ = data[pos + 4:pos + 8]
        body = data[pos + 8:pos + 8 + length]
        pos += 12 + length
        if ctype_ == b'IHDR':
            w, h, depth, ctype, _, _, interlace = struct.unpack('>IIBBBBB',
                                                                body)
        elif ctype_ == b'PLTE':
            plte = body
        elif ctype_ == b'tRNS':
            trns = body
        elif ctype_ == b'IDAT':
            idat += body
        elif ctype_ == b'IEND':
            break
    if depth != 8 or interlace:
        raise ValueError("unsupported PNG (depth %s interlace %s)"
                         % (depth, interlace))
    bpp = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[ctype]
    raw = zlib.decompress(idat)
    stride = w * bpp
    prev = bytearray(stride)
    rows = []
    i = 0
    for _ in range(h):
        ftype = raw[i]
        line = bytearray(raw[i + 1:i + 1 + stride])
        i += 1 + stride
        if ftype == 1:
            for x in range(bpp, stride):
                line[x] = (line[x] + line[x - bpp]) & 0xff
        elif ftype == 2:
            for x in range(stride):
                line[x] = (line[x] + prev[x]) & 0xff
        elif ftype == 3:
            for x in range(stride):
                left = line[x - bpp] if x >= bpp else 0
                line[x] = (line[x] + ((left + prev[x]) >> 1)) & 0xff
        elif ftype == 4:
            for x in range(stride):
                left = line[x - bpp] if x >= bpp else 0
                ul = prev[x - bpp] if x >= bpp else 0
                line[x] = (line[x] + _paeth(left, prev[x], ul)) & 0xff
        px = []
        for x in range(w):
            o = x * bpp
            if ctype == 6:
                px.append(tuple(line[o:o + 4]))
            elif ctype == 2:
                px.append((line[o], line[o + 1], line[o + 2], 255))
            elif ctype == 0:
                v = line[o]
                px.append((v, v, v, 255))
            elif ctype == 4:
                v = line[o]
                px.append((v, v, v, line[o + 1]))
            else:
                k = line[o]
                r, g, b = plte[k * 3:k * 3 + 3]
                a = trns[k] if trns is not None and k < len(trns) else 255
                px.append((r, g, b, a))
        rows.append(px)
        prev = line
    return w, h, rows

def decode_qoi(data):
    if data[:4] != b'qoif':
        raise ValueError("not a QOI image")
    w, h = struct.unpack('>II', data[4:12])
    idx = [(0, 0, 0, 0)] * 64
    r, g, b, a = 0, 0, 0, 255
    pos, run, out = 14, 0, []
    for _ in range(w * h):
        if run:
            run -= 1
        else:
            b1 = data[pos]; pos += 1
            if b1 == 0xFE:
                r, g, b = data[pos], data[pos + 1], data[pos + 2]; pos += 3
            elif b1 == 0xFF:
                r, g, b, a = data[pos:pos + 4]; pos += 4
            elif b1 >> 6 == 0:
                r, g, b, a = idx[b1]
            elif b1 >> 6 == 1:
                r = (r + ((b1 >> 4) & 3) - 2) & 0xff
                g = (g + ((b1 >> 2) & 3) - 2) & 0xff
                b = (b + (b1 & 3) - 2) & 0xff
            elif b1 >> 6 == 2:
                b2 = data[pos]; pos += 1
                dg = (b1 & 0x3f) - 32
                r = (r + dg - 8 + ((b2 >> 4) & 0xf)) & 0xff
                g = (g + dg) & 0xff
                b = (b + dg - 8 + (b2 & 0xf)) & 0xff
            else:
                run = b1 & 0x3f
        px = (r, g, b, a)
        idx[(r * 3 + g * 5 + b * 7 + a * 11) % 64] = px
        out.append(px)
    return w, h, [out[y * w:(y + 1) * w] for y in range(h)]

######################################################################
# Reading the g-code file
######################################################################

def read_gcode_info(path):
    """Return dict with 'thumb' (w, h, rows) or None plus slicer metadata."""
    size = os.path.getsize(path)
    with open(path, 'rb') as f:
        head = f.read(HEAD_BYTES)
        tail = b''
        if size > HEAD_BYTES:
            f.seek(max(HEAD_BYTES, size - TAIL_BYTES))
            tail = f.read()
    info = {'thumb': None}
    best = None
    for m in THUMB_RE.finditer(head + b'\n' + tail):
        fmt = (m.group(1) or b'PNG').decode()
        tw, th = int(m.group(2)), int(m.group(3))
        if fmt == 'JPG':
            continue
        # prefer the smallest thumbnail that is still >= 96 px, else largest
        score = (0, tw) if tw >= 96 else (1, -tw)
        if best is None or score < best[0]:
            best = (score, fmt, m.group(4))
    if best is not None:
        b64 = b''.join(l.lstrip(b'; ').strip()
                       for l in best[2].splitlines())
        try:
            blob = base64.b64decode(b64)
            info['thumb'] = (decode_qoi(blob) if best[1] == 'QOI'
                             else decode_png(blob))
        except Exception as e:
            info['thumb_error'] = str(e)
    text = (head[-200000:] + b'\n' + tail).decode('ascii', 'ignore')
    def find(pattern):
        m = re.search(pattern, text, re.M | re.I)
        return m.group(1).strip() if m else None
    info['time'] = find(r'^;\s*estimated printing time[^=]*=\s*(.+)$') or \
        find(r'^;TIME:(\d+)')
    if info['time'] and info['time'].isdigit():
        t = int(info['time'])
        info['time'] = "%dh %dm" % (t // 3600, (t // 60) % 60)
    info['filament_g'] = find(r'^;\s*(?:total )?filament used \[g\]\s*=\s*'
                              r'([\d.]+)')
    info['filament_m'] = find(r'^;\s*filament used \[mm\]\s*=\s*([\d.]+)')
    if info['filament_m']:
        info['filament_m'] = "%.2f" % (float(info['filament_m']) / 1000.)
    info['layer'] = find(r'^;\s*layer_height\s*=\s*([\d.]+)') or \
        find(r'^;Layer height:\s*([\d.]+)')
    info['material'] = find(r'^;\s*filament_type\s*=\s*([^;\n]+)')
    return info

######################################################################
# Reduction to screen rectangles
######################################################################

def scale(img, size, bg):
    """Box-filter the image into size x size (aspect kept, centered).
    Transparent pixels are blended onto bg; returns rows of (r,g,b) or None
    for fully transparent output pixels."""
    w, h, rows = img
    s = max(w, h) / float(size)
    out_w, out_h = int(round(w / s)), int(round(h / s))
    ox, oy = (size - out_w) // 2, (size - out_h) // 2
    grid = [[None] * size for _ in range(size)]
    for y in range(out_h):
        y0, y1 = int(y * s), max(int(y * s) + 1, int((y + 1) * s))
        for x in range(out_w):
            x0, x1 = int(x * s), max(int(x * s) + 1, int((x + 1) * s))
            r = g = b = a = n = 0
            for yy in range(y0, min(y1, h)):
                row = rows[yy]
                for xx in range(x0, min(x1, w)):
                    pr, pg, pb, pa = row[xx]
                    r += pr * pa; g += pg * pa; b += pb * pa; a += pa
                    n += 1
            if not n or a < 64 * n:
                continue
            al = a / (255. * n)
            r, g, b = r / a, g / a, b / a
            grid[oy + y][ox + x] = (int(r * al + bg[0] * (1 - al)),
                                    int(g * al + bg[1] * (1 - al)),
                                    int(b * al + bg[2] * (1 - al)))
    return grid

def quantize(grid, colors):
    """Small k-means palette reduction. Returns (palette, index grid)."""
    pts = [p for row in grid for p in row if p is not None]
    if not pts:
        return [], grid
    # seed by luminance spread
    pts_sorted = sorted(set(pts), key=lambda p: p[0] * 3 + p[1] * 6 + p[2])
    k = min(colors, len(pts_sorted))
    pal = [pts_sorted[int(i * (len(pts_sorted) - 1) / max(1, k - 1))]
           for i in range(k)]
    for _ in range(6):
        sums = [[0, 0, 0, 0] for _ in pal]
        for p in pts:
            best = min(range(len(pal)), key=lambda i: (
                (p[0] - pal[i][0]) ** 2 + (p[1] - pal[i][1]) ** 2
                + (p[2] - pal[i][2]) ** 2))
            s = sums[best]
            s[0] += p[0]; s[1] += p[1]; s[2] += p[2]; s[3] += 1
        pal = [(s[0] // s[3], s[1] // s[3], s[2] // s[3]) if s[3] else pal[i]
               for i, s in enumerate(sums)]
    cache = {}
    def nearest(p):
        if p not in cache:
            cache[p] = min(range(len(pal)), key=lambda i: (
                (p[0] - pal[i][0]) ** 2 + (p[1] - pal[i][1]) ** 2
                + (p[2] - pal[i][2]) ** 2))
        return cache[p]
    idx = [[None if p is None else nearest(p) for p in row] for row in grid]
    return pal, idx

def to_rects(idx, ncolors, size, skip=None):
    """Per palette entry: rectangles (x, y, w, h) built by merging equal
    horizontal runs on consecutive rows. Colour 'skip' is not drawn (it
    matches the background fill)."""
    out = []
    for c in range(ncolors):
        if c == skip:
            out.append([])
            continue
        rects, open_runs = [], {}
        for y in range(size + 1):
            runs = {}
            if y < size:
                row = idx[y]
                x = 0
                while x < size:
                    if row[x] == c:
                        s = x
                        while x < size and row[x] == c:
                            x += 1
                        runs[(s, x - s)] = True
                    else:
                        x += 1
            nxt = {}
            for key, start in open_runs.items():
                if key in runs:
                    nxt[key] = start
                else:
                    rects.append((key[0], start, key[1], y - start))
            for key in runs:
                if key not in nxt:
                    nxt[key] = y
            open_runs = nxt
        out.append(rects)
    return out

def build_preview(img, size, bg, colors=8):
    """Returns (bg565, [(rgb565, rects), ...]) ready to draw; the most
    common colour becomes the backdrop fill so it costs nothing."""
    grid = scale(img, size, bg)
    pal, idx = quantize(grid, colors)
    counts = [0] * len(pal)
    for row in idx:
        for c in row:
            if c is not None:
                counts[c] += 1
    rects = to_rects(idx, len(pal), size)
    def c565(p):
        return ((p[0] >> 3) << 11) | ((p[1] >> 2) << 5) | (p[2] >> 3)
    return [(c565(pal[i]), rects[i]) for i in range(len(pal))
            if rects[i]], sum(counts)
