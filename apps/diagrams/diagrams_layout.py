"""Diagrams: where every box and line goes, worked out here, with no coordinates from the model.

- Flowcharts, graphs and networks: layers (the Sugiyama way). Loops are set aside, each box gets a layer (the longest
  path to it), long arrows pass through empty places in the layers between, the order inside each layer is improved
  by the average place of the neighbours (fewer crossings), and the places are found by least squares with the boxes
  never closer than their gap. Arrows go square: down from a box, along a free track in the gap, down into the next.
  A loop back goes round the outside. Groups are laid out on their own and then as one box among the others.
- Org charts and trees: each parent above the middle of its children, no subtree over another.
- Mind maps: radial; each branch a slice of the circle as wide as its leaves, the rings pushed out until no two
  boxes touch.
- Sequence diagrams: a column per participant with its lifeline, one message a row, columns as far apart as their
  labels need.
- Timelines: a line with the moments along it, their boxes taking turns above and below.

The answer is a drawing: boxes with their place and size, lines as lists of points, groups and a title. The draw.io
writer and the SVG, PNG and PDF writers all start from it, so what is exported is what draw.io opens.
"""
import math

from diagrams_text import text_width
from diagrams_text import COLOURS, fold

FONT = 13
EDGE_FONT = 11
TITLE_FONT = 18
LINE = 1.3            # line height, times the font size
MARGIN = 24
PALETTE = ["blue", "green", "yellow", "purple", "orange", "red", "teal", "pink"]
SHAPE_COLOUR = {"box": "blue", "round": "green", "decision": "yellow", "database": "grey", "data": "purple",
                "hexagon": "orange", "circle": "teal", "note": "yellow"}
EDGE = "#4d4d4d"
TEXT = "#1a1a1a"
GROUP_FILL, GROUP_STROKE = "#f7f7f7", "#9e9e9e"
START_WORDS = {"start", "begin", "inicio", "empezar", "comienzo", "comenzar", "entrada"}
END_WORDS = {"end", "finish", "stop", "done", "fin", "final", "terminar", "salida", "the end"}


def wrap(text, size, maxw, bold=False):
    """The lines of a label: its own line breaks kept, long lines cut between words."""
    out = []
    for para in str(text).split("\n"):
        words = para.split()
        if not words:
            continue
        cur = ""
        for w in words:
            trial = (cur + " " + w).strip()
            if cur and text_width(trial, size, bold) > maxw:
                out.append(cur)
                cur = w
            else:
                cur = trial
            while text_width(cur, size, bold) > maxw * 1.25 and len(cur) > 8:
                # a word too long for any line: cut it
                cut = max(4, int(len(cur) * maxw / max(text_width(cur, size, bold), 1)))
                out.append(cur[:cut] + "-")
                cur = cur[cut:]
        if cur:
            out.append(cur)
    return out or [""]


def lines_width(lines, size, bold=False):
    return max((text_width(t, size, bold) for t in lines), default=0)


def colours(name):
    if name and name.startswith("#"):
        return name, darker(name)
    return COLOURS.get(name or "blue", COLOURS["blue"])


def darker(hexc):
    r, g, b = (int(hexc[i:i + 2], 16) for i in (1, 3, 5))
    return "#%02x%02x%02x" % (int(r * 0.6), int(g * 0.6), int(b * 0.6))


def box_size(lines, shape, size=FONT, bold=False):
    tw = lines_width(lines, size, bold)
    th = len(lines) * size * LINE
    if shape == "decision":
        w, h = tw * 1.45 + 36, th * 1.6 + 30
        w = max(w, h * 1.4)
        return max(w, 110), max(h, 64)
    if shape == "circle":
        d = max(tw + 26, th + 26, 56)
        return d, d
    if shape == "database":
        return max(tw + 30, 80), max(th + 34, 60)
    if shape in ("data", "hexagon"):
        return max(tw + 50, 100), max(th + 20, 42)
    if shape == "text":
        return tw + 8, th + 6
    return max(tw + 28, 90), max(th + 18, 42)


def default_shape(dg, key, kind):
    n = dg.nodes[key]
    if n.shape:
        return n.shape
    if kind == "flowchart":
        outs = sum(1 for e in dg.edges if e.src == key and e.dst != key)
        ins = sum(1 for e in dg.edges if e.dst == key and e.src != key)
        f = fold(n.label).strip(".!")
        if n.label.rstrip().endswith("?") and outs >= 2:
            return "decision"
        if (ins == 0 and (f in START_WORDS or f.split()[:1] and f.split()[0] in START_WORDS)) or \
                (outs == 0 and (f in END_WORDS or (f.split() and f.split()[0] in END_WORDS))):
            return "round"
    return "box"


# --- Shapes ---------------------------------------------------------------------------------------

def rounded(x, y, w, h, r, steps=5):
    r = max(0.0, min(r, w / 2, h / 2))
    if r < 0.5:
        return [(x, y), (x + w, y), (x + w, y + h), (x, y + h)]
    pts = []
    for cx, cy, a0 in ((x + w - r, y + r, -90), (x + w - r, y + h - r, 0), (x + r, y + h - r, 90), (x + r, y + r, 180)):
        for i in range(steps + 1):
            a = math.radians(a0 + 90 * i / steps)
            pts.append((cx + r * math.cos(a), cy + r * math.sin(a)))
    return pts


def ellipse(cx, cy, rx, ry, steps=48, a0=0.0, a1=2 * math.pi):
    full = abs(a1 - a0 - 2 * math.pi) < 1e-9
    n = steps if full else max(4, int(steps * abs(a1 - a0) / (2 * math.pi)))
    return [(cx + rx * math.cos(a0 + (a1 - a0) * i / n), cy + ry * math.sin(a0 + (a1 - a0) * i / n))
            for i in range(n if full else n + 1)]


def outline_of(n):
    """The outline of a box's shape, and lines drawn over it (a cylinder's rim), as lists of points."""
    x, y, w, h = n["x"], n["y"], n["w"], n["h"]
    s = n.get("shape")
    if s == "decision":
        return [(x + w / 2, y), (x + w, y + h / 2), (x + w / 2, y + h), (x, y + h / 2)], []
    if s in ("circle", "dot"):
        return ellipse(x + w / 2, y + h / 2, w / 2, h / 2), []
    if s == "round":
        return rounded(x, y, w, h, min(w, h) / 2, 8), []
    if s == "card":
        return rounded(x, y, w, h, 10, 4), []
    if s == "database":
        ry = min(9.0, h / 6)
        body = ellipse(x + w / 2, y + ry, w / 2, ry, 40, math.pi, 2 * math.pi)
        body += ellipse(x + w / 2, y + h - ry, w / 2, ry, 40, 0, math.pi)
        rim = ellipse(x + w / 2, y + ry, w / 2, ry, 40, 0, math.pi)
        return body, [rim]
    if s == "data":
        k = 12
        return [(x + k, y), (x + w, y), (x + w - k, y + h), (x, y + h)], []
    if s == "hexagon":
        k = 12
        return [(x + k, y), (x + w - k, y), (x + w, y + h / 2), (x + w - k, y + h), (x + k, y + h), (x, y + h / 2)], []
    if s == "note":
        k = 12
        return [(x, y), (x + w - k, y), (x + w, y + k), (x + w, y + h), (x, y + h)], [[(x + w - k, y), (x + w - k, y + k),
                                                                                      (x + w, y + k)]]
    return rounded(x, y, w, h, 4, 3), []


# --- The drawing -------------------------------------------------------------------------------

def layout(dg, title=None):
    kind = dg.kind or dg.guess_kind()
    direction = dg.direction
    keys = list(dg.nodes)
    typed = any(dg.nodes[k].type for k in keys) or any(g[1] and dg.group_parent(g[0]) for g in dg.groups)
    if kind == "sequence":
        d = sequence(dg, keys)
        import diagrams_typed
        diagrams_typed.sequence_extras(dg, d)
    elif kind in ("infrastructure", "c4", "class", "usecase", "state", "activity", "component") or (
            typed and kind not in ("timeline", "mindmap")):
        import diagrams_typed
        d = diagrams_typed.layout(dg, keys, kind, direction)
    elif kind == "timeline":
        d = timeline(dg, keys, direction or "right")
    elif kind == "mindmap":
        d = radial(dg, keys)
    else:
        d = graph(dg, keys, kind, direction or ("right" if kind == "network" else "down"))
    d["kind"], d["direction"] = kind, direction
    return finish(d, title)


def finish(d, title):
    """Moves the drawing to start at the margin, with the title above it, and sets its size."""
    xs, ys = [], []
    for n in d["nodes"]:
        xs += [n["x"], n["x"] + n["w"]]
        ys += [n["y"], n["y"] + n["h"]]
    for g in d["groups"]:
        xs += [g["x"], g["x"] + g["w"]]
        ys += [g["y"], g["y"] + g["h"]]
    for e in d["edges"]:
        for x, y in e["points"]:
            xs.append(x)
            ys.append(y)
        if e.get("label"):
            lx, ly = e["label_at"]
            hw, hh = e["label_size"][0] / 2 + 4, e["label_size"][1] / 2 + 2
            xs += [lx - hw, lx + hw]
            ys += [ly - hh, ly + hh]
    for x1, y1, x2, y2 in [(f["x"], f["y"], f["x"] + f["w"], f["y"] + f["h"])
                           for f in d.get("frames", []) + d.get("notes", [])]:
        xs += [x1, x2]
        ys += [y1, y2]
    for e in d["edges"]:
        if e.get("ends"):
            for p in e["points"][:1] + e["points"][-1:]:
                xs += [p[0] - 30, p[0] + 30]
                ys += [p[1] - 18, p[1] + 18]
    if not xs:
        xs, ys = [0, 200], [0, 80]
    top = MARGIN
    t = None
    if title:
        lines = wrap(title, TITLE_FONT, 700, True)
        th = len(lines) * TITLE_FONT * LINE
        t = {"text": title, "lines": lines, "h": th, "w": lines_width(lines, TITLE_FONT, True)}
        top += th + 16
    dx, dy = MARGIN - min(xs), top - min(ys)
    for n in d["nodes"]:
        n["x"], n["y"] = round(n["x"] + dx, 1), round(n["y"] + dy, 1)
    for g in d["groups"]:
        g["x"], g["y"] = round(g["x"] + dx, 1), round(g["y"] + dy, 1)
    for f in d.get("frames", []) + d.get("notes", []) + d.get("activations", []):
        f["x"], f["y"] = round(f["x"] + dx, 1), round(f["y"] + dy, 1)
    for f in d.get("frames", []):
        f["else"] = [(round(y + dy, 1), t) for y, t in f["else"]]
    for e in d["edges"]:
        e["points"] = [(round(x + dx, 1), round(y + dy, 1)) for x, y in e["points"]]
        if e.get("label_at"):
            e["label_at"] = (round(e["label_at"][0] + dx, 1), round(e["label_at"][1] + dy, 1))
    width = max(xs) - min(xs) + 2 * MARGIN
    height = max(ys) - min(ys) + top + MARGIN
    if t:
        width = max(width, t["w"] + 2 * MARGIN)
        t.update(x=MARGIN, y=MARGIN)
    d["title"] = t
    d["width"], d["height"] = math.ceil(width), math.ceil(height)
    for i, n in enumerate(d["nodes"]):
        n.setdefault("id", f"n{i + 1}")
    return d


def make_node(dg, key, shape, colour=None, size=FONT, bold=False, maxw=170):
    n = dg.nodes[key]
    label = n.label if not n.when else (n.when + ("\n" + n.label if n.label else ""))
    lines = wrap(label, size, maxw, bold)
    w, h = box_size(lines, shape, size, bold)
    fill, stroke = colours(n.color or colour or SHAPE_COLOUR.get(shape, "blue"))
    if shape == "text":
        fill, stroke = "none", "none"
    return {"key": key, "label": n.label, "when": n.when, "lines": lines, "shape": shape, "x": 0, "y": 0, "w": w,
            "h": h, "fill": fill, "stroke": stroke, "font": size, "bold": bold, "text": TEXT}


def label_size(text, size=EDGE_FONT):
    lines = wrap(text, size, 130)
    return lines, (lines_width(lines, size) + 6, len(lines) * size * LINE + 2)


def make_edge(e, src, dst, points, label_at=None):
    lines, ls = label_size(e.label) if e.label else ([], (0, 0))
    return {"src": src, "dst": dst, "points": points, "label": e.label, "label_lines": lines, "label_size": ls,
            "label_at": label_at or (midpoint(points) if e.label else None), "dashed": e.dashed, "heads": e.heads,
            "stroke": EDGE, "width": 1.4}


def midpoint(points):
    """The middle of the longest piece of a line."""
    best, at = -1, points[0]
    for (x1, y1), (x2, y2) in zip(points, points[1:]):
        d = abs(x2 - x1) + abs(y2 - y1)
        if d > best:
            best, at = d, ((x1 + x2) / 2, (y1 + y2) / 2)
    return at


# --- Layers ------------------------------------------------------------------------------------

def graph(dg, keys, kind, direction):
    ortho = kind in ("flowchart", "tree", "graph")
    shapes = {k: default_shape(dg, k, kind) for k in keys}
    nodes = {}
    tree_kind = kind == "tree"
    depth_of = tree_depths(dg, keys) if tree_kind else {}
    for k in keys:
        colour = None
        bold = False
        if tree_kind:
            dep = depth_of.get(k, 0)
            colour = PALETTE[min(dep, len(PALETTE) - 1)]
            bold = dep == 0
        nodes[k] = make_node(dg, k, shapes[k], colour, bold=bold)
    edges = [e for e in dg.edges if e.src in nodes and e.dst in nodes]
    grouped = [g for g in dg.groups if g[1]]
    if grouped:
        return compound(dg, keys, nodes, edges, grouped, direction, ortho)
    idx = {k: i for i, k in enumerate(keys)}
    sizes = [(nodes[k]["w"], nodes[k]["h"]) for k in keys]
    pos, routes = layered(sizes, [(idx[e.src], idx[e.dst]) for e in edges], direction, ortho,
                          tree=tree_kind and dg.is_forest(), labels={i for i, e in enumerate(edges) if e.label})
    out_nodes = []
    for k in keys:
        n = nodes[k]
        cx, cy = pos[idx[k]]
        n["x"], n["y"] = cx - n["w"] / 2, cy - n["h"] / 2
        out_nodes.append(n)
    ids = {k: f"n{i + 1}" for i, k in enumerate(keys)}
    for k in keys:
        nodes[k]["id"] = ids[k]
    out_edges = []
    for i, e in enumerate(edges):
        pts, at = routes[i]
        if not ortho and e.src != e.dst and len(pts) >= 2:
            pts = [clip(nodes[e.src], pts[1])] + pts[1:-1] + [clip(nodes[e.dst], pts[-2])]
        out_edges.append(make_edge(e, ids[e.src], ids[e.dst], pts, at if e.label else None))
        if tree_kind and e.heads == "end" and not e.dashed:
            out_edges[-1]["heads"] = "none"   # an org chart's lines have no heads
    return {"nodes": out_nodes, "edges": out_edges, "groups": []}


def tree_depths(dg, keys):
    depth = {}
    roots = dg.roots() or keys[:1]
    frontier = [(r, 0) for r in roots]
    while frontier:
        k, d = frontier.pop(0)
        if k in depth:
            continue
        depth[k] = d
        frontier += [(e.dst, d + 1) for e in dg.edges if e.src == k]
    return depth


def compound(dg, keys, nodes, edges, grouped, direction, ortho):
    """Groups laid out on their own, then placed as boxes among the other boxes."""
    PAD, TOP = 16, 30
    member = {}
    for gi, g in enumerate(grouped):
        for k in g[1]:
            member[k] = gi
    supers = [("g", gi) for gi in range(len(grouped))]
    supers += [("n", k) for k in keys if k not in member]
    # each group inside
    inner = {}
    for gi, g in enumerate(grouped):
        ks = [k for k in keys if member.get(k) == gi]
        idx = {k: i for i, k in enumerate(ks)}
        mine = [e for e in edges if member.get(e.src) == gi and member.get(e.dst) == gi]
        es = [(idx[e.src], idx[e.dst]) for e in mine]
        pos, routes = layered([(nodes[k]["w"], nodes[k]["h"]) for k in ks], es, direction, ortho,
                              labels={i for i, e in enumerate(mine) if e.label})
        if not ortho:
            routes = [([clip_at(nodes[mine[i].src], pos[es[i][0]], r[0][1] if len(r[0]) > 1 else r[0][0]),
                        *r[0][1:-1], clip_at(nodes[mine[i].dst], pos[es[i][1]], r[0][-2] if len(r[0]) > 1 else r[0][0])],
                       r[1]) if es[i][0] != es[i][1] else r for i, r in enumerate(routes)]
        minx = min(pos[i][0] - nodes[k]["w"] / 2 for k, i in idx.items())
        miny = min(pos[i][1] - nodes[k]["h"] / 2 for k, i in idx.items())
        maxx = max(pos[i][0] + nodes[k]["w"] / 2 for k, i in idx.items())
        maxy = max(pos[i][1] + nodes[k]["h"] / 2 for k, i in idx.items())
        for pts, _ in routes:
            for x, y in pts:
                minx, maxx, miny, maxy = min(minx, x), max(maxx, x), min(miny, y), max(maxy, y)
        name_w = text_width(g[0], 12, True) + 2 * PAD
        w = max(maxx - minx + 2 * PAD, name_w)
        h = maxy - miny + PAD + TOP
        shift = (w - (maxx - minx)) / 2
        inner[gi] = {"keys": ks, "idx": idx, "pos": pos, "routes": routes, "w": w, "h": h,
                     "ox": -minx + shift, "oy": -miny + TOP}
    sizes = []
    for t, v in supers:
        sizes.append((inner[v]["w"], inner[v]["h"]) if t == "g" else (nodes[v]["w"], nodes[v]["h"]))
    sid = {s: i for i, s in enumerate(supers)}

    def super_of(k):
        return sid[("g", member[k])] if k in member else sid[("n", k)]
    sedges = []
    for e in edges:
        a, b = super_of(e.src), super_of(e.dst)
        if a != b and (a, b) not in sedges:
            sedges.append((a, b))
    spos, _ = layered(sizes, sedges, direction, False, gap_b=50, gap_d=70)
    ids = {k: f"n{i + 1}" for i, k in enumerate(keys)}
    out_groups = []
    for (t, v), (cx, cy) in zip(supers, spos):
        if t == "g":
            info = inner[v]
            gx, gy = cx - info["w"] / 2, cy - info["h"] / 2
            info["gx"], info["gy"] = gx, gy
            out_groups.append({"id": f"g{v + 1}", "name": grouped[v][0], "x": gx, "y": gy, "w": info["w"],
                               "h": info["h"], "fill": GROUP_FILL, "stroke": GROUP_STROKE})
            for k in info["keys"]:
                px, py = info["pos"][info["idx"][k]]
                n = nodes[k]
                n["x"] = gx + info["ox"] + px - n["w"] / 2
                n["y"] = gy + info["oy"] + py - n["h"] / 2
                n["group"] = f"g{v + 1}"
        else:
            n = nodes[v]
            n["x"], n["y"] = cx - n["w"] / 2, cy - n["h"] / 2
    for k in keys:
        nodes[k]["id"] = ids[k]
    out_edges = []
    for e in edges:
        a, b = member.get(e.src), member.get(e.dst)
        if a is not None and a == b:
            info = inner[a]
            i = [j for j, x in enumerate(x for x in edges if member.get(x.src) == a and member.get(x.dst) == a)
                 if x is e][0]
            pts, at = info["routes"][i]
            ox, oy = info["gx"] + info["ox"], info["gy"] + info["oy"]
            pts = [(x + ox, y + oy) for x, y in pts]
            at = (at[0] + ox, at[1] + oy) if at else None
            out_edges.append(make_edge(e, ids[e.src], ids[e.dst], pts, at if e.label else None))
        else:
            out_edges.append(make_edge(e, ids[e.src], ids[e.dst], straight(nodes[e.src], nodes[e.dst])))
    return {"nodes": [nodes[k] for k in keys], "edges": out_edges, "groups": out_groups}


def straight(a, b):
    """A straight line between two boxes, from border to border."""
    ac = (a["x"] + a["w"] / 2, a["y"] + a["h"] / 2)
    bc = (b["x"] + b["w"] / 2, b["y"] + b["h"] / 2)
    if a is b:
        x, y = a["x"] + a["w"], ac[1]
        return [(x, y - 8), (x + 22, y - 8), (x + 22, y + 8), (x, y + 8)]
    return [clip(a, bc), clip(b, ac)]


def clip_at(n, centre, toward):
    """clip() for a box whose middle is given (before the box itself is placed)."""
    return clip({"x": centre[0] - n["w"] / 2, "y": centre[1] - n["h"] / 2, "w": n["w"], "h": n["h"],
                 "shape": n.get("shape")}, toward)


def clip(n, toward):
    """Where the line from a box's middle toward a point leaves the box (its shape's border)."""
    cx, cy = n["x"] + n["w"] / 2, n["y"] + n["h"] / 2
    dx, dy = toward[0] - cx, toward[1] - cy
    if abs(dx) < 1e-9 and abs(dy) < 1e-9:
        return cx, cy
    poly = outline_of(n)[0]
    best = None
    for (x1, y1), (x2, y2) in zip(poly, poly[1:] + poly[:1]):
        ex, ey = x2 - x1, y2 - y1
        den = dx * ey - dy * ex
        if abs(den) < 1e-12:
            continue
        t = ((x1 - cx) * ey - (y1 - cy) * ex) / den
        u = ((x1 - cx) * dy - (y1 - cy) * dx) / den
        if t > 0 and -1e-9 <= u <= 1 + 1e-9 and (best is None or t < best):
            best = t
    if best is None:
        return cx, cy
    return cx + dx * best, cy + dy * best


def layered(sizes, edges, direction, ortho=True, tree=False, gap_b=34, gap_d=56, labels=()):
    """Boxes (w, h) and arrows (a, b) by index: the middle of every box and, for every arrow, (points, label place)."""
    n = len(sizes)
    vertical = direction in ("down", "up")
    bs = [w if vertical else h for w, h in sizes]
    ds = [h if vertical else w for w, h in sizes]
    if n == 0:
        return [], []
    # 1. loops set aside: arrows back to a box still on the way (found walking from the boxes with nothing in)
    out = [[] for _ in range(n)]
    ins_count = [0] * n
    for i, (a, b) in enumerate(edges):
        if a != b:
            out[a].append((b, i))
            ins_count[b] += 1
    state = [0] * n
    back = set()
    pre = []
    starts = [v for v in range(n) if ins_count[v] == 0] + list(range(n))
    for s in starts:
        if state[s]:
            continue
        stack = [(s, iter(out[s]))]
        state[s] = 1
        pre.append(s)
        while stack:
            v, it = stack[-1]
            nxt = next(it, None)
            if nxt is None:
                state[v] = 2
                stack.pop()
                continue
            w, i = nxt
            if state[w] == 1:
                back.add(i)
            elif state[w] == 0:
                state[w] = 1
                pre.append(w)
                stack.append((w, iter(out[w])))
    dag = [(a, b, i) for i, (a, b) in enumerate(edges) if a != b and i not in back]
    # 2. layers: the longest way in
    succ = [[] for _ in range(n)]
    pred = [[] for _ in range(n)]
    for a, b, i in dag:
        succ[a].append(b)
        pred[b].append(a)
    indeg = [len(p) for p in pred]
    queue = [v for v in pre if indeg[v] == 0]
    layer = [0] * n
    topo = []
    while queue:
        v = queue.pop(0)
        topo.append(v)
        for w in succ[v]:
            layer[w] = max(layer[w], layer[v] + 1)
            indeg[w] -= 1
            if indeg[w] == 0:
                queue.append(w)
    for v in reversed(topo):   # a box with nothing in sits just above its first child
        if not pred[v] and succ[v]:
            layer[v] = min(layer[w] for w in succ[v]) - 1
    if tree:
        return tidy(sizes, bs, ds, dag, layer, pre, direction, ortho, back, edges, gap_b, gap_d, labels)
    # 3. long arrows: an empty place in every layer they cross
    L = max(layer) + 1
    kind = ["node"] * n            # node or dummy
    pbs, pds = list(bs), list(ds)
    lay = list(layer)
    chains = {}
    for a, b, i in dag:
        chain = [a]
        for l in range(layer[a] + 1, layer[b]):
            lay.append(l)
            kind.append("dummy")
            pbs.append(8)
            pds.append(0)
            chain.append(len(lay) - 1)
        chain.append(b)
        chains[i] = chain
    N = len(lay)
    up = [[] for _ in range(N)]
    down = [[] for _ in range(N)]
    for chain in chains.values():
        for x, y in zip(chain, chain[1:]):
            down[x].append(y)
            up[y].append(x)
    # 4. the order inside each layer
    rank = {v: r for r, v in enumerate(pre)}
    for i, chain in chains.items():
        for d in chain[1:-1]:
            rank[d] = rank[chain[0]] + 0.5 + 0.001 * d
    layers = [[] for _ in range(L)]
    for v in sorted(range(N), key=lambda v: rank.get(v, v)):
        layers[lay[v]].append(v)
    best, best_x = [list(l) for l in layers], crossings(layers, down)
    for it in range(12):
        sweep = range(1, L) if it % 2 == 0 else range(L - 2, -1, -1)
        for l in sweep:
            ref = layers[l - 1] if it % 2 == 0 else layers[l + 1]
            where = {v: p for p, v in enumerate(ref)}
            nb = up if it % 2 == 0 else down
            keyed = []
            for p, v in enumerate(layers[l]):
                ps = [where[u] for u in nb[v] if u in where]
                keyed.append((sum(ps) / len(ps) if ps else p, p, v))
            layers[l] = [v for _, _, v in sorted(keyed)]
        c = crossings(layers, down)
        if c < best_x:
            best, best_x = [list(l) for l in layers], c
        if best_x == 0:
            break
    layers = best
    # 5. places across the layers
    pos = [0.0] * N
    for l in layers:
        x = 0.0
        for j, v in enumerate(l):
            if j:
                x += sep(l[j - 1], v, pbs, kind, gap_b)
            pos[v] = x
    for it in range(10):
        order = range(1, L) if it % 2 == 0 else range(L - 2, -1, -1)
        for l in order:
            nb = up if it % 2 == 0 else down
            want = []
            for v in layers[l]:
                ps = [pos[u] for u in nb[v]]
                want.append(sum(ps) / len(ps) if ps else pos[v])
            place(layers[l], want, pos, pbs, kind, gap_b)
        if L == 1:
            break
    if L > 1:   # last: each layer again with both neighbours
        for l in range(L):
            want = []
            for v in layers[l]:
                ps = [pos[u] for u in up[v] + down[v]]
                want.append(sum(ps) / len(ps) if ps else pos[v])
            place(layers[l], want, pos, pbs, kind, gap_b)
    return route(N, n, pos, lay, layers, pbs, pds, kind, chains, dag, back, edges, direction, ortho, gap_d, L, labels)


def sep(a, b, pbs, kind, gap):
    g = gap if kind[a] == "node" and kind[b] == "node" else (12 if kind[a] != kind[b] else 10)
    return (pbs[a] + pbs[b]) / 2 + g


def place(order, want, pos, pbs, kind, gap):
    """Places in a layer as near as can be to the wanted ones, in this order and never closer than the gaps
    (least squares under the order: pool adjacent violators)."""
    off = [0.0]
    for j in range(1, len(order)):
        off.append(off[-1] + sep(order[j - 1], order[j], pbs, kind, gap))
    q = [w - o for w, o in zip(want, off)]
    blocks = []   # [value, weight, count]
    for v in q:
        blocks.append([v, 1.0, 1])
        while len(blocks) > 1 and blocks[-2][0] > blocks[-1][0]:
            v2, w2, c2 = blocks.pop()
            v1, w1, c1 = blocks.pop()
            blocks.append([(v1 * w1 + v2 * w2) / (w1 + w2), w1 + w2, c1 + c2])
    j = 0
    for v, _, c in blocks:
        for _ in range(c):
            pos[order[j]] = v + off[j]
            j += 1


def crossings(layers, down):
    total = 0
    for l in range(len(layers) - 1):
        where = {v: p for p, v in enumerate(layers[l + 1])}
        pairs = []
        for p, v in enumerate(layers[l]):
            for w in down[v]:
                if w in where:
                    pairs.append((p, where[w]))
        pairs.sort()
        for i in range(len(pairs)):
            for j in range(i + 1, len(pairs)):
                if pairs[i][0] < pairs[j][0] and pairs[i][1] > pairs[j][1]:
                    total += 1
    return total


def tidy(sizes, bs, ds, dag, layer, pre, direction, ortho, back, edges, gap_b, gap_d, labels):
    """A tree: each parent over the middle of its children."""
    n = len(sizes)
    kids = [[] for _ in range(n)]
    has_parent = [False] * n
    for a, b, i in dag:
        kids[a].append(b)
        has_parent[b] = True
    pos = [0.0] * n

    def shift(v, dx):
        pos[v] += dx
        for c in kids[v]:
            shift(c, dx)

    def lay_out(v, left):
        if not kids[v]:
            pos[v] = left + bs[v] / 2
            return left + bs[v]
        cur, right = left, left
        for c in kids[v]:
            right = lay_out(c, cur)
            cur = right + gap_b
        centre = (pos[kids[v][0]] + pos[kids[v][-1]]) / 2
        if centre - bs[v] / 2 < left:
            d = left - (centre - bs[v] / 2)
            for c in kids[v]:
                shift(c, d)
            centre += d
            right += d
        pos[v] = centre
        return max(right, centre + bs[v] / 2)
    cur = 0.0
    for v in pre:
        if not has_parent[v]:
            cur = lay_out(v, cur) + gap_b * 1.5
    L = max(layer) + 1
    layers = [[] for _ in range(L)]
    for v in sorted(range(n), key=lambda v: pos[v]):
        layers[layer[v]].append(v)
    chains = {i: [a, b] for a, b, i in dag}
    kind = ["node"] * n
    return route(n, n, pos, list(layer), layers, list(bs), list(ds), kind, chains, dag, back, edges, direction,
                 ortho, gap_d, L, labels)


def route(N, n, pos, lay, layers, pbs, pds, kind, chains, dag, back, edges, direction, ortho, gap_d, L, labels):
    """The depth of every layer and the points of every arrow, then turned to the direction asked."""
    thick = [max((pds[v] for v in l), default=0) for l in layers]
    label_into = [False] * (L + 1)
    # tracks: the horizontal pieces in each gap (gap g is below layer g)
    hops = [dict() for _ in range(L + 1)]   # gap -> owner -> [lo, hi]

    def want(g, owner, lo, hi):
        if hi - lo < 1:
            return
        cur = hops[g].get(owner)
        hops[g][owner] = [min(lo, cur[0]), max(hi, cur[1])] if cur else [lo, hi]
    if ortho:
        for i, chain in chains.items():
            for a, b in zip(chain, chain[1:]):
                want(lay[a], ("from", a), min(pos[a], pos[b]), max(pos[a], pos[b]))
    # loops back: round the outside of the layers they span
    backs = []
    extent_r = [max((pos[v] + pbs[v] / 2 for v in l if kind[v] == "node"), default=0) for l in layers]
    extent_l = [min((pos[v] - pbs[v] / 2 for v in l if kind[v] == "node"), default=0) for l in layers]
    centre = (max(extent_r) + min(extent_l)) / 2
    lanes = {"r": 0, "l": 0}
    for i in sorted(back, key=lambda i: lay[edges[i][0]] - lay[edges[i][1]]):
        u, v = edges[i]
        side = "r" if (pos[u] + pos[v]) / 2 >= centre else "l"
        lo, hi = min(lay[u], lay[v]), max(lay[u], lay[v])
        if side == "r":
            lane = max(extent_r[lo:hi + 1]) + 24 + 14 * lanes["r"]
        else:
            lane = min(extent_l[lo:hi + 1]) - 24 - 14 * lanes["l"]
        lanes[side] += 1
        real_u = [w for w in layers[lay[u]] if kind[w] == "node"]
        real_v = [w for w in layers[lay[v]] if kind[w] == "node"]
        ends = (real_u[-1] == u and real_v[-1] == v) if side == "r" else (real_u[0] == u and real_v[0] == v)
        backs.append((i, u, v, side, lane, ends))
        if not ends and ortho:
            want(lay[u], ("back-out", i), min(pos[u], lane), max(pos[u], lane))
            want(lay[v] - 1 if lay[v] > 0 else -1, ("back-in", i), min(pos[v], lane), max(pos[v], lane))
    track = {}
    ntracks = {}
    for g, owners in enumerate(hops):
        items = sorted(owners.items(), key=lambda kv: (kv[1][0], kv[1][1]))
        ends_at = []
        for owner, (lo, hi) in items:
            t = next((t for t, end in enumerate(ends_at) if end < lo - 10), None)
            if t is None:
                ends_at.append(hi)
                t = len(ends_at) - 1
            else:
                ends_at[t] = hi
            track[(g, owner)] = t
        ntracks[g] = len(ends_at)
    labelled = {lay[b] for a, b, i in dag if i in labels}
    # depths
    top = [0.0] * L
    gaps = []
    d = 0.0
    for l in range(L):
        top[l] = d
        g_tracks = ntracks.get(l, 0)
        gap = max(gap_d, 20 + 12 * max(g_tracks, 1) + (30 if (l + 1) in labelled else 18))
        gaps.append(gap)
        d += thick[l] + gap

    def centre_d(v):
        return top[lay[v]] + thick[lay[v]] / 2

    def track_d(g, owner):
        t = track.get((g, owner), 0)
        if g < 0:
            return -12 - 12 * t
        return top[g] + thick[g] + 16 + 12 * t

    results = {}
    for a, b, i in dag:
        chain = chains[i]
        if ortho:
            pts = [(pos[a], centre_d(a) + pds[a] / 2)]
            for x, y in zip(chain, chain[1:]):
                td = track_d(lay[x], ("from", x))
                pts.append((pos[x], td))
                pts.append((pos[y], td))
            pts.append((pos[b], centre_d(b) - pds[b] / 2))
            pts = simplify(pts)
            last = pts[-2], pts[-1]
            at = ((last[0][0] + last[1][0]) / 2, (last[0][1] + last[1][1]) / 2)
        else:
            pts = [(pos[x], centre_d(x)) for x in chain]
            at = None
        results[i] = (pts, at)
    for i, u, v, side, lane, ends in backs:
        sgn = 1 if side == "r" else -1
        if ends or not ortho:
            su = (pos[u] + sgn * pbs[u] / 2, centre_d(u))
            sv = (pos[v] + sgn * pbs[v] / 2, centre_d(v))
            pts = [su, (lane, su[1]), (lane, sv[1]), sv]
        else:
            yo = track_d(lay[u], ("back-out", i))
            yi = track_d(lay[v] - 1 if lay[v] > 0 else -1, ("back-in", i))
            pts = [(pos[u], centre_d(u) + pds[u] / 2), (pos[u], yo), (lane, yo), (lane, yi), (pos[v], yi),
                   (pos[v], centre_d(v) - pds[v] / 2)]
        pts = simplify(pts)
        results[i] = (pts, ((pts[1][0] + pts[2][0]) / 2, (pts[1][1] + pts[2][1]) / 2) if len(pts) > 2 else None)
    for i, (a, b) in enumerate(edges):
        if a == b:
            x, y = pos[a] + pbs[a] / 2, centre_d(a)
            results[i] = ([(x, y - 9), (x + 24, y - 9), (x + 24, y + 9), (x, y + 9)], (x + 24, y))
    centres = [(pos[v], centre_d(v)) for v in range(n)]

    def turn(p):
        b, dd = p
        if direction == "down":
            return b, dd
        if direction == "up":
            return b, -dd
        if direction == "right":
            return dd, b
        return -dd, b
    out_routes = []
    for i in range(len(edges)):
        pts, at = results.get(i, ([centres[edges[i][0]], centres[edges[i][1]]], None))
        out_routes.append(([turn(p) for p in pts], turn(at) if at else None))
    return [turn(c) for c in centres], out_routes


def simplify(pts):
    out = []
    for p in pts:
        p = (round(p[0], 2), round(p[1], 2))
        if out and abs(out[-1][0] - p[0]) < 0.01 and abs(out[-1][1] - p[1]) < 0.01:
            continue
        out.append(p)
    i = 1
    while i < len(out) - 1:
        (x0, y0), (x1, y1), (x2, y2) = out[i - 1], out[i], out[i + 1]
        if (abs(x0 - x1) < 0.01 and abs(x1 - x2) < 0.01) or (abs(y0 - y1) < 0.01 and abs(y1 - y2) < 0.01):
            out.pop(i)
        else:
            i += 1
    return out


# --- Mind maps ---------------------------------------------------------------------------------

def radial(dg, keys):
    """The first box in the middle, its branches round it, each a slice as wide as its leaves; the rings are
    pushed out until no two boxes touch."""
    roots = dg.roots() or keys[:1]
    root = roots[0]
    kids = {k: [] for k in keys}
    parent = {}
    seen = {root}
    order = [root]
    i = 0
    extra_roots = [r for r in roots[1:]]
    while i < len(order) or extra_roots:
        if i >= len(order):
            r = extra_roots.pop(0)
            if r in seen:
                continue
            kids[root].append(r)
            parent[r] = root
            seen.add(r)
            order.append(r)
            continue
        k = order[i]
        i += 1
        for e in dg.edges:
            if e.src == k and e.dst not in seen:
                kids[k].append(e.dst)
                parent[e.dst] = k
                seen.add(e.dst)
                order.append(e.dst)
    for k in keys:   # boxes no arrow reaches hang from the middle
        if k not in seen:
            kids[root].append(k)
            parent[k] = root
            seen.add(k)
            order.append(k)
    depth = {root: 0}
    for k in order[1:]:
        depth[k] = depth[parent[k]] + 1
    branch = {}
    for k in order[1:]:
        branch[k] = k if parent[k] == root else branch[parent[k]]
    colour_of_branch = {b: PALETTE[j % len(PALETTE)] for j, b in enumerate(kids[root])}
    nodes = {}
    for k in order:
        if k == root:
            nodes[k] = make_node(dg, k, dg.nodes[k].shape or "round", dg.nodes[k].color or "#3b5b92", size=16, bold=True,
                                 maxw=160)
            if not dg.nodes[k].color:
                nodes[k].update(fill="#3b5b92", stroke="#24395e", text="#ffffff")
        else:
            nodes[k] = make_node(dg, k, dg.nodes[k].shape or "round", colour_of_branch[branch[k]],
                                 size=FONT if depth[k] == 1 else 12, bold=depth[k] == 1, maxw=140)
    leaves = {}

    def weight(k):
        if k not in leaves:
            leaves[k] = max(1, sum(weight(c) for c in kids[k]))
        return leaves[k]
    weight(root)
    angle = {}

    def spread(k, a0, a1):
        total = sum(weight(c) for c in kids[k]) or 1
        a = a0
        for c in kids[k]:
            span = (a1 - a0) * weight(c) / total
            angle[c] = a + span / 2
            spread(c, a, a + span)
            a += span
    first = kids[root][0] if kids[root] else None
    start = -math.pi / 2 - (math.pi * weight(first) / weight(root) if first else 0) + 0.35
    spread(root, start, start + 2 * math.pi)
    maxd = max(depth.values())
    size_at = [0.0] * (maxd + 1)
    for k in order:
        size_at[depth[k]] = max(size_at[depth[k]], math.hypot(nodes[k]["w"], nodes[k]["h"]) / 2)
    radius = [0.0] * (maxd + 1)
    for d in range(1, maxd + 1):
        radius[d] = radius[d - 1] + size_at[d - 1] * (1.0 if d == 1 else 0.7) + size_at[d] * 0.7 + 40

    def put():
        for k in order:
            r, a = radius[depth[k]], angle.get(k, 0)
            nodes[k]["x"] = r * math.cos(a) - nodes[k]["w"] / 2
            nodes[k]["y"] = r * math.sin(a) - nodes[k]["h"] / 2
    for _ in range(200):
        put()
        worst = None
        for i in range(len(order)):
            a = nodes[order[i]]
            for j in range(i + 1, len(order)):
                b = nodes[order[j]]
                if (a["x"] < b["x"] + b["w"] + 14 and b["x"] < a["x"] + a["w"] + 14 and
                        a["y"] < b["y"] + b["h"] + 10 and b["y"] < a["y"] + a["h"] + 10):
                    d = max(depth[order[i]], depth[order[j]])
                    worst = d if worst is None else min(worst, d)
        if worst is None:
            break
        for d in range(max(worst, 1), maxd + 1):
            radius[d] += 12 if d == max(worst, 1) else 12
    put()
    ids = {k: f"n{i + 1}" for i, k in enumerate(keys)}
    for k in keys:
        nodes[k]["id"] = ids[k]
    edges = []
    for k in order[1:]:
        p = parent[k]
        a, b = nodes[p], nodes[k]
        e = next((x for x in dg.edges if x.src == p and x.dst == k), None)
        pts = [clip(a, (b["x"] + b["w"] / 2, b["y"] + b["h"] / 2)), clip(b, (a["x"] + a["w"] / 2, a["y"] + a["h"] / 2))]
        edge = make_edge(e or _Plain(), ids[p], ids[k], pts)
        edge["heads"] = "none" if e is None or e.heads == "end" else e.heads
        edge["stroke"] = colours(colour_of_branch[branch[k]])[1]
        edge["width"] = 2.4 if depth[k] == 1 else 1.6
        edges.append(edge)
    for e in dg.edges:   # arrows that are not the tree's (across branches)
        if parent.get(e.dst) != e.src and e.src in nodes and e.dst in nodes:
            edges.append(make_edge(e, ids[e.src], ids[e.dst], straight(nodes[e.src], nodes[e.dst])))
            edges[-1]["dashed"] = True
    return {"nodes": [nodes[k] for k in keys], "edges": edges, "groups": []}


class _Plain:
    label = ""
    dashed = False
    heads = "none"


# --- Sequence diagrams -------------------------------------------------------------------------

def sequence(dg, keys):
    heads = {k: make_node(dg, k, "lifeline", "blue", bold=True, maxw=140) for k in keys}
    for n in heads.values():
        n["w"] = max(n["w"], 100)
    header = max((n["h"] for n in heads.values()), default=40)
    col = {k: i for i, k in enumerate(keys)}
    msgs = [e for e in dg.edges if e.src in col and e.dst in col]
    gaps = [0.0] * max(len(keys) - 1, 0)
    for i in range(len(gaps)):
        gaps[i] = (heads[keys[i]]["w"] + heads[keys[i + 1]]["w"]) / 2 + 40
    right_room = 0.0
    for _ in range(4):
        for e in msgs:
            a, b = sorted((col[e.src], col[e.dst]))
            lw = label_size(e.label, EDGE_FONT)[1][0] if e.label else 0
            if a == b:
                need = lw + 46
                if a < len(gaps):
                    room = gaps[a] - heads[keys[a + 1]]["w"] / 2
                    if room < need:
                        gaps[a] += need - room
                else:
                    right_room = max(right_room, need)
                continue
            have = sum(gaps[a:b])
            need = lw + 40
            if have < need:
                for g in range(a, b):
                    gaps[g] += (need - have) / (b - a)
    xs = [0.0]
    for g in gaps:
        xs.append(xs[-1] + g)
    y = header + 34
    rows = []
    # frames, notes and the else of a frame take room of their own before the message they come before
    events = sorted(getattr(dg, "events", []) or [], key=lambda ev: ev[0]) if len(msgs) == len(dg.edges) else []
    event_y = []
    j = 0

    def room(item):
        if "frame" in item:
            return 30
        if "else" in item:
            return 26
        if item.get("end"):
            return 16
        if "note" in item:
            return len(wrap(item["note"], 11, 160)) * 11 * LINE + 22
        return 0
    for i, e in enumerate(msgs + [None]):
        while j < len(events) and events[j][0] <= i:
            event_y.append((events[j][1], y))
            y += room(events[j][1])
            j += 1
        if e is None:
            break
        lh = label_size(e.label, EDGE_FONT)[1][1] if e.label else 0
        y += lh
        rows.append(y)
        y += 26 if e.src != e.dst else 44
    bottom = y + 10
    nodes = []
    ids = {k: f"n{i + 1}" for i, k in enumerate(keys)}
    for k in keys:
        n = heads[k]
        n.update(id=ids[k], x=xs[col[k]] - n["w"] / 2, y=0, h=bottom, header=header)
        nodes.append(n)
    edges = []
    for e, yy in zip(msgs, rows):
        a, b = xs[col[e.src]], xs[col[e.dst]]
        if e.src == e.dst:
            pts = [(a, yy), (a + 34, yy), (a + 34, yy + 18), (a, yy + 18)]
            at = (a + 40, yy - 2)
        else:
            pts = [(a, yy), (b, yy)]
            at = ((a + b) / 2, yy - 2)
        edge = make_edge(e, ids[e.src], ids[e.dst], pts)
        edge["label_at"] = (at[0] + (edge["label_size"][0] / 2 if e.src == e.dst else 0),
                            at[1] - edge["label_size"][1] / 2) if e.label else None
        edge["label_bg"] = False
        edge["message"] = True
        if e.dashed and e.src != e.dst and e.heads == "end":
            edge["head_end"] = "open"   # (UML: a reply is dashed with an open head)
        edges.append(edge)
    if right_room:
        nodes[-1]["room"] = right_room
        edges.append({"src": None, "dst": None, "points": [(xs[-1] + right_room, rows[0]), (xs[-1] + right_room, rows[0])],
                      "label": "", "invisible": True, "heads": "none", "dashed": False, "stroke": "none", "width": 0,
                      "label_at": None, "label_size": (0, 0), "label_lines": []})
    return {"nodes": nodes, "edges": edges, "groups": [], "event_y": event_y, "rows": rows}


# --- Timelines ---------------------------------------------------------------------------------

def timeline(dg, keys, direction):
    vertical = direction in ("down", "up")
    boxes = []
    for j, k in enumerate(keys):
        n = dg.nodes[k]
        colour = PALETTE[j % len(PALETTE)]
        when_lines = wrap(n.when, FONT, 150, True) if n.when else []
        what_lines = wrap(n.label, 12, 150) if n.label else []
        w = max(lines_width(when_lines, FONT, True), lines_width(what_lines, 12)) + 24
        h = len(when_lines) * FONT * LINE + len(what_lines) * 12 * LINE + 16
        fill, stroke = colours(n.color or colour)
        boxes.append({"key": k, "label": n.label, "when": n.when, "lines": when_lines + what_lines,
                      "bold_lines": len(when_lines), "shape": "card", "w": max(w, 90), "h": h, "fill": fill,
                      "stroke": stroke, "font": 12, "bold": False, "text": TEXT, "x": 0, "y": 0})
    nodes, edges = [], []
    m = len(boxes)
    if vertical:
        s = 0.0
        for j in range(m):
            nxt = boxes[j + 2]["h"] if j + 2 < m else 0
            s = max(s, (boxes[j]["h"] + nxt) / 4 + 14, 46)
        pos = [j * s for j in range(m)]
        for j, b in enumerate(boxes):
            left = j % 2 == 0
            b["x"] = -40 - b["w"] if left else 40
            b["y"] = pos[j] - b["h"] / 2
        axis = [(0, -40), (0, (pos[-1] if pos else 0) + 50)]
    else:
        s = 0.0
        for j in range(m):
            nxt = boxes[j + 2]["w"] if j + 2 < m else 0
            s = max(s, (boxes[j]["w"] + nxt) / 4 + 14, 60)
        pos = [j * s for j in range(m)]
        for j, b in enumerate(boxes):
            above = j % 2 == 0
            b["x"] = pos[j] - b["w"] / 2
            b["y"] = -40 - b["h"] if above else 40
        axis = [(-50, 0), ((pos[-1] if pos else 0) + 60, 0)]
    for j, b in enumerate(boxes):
        b["id"] = f"n{j + 1}"
        nodes.append(b)
    for j, b in enumerate(boxes):
        dot = {"id": f"d{j + 1}", "key": None, "label": "", "lines": [], "shape": "dot", "w": 14, "h": 14,
               "x": (0 if vertical else pos[j]) - 7, "y": (pos[j] if vertical else 0) - 7, "fill": b["stroke"],
               "stroke": "#ffffff", "font": 12, "bold": False, "text": TEXT, "decoration": True}
        nodes.append(dot)
        if vertical:
            left = j % 2 == 0
            pts = [(-7 if left else 7, pos[j]), (-40 if left else 40, pos[j])]
        else:
            above = j % 2 == 0
            pts = [(pos[j], -7 if above else 7), (pos[j], -40 if above else 40)]
        edges.append({"src": dot["id"], "dst": b["id"], "points": pts, "label": "", "heads": "none",
                      "dashed": False, "stroke": b["stroke"], "width": 1.4, "label_at": None, "label_size": (0, 0),
                      "label_lines": [], "decoration": True})
    edges.insert(0, {"src": None, "dst": None, "points": axis, "label": "", "heads": "end", "dashed": False,
                     "stroke": "#555555", "width": 3, "label_at": None, "label_size": (0, 0), "label_lines": [],
                     "decoration": True, "axis": True})
    return {"nodes": nodes, "edges": edges, "groups": []}
