"""Diagrams: draw.io files (.drawio), written and read.

A .drawio file is draw.io's own format: an <mxfile> with one <diagram> per page, each an mxGraphModel of cells
(boxes are vertices, lines are edges, a group is a vertex the others hang from). This application writes it
uncompressed, with every box, line and group placed, so draw.io opens it as it is and anyone can retouch it there.

What it was made from goes with it, as data of the page's first cell (cell 0, what draw.io calls the diagram's own
data: "Edit Data" with nothing selected shows it, and draw.io keeps it when it saves): the description
(falken_source), its kind, direction and title, and a mark of every cell as written (falken_rev). When the cells are
still the ones written (the mark matches), a change goes back to the description and the layout is made again. When
someone changed the drawing in draw.io (a box moved, a colour, a new line), the file is changed in place instead:
words, boxes and lines are edited where they are, and what was done in draw.io stays.

Files from elsewhere are read with care: no DOCTYPE or entities, limits on size and cells, compressed pages
(base64 of raw deflate of URL-encoded XML, draw.io's older form) inflated with a limit, HTML labels reduced to their
words, and hidden words (cells not visible, letters too small, the same colour as the box) left out.
"""
import base64
import hashlib
import html
import html.parser
import re
import time
import urllib.parse
import xml.etree.ElementTree as ET
import zlib

import diagrams_kinds as kinds
import diagrams_typed as typed
from diagrams_layout import EDGE, TEXT, box_size, clip, colours, finish, make_edge, wrap
from diagrams_text import Diagram, Edge, clean_label, fold

AGENT = "Falken Diagrams 1"
MAX_FILE = 10 << 20
MAX_XML = 20 << 20
MAX_CELLS = 3000


class DrawioError(ValueError):
    pass


# --- Writing ------------------------------------------------------------------------------------

SHAPE_STYLE = {
    "box": "rounded=1;absoluteArcSize=1;arcSize=8;whiteSpace=wrap;html=1;",
    "round": "rounded=1;arcSize=50;whiteSpace=wrap;html=1;",
    "card": "rounded=1;absoluteArcSize=1;arcSize=20;whiteSpace=wrap;html=1;",
    "decision": "rhombus;whiteSpace=wrap;html=1;",
    "circle": "ellipse;whiteSpace=wrap;html=1;aspect=fixed;",
    "dot": "ellipse;html=1;aspect=fixed;strokeWidth=2;",
    "database": "shape=cylinder3;whiteSpace=wrap;html=1;boundedLbl=1;backgroundOutline=1;size=9;",
    "data": "shape=parallelogram;perimeter=parallelogramPerimeter;whiteSpace=wrap;html=1;fixedSize=1;size=12;",
    "hexagon": "shape=hexagon;perimeter=hexagonPerimeter2;whiteSpace=wrap;html=1;fixedSize=1;size=12;",
    "note": "shape=note;whiteSpace=wrap;html=1;size=12;",
    "text": "text;html=1;align=center;verticalAlign=middle;whiteSpace=wrap;",
    "lifeline": ("shape=umlLifeline;perimeter=lifelinePerimeter;whiteSpace=wrap;html=1;container=0;dropTarget=0;"
                 "collapsible=0;recursiveResize=0;outlineConnect=0;portConstraint=eastwest;"
                 "newEdgeStyle={\"curved\":0,\"rounded\":0};"),
}


def num(v):
    v = round(float(v), 1)
    return str(int(v)) if v == int(v) else str(v)


def label_html(text):
    return "<br>".join(html.escape(t, quote=False) for t in str(text).split("\n"))


def node_value(n):
    if n.get("when") is not None and n.get("shape") == "card":
        parts = [f"<b>{html.escape(n['when'], quote=False)}</b>"] if n.get("when") else []
        if n.get("label"):
            parts.append(label_html(n["label"]))
        return "<br>".join(parts)
    return label_html(n.get("label", ""))


def node_style(n):
    shape = n.get("shape", "box")
    s = SHAPE_STYLE.get(shape, SHAPE_STYLE["box"])
    if shape == "lifeline":
        s += f"size={num(n['header'])};"
        if n.get("actor"):
            s += "participant=umlActor;verticalLabelPosition=bottom;verticalAlign=top;"
    if shape == "database":
        s = s.replace("size=9;", f"size={num(min(9.0, n['h'] / 6))};")
    if shape != "text":
        s += f"fillColor={n['fill']};strokeColor={n['stroke']};"
    s += f"fontColor={n.get('text', TEXT)};fontSize={num(n.get('font', 13))};"
    if n.get("bold"):
        s += "fontStyle=1;"
    return s


def geometry(parent, x, y, w, h):
    return ET.SubElement(parent, "mxGeometry", {"x": num(x), "y": num(y), "width": num(w), "height": num(h),
                                                "as": "geometry"})


def along(points, at):
    """Where a point lies along a line, as draw.io places an edge's label: -1 at its start, 0 halfway, 1 at its end."""
    total, best, where = 0.0, None, 0.0
    lengths = []
    for (x1, y1), (x2, y2) in zip(points, points[1:]):
        lengths.append(abs(x2 - x1) + abs(y2 - y1))
    total = sum(lengths) or 1.0
    run = 0.0
    for ((x1, y1), (x2, y2)), ln in zip(zip(points, points[1:]), lengths):
        # the nearest point of this piece
        dx, dy = x2 - x1, y2 - y1
        t = 0.0 if not (dx or dy) else max(0.0, min(1.0, ((at[0] - x1) * dx + (at[1] - y1) * dy) / (dx * dx + dy * dy)))
        px, py = x1 + dx * t, y1 + dy * t
        d = (px - at[0]) ** 2 + (py - at[1]) ** 2
        if best is None or d < best:
            best, where = d, run + ln * t
        run += ln
    return round(2 * where / total - 1, 3)


def class_html(n):
    """A UML class as draw.io writes one: its name, then its attributes and its operations, between lines."""
    head = [html.escape(t, quote=False) for t in n["parts"][0][0]]
    if n.get("type") in typed.STEREO:
        head[0] = f"<i>{head[0]}</i>"
        head[1:] = [f"<b><i>{t}</i></b>" if n.get("type") == "uml.abstract" else f"<b>{t}</b>" for t in head[1:]]
    else:
        head = [f"<b>{t}</b>" for t in head]
    hr = '<hr size="1" style="border-style:solid;"/>'
    out = '<p style="margin:0px;margin-top:4px;text-align:center;">' + "<br/>".join(head) + "</p>"
    for lines, _ in n["parts"][1:]:
        out += hr + '<p style="margin:0px;margin-left:4px;">' + "<br/>".join(
            html.escape(t, quote=False) for t in lines) + "</p>"
    return out


def c4_html(n):
    """A C4 element's words as draw.io's C4 shapes write them: the name, [type: technology], the description."""
    t = n.get("type")
    kind = kinds.C4_TYPE_NAME.get(t, "")
    if t in ("c4.external_person", "c4.external_system"):
        kind = "External " + kind.lower()
    tech = n.get("tech")
    out = (f'<font style="font-size: 16px"><b>{html.escape(n.get("label", ""), quote=False)}</b></font>'
           f"<div>[{html.escape(kind, quote=False)}{': ' + html.escape(tech, quote=False) if tech else ''}]</div>")
    if n.get("desc"):
        out += f'<br><div><font style="font-size: 11px"><font color="#E6E6E6">' \
               f'{html.escape(n["desc"], quote=False)}</font></font></div>'
    return out


def typed_style(n, cloud):
    t = n.get("type")
    if n.get("shape") == "icon":
        if t == "uml.actor":
            return kinds.UML_STYLE["uml.actor"] + f"fontColor={TEXT};fontSize=12;"
        return kinds.stencil_style(t, cloud) + "fontSize=12;"
    if t in kinds.C4_STYLE:
        s = kinds.C4_STYLE[t]
        if n.get("legend"):
            s = s.replace("resizable=0;", "") + "falkenPart=legend;"
        return s
    if t in kinds.UML_STYLE:
        s = kinds.UML_STYLE[t]
        if t not in ("uml.initial", "uml.final", "uml.fork", "uml.join"):
            s += f"fillColor={n['fill']};strokeColor={n['stroke']};fontColor={n.get('text', TEXT)};fontSize=12;"
        if t in ("uml.component", "uml.node", "uml.artifact"):
            s += "fontStyle=1;"
        return s
    return None


def write(d, meta):
    """The .drawio file (bytes) of a drawing. meta: source, kind, direction, title (what it was made from)."""
    mxfile = ET.Element("mxfile", {"host": "Falken", "agent": AGENT, "version": "24.7.17", "type": "device",
                                   "modified": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())})
    page = ET.SubElement(mxfile, "diagram", {"id": "falken-" + hashlib.sha256(
        (meta.get("title") or "").encode()).hexdigest()[:12], "name": (meta.get("title") or "Page-1")[:80]})
    model = ET.SubElement(page, "mxGraphModel", {
        "dx": "0", "dy": "0", "grid": "1", "gridSize": "10", "guides": "1", "tooltips": "1", "connect": "1",
        "arrows": "1", "fold": "1", "page": "1", "pageScale": "1", "pageWidth": str(max(850, d["width"])),
        "pageHeight": str(max(1100, d["height"])), "math": "0", "shadow": "0"})
    root = ET.SubElement(model, "root")
    data = {"id": "0", "label": "", "falken": "1"}
    for k in ("source", "kind", "direction", "title"):
        if meta.get(k):
            data["falken_" + k] = str(meta[k])
    zero = ET.SubElement(root, "object", data)
    ET.SubElement(zero, "mxCell")
    ET.SubElement(root, "mxCell", {"id": "1", "parent": "0"})
    groups = {g["id"]: g for g in d["groups"]}
    cloud = kinds.cloud_of((meta.get("source") or "") + " " + (meta.get("title") or ""))
    for g in d["groups"]:
        if g.get("kind"):
            style = kinds.group_style(g["kind"], g["name"], cloud, g.get("fill"), g.get("stroke"))
            if g["kind"] == "lane":
                style += f"fillColor={g['fill']};swimlaneFillColor={g['fill']};"
        else:
            style = ("rounded=1;absoluteArcSize=1;arcSize=16;whiteSpace=wrap;html=1;container=1;collapsible=0;"
                     f"fillColor={g['fill']};strokeColor={g['stroke']};dashed=1;verticalAlign=top;align=left;"
                     "spacingLeft=10;spacingTop=2;fontStyle=1;fontSize=12;fontColor=#333333;")
        up = groups.get(g.get("parent"))
        attrs = {"id": g["id"], "value": label_html(g["name"]), "vertex": "1", "parent": up["id"] if up else "1",
                 "style": style + "falkenGroup=" + (g.get("kind") or "group") + ";"}
        if g.get("kind") == "boundary":
            c4type, app = typed.BOUNDARY_C4.get(g.get("level") or "system")
            obj = ET.SubElement(root, "object", {"id": g["id"], "label": label_html(g["name"]),
                                                 "c4Name": g["name"], "c4Type": c4type,
                                                 **({"c4Application": app} if app else {})})
            del attrs["id"], attrs["value"]
            cell = ET.SubElement(obj, "mxCell", attrs)
        else:
            cell = ET.SubElement(root, "mxCell", attrs)
        geometry(cell, g["x"] - (up["x"] if up else 0), g["y"] - (up["y"] if up else 0), g["w"], g["h"])
    if d.get("title"):
        t = d["title"]
        cell = ET.SubElement(root, "mxCell", {
            "id": "title", "value": label_html(t["text"]), "vertex": "1", "parent": "1",
            "style": "text;html=1;align=left;verticalAlign=top;whiteSpace=wrap;fontSize=18;fontStyle=1;fontColor=#1a1a1a;"})
        geometry(cell, t["x"], t["y"], t["w"] + 10, t["h"] + 4)
    nodes = {n["id"]: n for n in d["nodes"]}
    for e_i, e in enumerate(d["edges"]):
        if e.get("invisible"):
            continue
        style = "edgeStyle=none;rounded=0;html=1;"
        heads = e.get("heads", "end")
        rel = e.get("rel")
        if rel in kinds.REL_STYLE:
            end, end_fill, start, start_fill, _ = kinds.REL_STYLE[rel]
            style += f"endArrow={end};endFill={end_fill};endSize={16 if end in ('block', 'diamondThin') else 12};"
            style += f"startArrow={start};startFill={start_fill};"
        elif d.get("kind") == "c4" and heads != "none":
            style += kinds.C4_REL.replace("rounded=0;", "") + ("startArrow=blockThin;startFill=1;"
                                                                if heads == "both" else "")
        elif "head_end" in e or "head_start" in e:
            names = {"block": ("block", "1"), "open": ("open", "0"), "triangle": ("block", "0"),
                     "diamond": ("diamondThin", "0"), "diamond_filled": ("diamondThin", "1"), None: ("none", "0")}
            end, end_fill = names.get(e.get("head_end"), ("none", "0"))
            start, start_fill = names.get(e.get("head_start"), ("none", "0"))
            style += f"endArrow={end};endFill={end_fill};startArrow={start};startFill={start_fill};"
        else:
            style += "endArrow=block;endFill=1;" if heads in ("end", "both") else "endArrow=none;"
            style += "startArrow=block;startFill=1;" if heads == "both" else "startArrow=none;"
        style += f"strokeColor={e.get('stroke', EDGE)};strokeWidth={num(e.get('width', 1.4))};fontSize=11;" \
                 f"fontColor=#333333;"
        if e.get("dashed"):
            style += "dashed=1;"
        if e.get("label_bg", True):
            style += "labelBackgroundColor=#ffffff;"
        else:
            style += "labelBackgroundColor=none;verticalAlign=bottom;"
        pts = e["points"]
        src, dst = nodes.get(e.get("src")), nodes.get(e.get("dst"))
        src = typed.cell_box(src) | {"id": src["id"]} if src else None
        dst = typed.cell_box(dst) | {"id": dst["id"]} if dst else None
        fixed = e.get("message") or len(pts) > 2 or (src and dst and on_border(src, pts[0]) and on_border(dst, pts[-1]))
        if src and fixed:
            style += port("exit", src, pts[0])
        if dst and fixed:
            style += port("entry", dst, pts[-1])
        attrs = {"id": f"e{e_i + 1}", "value": label_html(e.get("label", "")), "edge": "1", "parent": "1",
                 "style": style}
        if src:
            attrs["source"] = src["id"]
        if dst:
            attrs["target"] = dst["id"]
        cell = ET.SubElement(root, "mxCell", attrs)
        geo = ET.SubElement(cell, "mxGeometry", {"relative": "1", "as": "geometry"})
        if e.get("label") and e.get("label_at"):
            geo.set("x", num(along(pts, e["label_at"])))
            if not e.get("label_bg", True):
                geo.set("y", "-2")
        if not src:
            ET.SubElement(geo, "mxPoint", {"x": num(pts[0][0]), "y": num(pts[0][1]), "as": "sourcePoint"})
        if not dst:
            ET.SubElement(geo, "mxPoint", {"x": num(pts[-1][0]), "y": num(pts[-1][1]), "as": "targetPoint"})
        if len(pts) > 2:
            arr = ET.SubElement(geo, "Array", {"as": "points"})
            for x, y in pts[1:-1]:
                ET.SubElement(arr, "mxPoint", {"x": num(x), "y": num(y)})
        for i, text in enumerate(e.get("ends") or []):
            if not text:
                continue
            lab = ET.SubElement(root, "mxCell", {
                "id": f"e{e_i + 1}{'s' if i == 0 else 't'}", "value": html.escape(text, quote=False),
                "style": "edgeLabel;resizable=0;html=1;align=" + ("left" if i == 0 else "right") +
                         ";verticalAlign=top;labelBackgroundColor=none;fontSize=11;falkenPart=end;",
                "vertex": "1", "connectable": "0", "parent": f"e{e_i + 1}"})
            g2 = ET.SubElement(lab, "mxGeometry", {"x": "-1" if i == 0 else "1", "relative": "1", "as": "geometry"})
            ET.SubElement(g2, "mxPoint", {"x": "6" if i == 0 else "-6", "as": "offset"})
    for n in d["nodes"]:
        g = groups.get(n.get("group"))
        ox, oy = (g["x"], g["y"]) if g else (0, 0)
        style = typed_style(n, cloud) if n.get("type") else None
        box = typed.cell_box(n)
        if n.get("type") in kinds.C4_STYLE and not n.get("legend"):
            node = d.get("_dg_nodes", {}).get(n.get("key"))
            obj = ET.SubElement(root, "object", {
                "id": n["id"], "label": c4_html(n), "c4Name": n.get("label", ""),
                "c4Type": kinds.C4_TYPE_NAME.get(n["type"], ""), "c4Description": n.get("desc", ""),
                **({"c4Technology": n["tech"]} if n.get("tech") else {})})
            del node
            cell = ET.SubElement(obj, "mxCell", {"style": style, "vertex": "1", "parent": g["id"] if g else "1"})
        else:
            if n.get("shape") == "class":
                value = class_html(n)
            elif n.get("legend") and n.get("shape") == "text":
                value = label_html(n["label"])
                style = "text;html=1;align=left;verticalAlign=middle;fontStyle=1;fontSize=12;falkenPart=legend;"
            elif n.get("type") in ("uml.initial", "uml.final", "uml.fork", "uml.join", "uml.merge"):
                value = ""
            else:
                value = node_value(n)
            cell = ET.SubElement(root, "mxCell", {"id": n["id"], "value": value,
                                                  "style": (style or node_style(n)) + (
                                                      f"falkenType={n['type']};" if n.get("type") else ""),
                                                  "vertex": "1", "parent": g["id"] if g else "1"})
        geometry(cell, box["x"] - ox, box["y"] - oy, box["w"], box["h"])
    for i, f in enumerate(d.get("frames", [])):
        cell = ET.SubElement(root, "mxCell", {
            "id": f"f{i + 1}", "value": html.escape(f["tag"], quote=False), "vertex": "1", "parent": "1",
            "style": "shape=umlFrame;whiteSpace=wrap;html=1;pointerEvents=0;width=" +
                     num(typed.text_width(f["tag"], 11, True) + 18) + ";height=20;fontSize=11;fontStyle=1;"
                     "falkenPart=frame;"})
        geometry(cell, f["x"], f["y"], f["w"], f["h"])
        for j, (yy, label) in enumerate(f["else"]):
            cell = ET.SubElement(root, "mxCell", {
                "id": f"f{i + 1}e{j + 1}", "value": html.escape(label, quote=False), "edge": "1", "parent": "1",
                "style": "endArrow=none;dashed=1;html=1;align=left;verticalAlign=top;labelBackgroundColor=none;"
                         "fontSize=11;falkenPart=else;"})
            geo = ET.SubElement(cell, "mxGeometry", {"x": "-1", "relative": "1", "as": "geometry"})
            ET.SubElement(geo, "mxPoint", {"x": num(f["x"]), "y": num(yy), "as": "sourcePoint"})
            ET.SubElement(geo, "mxPoint", {"x": num(f["x"] + f["w"]), "y": num(yy), "as": "targetPoint"})
            ET.SubElement(geo, "mxPoint", {"x": "4", "as": "offset"})
    for i, nt in enumerate(d.get("notes", [])):
        cell = ET.SubElement(root, "mxCell", {
            "id": f"note{i + 1}", "value": label_html(nt["text"]), "vertex": "1", "parent": "1",
            "style": "shape=note;whiteSpace=wrap;html=1;size=10;align=left;spacingLeft=6;fillColor=#fff9c4;"
                     "strokeColor=#a39200;fontSize=11;falkenPart=note;"})
        geometry(cell, nt["x"], nt["y"], nt["w"], nt["h"])
    lifeline = {n.get("key"): n for n in d["nodes"] if n.get("shape") == "lifeline" and n.get("key") is not None}
    for i, a in enumerate(d.get("activations", [])):
        on = lifeline.get(a.get("key"))   # (a bar is a child of its lifeline, as draw.io's UML palette makes it)
        cell = ET.SubElement(root, "mxCell", {
            "id": f"act{i + 1}", "value": "", "vertex": "1", "parent": on["id"] if on else "1",
            "style": "html=1;points=[[0,0,0,0,5],[0,1,0,0,-5],[1,0,0,0,5],[1,1,0,0,-5]];"
                     "perimeter=orthogonalPerimeter;fillColor=#eef3fb;strokeColor=#555555;falkenPart=activation;"})
        geometry(cell, a["x"] - (on["x"] if on else 0), a["y"] - (on["y"] if on else 0), a["w"], a["h"])
    zero.set("falken_rev", mark(root))
    ET.indent(mxfile, "  ")
    return b'<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(mxfile, encoding="utf-8")


def on_border(n, p):
    x, y = p
    return (abs(x - n["x"]) < 0.6 or abs(x - n["x"] - n["w"]) < 0.6 or abs(y - n["y"]) < 0.6
            or abs(y - n["y"] - n["h"]) < 0.6)


def snap(v):
    for k in (0.0, 0.5, 1.0):
        if abs(v - k) < 0.004:
            return k
    return round(v, 4)


def port(which, n, p):
    rx = snap((p[0] - n["x"]) / n["w"]) if n["w"] else 0.5
    ry = snap((p[1] - n["y"]) / n["h"]) if n["h"] else 0.5
    return f"{which}X={round(rx, 4)};{which}Y={round(ry, 4)};{which}Dx=0;{which}Dy=0;{which}Perimeter=0;"


# --- The mark of what was written ----------------------------------------------------------------

def cells_of(root):
    """[(id, element with the data or None, mxCell)] of a page's root, data wrapper (object, UserObject) included."""
    out = []
    for el in list(root):
        if el.tag == "mxCell":
            out.append((el.get("id"), None, el))
        elif el.tag in ("object", "UserObject"):
            inner = el.find("mxCell")
            if inner is None:
                inner = ET.Element("mxCell")
            out.append((el.get("id"), el, inner))
    return out


def mark(root):
    """A short mark of every cell but the first: ids, words, styles, places and lines. Unchanged while nobody
    moves, writes or restyles anything (draw.io reorders nothing of this when it saves)."""
    rows = []
    for cid, data, cell in cells_of(root):
        if cid == "0":
            continue
        value = data.get("label") if data is not None else cell.get("value")
        style = ";".join(sorted(p for p in (cell.get("style") or "").split(";") if p))
        geo = cell.find("mxGeometry")
        g = []
        if geo is not None:
            g = [round(float(geo.get(k) or 0)) for k in ("x", "y", "width", "height")]
            for p in geo.iter("mxPoint"):
                g += [round(float(p.get("x") or 0)), round(float(p.get("y") or 0))]
        rows.append([cid, cell.get("parent"), cell.get("vertex"), cell.get("edge"), cell.get("source"),
                     cell.get("target"), value or "", style, g, cell.get("visible")])
    rows.sort(key=lambda r: str(r[0]))
    return hashlib.sha256(repr(rows).encode("utf-8")).hexdigest()[:16]


# --- Reading -------------------------------------------------------------------------------------

MAX_DEPTH = 50


def parse_xml(data):
    """A tree from XML bytes. Refused: anything not starting with '<' (after a UTF-8 BOM: so no UTF-16, whose
    encoding could hide a DOCTYPE from a search), NUL bytes, a DOCTYPE or an entity (refused by expat itself, before
    anything is expanded), and elements nested deeper than MAX_DEPTH."""
    import pyexpat
    if len(data) > MAX_XML:
        raise DrawioError("too big")
    body = data[3:] if data.startswith(b"\xef\xbb\xbf") else data
    if not body.lstrip(b" \t\r\n").startswith(b"<") or b"\0" in data:
        raise DrawioError("not a draw.io file")
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        raise DrawioError("not UTF-8")

    def refuse(*_):
        raise DrawioError("a DOCTYPE or an entity")
    depth = [0]

    def start(*_):
        depth[0] += 1
        if depth[0] > MAX_DEPTH:
            raise DrawioError("nested too deep")

    def end(*_):
        depth[0] -= 1
    check = pyexpat.ParserCreate()
    check.StartDoctypeDeclHandler = refuse
    check.EntityDeclHandler = refuse
    check.UnparsedEntityDeclHandler = refuse
    check.ExternalEntityRefHandler = refuse
    check.StartElementHandler = start
    check.EndElementHandler = end
    try:
        check.Parse(data, True)
    except pyexpat.ExpatError as e:
        raise DrawioError(f"not XML ({e})")
    try:
        return ET.fromstring(data)
    except ET.ParseError as e:
        raise DrawioError(f"not XML ({e})")


def inflate(text):
    """A compressed page: base64 of raw deflate of URL-encoded XML."""
    try:
        raw = base64.b64decode("".join(text.split()), validate=True)
        d = zlib.decompressobj(-15)
        out = d.decompress(raw, MAX_XML)
        if d.unconsumed_tail:
            raise DrawioError("a page too big")
        return urllib.parse.unquote(out.decode("utf-8")).encode("utf-8")
    except (ValueError, zlib.error, UnicodeDecodeError) as e:
        raise DrawioError(f"a compressed page that cannot be read ({e.__class__.__name__})")


class File:
    """A .drawio file as read: its tree, its first page's model, what it was made from, and whether the cells are
    still as written (own)."""

    def __init__(self, data):
        if len(data) > MAX_FILE:
            raise DrawioError("the file is too big")
        self.tree = parse_xml(data)
        self.pages = 1
        self.page = None
        if self.tree.tag == "mxfile":
            pages = self.tree.findall("diagram")
            if not pages:
                raise DrawioError("no page")
            self.pages = len(pages)
            self.page = pages[0]
            model = self.page.find("mxGraphModel")
            if model is None:
                model = parse_xml(inflate(self.page.text or ""))
                if model.tag != "mxGraphModel":
                    raise DrawioError("a page with no drawing")
                self.page.text = None
                self.page.append(model)
                self.compressed = True
            else:
                self.compressed = False
        elif self.tree.tag == "mxGraphModel":
            model = self.tree
            self.compressed = False
        else:
            raise DrawioError("not a draw.io file")
        self.model = model
        self.root = model.find("root")
        if self.root is None:
            raise DrawioError("a drawing with no cells")
        if len(self.root) > MAX_CELLS:
            raise DrawioError("too many cells")
        zero = next((data for cid, data, _ in cells_of(self.root) if cid == "0" and data is not None), None)
        self.meta = {}
        if zero is not None and zero.get("falken") == "1":
            for k in ("source", "kind", "direction", "title", "rev"):
                if zero.get("falken_" + k) is not None:
                    self.meta[k] = zero.get("falken_" + k)
        self.ours = self.tree.get("agent") == AGENT or bool(self.meta)
        self.own = bool(self.meta.get("source")) and self.meta.get("rev") == mark(self.root)

    def bytes(self):
        if self.tree.tag == "mxfile":
            self.tree.set("modified", time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime()))
        ET.indent(self.tree, "  ")
        return b'<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(self.tree, encoding="utf-8")

    def zero(self):
        for cid, data, cell in cells_of(self.root):
            if cid == "0":
                if data is None:
                    # cell 0 becomes an object with data, as draw.io writes it
                    i = list(self.root).index(cell)
                    self.root.remove(cell)
                    data = ET.Element("object", {"id": "0", "label": ""})
                    ET.SubElement(data, "mxCell")
                    self.root.insert(i, data)
                return data
        data = ET.Element("object", {"id": "0", "label": ""})
        ET.SubElement(data, "mxCell")
        self.root.insert(0, data)
        return data

    def edited_here(self, kind=None, direction=None, title=None):
        """After a change in place: the description is no longer what the cells say; the kind and title stay."""
        z = self.zero()
        for k in ("source", "rev"):
            if "falken_" + k in z.attrib:
                del z.attrib["falken_" + k]
        z.set("falken", "1")
        for k, v in (("kind", kind), ("direction", direction), ("title", title)):
            if v:
                z.set("falken_" + k, v)


def with_first_page(f, data):
    """The file f with its first page replaced by the first page of data (a drawing laid out again): its other pages
    are kept as they were."""
    new = File(data)
    if f.tree.tag != "mxfile" or new.tree.tag != "mxfile":
        return data
    pages = f.tree.findall("diagram")
    i = list(f.tree).index(pages[0])
    page = new.tree.find("diagram")
    page.set("name", pages[0].get("name") or page.get("name") or "Page-1")
    if pages[0].get("id"):
        page.set("id", pages[0].get("id"))
    f.tree.remove(pages[0])
    f.tree.insert(i, page)
    f.page, f.model, f.root = page, new.model, new.root
    f.tree.set("agent", AGENT)
    return f.bytes()


def style_of(s):
    out = {}
    for part in (s or "").split(";"):
        if not part:
            continue
        k, eq, v = part.partition("=")
        out[k.strip()] = v.strip() if eq else ""
    return out


def style_text(d):
    return "".join(f"{k}={v};" if v != "" else f"{k};" for k, v in d.items())


MAX_LABEL_READ = 4000
BOUNDARY_LEVEL = {"ContainerScopeBoundary": "container", "EnterpriseBoundary": "enterprise"}
BREAKS = {"br", "div", "p", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6"}
VOID = {"br", "img", "hr", "wbr", "input", "meta", "link", "col", "area", "base", "source"}


class _Words(html.parser.HTMLParser):
    """The text of an HTML label in one pass: what is in <script>, <style> or an element hidden by its style
    (display:none, visibility:hidden, a font under 4 px, the colour of the box) is left out and counted."""

    def __init__(self, fill):
        super().__init__(convert_charrefs=True)
        self.fill, self.out, self.stack, self.dropped = fill, [], [], False

    def hidden_here(self):
        return any(h for _, h in self.stack)

    def handle_starttag(self, tag, attrs):
        if tag in BREAKS:
            self.out.append("\n")
        if tag in VOID:
            return
        css = (dict(attrs).get("style") or "").lower().replace(" ", "")
        hide = tag in ("script", "style") or "display:none" in css or "visibility:hidden" in css
        m = re.search(r"font-size:([\d.]+)(px|pt)?", css)
        if m and float(m.group(1) or 0) < 4:
            hide = True
        m = re.search(r"(?<![-\w])color:(#[0-9a-f]{3,6})\b", css)
        if m and self.fill and near(m.group(1), self.fill):
            hide = True
        if tag == "font" and dict(attrs).get("color") and self.fill and near(dict(attrs)["color"], self.fill):
            hide = True
        self.stack.append((tag, hide))

    def handle_endtag(self, tag):
        if tag in BREAKS:
            self.out.append("\n")
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                break

    def handle_data(self, data):
        if self.hidden_here():
            if data.strip():
                self.dropped = True
        else:
            self.out.append(data)


def words_of(value, style, info=None):
    """The words of a label: HTML (html=1) reduced to text, line breaks kept, hidden parts left out (counted in
    info["hidden"]). Only the first MAX_LABEL_READ characters are read: no label is longer on a screen."""
    v = (value or "")[:MAX_LABEL_READ]
    if style.get("html") == "1" or "<" in v:
        w = _Words(behind_words(style))
        try:
            w.feed(v)
            w.close()
        except Exception:   # an HTMLParser oddity: the label as plain text, its tags left out
            w.out = [re.sub(r"<[^<>]{0,200}>", "", v)]
        v = "".join(w.out)
        if w.dropped and info is not None:
            info["hidden"] = info.get("hidden", 0) + 1
    lines = [" ".join(t.split()) for t in v.replace("\r", "").split("\n")]
    return "\n".join(t for t in lines if t)[:400]


def near(a, b):
    try:
        ca, cb = a.lstrip("#").lower(), b.lstrip("#").lower()
        if len(ca) == 3:
            ca = "".join(c * 2 for c in ca)
        if len(cb) == 3:
            cb = "".join(c * 2 for c in cb)
        va = [int(ca[i:i + 2], 16) for i in (0, 2, 4)]
        vb = [int(cb[i:i + 2], 16) for i in (0, 2, 4)]
        return sum(abs(x - y) for x, y in zip(va, vb)) < 40
    except (ValueError, IndexError):
        return False


def hidden(style, cell):
    """Words nobody sees: a cell not visible, letters under 4 points or of no opacity, the colour of the box."""
    if cell.get("visible") == "0" or style.get("noLabel") == "1":
        return True
    try:
        if float(style.get("fontSize", 12)) < 4:
            return True
        if float(style.get("textOpacity", 100)) < 15 or float(style.get("opacity", 100)) < 5:
            return True
    except ValueError:
        pass
    fc = style.get("fontColor", "")
    fill = behind_words(style)
    return bool(fc.startswith("#") and fill.startswith("#") and near(fc, fill))


def behind_words(style):
    """The colour the words of a cell are on: its fill, or the page's when they are outside it (a picture's words
    below it), or their own background's."""
    bg = style.get("labelBackgroundColor", "")
    if bg.startswith("#"):
        return bg
    outside = style.get("verticalLabelPosition") in ("bottom", "top") or style.get("labelPosition") in (
        "left", "right")
    fill = "#ffffff" if outside else style.get("fillColor", "#ffffff")
    return "#ffffff" if fill in ("none", "default", "") else fill


def shape_of(style, w, h):
    shape = style.get("shape", "")
    if "umlLifeline" in shape:
        return "lifeline"
    if "rhombus" in style or shape == "rhombus":
        return "decision"
    if "ellipse" in style or shape in ("ellipse", "doubleEllipse"):
        return "dot" if max(w, h) <= 18 else "circle"
    if shape.startswith("cylinder") or "datastore" in shape:
        return "database"
    if shape == "parallelogram":
        return "data"
    if shape.startswith("hexagon"):
        return "hexagon"
    if shape == "note":
        return "note"
    if "text" in style or shape == "text":
        return "text"
    if style.get("rounded") == "1":
        try:
            if style.get("absoluteArcSize") != "1" and float(style.get("arcSize", 15)) >= 40:
                return "round"
        except ValueError:
            pass
        return "card" if style.get("absoluteArcSize") == "1" and style.get("arcSize") == "20" else "box"
    return "box"


HEX = re.compile(r"#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})")


def colour(v, default):
    """A colour of the file as #rrggbb, or the default: nothing else reaches a picture."""
    if not v or not HEX.fullmatch(v):
        return default
    return v.lower() if len(v) == 7 else "#" + "".join(c * 2 for c in v[1:].lower())


def fnum(v, default=0.0):
    try:
        x = float(v)
        return x if x == x and abs(x) < 1e7 else default
    except (TypeError, ValueError):
        return default


def drawing_of(f):
    """A drawing from a file's cells (to show it or export it as it is in the file, draw.io's changes and all), and
    what is hidden in it. Returns (drawing, info) with info: hidden (how many labels left out), cells."""
    cells = cells_of(f.root)
    by_id = {}
    for cid, data, cell in cells:
        if cid:
            by_id[cid] = (data, cell)
    layers = {cid for cid, (data, cell) in by_id.items() if cell.get("parent") in (None, "0") and cid != "0"}
    kids = {}
    for cid, (data, cell) in by_id.items():
        kids.setdefault(cell.get("parent"), []).append(cid)

    def offset(cid, depth=0):
        data, cell = by_id.get(cid, (None, None))
        if cell is None or cid in layers or cid == "0" or depth > 20:
            return 0.0, 0.0
        geo = cell.find("mxGeometry")
        px, py = offset(cell.get("parent"), depth + 1)
        if geo is None or cell.get("edge") == "1":
            return px, py
        return px + fnum(geo.get("x")), py + fnum(geo.get("y"))
    nodes, groups, edges, info = [], [], [], {"hidden": 0, "cells": 0}
    frames, activations = [], []
    title = None
    unseen = {}

    def unseen_of(cid):
        """Whether a cell or any cell it is in (a layer, a group) is not visible."""
        chain = []
        while cid is not None and cid not in unseen and len(chain) <= MAX_DEPTH + 10:
            chain.append(cid)
            cell = by_id.get(cid, (None, None))[1]
            if cell is None:
                break
            if cell.get("visible") == "0":
                unseen[cid] = True
                break
            cid = cell.get("parent")
        got = unseen.get(cid, False) if cid is not None else False
        for c in chain:
            unseen.setdefault(c, got)
        return unseen.get(chain[0], got) if chain else got
    for cid, (data, cell) in by_id.items():
        if cell.get("vertex") != "1" or cid in layers:
            continue
        if unseen_of(cid):
            value = data.get("label") if data is not None else cell.get("value")
            if words_of(value, {}):
                info["hidden"] += 1
            continue
        info["cells"] += 1
        style = style_of(cell.get("style"))
        geo = cell.find("mxGeometry")
        if geo is None:
            continue
        px, py = offset(cell.get("parent"))
        x, y = px + fnum(geo.get("x")), py + fnum(geo.get("y"))
        w, h = fnum(geo.get("width"), 80), fnum(geo.get("height"), 40)
        parent_cell = by_id.get(cell.get("parent"), (None, None))[1]
        if parent_cell is not None and parent_cell.get("edge") == "1":
            continue   # a label of a line: read with the line
        value = ((data.get("label") if data is not None else cell.get("value")) or "")[:MAX_LABEL_READ]
        words = words_of(value, style, info)
        unseen_words = hidden(style, cell) or (bool(value.strip()) and not words)
        if words and hidden(style, cell):
            info["hidden"] += 1
            words = ""
        if cell.get("visible") == "0":
            continue
        is_group = (bool(kids.get(cid)) and any(by_id[k][1].get("vertex") == "1" and "falkenPart=" not in
                                                 (by_id[k][1].get("style") or "") and
                                                 "orthogonalPerimeter" not in (by_id[k][1].get("style") or "")
                                                 for k in kids[cid]) or
                    style.get("container") == "1" or "group" in style or "swimlane" in style) and \
            style.get("shape") != "umlLifeline"
        fill_d, stroke_d = colours("blue")
        part = typed.part_of(style, style.get("shape", ""))
        if part == "frame":
            frames.append({"x": x, "y": y, "w": w, "h": h, "tag": words.replace("\n", " "), "word": "", "else": []})
            continue
        if part == "activation":
            activations.append({"x": x, "y": y, "w": w, "h": h, "key": None})
            continue
        if is_group and part is None:
            gk = style.get("falkenGroup")
            if gk in ("group", None):
                gk = {"swimlane": "lane"}.get(style.get("shape") or ("swimlane" if "swimlane" in style else ""))
                if style.get("shape") == "cube":
                    gk = "node"
                elif style.get("shape") == "folder":
                    gk = "package"
                elif data is not None and str(data.get("c4Type", "")).endswith("Boundary"):
                    gk = "boundary"
            groups.append({"id": cid, "name": words.replace("\n", " "), "x": x, "y": y, "w": w, "h": h,
                           "fill": colour(style.get("fillColor"), "#f7f7f7"),
                           "stroke": colour(style.get("strokeColor"), "#9e9e9e"), "kind": gk,
                           "level": BOUNDARY_LEVEL.get(str(data.get("c4Type", "")))
                           if data is not None and gk == "boundary" else None,
                           "parent": cell.get("parent") if cell.get("parent") in by_id and
                           cell.get("parent") not in layers else None})
            continue
        shape = shape_of(style, w, h)
        size = fnum(style.get("fontSize"), 12) or 12
        if cid == "title":
            lines = wrap(words, 18, 700, True)
            title = {"text": words, "lines": lines, "x": x, "y": y, "w": w, "h": h}
            continue
        when = None
        bold_lines = 0
        if shape == "card" and value and re.match(r"(?is)\s*<b>(.*?)</b>", value or ""):
            when = words_of(re.match(r"(?is)\s*<b>(.*?)</b>", value).group(1), style)
            bold_lines = len(wrap(when, size + 1, max(w - 16, 30), True))
            label = words[len(when):].strip() if words.startswith(when) else words
        else:
            label = words
        node = {"id": cid, "key": None, "label": label, "when": when, "x": x, "y": y, "w": w, "h": h,
                "shape": shape, "fill": colour(style.get("fillColor"), fill_d if shape != "text" else "none"),
                "stroke": colour(style.get("strokeColor"), stroke_d if shape != "text" else "none"),
                "font": min(max(size, 6), 40), "bold": style.get("fontStyle") in ("1", "3", "5", "7"),
                "text": colour(style.get("fontColor"), TEXT), "bold_lines": bold_lines}
        if style.get("fillColor") == "none":
            node["fill"] = "none" if shape in ("text",) else "#ffffff"
        if style.get("strokeColor") == "none":
            node["stroke"] = "none"
        maxw = max(w - (20 if shape not in ("decision",) else w * 0.4), 20)
        node["lines"] = wrap(words, node["font"], maxw, node["bold"]) if words else []
        if shape == "lifeline":
            node["header"] = fnum(style.get("size"), 40)
            if style.get("participant") == "umlActor":
                node["actor"], node["type"] = True, "uml.actor"
        if shape == "dot":
            node["decoration"] = True
        if part == "legend":
            t = kinds.stencil_type(cell.get("style") or "")
            if t in kinds.C4_COLOURS:
                node["type"], node["shape"], node["font"] = t, "c4box", 11
        else:
            typed.typed_cell(node, style, value, data, lambda v: words_of(v, style), unseen_words)
        if part in ("note", "legend"):
            node["decoration"] = True
            node["legend"] = part == "legend"
        nodes.append(node)
    by_node = {n["id"]: n for n in nodes}
    label_kids = {}
    end_kids = {}
    for cid, (data, cell) in by_id.items():
        parent = by_id.get(cell.get("parent"), (None, None))[1]
        if cell.get("vertex") == "1" and parent is not None and parent.get("edge") == "1":
            st = style_of(cell.get("style"))
            v = words_of(data.get("label") if data is not None else cell.get("value"), st, info)
            if v and not hidden(st, cell) and not unseen_of(cid):
                if st.get("falkenPart") == "end":
                    g = cell.find("mxGeometry")
                    side = "s" if g is not None and fnum(g.get("x")) < 0 else "t"
                    end_kids.setdefault(cell.get("parent"), {})[side] = v
                    continue
                label_kids.setdefault(cell.get("parent"), []).append(v)
    for cid, (data, cell) in by_id.items():
        if cell.get("edge") != "1" or unseen_of(cid):
            continue
        info["cells"] += 1
        style = style_of(cell.get("style"))
        geo = cell.find("mxGeometry")
        src, dst = by_node.get(cell.get("source")), by_node.get(cell.get("target"))
        sp = tp = None
        way = []
        if geo is not None:
            for p in geo:
                if p.tag == "mxPoint" and p.get("as") == "sourcePoint":
                    sp = (fnum(p.get("x")), fnum(p.get("y")))
                elif p.tag == "mxPoint" and p.get("as") == "targetPoint":
                    tp = (fnum(p.get("x")), fnum(p.get("y")))
                elif p.tag == "Array" and p.get("as") == "points":
                    way = [(fnum(q.get("x")), fnum(q.get("y"))) for q in p.findall("mxPoint")][:200]
        if (src is None and sp is None) or (dst is None and tp is None):
            continue
        pts = route(src, dst, sp, tp, way, style)
        value = data.get("label") if data is not None else cell.get("value")
        label = words_of(value, style, info)
        if label and hidden(style, cell):
            info["hidden"] += 1
            label = ""
        if not label and label_kids.get(cid):
            label = " ".join(label_kids[cid])
        heads = "end"
        head_end = typed.head_name(style.get("endArrow"), style.get("endFill"))
        head_start = typed.head_name(style.get("startArrow") or "none", style.get("startFill"))
        if style.get("endArrow") == "none":
            heads = "none"
        if style.get("startArrow") not in (None, "", "none"):
            heads = "both" if heads == "end" else "end"
            if heads == "end":
                pts = pts[::-1]
                head_end, head_start = head_start, head_end
        at = None
        if label and geo is not None and geo.get("x") is not None:
            at = point_along(pts, fnum(geo.get("x")))
        e = make_edge(_E(label, style.get("dashed") == "1", heads), src["id"] if src else None,
                      dst["id"] if dst else None, pts, at)
        if head_end not in ("block", None) or head_start not in ("block", None):
            e["head_end"], e["head_start"] = head_end, head_start
        ends = end_kids.get(cid)
        if ends:
            e["ends"] = [ends.get("s", ""), ends.get("t", "")] if heads != "end" or not (
                style.get("startArrow") not in (None, "", "none") and style.get("endArrow") == "none") else \
                [ends.get("t", ""), ends.get("s", "")]
        e["stroke"] = colour(style.get("strokeColor"), EDGE)
        e["width"] = min(max(fnum(style.get("strokeWidth"), 1.4), 0.5), 8)
        if style.get("labelBackgroundColor") == "none":
            e["label_bg"] = False
            if e["label_at"]:
                e["label_at"] = (e["label_at"][0], e["label_at"][1] - e["label_size"][1] / 2 - 1)
        edges.append(e)
    typed.grow_icons({"nodes": nodes})
    groups.sort(key=lambda g: depth_of(g, {x["id"]: x for x in groups}))
    d = {"nodes": nodes, "edges": edges, "groups": groups, "frames": frames, "activations": activations}
    # (placed as they are: only moved to start at the margin)
    d = finish(d, None)
    if title:
        d["title"] = None
        t = title
        nodes_t = {"id": "title", "key": None, "label": t["text"], "lines": t["lines"], "shape": "text", "x": 0, "y": 0,
                   "w": t["w"], "h": t["h"], "fill": "none", "stroke": "none", "font": 18, "bold": True, "text": TEXT}
        # the title cell is placed where it is, among the rest
        xs = [n["x"] for n in nodes] + [g["x"] for g in groups]
        ys = [n["y"] for n in nodes] + [g["y"] for g in groups]
        nodes_t["x"], nodes_t["y"] = (min(xs) if xs else 24), (min(ys) - t["h"] - 12 if ys else 24)
        d["nodes"].insert(0, nodes_t)
        d = finish(d, None)
        d["nodes"][0]["lines"] = t["lines"]
        d["nodes"][0]["align"] = "left"
    return d, info


def depth_of(g, by_id, n=0):
    p = by_id.get(g.get("parent"))
    return n if p is None or n > MAX_DEPTH else depth_of(p, by_id, n + 1)


def point_along(points, rel):
    """The point of a line at draw.io's label place (-1 its start, 0 halfway, 1 its end)."""
    lengths = [abs(x2 - x1) + abs(y2 - y1) for (x1, y1), (x2, y2) in zip(points, points[1:])]
    total = sum(lengths)
    if not total:
        return points[0]
    want = (max(-1.0, min(1.0, rel)) + 1) / 2 * total
    for ((x1, y1), (x2, y2)), ln in zip(zip(points, points[1:]), lengths):
        if want <= ln and ln:
            t = want / ln
            return x1 + (x2 - x1) * t, y1 + (y2 - y1) * t
        want -= ln
    return points[-1]


class _E:
    def __init__(self, label, dashed, heads):
        self.label, self.dashed, self.heads = label, dashed, heads


def centre(n):
    return n["x"] + n["w"] / 2, n["y"] + n["h"] / 2


def route(src, dst, sp, tp, way, style):
    """The points of a line as draw.io would draw it, near enough: from a port or the border of the box toward the
    next point, through the points given, to the border of the other box."""
    def port_point(n, which):
        if n is None or f"{which}X" not in style or f"{which}Y" not in style:
            return None
        return (n["x"] + n["w"] * fnum(style[f"{which}X"], 0.5) + fnum(style.get(f"{which}Dx")),
                n["y"] + n["h"] * fnum(style[f"{which}Y"], 0.5) + fnum(style.get(f"{which}Dy")))
    a = port_point(src, "exit") or sp
    b = port_point(dst, "entry") or tp
    elbow = style.get("edgeStyle") in ("orthogonalEdgeStyle", "elbowEdgeStyle", "entityRelationEdgeStyle")
    if elbow and not way and src is not None and dst is not None:
        (sx, sy), (tx, ty) = centre(src), centre(dst)
        if abs(ty - sy) >= abs(tx - sx):
            down = ty > sy
            a = a or (sx, src["y"] + (src["h"] if down else 0))
            b = b or (tx, dst["y"] + (0 if down else dst["h"]))
            mid = (a[1] + b[1]) / 2
            return simplify_pts([a, (a[0], mid), (b[0], mid), b])
        right = tx > sx
        a = a or (src["x"] + (src["w"] if right else 0), sy)
        b = b or (dst["x"] + (0 if right else dst["w"]), ty)
        mid = (a[0] + b[0]) / 2
        return simplify_pts([a, (mid, a[1]), (mid, b[1]), b])
    if a is None:
        a = clip(src, way[0] if way else (b or centre(dst)))
    if b is None:
        b = clip(dst, way[-1] if way else a)
    return simplify_pts([a] + way + [b])


def simplify_pts(pts):
    out = []
    for p in pts:
        if not out or abs(out[-1][0] - p[0]) > 0.01 or abs(out[-1][1] - p[1]) > 0.01:
            out.append(p)
    return out if len(out) > 1 else out + out


def diagram_of(d, kind=None):
    """A Diagram (what a description says) from a drawing read from a file: its boxes, lines and groups."""
    dg = Diagram(kind)
    dg.limited = False
    key_of = {}
    lifelines = [n for n in d["nodes"] if n["shape"] == "lifeline"]
    plain = colours("blue")[0]
    unnamed = {"uml.initial": "Start", "uml.final": "End", "uml.fork": "fork", "uml.join": "join",
               "uml.merge": "merge"}
    for n in d["nodes"]:
        if n.get("type") in unnamed and not n["label"]:
            n = dict(n, label=unnamed[n["type"]], decoration=False)
        if n.get("decoration") or n["id"] == "title" or (not n["label"] and not n.get("when")):
            continue
        label = n["label"] or n.get("when") or ""
        if n.get("type"):
            shape = "@" + n["type"]
        else:
            shape = None if n["shape"] in ("box", "lifeline", "card") else n["shape"]
            shape = shape if shape in ("round", "decision", "circle", "database", "data", "hexagon", "note", "text",
                                       "dot") else None
        key = dg.add_node(label or n["id"], shape, when=n.get("when"))
        dg.nodes[key].label = clean_label(n["label"]) if n["label"] else ""
        if n.get("type") in typed.CLASS_TYPES and n.get("parts"):
            dg.nodes[key].label = clean_label(n["parts"][0][0][-1]) if n["parts"][0][0] else dg.nodes[key].label
            attrs = [clean_label(x) for x in n["parts"][1][0]]
            methods = [clean_label(x) for x in n["parts"][2][0]]
            if attrs:
                dg.nodes[key].extra["attrs"] = attrs
            if methods:
                dg.nodes[key].extra["methods"] = methods
        for k in ("desc", "tech"):
            if n.get(k):
                dg.nodes[key].extra[k] = clean_label(n[k])
        fill = n.get("fill") if not n.get("type") else None
        if fill and fill != "none" and fill != plain and HEX.fullmatch(fill) and fill != "#ffffff":
            dg.nodes[key].color = fill   # a colour given in draw.io: kept when it is laid out again
        key_of[n["id"]] = key
    group_name = {g["id"]: g["name"] or g["id"] for g in d["groups"]}
    for g in d["groups"]:
        info = {}
        if g.get("kind") and g["kind"] != "group":
            info["kind"] = g["kind"]
        if g.get("level") and g.get("kind") == "boundary":
            info["level"] = g["level"]
        if g.get("parent") in group_name and group_name[g["parent"]] != group_name[g["id"]]:
            info["parent"] = group_name[g["parent"]]
        if info:
            dg.group_info[group_name[g["id"]]] = info
            dg.group_of(group_name[g["id"]])
    for n in d["nodes"]:
        if n["id"] in key_of:
            gid = n.get("group")
            if gid is None:   # the smallest group the box is in
                inside = [g for g in d["groups"] if g["x"] <= n["x"] and g["y"] <= n["y"] and
                          n["x"] + n["w"] <= g["x"] + g["w"] and n["y"] + n["h"] <= g["y"] + g["h"]]
                if inside:
                    gid = min(inside, key=lambda g: g["w"] * g["h"])["id"]
            if gid in group_name:
                dg.set_group(key_of[n["id"]], group_name[gid])
    if lifelines and not kind:
        dg.kind = "sequence"
    for e in d["edges"]:
        a, b = key_of.get(e.get("src")), key_of.get(e.get("dst"))
        if dg.kind == "sequence" and (a is None or b is None) and len(e["points"]) >= 2:
            # a message drawn between lifelines without being joined to them
            def at(x):
                best = min(lifelines, key=lambda n: abs(n["x"] + n["w"] / 2 - x), default=None)
                return key_of.get(best["id"]) if best and abs(best["x"] + best["w"] / 2 - x) < 12 else None
            a = a or at(e["points"][0][0])
            b = b or at(e["points"][-1][0])
        if a and b:
            rel = None
            he, hs = e.get("head_end"), e.get("head_start")
            if dg.kind not in (None, "class", "usecase", "component", "c4", "state", "activity"):
                he = hs = None
            if he == "triangle":
                rel = "implement" if e.get("dashed") else "inherit"
            elif he in ("diamond", "diamond_filled") or hs in ("diamond", "diamond_filled"):
                rel = "compose" if "diamond_filled" in (he, hs) else "aggregate"
                if hs in ("diamond", "diamond_filled") and he not in ("diamond", "diamond_filled"):
                    a, b = b, a   # the diamond is at the whole: the line goes from the part to it
            elif he == "open" and e.get("dashed"):
                f = fold(e.get("label") or "").strip("<>«» ")
                rel = "include" if f.startswith("includ") else "extend" if f.startswith("extend") else "depend"
            ends = tuple(e["ends"]) if e.get("ends") and any(e["ends"]) else None
            dg.edges.append(Edge(a, b, e.get("label") or "", bool(e.get("dashed")), e.get("heads", "end"), rel,
                                 ends))
    return dg


# --- Changes in place (a drawing changed in draw.io) ---------------------------------------------

def find_cell(f, said, kinds=("vertex",)):
    """The ids of the cells whose words are the ones said (whole words first, then a part)."""
    want = fold(said)
    whole, part = [], []
    for cid, data, cell in cells_of(f.root):
        if not any(cell.get(k) == "1" for k in kinds):
            continue
        style = style_of(cell.get("style"))
        words = fold(words_of(data.get("label") if data is not None else cell.get("value"), style).replace("\n", " "))
        if not words:
            continue
        if words == want:
            whole.append(cid)
        elif want and want in words:
            part.append(cid)
    return whole or part


def set_words(f, cid, text):
    """New words for a cell; a box grows (about its middle) when they no longer fit."""
    for c, data, cell in cells_of(f.root):
        if c == cid:
            style = style_of(cell.get("style"))
            value = label_html(text) if style.get("html") == "1" else text
            if data is not None:
                data.set("label", value)
            else:
                cell.set("value", value)
            geo = cell.find("mxGeometry")
            if cell.get("vertex") == "1" and geo is not None and geo.get("width"):
                size = fnum(style.get("fontSize"), 12) or 12
                bold = style.get("fontStyle") in ("1", "3", "5", "7")
                w, h = fnum(geo.get("width")), fnum(geo.get("height"))
                shape = shape_of(style, w, h)
                need_w, need_h = box_size(wrap(text, size, max(170.0, w - 28), bold), shape, size, bold)
                if need_w > w + 0.5:
                    geo.set("x", num(fnum(geo.get("x")) - (need_w - w) / 2))
                    geo.set("width", num(need_w))
                if need_h > h + 0.5:
                    geo.set("y", num(fnum(geo.get("y")) - (need_h - h) / 2))
                    geo.set("height", num(need_h))
            return True
    return False


def cell_by_id(f, cid):
    for c, data, cell in cells_of(f.root):
        if c == cid:
            return data, cell
    return None, None


def element_of(f, cid):
    for el in list(f.root):
        if el.get("id") == cid:
            return el
    return None


def remove_cell(f, cid, bridge=True):
    """Takes a box out with its lines (joining what came before it to what came after), or a line, or a group (its
    boxes stay where they are)."""
    data, cell = cell_by_id(f, cid)
    if cell is None:
        return False
    if cell.get("edge") == "1":
        f.root.remove(element_of(f, cid))
        return True
    ins = [(c, cl) for c, _, cl in cells_of(f.root) if cl.get("edge") == "1" and cl.get("target") == cid
           and cl.get("source") != cid]
    outs = [(c, cl) for c, _, cl in cells_of(f.root) if cl.get("edge") == "1" and cl.get("source") == cid
            and cl.get("target") != cid]
    children = [(c, cl) for c, _, cl in cells_of(f.root) if cl.get("parent") == cid]
    geo = cell.find("mxGeometry")
    gx, gy = (fnum(geo.get("x")), fnum(geo.get("y"))) if geo is not None else (0, 0)
    for c, cl in children:
        if cl.get("vertex") == "1":
            cg = cl.find("mxGeometry")
            if cg is not None:
                cg.set("x", num(fnum(cg.get("x")) + gx))
                cg.set("y", num(fnum(cg.get("y")) + gy))
            cl.set("parent", cell.get("parent") or "1")
        else:
            f.root.remove(element_of(f, c))
    for c, cl in ins + outs:
        el = element_of(f, c)
        if el is not None:
            f.root.remove(el)
    if bridge:
        n = 0
        for _, i in ins:
            for _, o in outs:
                n += 1
                style = style_of(o.get("style"))
                for k in list(style):
                    if k.startswith(("exit", "entry")):
                        del style[k]
                e = ET.SubElement(f.root, "mxCell", {"id": new_id(f, "e"), "value": o.get("value") or "",
                                                     "style": style_text(style), "edge": "1",
                                                     "parent": o.get("parent") or "1", "source": i.get("source"),
                                                     "target": o.get("target")})
                ET.SubElement(e, "mxGeometry", {"relative": "1", "as": "geometry"})
    el = element_of(f, cid)
    if el is not None:
        f.root.remove(el)
    return True


def new_id(f, prefix):
    used = {c for c, _, _ in cells_of(f.root)}
    i = 1
    while f"{prefix}{i}" in used:
        i += 1
    return f"{prefix}{i}"


def absolute(f, cid):
    data, cell = cell_by_id(f, cid)
    x = y = 0.0
    depth = 0
    while cell is not None and depth < 20:
        geo = cell.find("mxGeometry")
        if geo is not None and cell.get("vertex") == "1":
            x += fnum(geo.get("x"))
            y += fnum(geo.get("y"))
        parent = cell.get("parent")
        if parent in (None, "0", "1"):
            break
        data, cell = cell_by_id(f, parent)
        depth += 1
    return x, y


def boxes(f):
    out = []
    for cid, data, cell in cells_of(f.root):
        if cell.get("vertex") == "1" and cell.get("parent") in ("1", None):
            geo = cell.find("mxGeometry")
            if geo is not None:
                out.append((cid, fnum(geo.get("x")), fnum(geo.get("y")), fnum(geo.get("width")),
                            fnum(geo.get("height"))))
    return out


def add_after(f, after_id, label, shape=None, tree=False):
    """A new box after another: in a flow, put between it and what came after it (everything below or to the right
    of it moves to make room); in a tree, a new child beside the others. Returns the new box's id."""
    data, cell = cell_by_id(f, after_id)
    geo = cell.find("mxGeometry")
    ax, ay = absolute(f, after_id)
    aw, ah = fnum(geo.get("width"), 120), fnum(geo.get("height"), 40)
    style = style_of(cell.get("style"))
    if shape:
        style = style_of(SHAPE_STYLE.get(shape, SHAPE_STYLE["box"]) + "".join(
            f"{k}={style[k]};" for k in ("fillColor", "strokeColor", "fontColor", "fontSize") if k in style))
    style.pop("fontStyle", None) if tree else None
    lines = wrap(label, fnum(style.get("fontSize"), 13), 170)
    w, h = box_size(lines, shape or "box", fnum(style.get("fontSize"), 13))
    w, h = max(w, aw if not tree else w), max(h, ah if not tree else h)
    outs = [(c, cl) for c, _, cl in cells_of(f.root) if cl.get("edge") == "1" and cl.get("source") == after_id
            and cl.get("target") != after_id]
    targets = [cl.get("target") for _, cl in outs if cl.get("target")]
    tpos = [absolute(f, t) for t in targets if cell_by_id(f, t)[1] is not None]
    acx, acy = ax + aw / 2, ay + ah / 2
    sideways = bool(tpos) and all(abs(tx - ax) > abs(ty - ay) for tx, ty in tpos)
    nid = new_id(f, "n")
    if tree:
        # a child: beside the last child, or under the parent
        kids = [absolute(f, t) + (cell_by_id(f, t)[1].find("mxGeometry"),) for t in targets
                if cell_by_id(f, t)[1] is not None]
        if kids:
            kx, ky, kg = max(kids, key=lambda k: (k[1], k[0]))
            x, y = kx + fnum(kg.get("width")) + 30, ky
        else:
            x, y = acx - w / 2, ay + ah + 60
        x, y = free_place(f, x, y, w, h)
        edge_style = style_of(outs[0][1].get("style")) if outs else style_of(
            "edgeStyle=orthogonalEdgeStyle;rounded=0;html=1;endArrow=none;")
        for k in list(edge_style):
            if k.startswith(("exit", "entry")):
                del edge_style[k]
        add_vertex(f, nid, label, style, x, y, w, h)
        add_edge(f, after_id, nid, edge_style)
        return nid
    gap = 60
    if sideways:
        shift_from(f, ax + aw, w + gap, axis="x", skip={after_id})
        x, y = ax + aw + gap, acy - h / 2
    else:
        shift_from(f, ay + ah, h + gap, axis="y", skip={after_id})
        x, y = acx - w / 2, ay + ah + gap
    add_vertex(f, nid, label, style, x, y, w, h)
    edge_style = style_of(outs[0][1].get("style")) if outs else style_of(
        "edgeStyle=orthogonalEdgeStyle;rounded=0;html=1;endArrow=block;endFill=1;")
    for k in list(edge_style):
        if k.startswith(("exit", "entry")):
            del edge_style[k]
    for c, cl in outs:   # what came after it now comes after the new one
        cl.set("source", nid)
        st = style_of(cl.get("style"))
        for k in list(st):
            if k.startswith("exit"):
                del st[k]
        cl.set("style", style_text(st))
        geo_e = cl.find("mxGeometry")
        if geo_e is not None:
            for arr in geo_e.findall("Array"):
                geo_e.remove(arr)
    add_edge(f, after_id, nid, edge_style)
    return nid


def add_vertex(f, nid, label, style, x, y, w, h):
    cell = ET.SubElement(f.root, "mxCell", {"id": nid, "value": label_html(label) if style.get("html") == "1" else label,
                                            "style": style_text(style), "vertex": "1", "parent": "1"})
    geometry(cell, x, y, w, h)
    return cell


def add_edge(f, a, b, style, label=""):
    e = ET.SubElement(f.root, "mxCell", {"id": new_id(f, "e"), "value": label, "style": style_text(style),
                                         "edge": "1", "parent": "1", "source": a, "target": b})
    ET.SubElement(e, "mxGeometry", {"relative": "1", "as": "geometry"})
    return e


def shift_from(f, at, by, axis="y", skip=()):
    """Moves every box (and every bend of a line) past a line across the drawing, to make room."""
    k = "y" if axis == "y" else "x"
    for cid, data, cell in cells_of(f.root):
        if cid in skip or cell.get("parent") not in ("1", None):
            continue
        geo = cell.find("mxGeometry")
        if geo is None:
            continue
        if cell.get("vertex") == "1" and fnum(geo.get(k)) >= at - 1:
            geo.set(k, num(fnum(geo.get(k)) + by))
        if cell.get("edge") == "1":
            for p in geo.iter("mxPoint"):
                if fnum(p.get(k)) >= at - 1:
                    p.set(k, num(fnum(p.get(k)) + by))


def free_place(f, x, y, w, h):
    taken = boxes(f)
    for _ in range(200):
        if not any(x < bx + bw + 12 and bx < x + w + 12 and y < by + bh + 12 and by < y + h + 12
                   for _, bx, by, bw, bh in taken):
            return x, y
        x += 30
    return x, y


def add_free(f, label, shape=None):
    """A new box with no place given: right of everything, below the last one put there."""
    taken = boxes(f)
    right = max((bx + bw for _, bx, by, bw, bh in taken), default=0) + 60
    style = style_of(SHAPE_STYLE.get(shape or "box", SHAPE_STYLE["box"]) + "fillColor=#dae8fc;strokeColor=#6c8ebf;")
    lines = wrap(label, 13, 170)
    w, h = box_size(lines, shape or "box")
    x, y = free_place(f, right, min((by for _, bx, by, bw, bh in taken), default=40), w, h)
    nid = new_id(f, "n")
    add_vertex(f, nid, label, style, x, y, w, h)
    return nid


def restyle(f, cid, shape=None, fill=None, stroke=None):
    data, cell = cell_by_id(f, cid)
    style = style_of(cell.get("style"))
    if shape:
        keep = {k: style[k] for k in ("fillColor", "strokeColor", "fontColor", "fontSize", "fontStyle") if k in style}
        style = style_of(SHAPE_STYLE.get(shape, SHAPE_STYLE["box"]))
        style.update(keep)
    if fill:
        style["fillColor"], style["strokeColor"] = fill, stroke
    cell.set("style", style_text(style))
