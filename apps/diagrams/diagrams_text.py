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

import diagrams_kinds as K
from falken import draw as _draw


def text_width(text, size, bold=False):
    """The width of a line of text in the drawing's units, measured with the system's TrueType font (falken.ttf,
    DejaVu Sans) as the office applications measure theirs."""
    return _draw.measure(text, size, bold)


def font(bold=False):
    """The system's TrueType font (falken.ttf), or None when there is none."""
    return _draw.font(bold)

KINDS = ("flowchart", "tree", "mindmap", "sequence", "network", "timeline", "graph", "infrastructure", "c4", "class",
         "usecase", "state", "activity", "component")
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
    "system": "network",
    "infrastructure": "infrastructure", "infraestructura": "infrastructure", "infra": "infrastructure",
    "system infrastructure": "infrastructure", "infraestructura de sistemas": "infrastructure",
    "network diagram": "infrastructure", "diagrama de red": "infrastructure", "esquema de red": "infrastructure",
    "c4": "c4", "c4 context": "c4", "c4 container": "c4", "c4 component": "c4", "system context": "c4",
    "context": "c4", "contexto": "c4", "c4 contexto": "c4", "c4 contenedores": "c4", "c4context": "c4",
    "c4container": "c4", "c4component": "c4", "container diagram": "c4", "diagrama de contenedores": "c4",
    "class": "class", "classdiagram": "class", "class diagram": "class", "clases": "class",
    "diagrama de clases": "class", "uml class": "class",
    "usecase": "usecase", "use case": "usecase", "use cases": "usecase", "use case diagram": "usecase",
    "casos de uso": "usecase", "caso de uso": "usecase", "diagrama de casos de uso": "usecase",
    "state": "state", "statediagram": "state", "statediagram-v2": "state", "state machine": "state",
    "state diagram": "state", "estados": "state", "maquina de estados": "state", "diagrama de estados": "state",
    "activity": "activity", "activity diagram": "activity", "actividad": "activity", "actividades": "activity",
    "diagrama de actividad": "activity", "diagrama de actividades": "activity",
    "component": "component", "components": "component", "component diagram": "component",
    "componentes": "component", "diagrama de componentes": "component", "deployment": "component",
    "deployment diagram": "component", "despliegue": "component", "diagrama de despliegue": "component",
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
MAX_GROUPS = 150
MAX_GROUP_DEPTH = 8

# Arrows, longest first: (spelling, dashed, heads)  heads: end, both, none, start
ARROWS = [
    ("<-.->", True, "both"), ("<-->", False, "both"), ("<==>", False, "both"), ("<->", False, "both"),
    ("<=>", False, "both"), ("-.->", True, "end"), ("-->>", True, "end"), ("--x", False, "end"), ("-.-", True, "none"),
    ("--->", False, "end"), ("-->", False, "end"), ("==>", False, "end"), ("->>", False, "end"), ("---", False, "none"),
    ("<--", False, "start"), ("..>", True, "end"), ("->", False, "end"), ("=>", False, "end"), ("<-", False, "start"),
    ("--", False, "none"), (".>", True, "end"), ("<.", True, "start"), ("→", False, "end"), ("⟶", False, "end"), ("↔", False, "both"), ("←", False, "start"),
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
    """A box. shape: a shape (box, round...) or a type, '@' and its name (@server, @c4.person, @uml.class). extra:
    what some types say besides their words: desc (a description), tech (a technology), attrs and methods (a
    class's compartments)."""
    __slots__ = ("key", "label", "shape", "color", "group", "when", "extra")

    def __init__(self, key, label, shape=None, color=None, group=None, when=None, extra=None):
        self.key, self.label, self.shape, self.color, self.group, self.when = key, label, shape, color, group, when
        self.extra = extra or {}

    @property
    def type(self):
        return self.shape[1:] if self.shape and self.shape.startswith("@") else None

    def as_dict(self):
        return {k: getattr(self, k) for k in self.__slots__ if getattr(self, k) not in (None, {})}


class Edge:
    """An arrow. rel: what a UML or C4 line means (inherit, implement, assoc, compose, aggregate, depend, include,
    extend); ends: the words at its two ends (a multiplicity: '1', '0..*')."""
    __slots__ = ("src", "dst", "label", "dashed", "heads", "rel", "ends")

    def __init__(self, src, dst, label="", dashed=False, heads="end", rel=None, ends=None):
        self.src, self.dst, self.label, self.dashed, self.heads = src, dst, label, dashed, heads
        self.rel, self.ends = rel, ends

    def as_dict(self):
        d = {"src": self.src, "dst": self.dst, "label": self.label, "dashed": self.dashed, "heads": self.heads}
        if self.rel:
            d["rel"] = self.rel
        if self.ends:
            d["ends"] = list(self.ends)
        return d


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
        self.group_info = {}   # group name -> {"parent": the group it is in, "kind": zone, boundary, lane...}
        self.events = []       # a sequence diagram's frames, notes and activations: (messages before it, item)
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
        node = Node(key, label, None, None, group, when)
        self.set_shape(node, shape)
        self.nodes[key] = node
        return key

    def set_shape(self, n, shape):
        """A shape or '@type' (with ':technology' after it, a C4 container's)."""
        if not shape:
            return
        if shape.startswith("@") and ":" in shape:
            shape, tech = shape.split(":", 1)
            if tech.strip():
                n.extra["tech"] = clean_label(tech)
        n.shape = shape

    def node(self, text, group=None, create=True):
        """The key of the node a piece of a line names, made if it is new; its shape is set when given."""
        ref, label, shape = parse_ref(text, self.kind)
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
            self.set_shape(n, shape)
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

    def add_edge(self, a, b, label="", dashed=False, heads="end", rel=None, ends=None):
        if self.limited and len(self.edges) >= MAX_EDGES:
            raise TooBig(f"more than {MAX_EDGES} arrows")
        if heads == "start":
            a, b, heads = b, a, "end"
            ends = (ends[1], ends[0]) if ends else None
        e = Edge(a, b, clean_label(label), dashed, heads, rel, ends if ends and any(ends) else None)
        self.edges.append(e)
        return e

    def group_of(self, name, create=True):
        f = fold(name)
        for g in self.groups:
            if fold(g[0]) == f:
                return g
        if not create:
            return None
        if len(self.groups) >= MAX_GROUPS:
            raise TooBig(f"more than {MAX_GROUPS} groups")
        g = [clean_label(name), []]
        self.groups.append(g)
        return g

    def group_parent(self, name):
        return (self.group_info.get(name) or {}).get("parent")

    def group_chain(self, name):
        """The groups a group is in, its own parent first (a loop is cut where it closes)."""
        out, p = [], self.group_parent(name)
        while p is not None and p not in out and p != name and len(out) <= len(self.groups):
            out.append(p)
            p = self.group_parent(p)
        return out

    def nest(self, name, parent):
        """Puts a group inside another: refused (DescriptionError) when it would close a loop (the parent is in
        it) or go deeper than MAX_GROUP_DEPTH."""
        if parent == name or name in self.group_chain(parent):
            raise DescriptionError(f"'{name}' cannot be inside '{parent}': '{parent}' is inside it")
        if len(self.group_chain(parent)) + 1 >= MAX_GROUP_DEPTH:
            raise DescriptionError(f"groups nested more than {MAX_GROUP_DEPTH} deep")
        self.group_info.setdefault(name, {})["parent"] = parent

    def group_kind(self, name):
        return (self.group_info.get(name) or {}).get("kind")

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
        if self.kind == "sequence":
            self.events = [(min(at, len(self.edges)), item) for at, item in self.events
                           if key not in (item.get("who") or [])]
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
        types = {n.type for n in self.nodes.values() if n.type}
        rels = {e.rel for e in self.edges if e.rel}
        kinds = {K.KIND_OF_TYPE.get(t) for t in types}
        if types & {"uml.class", "uml.interface", "uml.abstract", "uml.enum"} or rels & {"inherit", "implement",
                                                                                          "compose", "aggregate"}:
            return "class"
        if "uml.usecase" in types:
            return "usecase"
        if types & {"uml.action", "uml.fork", "uml.join", "uml.merge"} or any(
                i.get("kind") == "lane" for i in self.group_info.values()):
            return "activity"
        if "state" in kinds or "uml.state" in types:
            return "state"
        if "c4" in kinds:
            return "c4"
        if "component" in kinds:
            return "component"
        if "infrastructure" in kinds:
            return "infrastructure"
        if "uml.actor" in types:
            return "sequence"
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
                "groups": [[g[0], list(g[1])] for g in self.groups], "group_info": dict(self.group_info),
                "events": [[at, item] for at, item in self.events]}

    @classmethod
    def from_dict(cls, d):
        dg = cls(d.get("kind"), d.get("direction"))
        for n in d.get("nodes", []):
            dg.nodes[n["key"]] = Node(n["key"], n.get("label", ""), n.get("shape"), n.get("color"), n.get("group"),
                                      n.get("when"), n.get("extra"))
        for e in d.get("edges", []):
            if e["src"] in dg.nodes and e["dst"] in dg.nodes:
                dg.edges.append(Edge(e["src"], e["dst"], e.get("label", ""), bool(e.get("dashed")),
                                     e.get("heads", "end"), e.get("rel"), tuple(e["ends"]) if e.get("ends") else None))
        dg.groups = [[g[0], [k for k in g[1] if k in dg.nodes]] for g in d.get("groups", [])]
        dg.group_info = dict(d.get("group_info") or {})
        dg.events = [(at, item) for at, item in d.get("events") or []]
        return dg


# --- Reading one piece of a line ------------------------------------------------------------

BRACKETS = [  # (open, close, shape), longest first
    ("((", "))", "circle"), ("[(", ")]", "database"), ("[/", "/]", "data"), ("[\\", "\\]", "data"),
    ("{{", "}}", "hexagon"), ("[[", "]]", "box"), ("([", "])", "round"), (">", "]", "note"),
    ("[", "]", "box"), ("(", ")", "round"), ("{", "}", "decision"),
]


# Types read in a diagram of another kind: what each stands for there
REMAP = {
    "infrastructure": {"c4.container": "container", "c4.person": "user", "c4.external_person": "user",
                       "c4.system": "server", "c4.external_system": "internet", "c4.database": "database",
                       "c4.component": "server", "uml.node": "server", "uml.actor": "user",
                       "uml.component": "server", "uml.artifact": "storage"},
    "c4": {"database": "c4.database", "storage": "c4.database", "user": "c4.person", "web": "c4.container",
           "container": "c4.container", "server": "c4.container", "internet": "c4.external_system",
           "uml.actor": "c4.person", "uml.component": "c4.component", "queue": "c4.container",
           "cache": "c4.database", "mail": "c4.external_system", "phone": "c4.container", "laptop": "c4.container"},
    "usecase": {"c4.person": "uml.actor", "user": "uml.actor", "c4.external_person": "uml.actor"},
    "component": {"c4.component": "uml.component", "c4.container": "uml.component", "server": "uml.node",
                  "vm": "uml.node", "container": "uml.node", "database": "uml.artifact", "storage": "uml.artifact",
                  "c4.database": "uml.artifact", "c4.system": "uml.component"},
    "state": {"uml.action": "uml.state"},
    "activity": {"uml.state": "uml.action"},
    "sequence": {"c4.person": "uml.actor", "user": "uml.actor"},
}


def settle_types(dg):
    """Each box's type read for the diagram's kind (said, or the one most of its types belong to)."""
    kind = dg.kind
    if not kind:
        votes = {}
        for n in dg.nodes.values():
            k = K.KIND_OF_TYPE.get(n.type)
            if k:
                votes[k] = votes.get(k, 0) + 1
        kind = max(votes, key=votes.get) if votes else None
        if votes.get("infrastructure") and votes.get("c4") and votes["infrastructure"] >= votes["c4"]:
            kind = "infrastructure"
        if "uml.actor" in {n.type for n in dg.nodes.values()} and any(
                n.shape == "round" for n in dg.nodes.values()):
            kind = "usecase"
    default = {"class": "uml.class", "state": "uml.state", "activity": "uml.action"}.get(kind)
    for n in dg.nodes.values():
        if kind == "c4" and not n.type and n.shape in (None, "box", "round"):
            n.shape = "@" + c4_guess(n)
        if kind == "usecase" and n.shape == "round":
            n.shape = "@uml.usecase"
        elif kind == "activity" and n.shape == "decision":
            n.shape = "@uml.decision"
        elif kind in ("state", "activity") and n.shape == "round" and fold(n.label) in ("start", "inicio"):
            n.shape = "@uml.initial"
        elif kind in ("state", "activity") and n.shape == "round" and fold(n.label) in ("end", "fin", "stop"):
            n.shape = "@uml.final"
        elif default and not n.type and n.shape in (None, "box", "round") and not n.when:
            n.shape = "@" + default
    for n in dg.nodes.values():
        t = REMAP.get(kind, {}).get(n.type)
        if t:
            n.shape = "@" + t


def c4_heading(name, desc):
    """What a C4 'Name: text' line is when it is no element: 'note' ('Note: ...'), 'heading' ('Legend:', 'Nivel 1:',
    an address, a comment), else None."""
    words = re.findall(r"\w+", fold(name))
    if words and words[0] in ("note", "notes", "nota", "notas"):
        return "note"
    if not words or words[0] in C4_NOT_NAMES or desc.lstrip().startswith("//") or "//" in name:
        return "heading"
    return None


def c4_guess(n):
    """The C4 type of an element written with no type: a person when its name or what it does names people, an
    external system when what it does says external, else a software system."""
    name = set(re.findall(r"\w+", fold(n.label)))
    desc = fold(n.extra.get("desc", ""))
    first = re.findall(r"\w+", desc)[:1]
    if not name & C4_SYSTEM_WORDS and (name & C4_PERSON_WORDS or (first and first[0] in C4_PERSON_WORDS)):
        return "c4.person"
    if c4_external(fold(n.label)) or c4_external(desc):
        return "c4.external_system"
    return "c4.system"


def type_shape(word, kind=None):
    """'@type' (and ':technology') of what is in a box's brackets ('server', 'container: Java'), or None."""
    w = word.strip()
    head, colon, tech = w.partition(":")
    t = K.type_of(head, kind)
    if t is None and not colon:
        return None
    if t is None:
        return None
    return "@" + t + (":" + tech.strip() if colon and tech.strip() else "")


def parse_ref(text, kind=None):
    """(reference, label, shape) of a piece: 'A[Start]' -> ('A', 'Start', 'box'); '[Start]' -> (None, 'Start', 'box');
    'Check stock (decision)' -> (None, 'Check stock', 'decision'); 'web1 [server]' -> (None, 'web1', '@server');
    'Start' -> ('Start', None, None)."""
    t = re.sub(r":::[\w-]+$", "", text.strip()).strip()
    t = re.sub(r"^[-*+•]\s+", "", t)
    if not t:
        return None, None, None
    lb = last_bracket(t)
    ts = type_shape(lb[1], kind) if lb else None
    if ts:
        return None, clean_label(lb[0]), ts
    if kind in ("usecase",) and re.fullmatch(r"\((?!\()(.+)\)", t):
        return None, clean_label(t[1:-1]), "@uml.usecase"
    for op, cl, shape in BRACKETS:
        m = re.fullmatch(r"([\w.-]*?)" + re.escape(op) + r"(.*)" + re.escape(cl), t, re.S)
        if m and balanced(m.group(2)) and m.group(2).strip():
            return m.group(1) or None, clean_label(m.group(2)), shape
    i = max(t.rfind("["), t.rfind("(")) if t[-1:] in (")", "]") else -1
    if i > 0:
        word = re.sub(r"^\s*shape\s*[:=]\s*", "", t[i + 1:-1])
        if re.fullmatch(r"[\w ]+", word) and fold(word) in SHAPE_WORDS and t[:i].strip():
            return None, clean_label(t[:i]), SHAPE_WORDS[fold(word)]
    return clean_label(t), None, None


HEADING_MARK = re.compile(r"(?i)\b(diagram|diagrama|chart|uml|c4|machine|maquina|cases|casos)\b")


def heading_kind(line):
    """The kind a first line names when it is a heading ('class diagram', 'Diagrama de clases:', 'C4 context',
    'casos de uso'), else None: such a line is no box."""
    s = line.strip().rstrip(":.").strip()
    if not s or len(s) > 60 or len(split_arrows(s)) > 1 or any(c in s for c in "[](){}|;"):
        return None
    f = fold(s)
    k = kind_of(f)
    if k is None:
        f2 = re.sub(r"\b(uml|diagram|diagrama|de|del|a|an|the|el|un|una)\b", " ", f)
        k = kind_of(" ".join(f2.split())) if f2.strip() else None
    if k and (HEADING_MARK.search(fold(s)) or len(f.split()) >= 2):
        return k
    return None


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
            for spelling, rel, left in K.ARROW_REL:
                if line.startswith(spelling, i) and (spelling[0] not in "o." or i == 0 or line[i - 1] == " ") and \
                        (spelling[-1] not in "o." or i + len(spelling) >= n or line[i + len(spelling)] == " "):
                    hit = (spelling, rel in ("implement", "depend"), "start" if left else "end", rel)
                    if spelling == "..":
                        hit = ("..", True, "none")   # (PlantUML: a dotted line, no head)
                    break
            for spelling, dashed, heads in ([] if hit else ARROWS):
                if line.startswith(spelling, i):
                    hit = (spelling, dashed, heads)
                    if line.startswith(("+", "-"), i + len(spelling)) and spelling in ("->>", "-->>"):
                        hit = (spelling + line[i + len(spelling)], dashed, heads)
                    break
            if hit and hit[0] in ("--", "<-", "<--", "--x") and i + len(hit[0]) < n and line[i + len(hit[0])].isalnum() \
                    and i > 0 and line[i - 1].isalnum():
                hit = None   # a hyphenated word: check--in
            if hit and hit[0] == "->" and i > 0 and line[i - 1] == "<":
                hit = None
            if hit:
                spelling, dashed, heads = hit[:3]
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
                out.append((spelling, dashed, heads, label.strip()) + ((hit[3],) if len(hit) > 3 else ()))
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
GROUP_HARD = ("group", "subgraph", "grupo", "cluster", "zone", "zona", "boundary", "frontera", "lane", "swimlane",
              "carril", "subnet", "subred", "vpc", "region", "dmz", "vlan", "datacenter", "system_boundary",
              "container_boundary", "enterprise_boundary", "boundary_", "deployment_node", "deployment_node_l",
              "deployment_node_r", "node_l", "node_r")
GROUP_SOFT = ("network", "cloud", "nube", "office", "oficina", "site", "sede", "lan", "segment", "segmento",
              "server", "servidor", "node", "nodo", "system", "sistema", "rectangle", "package", "paquete",
              "namespace", "device", "dispositivo", "data center", "datacentre", "centro de datos", "cpd",
              "partition", "particion", "calle", "red", "aws", "azure", "on premise", "execution environment")
GROUP = re.compile(r"^\s*(?P<word>" + "|".join(re.escape(w) for w in sorted(GROUP_HARD + GROUP_SOFT, key=len,
                                                                             reverse=True))
                   + r")(?:\s+|(?=\())(?P<rest>.+?)\s*$", re.I)
COLOR = re.compile(r"^\s*(?:colou?r|style|estilo)\s+(?:(\S+)\s+fill\s*:\s*(#[0-9a-fA-F]{3,6})\b.*|(.+?)\s*[:=]\s*([#\w]+))\s*;?\s*$", re.I)
PARTICIPANT = re.compile(r"^\s*(?P<word>participant|participante|actor)\s+(?P<ref>.+?)(?:\s+as\s+(?P<alias>.+?))?\s*$",
                         re.I)
USECASE = re.compile(r"^\s*(?:usecase|use case|caso de uso)\s+(?P<ref>.+?)(?:\s+as\s+(?P<alias>.+?))?\s*$", re.I)
CLASS = re.compile(r"^\s*(?P<word>abstract\s+class|abstract|class|clase\s+abstracta|clase|interface|interfaz|enum)\s+"
                   r"(?P<name>[^{}:]+?)\s*(?:<<\s*(?P<stereo>\w+)\s*>>)?\s*(?P<open>\{)?\s*(?:\}\s*)?$", re.I)
# A class with its members between braces on the same line, 'Customer { +id: int, +name: str }' or 'class A { a; b }',
# or a bare 'Customer {' opening a block in a class diagram (demo of 8 Dec 2026: the 35B wrote each class on one line
# with no 'class' word, and each became a box named with the whole line)
CLASS_WORDS = ("abstract class", "clase abstracta", "abstract", "class", "clase", "interface", "interfaz", "enum")
NOT_IN_NAME = set("{}:;,()[]<>|")


def class_line(s):
    """(word, name, stereotype, members or None) of 'Customer { +id: int, +name: str }', 'class A { a; b }',
    'class A <<interface>> {' or 'Customer {', else None. Read by finding the braces, not with a pattern that
    backtracks: linear in the line."""
    t = s.strip()
    i = t.find("{")
    if i <= 0 or t.count("{") != 1 or t.count("}") > 1 or (t.count("}") == 1 and not t.endswith("}")) or (
            t.count("}") == 0 and not t.endswith("{")):
        return None
    body = t[i + 1:-1] if t.endswith("}") else None
    head, stereo = t[:i].strip(), None
    if head.endswith(">>") and "<<" in head:
        j = head.rfind("<<")
        stereo, head = head[j + 2:-2].strip(), head[:j].strip()
        if not re.fullmatch(r"\w{1,30}", stereo):
            return None
    word = None
    low = " ".join(head.lower().split())
    for w in CLASS_WORDS:
        if low.startswith(w + " "):
            word, head = w, " ".join(head.split())[len(w):].strip()
            break
    if not head or any(c in NOT_IN_NAME for c in head):
        return None
    return word, head, stereo, body


MEMBERISH = re.compile(r"(?:^|[,;]\s*)[+\-#~]\s*\w|\w\s*:\s*\w|\w\(")
STEREO = re.compile(r"^\s*<<\s*(interface|abstract|enumeration|enum)\s*>>\s*(.+?)\s*$", re.I)
MEMBER = re.compile(r"^\s*(?P<cls>[\w.-]+)\s*:\s*(?P<member>[+\-#~].+|.+\(.*\).*)\s*$")
STATE = re.compile(r"^\s*(?:state|estado)\s+(?:\"(?P<long>[^\"]+)\"\s+as\s+)?(?P<name>[^{}]+?)\s*\{?\s*$", re.I)
FRAME = re.compile(r"^\s*(?P<word>alt|opt|loop|par|critical|break|else|and)\b\s*(?P<label>.*?)\s*$", re.I)
NOTE = re.compile(r"^\s*note\s+(?P<where>left of|right of|over|a la izquierda de|a la derecha de|sobre)\s+"
                  r"(?P<who>[^:]+?)\s*:\s*(?P<text>.+?)\s*$", re.I)
ACTIVATE = re.compile(r"^\s*(?P<word>activate|deactivate|activar|desactivar)\s+(?P<who>.+?)\s*$", re.I)
LANE_BAR = re.compile(r"^\s*\|(?P<name>[^|]+)\|\s*$")
def element_parts(s):
    """(name, type, description) of 'name [type]: description' (round brackets too), or None. Read by finding the
    brackets, not with a backtracking pattern: linear in the line."""
    s = s.strip()
    i = next((k for k, c in enumerate(s) if c in "[()]"), -1)
    if i <= 0 or s[i] not in "[(" or not s[i - 1].isspace():
        return None
    j = next((k for k in range(i + 1, len(s)) if s[k] in "[()]"), -1)
    if j < 0 or s[j] not in ")]":
        return None
    name, kind, rest = s[:i].strip(), s[i + 1:j].strip(), s[j + 1:].strip()
    if not name or not kind:
        return None
    if rest and (not rest.startswith(":") or not rest[1:].strip()):
        return None
    return name, kind, rest[1:].strip() if rest else None


def last_bracket(t):
    """(words, what is in the last brackets) of 'words [type]' / 'words (type)', the brackets at the very end and
    with no bracket inside, a space before them; else None. Linear (rfind), never a backtracking pattern."""
    if not t or t[-1] not in ")]":
        return None
    i = max(t.rfind("["), t.rfind("("))
    if i <= 0 or not t[i - 1].isspace():
        return None
    inner = t[i + 1:-1]
    if any(c in inner for c in "[]()") or not inner.strip() or not t[:i].strip():
        return None
    return t[:i].strip(), inner.strip()
SKIP = re.compile(r"^\s*(```.*|%%.*|//.*|#.*|@startuml.*|@enduml|end\s+group|endgroup|section\s.*|"
                  r"autonumber.*|classDef\s.*|linkStyle\s.*|click\s.*|skinparam.*|hide\s.*|"
                  r"left to right direction|top to bottom direction|!.*)\s*$", re.I)
TIMELINE = re.compile(r"^\s*(?:[-*+•]\s*)?([^:>\[\]{}()]{1,40}?)\s*:\s+(.+?)\s*$")
ORDERED = re.compile(r"^\s*(?:\d+[.)]|[-*+•])\s+")
PLANT_ACTION = re.compile(r"^\s*:(.+);\s*$")
C4_CALL = re.compile(r"^\s*(?P<fn>[A-Za-z]\w{0,40})\s*\((?P<args>.*)\)\s*$")
C4_FN = {"person": "c4.person", "person_ext": "c4.external_person", "system": "c4.system",
         "system_ext": "c4.external_system", "systemdb": "c4.system", "systemdb_ext": "c4.external_system",
         "systemqueue": "c4.system", "systemqueue_ext": "c4.external_system",
         "container": "c4.container", "container_ext": "c4.container", "containerdb": "c4.database",
         "containerdb_ext": "c4.database", "containerqueue": "c4.container", "containerqueue_ext": "c4.container",
         "component": "c4.component", "component_ext": "c4.component", "componentdb": "c4.component",
         "componentdb_ext": "c4.component", "componentqueue": "c4.component", "componentqueue_ext": "c4.component"}
BOUNDARY_LEVEL = {"system_boundary": "system", "container_boundary": "container", "enterprise_boundary": "enterprise"}
C4_REL = re.compile(r"(?i)(bi)?rel(?:_(\w+))?")
# A C4 element with what it does and no type: '[Customer]: books tables', '- Customer: books tables'
C4_LINE = re.compile(r"^\s*(?:[-*+•]\s*)?(?:\[(?P<bname>[^\[\]]{1,80})\]|(?P<pname>[^:\[\]{}()|]{1,60}?))\s*:\s*"
                     r"(?P<desc>\S.*?)\s*$")
C4_PERSON_WORDS = set("""person persona personas people gente user users usuario usuarios usuaria usuarias customer
customers cliente clientes client clients staff personal empleado empleados empleada empleadas employee employees
administrador administradora administradores admin admins administrator operator operador operadores manager
gerente gerentes encargado encargados member members socio socios patient patients paciente pacientes student
students estudiante estudiantes alumno alumnos visitor visitors visitante visitantes buyer buyers comprador
compradores seller sellers vendedor vendedores waiter waiters camarero camareros doctor doctores medico medicos
teacher teachers profesor profesores driver drivers conductor conductores repartidor repartidores agent agents
agente agentes guest guests huesped huespedes invitado invitados actor actores""".split())
C4_EXTERNAL = re.compile(r"(?<![\w-])(?:extern\w*|third[ -]party|de terceros|de fuera)")
C4_NOT = {"no", "not", "isn", "nor", "ni", "sin", "without", "never", "nunca"}


def c4_external(text):
    """Does the text call it external ('servicio externo', 'a third-party API'), and not 'no es externo', 'not
    an external one'? 'extern' as the start of a whole word."""
    for m in C4_EXTERNAL.finditer(text):
        if not set(re.findall(r"\w+", text[:m.start()])[-3:]) & C4_NOT:
            return True
    return False
# A word of a system wins over a person's: 'Customer DB', 'User service', 'Portal de clientes' are systems
C4_SYSTEM_WORDS = set("""system systems sistema sistemas service services servicio servicios api apis app apps
application aplicacion portal panel db database databases bd base gateway pasarela server servers servidor
servidores platform plataforma web backend frontend""".split())
# 'Name: text' lines of a C4 diagram that are not elements (the [Name]: form always is one)
C4_NOT_NAMES = set("""note notes nota notas legend leyenda level nivel objective objetivo objetivos context contexto
scope alcance description descripcion key summary resumen relations relaciones relationships elements elementos
title titulo actors actores systems sistemas people personas""".split())


def c4_args(text):
    """The arguments of a C4-PlantUML call: 'api, "API", "Java", "Does things"' -> ['api', 'API', 'Java', ...]."""
    out, cur, q = [], [], False
    for c in text:
        if c == '"':
            q = not q
            continue
        if c == "," and not q:
            out.append("".join(cur).strip())
            cur = []
            continue
        cur.append(c)
    out.append("".join(cur).strip())
    return [a for a in out if not a.startswith("$")]   # ($tags="x", $link=...: options, not words)


def split_members(body):
    """The members of a class written on one line, between ';' or ',' (a comma inside a method's brackets or a
    generic's <> stays): '+id: int, +pay(a, b)' -> ['+id: int', '+pay(a, b)']."""
    out, cur, depth = [], [], 0
    for c in body:
        if c in "(<[":
            depth += 1
        elif c in ")>]" and depth:
            depth -= 1
        if c in ",;" and depth == 0:
            out.append("".join(cur))
            cur = []
            continue
        cur.append(c)
    out.append("".join(cur))
    return [m.strip() for m in out if m.strip()]


def members_of(lines):
    """A class's compartments from its member lines: (attributes, methods)."""
    attrs, methods = [], []
    for m in lines:
        m = clean_label(m.strip().rstrip(";,"))
        if not m or m in ("--", "..", "__", "=="):
            continue
        (methods if "(" in m else attrs).append(m)
    return attrs, methods


def add_members(n, attrs, methods):
    if attrs:
        n.extra.setdefault("attrs", []).extend(attrs)
    if methods:
        n.extra.setdefault("methods", []).extend(methods)


def class_type(word, stereo=None):
    w = fold(word)
    st = fold(stereo or "")
    if st in ("interface", "interfaz") or w in ("interface", "interfaz"):
        return "@uml.interface"
    if st == "abstract" or w.startswith("abstract") or "abstracta" in w:
        return "@uml.abstract"
    if st in ("enum", "enumeration") or w == "enum":
        return "@uml.enum"
    return "@uml.class"


def split_ends(left, right):
    """'A "1" ' and ' "*" B' -> ('A', '1', '*', 'B'): the multiplicities written in quotes beside an arrow."""
    many = r'"([^"]{1,20})"'
    a = re.fullmatch(r'(.*?\S)\s+' + many + r'\s*', left, re.S)
    b = re.fullmatch(r'\s*' + many + r'\s+([\w"].*)', right, re.S)   # ('"End" [final]' is a box, not an end)
    return (a.group(1) if a else left, a.group(2).strip() if a else "", b.group(1).strip() if b else "",
            b.group(2) if b else right)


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
    if len([ln for ln in lines if ln.strip()]) == 1 and ";" in lines[0] and not PLANT_ACTION.match(lines[0]) \
            and not class_line(lines[0]):
        lines = [p for p in lines[0].split(";")]
    if any(PLANT_ACTION.match(ln) for ln in lines):
        parse_activity(lines, dg)
        settle_types(dg)
        return dg, [k for k in dg.nodes if k not in before]
    first = next((i for i, ln in enumerate(lines) if ln.strip()), None)
    if first is not None and heading_kind(lines[first]):
        dg.kind = dg.kind or heading_kind(lines[first])
        lines = lines[first + 1:]
    has_arrows = any(len(split_arrows(ln)) > 1 for ln in lines if not HEADER.match(ln))
    ends = []

    def arrow_ends():
        """The folded words at the ends of the description's arrows (read once, when a C4 'Name: text' line asks)."""
        if not ends:
            ends.append(set())
            for ln in lines:
                pieces = split_arrows(ln) if not HEADER.match(ln) else []
                if len(pieces) > 1:
                    texts = pieces[0::2]
                    texts[-1] = tail_label(texts[-1])[0]
                    for t in texts:
                        ref, label, _ = parse_ref(t, dg.kind)
                        for x in (ref, label):
                            if x:
                                ends[0].add(fold(x))
        return ends[0]
    group_stack = []       # open group blocks
    frames = []            # open frames of a sequence diagram (alt, loop...)
    lane = None            # PlantUML's |Lane| lines
    class_open = None      # [key, member lines] of a class block
    outline = []           # (indent, key) for indented lists
    for raw in lines:
        line = raw.rstrip()
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip())
        s = line.strip()
        if class_open is not None:
            if s.startswith("}"):
                n = dg.nodes[class_open[0]]
                for m in list(class_open[1]):
                    st = re.fullmatch(r"<<\s*(\w+)\s*>>|«\s*(\w+)\s*»", m.strip())
                    if st:
                        n.shape = class_type("", st.group(1) or st.group(2))
                        class_open[1].remove(m)
                attrs, methods = members_of(class_open[1])
                add_members(n, attrs, methods)
                class_open = None
            else:
                class_open[1].append(s)
            continue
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
        if low in ("mindmap", "timeline", "mind map", "classdiagram", "statediagram", "statediagram-v2",
                   "c4context", "c4container", "c4component", "c4deployment", "usecasediagram"):
            dg.kind = kind_of(low) or ("c4" if low.startswith("c4") else "usecase")
            continue
        if low.startswith("title ") and len(split_arrows(s)) == 1:
            continue   # (PlantUML's and Mermaid's title line: the title is given apart)
        if low in ("end", "fin", "end group", "endgroup", "}", "end box", "endbox"):
            if frames and not (group_stack and dg.kind != "sequence"):
                frames.pop()
                dg.events.append((len(dg.edges), {"end": True}))
            elif group_stack:
                group_stack.pop()
            continue
        if SKIP.match(s):
            continue
        # --- a sequence diagram's frames, notes and activations
        m = FRAME.match(s)
        if m and (dg.kind == "sequence" or dg._looks_sequence or frames) and len(split_arrows(s)) == 1:
            word = fold(m.group("word"))
            if word in ("else", "and"):
                if frames:
                    dg.events.append((len(dg.edges), {"else": clean_label(m.group("label"))}))
                    continue
            else:
                frames.append(word)
                dg.events.append((len(dg.edges), {"frame": word, "label": clean_label(m.group("label"))}))
                continue
        m = NOTE.match(s)
        if m:
            who = [dg.node(w) for w in re.split(r"\s*,\s*", m.group("who")) if w.strip()]
            where = {"left of": "left", "a la izquierda de": "left", "right of": "right",
                     "a la derecha de": "right"}.get(fold(m.group("where")), "over")
            if dg.kind in ("sequence", None) and (dg.kind == "sequence" or dg._looks_sequence or dg.edges):
                dg.events.append((len(dg.edges), {"note": clean_label(m.group("text")), "where": where, "who": who}))
            else:
                k = dg.add_node(m.group("text"), "note")
                for w in who:
                    dg.add_edge(k, w, dashed=True, heads="none")
            continue
        m = ACTIVATE.match(s)
        if m:
            on = fold(m.group("word")) in ("activate", "activar")
            dg.events.append((len(dg.edges), {"activate" if on else "deactivate": dg.node(m.group("who"))}))
            continue
        m = PARTICIPANT.match(s)
        if m:
            actor = fold(m.group("word")) == "actor"
            if not actor:
                dg.kind = dg.kind or "sequence"
            quoted = m.group("ref").strip().startswith('"')
            ref, alias = m.group("ref").strip().strip('"'), m.group("alias")
            if alias:
                alias = alias.strip().strip('"')
                # PlantUML: 'actor "Bank clerk" as Clerk' (the words in quotes, the alias the key); Mermaid:
                # 'participant A as Alice' (the key first, the words after 'as')
                label, key = (ref, alias) if quoted else (alias, ref)
                k = dg.find_exact(key) or dg.find_exact(label)
                if k is None:
                    k = dg.add_node(label, key=dg.unique(fold(key)))
            else:
                k = dg.node(ref)
            if actor:
                dg.nodes[k].shape = "@uml.actor"
            if group_stack and not dg.nodes[k].group:
                dg.set_group(k, group_stack[-1])
            continue
        m = USECASE.match(s)
        if m:
            ref, alias = m.group("ref").strip().strip("()\""), m.group("alias")
            k = dg.find_exact(ref) or dg.add_node(ref, key=dg.unique(fold(alias)) if alias else None)
            dg.nodes[k].shape = "@uml.usecase"
            if group_stack:
                dg.set_group(k, group_stack[-1])
            continue
        m = C4_CALL.match(s) if len(split_arrows(s)) == 1 else None
        rel = C4_REL.fullmatch(m.group("fn")) if m else None
        if m and not (m.group("fn").lower() in C4_FN or rel) and not (
                dg.kind == "c4" or "$" in m.group("args") or not m.group("args").strip() or
                re.fullmatch(r"[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+|Lay_\w+|Add\w+Tag|Update\w+|LAYOUT\w*", m.group("fn"))):
            m = None   # (a box written as Mermaid writes one, 'A(Round)')
        if m:
            fn, args = m.group("fn").lower(), c4_args(m.group("args"))
            if fn not in C4_FN and not rel:
                continue   # SHOW_LEGEND(), UpdateLayoutConfig(...), Lay_R(a, b): how C4-PlantUML draws, not what
            dg.kind = dg.kind or "c4"
            if fn in C4_FN and args and args[0]:
                ref = args[0]
                label = args[1] if len(args) > 1 and args[1] else ref
                k = dg.find_exact(ref) or dg.find_exact(label) or dg.add_node(label, key=dg.unique(fold(ref)))
                n = dg.nodes[k]
                n.shape = "@" + C4_FN[fn]
                rest = [a for a in args[2:] if a]
                if fn.startswith(("container", "component")) and len(args) > 2:
                    if args[2]:
                        n.extra["tech"] = clean_label(args[2])
                    rest = [a for a in args[3:] if a]
                if rest:
                    n.extra["desc"] = clean_label(rest[0])
                if group_stack:
                    dg.set_group(k, group_stack[-1])
            elif rel and len(args) >= 2:
                a, b = dg.node(args[0]), dg.node(args[1])
                if (rel.group(2) or "").lower() == "back":
                    a, b = b, a
                label = args[2] if len(args) > 2 else ""
                if len(args) > 3 and args[3]:
                    label += f" [{args[3]}]"
                dg.add_edge(a, b, label, heads="both" if rel.group(1) else "end")
            else:
                dg.ignored.append(s)
            continue
        m = CLASS.match(s)
        if m and len(split_arrows(s)) == 1:
            name = m.group("name").strip().strip('"')
            name = re.sub(r"~(\w+)~", r"<\1>", name)
            k = dg.find_exact(name) or dg.add_node(name)
            dg.nodes[k].shape = class_type(m.group("word"), m.group("stereo"))
            if group_stack:
                dg.set_group(k, group_stack[-1])
            if m.group("open") and not s.rstrip().endswith("}"):
                class_open = [k, []]
            continue
        cl = class_line(s) if len(split_arrows(s)) == 1 and not GROUP.match(s) and not STATE.match(s) else None
        if cl and (cl[0] or dg.kind == "class" or MEMBERISH.search(cl[3] or "")) and len(cl[1]) <= 80:
            name = re.sub(r"~(\w+)~", r"<\1>", cl[1].strip('"'))
            k = dg.find_exact(name) or dg.add_node(name)
            n = dg.nodes[k]
            n.shape = class_type(cl[0] or "", cl[2])
            if group_stack:
                dg.set_group(k, group_stack[-1])
            if cl[3] is None:
                class_open = [k, []]
            else:
                attrs, methods = members_of(split_members(cl[3]))
                add_members(n, attrs, methods)
            continue
        m = STEREO.match(s)
        if m:
            k = dg.find_exact(m.group(2)) or dg.add_node(m.group(2))
            dg.nodes[k].shape = class_type("", m.group(1))
            continue
        m = MEMBER.match(s)
        if m and len(split_arrows(s)) == 1 and (dg.kind == "class" or dg.find_exact(m.group("cls"))) \
                and dg.kind not in ("timeline", "state", "c4"):
            k = dg.find_exact(m.group("cls")) or dg.add_node(m.group("cls"))
            n = dg.nodes[k]
            if not n.type:
                n.shape = "@uml.class"
            attrs, methods = members_of([m.group("member")])
            add_members(n, attrs, methods)
            continue
        m = STATE.match(s)
        if m and len(split_arrows(s)) == 1 and s.rstrip().endswith("{"):
            # a composite state: a group of its own states, with its own start and end
            name = clean_label(m.group("long") or m.group("name"))
            g = dg.group_of(name)
            if group_stack and group_stack[-1] != g[0]:
                dg.nest(g[0], group_stack[-1])
            group_stack.append(g[0])
            dg.kind = dg.kind or "state"
            continue
        if m and len(split_arrows(s)) == 1:
            name = m.group("name").strip()
            k = dg.find_exact(name) or dg.add_node(m.group("long") or name,
                                                    key=dg.unique(fold(name)) if m.group("long") else None)
            if not dg.nodes[k].type:
                dg.nodes[k].shape = "@uml.state"
            dg.kind = dg.kind or "state"
            continue
        m = LANE_BAR.match(s)
        if m:
            lane = clean_label(m.group("name"))
            dg.group_of(lane)
            dg.group_info.setdefault(lane, {})["kind"] = "lane"
            continue
        m = GROUP.match(s)
        if m and len(split_arrows(s)) == 1 and (indent == 0 or group_stack or ":" in m.group("rest")
                                                or "{" in m.group("rest")):
            word = fold(m.group("word"))
            rest = m.group("rest").strip()
            brace = rest.endswith("{")
            rest = rest.rstrip("{ ").strip()
            hard = word in GROUP_HARD or word.startswith("boundary")
            if hard or brace or ":" in rest:
                gkind = K.GROUP_WORD.get(word.replace("_", " "))
                level = BOUNDARY_LEVEL.get(word)
                if level or word.startswith("boundary"):
                    gkind = "boundary"
                if rest.startswith("("):   # C4-PlantUML: System_Boundary(id, "Name")
                    args = c4_args(rest.strip("()"))
                    rest = args[1] if len(args) > 1 and args[1] else args[0]
                name, _, members = rest.partition(":") if not rest.startswith('"') else (rest, "", "")
                name = name.strip()
                parent = group_stack[-1] if group_stack else None
                pm = re.match(r"(.+?)\s+(?:in|inside|within|dentro de|en)\s+(.+)$", name)
                if pm and dg.group_of(pm.group(2), create=False):
                    name, parent = pm.group(1), dg.group_of(pm.group(2), create=False)[0]
                km = re.match(r"(.+?)\s*\[\s*([\w ]+?)\s*\]$", name)
                if km and (K.GROUP_WORD.get(fold(km.group(2))) or fold(km.group(2)) in K.GROUP_KINDS):
                    name = km.group(1)
                    gkind = K.GROUP_WORD.get(fold(km.group(2))) or fold(km.group(2))
                    level = BOUNDARY_LEVEL.get(fold(km.group(2)).replace(" ", "_")) or level
                name = re.sub(r"^[\w-]+\s*\[(.*)\]$", r"\1", name).strip(' "')
                name = re.sub(r'\s+as\s+\w+$', "", name)
                if not name:
                    dg.ignored.append(s)
                    continue
                g = dg.group_of(name)
                info = dg.group_info.setdefault(g[0], {})
                if gkind:
                    info["kind"] = gkind
                if gkind == "boundary" and level:
                    info["level"] = level
                if parent and parent != g[0] and info.get("parent") != parent:
                    if g[0] in dg.group_chain(parent) or parent == g[0]:
                        dg.ignored.append(s)   # (it would put a group inside itself: it stays where it was)
                    else:
                        dg.nest(g[0], parent)
                if members.strip():
                    for piece in re.split(r",|;|\band\b|\by\b", members):
                        if piece.strip():
                            k = dg.node(piece)
                            dg.set_group(k, g[0])
                else:
                    group_stack.append(g[0])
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
        group = group_stack[-1] if group_stack else lane
        pieces = split_arrows(s)
        if len(pieces) > 1:
            if any(isinstance(p, tuple) and p[0].rstrip("+-") in ("->>", "-->>") for p in pieces):
                dg._looks_sequence = True
            try:
                keys = []
                last_piece, end_label = tail_label(pieces[-1])
                texts = [p for p in pieces[0::2]]
                texts[-1] = last_piece
                arrows = pieces[1::2]
                ends = [("", "")] * len(arrows)
                for i in range(len(arrows)):
                    left, a_end, b_end, right = split_ends(texts[i], texts[i + 1])
                    texts[i], texts[i + 1] = left, right
                    ends[i] = (a_end, b_end)
                if not all(t.strip() for t in texts):
                    raise DescriptionError("an arrow with nothing at one end")
                for i, t in enumerate(texts):
                    if t.strip() == "[*]":
                        k = pseudo_state(dg, i == 0, group_stack[-1] if group_stack else None)
                        keys.append([k])
                        continue
                    targets = [x for x in re.split(r"\s+&\s+", t) if x.strip()]
                    keys.append([dg.node(x, group) for x in targets])
                for i, arrow in enumerate(arrows):
                    spelling, dashed, heads, label = arrow[:4]
                    rel = arrow[4] if len(arrow) > 4 else None
                    if i == len(arrows) - 1 and end_label and not label:
                        label = end_label
                    if dg.kind == "sequence" and spelling.rstrip("+-") in ("-->", "--->", "-->>"):
                        dashed = True
                    rel = relation_of(label, dashed) or rel
                    if rel in ("include", "extend"):
                        label = f"«{rel}»"
                    for a in keys[i]:
                        for b in keys[i + 1]:
                            dg.add_edge(a, b, label, dashed, heads, rel, ends[i])
                    if spelling.endswith("+") and dg.kind in ("sequence", None):
                        dg.events.append((len(dg.edges), {"activate": keys[i + 1][0]}))
                    elif spelling.endswith("-") and spelling not in ("--", "---") and dg.kind in ("sequence", None):
                        dg.events.append((len(dg.edges), {"deactivate": keys[i][0]}))
                for ks in keys:
                    for k in ks:
                        if group and not dg.nodes[k].group and not (dg.nodes[k].type or "").startswith(
                                ("uml.initial", "uml.final")):
                            dg.set_group(k, group)
            except TooBig:
                raise
            except DescriptionError:
                dg.ignored.append(s)
            outline = []
            continue
        # A line with no arrow: an element with its type, a box on its own, a moment of a timeline, or a line of
        # an indented list
        m = C4_LINE.match(s) if dg.kind == "c4" else None
        if m and m.group("pname") is not None:
            heading = c4_heading(m.group("pname"), m.group("desc"))
            if heading == "note":   # ('Note: ...' is a note beside the drawing, never an element)
                dg.add_node(s.strip(" -*"), "note")
                continue
            if heading:             # ('Legend:', 'Nivel 1:', an address: told in the answer, never a box)
                dg.ignored.append(s)
                continue
            if fold(m.group("pname")).strip() not in arrow_ends():
                m = None            # (no arrow names it: read as before)
        if m and not element_parts(s):
            # '[Customer]: books tables' or 'Customer: books tables' in a C4 diagram: an element and what it does,
            # its type guessed from its words when it has none (settle_types; demo of 8 Dec 2026)
            try:
                k = dg.node(f"[{(m.group('bname') or m.group('pname')).strip()}]", group)
            except DescriptionError:
                dg.ignored.append(s)
                continue
            dg.nodes[k].extra["desc"] = clean_label(m.group("desc"))
            if group and not dg.nodes[k].group:
                dg.set_group(k, group)
            continue
        el = element_parts(s)
        if el and type_shape(el[1], dg.kind):
            k = dg.node(f"{el[0]} [{el[1]}]", group)
            if el[2]:
                dg.nodes[k].extra["desc"] = clean_label(el[2])
            if group and not dg.nodes[k].group:
                dg.set_group(k, group)
            continue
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
    if class_open is not None:
        attrs, methods = members_of(class_open[1])
        add_members(dg.nodes[class_open[0]], attrs, methods)
    settle_types(dg)
    new = [k for k in dg.nodes if k not in before]
    return dg, new


def relation_of(label, dashed):
    f = fold(label).strip("<>« »")
    if dashed and f in ("include", "includes", "incluye", "incluir"):
        return "include"
    if dashed and f in ("extend", "extends", "extiende", "extender"):
        return "extend"
    return None


def pseudo_state(dg, start, group=None):
    """The start ([*] before an arrow) or the end ([*] after one) of a state diagram: one of each, and one of each
    inside each composite state (its group)."""
    t = "uml.initial" if start else "uml.final"
    for k, n in dg.nodes.items():
        if n.type == t and n.group == group:
            return k
    base = "[*] start" if start else "[*] end"
    k = dg.add_node("Start" if start else "End", key=dg.unique(f"{base} {fold(group)}" if group else base))
    dg.nodes[k].shape = "@" + t
    if group:
        dg.set_group(k, group)
    dg.kind = dg.kind or "state"
    return k


def parse_activity(lines, dg):
    """PlantUML's activity syntax: start, :action;, if (q) then (yes) ... else (no) ... endif, while, fork / fork
    again / end fork, |Lane|, stop/end. Made into boxes and arrows of an activity diagram."""
    dg.kind = "activity"
    tails = []          # the boxes the next one follows, with the label of the arrow into it
    stack = []          # open if/fork/while: dicts
    lane = None
    pending = ""

    def put(label, shape):
        nonlocal tails, pending
        k = dg.add_node(label, key=dg.unique(fold(label)))
        dg.nodes[k].shape = shape
        if lane:
            dg.set_group(k, lane)
        for t, lab in tails:
            dg.add_edge(t, k, lab or pending)
        tails = [(k, "")]
        pending = ""
        return k
    for raw in lines:
        s = raw.strip()
        if not s or SKIP.match(s) or HEADER.match(s):
            continue
        low = fold(s).rstrip(";")
        m = PLANT_ACTION.match(s)
        if m:
            put(clean_label(m.group(1)), "@uml.action")
            continue
        m = LANE_BAR.match(s)
        if m:
            lane = clean_label(m.group("name"))
            dg.group_of(lane)
            dg.group_info.setdefault(lane, {})["kind"] = "lane"
            continue
        if low in ("start", "inicio"):
            put("Start", "@uml.initial")
            continue
        if low in ("stop", "end", "fin", "detach", "kill"):
            put("End", "@uml.final")
            tails = []
            continue
        m = re.match(r"(?:else\s*)?if\s*\((.*?)\)\s*(?:then|entonces)?\s*(?:\((.*?)\))?", s, re.I)
        if m and not low.startswith("else"):
            d = put(clean_label(m.group(1)) or "?", "@uml.decision")
            stack.append({"kind": "if", "decision": d, "ends": []})
            tails = [(d, clean_label(m.group(2) or ""))]
            continue
        m = re.match(r"(?:else\s*if|elseif)\s*\((.*?)\)\s*(?:then)?\s*(?:\((.*?)\))?", s, re.I)
        if m and stack and stack[-1]["kind"] == "if":
            stack[-1]["ends"] += tails
            d = dg.add_node(clean_label(m.group(1)) or "?", key=dg.unique(fold(m.group(1)) or "?"))
            dg.nodes[d].shape = "@uml.decision"
            dg.add_edge(stack[-1]["decision"], d)
            stack[-1]["decision"] = d
            tails = [(d, clean_label(m.group(2) or ""))]
            continue
        m = re.match(r"else\s*(?:\((.*?)\))?", s, re.I)
        if m and stack and stack[-1]["kind"] == "if":
            stack[-1]["ends"] += tails
            tails = [(stack[-1]["decision"], clean_label(m.group(1) or ""))]
            stack[-1]["else"] = True
            continue
        if low in ("endif", "end if") and stack and stack[-1]["kind"] == "if":
            top = stack.pop()
            ends = top["ends"] + tails
            if not top.get("else"):
                ends.append((top["decision"], ""))
            ends = [e for e in ends if e]
            if len(ends) > 1:
                mk = dg.add_node("merge", key=dg.unique("merge"))
                dg.nodes[mk].shape = "@uml.merge"
                if lane:
                    dg.set_group(mk, lane)
                for t, lab in ends:
                    dg.add_edge(t, mk, lab)
                tails = [(mk, "")]
            else:
                tails = ends
            continue
        m = re.match(r"while\s*\((.*?)\)\s*(?:is\s*\((.*?)\))?", s, re.I)
        if m:
            d = put(clean_label(m.group(1)) or "?", "@uml.decision")
            stack.append({"kind": "while", "decision": d})
            tails = [(d, clean_label(m.group(2) or ""))]
            continue
        m = re.match(r"end\s*while\s*(?:\((.*?)\))?", s, re.I)
        if m and stack and stack[-1]["kind"] == "while":
            top = stack.pop()
            for t, lab in tails:
                dg.add_edge(t, top["decision"], lab)
            tails = [(top["decision"], clean_label(m.group(1) or ""))]
            continue
        if low in ("fork", "split"):
            f = put("fork", "@uml.fork")
            stack.append({"kind": "fork", "fork": f, "ends": []})
            continue
        if low in ("fork again", "split again") and stack and stack[-1]["kind"] == "fork":
            stack[-1]["ends"] += tails
            tails = [(stack[-1]["fork"], "")]
            continue
        if low in ("end fork", "end split", "endfork", "end merge") and stack and stack[-1]["kind"] == "fork":
            top = stack.pop()
            ends = top["ends"] + tails
            j = dg.add_node("join", key=dg.unique("join"))
            dg.nodes[j].shape = "@uml.join"
            if lane:
                dg.set_group(j, lane)
            for t, lab in ends:
                dg.add_edge(t, j, lab)
            tails = [(j, "")]
            continue
        m = re.match(r"note\s+(?:left|right)?\s*:\s*(.+)", s, re.I)
        if m and tails:
            k = dg.add_node(m.group(1), "note")
            dg.add_edge(k, tails[0][0], dashed=True, heads="none")
            continue
        m = re.match(r"(?:->|-->)\s*(.+?);?$", s)
        if m:
            pending = clean_label(m.group(1))
            continue
        dg.ignored.append(s)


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
    if n.type and not plain and fold(n.label) not in dg.nodes and dg.find_exact(n.label) in (None, key) \
            and n.label.strip():
        dg.rekey(key, fold(n.label))
        key, plain = fold(n.label), True
    if n.type and plain:
        if key in declared:
            return label if not risky else f'"{label}"'
        declared.add(key)
        return (label if not risky else f'"{label}"') + " " + type_spelled(n)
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


GROUP_KIND_WORD = {"zone": "zone", "boundary": "boundary", "lane": "lane", "system": "system", "node": "node",
                   "package": "package"}


def type_spelled(n):
    """'[server]', '[container: Java]': how a box's type is written after its words."""
    t = n.type
    name = K.TYPE_NAME.get(t, t)
    tech = n.extra.get("tech") if n.extra else None
    return f"[{name}: {tech}]" if tech else f"[{name}]"


def class_block(dg, k, declared):
    n = dg.nodes[k]
    word = {"uml.interface": "interface", "uml.abstract": "abstract class", "uml.enum": "enum"}.get(n.type, "class")
    name = n.label.replace("\n", " ")
    members = (n.extra.get("attrs") or []) + (n.extra.get("methods") or [])
    if not members:
        declared.add(k)
        return [f"{word} {name}"]
    lines = [f"{word} {name} {{"]
    for m in members:
        lines.append("  " + m.replace("\n", " "))
    lines.append("}")
    declared.add(k)
    return lines


def event_text(dg, item):
    if "frame" in item:
        return f"{item['frame']} {item.get('label', '')}".rstrip()
    if "else" in item:
        return f"else {item['else']}".rstrip()
    if item.get("end"):
        return "end"
    if "note" in item:
        who = ", ".join(dg.nodes[w].label for w in item.get("who") or [] if w in dg.nodes)
        where = {"left": "left of", "right": "right of"}.get(item.get("where"), "over")
        return f"note {where} {who}: {item['note']}" if who else None
    for word in ("activate", "deactivate"):
        if word in item and item[word] in dg.nodes:
            return f"{word} {dg.nodes[item[word]].label}"
    return None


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
            word = "actor" if n.type == "uml.actor" else "participant"
            if fold(n.label) == k:
                out.append(f"{word} {n.label}")
            else:
                ref = k if re.fullmatch(r"[\w.-]+", k) else re.sub(r"[^\w]+", "_", k).strip("_") or "p"
                if ref != k:
                    dg.rekey(k, ref)
                out.append(f"{word} {ref} as {n.label}")
            declared.add(n.key)
        events = sorted(dg.events, key=lambda ev: ev[0])
        j = 0
        for i, e in enumerate(dg.edges + [None]):
            while j < len(events) and events[j][0] <= i:
                t = event_text(dg, events[j][1])
                if t:
                    out.append(t)
                j += 1
            if e is None:
                break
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

    def element(k, pad=""):
        n = dg.nodes[k]
        if n.type in ("uml.class", "uml.interface", "uml.abstract", "uml.enum") and k not in declared:
            return [pad + x for x in class_block(dg, k, declared)]
        text = spelled(dg, k, declared)
        if n.extra.get("desc") and n.type:
            return [pad + text + ": " + n.extra["desc"].replace("\n", " ")]
        return [pad + text]
    names = {g[0] for g in dg.groups}
    tops = [g for g in dg.groups if dg.group_parent(g[0]) not in names]

    def write_group(g, depth):
        pad = "  " * depth
        gk = GROUP_KIND_WORD.get(dg.group_kind(g[0]))
        if gk == "boundary" and dg.group_info.get(g[0], {}).get("level"):
            gk = dg.group_info[g[0]]["level"] + " boundary"
        out.append(f"{pad}group {g[0]}" + (f" [{gk}]" if gk else ""))
        for k in g[1]:
            out.extend(element(k, pad + "  "))
        for sub in dg.groups:
            if dg.group_parent(sub[0]) == g[0] and sub is not g and sub[0] in full:
                write_group(sub, depth + 1)
        out.append(f"{pad}end")
    full = set()   # the groups with a box in them, or in a group in them (an empty one is not written)
    for g in dg.groups:
        if g[1]:
            full.add(g[0])
            full.update(dg.group_chain(g[0]))
    for g in tops:
        if g[0] in full:
            write_group(g, 0)
    linked = {e.src for e in dg.edges} | {e.dst for e in dg.edges}
    for k, n in dg.nodes.items():
        if k in declared:
            continue
        if k not in linked or (n.type and (n.extra.get("desc") or n.type.startswith("uml.c"))) or \
                n.type in ("uml.class", "uml.interface", "uml.abstract", "uml.enum"):
            out.extend(element(k))
    for e in dg.edges:
        a = spelled(dg, e.src, declared)
        b = spelled(dg, e.dst, declared)
        label = e.label.replace("\n", " ")
        if e.ends:
            a = f'{a} "{e.ends[0]}"' if e.ends[0] else a
            b = f'"{e.ends[1]}" {b}' if e.ends[1] else b
        arrow = K.REL_ARROW.get(e.rel) if e.rel and e.rel not in ("include", "extend") else arrow_of(e, kind)
        out.append(f"{a} {arrow} {b}" + (f": {label}" if label else ""))
    colours(dg, out, declared)
    return "\n".join(out)


def colours(dg, out, declared):
    for k, n in dg.nodes.items():
        if n.color:
            out.append(f"color {spelled(dg, k, declared)}: {n.color}")
