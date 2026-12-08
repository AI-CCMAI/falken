"""Diagrams: infrastructure, C4 and UML drawings (boxes of a type, nested groups, swimlanes), and the pictures of
their types.

Layout:
- Nested groups (zones inside zones, a system boundary, a deployment node): each group is laid out on its own, from
  the inside out, and then placed as one box among the boxes and groups beside it (`nested`).
- Infrastructure goes left to right from the outside in (people, internet, the edge, the DMZ, applications, data,
  backups: kinds.TIER), the tiers used as hints where the arrows say nothing.
- Class diagrams put the general class above: an arrow to a parent (inheritance, implementation) and a whole's
  diamond (composition, aggregation) are laid out upward.
- Activity diagrams with swimlanes: one column per lane, the rows of the layers shared by all lanes.

Pictures: `icon_marks` draws each type with the same marks as the rest of the drawing (fills, outlines, lines,
text), so SVG, PNG and PDF show the same picture and no outside file is needed.
"""
import math
import re

import diagrams_kinds as K
from diagrams_text import MAX_GROUP_DEPTH, text_width
from diagrams_layout import (EDGE, FONT, GROUP_FILL, GROUP_STROKE, LINE, TEXT, colours, ellipse, label_size,
                             layered, lines_width, make_edge, make_node, rounded, wrap)

ICON = 48           # the side of an infrastructure picture
INK = "#37474f"     # the pictures' lines
ICON_FILL = {"server": "#cfd8dc", "vm": "#d1c4e9", "container": "#b3e5fc", "database": "#c5e1a5",
             "storage": "#c5e1a5", "loadbalancer": "#ffe0b2", "firewall": "#ffab91", "router": "#b2dfdb",
             "switch": "#b2dfdb", "internet": "#e3f2fd", "user": "#bbdefb", "laptop": "#cfd8dc", "phone": "#cfd8dc",
             "dns": "#fff9c4", "mail": "#fff9c4", "web": "#bbdefb", "queue": "#f8bbd0", "cache": "#ffecb3",
             "backup": "#d7ccc8", "vpn": "#c8e6c9"}
LABEL_BELOW = set(ICON_FILL) | {"uml.actor"}
CLASS_TYPES = ("uml.class", "uml.interface", "uml.abstract", "uml.enum")
STEREO = {"uml.interface": "«interface»", "uml.abstract": "«abstract»", "uml.enum": "«enumeration»"}
ZONE_FILL = {"zone": ("#f3f8fd", "#7aa7d6"), "boundary": ("none", "#666666"), "lane": ("#fafafa", "#9e9e9e"),
             "system": ("#ffffff", "#555555"), "node": ("#f5f5f5", "#666666"), "package": ("#fffde7", "#9e9d24")}
# zones inside zones: each depth a little darker, so a subnet stands out in its VPC
ZONE_DEPTH = ["#f3f8fd", "#e6f0fa", "#d9e8f6", "#cde0f2"]
DIRECTION = {"infrastructure": "right", "c4": "down", "class": "down", "usecase": "right", "state": "down",
             "activity": "down", "component": "down"}
UPWARD = ("inherit", "implement", "compose", "aggregate")


# --- Boxes of a type ---------------------------------------------------------------------------------

def typed_node(dg, key, kind):
    """The box of a node of a type: its size and what is written in it."""
    n = dg.nodes[key]
    t = n.type
    if t in ICON_FILL or t == "uml.actor":
        lines = wrap(n.label, 12, 130)
        tw = lines_width(lines, 12)
        th = len(lines) * 12 * LINE
        icon = ICON if t != "uml.actor" else 54
        iw = ICON if t != "uml.actor" else 34
        # the box is as high above the picture's middle as below it, so that lines meet the picture
        h = icon + 2 * (th + 6)
        return {"key": key, "label": n.label, "lines": lines, "shape": "icon", "type": t, "x": 0, "y": 0,
                "w": max(tw + 6, iw), "h": h, "icon": (iw, icon), "fill": "none", "stroke": "none", "font": 12,
                "bold": False, "text": TEXT}
    if t in CLASS_TYPES:
        return class_node(dg, key)
    if t and t.startswith("c4."):
        return c4_node(dg, key)
    if t in ("uml.initial", "uml.final"):
        d = 26 if t == "uml.initial" else 30
        return {"key": key, "label": n.label, "lines": [], "shape": "dot" if t == "uml.initial" else "final",
                "type": t, "x": 0, "y": 0, "w": d, "h": d, "fill": "#000000", "stroke": "#000000", "font": 12,
                "bold": False, "text": TEXT, "decoration_label": n.label}
    if t in ("uml.fork", "uml.join"):
        return {"key": key, "label": n.label, "lines": [], "shape": "bar", "type": t, "x": 0, "y": 0, "w": 140,
                "h": 8, "fill": "#000000", "stroke": "#000000", "font": 12, "bold": False, "text": TEXT}
    if t in ("uml.decision", "uml.merge"):
        if t == "uml.merge" or fold_label(n.label) in ("merge", "?", ""):
            return {"key": key, "label": "" if t == "uml.merge" else n.label, "lines": [], "shape": "decision",
                    "type": t, "x": 0, "y": 0, "w": 36, "h": 36, "fill": "#fff8e1", "stroke": "#8d6e00", "font": 12,
                    "bold": False, "text": TEXT}
        node = make_node(dg, key, "decision", "yellow", size=12)
        node["type"] = t
        return node
    if t == "uml.usecase":
        lines = wrap(n.label, 12, 150)
        tw, th = lines_width(lines, 12), len(lines) * 12 * LINE
        fill, stroke = colours(n.color or "#fff3e0")
        return {"key": key, "label": n.label, "lines": lines, "shape": "ellipse", "type": t, "x": 0, "y": 0,
                "w": max(tw * 1.35 + 34, 120), "h": max(th * 1.5 + 22, 52), "fill": fill, "stroke": "#a1662f",
                "font": 12, "bold": False, "text": TEXT}
    if t in ("uml.state", "uml.action"):
        node = make_node(dg, key, "round" if t == "uml.action" else "card", "green" if t == "uml.state" else "blue",
                         size=12)
        node["type"] = t
        if t == "uml.state":
            node["shape"] = "state"
        return node
    if t in ("uml.component", "uml.node", "uml.artifact"):
        stereo = {"uml.component": "", "uml.node": "«node»", "uml.artifact": "«artifact»"}[t]
        lines = wrap(n.label, 12, 160)
        allx = ([stereo] if stereo else []) + lines
        tw, th = lines_width(allx, 12, True), len(allx) * 12 * LINE
        fill = {"uml.component": "#e3f2fd", "uml.node": "#eceff1", "uml.artifact": "#ffffff"}[t]
        extra = 30 if t == "uml.component" else 12
        return {"key": key, "label": n.label, "lines": allx, "bold_from": 1 if stereo else 0,
                "shape": t.split(".")[1], "type": t, "x": 0, "y": 0, "w": max(tw + 24 + extra, 120),
                "h": max(th + 22 + (10 if t == "uml.node" else 0), 50), "fill": n.color or fill, "stroke": "#455a64",
                "font": 12, "bold": False, "text": TEXT}
    return make_node(dg, key, "box")


def fold_label(t):
    return " ".join(str(t or "").lower().split())


def class_node(dg, key):
    n = dg.nodes[key]
    t = n.type
    head = ([STEREO[t]] if t in STEREO else []) + wrap(n.label, 13, 220, True)
    attrs = [m for a in n.extra.get("attrs") or [] for m in wrap(a, 12, 260)]
    methods = [m for a in n.extra.get("methods") or [] for m in wrap(a, 12, 260)]
    w = max(lines_width(head, 13, True), lines_width(attrs + methods, 12)) + 20
    hh = len(head) * 13 * LINE + 10
    ah = len(attrs) * 12 * LINE + 8 if attrs else 10
    mh = len(methods) * 12 * LINE + 8 if methods else 10
    fill = n.color or ("#fff8e1" if t == "uml.interface" else "#e8f0fb")
    return {"key": key, "label": n.label, "lines": head, "shape": "class", "type": t, "x": 0, "y": 0,
            "w": max(w, 120), "h": hh + ah + mh, "parts": [(head, hh), (attrs, ah), (methods, mh)],
            "fill": fill, "stroke": "#3b5b85", "font": 12, "bold": False, "text": TEXT}


def c4_node(dg, key):
    n = dg.nodes[key]
    t = n.type
    fill, stroke, ink = K.C4_COLOURS.get(t, K.C4_COLOURS["c4.system"])
    if n.color:
        fill, stroke = colours(n.color)
    name = wrap(n.label, 14, 200, True)
    kind_word = K.C4_TYPE_NAME.get(t, "")
    if t in ("c4.external_person", "c4.external_system"):
        kind_word = "External " + kind_word.lower()
    tech = n.extra.get("tech")
    second = wrap(f"[{kind_word}: {tech}]" if tech else f"[{kind_word}]", 11, 200)
    desc = wrap(n.extra.get("desc") or "", 11, 200) if n.extra.get("desc") else []
    lines = name + second + ([""] if desc else []) + desc
    sizes = [14] * len(name) + [11] * len(second) + ([6] if desc else []) + [11] * len(desc)
    tw = max(lines_width(name, 14, True), lines_width(second + desc, 11))
    th = sum(s * LINE for s in sizes)
    person = t in ("c4.person", "c4.external_person")
    w = max(tw + 28, 170)
    h = max(th + 26, 90) + (44 if person else 0)
    return {"key": key, "label": n.label, "lines": lines, "sizes": sizes, "bold_lines": len(name),
            "shape": "person" if person else ("c4db" if t == "c4.database" else "c4box"), "type": t,
            "x": 0, "y": 0, "w": w, "h": h, "fill": fill, "stroke": stroke, "font": 11, "bold": False, "text": ink,
            "person_head": 44 if person else 0, "desc": n.extra.get("desc") or "", "tech": tech or ""}


# --- Layout --------------------------------------------------------------------------------------------

def layout(dg, keys, kind, direction):
    direction = direction or DIRECTION.get(kind, "down")
    nodes = {}
    for k in keys:
        n = dg.nodes[k]
        if n.type:
            nodes[k] = typed_node(dg, k, kind)
        else:
            shape = n.shape or ("note" if False else "box")
            nodes[k] = make_node(dg, k, shape)
    edges = [e for e in dg.edges if e.src in nodes and e.dst in nodes]
    lanes = [g for g in dg.groups if dg.group_kind(g[0]) == "lane" and g[1]]
    if kind == "activity" and lanes:
        d = swimlanes(dg, keys, nodes, edges, direction)
    else:
        d = nested(dg, keys, nodes, edges, kind, direction)
    finish_edges(dg, d, nodes, edges, kind)
    if kind == "c4":
        legend(d, {dg.nodes[k].type for k in keys})
    return d


def tier_of(dg, k):
    return K.TIER.get(dg.nodes[k].type)


def nested(dg, keys, nodes, edges, kind, direction):
    """Boxes in groups in groups: every group laid out from the inside out, then placed among its neighbours."""
    ortho = kind in ("class", "activity", "component", "infrastructure")
    names = [g[0] for g in dg.groups]
    members = {g[0]: [k for k in g[1] if k in nodes] for g in dg.groups}
    parent = {}
    for name in names:
        q = dg.group_parent(name)
        parent[name] = q if q in members and q != name else None
    for name in names:   # a loop of parents (a hand-made file can say anything) is cut where it closes
        seen, p = [name], parent[name]
        while p is not None:
            if p in seen:
                parent[seen[-1]] = None
                break
            seen.append(p)
            p = parent.get(p)

    for name in names:   # no deeper than the description allows (a hand-made file can nest anything)
        chain, p = 0, parent[name]
        while p is not None and chain < len(names):
            chain += 1
            p = parent.get(p)
        if chain >= MAX_GROUP_DEPTH:
            parent[name] = None
    full = set()          # the groups with a box in them, or in a group in them (iteratively: no recursion)
    for name in names:
        if members[name]:
            p, steps = name, 0
            while p is not None and p not in full and steps <= len(names):
                full.add(p)
                p, steps = parent.get(p), steps + 1
    live = [g for g in names if g in full]
    inside = {k: g for g in live for k in members[g]}
    children = {g: [c for c in live if parent.get(c) == g] for g in live}
    children[None] = [g for g in live if parent.get(g) is None]

    def where(k):
        """The chain of groups a box is in, outermost first."""
        chain = []
        g = inside.get(k)
        while g:
            chain.insert(0, g)
            g = parent.get(g)
        return chain
    chains = {k: where(k) for k in keys}
    entered = {e.dst for e in edges if e.src != e.dst} | {e.src for e in edges if e.heads == "both"}
    groups_out = []
    placed_routes = {}    # edge index -> (points, label place) relative to the group laid out

    def lay(container, depth):
        """Lays out what is directly in a group (None: the drawing) and returns (w, h, items) with items placed
        relative to the group's top left: ("n", key, x, y) and ("g", name, x, y, w, h, inner items)."""
        items = [("g", c) for c in children.get(container, [])]
        items += [("n", k) for k in keys if (inside.get(k) == container if container else k not in inside)]
        inner = {}
        sizes = []
        for t, v in items:
            if t == "g":
                inner[v] = lay(v, depth + 1)
                sizes.append((inner[v][0], inner[v][1]))
            else:
                sizes.append((nodes[v]["w"], nodes[v]["h"]))
        idx = {it: i for i, it in enumerate(items)}
        level = len(where_container(container))

        def item_of(k):
            ch = chains[k]
            if ch[:level] != where_container(container):
                return None
            if len(ch) > level:
                return idx.get(("g", ch[level]))
            return idx.get(("n", k))
        pairs, direct = [], []
        for ei, e in enumerate(edges):
            a, b = item_of(e.src), item_of(e.dst)
            if a is None or b is None:
                continue
            up = e.rel in UPWARD and kind == "class"
            if items[a][0] == "n" and items[b][0] == "n":
                direct.append((ei, len(pairs), up))
                pairs.append((b, a) if up else (a, b))
            elif a != b and (a, b) not in pairs and (b, a) not in pairs:
                pairs.append((b, a) if up else (a, b))
        real = len(pairs)
        if kind == "infrastructure":
            pairs += tier_hints(dg, items, inner, pairs, entered)
        labels = {pi for ei, pi, _ in direct if edges[ei].label}
        gap_d = 70 if kind in ("infrastructure", "c4", "usecase") else 56
        if direction in ("right", "left"):   # the words of the lines go across the gaps between the layers
            widest = max((label_size(edges[ei].label)[1][0] for ei, _, _ in direct if edges[ei].label), default=0)
            gap_d = max(gap_d, widest + 46)
        pos, routes = layered(sizes, pairs, direction, ortho, gap_b=40 if depth == 0 else 34, gap_d=gap_d,
                              labels=labels)
        gk = dg.group_kind(container) if container else None
        pad, top, bottom = 18, {"node": 44, "package": 38, "boundary": 18, "system": 36}.get(gk, 32), 18
        if gk == "boundary":
            bottom = 34
        if container is None:
            pad, top, bottom = 0, 0, 0
        minx = min((p[0] - s[0] / 2 for p, s in zip(pos, sizes)), default=0)
        miny = min((p[1] - s[1] / 2 for p, s in zip(pos, sizes)), default=0)
        maxx = max((p[0] + s[0] / 2 for p, s in zip(pos, sizes)), default=0)
        maxy = max((p[1] + s[1] / 2 for p, s in zip(pos, sizes)), default=0)
        for ei, pi, up in direct:
            pts, at = routes[pi]
            for x, y in pts:
                minx, maxx, miny, maxy = min(minx, x), max(maxx, x), min(miny, y), max(maxy, y)
        w = maxx - minx + 2 * pad
        h = maxy - miny + bottom + top
        if container is not None:
            w = max(w, text_width(container, 12, True) + 2 * pad + (140 if gk == "boundary" else 60 if gk == "node"
                                                                      else 20))
        ox, oy = pad - minx + (w - (maxx - minx + 2 * pad)) / 2, top - miny
        placed = []
        for (t, v), (cx, cy), s in zip(items, pos, sizes):
            x, y = cx - s[0] / 2 + ox, cy - s[1] / 2 + oy
            if t == "g":
                placed.append(("g", v, x, y, s[0], s[1], inner[v][2]))
            else:
                placed.append(("n", v, x, y))
        for ei, pi, up in direct:
            pts, at = routes[pi]
            pts = [(x + ox, y + oy) for x, y in pts]
            if up:
                pts = pts[::-1]
            placed_routes[ei] = (container, pts, (at[0] + ox, at[1] + oy) if at else None)
        return w, h, placed

    def where_container(container):
        chain = []
        g = container
        while g:
            chain.insert(0, g)
            g = parent.get(g)
        return chain
    _, _, top_items = lay(None, 0)
    origin = {None: (0.0, 0.0)}

    def put(items, ox, oy, depth):
        for it in items:
            if it[0] == "n":
                _, k, x, y = it
                nodes[k]["x"], nodes[k]["y"] = ox + x, oy + y
            else:
                _, name, x, y, w, h, inner_items = it
                gk = dg.group_kind(name) or ("zone" if kind == "infrastructure" else None)
                fill, stroke = ZONE_FILL.get(gk, (GROUP_FILL, GROUP_STROKE))
                if gk == "zone":
                    fill = ZONE_DEPTH[min(depth, len(ZONE_DEPTH) - 1)]
                gid = f"g{names.index(name) + 1}"
                groups_out.append({"id": gid, "name": name, "x": ox + x, "y": oy + y, "w": w, "h": h, "fill": fill,
                                   "stroke": stroke, "kind": gk, "parent": None, "depth": depth,
                                   "level": dg.group_info.get(name, {}).get("level") if gk == "boundary" else None,
                                   "_name": name})
                origin[name] = (ox + x, oy + y)
                put(inner_items, ox + x, oy + y, depth + 1)
    put(top_items, 0.0, 0.0, 0)
    gid_of = {g["_name"]: g["id"] for g in groups_out}
    for g in groups_out:
        p = parent.get(g["_name"])
        g["parent"] = gid_of.get(p)
    ids = {k: f"n{i + 1}" for i, k in enumerate(keys)}
    for k in keys:
        nodes[k]["id"] = ids[k]
        if inside.get(k):
            nodes[k]["group"] = gid_of.get(inside[k])
    out_edges = []
    used = []
    for ei, e in enumerate(edges):
        if ei in placed_routes:
            _, pts, _ = placed_routes[ei]
            ox, oy = origin[placed_routes[ei][0]]
            used.extend(((p[0] + ox, p[1] + oy), (q[0] + ox, q[1] + oy)) for p, q in zip(pts, pts[1:]))
    titles = [{"x": t[0], "y": t[1], "w": t[2] - t[0], "h": t[3] - t[1]} for t in group_titles(groups_out)]
    taken = [(g["x"] + 6, g["y"] + 4, g["x"] + 18 + text_width(g["name"], 12, True), g["y"] + 26)
             if g.get("kind") != "boundary" else
             (g["x"] + 6, g["y"] + g["h"] - 26, g["x"] + 130 + text_width(g["name"], 12, True), g["y"] + g["h"] - 2)
             for g in groups_out]
    made = {}
    for ei, e in enumerate(edges):
        if ei in placed_routes:
            container, pts, at = placed_routes[ei]
            ox, oy = origin[container]
            pts = [(x + ox, y + oy) for x, y in pts]
            at = (at[0] + ox, at[1] + oy) if at else None
            if not ortho and e.src != e.dst and len(pts) >= 2:
                from diagrams_layout import clip
                pts = [clip(nodes[e.src], pts[1])] + pts[1:-1] + [clip(nodes[e.dst], pts[-2])]
                at = None
            made[ei] = make_edge(e, ids[e.src], ids[e.dst], pts, at if e.label else None)
            if e.label and made[ei].get("label_at"):
                taken.append(label_box(made[ei]))
    labels_in_way = [{"x": t[0], "y": t[1], "w": t[2] - t[0], "h": t[3] - t[1]} for t in taken]
    frames = [g for g in groups_out]
    for ei, e in enumerate(edges):
        if ei not in made:
            pts = elbow(nodes[e.src], nodes[e.dst], direction, ortho, list(nodes.values()) + labels_in_way, used,
                        titles, frames)
            made[ei] = make_edge(e, ids[e.src], ids[e.dst], pts, None)
            made[ei]["label_at"] = None
            made[ei]["_cross"] = True
        out_edges.append(made[ei])
    for e, oe in zip(edges, out_edges):
        if oe.pop("_cross", False) and e.label:
            lines = [(min(p[0], q[0]) - 2, min(p[1], q[1]) - 2, max(p[0], q[0]) + 2, max(p[1], q[1]) + 2)
                     for other in out_edges if other is not oe
                     for p, q in zip(other["points"], other["points"][1:])]   # (words not across other lines)
            oe["label_at"] = free_label_at(e, oe["points"], taken + lines + [
                (n["x"], n["y"], n["x"] + n["w"], n["y"] + n["h"]) for n in nodes.values()])
            taken.append(label_box(oe))
    groups_out.sort(key=lambda g: g["depth"])
    for g in groups_out:
        g.pop("_name", None)
    return {"nodes": [nodes[k] for k in keys], "edges": out_edges, "groups": groups_out}


def label_box(oe):
    (lx, ly), (w, h) = oe["label_at"], oe["label_size"]
    return (lx - w / 2 - 3, ly - h / 2 - 2, lx + w / 2 + 3, ly + h / 2 + 2)


def free_label_at(e, pts, taken):
    """Where the words of a line between groups go: on one of its pieces long enough for them (on it, or beside it
    when it is upright), the last piece first (lines from one box part on their way to different boxes), over as
    little else as can be."""
    from diagrams_layout import midpoint
    lw, lh = label_size(e.label)[1]
    pieces = list(zip(pts, pts[1:]))
    order = [len(pieces) - 1, 0] + list(range(1, len(pieces) - 1))
    best, best_cost = None, None
    for i in order:
        (x1, y1), (x2, y2) = pieces[i]
        if abs(x2 - x1) < lw + 30 and abs(y2 - y1) < lh + 24:
            continue
        upright = abs(x2 - x1) < 0.5
        for f in (0.5, 0.35, 0.65, 0.2, 0.8):
            at = (x1 + (x2 - x1) * f, y1 + (y2 - y1) * f)
            for side in ((0, lw / 2 + 5, -lw / 2 - 5) if upright else (0,)):
                c = (at[0] + side, at[1])
                box = (c[0] - lw / 2 - 3, c[1] - lh / 2 - 2, c[0] + lw / 2 + 3, c[1] + lh / 2 + 2)
                cost = sum(max(0, min(box[2], t[2]) - max(box[0], t[0])) * max(0, min(box[3], t[3]) - max(box[1], t[1]))
                           for t in taken)
                if best_cost is None or cost < best_cost:
                    best, best_cost = c, cost
                if cost == 0:
                    return c
    return best or midpoint(pts)


def group_titles(groups):
    """The places of the groups' names (lines and words keep off them)."""
    out = []
    for g in groups:
        k = g.get("kind")
        tw = text_width(g["name"], 12, True)
        if k == "boundary":
            out.append((g["x"] + 6, g["y"] + g["h"] - 26, g["x"] + 130 + tw, g["y"] + g["h"] - 2))
        elif k == "node":
            out.append((g["x"] + 6, g["y"] + 12, g["x"] + 70 + tw, g["y"] + 36))
        elif k in ("lane", "system"):
            continue
        else:
            out.append((g["x"] + 6, g["y"] + 4, g["x"] + 18 + tw, g["y"] + 26))
    return out


def tier_hints(dg, items, inner, pairs, entered):
    """Pretend arrows from each tier to the next, for the boxes and groups no arrow places."""
    def tier(it):
        t, v = it
        if t == "n":
            return tier_of(dg, v)
        ts = [tier_of(dg, k) for k in group_keys(inner[v][2])]
        ts = [x for x in ts if x is not None]
        return min(ts) if ts else None
    tiers = [tier(it) for it in items]
    has_in = {b for a, b in pairs}
    for i, (t, v) in enumerate(items):
        if (t == "n" and v in entered) or (t == "g" and any(k in entered for k in group_keys(inner[v][2]))):
            has_in.add(i)
    hints = []
    for i, t in enumerate(tiers):
        if t is None or i in has_in:
            continue
        before = [(tiers[j], j) for j in range(len(items)) if tiers[j] is not None and tiers[j] < t]
        if before:
            best = max(x for x, _ in before)
            j = [j for x, j in before if x == best][0]
            if (j, i) not in pairs and (i, j) not in pairs:
                hints.append((j, i))
    return hints


def group_keys(items):
    out = []
    for it in items:
        if it[0] == "n":
            out.append(it[1])
        else:
            out += group_keys(it[6])
    return out


def crosses(pts, boxes, skip):
    """How many of the boxes (but those it joins) a square line passes through."""
    hit = 0
    for bx in boxes:
        if bx is skip[0] or bx is skip[1]:
            continue
        for (x1, y1), (x2, y2) in zip(pts, pts[1:]):
            lx, hx, ly, hy = min(x1, x2), max(x1, x2), min(y1, y2), max(y1, y2)
            if lx < bx["x"] + bx["w"] - 1 and hx > bx["x"] + 1 and ly < bx["y"] + bx["h"] - 1 and hy > bx["y"] + 1:
                hit += 1
                break
    return hit


def inside_frame(n, f):
    cx, cy = n["x"] + n["w"] / 2, n["y"] + n["h"] / 2
    return f["x"] < cx < f["x"] + f["w"] and f["y"] < cy < f["y"] + f["h"]


def border_cost(pts, frames, a, b):
    """How much a square line goes along or across group frames more than it must: each crossing of a frame's
    border past the one needed to leave or enter it, and each piece running within 8 points along a border."""
    cost = 0
    for f in frames:
        x0, y0, x1, y1 = f["x"], f["y"], f["x"] + f["w"], f["y"] + f["h"]
        hits = 0
        for (px, py), (qx, qy) in zip(pts, pts[1:]):
            lx, hx, ly, hy = min(px, qx), max(px, qx), min(py, qy), max(py, qy)
            if abs(py - qy) < 0.5:   # across
                hits += sum(1 for bx in (x0, x1) if lx < bx < hx and y0 <= py <= y1)
                if hx - lx > 10 and min(hx, x1) - max(lx, x0) > 10 and min(abs(py - y0), abs(py - y1)) < 14:
                    cost += 1
            else:                    # up and down
                hits += sum(1 for by in (y0, y1) if ly < by < hy and x0 <= px <= x1)
                if hy - ly > 10 and min(hy, y1) - max(ly, y0) > 10 and min(abs(px - x0), abs(px - x1)) < 14:
                    cost += 1
        need = 1 if inside_frame(a, f) != inside_frame(b, f) else 0
        cost += max(0, hits - need)
    return cost


def overlaps(pts, used):
    """Whether a square line runs along a piece of another (the two would read as one)."""
    for (x1, y1), (x2, y2) in zip(pts, pts[1:]):
        for (u1, v1), (u2, v2) in used:
            if abs(x1 - x2) < 0.5 and abs(u1 - u2) < 0.5 and abs(x1 - u1) < 4:
                if min(max(y1, y2), max(v1, v2)) - max(min(y1, y2), min(v1, v2)) > 2:
                    return True
            if abs(y1 - y2) < 0.5 and abs(v1 - v2) < 0.5 and abs(y1 - v1) < 4:
                if min(max(x1, x2), max(u1, u2)) - max(min(x1, x2), min(u1, u2)) > 2:
                    return True
    return False


def elbow(a, b, direction, ortho=True, boxes=(), used=None, titles=(), frames=()):
    """A line between boxes in different groups: square, from the side facing the other box, round the boxes in
    the way when it can, and not along or through the frames of the groups (`frames`) more than it must."""
    own = [f for f in frames if inside_frame(a, f) != inside_frame(b, f)]
    acx, acy = a["x"] + a["w"] / 2, a["y"] + a["h"] / 2
    bcx, bcy = b["x"] + b["w"] / 2, b["y"] + b["h"] / 2
    if a is b:
        x = a["x"] + a["w"]
        return [(x, acy - 8), (x + 22, acy - 8), (x + 22, acy + 8), (x, acy + 8)]
    if not ortho:
        from diagrams_layout import clip
        line = [clip(a, (bcx, bcy)), clip(b, (acx, acy))]
        if not crosses(line, boxes, (a, b)):
            return line
    cands = []

    def room(n):
        return max(0.0, (n["icon"][1] if n.get("shape") == "icon" else n["h"]) / 2 - 6)
    offs_a = [o for o in (0, -10, 10, -18, 18) if abs(o) <= room(a)]
    offs_b = [o for o in (0, -10, 10, -18, 18) if abs(o) <= room(b)]
    if b["x"] >= a["x"] + a["w"] + 10 or a["x"] >= b["x"] + b["w"] + 10:
        right = b["x"] > a["x"]
        x1 = a["x"] + a["w"] if right else a["x"]
        x2 = b["x"] if right else b["x"] + b["w"]
        lo, hi = max(acy - room(a), bcy - room(b)), min(acy + room(a), bcy + room(b))
        if lo <= hi:
            y = min(max((acy + bcy) / 2, lo), hi)
            cands.append([(x1, y), (x2, y)])
        for ob in offs_b:
            for oa in offs_a:
                ya, yb = acy + oa, bcy + ob
                if abs(ya - yb) < 2:
                    cands.append([(x1, ya), (x2, ya)])
                    continue
                for f in (0.5, 0.25, 0.75, 0.1, 0.9):
                    mx = x1 + (x2 - x1) * f
                    cands.append([(x1, ya), (mx, ya), (mx, yb), (x2, yb)])
        # round the boxes in the way, above them or below
        between = [n for n in boxes if n is not a and n is not b and
                   min(x1, x2) < n["x"] + n["w"] and n["x"] < max(x1, x2) and
                   min(acy, bcy) - 30 < n["y"] + n["h"] and n["y"] < max(acy, bcy) + 30]
        if between or own:
            s1 = 14 if right else -14
            for yr in ([min(n["y"] for n in between) - 12, max(n["y"] + n["h"] for n in between) + 12]
                       if between else []) + \
                    [v for f in own for v in (f["y"] - 18, f["y"] + f["h"] + 18)]:
                cands.append([(x1, acy), (x1 + s1, acy), (x1 + s1, yr), (x2 - s1, yr), (x2 - s1, bcy),
                              (x2, bcy)])
        from_top = acy < b["y"]
        if (acy < b["y"] or acy > b["y"] + b["h"]) and (from_top or b.get("shape") != "icon"):
            yb = b["y"] if from_top else b["y"] + b["h"]
            cands.append([(x1, acy), (bcx, acy), (bcx, yb)])
    if b["y"] >= a["y"] + a["h"] + 10 or a["y"] >= b["y"] + b["h"] + 10:
        below = b["y"] > a["y"]
        y1 = a["y"] + a["h"] if below else a["y"]
        y2 = b["y"] if below else b["y"] + b["h"]
        def wroom(n):
            return max(0.0, n["w"] / 2 - 10)
        for ox in (0, -14, 14, -28, 28):
            if abs(ox) > min(wroom(a), wroom(b)):
                continue
            xa, xb2 = acx + ox, bcx + ox
            if abs(xa - xb2) < 2:
                cands.append([(xa, y1), (xb2, y2)])
            for f in (0.5, 0.25, 0.75, 0.1, 0.9):
                my = y1 + (y2 - y1) * f
                cands.append([(xa, y1), (xa, my), (xb2, my), (xb2, y2)])
        between = [n for n in boxes if n is not a and n is not b and
                   min(y1, y2) < n["y"] + n["h"] and n["y"] < max(y1, y2) and
                   min(acx, bcx) - 30 < n["x"] + n["w"] and n["x"] < max(acx, bcx) + 30]
        if between or own:
            for xr in [max([n["x"] + n["w"] for n in between] + [a["x"] + a["w"], b["x"] + b["w"]]) + 9,
                       min([n["x"] for n in between] + [a["x"], b["x"]]) - 9] + \
                    [v for f in own for v in (f["x"] + f["w"] + 18, f["x"] - 18)]:
                xa = a["x"] + a["w"] if xr > acx else a["x"]
                xb3 = b["x"] + b["w"] if xr > bcx else b["x"]
                cands.append([(xa, acy), (xr, acy), (xr, bcy), (xb3, bcy)])
        xb = b["x"] if acx < b["x"] else b["x"] + b["w"]
        if (acx < b["x"] or acx > b["x"] + b["w"]) and not (below and a.get("shape") == "icon"):
            cands.append([(acx, y1), (acx, bcy), (xb, bcy)])
    if not cands:
        from diagrams_layout import clip
        return [clip(a, (bcx, bcy)), clip(b, (acx, acy))]
    best = min(cands, key=lambda c: (crosses(c, boxes, (a, b)), border_cost(c, frames, a, b),
                                     overlaps(c, used or []), len(c) + 2 * crosses(c, titles, (None, None))))
    if used is not None:
        used.extend(zip(best, best[1:]))
    return best


def swimlanes(dg, keys, nodes, edges, direction):
    """An activity diagram with lanes: layers shared by all lanes, one column per lane."""
    lane_names = [g[0] for g in dg.groups if dg.group_kind(g[0]) == "lane" and g[1]]
    lane_of = {}
    for g in dg.groups:
        if g[0] in lane_names:
            for k in g[1]:
                lane_of.setdefault(k, g[0])
    for _ in range(len(keys)):   # a box in no lane (the start, often) goes in its neighbour's
        changed = False
        for e in edges:
            for a, b in ((e.src, e.dst), (e.dst, e.src)):
                if a not in lane_of and b in lane_of:
                    lane_of[a] = lane_of[b]
                    changed = True
        if not changed:
            break
    idx = {k: i for i, k in enumerate(keys)}
    sizes = [(nodes[k]["w"], nodes[k]["h"]) for k in keys]
    pos, _ = layered(sizes, [(idx[e.src], idx[e.dst]) for e in edges], "down", True, gap_d=46,
                     labels={i for i, e in enumerate(edges) if e.label})
    # rows: the boxes with the same middle height
    rows = {}
    for k in keys:
        rows.setdefault(round(pos[idx[k]][1], 1), []).append(k)
    cols = ([None] if any(k not in lane_of for k in keys) else []) + lane_names
    width = {c: 0.0 for c in cols}
    for y, ks in rows.items():
        for c in cols:
            mine = [k for k in ks if lane_of.get(k) == c]
            if mine:
                width[c] = max(width[c], sum(nodes[k]["w"] for k in mine) + 30 * (len(mine) - 1))
    lane_w = {c: max(width[c] + 60, 170 if c else 80, text_width(c or "", 13, True) + 30) for c in cols}
    x0 = {}
    x = 0.0
    for c in cols:
        x0[c] = x
        x += lane_w[c]
    head = 34
    for y, ks in rows.items():
        for c in cols:
            mine = sorted([k for k in ks if lane_of.get(k) == c], key=lambda k: pos[idx[k]][0])
            if not mine:
                continue
            total = sum(nodes[k]["w"] for k in mine) + 30 * (len(mine) - 1)
            cx = x0[c] + (lane_w[c] - total) / 2
            for k in mine:
                nodes[k]["x"], nodes[k]["y"] = cx, y + head + 20 - nodes[k]["h"] / 2
                cx += nodes[k]["w"] + 30
    top = min(n["y"] for n in nodes.values()) - head - 20
    bottom = max(n["y"] + n["h"] for n in nodes.values()) + 24
    for n in nodes.values():
        n["y"] -= top
    bottom -= top
    groups = []
    for i, c in enumerate(cols):
        if c is None:
            continue
        groups.append({"id": f"g{dg.groups.index(next(g for g in dg.groups if g[0] == c)) + 1}", "name": c,
                       "x": x0[c], "y": 0, "w": lane_w[c], "h": bottom, "fill": "#fafafa" if i % 2 else "#f3f6f9",
                       "stroke": "#9e9e9e", "kind": "lane", "parent": None, "depth": 0})
    ids = {k: f"n{i + 1}" for i, k in enumerate(keys)}
    gid = {g["name"]: g["id"] for g in groups}
    for k in keys:
        nodes[k]["id"] = ids[k]
        if lane_of.get(k):
            nodes[k]["group"] = gid[lane_of[k]]
    out = []
    right = max(n["x"] + n["w"] for n in nodes.values())
    for e in edges:
        a, b = nodes[e.src], nodes[e.dst]
        acx, bcx = a["x"] + a["w"] / 2, b["x"] + b["w"] / 2
        if b["y"] > a["y"] + a["h"] - 1:
            y1, y2 = a["y"] + a["h"], b["y"]
            if abs(acx - bcx) < 2:
                pts = [(acx, y1), (bcx, y2)]
            else:
                my = y2 - 14
                pts = [(acx, y1), (acx, my), (bcx, my), (bcx, y2)]
        else:   # back up (a loop): round the right
            x = max(a["x"] + a["w"], b["x"] + b["w"]) + 26
            right = max(right, x)
            pts = [(a["x"] + a["w"], a["y"] + a["h"] / 2), (x, a["y"] + a["h"] / 2), (x, b["y"] + b["h"] / 2),
                   (b["x"] + b["w"], b["y"] + b["h"] / 2)]
        at = None
        if e.label:
            lw = label_size(e.label)[1]
            if len(pts) == 4 and abs(pts[1][1] - pts[2][1]) < 0.5:   # over the piece across, by the branch
                at = ((pts[1][0] + pts[2][0]) / 2, pts[1][1] - lw[1] / 2 - 2)
            else:
                at = (pts[0][0] + lw[0] / 2 + 6, pts[0][1] + lw[1] / 2 + 3)
        out.append(make_edge(e, ids[e.src], ids[e.dst], pts, at))
    return {"nodes": [nodes[k] for k in keys], "edges": out, "groups": groups}


def finish_edges(dg, d, nodes, edges, kind):
    """The heads of each line by what it means, and lines that meet a picture rather than the box around it."""
    by_id = {n["id"]: n for n in d["nodes"]}
    for e, out in zip(edges, d["edges"]):
        rel = e.rel
        if rel and kind in ("class", "usecase", "component", "c4", "state", "activity"):
            start, end = K.REL_HEADS.get(rel, (None, "open"))
            out["head_start"], out["head_end"] = start, end
            out["rel"] = rel
            if rel in ("implement", "depend", "include", "extend"):
                out["dashed"] = True
        elif kind in ("class", "usecase", "component", "state", "activity", "c4") and e.heads in ("end", "both"):
            out["head_end"] = "open" if kind in ("class", "component", "usecase") else "block"
            if e.heads == "both":
                out["head_start"] = out["head_end"]
        if kind == "usecase" and not rel and (dg.nodes[e.src].type == "uml.actor" or
                                              dg.nodes[e.dst].type == "uml.actor"):
            out["heads"] = "none"
            out["head_end"] = out["head_start"] = None
        if e.ends:
            out["ends"] = list(e.ends)
        for side, nid in ((0, out["src"]), (-1, out["dst"])):
            n = by_id.get(nid)
            if n and n.get("shape") == "icon":
                before = out["points"]
                out["points"] = trim_to_icon(n, out["points"], side)
                if len(before) == 2 and out.get("label") and out["points"] != before:
                    (x1, y1), (x2, y2) = out["points"]
                    out["label_at"] = ((x1 + x2) / 2, (y1 + y2) / 2)


def trim_to_icon(n, pts, side):
    """Moves a line's end from the box's border to its picture's, along its last straight piece."""
    pts = list(pts)
    if len(pts) < 2:
        return pts
    iw, ih = n["icon"]
    cx, cy = n["x"] + n["w"] / 2, n["y"] + n["h"] / 2
    p, q = (pts[0], pts[1]) if side == 0 else (pts[-1], pts[-2])
    if abs(p[1] - q[1]) < 0.5 and abs(p[1] - cy) <= ih / 2:      # level: to the picture's side
        x = cx - iw / 2 if q[0] < p[0] else cx + iw / 2
        new = (x, p[1])
    elif abs(p[0] - q[0]) < 0.5 and abs(p[0] - cx) <= iw / 2:    # upright: to its top or bottom
        y = cy - ih / 2 if q[1] < p[1] else cy + ih / 2
        new = (p[0], y)
    else:
        from diagrams_layout import clip
        new = clip({"x": cx - iw / 2, "y": cy - ih / 2, "w": iw, "h": ih, "shape": "box"}, q)
    if side == 0:
        pts[0] = new
    else:
        pts[-1] = new
    return pts


def legend(d, types):
    """C4's key: one small box per kind of element in the drawing, below it."""
    shown = [(t, name) for t, name in K.C4_LEGEND if t in types or (t == "c4.external_system" and
                                                                     "c4.external_person" in types)]
    if not shown:
        return
    xs = [n["x"] + n["w"] for n in d["nodes"]] + [g["x"] + g["w"] for g in d["groups"]]
    ys = [n["y"] + n["h"] for n in d["nodes"]] + [g["y"] + g["h"] for g in d["groups"]]
    left = min([n["x"] for n in d["nodes"]] + [g["x"] for g in d["groups"]])
    y = max(ys) + 40
    x = left
    title = {"id": "legend", "key": None, "label": "Legend", "lines": ["Legend"], "shape": "text", "x": x, "y": y,
             "w": text_width("Legend", 12, True) + 8, "h": 20, "fill": "none", "stroke": "none", "font": 12,
             "bold": True, "text": TEXT, "decoration": True, "legend": True}
    d["nodes"].append(title)
    y += 24
    for i, (t, name) in enumerate(shown):
        fill, stroke, ink = K.C4_COLOURS[t]
        w = max(text_width(name, 11) + 20, 90)
        d["nodes"].append({"id": f"legend{i + 1}", "key": None, "label": name, "lines": [name], "shape": "c4box",
                           "type": t, "x": x, "y": y, "w": w, "h": 30, "fill": fill, "stroke": stroke, "font": 11,
                           "bold": False, "text": ink, "decoration": True, "legend": True})
        x += w + 10
    _ = xs


# --- Sequence diagrams: activations, frames and notes -------------------------------------------------

def sequence_extras(dg, d):
    """Adds to a laid-out sequence diagram its activation bars, frames (alt, opt, loop...), notes and actors, in
    the room `sequence` left for them."""
    nodes = [n for n in d["nodes"] if n.get("shape") == "lifeline"]
    by_key = {n["key"]: n for n in nodes}
    by_id = {n["id"]: n for n in nodes}
    msgs = [e for e in d["edges"] if e.get("message")]
    for n in nodes:
        if dg.nodes[n["key"]].type == "uml.actor":
            n["actor"] = True
    event_y = d.pop("event_y", [])
    rows = d.pop("rows", [])
    if not event_y:
        return
    at_of = {}
    for at, item in dg.events:
        at_of.setdefault(id(item), at)
    acts, open_acts = [], {}
    frames, stack = [], []
    notes = []
    for item, y in event_y:
        at = at_of.get(id(item), 0)
        if "activate" in item and item["activate"] in by_key:
            start = rows[at - 1] if 0 < at <= len(rows) else y
            open_acts.setdefault(item["activate"], []).append(start)
        elif "deactivate" in item and item["deactivate"] in by_key:
            k = item["deactivate"]
            if open_acts.get(k):
                start = open_acts[k].pop()
                end = rows[at - 1] if 0 < at <= len(rows) else y
                acts.append((k, start, max(end + 4, start + 16), len(open_acts[k])))
        elif "frame" in item:
            stack.append({"word": item["frame"], "label": item.get("label", ""), "from": at, "y": y + 4,
                          "else": []})
        elif "else" in item and stack:
            stack[-1]["else"].append((y + 4, item["else"]))
        elif item.get("end") and stack:
            f = stack.pop()
            f["to"], f["y2"], f["depth"] = at, y + 8, len(stack)
            frames.append(f)
        elif "note" in item:
            notes.append((y, item))
    last = (rows[-1] if rows else 60) + 20
    for k, starts in open_acts.items():
        for st in starts:
            acts.append((k, st, last, 0))
    for f in stack:
        f["to"], f["y2"], f["depth"] = len(rows), last + 8, len(stack)
        frames.append(f)
    act_marks = []
    for k, y1, y2, level in acts:
        n = by_key[k]
        cx = n["x"] + n["w"] / 2 + level * 5
        act_marks.append({"key": k, "x": cx - 5, "y": y1, "w": 10, "h": y2 - y1})
    for e in msgs:   # messages to and from an active participant end at its bar
        y = e["points"][0][1]
        for side in (0, -1):
            n = by_id.get(e["src"] if side == 0 else e["dst"])
            if not n:
                continue
            for a in act_marks:
                if a["key"] == n["key"] and a["y"] - 0.5 <= y <= a["y"] + a["h"] + 0.5:
                    p = e["points"][side]
                    other = e["points"][1 if side == 0 else -2]
                    x = a["x"] + a["w"] if (e["src"] == e["dst"] or other[0] > p[0]) else a["x"]
                    e["points"][side] = (x, p[1])
    d["activations"] = act_marks
    centres = sorted(n["x"] + n["w"] / 2 for n in nodes)
    out_frames = []
    for f in frames:
        inside = msgs[f["from"]:f["to"]]
        xs = [p[0] for e in inside for p in e["points"]] or centres[:2] or [0, 100]
        xs += [e["label_at"][0] + s * e["label_size"][0] / 2 for e in inside if e.get("label_at") for s in (-1, 1)]
        pad = 14 + 8 * max(0, 2 - f["depth"])
        tag = f["word"] + (f" [{f['label']}]" if f["label"] else "")
        x1, x2 = min(xs) - pad, max(xs) + pad
        x2 = max(x2, x1 + text_width(tag, 11, True) + 40)
        out_frames.append({"x": x1, "y": f["y"], "w": x2 - x1, "h": f["y2"] - f["y"], "word": f["word"],
                           "tag": tag, "else": [(yy, f"[{t}]" if t else "") for yy, t in f["else"]]})
    d["frames"] = out_frames
    out_notes = []
    for y, item in notes:
        who = [by_key[k] for k in item.get("who") or [] if k in by_key]
        if not who:
            continue
        lines = wrap(item["note"], 11, 160)
        w = lines_width(lines, 11) + 18
        h = len(lines) * 11 * LINE + 12
        if item.get("where") == "left":
            x = who[0]["x"] + who[0]["w"] / 2 - 10 - w
        elif item.get("where") == "right":
            x = who[0]["x"] + who[0]["w"] / 2 + 10
        else:
            a = min(n["x"] + n["w"] / 2 for n in who)
            b = max(n["x"] + n["w"] / 2 for n in who)
            w = max(w, b - a + 40)
            x = (a + b) / 2 - w / 2
        out_notes.append({"x": x, "y": y + 5, "w": w, "h": h, "lines": lines, "text": item["note"]})
    d["notes"] = out_notes
    bottom = max([f["y"] + f["h"] for f in out_frames] + [n["y"] + n["h"] for n in out_notes] +
                 [a["y"] + a["h"] for a in act_marks] + [0]) + 16
    for n in nodes:
        n["h"] = max(n["h"], bottom - n["y"])


def extras_bounds(d):
    """The corners of a sequence diagram's frames and notes (so that the drawing is made big enough)."""
    out = []
    for f in d.get("frames", []) + d.get("notes", []):
        out.append((f["x"], f["y"], f["x"] + f["w"], f["y"] + f["h"]))
    return out


def shift_extras(d, dx, dy):
    for f in d.get("frames", []) + d.get("notes", []) + d.get("activations", []):
        f["x"], f["y"] = round(f["x"] + dx, 1), round(f["y"] + dy, 1)
    for f in d.get("frames", []):
        f["else"] = [(round(y + dy, 1), t) for y, t in f["else"]]


# --- Pictures ---------------------------------------------------------------------------------------------

def shp(pts, fill, stroke=INK, width=1.6, dashed=False):
    return ("shape", pts, fill, stroke, width, dashed)


def ln(pts, colour=INK, width=1.6, dashed=False):
    return ("line", pts, colour, width, dashed)


def rect(x, y, w, h):
    return [(x, y), (x + w, y), (x + w, y + h), (x, y + h)]


def icon_marks(t, x, y, s=ICON, fill=None):
    """The picture of an infrastructure type in a square at (x, y) of side s."""
    f = fill or ICON_FILL.get(t, "#eceff1")
    u = s / 48.0

    def P(px, py):
        return (x + px * u, y + py * u)

    def R(px, py, w, h, r=0):
        if r:
            return rounded(x + px * u, y + py * u, w * u, h * u, r * u, 3)
        return rect(x + px * u, y + py * u, w * u, h * u)

    def E(cx, cy, rx, ry, a0=0.0, a1=2 * math.pi, steps=32):
        return ellipse(x + cx * u, y + cy * u, rx * u, ry * u, steps, a0, a1)
    out = []
    if t in ("server", "dns", "mail", "backup") and t != "mail" or t == "vm":
        if t == "vm":
            out.append(shp(R(2, 2, 44, 44, 4), "none", "#7e57c2", 1.4, True))
        top, h = (8, 32) if t == "vm" else (3, 42)
        out.append(shp(R(12, top, 24, h, 2), f))
        for i in range(3):
            yy = top + 6 + i * (h - 8) / 3
            out.append(ln([P(16, yy), P(30, yy)], INK, 1.4))
            out.append(("fill", [E(32, yy, 1.4, 1.4)], "#43a047"))
        if t == "dns":
            out.append(shp(R(4, 30, 40, 15, 3), "#fff59d"))
            out.append(("text", x + 24 * u, y + 41.5 * u, "DNS", 10 * u, True, INK, "middle"))
        if t == "backup":
            out.append(shp(R(4, 30, 40, 15, 3), "#d7ccc8"))
            out += [shp(E(16, 37.5, 4.5, 4.5), "#ffffff", INK, 1.2), shp(E(32, 37.5, 4.5, 4.5), "#ffffff", INK, 1.2)]
            out.append(ln([P(16, 33), P(32, 33)], INK, 1.2))
    elif t == "mail":
        out.append(shp(R(4, 11, 40, 27, 2), f))
        out.append(ln([P(4, 12), P(24, 27), P(44, 12)], INK, 1.6))
    elif t == "container":
        out.append(shp(R(3, 12, 42, 26, 1), f))
        for i in range(1, 7):
            xx = 3 + i * 6
            out.append(ln([P(xx, 15), P(xx, 35)], "#0277bd", 1.2))
    elif t == "database":
        out.append(shp(E(24, 9, 16, 5, math.pi, 2 * math.pi) + E(24, 39, 16, 5, 0, math.pi), f))
        out.append(shp(E(24, 9, 16, 5), f))
        out.append(ln(E(24, 19, 16, 5, 0, math.pi), INK, 1.2))
        out.append(ln(E(24, 29, 16, 5, 0, math.pi), INK, 1.2))
    elif t == "storage":
        for yy in (30, 15):
            out.append(shp(R(5, yy, 38, 12, 3), f))
            out.append(("fill", [E(37, yy + 6, 1.8, 1.8)], "#43a047"))
            out.append(ln([P(10, yy + 6), P(28, yy + 6)], INK, 1.2))
    elif t == "loadbalancer":
        out.append(shp(E(24, 24, 20, 20), f))
        out.append(ln([P(8, 24), P(22, 24)], INK, 2))
        for dy in (-11, 0, 11):
            out.append(ln([P(22, 24), P(36, 24 + dy)], INK, 2))
            out.append(("fill", [head(P(22, 24), P(39, 24 + dy * 39 / 36 * 0.98), 6 * u, 3.2 * u)], INK))
    elif t == "firewall":
        out.append(shp(R(4, 8, 40, 32), f))
        for i, yy in enumerate((16, 24, 32)):
            out.append(ln([P(4, yy), P(44, yy)], "#bf360c", 1.3))
        for i, yy in enumerate((8, 16, 24, 32)):
            for xx in ((17, 31) if i % 2 == 0 else (10, 24, 38)):
                out.append(ln([P(xx, yy), P(xx, yy + 8)], "#bf360c", 1.3))
        out.append(shp(R(4, 8, 40, 32), "none", INK, 1.6))
    elif t == "router":
        out.append(shp(E(24, 30, 20, 8, 0, math.pi) + E(24, 18, 20, 8, math.pi, 2 * math.pi), f))
        out.append(shp(E(24, 18, 20, 8), f))
        for (a, b) in (((14, 18), (20, 15)), ((34, 18), (28, 21)), ((24, 12), (24, 15)), ((24, 24), (24, 21))):
            out.append(("fill", [head(P(*a), P(*b), 4 * u, 2.5 * u)], INK))
        out.append(ln([P(13, 14), P(20, 15)], INK, 1.4))
        out.append(ln([P(35, 22), P(28, 21)], INK, 1.4))
    elif t == "switch":
        out.append(shp(R(3, 15, 42, 18, 3), f))
        out.append(ln([P(10, 21), P(36, 21)], INK, 1.6))
        out.append(("fill", [head(P(30, 21), P(39, 21), 5 * u, 3 * u)], INK))
        out.append(ln([P(12, 27), P(38, 27)], INK, 1.6))
        out.append(("fill", [head(P(18, 27), P(9, 27), 5 * u, 3 * u)], INK))
    elif t == "internet":
        blobs = [(16, 28, 10), (26, 22, 12), (35, 29, 9), (24, 32, 10)]
        for cx, cy, r in blobs:
            out.append(("fill", [E(cx, cy, r + 1.4, r + 1.4)], INK))
        for cx, cy, r in blobs:
            out.append(("fill", [E(cx, cy, r, r)], f))
    elif t == "user":
        out.append(shp(E(24, 14, 8, 8), f))
        out.append(shp(E(24, 44, 16, 16, math.pi, 2 * math.pi, 24) + [P(40, 44), P(8, 44)], f))
    elif t == "laptop":
        out.append(shp(R(9, 9, 30, 21, 2), "#90a4ae"))
        out.append(shp(R(12, 12, 24, 15), "#e3f2fd", INK, 1))
        out.append(shp([P(5, 32), P(43, 32), P(46, 38), P(2, 38)], f))
    elif t == "phone":
        out.append(shp(R(15, 3, 18, 42, 3), f))
        out.append(shp(R(17.5, 8, 13, 28), "#e3f2fd", INK, 1))
        out.append(("fill", [E(24, 40.5, 1.8, 1.8)], INK))
    elif t == "web":
        out.append(shp(R(3, 8, 42, 32, 2), f))
        out.append(shp(R(3, 8, 42, 7, 2), "#90caf9"))
        for i, c in enumerate(("#ef5350", "#ffca28", "#66bb6a")):
            out.append(("fill", [E(7 + i * 4, 11.5, 1.4, 1.4)], c))
        out.append(shp(E(24, 28, 9, 9), "#e3f2fd", INK, 1.2))
        out.append(ln(E(24, 28, 4, 9), INK, 1))
        out.append(ln([P(15, 28), P(33, 28)], INK, 1))
    elif t == "queue":
        out.append(shp(R(3, 13, 42, 22, 3), f))
        for xx in (13, 23, 33):
            out.append(shp(R(xx - 3.5, 17, 7, 14, 1), "#ffffff", INK, 1.1))
    elif t == "cache":
        out.append(shp(R(5, 6, 38, 36, 4), f))
        out.append(shp([P(27, 10), P(15, 26), P(23, 26), P(19, 38), P(33, 20), P(25, 20), P(29, 10)], "#ffb300",
                       INK, 1.2))
    elif t == "vpn":
        out.append(ln(E(24, 20, 9, 10, math.pi, 2 * math.pi, 16), INK, 3))
        out.append(ln([P(15, 20), P(15, 24)], INK, 3))
        out.append(ln([P(33, 20), P(33, 24)], INK, 3))
        out.append(shp(R(9, 23, 30, 21, 3), f))
        out.append(("fill", [E(24, 31.5, 3, 3)], INK))
        out.append(ln([P(24, 33), P(24, 38)], INK, 2))
    else:
        out.append(shp(R(4, 8, 40, 32, 4), f))
    return out


def head(p, q, length, half):
    dx, dy = q[0] - p[0], q[1] - p[1]
    d = math.hypot(dx, dy) or 1.0
    ux, uy = dx / d, dy / d
    bx, by = q[0] - ux * length, q[1] - uy * length
    return [q, (bx - uy * half, by + ux * half), (bx + uy * half, by - ux * half)]


def actor_marks(x, y, w, h, colour=INK, fill="#ffffff"):
    """A stick figure in the box (x, y, w, h)."""
    cx = x + w / 2
    r = min(w, h) * 0.16
    out = [shp(ellipse(cx, y + r + 1, r, r, 24), fill, colour, 1.6)]
    neck, hip = y + 2 * r + 1, y + h * 0.62
    out.append(ln([(cx, neck), (cx, hip)], colour, 1.6))
    out.append(ln([(x + 2, neck + (hip - neck) * 0.3), (x + w - 2, neck + (hip - neck) * 0.3)], colour, 1.6))
    out.append(ln([(x + 3, y + h - 1), (cx, hip), (x + w - 3, y + h - 1)], colour, 1.6))
    return out


def node_marks(n, text_marks, text_height):
    """The marks of a box of a type (None when the plain way of drawing boxes does)."""
    s = n.get("shape")
    t = n.get("type")
    out = []
    x, y, w, h = n["x"], n["y"], n["w"], n["h"]
    if s == "icon":
        iw, ih = n["icon"]
        cx, cy = x + w / 2, y + h / 2
        if t == "uml.actor":
            out += actor_marks(cx - iw / 2, cy - ih / 2, iw, ih)
        else:
            out += icon_marks(t, cx - ih / 2, cy - ih / 2, ih, fill_of(n))
        out += text_marks(n["lines"], cx, cy + ih / 2 + 4, n["font"], n["text"])
        return out
    if s == "class":
        parts = n["parts"]
        out.append(shp(rect(x, y, w, h), n["fill"], n["stroke"], 1.3))
        yy = y
        for i, (lines, ph) in enumerate(parts):
            if i:
                out.append(ln([(x, yy), (x + w, yy)], n["stroke"], 1.1))
            if i == 0:
                stereo = 1 if t in STEREO else 0
                th = text_height(lines, 13)
                sizes = [11] * stereo + [13] * (len(lines) - stereo)
                out += text_marks(lines, x + w / 2, yy + (ph - sum(sz * LINE for sz in sizes)) / 2, 13, n["text"],
                                  False, len(lines), sizes=sizes)
                if stereo:   # the stereotype is not bold
                    out = [m if not (m[0] == "text" and m[3] == lines[0]) else m[:5] + (False,) + m[6:] for m in out]
                if t == "uml.abstract":   # an abstract class's name in italics (a 9th field: italic)
                    out = [m + (True,) if m[0] == "text" and m[3] in lines[stereo:] and len(m) == 8 else m
                           for m in out]
                del th
            else:
                out += text_marks(lines, x + 8, yy + 4, 12, n["text"], anchor="start")
            yy += ph
        return out
    if s in ("person", "c4box", "c4db"):
        r = 10 if s != "c4box" or t != "c4.component" else 6
        if s == "person":
            hd = n["person_head"]
            body = rounded(x, y + hd * 0.62, w, h - hd * 0.62, 18, 5)
            out.append(shp(body, n["fill"], n["stroke"], 1.3))
            out.append(shp(ellipse(x + w / 2, y + hd / 2 + 1, hd / 2, hd / 2, 36), n["fill"], n["stroke"], 1.3))
            top = y + hd * 0.62 + (h - hd * 0.62 - text_height(n["lines"], 11, n.get("sizes"))) / 2 + 6
        elif s == "c4db":
            ry = 8
            body = ellipse(x + w / 2, y + ry, w / 2, ry, 40, math.pi, 2 * math.pi) + \
                ellipse(x + w / 2, y + h - ry, w / 2, ry, 40, 0, math.pi)
            out.append(shp(body, n["fill"], n["stroke"], 1.3))
            out.append(ln(ellipse(x + w / 2, y + ry, w / 2, ry, 40, 0, math.pi), n["stroke"], 1.3))
            top = y + (h - text_height(n["lines"], 11, n.get("sizes"))) / 2 + 6
        else:
            out.append(shp(rounded(x, y, w, h, r, 4), n["fill"], n["stroke"], 1.3))
            top = y + (h - text_height(n["lines"], 11, n.get("sizes"))) / 2
        if n.get("sizes"):
            out += text_marks(n["lines"], x + w / 2, top, 11, n["text"], False, n.get("bold_lines", 0),
                              sizes=n["sizes"])
        else:
            out += text_marks(n["lines"], x + w / 2, y + (h - text_height(n["lines"], 11)) / 2, 11, n["text"])
        return out
    if s == "final":
        out.append(shp(ellipse(x + w / 2, y + h / 2, w / 2, h / 2, 32), "#ffffff", "#000000", 1.6))
        out.append(("fill", [ellipse(x + w / 2, y + h / 2, w / 2 - 5, h / 2 - 5, 32)], "#000000"))
        return out
    if s == "bar":
        out.append(("fill", [rounded(x, y, w, h, 2, 2)], "#000000"))
        return out
    if s == "ellipse":
        out.append(shp(ellipse(x + w / 2, y + h / 2, w / 2, h / 2, 48), n["fill"], n["stroke"], 1.3))
        out += text_marks(n["lines"], x + w / 2, y + (h - text_height(n["lines"], 12)) / 2, 12, n["text"])
        return out
    if s == "state":
        out.append(shp(rounded(x, y, w, h, min(14, h / 2), 5), n["fill"], n["stroke"], 1.3))
        out += text_marks(n["lines"], x + w / 2, y + (h - text_height(n["lines"], n["font"])) / 2, n["font"],
                          n["text"], n.get("bold"))
        return out
    if s in ("component", "node", "artifact"):
        if s == "node":
            k = 10
            out.append(shp([(x, y + k), (x + k, y), (x + w, y), (x + w, y + h - k), (x + w - k, y + h), (x, y + h)],
                           darken(n["fill"]), n["stroke"], 1.3))
            out.append(shp(rect(x, y + k, w - k, h - k), n["fill"], n["stroke"], 1.3))
            out.append(ln([(x + w - k, y + k), (x + w, y)], n["stroke"], 1.3))
            box = (x, y + k, w - k, h - k)
        elif s == "artifact":
            k = 12
            out.append(shp([(x, y), (x + w - k, y), (x + w, y + k), (x + w, y + h), (x, y + h)], n["fill"],
                           n["stroke"], 1.3))
            out.append(ln([(x + w - k, y), (x + w - k, y + k), (x + w, y + k)], n["stroke"], 1.3))
            box = (x, y, w, h)
        else:
            out.append(shp(rect(x, y, w, h), n["fill"], n["stroke"], 1.3))
            out += component_icon(x + w - 24, y + 6)
            box = (x, y, w - 18, h)
        bx, by, bw, bh = box
        lines = n["lines"]
        bl = n.get("bold_from", 0)
        out += text_marks(lines, bx + bw / 2, by + (bh - text_height(lines, 12)) / 2, 12, n["text"])
        if bl:
            out = [m if not (m[0] == "text" and m[3] in lines[bl:]) else m[:5] + (True,) + m[6:] for m in out]
        else:
            out = [m if not (m[0] == "text" and m[3] in lines) else m[:5] + (True,) + m[6:] for m in out]
        return out
    return None


def component_icon(x, y):
    """UML's component mark: a box with two small tabs on its left."""
    return [shp(rect(x + 4, y, 14, 16), "#ffffff", "#455a64", 1.1),
            shp(rect(x, y + 3, 8, 3.5), "#ffffff", "#455a64", 1.1),
            shp(rect(x, y + 9.5, 8, 3.5), "#ffffff", "#455a64", 1.1)]


def fill_of(n):
    return n.get("icon_fill")


def darken(c):
    if not (isinstance(c, str) and c.startswith("#") and len(c) == 7):
        return "#dddddd"
    r, g, b = (int(c[i:i + 2], 16) for i in (1, 3, 5))
    return "#%02x%02x%02x" % (int(r * 0.85), int(g * 0.85), int(b * 0.85))


BOUNDARY_TAG = {"system": "[Software System]", "container": "[Container]", "enterprise": None}
BOUNDARY_C4 = {"system": ("SystemScopeBoundary", "Software System"), "container": ("ContainerScopeBoundary", "Container"),
               "enterprise": ("EnterpriseBoundary", None)}


def group_marks(g, text_marks):
    """A group's marks: a zone, a C4 boundary (dashed, its name at the bottom), a lane (its name in a header), a
    deployment node (a box in 3D), a package (a folder tab)."""
    x, y, w, h = g["x"], g["y"], g["w"], g["h"]
    k = g.get("kind")
    out = []
    if k == "boundary":
        out.append(("shape", rounded(x, y, w, h, 14, 4), "none", g["stroke"], 1.3, True))
        out.append(("text", x + 12, y + h - 10, g["name"], 12, True, "#333333", "start"))
        tag = BOUNDARY_TAG.get(g.get("level") or "system")
        if tag:
            out.append(("text", x + 12 + text_width(g["name"], 12, True) + 6, y + h - 10, tag, 10, False,
                        "#666666", "start"))
        return out
    if k == "lane":
        out.append(("shape", rect(x, y, w, h), g["fill"], g["stroke"], 1.1, False))
        out.append(("shape", rect(x, y, w, 30), "#e8eaed", g["stroke"], 1.1, False))
        out.append(("text", x + w / 2, y + 20, g["name"], 13, True, "#333333", "middle"))
        return out
    if k == "node":
        d = 10
        out.append(("shape", [(x, y + d), (x + d, y), (x + w, y), (x + w, y + h - d), (x + w - d, y + h),
                              (x, y + h)], "#e0e0e0", g["stroke"], 1.2, False))
        out.append(("shape", rect(x, y + d, w - d, h - d), g["fill"], g["stroke"], 1.2, False))
        out.append(("line", [(x + w - d, y + d), (x + w, y)], g["stroke"], 1.2, False))
        out.append(("text", x + 12, y + d + 18, "«node» " + g["name"], 12, True, "#333333", "start"))
        return out
    if k == "package":
        tw = text_width(g["name"], 12, True) + 20
        out.append(("shape", rect(x, y, tw, 22), g["fill"], g["stroke"], 1.2, False))
        out.append(("shape", rect(x, y + 22, w, h - 22), g["fill"], g["stroke"], 1.2, False))
        out.append(("text", x + 10, y + 16, g["name"], 12, True, "#333333", "start"))
        return out
    if k == "system":
        out.append(("shape", rect(x, y, w, h), "#ffffff", "#555555", 1.4, False))
        out.append(("text", x + w / 2, y + 20, g["name"], 13, True, "#333333", "middle"))
        return out
    if k == "zone":
        out.append(("shape", rounded(x, y, w, h, 8, 4), g["fill"], g["stroke"], 1.3, True))
        out.append(("text", x + 12, y + 20, g["name"], 12, True, "#1f4e79", "start"))
        return out
    return None


def edge_head(kind, p, q):
    """The marks of a line's end of the given kind at q, coming from p; and the point the line stops at."""
    dx, dy = q[0] - p[0], q[1] - p[1]
    d = math.hypot(dx, dy) or 1.0
    ux, uy = dx / d, dy / d
    if kind == "triangle":
        L, H = 14, 8
        bx, by = q[0] - ux * L, q[1] - uy * L
        tri = [q, (bx - uy * H, by + ux * H), (bx + uy * H, by - ux * H)]
        return [("shape", tri, "#ffffff", EDGE, 1.4, False)], (bx, by)
    if kind in ("diamond", "diamond_filled"):
        L, H = 20, 6.5
        mx, my = q[0] - ux * L / 2, q[1] - uy * L / 2
        bx, by = q[0] - ux * L, q[1] - uy * L
        dia = [q, (mx - uy * H, my + ux * H), (bx, by), (mx + uy * H, my - ux * H)]
        return [("shape", dia, EDGE if kind == "diamond_filled" else "#ffffff", EDGE, 1.4, False)], (bx, by)
    if kind == "open":
        L, H = 11, 5.5
        bx, by = q[0] - ux * L, q[1] - uy * L
        return [("line", [(bx - uy * H, by + ux * H), q, (bx + uy * H, by - ux * H)], EDGE, 1.4, False)], q
    return None, q


def cell_box(n):
    """The box draw.io is given for a node: a picture's own square (its words go below it), else the node's."""
    if n.get("shape") == "icon":
        iw, ih = n["icon"]
        return {"x": n["x"] + n["w"] / 2 - iw / 2, "y": n["y"] + n["h"] / 2 - ih / 2, "w": iw, "h": ih}
    return n


# --- Read back from draw.io's cells ----------------------------------------------------------------------

HEAD_NAME = {("block", "1"): "block", ("classic", "1"): "block", ("blockThin", "1"): "block",
             ("block", "0"): "triangle", ("blockThin", "0"): "triangle", ("open", "0"): "open", ("open", "1"): "open",
             ("openThin", "0"): "open", ("diamondThin", "1"): "diamond_filled", ("diamond", "1"): "diamond_filled",
             ("diamondThin", "0"): "diamond", ("diamond", "0"): "diamond"}


def head_name(arrow, fill):
    """The end of a line a draw.io arrow style draws ('block' a filled triangle, None nothing)."""
    if arrow in (None, ""):
        return "block"
    if arrow == "none":
        return None
    return HEAD_NAME.get((arrow, fill or "1"), "block")


def part_of(style, shape):
    """What a cell is that is no box of the diagram: a sequence diagram's frame, activation or note, a legend."""
    p = style.get("falkenPart")
    if p:
        return p
    if shape == "umlFrame":
        return "frame"
    if style.get("perimeter") == "orthogonalPerimeter":
        return "activation"
    return None


def typed_cell(node, style, value, data, words_of, unseen=False):
    """Gives a box read from a cell what its type draws: its type, and what the picture of the type needs. The
    box keeps draw.io's place and size (an icon's words go below it when it is shown). `unseen`: the cell's words
    are hidden (noLabel, tiny or invisible letters, the colour of the box): none of them is read, not its
    compartments, C4 data, description or technology."""
    if unseen:
        value, node["label"], node["lines"] = "", "", []
    t = K.stencil_type(";".join(f"{k}={v}" for k, v in style.items()))
    if data is not None and data.get("c4Type") and t is None:
        c4 = {"Person": "c4.person", "Software System": "c4.system", "Container": "c4.container",
              "Component": "c4.component"}.get(data.get("c4Type"))
        if c4 == "c4.person" and style.get("fillColor", "").lower() == "#6c6477":
            c4 = "c4.external_person"
        if c4 == "c4.system" and style.get("fillColor", "").lower() == "#8c8496":
            c4 = "c4.external_system"
        if c4 == "c4.container" and "cylinder" in style.get("shape", ""):
            c4 = "c4.database"
        t = c4
    if t is None:
        if "shape=mxgraph.c4.person2" in ";".join(f"{k}={v}" for k, v in style.items()):
            t = "c4.person"
        else:
            return
    node["type"] = t
    if t in ICON_FILL or t == "uml.actor":
        node["shape"] = "icon"
        node["icon"] = (node["w"], node["h"])
        node["lines"] = wrap(node["label"], 12, 130) if node["label"] else []
        node["font"], node["fill"], node["stroke"] = 12, "none", "none"
    elif t in CLASS_TYPES:
        parts = re_split_hr(value or "")
        head = [x for x in words_of(parts[0]).split("\n") if x] if parts else [node["label"]]
        rest = [[x for x in words_of(p).split("\n") if x] for p in parts[1:3]]
        while len(rest) < 2:
            rest.append([])
        total = node["h"]
        hh = len(head) * 13 * LINE + 10
        ah = len(rest[0]) * 12 * LINE + 8 if rest[0] else 10
        mh = max(total - hh - ah, 10)
        node["shape"], node["parts"] = "class", [(head, hh), (rest[0], ah), (rest[1], mh)]
        node["label"] = head[-1] if head else node["label"]
    elif t.startswith("c4."):
        name, desc, tech = ("", "", "") if unseen else c4_words(node, style, value, data, words_of)
        fake = {"label": name, "type": t, "desc": desc, "tech": tech}
        built = c4_box(fake)
        for k in ("lines", "sizes", "bold_lines", "shape", "person_head", "text"):
            node[k] = built[k]
        node["label"], node["desc"], node["tech"] = name, fake["desc"], fake["tech"]
        node["font"] = 11
    elif t in ("uml.initial", "uml.final"):
        node["shape"] = "dot" if t == "uml.initial" else "final"
        node["lines"] = []
    elif t in ("uml.fork", "uml.join"):
        node["shape"], node["lines"] = "bar", []
    elif t == "uml.usecase":
        node["shape"] = "ellipse"
    elif t == "uml.state":
        node["shape"] = "state"
    elif t in ("uml.component", "uml.node", "uml.artifact"):
        node["shape"] = t.split(".")[1]
        stereo = {"uml.node": "«node»", "uml.artifact": "«artifact»"}.get(t)
        node["lines"] = ([stereo] if stereo else []) + node["lines"]
        node["bold_from"] = 1 if stereo else 0


C4_SHOWN = {"c4Name": "%c4Name%", "c4Description": "%c4Description%", "c4Technology": "%c4Technology%"}
MAX_C4_WORDS = 4000   # (as diagrams_drawio.MAX_LABEL_READ)


def c4_words(node, style, value, data, words_of):
    """(name, description, technology) of a C4 element as the person sees it. The object's c4Name, c4Description
    and c4Technology are taken only when the label shows them (draw.io's placeholders=1 with '%c4Name%'...):
    otherwise they are words nobody sees, and the visible label is read instead (name, '[Type: technology]',
    description), so no hidden text reaches the description."""
    shown = style.get("placeholders") == "1" and data is not None

    def attr(k):
        if shown and C4_SHOWN[k] in (value or "") and data.get(k):
            return " ".join(str(data.get(k)).split())[:MAX_C4_WORDS]
        return None
    lines = [x.strip() for x in words_of(value or "").split("\n") if x.strip()] if value else []
    if not lines:
        lines = [x for x in node["label"].split("\n") if x.strip()]
    lines = [x for x in lines if x not in C4_SHOWN.values()]
    name, tech, desc = (lines[0] if lines else ""), "", []
    for x in lines[1:]:
        m = re.fullmatch(r"\[\s*([^\]:]*?)\s*(?::\s*(.*?))?\s*\]", x)
        if m and not tech and not desc:
            tech = m.group(2) or ""
        else:
            desc.append(x)
    name = attr("c4Name") or name
    return (name[:MAX_C4_WORDS], (attr("c4Description") or " ".join(desc))[:MAX_C4_WORDS],
            (attr("c4Technology") or tech)[:MAX_C4_WORDS])


def re_split_hr(value):
    import re
    return re.split(r"(?i)<hr\b[^>]*>", value)


def c4_box(n):
    """A C4 element's lines (name, [type: technology], description) for its words and type alone."""
    t = n["type"]
    name = wrap(n["label"], 14, 200, True)
    kind_word = K.C4_TYPE_NAME.get(t, "")
    if t in ("c4.external_person", "c4.external_system"):
        kind_word = "External " + kind_word.lower()
    second = wrap(f"[{kind_word}: {n['tech']}]" if n.get("tech") else f"[{kind_word}]", 11, 200)
    desc = wrap(n.get("desc") or "", 11, 200) if n.get("desc") else []
    person = t in ("c4.person", "c4.external_person")
    return {"lines": name + second + ([""] if desc else []) + desc,
            "sizes": [14] * len(name) + [11] * len(second) + ([6] if desc else []) + [11] * len(desc),
            "bold_lines": len(name), "shape": "person" if person else ("c4db" if t == "c4.database" else "c4box"),
            "person_head": 44 if person else 0, "text": K.C4_COLOURS.get(t, ("", "", "#ffffff"))[2]}


def grow_icons(d):
    """An icon read from a file is its picture's box: the box it is drawn in also holds its words below."""
    for n in d["nodes"]:
        if n.get("shape") == "icon" and "icon" in n and not n.get("_grown"):
            iw, ih = n["icon"]
            cx, cy = n["x"] + n["w"] / 2, n["y"] + n["h"] / 2
            th = len(n["lines"]) * 12 * LINE
            n["w"] = max(lines_width(n["lines"], 12) + 6, iw)
            n["h"] = ih + 2 * (th + 6)
            n["x"], n["y"] = cx - n["w"] / 2, cy - n["h"] / 2
            n["_grown"] = True
