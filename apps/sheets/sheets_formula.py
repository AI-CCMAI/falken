"""Formulas of the Falken sheets: read, computed, written in ODF's syntax, moved with their rows.

The office computes a small set itself (docs: OFFICE-PLAN 2.2): + - * /, parentheses, comparisons
(for IF), cell and range references of the same sheet, and SUM, AVERAGE, MIN, MAX, COUNT, ROUND, IF.
Anything else is refused with that list, so a formula that would fetch something (WEBSERVICE, a link
to another file, DDE) is never computed: there is no code here that could fetch it.

A formula is kept as the user writes it ("=SUM(B2:B9)", "," or ";" between arguments) and written
in the file in ODF's own syntax ("of:=SUM([.B2:.B9])"), with its computed value beside it.
"""
import math
import re

FUNCTIONS = ("SUM", "AVERAGE", "MIN", "MAX", "COUNT", "ROUND", "IF")
AGGREGATES = ("SUM", "AVERAGE", "MIN", "MAX", "COUNT")
SUPPORTED = ("+ - * /, parentheses, comparisons (= <> < > <= >=), cell and range references of the same "
             "sheet (B2, B2:B9), and " + ", ".join(FUNCTIONS))
MAX_ROW = 100000
MAX_COL = 702  # ZZ
MAX_LEN = 1000


class FormulaError(ValueError):
    """A formula the office does not compute: the message says why, for the person."""


class Err(str):
    """A cell's error value (#DIV/0!, #VALUE!, #REF!, #CIRCULAR!)."""


# --- References ------------------------------------------------------------------------

def col_number(letters):
    n = 0
    for ch in letters.upper():
        n = n * 26 + ord(ch) - 64
    return n


def col_letters(n):
    s = ""
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


REF = re.compile(r"\$?([A-Za-z]{1,3})\$?([0-9]{1,7})$")


def parse_ref(text):
    """'B10' -> (10, 2); None if it is not a cell reference within the limits."""
    m = REF.match(text.strip())
    if not m:
        return None
    row, col = int(m.group(2)), col_number(m.group(1))
    if not (1 <= row <= MAX_ROW and 1 <= col <= MAX_COL):
        return None
    return row, col


def ref_name(row, col):
    return f"{col_letters(col)}{row}"


# --- Reading a formula -----------------------------------------------------------------

TOKEN = re.compile(r"""
    (?P<space>\s+)
  | (?P<num>\d+(?:\.\d+)?(?:[eE][+-]?\d+)?|\.\d+)
  | (?P<str>"(?:[^"]|"")*")
  | (?P<range>\$?[A-Za-z]{1,3}\$?\d{1,7}:\$?[A-Za-z]{1,3}\$?\d{1,7})(?![\w(.!])
  | (?P<ref>\$?[A-Za-z]{1,3}\$?\d{1,7})(?![\w(.!:])
  | (?P<func>[A-Za-z_][A-Za-z0-9_.]*)\s*\(
  | (?P<op><>|<=|>=|[-+*/^&=<>%(),;])
  """, re.X)


def tokens(text):
    out, i = [], 0
    while i < len(text):
        m = TOKEN.match(text, i)
        if not m:
            rest = text[i:i + 20]
            if re.match(r"[\w.$']+[.!]", rest) or rest.startswith(("[", "'")):
                raise FormulaError("references to another sheet or another file are not computed here; "
                                   "the office computes " + SUPPORTED)
            raise FormulaError(f"'{rest}' cannot be read in a formula; the office computes " + SUPPORTED)
        kind = m.lastgroup
        if kind != "space":
            out.append((kind, m.group(kind)))
        i = m.end()
    return out


class Parser:
    """Turns the tokens into a small tree: ('num', v) ('str', s) ('ref', r, c, absr, absc)
    ('range', a, b) ('call', NAME, [args]) ('bin', op, a, b) ('neg', a)."""

    def __init__(self, toks):
        self.toks, self.i = toks, 0

    def peek(self):
        return self.toks[self.i] if self.i < len(self.toks) else (None, None)

    def take(self):
        t = self.peek()
        self.i += 1
        return t

    def expect(self, value):
        k, v = self.take()
        if v != value:
            raise FormulaError(f"expected '{value}' in the formula")

    def parse(self):
        node = self.compare()
        if self.i != len(self.toks):
            raise FormulaError(f"'{self.peek()[1]}' is out of place in the formula")
        return node

    def compare(self):
        a = self.additive()
        while self.peek()[1] in ("=", "<>", "<", ">", "<=", ">="):
            op = self.take()[1]
            a = ("bin", op, a, self.additive())
        return a

    def additive(self):
        a = self.term()
        while self.peek()[1] in ("+", "-", "&"):
            op = self.take()[1]
            if op == "&":
                raise FormulaError("joining texts (&) is not computed here; the office computes " + SUPPORTED)
            a = ("bin", op, a, self.term())
        return a

    def term(self):
        a = self.unary()
        while self.peek()[1] in ("*", "/"):
            op = self.take()[1]
            a = ("bin", op, a, self.unary())
        return a

    def unary(self):
        if self.peek()[1] == "-":
            self.take()
            return ("neg", self.unary())
        if self.peek()[1] == "+":
            self.take()
            return self.unary()
        node = self.atom()
        if self.peek()[1] in ("^", "%"):
            raise FormulaError(f"'{self.peek()[1]}' is not computed here; the office computes " + SUPPORTED)
        return node

    def atom(self):
        kind, v = self.take()
        if kind == "num":
            return ("num", float(v))
        if kind == "str":
            return ("str", v[1:-1].replace('""', '"'))
        if kind == "ref":
            return ref_node(v)
        if kind == "range":
            a, b = v.split(":")
            ra, rb = ref_node(a), ref_node(b)
            # always top-left to bottom-right
            r1, r2 = sorted((ra, rb), key=lambda n: n[1])
            c1, c2 = sorted((ra, rb), key=lambda n: n[2])
            return ("range", ("ref", r1[1], c1[2], r1[3], c1[4]), ("ref", r2[1], c2[2], r2[3], c2[4]))
        if kind == "func":
            name = v.upper()
            if name not in FUNCTIONS:
                raise FormulaError(f"{name} is not computed here (nothing is fetched or run); the office computes "
                                   + SUPPORTED)
            args = []
            if self.peek()[1] != ")":
                while True:
                    args.append(self.compare())
                    if self.peek()[1] in (",", ";"):
                        self.take()
                        continue
                    break
            self.expect(")")
            check_arity(name, args)
            return ("call", name, args)
        if v == "(":
            node = self.compare()
            self.expect(")")
            return node
        if v is None:
            raise FormulaError("the formula ends too soon")
        raise FormulaError(f"'{v}' is out of place in the formula")


def check_arity(name, args):
    n = len(args)
    if name in AGGREGATES and n < 1:
        raise FormulaError(f"{name} needs at least one value or range")
    if name == "ROUND" and n not in (1, 2):
        raise FormulaError("ROUND takes a value and the number of decimals")
    if name == "IF" and n not in (2, 3):
        raise FormulaError("IF takes a condition, a value if true and, optionally, one if false")
    if name not in AGGREGATES:
        for a in args:
            if a[0] == "range":
                raise FormulaError(f"{name} does not take a range")


def ref_node(text):
    m = re.match(r"(\$?)([A-Za-z]{1,3})(\$?)(\d{1,7})$", text)
    row, col = int(m.group(4)), col_number(m.group(2))
    if not (1 <= row <= MAX_ROW and 1 <= col <= MAX_COL):
        raise FormulaError(f"{text} is outside the sheet")
    return ("ref", row, col, bool(m.group(3)), bool(m.group(1)))


def parse(formula):
    """The tree of a formula ('=SUM(B2:B9)', with or without '='); FormulaError if the office does not compute it."""
    text = str(formula).strip()
    if text.startswith("="):
        text = text[1:]
    if not text.strip():
        raise FormulaError("the formula is empty")
    if len(text) > MAX_LEN:
        raise FormulaError("the formula is too long")
    return Parser(tokens(text)).parse()


# --- Writing a formula -----------------------------------------------------------------

def show_num(v):
    return ("%.15g" % v) if v != int(v) or abs(v) >= 1e15 else str(int(v))


def ref_text(node, odf=False):
    _, row, col, absr, absc = node
    s = f"{'$' if absc else ''}{col_letters(col)}{'$' if absr else ''}{row}"
    return f".{s}" if odf else s


def text_of(node, odf=False):
    """The tree written back: as the user writes it, or in ODF's syntax."""
    kind = node[0]
    if kind == "num":
        return show_num(node[1])
    if kind == "str":
        return '"' + node[1].replace('"', '""') + '"'
    if kind == "ref":
        return f"[{ref_text(node, True)}]" if odf else ref_text(node)
    if kind == "range":
        if odf:
            return f"[{ref_text(node[1], True)}:{ref_text(node[2], True)}]"
        return f"{ref_text(node[1])}:{ref_text(node[2])}"
    if kind == "call":
        sep = ";" if odf else ","
        return f"{node[1]}(" + sep.join(text_of(a, odf) for a in node[2]) + ")"
    if kind == "neg":
        return "-" + text_of(node[1], odf)
    if kind == "bin":
        op = node[1]
        return wrap(node[2], op, odf, False) + op + wrap(node[3], op, odf, True)
    if kind == "err":
        return "#REF!"
    raise ValueError(kind)


PRECEDENCE = {"=": 0, "<>": 0, "<": 0, ">": 0, "<=": 0, ">=": 0, "+": 1, "-": 1, "*": 2, "/": 2}


def wrap(node, op, odf, right):
    s = text_of(node, odf)
    if node[0] == "bin":
        inner, outer = PRECEDENCE[node[1]], PRECEDENCE[op]
        if inner < outer or (right and inner == outer):
            return f"({s})"
    return s


def normal(formula):
    """A formula as it is kept: '=' and the user's syntax, in one spelling."""
    return "=" + text_of(parse(formula))


def to_odf(formula):
    return "of:=" + text_of(parse(formula), odf=True)


ODF_REF = re.compile(r"\[\.(\$?[A-Za-z]{1,3}\$?\d{1,7})(?::\.(\$?[A-Za-z]{1,3}\$?\d{1,7}))?\]")


def from_odf(text):
    """An ODF formula ('of:=SUM([.B2:.B9])') as the office keeps it ('=SUM(B2:B9)'); FormulaError if it is not
    one the office computes (another sheet, another file, a function it does not have)."""
    s = str(text)
    for prefix in ("of:", "msoxl:", "oooc:"):
        if s.startswith(prefix):
            s = s[len(prefix):]
            break
    s = s.strip()
    if s.startswith("="):
        s = s[1:]
    s = ODF_REF.sub(lambda m: m.group(1) + (":" + m.group(2) if m.group(2) else ""), s)
    if "[" in s or "]" in s:
        raise FormulaError("references to another sheet or another file are not computed here")
    return normal(s)


# --- References as rows move -----------------------------------------------------------

def refs_in(node):
    """Every reference node and range in a tree."""
    if node[0] in ("ref", "range"):
        yield node
    elif node[0] == "call":
        for a in node[2]:
            yield from refs_in(a)
    elif node[0] == "neg":
        yield from refs_in(node[1])
    elif node[0] == "bin":
        yield from refs_in(node[2])
        yield from refs_in(node[3])


def remap(node, fix):
    """The tree with each ref and range given to fix(node) -> node (or ('err',) when it is gone)."""
    kind = node[0]
    if kind in ("ref", "range"):
        return fix(node)
    if kind == "call":
        return ("call", node[1], [remap(a, fix) for a in node[2]])
    if kind == "neg":
        return ("neg", remap(node[1], fix))
    if kind == "bin":
        return ("bin", node[1], remap(node[2], fix), remap(node[3], fix))
    return node


def with_row(ref, row):
    return ("ref", row, ref[2], ref[3], ref[4])


def has_error(node):
    if node[0] == "err":
        return True
    if node[0] == "call":
        return any(has_error(a) for a in node[2])
    if node[0] == "neg":
        return has_error(node[1])
    if node[0] == "bin":
        return has_error(node[2]) or has_error(node[3])
    return False


def rows_inserted(formula, at, n, here):
    """The formula of a cell now in row `here` after n rows went in at row `at`: references at or below
    move down; a range the new rows go into or just after (a total's) grows to take them, when the formula
    is below it."""
    def fix(node):
        if node[0] == "ref":
            return with_row(node, node[1] + n) if node[1] >= at else node
        a, b = node[1], node[2]
        if a[1] <= at <= b[1] + 1 and here > b[1] + n:
            return ("range", a, with_row(b, b[1] + n))  # a total below its rows takes in the new ones
        a2 = with_row(a, a[1] + n) if a[1] >= at else a
        b2 = with_row(b, b[1] + n) if b[1] >= at else b
        return ("range", a2, b2)
    return "=" + text_of(remap(parse(formula), fix))


def rows_removed(formula, gone):
    """The formula after the rows in `gone` (a set) were taken out: a reference to one of them is an
    error (#REF!); a range shrinks, and is an error when nothing of it is left. None: the formula is gone."""
    gone = sorted(gone)

    def new_row(r):
        return r - sum(1 for g in gone if g < r)

    def fix(node):
        if node[0] == "ref":
            return ("err",) if node[1] in gone else with_row(node, new_row(node[1]))
        a, b = node[1], node[2]
        alive = [r for r in range(a[1], b[1] + 1) if r not in gone]
        if not alive:
            return ("err",)
        return ("range", with_row(a, new_row(alive[0])), with_row(b, new_row(alive[-1])))
    tree = remap(parse(formula), fix)
    if has_error(tree):
        return None
    return "=" + text_of(tree)


def row_moved(formula, old, new):
    """A row's formula after the row moved from `old` to `new` (a sort): its references to its own row
    follow it; the others stay."""
    def fix(node):
        if node[0] == "ref":
            return with_row(node, new) if node[1] == old and not node[3] else node
        a, b = node[1], node[2]
        if a[1] == b[1] == old and not a[3] and not b[3]:
            return ("range", with_row(a, new), with_row(b, new))
        return node
    return "=" + text_of(remap(parse(formula), fix))


def filled_down(formula, delta):
    """The formula copied delta rows down, as a spreadsheet fills it: relative references move."""
    def move(ref):
        return ref if ref[3] else with_row(ref, max(1, ref[1] + delta))

    def fix(node):
        if node[0] == "ref":
            return move(node)
        return ("range", move(node[1]), move(node[2]))
    return "=" + text_of(remap(parse(formula), fix))


def aggregate_of(formula):
    """(FUNCTION, column, first row, last row) when the formula is one aggregate of one range in one column
    (a total: '=SUM(C2:C9)'); else None."""
    try:
        node = parse(formula)
    except FormulaError:
        return None
    if node[0] == "call" and node[1] in AGGREGATES and len(node[2]) == 1 and node[2][0][0] == "range":
        a, b = node[2][0][1], node[2][0][2]
        if a[2] == b[2]:
            return node[1], a[2], a[1], b[1]
    return None


# --- Computing -------------------------------------------------------------------------

class Computer:
    """Computes the formulas of one sheet. `cells` maps (row, col) to a cell with .formula (or None) and
    .value (a number, a text, a date as 'YYYY-MM-DD', or None); a formula cell's value is set here."""

    def __init__(self, cells):
        self.cells = cells
        self.done = {}
        self.busy = set()

    def run(self):
        for key in sorted(k for k, c in self.cells.items() if c.formula):
            self.value_at(key)
        return self.done

    def value_at(self, key):
        cell = self.cells.get(key)
        if cell is None:
            return None
        if not cell.formula:
            return cell.number if cell.kind in ("number", "money") else cell.value
        if key in self.done:
            return self.done[key]
        if key in self.busy:
            return Err("#CIRCULAR!")
        self.busy.add(key)
        try:
            v = self.eval(parse(cell.formula))
        except FormulaError:
            v = Err("#NAME?")
        except (OverflowError, ValueError):
            v = Err("#NUM!")
        self.busy.discard(key)
        if isinstance(v, float) and (math.isinf(v) or math.isnan(v)):
            v = Err("#NUM!")
        self.done[key] = v
        return v

    def values(self, node):
        """The values a function argument stands for: a range gives each cell's (empty ones left out)."""
        if node[0] == "range":
            a, b = node[1], node[2]
            if (b[1] - a[1] + 1) * (b[2] - a[2] + 1) > 200000:
                return [Err("#NUM!")]
            out = []
            for (r, c) in sorted(self.cells):
                if a[1] <= r <= b[1] and a[2] <= c <= b[2]:
                    v = self.value_at((r, c))
                    if v is not None and v != "":
                        out.append(v)
            return out
        return [self.eval(node)]

    def numbers(self, args):
        out = []
        for a in args:
            direct = a[0] != "range"
            for v in self.values(a):
                if isinstance(v, Err):
                    raise Raised(v)
                if isinstance(v, float):
                    out.append(v)
                elif direct and isinstance(v, str) and v:
                    n = as_number(v)
                    if n is None:
                        raise Raised(Err("#VALUE!"))
                    out.append(n)
        return out

    def eval(self, node):
        try:
            return self._eval(node)
        except Raised as e:
            return e.err

    def _eval(self, node):
        kind = node[0]
        if kind == "num":
            return node[1]
        if kind == "str":
            return node[1]
        if kind == "ref":
            v = self.value_at((node[1], node[2]))
            return 0.0 if v is None else v
        if kind == "range":
            raise Raised(Err("#VALUE!"))
        if kind == "err":
            raise Raised(Err("#REF!"))
        if kind == "neg":
            return -self.num(self._eval(node[1]))
        if kind == "bin":
            op = node[1]
            a, b = self._eval(node[2]), self._eval(node[3])
            for v in (a, b):
                if isinstance(v, Err):
                    raise Raised(v)
            if op in PRECEDENCE and PRECEDENCE[op] == 0:
                return 1.0 if compare(op, a, b) else 0.0
            x, y = self.num(a), self.num(b)
            if op == "+":
                return x + y
            if op == "-":
                return x - y
            if op == "*":
                return x * y
            if y == 0:
                raise Raised(Err("#DIV/0!"))
            return x / y
        if kind == "call":
            name, args = node[1], node[2]
            if name == "IF":
                cond = self._eval(args[0])
                if isinstance(cond, Err):
                    raise Raised(cond)
                if truth(cond):
                    return self._eval(args[1])
                return self._eval(args[2]) if len(args) > 2 else 0.0
            if name == "ROUND":
                x = self.num(self._eval(args[0]))
                d = int(self.num(self._eval(args[1]))) if len(args) > 1 else 0
                f = 10.0 ** d
                return math.copysign(math.floor(abs(x) * f + 0.5 + 1e-9) / f, x)
            nums = self.numbers(args)
            if name == "SUM":
                return float(math.fsum(nums))
            if name == "COUNT":
                return float(len(nums))
            if name == "AVERAGE":
                if not nums:
                    raise Raised(Err("#DIV/0!"))
                return math.fsum(nums) / len(nums)
            if name == "MIN":
                return min(nums) if nums else 0.0
            if name == "MAX":
                return max(nums) if nums else 0.0
        raise Raised(Err("#VALUE!"))

    def num(self, v):
        if isinstance(v, Err):
            raise Raised(v)
        if isinstance(v, float):
            return v
        if v is None or v == "":
            return 0.0
        n = as_number(v)
        if n is None:
            raise Raised(Err("#VALUE!"))
        return n


class Raised(Exception):
    def __init__(self, err):
        super().__init__(err)
        self.err = err


def as_number(text):
    try:
        return float(str(text).strip())
    except ValueError:
        return None


def truth(v):
    if isinstance(v, float):
        return v != 0
    return str(v).strip().upper() in ("TRUE", "VERDADERO")


def compare(op, a, b):
    if isinstance(a, float) != isinstance(b, float):
        # a number is less than any text, as spreadsheets order them
        x, y = (0, 1) if isinstance(a, float) else (1, 0)
    elif isinstance(a, float):
        x, y = a, b
    else:
        x, y = str(a).casefold(), str(b).casefold()
    return {"=": x == y, "<>": x != y, "<": x < y, ">": x > y, "<=": x <= y, ">=": x >= y}[op]
