"""Pictures in the host's window: a photo scaled by ffmpeg, written as sixel for the terminal (foot shows it).

    pixels = load(path, box_w, box_h)       # (w, h, rgb bytes) or None
    text = sixel(w, h, rgb)                 # what the terminal is sent

Python's standard library only. ffmpeg (which OSYR's image has) reads the photo and scales it into the box; its
answer is a PPM (a short header with the size, then the pixels). The colours are brought down to a fixed palette
(6x6x6 colours and 24 greys) and written in sixel bands of six rows, each colour of a band run-length coded.

A photo's name is never put on a command line among words: ffmpeg is started with a list of arguments, reads the
photo from a file this program opened (`pipe:N`), and is told its format from the file's first bytes, so that no other format
(a playlist that names other files) can be chosen for it.
"""
import os
import re
import shutil
import stat
import subprocess

MAX_FILE = 64 * 1024 * 1024   # bytes: a bigger file is not a photo to show
TIMEOUT = 15                  # seconds ffmpeg has to read and scale one
MAX_W, MAX_H = 1600, 1200     # pixels drawn at most, whatever the window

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


def load(path, box_w, box_h, timeout=TIMEOUT):
    """(w, h, rgb) of a photo scaled to fit in box_w x box_h pixels (its shape kept), or None
    when it cannot be: no ffmpeg, not a regular file, a link, a format that is not a picture's."""
    exe = ffmpeg()
    if not exe or not isinstance(path, str) or not os.path.isabs(path) or "\0" in path:
        return None
    box_w, box_h = max(1, min(int(box_w), MAX_W)), max(1, min(int(box_h), MAX_H))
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
        cmd = [exe, "-nostdin", "-hide_banner", "-v", "error", "-protocol_whitelist", "pipe",
               "-f", fmt, "-i", f"pipe:{fd}", "-frames:v", "1",
               "-vf", f"scale={box_w}:{box_h}:force_original_aspect_ratio=decrease,format=rgb24",
               "-c:v", "ppm", "-f", "image2pipe", "pipe:1"]
        try:
            out = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                 pass_fds=(fd,), timeout=timeout).stdout
        except (OSError, subprocess.SubprocessError):
            return None
    finally:
        os.close(fd)
    return read_ppm(out)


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


def crop(w, h, rgb, top, rows):
    """The rows top..top+rows of a picture."""
    top = max(0, min(top, h))
    rows = max(0, min(rows, h - top))
    return w, rows, rgb[top * w * 3:(top + rows) * w * 3]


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


def sixel(w, h, rgb):
    """The sixel text of a picture (DCS ... ST): its own palette registers, one band of six rows at a time.
    Pixels of no colour are left as they were (the window's background shows)."""
    idx = quantize(rgb)
    used = sorted(set(idx))
    out = [f'\x1bP0;1;0q"1;1;{w};{h}']
    for c in used:
        r, g, b = PALETTE[c]
        out.append(f"#{c};2;{r * 100 // 255};{g * 100 // 255};{b * 100 // 255}")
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
