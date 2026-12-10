"""Pictures in the host's window: a photo scaled by ffmpeg, written as sixel for the terminal (foot shows it).

    pixels = load(path, box_w, box_h)       # (w, h, indices, palette) or None
    text = sixel(*crop(w, h, indices, top, rows), palette)   # what the terminal is sent

Python's standard library only. ffmpeg (which OSYR's image has) reads the photo, scales it into the box and makes
the photo's own palette: `palettegen` picks the colours this photo has (up to 256, or fewer when the terminal has
fewer colour registers) and `paletteuse` dithers it with them (sierra2_4a), so that a sky has no bands. Its answer
is an 8-bit BMP (the palette, then one byte a pixel). When that cannot be done (an ffmpeg without those filters),
ffmpeg is asked for plain pixels (PPM) and they are brought down here to a fixed palette (6x6x6 colours and 24
greys), with no dither. Either way the pixels are written in sixel bands of six rows, each colour of a band
run-length coded. The palette is made once for the whole picture, so the bands drawn one at a time match.

A photo's name is never put on a command line among words: ffmpeg is started with a list of arguments, reads the
photo from a file this program opened (`pipe:N`), and is told its format from the file's first bytes, so that no other format
(a playlist that names other files) can be chosen for it.
"""
import os
import re
import shutil
import stat
import struct
import subprocess

MAX_FILE = 64 * 1024 * 1024   # bytes: a bigger file is not a photo to show
TIMEOUT = 15                  # seconds ffmpeg has to read and scale one
MAX_W, MAX_H = 1600, 1200     # pixels drawn at most, whatever the window
COLORS = 256                  # colours of a photo's own palette at most (ffmpeg's palettes have 256)
DITHER = "sierra2_4a"         # how paletteuse spreads the error: fine grain, no worms, fast

# What a photo's first bytes say it is, and the ffmpeg reader for it
FORMATS = [(b"\xff\xd8\xff", "jpeg_pipe"), (b"\x89PNG\r\n\x1a\n", "png_pipe"), (b"GIF8", "gif_pipe"),
           (b"BM", "bmp_pipe"), (b"II*\0", "tiff_pipe"), (b"MM\0*", "tiff_pipe")]


def ffmpeg():
    """The ffmpeg to use (FALKEN_FFMPEG names one), or None."""
    return os.environ.get("FALKEN_FFMPEG") or shutil.which("ffmpeg")


def kind_of(head):
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp_pipe"
    return next((fmt for magic, fmt in FORMATS if head.startswith(magic)), None)


def load(path, box_w, box_h, timeout=TIMEOUT, colors=COLORS):
    """(w, h, indices, palette) of a photo scaled to fit in box_w x box_h pixels (its shape kept): one palette
    index a pixel, and the palette's (r, g, b) colours, at most `colors` of them (the terminal's registers). None
    when it cannot be: no ffmpeg, not a regular file, a link, a format that is not a picture's."""
    exe = ffmpeg()
    if not exe or not isinstance(path, str) or not os.path.isabs(path) or "\0" in path:
        return None
    box_w, box_h = max(1, min(int(box_w), MAX_W)), max(1, min(int(box_h), MAX_H))
    colors = max(4, min(int(colors or COLORS), COLORS))
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_FILE:
            return None
        head = os.pread(fd, 16, 0)
        fmt = kind_of(head)
        if fmt is None:
            return None
        scale = f"scale={box_w}:{box_h}:force_original_aspect_ratio=decrease,format=rgb24"
        adaptive = (f"{scale},split[a][b];[a]palettegen=max_colors={colors}:reserve_transparent=0[p];"
                    f"[b][p]paletteuse=dither={DITHER}")
        got = run(exe, fd, fmt, ["-vf", adaptive, "-c:v", "bmp", "-pix_fmt", "pal8"], timeout)
        px = read_bmp(got)
        if px is None and got is not None:   # (an ffmpeg without palettegen: the fixed palette)
            os.lseek(fd, 0, os.SEEK_SET)
            rgb = read_ppm(run(exe, fd, fmt, ["-vf", scale, "-c:v", "ppm"], timeout))
            if rgb is not None:
                w, h, data = rgb
                px = (w, h, quantize(data), PALETTE)
    finally:
        os.close(fd)
    return px


def run(exe, fd, fmt, out_args, timeout):
    """What ffmpeg writes for the first frame of the photo it reads from fd; None when it took too long."""
    cmd = [exe, "-nostdin", "-hide_banner", "-v", "error", "-protocol_whitelist", "pipe",
           "-f", fmt, "-i", f"pipe:{fd}", "-frames:v", "1", *out_args, "-f", "image2pipe", "pipe:1"]
    try:
        return subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              pass_fds=(fd,), timeout=timeout).stdout
    except (OSError, subprocess.SubprocessError):
        return None


def read_bmp(data):
    """(w, h, indices, palette) of an 8-bit BMP (ffmpeg's: rows bottom up, each padded to 4 bytes), or None."""
    if not data or len(data) < 54 or data[:2] != b"BM":
        return None
    off, dib = struct.unpack_from("<II", data, 10)
    w, h, planes, bits, comp = struct.unpack_from("<iiHHI", data, 18)
    used = struct.unpack_from("<I", data, 46)[0]
    if bits != 8 or comp != 0 or w < 1 or h == 0 or dib < 40:
        return None
    n = used or min(256, (off - 14 - dib) // 4)
    if not 1 <= n <= 256 or 14 + dib + 4 * n > off:
        return None
    raw = data[14 + dib:14 + dib + 4 * n]
    palette = [(raw[i + 2], raw[i + 1], raw[i]) for i in range(0, 4 * n, 4)]
    stride = (w + 3) & ~3
    rows = abs(h)
    if len(data) < off + stride * rows:
        return None
    if stride == w:
        body = data[off:off + w * rows]
        if h > 0:
            body = b"".join(body[i * w:(i + 1) * w] for i in range(rows - 1, -1, -1))
    else:
        order = range(rows - 1, -1, -1) if h > 0 else range(rows)
        body = b"".join(data[off + i * stride:off + i * stride + w] for i in order)
    top = max(body)
    if top >= n:
        return None
    return w, rows, body, palette[:top + 1]   # (ffmpeg writes 256 entries whatever palettegen chose)


PPM = re.compile(rb"P6\s+(\d+)\s+(\d+)\s+255\s")


def read_ppm(data):
    m = PPM.match(data or b"")
    if not m:
        return None
    w, h = int(m.group(1)), int(m.group(2))
    rgb = data[m.end():m.end() + w * h * 3]
    if w < 1 or h < 1 or len(rgb) != w * h * 3:
        return None
    return w, h, rgb


def crop(w, h, pixels, top, rows):
    """The rows top..top+rows of a picture (pixels of one byte, an index, or three, rgb)."""
    size = max(1, len(pixels) // max(1, w * h))
    top = max(0, min(top, h))
    rows = max(0, min(rows, h - top))
    return w, rows, pixels[top * w * size:(top + rows) * w * size]


# --- The palette -----------------------------------------------------------------------------

LEVELS = (0, 51, 102, 153, 204, 255)
GREYS = tuple(8 + 10 * i for i in range(24))
PALETTE = [(r, g, b) for r in LEVELS for g in LEVELS for b in LEVELS] + [(v, v, v) for v in GREYS]
_lut = None


def _nearest_level(v):
    return min(range(6), key=lambda i: abs(LEVELS[i] - v))


def lut():
    """The palette index of every colour, read with 5 bits a channel (32768 entries)."""
    global _lut
    if _lut is None:
        table = bytearray(32768)
        for r in range(32):
            rv = r * 8 + 4
            ri = _nearest_level(rv)
            for g in range(32):
                gv = g * 8 + 4
                gi = _nearest_level(gv)
                for b in range(32):
                    bv = b * 8 + 4
                    bi = _nearest_level(bv)
                    cube = ri * 36 + gi * 6 + bi
                    cr, cg, cb = PALETTE[cube]
                    d_cube = (cr - rv) ** 2 + (cg - gv) ** 2 + (cb - bv) ** 2
                    mean = (rv + gv + bv) // 3
                    gi2 = max(0, min(23, round((mean - 8) / 10)))
                    gv2 = GREYS[gi2]
                    d_grey = (gv2 - rv) ** 2 + (gv2 - gv) ** 2 + (gv2 - bv) ** 2
                    table[(r << 10) | (g << 5) | b] = 216 + gi2 if d_grey < d_cube else cube
        _lut = bytes(table)
    return _lut


_SHIFT3 = bytes(v >> 3 for v in range(256))


def quantize(rgb):
    """A palette index (one byte) for each pixel."""
    table = lut()
    r = rgb[0::3].translate(_SHIFT3)
    g = rgb[1::3].translate(_SHIFT3)
    b = rgb[2::3].translate(_SHIFT3)
    return bytes(table[(x << 10) | (y << 5) | z] for x, y, z in zip(r, g, b))


# --- Sixel -----------------------------------------------------------------------------------

_masks = {}
_PLUS63 = bytes(range(63, 256)) + bytes(63)  # (only 0..63 are used)
_RUN = re.compile(rb"(.)\1{3,}")


def _mask(color, bit):
    """A table that turns this colour into this sixel bit, and every other into 0."""
    key = (color, bit)
    t = _masks.get(key)
    if t is None:
        b = bytearray(256)
        b[color] = 1 << bit
        t = _masks[key] = bytes(b)
    return t


def _runs(m):
    run = m.group(0)
    return b"!%d%c" % (len(run), run[0])


def sixel(w, h, pixels, palette=None):
    """The sixel text of a picture (DCS ... ST): its own palette registers, one band of six rows at a time.
    pixels: palette indices, or rgb (three bytes a pixel) brought to the fixed palette when no palette is given.
    Pixels of no colour are left as they were (the window's background shows)."""
    if palette is None:
        idx, palette = quantize(pixels), PALETTE
    else:
        idx = pixels
    used = sorted(set(idx))
    out = [f'\x1bP0;1;0q"1;1;{w};{h}']
    for c in used:
        r, g, b = palette[c]
        out.append(f"#{c};2;{(r * 100 + 127) // 255};{(g * 100 + 127) // 255};{(b * 100 + 127) // 255}")
    for y in range(0, h, 6):
        rows = [idx[(y + k) * w:(y + k + 1) * w] for k in range(min(6, h - y))]
        colors = set()
        for row in rows:
            colors.update(row)
        band = []
        for c in sorted(colors):
            bits = 0
            for k, row in enumerate(rows):
                bits |= int.from_bytes(row.translate(_mask(c, k)), "big")
            data = bits.to_bytes(w, "big").translate(_PLUS63).rstrip(b"?")
            band.append(f"#{c}" + _RUN.sub(_runs, data).decode("ascii"))
        out.append("$".join(band) + ("-" if y + 6 < h else ""))
    out.append("\x1b\\")
    return "".join(out)
