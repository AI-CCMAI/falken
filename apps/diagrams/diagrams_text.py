"""Diagrams: the description a model writes, read into a diagram and written back.

A description is a few short lines, one thing per line, with no coordinates:

    kind: flowchart              flowchart, tree (org chart), mindmap, sequence, network, timeline or graph
    direction: down              down, right, up or left (vertical = down, horizontal = right)
    (Start) -> [Check the order]
    [Check the order] -> {In stock?}
    In stock? -> [Ship it]: yes
    In stock? -> [Order more]: no
    group Warehouse: Check the order, Ship it

- A box is named by its words. The first time, its shape can be given with brackets: [box], (round), {decision},
  ((circle)), [(database)], [/data/], {{hexagon}}; or with a word: "Check the order (decision)". Later lines name it
  with its words alone.
- An arrow: A -> B, with a label after a colon (A -> B: yes) or between bars (A -->|yes| B). A -- B is a line with no
  arrow head, A <-> B points both ways, A ..> B is dashed. Several in one line: A -> B -> C.
- An org chart or a mind map can be an indented list: each line under the one it hangs from.
- A sequence diagram: Ana -> Server: log in, one message per line, in order; --> is an answer (dashed).
- A timeline: one line per moment, "2024: what happened".
- Groups: "group Name: A, B" or "group Name" ... "end"; colours: "color A: red".

Mermaid's way of writing (graph TD, A[Text] --> B{Text}, sequenceDiagram, mindmap, subgraph) is read too: a small
model has seen a great deal of it. Lines that mean nothing are kept apart and named in the answer, never guessed.
"""
import re
import unicodedata

KINDS = ("flowchart", "tree", "mindmap", "sequence", "network", "timeline", "graph")
KIND_WORDS = {
    "flowchart": "flowchart", "flow": "flowchart", "process": "flowchart", "flujo": "flowchart",
    "diagrama de flujo": "flowchart", "flujograma": "flowchart", "graph td": "flowchart",
    "tree": "tree", "org": "tree", "orgchart": "tree", "org chart": "tree", "organigram": "tree",
    "organization chart": "tree", "organisation chart": "tree", "hierarchy": "tree", "organigrama": "tree",
    "arbol": "tree", "jerarquia": "tree", "family tree": "tree",
    "mindmap": "mindmap", "mind map": "mindmap", "mapa mental": "mindmap", "mapa conceptual": "mindmap",
    "sequence": "sequence", "sequencediagram": "sequence", "sequence diagram": "sequence", "secuencia": "sequence",
    "diagrama de secuencia": "sequence",
    "network": "network", "architecture": "network", "red": "network", "arquitectura": "network",
    "infrastructure": "network", "system": "network",
    "timeline": "timeline", "time line": "timeline", "cronologia": "timeline", "linea de tiempo": "timeline",
    "linea temporal": "timeline", "history": "timeline",
    "graph": "graph", "diagram": "graph", "boxes": "graph", "grafo": "graph", "diagrama": "graph",
}
DIRECTIONS = ("down", "right", "up", "left")
DIRECTION_WORDS = {
    "down": "down", "vertical": "down", "top-down": "down", "top down": "down", "tb": "down", "td": "down",
    "top to bottom": "down", "abajo": "down", "hacia abajo": "down",
    "right": "right", "horizontal": "right", "lr": "right", "left to right": "right", "left-right": "right",
    "derecha": "right", "hacia la derecha": "right",
    "up": "up", "bt": "up", "bottom to top": "up", "arriba": "up", "hacia arriba": "up",
    "left": "left", "rl": "left", "right to left": "left", "izquierda": "left", "hacia la izquierda": "left",
}
SHAPES = ("box", "round", "decision", "circle", "database", "data", "hexagon", "note", "text")
SHAPE_WORDS = {
    "box": "box", "rectangle": "box", "rect": "box", "step": "box", "process": "box", "caja": "box",
    "round": "round", "rounded": "round", "start": "round", "end": "round", "terminal": "round", "oval": "round",
    "pill": "round", "redondeada": "round", "inicio": "round", "fin": "round",
    "decision": "decision", "diamond": "decision", "rhombus": "decision", "question": "decision",
    "condition": "decision", "decisión": "decision", "rombo": "decision", "pregunta": "decision",
    "circle": "circle", "círculo": "circle", "circulo": "circle", "ellipse": "circle",
    "database": "database", "db": "database", "cylinder": "database", "storage": "database", "base de datos": "database",
    "data": "data", "input": "data", "output": "data", "io": "data", "parallelogram": "data", "datos": "data",
    "hexagon": "hexagon", "hexágono": "hexagon", "hexagono": "hexagon", "preparation": "hexagon",
    "note": "note", "nota": "note", "comment": "note", "text": "text", "texto": "text", "label": "text",
}
COLOURS = {
    "blue": ("#dae8fc", "#6c8ebf"), "green": ("#d5e8d4", "#82b366"), "red": ("#f8cecc", "#b85450"),
    "yellow": ("#fff2cc", "#d6b656"), "orange": ("#ffe6cc", "#d79b00"), "purple": ("#e1d5e7", "#9673a6"),
    "grey": ("#f5f5f5", "#666666"), "white": ("#ffffff", "#333333"), "pink": ("#fad9e6", "#c2185b"),
    "teal": ("#d0f0ee", "#2a9d8f"),
}
COLOUR_WORDS = {"gray": "grey", "azul": "blue", "verde": "green", "rojo": "red", "roja": "red", "amarillo": "yellow",
                "amarilla": "yellow", "naranja": "orange", "morado": "purple", "morada": "purple", "violeta": "purple",
                "lila": "purple", "gris": "grey", "blanco": "white", "blanca": "white", "rosa": "pink",
                "turquesa": "teal", "cyan": "teal", "violet": "purple"}

MAX_NODES = 150
MAX_EDGES = 300
MAX_LABEL = 200
MAX_TEXT = 20000

# Arrows, longest first: (spelling, dashed, heads)  heads: end, both, none, start
ARROWS = [
    ("<-.->", True, "both"), ("<-->", False, "both"), ("<==>", False, "both"), ("<->", False, "both"),
    ("<=>", False, "both"), ("-.->", True, "end"), ("-->>", True, "end"), ("--x", False, "end"), ("-.-", True, "none"),
    ("--->", False, "end"), ("-->", False, "end"), ("==>", False, "end"), ("->>", False, "end"), ("---", False, "none"),
    ("<--", False, "start"), ("..>", True, "end"), ("->", False, "end"), ("=>", False, "end"), ("<-", False, "start"),
    ("--", False, "none"), ("→", False, "end"), ("⟶", False, "end"), ("↔", False, "both"), ("←", False, "start"),
]
OPEN = {"(": ")", "[": "]", "{": "}"}


class DescriptionError(ValueError):
    pass


class TooBig(DescriptionError):
    """A description past the limits: refused whole, never cut."""


def fold(text):
    t = unicodedata.normalize("NFKD", str(text).casefold())
    return " ".join("".join(c for c in t if not unicodedata.combining(c)).split())


def clean_label(text):
    t = str(text).replace("\\n", "\n").replace("<br>", "\n").replace("<br/>", "\n").replace("<br />", "\n")
    t = "".join(c for c in t if c == "\n" or (unicodedata.category(c)[0] != "C"))
    lines = [" ".join(line.split()) for line in t.split("\n")]
    t = "\n".join(line for line in lines if line)
    if len(t) >= 2 and t[0] == t[-1] and t[0] in "\"'`":
        t = t[1:-1].strip()
    return t[:MAX_LABEL]


def kind_of(word):
    return KIND_WORDS.get(fold(word).replace("_", " ").strip(" .")) if word else None


def direction_of(word):
    return DIRECTION_WORDS.get(fold(word).replace("_", " ").strip(" ."))


def colour_of(word):
    w = fold(word).strip(" .")
    w = COLOUR_WORDS.get(w, w)
    if w in COLOURS:
        return w
    if re.fullmatch(r"#[0-9a-f]{6}", w):
        return w
    if re.fullmatch(r"#[0-9a-f]{3}", w):
        return "#" + "".join(c * 2 for c in w[1:])
    return None


class Node:
    __slots__ = ("key", "label", "shape", "color", "group", "when")

    def __init__(self, key, label, shape=None, color=None, group=None, when=None):
        self.key, self.label, self.shape, self.color, self.group, self.when = key, label, shape, color, group, when

    def as_dict(self):
        return {k: getattr(self, k) for k in self.__slots__ if getattr(self, k) is not None}


class Edge:
    __slots__ = ("src", "dst", "label", "dashed", "heads")

    def __init__(self, src, dst, label="", dashed=False, heads="end"):
        self.src, self.dst, self.label, self.dashed, self.heads = src, dst, label, dashed, heads

    def as_dict(self):
        return {"src": self.src, "dst": self.dst, "label": self.label, "dashed": self.dashed, "heads": self.heads}


def check_limits(dg):
    """Before a diagram is laid out and written: what parse refuses, counted again (a change can add arrows: taking
    a hub out joins every arrow in to every arrow out)."""
    if len(dg.nodes) > MAX_NODES:
        raise TooBig(f"more than {MAX_NODES} boxes")
    if len(dg.edges) > MAX_EDGES:
        raise TooBig(f"more than {MAX_EDGES} arrows")


class Diagram:
    limited = True   # diagram_of turns it off: a file from draw.io may have more boxes, and is still read
    """A diagram as its description says it: nodes in the order they were named, edges in order (a sequence
    diagram's messages are its edges, a timeline's moments its nodes), groups with their members."""

    def __init__(self, kind=None, direction=None):
        self.kind = kind
        self.direction = direction
        self.nodes = {}        # key -> Node, in order
        self.edges = []
        self.groups = []       # [name, [keys]]
        self.ignored = []      # lines that meant nothing

    # --- nodes ---
    def find(self, said):
        """The key of the node the words name, or None: its key, its label, then its label's start or words."""
        f = fold(clean_label(said))
        if not f:
            return None
        if f in self.nodes:
            return f
        for k, n in self.nodes.items():
            if fold(n.label) == f or (n.when and fold(n.when) == f) or (n.when and fold(f"{n.when}: {n.label}") == f):
                return k
        words = f.split()
        hits = [k for k, n in self.nodes.items() if all(w in fold(n.label + " " + (n.when or "")).split() for w in words)]
        if len(hits) == 1:
            return hits[0]
        hits = [k for k, n in self.nodes.items() if f in fold(n.label + " " + (n.when or ""))]
        return hits[0] if len(hits) == 1 else None

    def matches(self, said):
        """Every node the words could name (for a question back when there are several)."""
        f = fold(clean_label(said))
        return [k for k, n in self.nodes.items() if f and f in fold(n.label + " " + (n.when or ""))]

    def new_key(self, label):
        base = fold(label) or "box"
        key, n = base, 2
        while key in self.nodes:
            key, n = f"{base} ({n})", n + 1
        return key

    def add_node(self, label, shape=None, key=None, group=None, when=None):
        label = clean_label(label)
        if not label and not when:
            raise DescriptionError("a box with no words")
        if self.limited and len(self.nodes) >= MAX_NODES:
            raise TooBig(f"more than {MAX_NODES} boxes")
        key = key or self.new_key(label or when)
        node = Node(key, label, shape, None, group, when)
        self.nodes[key] = node
        return key

    def node(self, text, group=None, create=True):
        """The key of the node a piece of a line names, made if it is new; its shape is set when given."""
        ref, label, shape = parse_ref(text)
        if ref is None and label is None:
            raise DescriptionError(f"no box in '{text.strip()}'")
        key = None
        if ref is not None:
            fr = fold(ref)
            key = fr if fr in self.nodes else (self.find_exact(ref) if label is None else None)
            if key is None:
                if not create:
                    return None
                key = self.add_node(label if label is not None else ref, shape, key=self.unique(fr))
                if group:
                    self.set_group(key, group)
                return key
        else:
            key = self.find_exact(label)
            if key is None:
                if not create:
                    return None
                key = self.add_node(label, shape)
                if group:
                    self.set_group(key, group)
                return key
        n = self.nodes[key]
        if shape:
            n.shape = shape
        if label is not None and ref is not None and label != n.label and label:
            n.label = clean_label(label)
        if group and not n.group:
            self.set_group(key, group)
        return key

    def unique(self, key):
        k, n = key, 2
        while k in self.nodes:
            k, n = f"{key} ({n})", n + 1
        return k

    def find_exact(self, label):
        f = fold(clean_label(label))
        if f in self.nodes:
            return f
        return next((k for k, n in self.nodes.items() if fold(n.label) == f), None)

    def add_edge(self, a, b, label="", dashed=False, heads="end"):
        if self.limited and len(self.edges) >= MAX_EDGES:
            raise TooBig(f"more than {MAX_EDGES} arrows")
        if heads == "start":
            a, b, heads = b, a, "end"
        e = Edge(a, b, clean_label(label), dashed, heads)
        self.edges.append(e)
        return e

    def group_of(self, name, create=True):
        f = fold(name)
        for g in self.groups:
            if fold(g[0]) == f:
                return g
        if not create:
            return None
        g = [clean_label(name), []]
        self.groups.append(g)
        return g

    def set_group(self, key, name):
        for g in self.groups:
            if key in g[1]:
                g[1].remove(key)
        self.nodes[key].group = None
        if name:
            g = self.group_of(name)
            g[1].append(key)
            self.nodes[key].group = g[0]

    def remove_node(self, key, bridge=True):
        """Takes a node out with its arrows; in a chain (A -> X -> B) A is joined to B."""
        ins = [e for e in self.edges if e.dst == key and e.src != key]
        outs = [e for e in self.edges if e.src == key and e.dst != key]
        self.edges = [e for e in self.edges if key not in (e.src, e.dst)]
        if bridge and self.kind not in ("sequence", "timeline") and ins and outs:
            for i in ins:
                for o in outs:
                    if not any(e.src == i.src and e.dst == o.dst for e in self.edges):
                        self.edges.append(Edge(i.src, o.dst, o.label or i.label, o.dashed and i.dashed, o.heads))
        for g in self.groups:
            if key in g[1]:
                g[1].remove(key)
        del self.nodes[key]

    def rename(self, key, label):
        """New words for a node; returns its key (made again from the words when it was made from them)."""
        n = self.nodes[key]
        old = n.label
        if self.kind == "timeline" and ":" in label:
            when, _, what = label.partition(":")
            n.when, n.label = clean_label(when), clean_label(what)
        else:
            n.label = clean_label(label)
        new = fold(n.label)
        if new and key == fold(old) and new not in self.nodes:
            self.rekey(key, new)
            return new
        return key

    def rekey(self, old, new):
        nodes = {}
        for k, n in self.nodes.items():
            if k == old:
                n.key = new
                nodes[new] = n
            else:
                nodes[k] = n
        self.nodes = nodes
        for e in self.edges:
            e.src = new if e.src == old else e.src
            e.dst = new if e.dst == old else e.dst
        for g in self.groups:
            g[1] = [new if k == old else k for k in g[1]]

    def roots(self):
        has_in = {e.dst for e in self.edges if e.src != e.dst}
        return [k for k in self.nodes if k not in has_in]

    def is_forest(self):
        parents = {}
        for e in self.edges:
            if e.src == e.dst or e.dst in parents:
                return False
            parents[e.dst] = e.src
        for k in self.nodes:   # no cycle
            seen, c = set(), k
            while c in parents:
                if c in seen:
                    return False
                seen.add(c)
                c = parents[c]
        return True

    def guess_kind(self):
        if self.kind:
            return self.kind
        if self._looks_sequence:
            return "sequence"
        if not self.edges and any(n.when for n in self.nodes.values()):
            return "timeline"
        if self.groups:
            return "network"
        if any(n.shape == "decision" for n in self.nodes.values()):
            return "flowchart"
        if self._outline and self.is_forest():
            return "tree"
        return "flowchart" if self.edges else "graph"

    _looks_sequence = False
    _outline = False

    def as_dict(self):
        return {"kind": self.kind, "direction": self.direction,
                "nodes": [n.as_dict() for n in self.nodes.values()], "edges": [e.as_dict() for e in self.edges],
                "groups": [[g[0], list(g[1])] for g in self.groups]}

    @classmethod
    def from_dict(cls, d):
        dg = cls(d.get("kind"), d.get("direction"))
        for n in d.get("nodes", []):
            dg.nodes[n["key"]] = Node(n["key"], n.get("label", ""), n.get("shape"), n.get("color"), n.get("group"),
                                      n.get("when"))
        for e in d.get("edges", []):
            if e["src"] in dg.nodes and e["dst"] in dg.nodes:
                dg.edges.append(Edge(e["src"], e["dst"], e.get("label", ""), bool(e.get("dashed")),
                                     e.get("heads", "end")))
        dg.groups = [[g[0], [k for k in g[1] if k in dg.nodes]] for g in d.get("groups", [])]
        return dg


# --- Reading one piece of a line ------------------------------------------------------------

BRACKETS = [  # (open, close, shape), longest first
    ("((", "))", "circle"), ("[(", ")]", "database"), ("[/", "/]", "data"), ("[\\", "\\]", "data"),
    ("{{", "}}", "hexagon"), ("[[", "]]", "box"), ("([", "])", "round"), (">", "]", "note"),
    ("[", "]", "box"), ("(", ")", "round"), ("{", "}", "decision"),
]


def parse_ref(text):
    """(reference, label, shape) of a piece: 'A[Start]' -> ('A', 'Start', 'box'); '[Start]' -> (None, 'Start', 'box');
    'Check stock (decision)' -> (None, 'Check stock', 'decision'); 'Start' -> ('Start', None, None)."""
    t = re.sub(r":::[\w-]+$", "", text.strip()).strip()
    t = re.sub(r"^[-*+•]\s+", "", t)
    if not t:
        return None, None, None
    for op, cl, shape in BRACKETS:
        m = re.fullmatch(r"([\w.-]*?)" + re.escape(op) + r"(.*)" + re.escape(cl), t, re.S)
        if m and balanced(m.group(2)) and m.group(2).strip():
            return m.group(1) or None, clean_label(m.group(2)), shape
    m = re.fullmatch(r"(.+?)\s*[\(\[]\s*(?:shape\s*[:=]\s*)?([\w ]+?)\s*[\)\]]", t)
    if m and fold(m.group(2)) in SHAPE_WORDS:
        return None, clean_label(m.group(1)), SHAPE_WORDS[fold(m.group(2))]
    return clean_label(t), None, None


def balanced(s):
    depth = 0
    for c in s:
        if c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
            if depth < 0:
                return False
    return depth == 0


def split_arrows(line):
    """[piece, (arrow, label), piece, ...] of a line, arrows looked for outside brackets and quotes."""
    out, cur, i, depth, quote = [], [], 0, 0, None
    n = len(line)
    while i < n:
        c = line[i]
        if quote:
            cur.append(c)
            if c == quote:
                quote = None
            i += 1
            continue
        if c == '"' and depth == 0 and not "".join(cur).strip():
            quote = c
            cur.append(c)
            i += 1
            continue
        if c in "([{":
            depth += 1
        elif c in ")]}":
            depth = max(depth - 1, 0)
        if depth == 0:
            hit = None
            for spelling, dashed, heads in ARROWS:
                if line.startswith(spelling, i):
                    hit = (spelling, dashed, heads)
                    break
            if hit and hit[0] in ("--", "<-", "<--", "--x") and i + len(hit[0]) < n and line[i + len(hit[0])].isalnum() \
                    and i > 0 and line[i - 1].isalnum():
                hit = None   # a hyphenated word: check--in
            if hit and hit[0] == "->" and i > 0 and line[i - 1] == "<":
                hit = None
            if hit:
                spelling, dashed, heads = hit
                j = i + len(spelling)
                label = ""
                if spelling == "--":
                    # 'A -- yes --> B': a label inside the arrow
                    m = re.match(r"\s*([^-<>|]+?)\s*(-->|-\.->|---|==>|->)", line[j:])
                    if m:
                        label = m.group(1)
                        spelling2 = m.group(2)
                        dashed, heads = {"-->": (False, "end"), "-.->": (True, "end"), "---": (False, "none"),
                                         "==>": (False, "end"), "->": (False, "end")}[spelling2]
                        j += m.end()
                m = re.match(r"\s*\|([^|]*)\|", line[j:])
                if m:
                    label = m.group(1)
                    j += m.end()
                out.append("".join(cur))
                out.append((spelling, dashed, heads, label.strip()))
                cur = []
                i = j
                continue
        cur.append(c)
        i += 1
    out.append("".join(cur))
    return out


def tail_label(piece):
    """'B: yes' -> ('B', 'yes'): the label after the last colon outside brackets."""
    depth, cut = 0, -1
    for i, c in enumerate(piece):
        if c in "([{":
            depth += 1
        elif c in ")]}":
            depth = max(depth - 1, 0)
        elif c == ":" and depth == 0 and (i + 1 == len(piece) or piece[i + 1] in " \t"):
            cut = i
            break
    if cut < 0:
        return piece, ""
    return piece[:cut], piece[cut + 1:].strip()


HEADER = re.compile(r"^\s*(kind|type|direction|layout|orientation|title|tipo|direccion|dirección|titulo|título)\s*[:=]\s*(.+?)\s*$", re.I)
MERMAID = re.compile(r"^\s*(graph|flowchart)\s*(TD|TB|BT|LR|RL)?\s*;?\s*$", re.I)
GROUP = re.compile(r"^\s*(?:group|subgraph|grupo|cluster|zone|zona)\s+(.+?)\s*$", re.I)
COLOR = re.compile(r"^\s*(?:colou?r|style|estilo)\s+(?:(\S+)\s+fill\s*:\s*(#[0-9a-fA-F]{3,6})\b.*|(.+?)\s*[:=]\s*([#\w]+))\s*;?\s*$", re.I)
PARTICIPANT = re.compile(r"^\s*(?:participant|actor|participante)\s+(.+?)(?:\s+as\s+(.+?))?\s*$", re.I)
SKIP = re.compile(r"^\s*(```.*|%%.*|//.*|#.*|end|fin|end\s+group|endgroup|section\s.*|note\s.*|loop\s.*|alt\s.*|else.*|"
                  r"opt\s.*|activate\s.*|deactivate\s.*|autonumber.*|classDef\s.*|class\s.*|linkStyle\s.*|click\s.*)\s*$", re.I)
TIMELINE = re.compile(r"^\s*(?:[-*+•]\s*)?([^:>\[\]{}()]{1,40}?)\s*:\s+(.+?)\s*$")
ORDERED = re.compile(r"^\s*(?:\d+[.)]|[-*+•])\s+")


def parse(text, into=None, kind=None, direction=None):
    """A Diagram from a description (or the lines added to `into`). Returns (diagram, new node keys)."""
    text = str(text or "")
    if len(text) > MAX_TEXT:
        raise TooBig(f"the description is longer than {MAX_TEXT} characters")
    dg = into or Diagram()
    if kind:
        dg.kind = kind
    if direction:
        dg.direction = direction
    before = set(dg.nodes)
    lines = text.replace("\r\n", "\n").replace("\r", "\n").replace("\t", "    ").split("\n")
    # (a description written on one line with ';' between statements, as Mermaid allows)
    if len([ln for ln in lines if ln.strip()]) == 1 and ";" in lines[0]:
        lines = [p for p in lines[0].split(";")]
    has_arrows = any(len(split_arrows(ln)) > 1 for ln in lines if not HEADER.match(ln))
    group_stack = []
    outline = []           # (indent, key) for indented lists
    for raw in lines:
        line = raw.rstrip()
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip())
        s = line.strip()
        m = HEADER.match(s)
        if m:
            key, value = fold(m.group(1)), m.group(2)
            if key in ("kind", "type", "tipo"):
                k = kind_of(value)
                if k:
                    dg.kind = k
                else:
                    dg.ignored.append(s)
            elif key in ("direction", "layout", "orientation", "direccion"):
                d = direction_of(value)
                if d:
                    dg.direction = d
                else:
                    dg.ignored.append(s)
            # (a title line is the diagram's title, given apart: left out)
            continue
        m = MERMAID.match(s)
        if m:
            dg.kind = dg.kind or "flowchart"
            if m.group(2):
                dg.direction = direction_of(m.group(2))
            continue
        low = fold(s)
        if low in ("sequencediagram", "sequence diagram"):
            dg.kind = "sequence"
            continue
        if low in ("mindmap", "timeline", "mind map"):
            dg.kind = kind_of(low)
            continue
        if low.startswith("title ") and dg.kind in ("timeline", "sequence", "mindmap"):
            continue
        if fold(s) in ("end", "fin", "end group", "endgroup", "}"):
            if group_stack:
                group_stack.pop()
            continue
        m = PARTICIPANT.match(s)
        if m:
            dg.kind = dg.kind or "sequence"
            ref, alias = m.group(1), m.group(2)
            if alias:
                k = dg.find_exact(ref) or dg.find_exact(alias)
                if k is None:
                    dg.add_node(alias, key=dg.unique(fold(ref)))
            else:
                dg.node(ref)
            continue
        m = GROUP.match(s)
        if m and len(split_arrows(s)) == 1 and (indent == 0 or group_stack or ":" in m.group(1)):
            name, _, members = m.group(1).partition(":")
            name = re.sub(r"^[\w-]+\s*\[(.*)\]$", r"\1", name.strip()).strip(' "')
            if members.strip():
                g = dg.group_of(name)
                for piece in re.split(r",|;|\band\b|\by\b", members):
                    if piece.strip():
                        k = dg.node(piece)
                        dg.set_group(k, g[0])
            else:
                group_stack.append(dg.group_of(name)[0])
            continue
        m = COLOR.match(s)
        if m and len(split_arrows(s)) == 1 and colour_of(m.group(2) or m.group(4)):
            who = m.group(1) or m.group(3)
            k = dg.find_exact(who) or dg.find(who)
            if k:
                dg.nodes[k].color = colour_of(m.group(2) or m.group(4))
            else:
                dg.ignored.append(s)
            continue
        if SKIP.match(s):
            continue
        group = group_stack[-1] if group_stack else None
        pieces = split_arrows(s)
        if len(pieces) > 1:
            if any(isinstance(p, tuple) and p[0] in ("->>", "-->>") for p in pieces):
                dg._looks_sequence = True
            try:
                keys, labels = [], []
                last_piece, end_label = tail_label(pieces[-1])
                texts = [p for p in pieces[0::2]]
                texts[-1] = last_piece
                if not all(t.strip() for t in texts):
                    raise DescriptionError("an arrow with nothing at one end")
                for t in texts:
                    targets = [x for x in re.split(r"\s+&\s+", t) if x.strip()]
                    keys.append([dg.node(x, group) for x in targets])
                arrows = pieces[1::2]
                for i, (spelling, dashed, heads, label) in enumerate(arrows):
                    if i == len(arrows) - 1 and end_label and not label:
                        label = end_label
                    if dg.kind == "sequence" and spelling in ("-->", "--->"):
                        dashed = True
                    for a in keys[i]:
                        for b in keys[i + 1]:
                            dg.add_edge(a, b, label, dashed, heads)
                for ks in keys:
                    for k in ks:
                        if group and not dg.nodes[k].group:
                            dg.set_group(k, group)
            except TooBig:
                raise
            except DescriptionError:
                dg.ignored.append(s)
            outline = []
            continue
        # A line with no arrow: a box on its own, a moment of a timeline, or a line of an indented list
        m = TIMELINE.match(s)
        if m and (dg.kind == "timeline" or (dg.kind is None and not has_arrows and re.search(r"\d", m.group(1)))):
            dg.kind = dg.kind or ("timeline" if not has_arrows else None)
            if dg.kind == "timeline":
                when, what = clean_label(m.group(1)), clean_label(m.group(2))
                key = dg.add_node(what or when, key=dg.new_key(f"{when} {what}"), when=when)
                continue
        if dg.kind == "timeline":
            dg.add_node(s.lstrip("-*+• ").strip())
            continue
        try:
            body = ORDERED.sub("", s)
            k = dg.node(body, group)
        except TooBig:
            raise
        except DescriptionError:
            dg.ignored.append(s)
            continue
        if group and not dg.nodes[k].group:
            dg.set_group(k, group)
        if not group and (dg.kind in ("tree", "mindmap") or (dg.kind is None and not has_arrows)):
            while outline and outline[-1][0] >= indent:
                outline.pop()
            if outline and outline[-1][1] != k and not any(e.src == outline[-1][1] and e.dst == k for e in dg.edges):
                dg.add_edge(outline[-1][1], k)
                dg._outline = True
            outline.append((indent, k))
    new = [k for k in dg.nodes if k not in before]
    return dg, new


# --- Writing a diagram back as its description ------------------------------------------------

RISKY = re.compile(r"->|<-|--|=>|[:\[\]{}()|&;\"]|^\s*[-*+#]|^\s*(group|end|color|colour|style|kind|direction|"
                   r"participant|subgraph)\b", re.I)
SHAPE_BRACKETS = {"box": ("[", "]"), "round": ("(", ")"), "decision": ("{", "}"), "circle": ("((", "))"),
                  "database": ("[(", ")]"), "data": ("[/", "/]"), "hexagon": ("{{", "}}"), "note": (">", "]")}


def spelled(dg, key, declared):
    """How a node is written in a line: its words, with its shape the first time; id[words] when the words alone
    would not find it again (two boxes with the same words, a Mermaid id). Returns the text; may give the node a
    key that can be written."""
    n = dg.nodes[key]
    label = n.label.replace("\n", "\\n")
    plain = fold(n.label) == key and dg.find_exact(n.label) == key
    shape = n.shape if n.shape in SHAPE_BRACKETS else None
    risky = bool(RISKY.search(label)) or any(c in label for c in "[](){}")
    if plain:
        if key in declared:
            return spelled_shape(label, shape or "box") if risky else label
        declared.add(key)
        if shape:
            return spelled_shape(label, shape)
        if risky:
            return spelled_shape(label, "box")
        return label + " (text)" if n.shape == "text" else label
    ref = key
    if not re.fullmatch(r"[A-Za-z_][\w.-]*", key) or dg.find_exact(key) not in (None, key):
        base = re.sub(r"[^\w]+", "_", key).strip("_") or "n"
        base = base if re.match(r"[A-Za-z_]", base) else "n" + base
        ref, i = base, 2
        while ref in dg.nodes or any(fold(m.label) == fold(ref) for m in dg.nodes.values()):
            ref, i = f"{base}{i}", i + 1
        dg.rekey(key, ref)
    if ref in declared:
        return ref
    declared.add(ref)
    return ref + spelled_shape(label, shape or "box")


def spelled_shape(label, shape):
    op, cl = SHAPE_BRACKETS.get(shape, ("[", "]"))
    if any(c in label for c in '[](){}|"'):
        return op + '"' + label.replace('"', "'") + '"' + cl
    return op + label + cl


def arrow_of(e, kind):
    if e.heads == "both":
        return "<-.->" if e.dashed else "<->"
    if e.heads == "none":
        return "-.-" if e.dashed else "--"
    if kind == "sequence":
        return "-->" if e.dashed else "->"
    return "..>" if e.dashed else "->"


def to_text(dg):
    """The description of a diagram, in the form `parse` reads back to the same diagram."""
    kind = dg.kind or dg.guess_kind()
    out = [f"kind: {kind}"]
    if dg.direction and kind not in ("mindmap", "sequence"):
        out.append(f"direction: {dg.direction}")
    declared = set()
    if kind == "timeline":
        for n in dg.nodes.values():
            when = (n.when or "").replace(":", " ").strip()
            out.append(f"{when}: {n.label}" if when else n.label)
        return "\n".join(out)
    if kind == "sequence":
        for k, n in list(dg.nodes.items()):
            if fold(n.label) == k:
                out.append(f"participant {n.label}")
            else:
                ref = k if re.fullmatch(r"[\w.-]+", k) else re.sub(r"[^\w]+", "_", k).strip("_") or "p"
                if ref != k:
                    dg.rekey(k, ref)
                out.append(f"participant {ref} as {n.label}")
            declared.add(n.key)
        for e in dg.edges:
            label = e.label.replace("\n", " ")
            out.append(f"{spelled(dg, e.src, declared)} {arrow_of(e, kind)} {spelled(dg, e.dst, declared)}"
                       + (f": {label}" if label else ""))
        return "\n".join(out)
    if kind in ("tree", "mindmap") and dg.is_forest() and not dg.groups and all(
            e.heads == "end" and not e.dashed and not e.label for e in dg.edges):
        children = {}
        for e in dg.edges:
            children.setdefault(e.src, []).append(e.dst)

        def walk(k, depth):
            out.append("  " * depth + spelled(dg, k, declared))
            for c in children.get(k, []):
                walk(c, depth + 1)
        for r in dg.roots():
            walk(r, 0)
        colours(dg, out, declared)
        return "\n".join(out)
    for g in dg.groups:
        if not g[1]:
            continue
        out.append(f"group {g[0]}")
        for k in g[1]:
            out.append("  " + spelled(dg, k, declared))
        out.append("end")
    linked = {e.src for e in dg.edges} | {e.dst for e in dg.edges}
    for k in dg.nodes:
        if k not in linked and k not in declared:
            out.append(spelled(dg, k, declared))
    for e in dg.edges:
        a = spelled(dg, e.src, declared)
        b = spelled(dg, e.dst, declared)
        label = e.label.replace("\n", " ")
        out.append(f"{a} {arrow_of(e, kind)} {b}" + (f": {label}" if label else ""))
    colours(dg, out, declared)
    return "\n".join(out)


def colours(dg, out, declared):
    for k, n in dg.nodes.items():
        if n.color:
            out.append(f"color {spelled(dg, k, declared)}: {n.color}")
