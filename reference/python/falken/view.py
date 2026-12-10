"""The host's window for views, drawn in a terminal.

    python3 -m falken.view APP [--headless] [--once] [--plain] [--width N] [--height N]

An application draws nothing. A read capability may answer with a `view` (a document or a
list); this program calls that capability again and again, as the request file says
(host.view_request_path), and draws what comes back. Only the terminal's own colours are
used: bold, dim, italic and reverse.

A part of a document may carry an `image`: the path of a picture. When the terminal shows
pictures (sixel: foot does) and ffmpeg is there, the picture is drawn above the part's text
(falken.picture); otherwise the part shows the file's name. FALKEN_SIXEL=0 or 1 says it
instead of asking the terminal.

FALKEN_VIEW_STYLE=framed draws a rule under the title (with the status beside it) and above the footer, whose keys
are in bold; the body does not move.

A document with `"paged": true` (the slides of a presentation) shows each part's picture as big as the window, and
PgDn, Space, Right or l go to the next part, PgUp, h or Left (when there is no back) to the previous one.

Rendering is pure (`layout`, `frame`) and knows nothing about the terminal; `Viewer` holds
the state (scroll, selection, back stack); `Screen` is the only part that touches termios.
Python standard library only, no curses.
"""
import argparse
import fcntl
import json
import os
import re
import select
import signal
import struct
import sys
import termios
import time
import tty
import unicodedata

from . import META_RISK, META_VIEW, host, mcp, picture

POLL = 0.3          # seconds between two calls of the capability
# FALKEN_VIEW_STYLE=framed: the title's row with the status beside it, dim rules under it and above the footer, the
# footer's keys in bold (the host's choice, e.g. OSYR's look); otherwise the plain frame. Attributes only, always.
FRAMED = os.environ.get("FALKEN_VIEW_STYLE") == "framed"
MARK_SECONDS = 4.0  # how long a changed part stays marked
ESC_WAIT = 0.05     # a lone ESC with nothing after it for this long is the Escape key
CANNOT = "This cannot be shown."
NO_ANSWER = "The application does not answer."

BOLD, DIM, ITALIC, REV = 1, 2, 4, 8
SGR = ((BOLD, "1"), (DIM, "2"), (ITALIC, "3"), (REV, "7"))
GUTTER = 4          # columns of the reference; column 5 is the mark; the text starts at column 6
LEFT = GUTTER + 1
RIGHT = 2           # right margin
MIN_TEXT = 20       # nested lists keep at least this many columns of text


# --- Cells and widths -----------------------------------------------------------------
# A cell is (character, attributes). A line is a list of cells.

def cw(ch):
    """Columns a character takes on a terminal."""
    if unicodedata.combining(ch) or unicodedata.category(ch) in ("Mn", "Me", "Cf", "Cc"):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def width(cells):
    return sum(cw(c[0]) for c in cells)


def text_width(s):
    return sum(cw(ch) for ch in s)


def cells_of(s, attr=0):
    """Cells of a string; tabs become spaces, control and format characters are dropped (an application
    must not be able to send escape sequences to the terminal)."""
    out = []
    for ch in s:
        if ch == "\t":
            out.extend((" ", attr) for _ in range(4))
        elif unicodedata.category(ch) in ("Cc", "Cf"):
            continue  # (zero-width and direction marks can hide or reorder what the user reads)
        else:
            out.append((ch, attr))
    return out


def clip(cells, w):
    """The first cells that fit in w columns."""
    out, used = [], 0
    for c in cells:
        k = cw(c[0])
        if used + k > w:
            break
        out.append(c)
        used += k
    return out


def cut(cells, w):
    """Fits the cells in w columns, ending in an ellipsis when something was left out."""
    if width(cells) <= w:
        return list(cells)
    if w <= 0:
        return []
    attr = cells[-1][1] if cells else 0
    return clip(cells, w - 1) + [("…", attr)]


def pad_to(row, col):
    row.extend((" ", 0) for _ in range(col - width(row)))


def with_attr(cells, attr):
    return [(ch, a | attr) for ch, a in cells]


def render_cells(cells, plain):
    if plain:
        return "".join(c[0] for c in cells).rstrip()
    out, cur = [], 0
    for ch, a in cells:
        if a != cur:
            out.append("\x1b[0m" + "".join(f"\x1b[{code}m" for bit, code in SGR if a & bit) if a else "\x1b[0m")
            cur = a
        out.append(ch)
    if cur:
        out.append("\x1b[0m")
    return "".join(out)


# --- Inline Markdown -------------------------------------------------------------------

def _closing(s, start, mark, word):
    """Index of a closing `mark` at or after start, or -1. A closer follows a non-space; for
    underscores it must also end the word."""
    j = s.find(mark, start)
    while j != -1:
        after = s[j + len(mark)] if j + len(mark) < len(s) else ""
        if not s[j - 1].isspace() and not (word and after.isalnum()) and not (len(mark) == 1 and after == mark):
            return j
        j = s.find(mark, j + 1)
    return -1


def inline(s, base=0):
    """Cells of a piece of text with `**bold**`, `*italic*` and `code` applied; markers that
    are not balanced stay as they are."""
    out, i, n = [], 0, len(s)
    while i < n:
        c = s[i]
        if c == "\\" and i + 1 < n and s[i + 1] in "\\`*_[]()#+-.!>~|{}":
            out.extend(cells_of(s[i + 1], base))
            i += 2
            continue
        if c == "`":
            j = s.find("`", i + 1)
            if j > i + 1:
                out.extend(cells_of(s[i + 1:j], base | DIM))
                i = j + 1
                continue
        if c in "*_" and s.startswith(c * 2, i):
            word = c == "_"
            if not (word and i > 0 and s[i - 1].isalnum()) and i + 2 < n and not s[i + 2].isspace():
                j = _closing(s, i + 2, c * 2, word)
                if j > i + 2:
                    out.extend(inline(s[i + 2:j], base | BOLD))
                    i = j + 2
                    continue
            out.extend(cells_of(c * 2, base))
            i += 2
            continue
        if c in "*_" and i + 1 < n and not s[i + 1].isspace() and s[i + 1] != c:
            word = c == "_"
            if not (word and i > 0 and s[i - 1].isalnum()):
                j = _closing(s, i + 2, c, word)
                if j > i + 1:
                    out.extend(inline(s[i + 1:j], base | ITALIC))
                    i = j + 1
                    continue
        out.extend(cells_of(c, base))
        i += 1
    return out


def wrap(cells, w):
    """Word-wraps cells to w columns at spaces; a word longer than a line is cut. Always at
    least one (possibly empty) line."""
    w = max(1, w)
    words, cur = [], []
    for c in cells:
        if c[0] == " ":
            if cur:
                words.append(cur)
                cur = []
        else:
            cur.append(c)
    if cur:
        words.append(cur)
    lines, line, used = [], [], 0
    for word in words:
        ww = width(word)
        if line and used + 1 + ww <= w:
            line.append((" ", 0))
            line.extend(word)
            used += 1 + ww
            continue
        if line:
            lines.append(line)
            line, used = [], 0
        while width(word) > w:
            head = clip(word, w) or word[:1]
            lines.append(head)
            word = word[len(head):]
        line, used = list(word), width(word)
    if line or not lines:
        lines.append(line)
    return lines


# --- Blocks of a part ------------------------------------------------------------------

HEADING = re.compile(r"^\s{0,3}(#{1,6})(?:\s+(.*?))?\s*#*\s*$")
RULE = re.compile(r"^\s{0,3}([-*_])(?:\s*\1){2,}\s*$")
ITEM = re.compile(r"^(\s*)([-*+]|\d+[.)])(?:\s+(.*))?$")
FENCE = re.compile(r"^\s{0,3}(```|~~~)")
TASK = re.compile(r"^\[([ xX])\](?:\s+(.*))?$")
QUOTE = re.compile(r"^\s{0,3}>\s?(.*)$")


TABLE_ROW = re.compile(r"^\s{0,3}\|")
TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$")


def _starts_block(line):
    return bool(HEADING.match(line) or RULE.match(line) or ITEM.match(line) or FENCE.match(line)
                or QUOTE.match(line) or TABLE_ROW.match(line))


def table_cells(line):
    s = line.strip()
    s = s[1:] if s.startswith("|") else s
    s = s[:-1] if s.endswith("|") and not s.endswith("\\|") else s
    return [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", s)]


def blocks(text):
    """The blocks of a part: (kind, data) with kind in heading, item, quote, rule, code, table, para."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out, i = [], 0
    while i < len(lines):
        line = lines[i].expandtabs(4)
        if not line.strip():
            i += 1
            continue
        m = FENCE.match(line)
        if m:
            fence, body = m.group(1), []
            i += 1
            while i < len(lines) and not lines[i].strip().startswith(fence):
                body.append(lines[i])
                i += 1
            i += 1  # the closing fence
            out.append(("code", body))
            continue
        if TABLE_ROW.match(line):
            rows, header = [], False
            while i < len(lines) and TABLE_ROW.match(lines[i]):
                if TABLE_SEP.match(lines[i]):
                    header = header or len(rows) == 1
                else:
                    rows.append(table_cells(lines[i]))
                i += 1
            if rows:
                out.append(("table", (rows, header)))
            continue
        if RULE.match(line):
            out.append(("rule", None))
            i += 1
            continue
        m = HEADING.match(line)
        if m:
            out.append(("heading", m.group(2) or ""))
            i += 1
            continue
        m = ITEM.match(line)
        if m:
            parts = [m.group(3) or ""]
            i += 1
            while i < len(lines) and lines[i].strip() and not _starts_block(lines[i].expandtabs(4)):
                parts.append(lines[i].strip())
                i += 1
            out.append(("item", (len(m.group(1)), m.group(2), " ".join(parts).strip())))
            continue
        m = QUOTE.match(line)
        if m:
            parts = []
            while i < len(lines) and QUOTE.match(lines[i]):
                parts.append(QUOTE.match(lines[i]).group(1).strip())
                i += 1
            out.append(("quote", " ".join(p for p in parts if p)))
            continue
        parts = [line.strip()]
        i += 1
        while i < len(lines) and lines[i].strip() and not _starts_block(lines[i].expandtabs(4)):
            parts.append(lines[i].strip())
            i += 1
        out.append(("para", " ".join(parts)))
    return out


def render_block(kind, data, tw):
    """The lines (lists of cells) of one block in tw columns."""
    if kind == "heading":
        return wrap(inline(data, BOLD), tw)
    if kind == "para":
        return wrap(inline(data), tw)
    if kind == "rule":
        return [[("─", DIM)] * tw]
    if kind == "code":
        return [cut(cells_of(ln.expandtabs(4), DIM), tw) for ln in data] or [[]]
    if kind == "quote":
        prefix = [("│", DIM), (" ", DIM)]
        return [prefix + ln for ln in wrap(with_attr(inline(data), DIM), tw - 2)]
    if kind == "table":
        return render_table(*data, tw)
    if kind == "item":
        indent, marker, text = data
        attr = 0
        task = TASK.match(text)
        if task:
            marker = "☑" if task.group(1) in "xX" else "☐"
            text = task.group(2) or ""
            attr = DIM if marker == "☑" else 0
        elif marker in "-*+":
            marker = "•"
        indent = min(indent, max(0, tw - MIN_TEXT - text_width(marker) - 1))
        head = [(" ", 0)] * indent + cells_of(marker, 0) + [(" ", 0)]
        pad = [(" ", 0)] * width(head)
        lines = wrap(with_attr(inline(text), attr), tw - width(head))
        return [(head if k == 0 else pad) + ln for k, ln in enumerate(lines)]
    return [[]]


def render_table(rows, header, tw):
    """A table as aligned columns, two spaces apart; a column too wide for the window is cut, the widest first.
    The header row is bold and underlined by a dim line."""
    n = max(len(r) for r in rows)
    cells = [[inline(" ".join(c.split())) for c in r] + [[]] * (n - len(r)) for r in rows]
    widths = [max(width(r[k]) for r in cells) for k in range(n)]
    room = max(n, tw - 2 * (n - 1))
    while sum(widths) > room and max(widths) > 1:
        widths[widths.index(max(widths))] -= 1
    out = []
    for k, r in enumerate(cells):
        line = []
        for j, c in enumerate(r):
            c = cut(c, widths[j])
            if k == 0 and header:
                c = with_attr(c, BOLD)
            line += c + [(" ", 0)] * (widths[j] - width(c) + (2 if j < n - 1 else 0))
        out.append(clip(line, tw))
        if k == 0 and header:
            out.append([("─", DIM)] * min(tw, sum(widths) + 2 * (n - 1)))
    return out


# --- Layout ----------------------------------------------------------------------------

class Line:
    """One row of the body. `part` is the index of the part or item it belongs to (-1 for a
    blank separator); `ref` is set on the first row of a part only. `image` is (path, row,
    rows) on the rows a picture takes."""
    __slots__ = ("cells", "ref", "part", "image")

    def __init__(self, cells, ref=None, part=-1, image=None):
        self.cells, self.ref, self.part, self.image = cells, ref, part, image

    @property
    def text(self):
        return "".join(c[0] for c in self.cells)


def _items(view):
    key = "parts" if view.get("kind") == "document" else "items"
    got = view.get(key)
    return [p for p in got if isinstance(p, dict)] if isinstance(got, list) else []


def image_of(part):
    img = part.get("image")
    return img if isinstance(img, str) and img else None


def image_rows(path, text, tw, pictures):
    """The rows of a part with a picture: `pictures` empty rows for it, and its text below; with no
    pictures, its file's name with the text."""
    caption = " ".join(text.split())
    if pictures > 0:
        rows = [([], (path, i, pictures)) for i in range(pictures)]
        if caption:
            rows += [(ln, None) for ln in wrap(cells_of(caption, DIM), tw)]
        return rows
    name = " ".join(os.path.basename(path).split())
    label = caption if name and name in caption else (name + ("  " + caption if caption else ""))
    return [(ln, None) for ln in wrap(cells_of("▣ ", DIM) + cells_of(label), tw)]


def layout(view, width_, numbers=True, pictures=0):
    """The body of a view as a list of Line, for a window `width_` columns wide. pictures: the rows a
    part's picture takes (0: its file's name instead)."""
    tw = max(1, width_ - LEFT - RIGHT)
    items = _items(view)
    out = []
    if view.get("kind") == "list":
        for k, it in enumerate(items):
            text = cells_of(" ".join(str(it.get("text", "")).split()))
            detail = cells_of(" ".join(str(it.get("detail") or "").split()), DIM)
            if detail:
                dw = min(width(detail), max(0, tw // 2))
                detail = cut(detail, dw)
                row = cut(text, max(0, tw - dw - 2))
                row = row + [(" ", 0)] * (tw - width(row) - width(detail)) + detail
            else:
                row = cut(text, tw)
            out.append(Line(row, str(it.get("ref", "")), k))
        if not out:
            out.append(Line(cells_of("(nothing here)", DIM)))
        return out
    prev_last = None
    for k, part in enumerate(items):
        img = image_of(part)
        if img:
            if prev_last is not None:
                out.append(Line([]))
            prev_last = "image"
            for n, (cells, image) in enumerate(image_rows(img, str(part.get("text", "")), tw, pictures)):
                ref = str(part.get("ref", "")) if n == 0 and numbers else None
                out.append(Line(cells, ref, k, image))
            continue
        bl = blocks(str(part.get("text", "")))
        rows = []
        for n, (kind, data) in enumerate(bl):
            rows.extend(render_block(kind, data, tw))
        first = bl[0][0] if bl else None
        if prev_last is not None and not (prev_last == "item" and first == "item"):
            out.append(Line([]))
        prev_last = bl[-1][0] if bl else "para"
        for n, cells in enumerate(rows or [[]]):
            ref = str(part.get("ref", "")) if n == 0 and numbers else None
            out.append(Line(cells, ref, k))
    if not out:
        out.append(Line(cells_of("(empty)", DIM)))
    return out


def part_rows(lines, part):
    """First and last row of a part in a layout, or None."""
    rows = [n for n, ln in enumerate(lines) if ln.part == part]
    return (rows[0], rows[-1]) if rows else None


def body_height(height):
    return max(0, height - 5)


def fit_scroll(scroll, rows, body_h, selected_row=None):
    """Keeps the scroll inside the document and, in a list, the selected row on screen."""
    scroll = max(0, min(scroll, max(0, rows - body_h)))
    if selected_row is not None and body_h > 0:
        if selected_row < scroll:
            scroll = selected_row
        elif selected_row >= scroll + body_h:
            scroll = selected_row - body_h + 1
    return scroll


# --- A frame ---------------------------------------------------------------------------

def frame(view, width_, height, *, numbers=True, scroll=0, selected=0, marked=(), back=False,
          message=None, plain=False, pictures=0, framed=None):
    """The whole window as one string of exactly `height` lines. With plain=True there are no
    escape sequences at all. The rows of pictures are left empty (Screen draws them).
    framed (default: FRAMED, FALKEN_VIEW_STYLE=framed): the status beside the title, a dim rule under the
    title and above the footer, and the keys of the footer in bold; the body is where it always is."""
    framed = FRAMED if framed is None else framed
    width_, height = max(1, width_), max(1, height)
    view = view if isinstance(view, dict) else None
    is_list = bool(view) and view.get("kind") == "list"
    title = cells_of(" ".join(str(view.get("title", "")).split()), BOLD) if view else []
    rows = [[] for _ in range(height)]
    marked = set(marked)
    tiny = width_ < 30 or height < 8

    if tiny:
        body = [Line(cells_of(message, DIM))] if message else (layout(view, width_ + LEFT + RIGHT, numbers)
                                                               if view else [])
        rows[0] = clip(title, width_)
        room = height - 1
        sel = selected if is_list and not message else None
        scroll = fit_scroll(scroll, len(body), room, sel)
        for k, ln in enumerate(body[scroll:scroll + room]):
            cells = ln.cells
            if sel is not None and ln.part == selected:
                cells = with_attr(cells, REV)
            rows[1 + k] = clip(cells, width_)
        return _join(rows, plain)

    tw = width_ - LEFT - RIGHT
    body_h = body_height(height)
    status = " ".join(str(view.get("status") or "").split()) if view else ""
    head_status = framed and status and width(title) + 3 + text_width(status) <= tw
    if head_status:
        st = cells_of(status, DIM)
        rows[1] = pad_to_and([], LEFT, title)
        pad_to(rows[1], width_ - RIGHT - width(st))
        rows[1] += st
    else:
        rows[1] = pad_to_and(rows[1], LEFT, cut(title, tw))
    if framed:
        rule = [("─", DIM)] * max(0, width_ - 2)
        rows[2] = [(" ", 0)] + rule
        rows[height - 2] = [(" ", 0)] + rule
    lines = [] if message else (layout(view, width_, numbers, pictures) if view else [])
    if message:
        text = cut(cells_of(" ".join(message.split()), DIM), width_ - 2)
        r = body_h // 2
        row = []
        pad_to(row, max(0, (width_ - width(text)) // 2))
        rows[3 + r] = row + text
    else:
        sel_row = None
        if is_list and lines and lines[0].part >= 0:
            sel_row = max(0, min(selected, len(lines) - 1))
        scroll = fit_scroll(scroll, len(lines), body_h, sel_row)
        for k, ln in enumerate(lines[scroll:scroll + body_h]):
            row = []
            if ln.ref is not None and (numbers or is_list):
                mark = ln.part in marked
                ref = ln.ref[-GUTTER:]
                pad_to(row, GUTTER - text_width(ref))
                row.extend(cells_of(ref, DIM | (REV if mark else 0)))
            pad_to(row, GUTTER)
            row.append(("▌", BOLD) if ln.part in marked and ln.part >= 0 else (" ", 0))
            cells = ln.cells
            if sel_row is not None and scroll + k == sel_row:
                cells = with_attr(cells, REV)
                cells = cells + [(" ", REV)] * (tw - width(cells))
            rows[3 + k] = row + clip(cells, tw)
    # footer
    hints = ("← back · " if back else "") + ("Enter open" if is_list else "N numbers") + " · Esc close"
    if view is None:
        hints = ("← back · " if back else "") + "Esc close"
    if head_status:
        status = ""
    hw = text_width(hints)
    start = max(0, width_ - RIGHT - hw)
    foot = []
    if status and LEFT + text_width(status) + 2 <= start:
        foot = cells_of(status, DIM)
    row = []
    pad_to(row, LEFT)
    row.extend(foot)
    pad_to(row, start)
    row.extend(cut(hint_cells(hints) if framed else cells_of(hints, DIM), width_ - RIGHT - start))
    rows[height - 1] = row
    return _join(rows, plain)


def hint_cells(hints):
    """The footer's hints, 'Enter open · Esc close': each key in bold, what it does dim."""
    out = []
    for k, part in enumerate(hints.split(" · ")):
        if k:
            out += cells_of(" · ", DIM)
        key, _, what = part.partition(" ")
        out += cells_of(key, BOLD) + (cells_of(" " + what, DIM) if what else [])
    return out


def pad_to_and(row, col, cells):
    pad_to(row, col)
    return row + cells


def _join(rows, plain):
    end = "" if plain else "\x1b[K"
    return "\n".join(render_cells(r, plain) + end for r in rows)


# --- Input -----------------------------------------------------------------------------

CSI_KEYS = {"A": "up", "B": "down", "C": "right", "D": "left", "H": "home", "F": "end"}
TILDE_KEYS = {1: "home", 7: "home", 4: "end", 8: "end", 5: "pgup", 6: "pgdn"}


def parse_input(data, final=False):
    """Splits bytes read from the terminal into events: ("key", name) and
    ("mouse", button, x, y, pressed). Returns (events, rest); `rest` is an unfinished sequence.
    With final=True a lone ESC is the Escape key and whatever is unfinished is dropped."""
    ev, i, n = [], 0, len(data)
    while i < n:
        b = data[i]
        if b == 0x1B:
            if i + 1 >= n:
                if final:
                    ev.append(("key", "esc"))
                    i += 1
                    continue
                break
            c = data[i + 1]
            if c == 0x5B:  # CSI
                j = i + 2
                while j < n and 0x30 <= data[j] <= 0x3F:
                    j += 1
                k = j
                while k < n and 0x20 <= data[k] <= 0x2F:
                    k += 1
                if k >= n:
                    if final:
                        i = n
                    break
                params, fin = data[i + 2:j].decode("ascii", "replace"), chr(data[k])
                i = k + 1
                if params.startswith("<") and fin in "Mm":
                    try:
                        b_, x, y = (int(p) for p in params[1:].split(";"))
                        ev.append(("mouse", b_, x, y, fin == "M"))
                    except ValueError:
                        pass
                elif fin == "~":
                    try:
                        name = TILDE_KEYS.get(int(params.split(";")[0]))
                    except ValueError:
                        name = None
                    if name:
                        ev.append(("key", name))
                elif fin in CSI_KEYS:
                    ev.append(("key", CSI_KEYS[fin]))
            elif c == 0x4F:  # SS3
                if i + 2 >= n:
                    if final:
                        i = n
                    break
                name = CSI_KEYS.get(chr(data[i + 2]))
                if name:
                    ev.append(("key", name))
                i += 3
            else:  # Alt + something: the Escape key, then the something
                ev.append(("key", "esc"))
                i += 1
        elif b in (0x0D, 0x0A):
            ev.append(("key", "enter"))
            i += 1
        elif b in (0x7F, 0x08):
            ev.append(("key", "backspace"))
            i += 1
        elif b == 0x03:
            ev.append(("key", "esc"))
            i += 1
        elif 0x20 <= b < 0x7F:
            ev.append(("key", chr(b)))
            i += 1
        elif b >= 0xC0:
            size = 2 if b < 0xE0 else 3 if b < 0xF0 else 4
            if i + size > n and not final:
                break
            i += size
        else:
            i += 1
    return ev, data[i:]


# --- Getting the view ------------------------------------------------------------------

class Source:
    """The application's side: one MCP client for the whole life, created again when a
    request fails."""

    def __init__(self, manifest):
        self.manifest = manifest
        self.client = None
        self.tools = None

    def _drop(self):
        if self.client is not None:
            try:
                self.client.close()
            except Exception:
                pass
        self.client, self.tools = None, None

    def close(self):
        self._drop()

    def fetch(self, req):
        """(view, message): the view document, or what to say instead."""
        call, args = req.get("call"), req.get("args")
        if not isinstance(call, str):
            return None, CANNOT
        if not isinstance(args, dict):
            args = {}
        try:
            if self.client is None:
                # (the application is told these calls are the window's: they are not the agent's requests)
                self.client = host.connect(self.manifest, {"FALKEN_CALLER": "view"})
            if self.tools is None:
                self.tools = {t.get("name"): t for t in self.client.list_tools()}
            meta = (self.tools.get(call) or {}).get("_meta") or {}
            if meta.get(META_RISK) != "read" or not meta.get(META_VIEW):
                return None, CANNOT
            body = host._structured(self.client.call_tool(call, args))
        except (OSError, mcp.RPCError):
            self._drop()
            return None, NO_ANSWER
        if not isinstance(body, dict):
            return None, CANNOT
        if not body.get("ok"):
            return None, str(body.get("say") or body.get("hint") or body.get("code") or CANNOT)
        view = body.get("view")
        if not isinstance(view, dict) or view.get("kind") not in ("document", "list"):
            return None, CANNOT
        return view, None


def request_key(req):
    return json.dumps({"call": req.get("call"), "args": req.get("args") or {}}, sort_keys=True,
                      ensure_ascii=False)


# --- The state of a window -------------------------------------------------------------

class Viewer:
    """What is on show and what the keys do. No terminal in here."""

    def __init__(self, app_name):
        self.app = app_name
        self.size = (80, 24)
        self.req = None        # {"call", "args"} on show
        self.key = None
        self.back = []         # requests to go back to
        self.numbers = True
        self.refetch = False   # call the capability now, do not wait for the next poll
        self.dirty = True
        self.sixel = False     # the terminal shows pictures
        self._reset(None)

    def _reset(self, req):
        self.req = req
        self.key = request_key(req) if req else None
        self.view = None
        self.message = None
        self.scroll = 0
        self.selected = 0
        self.marks = {}
        self._lines_key = None
        self._lines = []

    # --- requests ---
    def note_request(self, req):
        """The request just read from the file. A different one than ours was written from
        outside: show it and forget the way back."""
        if request_key(req) != self.key:
            self.back = []
            self._reset({"call": req.get("call"), "args": req.get("args") or {}})
            self.dirty = True

    def _go(self, req):
        host.write_view_request(self.app, req)
        self._reset(req)
        self.refetch = True
        self.dirty = True

    # --- what comes back ---
    def resize(self, w, h):
        if (w, h) != self.size:
            self.size = (w, h)
            self._lines_key = None
            self.dirty = True

    def lines(self):
        pictures = self.picture_rows()
        key = (id(self.view), self.size[0], self.numbers, pictures)
        if self._lines_key != key:
            self._lines = layout(self.view, self.size[0], self.numbers, pictures) if self.view else []
            self._lines_key = key
        return self._lines

    def picture_rows(self):
        """Rows a picture takes: the whole window for one, half of it each for several; 0 when the
        terminal shows no pictures."""
        w, h = self.size
        if not self.sixel or not self.view or self.view.get("kind") != "document" or w < 30 or h < 8:
            return 0
        n = sum(1 for p in _items(self.view) if image_of(p))
        if not n:
            return 0
        bh = body_height(h)
        return max(3, bh - 2) if n == 1 or self.view.get("paged") else max(3, (bh - 3) // 2)

    def placements(self):
        """The pictures on the screen now: [(screen row from 0, path, first row of the picture, rows
        shown, rows it takes)]."""
        if self.message or not self.picture_rows():
            return []
        bh = body_height(self.size[1])
        out = {}
        for k, ln in enumerate(self.lines()[self.scroll:self.scroll + bh]):
            if ln.image:
                path, i, total = ln.image
                got = out.setdefault((ln.part, path), [3 + k, i, 0, total])
                got[2] += 1
        return [(row, path, first, count, total) for (_, path), (row, first, count, total) in out.items()]

    def body_h(self):
        return max(1, body_height(self.size[1]))

    def set_result(self, view, message, now):
        if message is not None:
            if message != self.message:
                self.message, self.dirty = message, True
            return
        if self.message is not None:
            self.message, self.dirty = None, True
        if view == self.view:
            return
        old, self.view = self.view, view
        items = _items(view)
        self.selected = max(0, min(self.selected, len(items) - 1))
        if old is not None and old.get("kind") == view.get("kind"):
            known = {(p.get("text"), p.get("detail")) for p in _items(old)}
            changed = [k for k, p in enumerate(items) if (p.get("text"), p.get("detail")) not in known]
            if changed:
                for k in changed:
                    self.marks[k] = now + MARK_SECONDS
                rows = part_rows(self.lines(), changed[0])
                if rows:
                    top, bottom = rows
                    h = self.body_h()
                    if top < self.scroll or bottom - top >= h:
                        self.scroll = top
                    elif bottom >= self.scroll + h:
                        self.scroll = bottom - h + 1
        self._clamp()
        self.dirty = True

    def _clamp(self):
        sel = self.selected if self.view and self.view.get("kind") == "list" else None
        self.scroll = fit_scroll(self.scroll, len(self.lines()), self.body_h(), sel)

    def expire(self, now):
        gone = [k for k, t in self.marks.items() if t <= now]
        for k in gone:
            del self.marks[k]
            self.dirty = True

    def next_expiry(self):
        return min(self.marks.values()) if self.marks else None

    # --- keys ---
    def handle(self, event):
        """Returns "quit" when the window should close."""
        if event[0] == "mouse":
            return self._mouse(*event[1:])
        name = event[1]
        is_list = bool(self.view) and self.view.get("kind") == "list"
        if name in ("esc", "q"):
            return "quit"
        if self.view and self.view.get("paged") and not is_list:
            # a paged document (slides): a key turns to the next or previous part; left goes back when there is a
            # back to go to, else it turns too
            turn = {"pgdn": 1, " ": 1, "right": 1, "l": 1, "pgup": -1, "h": -1,
                    "left": None if self.back else -1}.get(name)
            if turn is not None:
                self._turn(turn)
                return None
        if name in ("backspace", "left", "b"):
            if self.back:
                self._go(self.back.pop())
            return None
        if is_list and name in ("enter", "right"):
            self._choose(self.selected)
            return None
        if name in ("n", "N") and self.view and not is_list:
            self.numbers = not self.numbers
            self.dirty = True
            return None
        page = max(1, self.body_h() - 1)
        step = {"up": -1, "k": -1, "down": 1, "j": 1, "pgup": -page, "pgdn": page, " ": page}.get(name)
        if step is not None:
            self._move(step)
        elif name in ("home", "g"):
            self._move(-10 ** 9)
        elif name in ("end", "G"):
            self._move(10 ** 9)
        return None

    def _turn(self, step):
        """A paged document (the slides of a presentation): to the start of the next or the previous part."""
        starts = []
        for k, ln in enumerate(self.lines()):
            if ln.part >= 0 and (not starts or starts[-1][1] != ln.part):
                starts.append((k, ln.part))
        if not starts:
            return
        now = max((i for i, (row, _) in enumerate(starts) if row <= self.scroll), default=0)
        target = starts[max(0, min(len(starts) - 1, now + step))][0]
        if target != self.scroll:
            self.scroll = target
            self._clamp()
            self.dirty = True

    def _move(self, step):
        if not self.view:
            return
        if self.view.get("kind") == "list":
            last = len(_items(self.view)) - 1
            self.selected = max(0, min(self.selected + step, max(0, last)))
        else:
            self.scroll += step
        self._clamp()
        self.dirty = True

    def _choose(self, k):
        items = _items(self.view)
        if not 0 <= k < len(items):
            return
        choose = items[k].get("choose")
        if not isinstance(choose, dict) or not isinstance(choose.get("call"), str):
            return
        args = choose.get("args")
        self.back.append(self.req)
        self._go({"call": choose["call"], "args": args if isinstance(args, dict) else {}})

    def _mouse(self, button, x, y, pressed):
        if button & 32:  # motion
            return None
        base = button & 0x43
        if base in (64, 65):
            self._move((-1 if base == 64 else 1) * (1 if self.view and self.view.get("kind") == "list"
                                                    else 3))
        elif base == 0 and pressed and self.view and self.view.get("kind") == "list":
            row = self.scroll + (y - 4)
            if 4 <= y < 4 + self.body_h() and 0 <= row < len(_items(self.view)):
                self.selected = row
                self.dirty = True
                self._choose(row)
        return None

    def render(self):
        self._clamp()
        w, h = self.size
        return frame(self.view, w, h, numbers=self.numbers, scroll=self.scroll, selected=self.selected,
                     marked=self.marks.keys(), back=bool(self.back), message=self.message,
                     pictures=self.picture_rows())


# --- The terminal ----------------------------------------------------------------------

class Quit(Exception):
    pass


def terminal_size(fd=1):
    for f in (fd, 0, 2):
        try:
            rows, cols = struct.unpack("HHHH", fcntl.ioctl(f, termios.TIOCGWINSZ, b"\0" * 8))[:2]
            if rows and cols:
                return cols, rows
        except OSError:
            continue
    return 80, 24


def cell_pixels(fd=1):
    """(width, height) of a character cell in pixels, if the terminal says it; else None."""
    try:
        rows, cols, xp, yp = struct.unpack("HHHH", fcntl.ioctl(fd, termios.TIOCGWINSZ, b"\0" * 8))
    except OSError:
        return None
    if rows and cols and xp and yp:
        return max(1, xp // cols), max(1, yp // rows)
    return None


DA1 = re.compile(rb"\x1b\[\?([\d;]*)c")
CELL = re.compile(rb"\x1b\[6;(\d+);(\d+)t")
REGISTERS = re.compile(rb"\x1b\[\?1;(\d+)(?:;(\d+))?S")   # XTSMGRAPHICS: CSI ? 1 ; status ; colours S


def read_probe(data):
    """(sixel?, cell size or None, the rest) of what a terminal answered to CSI 16 t and CSI c."""
    m = DA1.search(data)
    sixel = bool(m) and "4" in m.group(1).decode("ascii").split(";")
    c = CELL.search(data)
    cell = (int(c.group(2)), int(c.group(1))) if c and int(c.group(1)) and int(c.group(2)) else None
    rest = REGISTERS.sub(b"", CELL.sub(b"", DA1.sub(b"", data)))
    return sixel, cell, rest


def read_registers(data):
    """The colour registers a terminal said it has (XTSMGRAPHICS, `CSI ? 1 ; 0 ; N S`), or None."""
    m = REGISTERS.search(data)
    if not m or m.group(1) != b"0" or not m.group(2) or int(m.group(2)) < 2:
        return None
    return int(m.group(2))


def wants_pictures():
    """True or False when FALKEN_SIXEL says it, None to ask the terminal."""
    v = (os.environ.get("FALKEN_SIXEL") or "").strip().lower()
    if v in ("1", "yes", "on", "true"):
        return True
    if v in ("0", "no", "off", "false"):
        return False
    return None


def write_all(fd, text):
    data = text.encode("utf-8")
    while data:
        try:
            n = os.write(fd, data)
        except InterruptedError:
            continue
        data = data[n:]


class Screen:
    """The interactive window: alternate screen, hidden cursor, mouse, raw-ish input."""

    ENTER = "\x1b[?1049h\x1b[?25l\x1b[?1000h\x1b[?1006h"
    LEAVE = "\x1b[?1000l\x1b[?1006l\x1b[?25h\x1b[?1049l"

    def __init__(self, app_name, source):
        self.app, self.source = app_name, source
        self.viewer = Viewer(app_name)
        self.saved = None
        self.wake_r = self.wake_w = None
        self.cell = (10, 20)   # pixels of a character cell
        self.colors = picture.COLORS   # colour registers a picture may use
        self.pending = b""     # keys read while asking the terminal
        self.pixels = {}       # (path, size, time, box) -> (w, h, rgb) or None
        self.sixels = {}       # (that, top, rows) -> the sixel text

    def _probe(self):
        """Whether the terminal shows pictures, and the size of its cells: asked once, at the start."""
        said = wants_pictures()
        cell = cell_pixels()
        sixel = said
        if said is not False and picture.ffmpeg():
            # (the cell's size, the colour registers, then CSI c, which every terminal answers last)
            write_all(1, "\x1b[16t\x1b[?1;1;0S\x1b[c")
            data, deadline = b"", time.monotonic() + 0.5
            while time.monotonic() < deadline and not DA1.search(data):
                ready, _, _ = select.select([0], [], [], max(0.0, deadline - time.monotonic()))
                if not ready:
                    break
                chunk = os.read(0, 4096)
                if not chunk:
                    break
                data += chunk
            registers = read_registers(data)
            asked, told, self.pending = read_probe(data)
            if registers:
                self.colors = min(picture.COLORS, registers)
            sixel = asked if said is None else said
            cell = cell or told
        self.viewer.sixel = bool(sixel) and bool(picture.ffmpeg())
        self.cell = cell or self.cell

    def _picture(self, path, box_w, box_h):
        try:
            st = os.stat(path)
        except (OSError, ValueError, TypeError):
            return None, None
        key = (path, st.st_size, st.st_mtime_ns, box_w, box_h)
        if key not in self.pixels:
            if len(self.pixels) > 32:
                self.pixels.clear()
                self.sixels.clear()
            self.pixels[key] = picture.load(path, box_w, box_h, colors=self.colors)
        return key, self.pixels[key]

    def _draw_pictures(self):
        """Draws the pictures over the empty rows the text left for them: only the rows on the screen
        (a band of six pixel rows never reaches the row below)."""
        cw, ch = cell_pixels() or self.cell
        w = self.viewer.size[0]
        tw = max(1, w - LEFT - RIGHT)
        out = []
        for row, path, first, count, total in self.viewer.placements():
            key, px = self._picture(path, tw * cw, total * ch)
            if px is None:
                if first == 0:
                    name = cut(cells_of(os.path.basename(str(path)), DIM), tw)
                    out.append(f"\x1b[{row + 1};{LEFT + 1}H" + render_cells(cells_of("▣ ", DIM) + name, False))
                continue
            pw, ph, idx, palette = px
            top = first * ch
            rows = min(count * ch, ph - top)
            rows -= rows % 6
            if rows <= 0:
                continue
            skey = (key, top, rows)
            if skey not in self.sixels:
                self.sixels[skey] = picture.sixel(*picture.crop(pw, ph, idx, top, rows), palette)
            out.append(f"\x1b[{row + 1};{LEFT + 1}H" + self.sixels[skey])
        if out:
            write_all(1, "".join(out))

    def _signals(self):
        def stop(signum, frame_):
            raise Quit()

        def winch(signum, frame_):
            try:
                os.write(self.wake_w, b"w")
            except OSError:
                pass

        self.wake_r, self.wake_w = os.pipe()
        os.set_blocking(self.wake_r, False)
        os.set_blocking(self.wake_w, False)
        for s in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
            signal.signal(s, stop)
        signal.signal(signal.SIGWINCH, winch)

    def run(self):
        try:
            self._signals()
            self.saved = termios.tcgetattr(0)
            tty.setcbreak(0)
            write_all(1, self.ENTER)
            self._probe()
            return self._loop()
        except Quit:
            return 0
        finally:
            try:
                signal.signal(signal.SIGTERM, signal.SIG_IGN)
                signal.signal(signal.SIGHUP, signal.SIG_IGN)
                signal.signal(signal.SIGINT, signal.SIG_IGN)
            except ValueError:
                pass
            try:
                write_all(1, self.LEAVE)
            except OSError:
                pass
            if self.saved is not None:
                try:
                    termios.tcsetattr(0, termios.TCSAFLUSH, self.saved)
                except termios.error:
                    pass

    def _draw(self, last):
        text = self.viewer.render()
        if text != last:
            write_all(1, "\x1b[H" + text.replace("\n", "\r\n"))
            if self.viewer.sixel:
                self._draw_pictures()
        self.viewer.dirty = False
        return text

    def _loop(self):
        v, buf, last, next_poll = self.viewer, self.pending, None, 0.0
        while True:
            now = time.monotonic()
            v.resize(*terminal_size())
            if now >= next_poll or v.refetch:
                req = host.read_view_request(self.app)
                if req is None or req.get("close"):
                    return 0
                v.note_request(req)
                v.refetch = False
                view, message = self.source.fetch(v.req)
                v.set_result(view, message, time.monotonic())
                next_poll = time.monotonic() + POLL
            v.expire(time.monotonic())
            if v.dirty:
                last = self._draw(last)
            timeout = max(0.0, next_poll - time.monotonic())
            exp = v.next_expiry()
            if exp is not None:
                timeout = min(timeout, max(0.0, exp - time.monotonic()))
            ready, _, _ = select.select([0, self.wake_r], [], [], timeout)
            v.resize(*terminal_size())  # a key may have come right after the resize
            if self.wake_r in ready:
                try:
                    os.read(self.wake_r, 4096)
                except OSError:
                    pass
                v.dirty = True
                last = None
            if 0 in ready:
                data = os.read(0, 4096)
                if not data:
                    return 0
                buf += data
                events, buf = parse_input(buf)
                if buf:
                    more, _, _ = select.select([0], [], [], ESC_WAIT)
                    if more:
                        chunk = os.read(0, 4096)
                        if not chunk:
                            return 0
                        buf += chunk
                        extra, buf = parse_input(buf)
                        events += extra
                    if buf:
                        extra, buf = parse_input(buf, final=True)
                        events += extra
                for event in events:
                    if v.handle(event) == "quit":
                        host.write_view_request(self.app, {"close": True})
                        return 0
                    if v.refetch:
                        break


# --- Entry points ----------------------------------------------------------------------

def owner_gone():
    """True when FALKEN_VIEW_OWNER names a process (a pid) that no longer exists. A headless view is started
    apart, nobody's child, so nothing else ends it when whoever wanted it (a test, a script) is gone."""
    try:
        pid = int(os.environ.get("FALKEN_VIEW_OWNER", ""))
    except ValueError:
        return False
    if pid <= 1:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except OSError:
        return False
    try:  # a zombie is gone too, only not yet reaped
        with open(f"/proc/{pid}/stat", encoding="utf-8") as fh:
            return fh.read().rsplit(")", 1)[1].split()[0] == "Z"
    except (OSError, IndexError):
        return False


def run_headless(app_name, source):
    """No terminal: hold the lock and keep calling the capability until the request goes, or
    until the process named in FALKEN_VIEW_OWNER does (a headless view never outlives its caller)."""
    def stop(signum, frame_):
        raise Quit()
    for s in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        signal.signal(s, stop)
    try:
        while True:
            req = host.read_view_request(app_name)
            if req is None or req.get("close") or owner_gone():
                return 0
            source.fetch(req)
            time.sleep(POLL)
    except Quit:
        return 0


def run_once(app_name, source, w, h, plain):
    req = host.read_view_request(app_name)
    if req is None or req.get("close"):
        sys.stdout.write(frame(None, w, h, message="Nothing to show.", plain=plain) + "\n")
        return 1
    view, message = source.fetch(req)
    sys.stdout.write(frame(view, w, h, message=message, plain=plain) + "\n")
    sys.stdout.flush()
    return 0


def main(argv=None):
    """The window, and when it crashes, its traceback in the state folder's views.err as well
    (host.error_file): inside its terminal the traceback is gone with the window."""
    try:
        return _main(argv)
    except Exception:
        try:
            fd = host.error_file("views")
            if fd is not None:
                import traceback
                with os.fdopen(fd, "a", encoding="utf-8", errors="replace") as fh:
                    fh.write(time.strftime("%Y-%m-%dT%H:%M:%S ") + "falken.view crashed\n" + traceback.format_exc())
        except OSError:
            pass  # a full disk must not hide the crash it is about
        raise


def _main(argv=None):
    ap = argparse.ArgumentParser(prog="falken.view", description="The host's window for views.")
    ap.add_argument("app")
    ap.add_argument("--headless", action="store_true", help="no terminal: hold the lock and poll")
    ap.add_argument("--once", action="store_true", help="print one frame and exit")
    ap.add_argument("--plain", action="store_true", help="with --once: no escape sequences")
    ap.add_argument("--width", type=int, default=80)
    ap.add_argument("--height", type=int, default=24)
    args = ap.parse_args(argv)

    lock_fd = None  # kept open for the whole life: the lock goes with it
    if not args.once:
        try:
            lock_fd = os.open(host.view_lock_path(args.app), os.O_RDWR | os.O_CREAT, 0o600)
        except OSError as e:
            print(f"falken.view: {e}", file=sys.stderr)
            return 2
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return 0  # another window is alive
    manifest = host.load_manifests().get(args.app)
    if manifest is None:
        print(f"falken.view: unknown application: {args.app}", file=sys.stderr)
        return 2
    source = Source(manifest)
    try:
        if args.once:
            return run_once(args.app, source, args.width, args.height, args.plain)
        if args.headless:
            return run_headless(args.app, source)
        if not (os.isatty(0) and os.isatty(1)):
            print("falken.view: needs a terminal (use --headless or --once)", file=sys.stderr)
            return 1
        return Screen(args.app, source).run()
    finally:
        source.close()
        if lock_fd is not None:
            os.close(lock_fd)


if __name__ == "__main__":
    sys.exit(main())
