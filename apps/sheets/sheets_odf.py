"""The files of the Falken sheets: a workbook in memory, written as OpenDocument (.ods) with the
standard library, and read back from .ods, .xlsx and .csv.

Writing needs no XML library: the XML is written from templates, with escaping. Reading uses
xml.etree (Python's pyexpat), with the limits of OFFICE-PLAN 4: a zip of at most 100 MB unpacked,
2,000 members, 100:1, no member path that climbs out; any XML with a DOCTYPE or an ENTITY is refused.

A file is the office's own when its meta.xml says "Falken Office 1" and carries the mark of its
content.xml: one that another program wrote or changed since is read, never changed in place.
Macros are never run (nothing here runs anything): a file that has them is said to have them, and a
copy drops them. Formulas the office does not compute (WEBSERVICE, links to other files, other
sheets) are never computed: a copy keeps the value the file had saved, without the formula.
"""
import csv
import datetime
import hashlib
import io
import json
import os
import re
import stat
import unicodedata
import zipfile

import sheets_formula as F

GENERATOR = "Falken Office 1"
MIME = "application/vnd.oasis.opendocument.spreadsheet"
MAX_UNPACKED = 100 * 1024 * 1024
MAX_MEMBERS = 2000
MAX_RATIO = 100
MAX_FILE = 50 * 1024 * 1024
MAX_CELLS = 50000           # cells read from a file; the rest is left out and said
MAX_ROWS_READ = 20000
MAX_COLS_READ = 200
CURRENCIES = {"€": "EUR", "$": "USD", "£": "GBP"}
SYMBOLS = {v: k for k, v in CURRENCIES.items()}

NS = {
    "office": "urn:oasis:names:tc:opendocument:xmlns:office:1.0",
    "style": "urn:oasis:names:tc:opendocument:xmlns:style:1.0",
    "text": "urn:oasis:names:tc:opendocument:xmlns:text:1.0",
    "table": "urn:oasis:names:tc:opendocument:xmlns:table:1.0",
    "draw": "urn:oasis:names:tc:opendocument:xmlns:drawing:1.0",
    "fo": "urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0",
    "xlink": "http://www.w3.org/1999/xlink",
    "dc": "http://purl.org/dc/elements/1.1/",
    "meta": "urn:oasis:names:tc:opendocument:xmlns:meta:1.0",
    "number": "urn:oasis:names:tc:opendocument:xmlns:datastyle:1.0",
    "svg": "urn:oasis:names:tc:opendocument:xmlns:svg-compatible:1.0",
    "chart": "urn:oasis:names:tc:opendocument:xmlns:chart:1.0",
    "of": "urn:oasis:names:tc:opendocument:xmlns:of:1.2",
    "manifest": "urn:oasis:names:tc:opendocument:xmlns:manifest:1.0",
}
XMLNS = " ".join(f'xmlns:{k}="{v}"' for k, v in NS.items() if k != "manifest")


def q(prefix, name):
    return "{%s}%s" % (NS[prefix], name)


class Unreadable(Exception):
    """A file the office will not read: the message says why, for the person."""


# --- The workbook ------------------------------------------------------------------------

class Cell:
    """kind: text, number, money, date (value 'YYYY-MM-DD'), or error. A formula cell holds the formula
    and, after computing, its value."""
    __slots__ = ("kind", "value", "currency", "formula", "bold")

    def __init__(self, kind="text", value="", currency=None, formula=None, bold=False):
        self.kind, self.value, self.currency, self.formula, self.bold = kind, value, currency, formula, bold

    @property
    def number(self):
        return self.value if self.kind in ("number", "money") else None

    def empty(self):
        return not self.formula and (self.value is None or self.value == "")

    def copy(self):
        return Cell(self.kind, self.value, self.currency, self.formula, self.bold)


class Sheet:
    def __init__(self, name, header=True):
        self.name = name
        self.cells = {}      # (row, col) -> Cell
        self.header = header  # row 1 holds the columns' names (bold)
        self.charts = []     # {"kind", "labels", "values", "group", "title", "summary"}
        self.foreign_charts = []  # kinds of charts read from a file the office did not write
        self.summary_of = None   # a tab the office writes for a chart (sums by month): the tab it sums

    def get(self, row, col):
        return self.cells.get((row, col))

    def put(self, row, col, cell):
        if cell is None or cell.empty():
            self.cells.pop((row, col), None)
        else:
            self.cells[(row, col)] = cell

    def size(self):
        rows = max((r for r, _ in self.cells), default=0)
        cols = max((c for _, c in self.cells), default=0)
        return rows, cols

    def text(self, row, col):
        c = self.get(row, col)
        return shown(c) if c else ""


class Workbook:
    def __init__(self):
        self.sheets = []
        self.own = True
        self.macros = False
        self.notes = []          # what reading it left out, for the person (hidden rows, macros, formulas)
        self.created = None

    def sheet(self, which=None):
        """A tab by its name (any case) or number from 1; the first one without it."""
        if which in (None, ""):
            return self.sheets[0] if self.sheets else None
        s = str(which).strip()
        if s.isdigit() and 1 <= int(s) <= len(self.sheets):
            return self.sheets[int(s) - 1]
        for sh in self.sheets:
            if fold(sh.name) == fold(s):
                return sh
        return None


def fold(text):
    return "".join(c for c in unicodedata.normalize("NFKD", str(text).casefold()) if not unicodedata.combining(c))


def clean(text):
    """Text for the model or the view: no control or invisible characters (a tab or a line end is a space)."""
    return "".join(" " if c in "\t\n\r" else c for c in str(text)
                   if c in "\t\n\r" or unicodedata.category(c) not in ("Cc", "Cf", "Co", "Cs"))


# --- Values: what a person writes, and how it is shown ----------------------------------

MONTHS = {
    "january": 1, "february": 2, "march": 3, "april": 4, "may": 5, "june": 6, "july": 7, "august": 8,
    "september": 9, "october": 10, "november": 11, "december": 12,
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "jun": 6, "jul": 7, "aug": 8, "sep": 9, "sept": 9, "oct": 10,
    "nov": 11, "dec": 12,
    "enero": 1, "febrero": 2, "marzo": 3, "abril": 4, "mayo": 5, "junio": 6, "julio": 7, "agosto": 8,
    "septiembre": 9, "setiembre": 9, "octubre": 10, "noviembre": 11, "diciembre": 12,
    "ene": 1, "abr": 4, "ago": 8, "dic": 12,
}


def today():
    t = os.environ.get("SHEETS_TODAY")
    if t:
        try:
            return datetime.date.fromisoformat(t)
        except ValueError:
            pass
    return datetime.date.today()


def make_date(y, m, d):
    try:
        return datetime.date(y, m, d).isoformat()
    except ValueError:
        return None


def parse_date(text, day_first=True):
    """'2026-03-12', '12/03/2026', '12/3', '12 March', 'March 12, 2026', '12 de marzo de 2026' -> ISO."""
    s = fold(text).strip().rstrip(".")
    m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})(?:[t ][\d:.]+)?", s)
    if m:
        return make_date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    m = re.fullmatch(r"(\d{1,2})[/.-](\d{1,2})(?:[/.-](\d{2}|\d{4}))?", s)
    if m:
        a, b = int(m.group(1)), int(m.group(2))
        y = int(m.group(3)) if m.group(3) else today().year
        if y < 100:
            y += 2000
        if not m.group(3) and "." in s and b > 12:
            return None  # '3.75' is a number
        d, mo = (a, b) if day_first else (b, a)
        if mo > 12 and d <= 12:
            d, mo = mo, d
        return make_date(y, mo, d)
    m = re.fullmatch(r"(\d{1,2})(?:st|nd|rd|th)?(?: de)? ([a-z]+)\.?(?:,? (?:de )?(\d{4}))?", s)
    if m and m.group(2) in MONTHS:
        return make_date(int(m.group(3) or today().year), MONTHS[m.group(2)], int(m.group(1)))
    m = re.fullmatch(r"([a-z]+)\.? (\d{1,2})(?:st|nd|rd|th)?(?:,? (\d{4}))?", s)
    if m and m.group(1) in MONTHS:
        return make_date(int(m.group(3) or today().year), MONTHS[m.group(1)], int(m.group(2)))
    return None


NUMBER = re.compile(r"[-+]?(?:\d{1,3}(?:[.,\s  ]\d{3})+|\d+)(?:[.,]\d+)?|[-+]?[.,]\d+")


def parse_number(text, decimal_comma=None):
    """'60', '12.50', '1.234,56', '1,234.56', '-3,5' -> float; None if it is not a number.
    decimal_comma: True (a CSV that uses it), False, or None (guess from the text)."""
    s = str(text).strip().replace(" ", " ").replace(" ", " ")
    if not NUMBER.fullmatch(s):
        return None
    s = s.replace(" ", "")
    if "," in s and "." in s:
        dec = "," if s.rfind(",") > s.rfind(".") else "."
    elif "," in s:
        single = s.count(",") == 1 and len(s.split(",")[-1]) != 3
        dec = "," if decimal_comma or (decimal_comma is None and single) else ""
    elif "." in s:
        grouped = re.fullmatch(r"[-+]?\d{1,3}(\.\d{3})+", s) is not None
        dec = "" if (s.count(".") > 1 or (decimal_comma and grouped)) else "."
    else:
        dec = ""
    if dec == ",":
        s = s.replace(".", "").replace(",", ".")
    elif dec == ".":
        s = s.replace(",", "")
    else:
        s = s.replace(",", "").replace(".", "")
    try:
        return float(s)
    except ValueError:
        return None


MONEY = re.compile(r"^\s*(?P<pre>[€$£])?\s*(?P<num>[-+]?[\d.,\s ]*\d)\s*(?P<post>[€$£]|eur(?:os?)?|usd|dollars?|"
                   r"d[oó]lares|gbp|pounds?|libras?)?\s*$", re.I)
WORD_CURRENCY = {"eur": "EUR", "euro": "EUR", "euros": "EUR", "usd": "USD", "dollar": "USD", "dollars": "USD",
                 "dolares": "USD", "dólares": "USD", "gbp": "GBP", "pound": "GBP", "pounds": "GBP",
                 "libra": "GBP", "libras": "GBP"}


def parse_value(text, like=None, decimal_comma=None, day_first=True):
    """What a person (or a CSV) wrote, as a Cell. `like`: a cell of the same column, whose kind a plain
    number or a date follows (a number in a money column is money)."""
    if isinstance(text, bool):
        text = "TRUE" if text else "FALSE"
    if isinstance(text, (int, float)):
        cell = Cell("number", float(text))
    else:
        s = str(text).strip()
        if s == "":
            return None
        if s.startswith("="):
            return Cell("text", "", formula=F.normal(s))  # (FormulaError goes up: the caller says why)
        m = MONEY.match(s)
        cur = None
        if m and (m.group("pre") or m.group("post")):
            num = parse_number(m.group("num"), decimal_comma)
            sym = m.group("pre") or m.group("post")
            cur = CURRENCIES.get(sym) or WORD_CURRENCY.get(sym.lower())
            if num is not None and cur:
                return Cell("money", num, cur)
        num = parse_number(s, decimal_comma)
        if num is not None and not (like and like.kind == "date" and parse_date(s, day_first)):
            cell = Cell("number", num)
        else:
            d = parse_date(s, day_first) if re.search(r"\d", s) else None
            if d:
                return Cell("date", d)
            return Cell("text", s)
    if like is not None and like.kind == "money" and cell.kind == "number":
        return Cell("money", cell.value, like.currency)
    return cell


def show_number(v):
    if isinstance(v, F.Err):
        return str(v)
    if v == int(v) and abs(v) < 1e15:
        return str(int(v))
    return ("%.10f" % v).rstrip("0").rstrip(".")


def show_money(v, cur):
    sym = SYMBOLS.get(cur)
    body = f"{abs(v):,.2f}"
    sign = "-" if v < 0 else ""
    if cur == "EUR":
        return f"{sign}{body} €"
    if sym:
        return f"{sign}{sym}{body}"
    return f"{sign}{body} {cur}"


def shown(cell):
    """A cell as the person reads it (no control characters)."""
    if cell is None:
        return ""
    v = cell.value
    if isinstance(v, F.Err):
        return str(v)
    if cell.kind == "money" and isinstance(v, float):
        return show_money(v, cell.currency)
    if cell.kind == "number" and isinstance(v, float):
        return show_number(v)
    return clean(v if v is not None else "")


# --- Computing a sheet --------------------------------------------------------------------

def recompute(sheet):
    """Computes every formula of the sheet; returns the cells that are errors {ref: error}."""
    done = F.Computer(sheet.cells).run()
    errors = {}
    for key, v in done.items():
        cell = sheet.cells[key]
        if isinstance(v, F.Err):
            cell.kind, cell.value = "error", v
            errors[F.ref_name(*key)] = str(v)
        elif isinstance(v, float):
            cur = result_currency(sheet, cell.formula)
            cell.kind, cell.value, cell.currency = ("money", v, cur) if cur else ("number", v, None)
        else:
            cell.kind, cell.value, cell.currency = "text", str(v), None
    return errors


def result_currency(sheet, formula):
    """A formula over money of one currency only gives money of it (a total of euros is in euros)."""
    try:
        tree = F.parse(formula)
    except F.FormulaError:
        return None
    seen = set()
    for node in F.refs_in(tree):
        if node[0] == "ref":
            keys = [(node[1], node[2])]
        else:
            a, b = node[1], node[2]
            keys = [k for k in sheet.cells if a[1] <= k[0] <= b[1] and a[2] <= k[1] <= b[2]]
        for k in keys:
            c = sheet.cells.get(k)
            if c is None:
                continue
            if c.kind == "money":
                seen.add(c.currency)
            elif c.kind == "number" and not c.formula:
                return None
    return seen.pop() if len(seen) == 1 else None


# --- Writing ODF ----------------------------------------------------------------------------

def esc(text):
    return (str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;"))


def xml_text(text):
    """Characters XML 1.0 cannot carry are left out."""
    return "".join(c for c in str(text) if c in "\t\n\r" or (ord(c) >= 0x20 and c not in "￾￿"))


def paragraphs(text):
    """A cell's text as text:p elements: spaces kept (text:s), tabs and line ends too."""
    out = []
    for line in xml_text(text).split("\n"):
        line = line.replace("\r", "")
        parts = re.split(r"( {2,}|\t)", line)
        body = ""
        for k, p in enumerate(parts):
            if k % 2:
                body += "<text:tab/>" if p == "\t" else f' <text:s text:c="{len(p) - 1}"/>'
            else:
                body += esc(p)
        if body.startswith(" "):
            body = '<text:s/>' + body[1:]
        out.append(f"<text:p>{body}</text:p>")
    return "".join(out)


def num_attr(v):
    return ("%.15g" % v) if v != int(v) or abs(v) >= 1e15 else str(int(v))


class Styles:
    """The automatic styles a content.xml needs: one per (bold, data style), one per column width."""

    def __init__(self):
        self.cells = {}
        self.cols = {}
        self.data = {}

    def cell(self, bold, data):
        key = (bold, data)
        if key == (False, None):
            return None
        if key not in self.cells:
            self.cells[key] = f"ce{len(self.cells) + 1}"
        if data:
            self.data[data] = True
        return self.cells[key]

    def col(self, width):
        key = f"{width:.2f}cm"
        if key not in self.cols:
            self.cols[key] = f"co{len(self.cols) + 1}"
        return self.cols[key]

    def xml(self):
        out = ['<style:style style:name="ta1" style:family="table" style:master-page-name="Default">'
               '<style:table-properties table:display="true" style:writing-mode="lr-tb"/></style:style>',
               '<style:style style:name="ro1" style:family="table-row"><style:table-row-properties '
               'style:row-height="0.452cm" fo:break-before="auto" style:use-optimal-row-height="true"/></style:style>']
        for width, name in self.cols.items():
            out.append(f'<style:style style:name="{name}" style:family="table-column"><style:table-column-properties '
                       f'fo:break-before="auto" style:column-width="{width}"/></style:style>')
        for data in sorted(self.data):
            out.append(data_style(data))
        for (bold, data), name in self.cells.items():
            attrs = f' style:data-style-name="N_{data}"' if data else ""
            props = '<style:text-properties fo:font-weight="bold" style:font-weight-asian="bold" ' \
                    'style:font-weight-complex="bold"/>' if bold else ""
            out.append(f'<style:style style:name="{name}" style:family="table-cell" '
                       f'style:parent-style-name="Default"{attrs}>{props}</style:style>')
        return "".join(out)


def data_style(data):
    if data == "DATE":
        return ('<number:date-style style:name="N_DATE"><number:year number:style="long"/><number:text>-</number:text>'
                '<number:month number:style="long"/><number:text>-</number:text><number:day number:style="long"/>'
                '</number:date-style>')
    cur = data[len("CUR_"):]
    sym = esc(SYMBOLS.get(cur, cur))
    number = ('<number:number number:decimal-places="2" number:min-decimal-places="2" '
              'number:min-integer-digits="1" number:grouping="true"/>')
    symbol = f'<number:currency-symbol>{sym}</number:currency-symbol>'
    body = (number + "<number:text> </number:text>" + symbol) if cur == "EUR" or cur not in SYMBOLS else (symbol + number)
    return (f'<number:currency-style style:name="N_{data}_P0" style:volatile="true">{body}</number:currency-style>'
            f'<number:currency-style style:name="N_{data}"><style:text-properties fo:color="#ff0000"/>'
            f'<number:text>-</number:text>{body}<style:map style:condition="value()&gt;=0" '
            f'style:apply-style-name="N_{data}_P0"/></number:currency-style>')


def cell_xml(cell, styles):
    """One table:table-cell."""
    data = "DATE" if cell.kind == "date" else (f"CUR_{cell.currency}" if cell.kind == "money" else None)
    style = styles.cell(bool(cell.bold), data)
    attrs = f' table:style-name="{style}"' if style else ""
    if cell.formula:
        attrs += f' table:formula="{esc(F.to_odf(cell.formula))}"'
    v = cell.value
    if cell.kind == "number":
        attrs += f' office:value-type="float" office:value="{num_attr(v)}"'
    elif cell.kind == "money":
        attrs += f' office:value-type="currency" office:currency="{esc(cell.currency)}" office:value="{num_attr(v)}"'
    elif cell.kind == "date":
        attrs += f' office:value-type="date" office:date-value="{esc(v)}"'
    else:
        attrs += ' office:value-type="string"'
    return f"<table:table-cell{attrs}>{paragraphs(shown(cell) if cell.kind != 'text' else v)}</table:table-cell>"


def column_widths(sheet, cols):
    out = []
    for c in range(1, cols + 1):
        longest = max((len(shown(cell)) for (r, cc), cell in sheet.cells.items() if cc == c), default=0)
        out.append(min(8.0, max(2.26, 0.22 * longest + 0.5)))
    return out


def range_address(tab, c1, r1, c2, r2):
    name = quote_tab(tab)
    return f"{name}.${F.col_letters(c1)}${r1}:.${F.col_letters(c2)}${r2}"


def quote_tab(name):
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
        return name
    return "'" + name.replace("'", "''") + "'"


def table_xml(sheet, styles, frames):
    """frames: {(row, col): xml of a draw:frame anchored in that cell}."""
    rows, cols = sheet.size()
    for (r, c) in frames:
        rows, cols = max(rows, r), max(cols, c)
    rows, cols = max(rows, 1), max(cols, 1)
    out = [f'<table:table table:name="{esc(xml_text(sheet.name))}" table:style-name="ta1">']
    for w in column_widths(sheet, cols):
        out.append(f'<table:table-column table:style-name="{styles.col(w)}" table:default-cell-style-name="Default"/>')
    by_row = {}
    for (r, c), cell in sheet.cells.items():
        by_row.setdefault(r, {})[c] = cell
    for (r, c) in frames:
        by_row.setdefault(r, {})
    empty_run = 0
    for r in range(1, rows + 1):
        row = by_row.get(r)
        if not row and (r, None) not in frames:
            empty_run += 1
            continue
        if empty_run:
            out.append(f'<table:table-row table:style-name="ro1" table:number-rows-repeated="{empty_run}">'
                       f'<table:table-cell table:number-columns-repeated="{cols}"/></table:table-row>')
            empty_run = 0
        out.append('<table:table-row table:style-name="ro1">')
        last = max(list(row) + [c for (rr, c) in frames if rr == r])
        gap = 0
        for c in range(1, last + 1):
            cell, frame = row.get(c), frames.get((r, c))
            if cell is None and frame is None:
                gap += 1
                continue
            if gap:
                out.append(f'<table:table-cell table:number-columns-repeated="{gap}"/>' if gap > 1
                           else "<table:table-cell/>")
                gap = 0
            if frame:
                inner = cell_xml(cell, styles) if cell else "<table:table-cell></table:table-cell>"
                out.append(inner.replace("</table:table-cell>", frame + "</table:table-cell>", 1)
                           if not inner.endswith("/>") else inner)
            else:
                out.append(cell_xml(cell, styles))
        if cols > last:
            out.append(f'<table:table-cell table:number-columns-repeated="{cols - last}"/>' if cols - last > 1
                       else "<table:table-cell/>")
        out.append("</table:table-row>")
    if empty_run:
        out.append(f'<table:table-row table:style-name="ro1" table:number-rows-repeated="{empty_run}">'
                   f'<table:table-cell table:number-columns-repeated="{cols}"/></table:table-row>')
    out.append("</table:table>")
    return "".join(out)


CHART_CLASS = {"bar": "chart:bar", "line": "chart:line", "pie": "chart:circle"}


def chart_object(kind, title, tab, values_head, cats, vals, r1, r2, lc, vc):
    """content.xml of an embedded chart: its class, the ranges it draws from (LibreOffice keeps it live
    with them) and a copy of the data (any reader can draw it without the sheet)."""
    n = len(vals)
    cats_addr = range_address(tab, lc, r1, lc, r2)
    vals_addr = range_address(tab, vc, r1, vc, r2)
    head_addr = f"{quote_tab(tab)}.${F.col_letters(vc)}${r1 - 1}" if r1 > 1 else ""
    whole = range_address(tab, min(lc, vc), max(1, r1 - 1), max(lc, vc), r2)
    axes = ""
    if kind != "pie":
        axes = (f'<chart:axis chart:dimension="x" chart:name="primary-x" chart:style-name="ax">'
                f'<chart:categories table:cell-range-address="{esc(cats_addr)}"/></chart:axis>'
                f'<chart:axis chart:dimension="y" chart:name="primary-y" chart:style-name="ax">'
                f'<chart:grid chart:class="major"/></chart:axis>')
    label = f' chart:label-cell-address="{esc(head_addr)}"' if head_addr else ""
    rows = "".join(f'<table:table-row><table:table-cell office:value-type="string"><text:p>{esc(xml_text(c))}</text:p>'
                   f'</table:table-cell><table:table-cell office:value-type="float" office:value="{num_attr(v)}">'
                   f'<text:p>{esc(show_number(v))}</text:p></table:table-cell></table:table-row>'
                   for c, v in zip(cats, vals))
    legend = '<chart:legend chart:legend-position="end" svg:x="10cm" svg:y="3cm"/>' if kind == "pie" else ""
    return ('<?xml version="1.0" encoding="UTF-8"?>'
            f'<office:document-content {XMLNS} office:version="1.3"><office:automatic-styles>'
            '<style:style style:name="ch" style:family="chart"><style:graphic-properties draw:stroke="none"/></style:style>'
            '<style:style style:name="ax" style:family="chart"><style:chart-properties chart:display-label="true"/>'
            '</style:style>'
            '<style:style style:name="se" style:family="chart"><style:graphic-properties draw:fill-color="#4472c4" '
            'svg:stroke-color="#4472c4"/></style:style>'
            '</office:automatic-styles><office:body><office:chart>'
            f'<chart:chart svg:width="12cm" svg:height="7cm" chart:class="{CHART_CLASS[kind]}" chart:style-name="ch">'
            f'<chart:title svg:x="0.5cm" svg:y="0.2cm"><text:p>{esc(xml_text(title))}</text:p></chart:title>{legend}'
            f'<chart:plot-area svg:x="0.5cm" svg:y="1cm" svg:width="11cm" svg:height="5.8cm" '
            f'table:cell-range-address="{esc(whole)}" chart:data-source-has-labels="both">{axes}'
            f'<chart:series chart:style-name="se" chart:values-cell-range-address="{esc(vals_addr)}"{label} '
            f'chart:class="{CHART_CLASS[kind]}"><chart:data-point chart:repeated="{max(n, 1)}"/></chart:series>'
            '<chart:wall/><chart:floor/></chart:plot-area>'
            '<table:table table:name="local-table"><table:table-header-columns><table:table-column/>'
            '</table:table-header-columns><table:table-columns><table:table-column/></table:table-columns>'
            '<table:table-header-rows><table:table-row><table:table-cell><text:p/></table:table-cell>'
            f'<table:table-cell office:value-type="string"><text:p>{esc(xml_text(values_head))}</text:p>'
            '</table:table-cell></table:table-row></table:table-header-rows>'
            f'<table:table-rows>{rows}</table:table-rows></table:table></chart:chart></office:chart></office:body>'
            '</office:document-content>')


EMPTY_STYLES = ('<?xml version="1.0" encoding="UTF-8"?>'
                f'<office:document-styles {XMLNS} office:version="1.3"/>')


def styles_xml():
    return ('<?xml version="1.0" encoding="UTF-8"?>'
            f'<office:document-styles {XMLNS} office:version="1.3"><office:styles>'
            '<style:default-style style:family="table-cell"><style:paragraph-properties '
            'style:tab-stop-distance="1.25cm"/><style:text-properties fo:font-size="10pt"/></style:default-style>'
            '<style:style style:name="Default" style:family="table-cell"/></office:styles>'
            '<office:automatic-styles><style:page-layout style:name="pm1"><style:page-layout-properties '
            'fo:page-width="21cm" fo:page-height="29.7cm" fo:margin-top="2cm" fo:margin-bottom="2cm" '
            'fo:margin-left="2cm" fo:margin-right="2cm"/></style:page-layout></office:automatic-styles>'
            '<office:master-styles><style:master-page style:name="Default" style:page-layout-name="pm1"/>'
            '</office:master-styles></office:document-styles>')


def chart_frame(name, href, ranges, end):
    return (f'<draw:frame draw:z-index="0" draw:name="{esc(name)}" svg:width="12cm" svg:height="7cm" '
            f'svg:x="0.2cm" svg:y="0.2cm" table:end-cell-address="{esc(end)}" table:end-x="0cm" table:end-y="0cm">'
            f'<draw:object draw:notify-on-update-of-ranges="{esc(ranges)}" xlink:href="./{esc(href)}" '
            'xlink:type="simple" xlink:show="embed" xlink:actuate="onLoad"/></draw:frame>')


def to_bytes(book, title):
    """The workbook as an .ods file (bytes). Charts are made again from what they draw."""
    styles = Styles()
    charts = []   # (sheet name, frame xml, anchor, object name, object xml)
    tables = []
    plans = build_charts(book)
    for sheet in book.sheets:
        frames = {}
        for k, plan in plans.get(sheet.name, []):
            href = f"Object {len(charts) + 1}"
            anchor_col = sheet.size()[1] + 2
            anchor_row = 1 + 16 * k
            end = f"{quote_tab(sheet.name)}.{F.col_letters(anchor_col + 6)}{anchor_row + 15}"
            frames[(anchor_row, anchor_col)] = chart_frame(f"Chart {len(charts) + 1}", href, plan["ranges"], end)
            charts.append((href, plan["xml"]))
        tables.append(table_xml(sheet, styles, frames))
    content = ('<?xml version="1.0" encoding="UTF-8"?>'
               f'<office:document-content {XMLNS} office:version="1.3">'
               f'<office:automatic-styles>{styles.xml()}</office:automatic-styles>'
               f'<office:body><office:spreadsheet>{"".join(tables)}</office:spreadsheet></office:body>'
               '</office:document-content>').encode("utf-8")
    mark = hashlib.sha256(content).hexdigest()[:16]
    now = datetime.datetime.now().replace(microsecond=0).isoformat()
    chart_meta = [dict(c, tab=s.name) for s in book.sheets for c in s.charts]
    meta = ('<?xml version="1.0" encoding="UTF-8"?>'
            f'<office:document-meta {XMLNS} office:version="1.3"><office:meta>'
            f'<meta:generator>{GENERATOR}</meta:generator><dc:title>{esc(xml_text(title))}</dc:title>'
            f'<meta:creation-date>{book.created or now}</meta:creation-date><dc:date>{now}</dc:date>'
            f'<meta:user-defined meta:name="falken-content">{mark}</meta:user-defined>'
            f'<meta:user-defined meta:name="falken-charts">{esc(json.dumps(chart_meta, ensure_ascii=False))}'
            '</meta:user-defined></office:meta></office:document-meta>')
    entries = ['<manifest:file-entry manifest:full-path="/" manifest:version="1.3" '
               f'manifest:media-type="{MIME}"/>']
    for name in ("content.xml", "styles.xml", "meta.xml"):
        entries.append(f'<manifest:file-entry manifest:full-path="{name}" manifest:media-type="text/xml"/>')
    for href, _ in charts:
        entries.append(f'<manifest:file-entry manifest:full-path="{href}/" manifest:version="1.3" '
                       'manifest:media-type="application/vnd.oasis.opendocument.chart"/>')
        entries.append(f'<manifest:file-entry manifest:full-path="{href}/content.xml" manifest:media-type="text/xml"/>')
        entries.append(f'<manifest:file-entry manifest:full-path="{href}/styles.xml" manifest:media-type="text/xml"/>')
    manifest = ('<?xml version="1.0" encoding="UTF-8"?>'
                f'<manifest:manifest xmlns:manifest="{NS["manifest"]}" manifest:version="1.3">'
                + "".join(entries) + "</manifest:manifest>")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        fixed = (1980, 1, 1, 0, 0, 0)
        z.writestr(zipfile.ZipInfo("mimetype", fixed), MIME, compress_type=zipfile.ZIP_STORED)
        for name, data in (("content.xml", content), ("styles.xml", styles_xml()), ("meta.xml", meta),
                           ("META-INF/manifest.xml", manifest)):
            z.writestr(zipfile.ZipInfo(name, fixed), data, compress_type=zipfile.ZIP_DEFLATED)
        for href, xml in charts:
            z.writestr(zipfile.ZipInfo(f"{href}/content.xml", fixed), xml, compress_type=zipfile.ZIP_DEFLATED)
            z.writestr(zipfile.ZipInfo(f"{href}/styles.xml", fixed), EMPTY_STYLES, compress_type=zipfile.ZIP_DEFLATED)
    return buf.getvalue()


def content_rev(data):
    """The mark of a file's content.xml (what a postcondition compares)."""
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        return hashlib.sha256(z.read("content.xml")).hexdigest()[:10]


# --- The data of a sheet: header, rows, total rows ----------------------------------------

def data_columns(sheet):
    """How many columns the table has: the header's run from A, or the widest row."""
    if sheet.header and sheet.get(1, 1):
        c = 1
        while sheet.get(1, c + 1):
            c += 1
        return c
    return sheet.size()[1]


def first_data_row(sheet):
    return 2 if sheet.header else 1


def total_rows(sheet):
    """Rows whose formulas are all aggregates of ranges above them in their column (a total, an average)."""
    out = []
    rows, _ = sheet.size()
    for r in range(first_data_row(sheet), rows + 1):
        formulas = [c.formula for (rr, _), c in sheet.cells.items() if rr == r and c.formula]
        if formulas and all((F.aggregate_of(f) or (None, 0, 0, r))[3] < r for f in formulas):
            out.append(r)
    return out


def last_data_row(sheet):
    """The last row of the table's data, above any total row."""
    totals = total_rows(sheet)
    first = first_data_row(sheet)
    ncols = data_columns(sheet)
    rows = [r for (r, c) in sheet.cells if r >= first and c <= ncols and r not in totals]
    if totals:
        rows = [r for r in rows if r < totals[0]]
    return max(rows, default=first - 1)


def column_of(sheet, spec):
    """A column by its letter ('C') or its header's words ('amount'); None if neither."""
    s = str(spec or "").strip()
    if not s:
        return None
    if sheet.header:
        for c in range(1, data_columns(sheet) + 1):
            if fold(sheet.text(1, c)) == fold(s):
                return c
    if re.fullmatch(r"[A-Za-z]{1,2}", s):
        return F.col_number(s)
    if sheet.header:
        words = fold(s).split()
        hits = [c for c in range(1, data_columns(sheet) + 1) if all(w in fold(sheet.text(1, c)) for w in words)]
        if len(hits) == 1:
            return hits[0]
    return None


def column_kind(sheet, col):
    """What a column holds below its header: date, money, number or text (the most common)."""
    kinds = {}
    for (r, c), cell in sheet.cells.items():
        if c == col and r >= first_data_row(sheet) and not cell.formula:
            kinds[cell.kind] = kinds.get(cell.kind, 0) + 1
    return max(kinds, key=kinds.get) if kinds else None


def like_cell(sheet, col):
    """A cell that a new value of this column follows (its kind, its currency)."""
    for r in range(last_data_row(sheet), first_data_row(sheet) - 1, -1):
        c = sheet.get(r, col)
        if c and not c.formula and c.kind in ("money", "date", "number"):
            return c
    return None


# --- Charts --------------------------------------------------------------------------------

def build_charts(book):
    """{sheet name: [(k, {"ranges", "xml"})]}; grouped charts (by month, by label) get their table of
    sums in a tab of their own, written again each time from the data."""
    for s in list(book.sheets):
        if s.summary_of:
            book.sheets.remove(s)
    out = {}
    for sheet in list(book.sheets):
        for k, ch in enumerate(sheet.charts):
            first, last = first_data_row(sheet), last_data_row(sheet)
            lc, vc = ch["labels"], ch["values"]
            head = sheet.text(1, vc) if sheet.header else F.col_letters(vc)
            pairs = []
            for r in range(first, last + 1):
                lab, val = sheet.get(r, lc), sheet.get(r, vc)
                if val is None or not isinstance(val.value, float):
                    continue
                pairs.append((r, shown(lab) if lab else "", lab, val.value))
            if ch.get("group"):
                groups = {}
                for _, text, lab, v in pairs:
                    key = text
                    if ch["group"] == "month" and lab is not None and lab.kind == "date":
                        key = lab.value[:7]
                    groups[key] = groups.get(key, 0.0) + v
                keys = sorted(groups) if ch["group"] == "month" else list(groups)
                summary = Sheet(ch.get("summary") or summary_name(book, ch, head), header=True)
                summary.summary_of = sheet.name
                ch["summary"] = summary.name
                summary.put(1, 1, Cell("text", "Month" if ch["group"] == "month" else (sheet.text(1, lc) or "Label"),
                                       bold=True))
                summary.put(1, 2, Cell("text", head, bold=True))
                money = like_cell(sheet, vc)
                for i, key in enumerate(keys, 2):
                    summary.put(i, 1, Cell("text", key))
                    v = round(groups[key], 10)
                    summary.put(i, 2, Cell("money", v, money.currency) if money and money.kind == "money"
                                else Cell("number", v))
                book.sheets.append(summary)
                cats, vals = keys, [groups[k_] for k_ in keys]
                tab, r1, r2, l_col, v_col = summary.name, 2, max(2, len(keys) + 1), 1, 2
            else:
                cats, vals = [p[1] for p in pairs], [p[3] for p in pairs]
                tab, r1, r2, l_col, v_col = sheet.name, first, max(first, last), lc, vc
            title = ch.get("title") or head
            xml = chart_object(ch["kind"], title, tab, head, cats, vals, r1, r2, l_col, v_col)
            ranges = f"{range_address(tab, l_col, r1, l_col, r2)} {range_address(tab, v_col, max(1, r1 - 1), v_col, r2)}"
            out.setdefault(sheet.name, []).append((k, {"ranges": ranges, "xml": xml}))
    return out


def summary_name(book, ch, head):
    base = ("By month" if ch["group"] == "month" else "By label")
    names = {fold(s.name) for s in book.sheets}
    name, n = base, 2
    while fold(name) in names:
        name, n = f"{base} {n}", n + 1
    return name


# --- Reading: limits first ----------------------------------------------------------------

def read_bytes(path):
    """A regular file's bytes, never through a link, at most MAX_FILE."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as fh:
        st = os.fstat(fh.fileno())
        if not stat.S_ISREG(st.st_mode):
            raise Unreadable("it is not a regular file")
        if st.st_size > MAX_FILE:
            raise Unreadable(f"it is larger than {MAX_FILE // (1024 * 1024)} MB")
        return fh.read()


class SafeZip:
    """A zip opened with the plan's limits; members read with a cap on what they really unpack to."""

    def __init__(self, data):
        try:
            self.z = zipfile.ZipFile(io.BytesIO(data))
        except (zipfile.BadZipFile, ValueError, OSError):
            raise Unreadable("it is not a valid file of its kind (not a zip)")
        infos = self.z.infolist()
        if len(infos) > MAX_MEMBERS:
            raise Unreadable(f"it has more than {MAX_MEMBERS} parts inside")
        total = 0
        for i in infos:
            name = i.filename
            if name.startswith(("/", "\\")) or ".." in re.split(r"[/\\]", name) or re.match(r"[A-Za-z]:", name):
                raise Unreadable("a part inside it has a path that climbs out")
            total += i.file_size
            if i.file_size > 1024 * 1024 and i.file_size > MAX_RATIO * max(i.compress_size, 1):
                raise Unreadable("a part inside it unpacks to far more than it takes (a zip bomb)")
        if total > MAX_UNPACKED:
            raise Unreadable("it unpacks to more than 100 MB")
        self.names = {i.filename for i in infos}
        self.budget = MAX_UNPACKED

    def has(self, name):
        return name in self.names

    def read(self, name):
        if name not in self.names:
            return None
        out = bytearray()
        with self.z.open(name) as fh:
            while True:
                chunk = fh.read(65536)
                if not chunk:
                    break
                out += chunk
                self.budget -= len(chunk)
                if self.budget < 0:
                    raise Unreadable("it unpacks to more than 100 MB")
        return bytes(out)


def not_utf8(data):
    """XML that is not plain UTF-8: a UTF-16 or UTF-32 mark, NUL bytes, something else at the start, or another
    encoding declared. The DOCTYPE check reads bytes and would not see one written in UTF-16, so such XML is
    refused (ODF and OOXML are always UTF-8)."""
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    head = data[:4]
    if b"\x00" in head or head[:2] in (b"\xfe\xff", b"\xff\xfe") or not data.lstrip()[:1] == b"<":
        return True
    m = re.match(rb"<\?xml\b[^>]*?\bencoding\s*=\s*[\"']([^\"']*)[\"']", data[:400])
    return bool(m) and m.group(1).lower() not in (b"utf-8", b"utf8")


def parse_xml(data):
    """XML with no DOCTYPE and no ENTITY (ODF and OOXML never need one), in UTF-8 only."""
    if data is None:
        return None
    if not_utf8(data):
        raise Unreadable("its XML is not in UTF-8, which these files always are; it was not read")
    head = data.lower()
    if b"<!doctype" in head or b"<!entity" in head:
        raise Unreadable("it carries a DOCTYPE, which these files never need; it was not read")
    import xml.etree.ElementTree as ET  # (Python's pyexpat: OFFICE-PLAN step 1)
    try:
        return ET.fromstring(data)
    except ET.ParseError:
        raise Unreadable("its XML is broken")


MACRO_PARTS = re.compile(r"^(Basic|Scripts)/|vbaProject\.bin$|^xl/macrosheets/|activeX", re.I)


# --- Reading ODF -----------------------------------------------------------------------------

def cell_text(el):
    """The visible text of a table cell: its paragraphs, spaces and tabs; notes (office:annotation) left out."""
    lines = []
    for p in el:
        if p.tag in (q("text", "p"), q("text", "h")):
            lines.append(inline_text(p))
    return "\n".join(lines)


def inline_text(el):
    out = [el.text or ""]
    for ch in el:
        if ch.tag == q("text", "s"):
            out.append(" " * int(ch.get(q("text", "c"), "1") or 1))
        elif ch.tag == q("text", "tab"):
            out.append("\t")
        elif ch.tag == q("text", "line-break"):
            out.append("\n")
        elif ch.tag in (q("office", "annotation"), q("text", "note")):
            pass
        else:
            out.append(inline_text(ch))
        out.append(ch.tail or "")
    return "".join(out)


def hidden(el):
    return el.get(q("table", "visibility"), "visible") in ("collapse", "collapsed", "filter")


def from_ods(data):
    """A Workbook from an .ods file's bytes."""
    z = SafeZip(data)
    mime = z.read("mimetype")
    if mime is not None and mime.strip() != MIME.encode():
        raise Unreadable("it is not a spreadsheet")
    content = z.read("content.xml")
    if content is None:
        raise Unreadable("it has no content")
    root = parse_xml(content)
    meta = parse_xml(z.read("meta.xml"))
    book = Workbook()
    generator, mark, chart_meta = "", None, []
    if meta is not None:
        g = meta.find(f".//{q('meta', 'generator')}")
        generator = (g.text or "").strip() if g is not None else ""
        for ud in meta.iter(q("meta", "user-defined")):
            if ud.get(q("meta", "name")) == "falken-content":
                mark = (ud.text or "").strip()
            elif ud.get(q("meta", "name")) == "falken-charts":
                try:
                    chart_meta = json.loads(ud.text or "[]")
                except ValueError:
                    chart_meta = []
        cd = meta.find(f".//{q('meta', 'creation-date')}")
        book.created = (cd.text or "").strip() or None if cd is not None else None
    book.own = generator == GENERATOR and mark == hashlib.sha256(content).hexdigest()[:16]
    scripts = root.find(f".//{q('office', 'scripts')}")
    book.macros = any(MACRO_PARTS.search(n) for n in z.names) or (scripts is not None and len(scripts) > 0)
    bold = set()
    auto = root.find(q("office", "automatic-styles"))
    for st in (auto if auto is not None else []):
        tp = st.find(q("style", "text-properties"))
        if tp is not None and tp.get(q("fo", "font-weight")) == "bold":
            bold.add(st.get(q("style", "name")))
    if book.macros:
        book.notes.append("it has macros; they were not run")
    body = root.find(f"{q('office', 'body')}/{q('office', 'spreadsheet')}")
    if body is None:
        raise Unreadable("it is not a spreadsheet")
    budget = [MAX_CELLS]
    hidden_rows = hidden_cols = 0
    dropped = []
    for t in body.iter(q("table", "table")):
        if t.get(q("table", "name")) == "local-table":
            continue
        sheet = Sheet(t.get(q("table", "name")) or f"Sheet{len(book.sheets) + 1}", header=False)
        hcols = set()
        col = 0
        for c in t.iter(q("table", "table-column")):
            n = min(int(c.get(q("table", "number-columns-repeated"), "1") or 1), MAX_COLS_READ + 1)
            for k in range(n):
                col += 1
                if hidden(c):
                    hcols.add(col)
        row = 0
        for tr in t.iter(q("table", "table-row")):
            n = int(tr.get(q("table", "number-rows-repeated"), "1") or 1)
            cells = list(tr)
            has = any(len(c) or c.get(q("office", "value-type")) or c.get(q("table", "formula")) for c in cells)
            if not has:
                row += n
                continue
            for _ in range(min(n, 1000)):
                row += 1
                if row > MAX_ROWS_READ:
                    break
                if hidden(tr):
                    hidden_rows += 1
                    continue
                read_row(sheet, row, cells, hcols, budget, dropped, bold)
            if n > 1000:
                row += n - 1000
        hidden_cols += len(hcols)
        for fr in t.iter(q("draw", "object")):
            href = (fr.get(q("xlink", "href")) or "").lstrip("./").rstrip("/")
            kind = chart_kind(z, href)
            if kind:
                sheet.foreign_charts.append(kind)
        book.sheets.append(sheet)
    if not book.sheets:
        book.sheets.append(Sheet("Sheet1"))
    if book.own:
        for sheet in book.sheets:
            sheet.header = bool(sheet.get(1, 1) and sheet.get(1, 1).bold)
        for ch in chart_meta:
            sh = book.sheet(ch.get("tab"))
            if sh is not None and ch.get("kind") in CHART_CLASS:
                sh.charts.append({k: v for k, v in ch.items() if k != "tab"})
        for ch in chart_meta:
            summary = book.sheet(ch.get("summary")) if ch.get("summary") else None
            if summary is not None:
                summary.summary_of = ch.get("tab")
        for sheet in book.sheets:
            sheet.foreign_charts = []
            recompute(sheet)
    else:
        for sheet in book.sheets:
            sheet.header = guess_header(sheet)
    if hidden_rows or hidden_cols:
        book.notes.append(f"{hidden_rows} hidden rows and {hidden_cols} hidden columns were left out")
    if dropped:
        book.notes.append(f"{len(dropped)} formulas were not computed ({', '.join(sorted(set(dropped))[:4])}): "
                          "their saved values are shown")
    if budget[0] <= 0:
        book.notes.append(f"only the first {MAX_CELLS} cells were read")
    return book


def chart_kind(z, href):
    if not href or not z.has(f"{href}/content.xml"):
        return None
    try:
        root = parse_xml(z.read(f"{href}/content.xml"))
    except Unreadable:
        return None
    ch = root.find(f".//{q('chart', 'chart')}")
    if ch is None:
        return None
    cls = (ch.get(q("chart", "class")) or "").split(":")[-1]
    return {"circle": "pie", "ring": "pie"}.get(cls, cls) or None


def read_row(sheet, row, cells, hcols, budget, dropped, bold):
    col = 0
    for c in cells:
        if c.tag not in (q("table", "table-cell"), q("table", "covered-table-cell")):
            continue
        n = int(c.get(q("table", "number-columns-repeated"), "1") or 1)
        empty = not len(c) and not c.get(q("office", "value-type")) and not c.get(q("table", "formula"))
        if empty:
            col += n
            continue
        for _ in range(min(n, MAX_COLS_READ)):
            col += 1
            if col > MAX_COLS_READ or budget[0] <= 0:
                return
            if col in hcols:
                continue
            cell = odf_cell(c, dropped, bold)
            if cell is not None:
                sheet.put(row, col, cell)
                budget[0] -= 1


def odf_cell(c, dropped, bold):
    vt = c.get(q("office", "value-type")) or c.get("{urn:org:documentfoundation:names:experimental:calc:xmlns:calcext:1.0}value-type")
    text = cell_text(c)
    style = c.get(q("table", "style-name")) or ""
    cell = None
    if vt in ("float", "percentage"):
        cell = Cell("number", float_or(c.get(q("office", "value")), text))
    elif vt == "currency":
        cell = Cell("money", float_or(c.get(q("office", "value")), text), c.get(q("office", "currency")) or "EUR")
    elif vt == "date":
        d = (c.get(q("office", "date-value")) or "")[:10]
        cell = Cell("date", d) if re.fullmatch(r"\d{4}-\d{2}-\d{2}", d) else Cell("text", text)
    elif vt == "boolean":
        cell = Cell("text", "TRUE" if c.get(q("office", "boolean-value")) == "true" else "FALSE")
    elif vt or text:
        cell = Cell("text", text)
    formula = c.get(q("table", "formula"))
    if formula:
        try:
            f = F.from_odf(formula)
            if cell is None:
                cell = Cell("text", "")
            cell.formula = f
        except F.FormulaError:
            m = re.match(r"(?:of:|msoxl:|oooc:)?=?\s*([A-Za-z.]+)\(", formula)
            dropped.append(m.group(1).upper() if m else "formula")
    if cell is not None and style in bold:
        cell.bold = True
    return cell


def float_or(v, text):
    try:
        return float(v)
    except (TypeError, ValueError):
        n = parse_number(text)
        return n if n is not None else 0.0


def guess_header(sheet):
    """A first row of texts above a row with a number or a date is a header."""
    rows, cols = sheet.size()
    if rows < 2:
        return False
    first = [sheet.get(1, c) for c in range(1, cols + 1)]
    if not any(first) or any(c is not None and c.kind != "text" for c in first):
        return False
    second = [sheet.get(2, c) for c in range(1, cols + 1)]
    return any(c is not None and c.kind != "text" for c in second)


# --- Reading xlsx ----------------------------------------------------------------------------

X = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
XR = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PR = "http://schemas.openxmlformats.org/package/2006/relationships"
DATE_IDS = set(range(14, 23)) | {45, 46, 47}


def x(name):
    return "{%s}%s" % (X, name)


def from_xlsx(data):
    z = SafeZip(data)
    wb = parse_xml(z.read("xl/workbook.xml"))
    if wb is None:
        raise Unreadable("it is not an Excel workbook")
    book = Workbook()
    book.own = False
    book.macros = any(MACRO_PARTS.search(n) for n in z.names)
    if book.macros:
        book.notes.append("it has macros; they were not run")
    if any(n.startswith("xl/externalLinks/") for n in z.names) or z.has("xl/connections.xml"):
        book.notes.append("it links to other files or to the web; nothing was fetched")
    rels = {}
    r = parse_xml(z.read("xl/_rels/workbook.xml.rels"))
    if r is not None:
        for rel in r.iter("{%s}Relationship" % PR):
            target = rel.get("Target") or ""
            target = target.lstrip("/") if target.startswith("/") else "xl/" + target
            rels[rel.get("Id")] = os.path.normpath(target).replace("\\", "/")
    strings = []
    ss = parse_xml(z.read("xl/sharedStrings.xml"))
    if ss is not None:
        for si in ss.iter(x("si")):  # (its own text and its runs' text; phonetic guides left out)
            parts = [si.find(x("t"))] + [r.find(x("t")) for r in si.findall(x("r"))]
            strings.append("".join(t.text or "" for t in parts if t is not None))
    date_styles = xlsx_date_styles(parse_xml(z.read("xl/styles.xml")))
    budget = [MAX_CELLS]
    hidden_n, dropped = 0, []
    sheets_el = wb.find(x("sheets"))
    for s in (sheets_el if sheets_el is not None else []):
        if s.get("state") in ("hidden", "veryHidden"):
            hidden_n += 1
            continue
        target = rels.get(s.get("{%s}id" % XR))
        root = parse_xml(z.read(target)) if target and z.has(target) else None
        sheet = Sheet(s.get("name") or f"Sheet{len(book.sheets) + 1}", header=False)
        if root is not None:
            hcols = set()
            for c in root.iter(x("col")):
                if c.get("hidden") in ("1", "true"):
                    lo, hi = int(c.get("min", "1")), min(int(c.get("max", "1")), MAX_COLS_READ)
                    hcols.update(range(lo, hi + 1))
            for row in root.iter(x("row")):
                if row.get("hidden") in ("1", "true"):
                    hidden_n += 1
                    continue
                for c in row.iter(x("c")):
                    pos = F.parse_ref(c.get("r") or "")
                    if not pos or pos[0] > MAX_ROWS_READ or pos[1] > MAX_COLS_READ or pos[1] in hcols:
                        continue
                    if budget[0] <= 0:
                        break
                    cell = xlsx_cell(c, strings, date_styles, dropped)
                    if cell is not None:
                        sheet.put(pos[0], pos[1], cell)
                        budget[0] -= 1
            hidden_n += len(hcols)
        sheet.header = guess_header(sheet)
        book.sheets.append(sheet)
    if not book.sheets:
        book.sheets.append(Sheet("Sheet1"))
    if hidden_n:
        book.notes.append(f"{hidden_n} hidden sheets, rows or columns were left out")
    if dropped:
        book.notes.append(f"{len(dropped)} formulas were not computed ({', '.join(sorted(set(dropped))[:4])}): "
                          "their saved values are shown")
    if budget[0] <= 0:
        book.notes.append(f"only the first {MAX_CELLS} cells were read")
    return book


def xlsx_date_styles(styles):
    out = set()
    if styles is None:
        return out
    custom = {}
    nf = styles.find(x("numFmts"))
    for f in (nf if nf is not None else []):
        code = re.sub(r'"[^"]*"|\[[^\]]*\]|\\.', "", f.get("formatCode") or "").lower()
        custom[int(f.get("numFmtId", "0"))] = bool(re.search(r"[dy]", code)) or bool(re.search(r"m.*[dy]|[dy].*m", code))
    xfs = styles.find(x("cellXfs"))
    for k, xf in enumerate(xfs if xfs is not None else []):
        fid = int(xf.get("numFmtId", "0"))
        if fid in DATE_IDS or custom.get(fid):
            out.add(k)
    return out


def xlsx_cell(c, strings, date_styles, dropped):
    t = c.get("t", "n")
    v = c.find(x("v"))
    v = v.text if v is not None else None
    f = c.find(x("f"))
    cell = None
    if t == "s":
        try:
            cell = Cell("text", strings[int(v)])
        except (TypeError, ValueError, IndexError):
            cell = None
    elif t == "inlineStr":
        cell = Cell("text", "".join(e.text or "" for e in c.iter(x("t"))))
    elif t in ("str", "e"):
        cell = Cell("text", v or "") if v else None
    elif t == "b":
        cell = Cell("text", "TRUE" if v == "1" else "FALSE")
    elif v is not None:
        try:
            num = float(v)
        except ValueError:
            num = None
        if num is not None and int(c.get("s", "0") or 0) in date_styles and 0 < num < 2958466:
            d = datetime.date(1899, 12, 30) + datetime.timedelta(days=int(num))
            cell = Cell("date", d.isoformat())
        elif num is not None:
            cell = Cell("number", num)
    if f is not None and (f.text or "").strip():
        try:
            formula = F.normal(f.text)
            if cell is None:
                cell = Cell("text", "")
            cell.formula = formula
        except F.FormulaError:
            m = re.match(r"\s*_?x?l?f?n?\.?([A-Za-z.]+)\(", f.text or "")
            dropped.append(m.group(1).upper() if m else "formula")
    return cell


# --- Reading CSV -----------------------------------------------------------------------------

def decode_text(data):
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1")


def guess_separator(text):
    lines = [ln for ln in text.splitlines()[:20] if ln.strip()]
    best, score = ",", -1
    for sep in (";", "\t", ",", "|"):
        counts = [len(next(csv.reader([ln], delimiter=sep))) for ln in lines] if lines else [0]
        if min(counts) > 1 and len(set(counts)) <= 2:
            s = min(counts) * 10 - len(set(counts))
            if s > score:
                best, score = sep, s
    return best


def from_csv(data, name="Sheet1"):
    text = decode_text(data)
    sep = guess_separator(text)
    rows = list(csv.reader(io.StringIO(text), delimiter=sep))
    # A decimal comma: a ';' file, or values like 12,50 and no 1,234.56
    values = [v.strip() for row in rows[1:200] for v in row]
    decimal_comma = sep != "," and any(re.fullmatch(r"[-+]?[\d.]*\d,\d{1,2}(?!\d)\s*[€$£]?", v) for v in values)
    day_first = not any(re.fullmatch(r"\d{1,2}/(1[3-9]|2\d|3[01])/\d{2,4}", v) for v in values)
    book = Workbook()
    book.own = False
    sheet = Sheet(name[:31] or "Sheet1", header=False)
    n = 0
    for r, row in enumerate(rows[:MAX_ROWS_READ], 1):
        for c, v in enumerate(row[:MAX_COLS_READ], 1):
            if n >= MAX_CELLS:
                break
            if v.strip().startswith("="):
                cell = Cell("text", v.strip())  # a CSV's formula is text: nothing in a CSV is computed
            else:
                cell = parse_value(v, decimal_comma=decimal_comma, day_first=day_first)
            if cell is not None:
                sheet.put(r, c, cell)
                n += 1
    sheet.header = guess_header(sheet)
    book.sheets.append(sheet)
    return book


def load(path):
    """A Workbook from a file: .ods, .xlsx or .csv/.tsv; Unreadable with why."""
    ext = os.path.splitext(path)[1].lower()
    data = read_bytes(path)
    if ext == ".ods":
        return from_ods(data)
    if ext in (".xlsx", ".xlsm"):
        return from_xlsx(data)
    if ext in (".csv", ".tsv", ".txt"):
        return from_csv(data, os.path.splitext(os.path.basename(path))[0])
    raise Unreadable("the office reads .ods, .xlsx and .csv sheets; " + (ext or "this file") + " is not one")


def to_csv(sheet):
    rows, cols = sheet.size()
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    for r in range(1, rows + 1):
        w.writerow([csv_value(sheet.get(r, c)) for c in range(1, cols + 1)])
    return buf.getvalue()


def csv_value(cell):
    if cell is None:
        return ""
    if cell.kind in ("number", "money") and isinstance(cell.value, float):
        return show_number(round(cell.value, 10))
    v = shown(cell)
    return "'" + v if v[:1] in "=+-@" and cell.kind == "text" else v  # (a CSV opened elsewhere computes nothing)
