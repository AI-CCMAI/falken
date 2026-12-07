"""OpenDocument text for the Documents application: Markdown parts to an .odt file and back, and the
reading of documents written elsewhere (.odt, .docx), with the standard library only.

A document is a list of blocks, and each block is one part the user can point at with a number:

    {"t": "h", "level": 1-3, "text": inline}     a heading
    {"t": "p", "text": inline}                    a paragraph ("\\n" inside is a line break)
    {"t": "li", "list": "bullet"|"number", "level": 0|1, "text": inline}   one item of a list
    {"t": "table", "rows": [[inline, ...], ...], "header": bool}           a table
    {"t": "break"}                                a page break (Markdown: a line '---')
    {"t": "toc"}                                  a table of contents, without page numbers ('[TOC]')

`inline` is Markdown: **bold**, *italic*, <u>underline</u>, [words](address). The model writes Markdown,
which it knows, and reads the same Markdown back.

Writing needs no XML library (templates and escaping); reading needs xml.etree (pyexpat). Reading is
done with limits, because a document may come from anywhere: a zip of at most MAX_MEMBERS members and
MAX_UNPACKED bytes, no member more than MAX_RATIO times its packed size, no name with '..' or a leading
'/', and no XML with a DOCTYPE (neither ODF nor OOXML ever needs one; it is how entity bombs come in).
"""
import io
import json
import re
import time
import unicodedata
import zipfile
from urllib.parse import urlparse

GENERATOR = "Falken Office 1"
MIMETYPE = "application/vnd.oasis.opendocument.text"
MAX_FILE = 50 * 1024 * 1024        # bytes of a document file
MAX_UNPACKED = 100 * 1024 * 1024   # bytes of all its members, unpacked
MAX_MEMBERS = 2000
MAX_RATIO = 100                    # unpacked size / packed size of one member (past 1 MB)
MAX_BLOCKS = 20000

NS = {
    "office": "urn:oasis:names:tc:opendocument:xmlns:office:1.0",
    "style": "urn:oasis:names:tc:opendocument:xmlns:style:1.0",
    "text": "urn:oasis:names:tc:opendocument:xmlns:text:1.0",
    "table": "urn:oasis:names:tc:opendocument:xmlns:table:1.0",
    "fo": "urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0",
    "xlink": "http://www.w3.org/1999/xlink",
    "dc": "http://purl.org/dc/elements/1.1/",
    "meta": "urn:oasis:names:tc:opendocument:xmlns:meta:1.0",
    "svg": "urn:oasis:names:tc:opendocument:xmlns:svg-compatible:1.0",
    "draw": "urn:oasis:names:tc:opendocument:xmlns:drawing:1.0",
    "loext": "urn:org:documentfoundation:names:experimental:office:xmlns:loext:1.0",
}
W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"

SIZES = {"A4": (21.0, 29.7), "A5": (14.8, 21.0), "Letter": (21.59, 27.94), "Legal": (21.59, 35.56)}
LOOKS = {
    "plain": {"font": "Liberation Sans", "font_size": 11, "margins": 2.0, "page_numbers": False,
              "headings": (16, 13, 11.5)},
    "letter": {"font": "Liberation Serif", "font_size": 12, "margins": 2.5, "page_numbers": False,
               "headings": (14, 12.5, 12)},
    "report": {"font": "Liberation Sans", "font_size": 11, "margins": 2.5, "page_numbers": True,
               "headings": (20, 15, 12.5)},
}


def default_layout(look="plain"):
    k = LOOKS.get(look) or LOOKS["plain"]
    return {"look": look if look in LOOKS else "plain", "size": "A4", "orientation": "portrait",
            "margins": k["margins"], "font": k["font"], "font_size": k["font_size"],
            "page_numbers": k["page_numbers"]}


class Refused(Exception):
    """A file that is not read: too big, a zip bomb, a DOCTYPE, not the kind it says it is."""


# --- Clean text -----------------------------------------------------------------------------

def clean(text):
    """No control or invisible characters (line ends and tabs stay): what is never shown is never read."""
    return "".join(c for c in str(text) if c in "\n\t" or unicodedata.category(c) not in ("Cc", "Cf", "Co", "Cs"))


def xml_text(s):
    s = "".join(c for c in str(s) if c in "\n\t" or (ord(c) >= 32 and unicodedata.category(c) not in ("Cs",)
                                                       and c not in "\ufffe\uffff"))
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def xml_attr(s):
    return xml_text(s).replace('"', "&quot;").replace("\n", " ").replace("\t", " ")


# --- Inline Markdown ------------------------------------------------------------------------
# A run is (text, flags, href): flags a string of the letters b, i, u.

INLINE = re.compile(r"\*\*(?=\S)(.+?)(?<=\S)\*\*|(?<![\w*])\*(?=[^\s*])(.+?)(?<=[^\s*])\*(?![\w*])"
                    r"|(?<!\w)_(?=\S)(.+?)(?<=\S)_(?!\w)|<u>(.+?)</u>|\[([^\]\n]+)\]\(([^)\s]+)\)", re.S)


def runs_of(md, flags="", href=None):
    out, pos = [], 0
    for m in INLINE.finditer(md):
        if m.start() > pos:
            out.append((md[pos:m.start()], flags, href))
        if m.group(1) is not None:
            out += runs_of(m.group(1), _add(flags, "b"), href)
        elif m.group(2) is not None or m.group(3) is not None:
            out += runs_of(m.group(2) if m.group(2) is not None else m.group(3), _add(flags, "i"), href)
        elif m.group(4) is not None:
            out += runs_of(m.group(4), _add(flags, "u"), href)
        else:
            out += runs_of(m.group(5), flags, m.group(6))
        pos = m.end()
    if pos < len(md):
        out.append((md[pos:], flags, href))
    return [r for r in out if r[0]]


def _add(flags, f):
    return "".join(sorted(set(flags + f)))


def md_of(runs, links=True):
    """Runs as Markdown. links=False: a link is its words and its site in brackets (outside documents:
    the real place it goes, never a Markdown link a model might follow)."""
    merged = []
    for text, flags, href in runs:
        if merged and merged[-1][1] == flags and merged[-1][2] == href:
            merged[-1] = (merged[-1][0] + text, flags, href)
        else:
            merged.append((text, flags, href))
    out = []
    for text, flags, href in merged:
        lead = text[:len(text) - len(text.lstrip())]
        trail = text[len(text.rstrip()):]
        core = text.strip()
        if core:
            if "i" in flags:
                core = f"_{core}_" if "b" in flags else f"*{core}*"
            if "b" in flags:
                core = f"**{core}**"
            if "u" in flags:
                core = f"<u>{core}</u>"
        s = lead + core + trail if core else text
        if href:
            if links:
                s = f"[{s}]({href})"
            else:
                site = urlparse(href).hostname or href[:60]
                s = f"{s} ({site})" if site and site not in s else s
        out.append(s)
    return "".join(out)


def plain_of(md):
    return "".join(r[0] for r in runs_of(md))


# --- Markdown parts to blocks ---------------------------------------------------------------

HEAD = re.compile(r"^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$")
ITEM = re.compile(r"^(\s*)([-*+•]|\d{1,9}[.)])\s+(.*)$")
BREAK = re.compile(r"^\s{0,3}([-*_])(\s*\1){2,}\s*$")
TOC = re.compile(r"^\s*\[(toc|contents|índice|indice)\]\s*$", re.I)
TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$")


def cells_of(line):
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    return [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", s)]


def blocks_of(md):
    """Markdown as blocks. Lines of one paragraph keep their line ends (an address in a letter)."""
    lines = str(md).replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out, para, i = [], [], 0

    def close():
        if para:
            out.append({"t": "p", "text": "\n".join(para)})
            para.clear()

    while i < len(lines):
        line = lines[i]
        s = line.strip()
        if not s:
            close()
            i += 1
            continue
        if TOC.match(line):
            close()
            out.append({"t": "toc"})
        elif BREAK.match(line) and not para:
            out.append({"t": "break"})
        elif HEAD.match(line):
            close()
            m = HEAD.match(line)
            out.append({"t": "h", "level": min(len(m.group(1)), 3), "text": m.group(2)})
        elif s.startswith("|"):
            close()
            rows, header = [], False
            while i < len(lines) and lines[i].strip().startswith("|"):
                if TABLE_SEP.match(lines[i]):
                    header = header or len(rows) == 1
                else:
                    rows.append(cells_of(lines[i]))
                i += 1
            width = max(len(r) for r in rows) if rows else 0
            if rows:
                out.append({"t": "table", "header": header, "rows": [r + [""] * (width - len(r)) for r in rows]})
            continue
        elif ITEM.match(line):
            close()
            m = ITEM.match(line)
            indent = len(m.group(1).expandtabs(4))
            out.append({"t": "li", "list": "number" if m.group(2)[0].isdigit() else "bullet",
                        "level": 1 if indent >= 2 else 0, "text": m.group(3).strip()})
        else:
            para.append(s)
        i += 1
    close()
    return out[:MAX_BLOCKS]


def md_of_block(b, number=None, links=True):
    t = b["t"]
    if t == "h":
        return "#" * b["level"] + " " + b["text"]
    if t == "li":
        mark = f"{number or 1}." if b["list"] == "number" else "-"
        return "  " * b["level"] + mark + " " + b["text"]
    if t == "table":
        rows = b["rows"]
        lines = ["| " + " | ".join(c.replace("|", "\\|").replace("\n", " ") for c in r) + " |" for r in rows]
        if b.get("header") and rows:
            lines.insert(1, "|" + "|".join("---" for _ in rows[0]) + "|")
        return "\n".join(lines)
    if t == "break":
        return "---"
    if t == "toc":
        return "[TOC]"
    return b["text"]


def parts_of(blocks):
    """The Markdown of each block, numbered lists counted as they stand."""
    out, count = [], {}
    prev = None
    for b in blocks:
        if b["t"] == "li":
            if prev is None or prev["t"] != "li":
                count = {}
            if b["level"] == 0:
                count.pop(1, None)
            if count.get(("kind", b["level"])) != b["list"]:   # a list of the other kind starts again
                count[b["level"]] = 0
                count[("kind", b["level"])] = b["list"]
            count[b["level"]] = count.get(b["level"], 0) + 1
            out.append(md_of_block(b, count[b["level"]]))
        else:
            out.append(md_of_block(b))
        prev = b
    return out


def plain_text(blocks):
    """The document as plain text (the .txt export)."""
    out = []
    for b, md in zip(blocks, parts_of(blocks)):
        if b["t"] == "table":
            out.append("\n".join("\t".join(plain_of(c) for c in r) for r in b["rows"]))
        elif b["t"] == "break":
            out.append("\f")
        elif b["t"] == "toc":
            continue
        elif b["t"] == "h":
            out.append(plain_of(b["text"]))
        elif b["t"] == "li":
            out.append(md.split(" ", 1)[0].replace("-", "•") + " " + plain_of(b["text"]) if b["level"] == 0
                       else "    " + md.strip().split(" ", 1)[0].replace("-", "◦") + " " + plain_of(b["text"]))
        else:
            out.append(plain_of(b["text"]))
    return "\n\n".join(out).replace("\n\n\f\n\n", "\n\f\n") + "\n"


# --- Writing --------------------------------------------------------------------------------

STYLE_OF = {"b": "T_b", "i": "T_i", "u": "T_u", "bi": "T_bi", "bu": "T_bu", "iu": "T_iu", "biu": "T_biu"}


def runs_xml(md):
    out = []
    for text, flags, href in runs_of(md):
        body = _spaces(text)
        if flags:
            body = f'<text:span text:style-name="{STYLE_OF[flags]}">{body}</text:span>'
        if href:
            body = f'<text:a xlink:type="simple" xlink:href="{xml_attr(href)}">{body}</text:a>'
        out.append(body)
    return "".join(out)


def _spaces(text):
    """Line ends, tabs and runs of spaces as ODF writes them."""
    out = []
    for k, line in enumerate(text.split("\n")):
        if k:
            out.append("<text:line-break/>")
        for j, piece in enumerate(line.split("\t")):
            if j:
                out.append("<text:tab/>")
            piece = xml_text(piece)
            piece = re.sub(r"(?<= ) +", lambda m: f'<text:s text:c="{len(m.group(0))}"/>', piece)
            if piece.startswith(" "):
                piece = '<text:s/>' + piece[1:]
            out.append(piece)
    return "".join(out)


def body_xml(blocks):
    out, i, tables = [], 0, 0
    headings = [b for b in blocks if b["t"] == "h"]
    while i < len(blocks):
        b = blocks[i]
        t = b["t"]
        if t == "h":
            out.append(f'<text:h text:style-name="Heading_20_{b["level"]}" text:outline-level="{b["level"]}">'
                       f'{runs_xml(b["text"])}</text:h>')
        elif t == "p":
            out.append(f'<text:p text:style-name="Text_20_body">{runs_xml(b["text"])}</text:p>')
        elif t == "break":
            out.append('<text:p text:style-name="P_break"/>')
        elif t == "toc":
            items = "".join(f'<text:p text:style-name="Contents_20_{h["level"]}">{_spaces(plain_of(h["text"]))}</text:p>'
                            for h in headings)
            out.append('<text:table-of-content text:name="Contents" text:protected="false">'
                       '<text:table-of-content-source text:outline-level="3" text:use-index-marks="false">'
                       '<text:index-title-template text:style-name="Contents_20_Heading">Contents</text:index-title-template>'
                       '</text:table-of-content-source><text:index-body>'
                       '<text:index-title text:name="Contents_Head"><text:p text:style-name="Contents_20_Heading">'
                       f'Contents</text:p></text:index-title>{items}</text:index-body></text:table-of-content>')
        elif t == "table":
            tables += 1
            rows = b["rows"]
            n = max((len(r) for r in rows), default=1)
            x = [f'<table:table table:name="Table{tables}" table:style-name="Tbl">'
                 f'<table:table-column table:style-name="TblCol" table:number-columns-repeated="{n}"/>']
            for k, r in enumerate(rows):
                head = k == 0 and b.get("header")
                cells = "".join(f'<table:table-cell table:style-name="TblCell" office:value-type="string">'
                                f'<text:p text:style-name="{"Table_20_Heading" if head else "Table_20_Contents"}">'
                                f'{runs_xml(c)}</text:p></table:table-cell>' for c in r + [""] * (n - len(r)))
                row = f"<table:table-row>{cells}</table:table-row>"
                x.append(f"<table:table-header-rows>{row}</table:table-header-rows>" if head else row)
            x.append("</table:table>")
            out.append("".join(x))
        elif t == "li":
            # a run of items is one list; items of level 1 go inside the item before them
            j = i
            while j < len(blocks) and blocks[j]["t"] == "li":
                j += 1
            out.append(_list_xml(blocks[i:j]))
            i = j
            continue
        i += 1
    return "".join(out)


def _list_xml(items):
    out, k = [], 0
    while k < len(items):
        kind = items[k]["list"] if items[k]["level"] == 0 else items[k]["list"]
        out.append(f'<text:list text:style-name="{"L_number" if kind == "number" else "L_bullet"}">')
        while k < len(items) and (items[k]["level"] == 1 or items[k]["list"] == kind):
            it = items[k]
            k += 1
            if it["level"] == 1:   # a sub-item with no item before it in this list
                out.append(f'<text:list-item><text:list>{_item(it)}</text:list></text:list-item>')
                continue
            subs = []
            while k < len(items) and items[k]["level"] == 1:
                subs.append(items[k])
                k += 1
            inner = ""
            if subs:
                skind = subs[0]["list"]
                inner = (f'<text:list text:style-name="{"L_number" if skind == "number" else "L_bullet"}">'
                         + "".join(_item(s) for s in subs) + "</text:list>")
            out.append(f'<text:list-item><text:p text:style-name="List_20_Paragraph">{runs_xml(it["text"])}</text:p>'
                       f'{inner}</text:list-item>')
        out.append("</text:list>")
    return "".join(out)


def _item(it):
    return f'<text:list-item><text:p text:style-name="List_20_Paragraph">{runs_xml(it["text"])}</text:p></text:list-item>'


ROOT_NS = " ".join(f'xmlns:{k}="{v}"' for k, v in NS.items() if k != "loext")


def content_xml(blocks, layout):
    w, h = page_size(layout)
    text_width = max(2.0, w - 2 * float(layout["margins"]))
    spans = "".join(
        f'<style:style style:name="{name}" style:family="text"><style:text-properties'
        + (' fo:font-weight="bold" style:font-weight-asian="bold" style:font-weight-complex="bold"' if "b" in f else "")
        + (' fo:font-style="italic" style:font-style-asian="italic" style:font-style-complex="italic"' if "i" in f else "")
        + (' style:text-underline-style="solid" style:text-underline-width="auto" style:text-underline-color="font-color"'
           if "u" in f else "")
        + "/></style:style>" for f, name in STYLE_OF.items())
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<office:document-content {ROOT_NS} office:version="1.3"><office:automatic-styles>{spans}'
            '<style:style style:name="P_break" style:family="paragraph" style:parent-style-name="Standard">'
            '<style:paragraph-properties fo:break-before="page"/></style:style>'
            f'<style:style style:name="Tbl" style:family="table"><style:table-properties style:width="{text_width:.2f}cm" '
            'table:align="margins" fo:margin-top="0.1cm" fo:margin-bottom="0.2cm"/></style:style>'
            '<style:style style:name="TblCol" style:family="table-column"/>'
            '<style:style style:name="TblCell" style:family="table-cell"><style:table-cell-properties '
            'fo:padding="0.1cm" fo:border="0.5pt solid #000000"/></style:style>'
            '</office:automatic-styles><office:body><office:text>'
            f'{body_xml(blocks)}</office:text></office:body></office:document-content>')


def page_size(layout):
    w, h = SIZES.get(layout.get("size"), SIZES["A4"])
    return (h, w) if layout.get("orientation") == "landscape" else (w, h)


def styles_xml(layout):
    look = LOOKS.get(layout.get("look")) or LOOKS["plain"]
    font, size = layout["font"], float(layout["font_size"])
    h1, h2, h3 = look["headings"]
    w, h = page_size(layout)
    m = float(layout["margins"])
    numbers = bool(layout.get("page_numbers"))
    footer_style = ('<style:footer-style><style:header-footer-properties fo:min-height="0.6cm" '
                    'fo:margin-top="0.3cm"/></style:footer-style>' if numbers else "<style:footer-style/>")
    footer = ('<style:footer><text:p text:style-name="Footer"><text:page-number text:select-page="current">1'
              '</text:page-number></text:p></style:footer>' if numbers else "")

    def para(name, display, parent="Standard", props="", text="", cls="text", next_=None):
        nxt = f' style:next-style-name="{next_}"' if next_ else ""
        return (f'<style:style style:name="{name}" style:display-name="{display}" style:family="paragraph" '
                f'style:parent-style-name="{parent}" style:class="{cls}"{nxt}>'
                + (f"<style:paragraph-properties {props}/>" if props else "")
                + (f"<style:text-properties {text}/>" if text else "") + "</style:style>")

    def heading(level, pt):
        return para(f"Heading_20_{level}", f"Heading {level}", "Heading",
                    f'fo:margin-top="{0.42 if level == 1 else 0.35}cm" fo:margin-bottom="0.21cm" fo:keep-with-next="always"',
                    f'fo:font-size="{pt}pt" fo:font-weight="bold" style:font-weight-asian="bold" '
                    f'style:font-weight-complex="bold"', "text", "Text_20_body").replace(
                        'style:class="text"', f'style:class="text" style:default-outline-level="{level}"')

    def list_style(name, numbered):
        levels = []
        for lv in (1, 2):
            indent = 0.635 * lv
            props = (f'<style:list-level-properties text:list-level-position-and-space-mode="label-alignment">'
                     f'<style:list-level-label-alignment text:label-followed-by="listtab" text:list-tab-stop-position="{indent:.3f}cm" '
                     f'fo:text-indent="-0.635cm" fo:margin-left="{indent:.3f}cm"/></style:list-level-properties>')
            if numbered:
                levels.append(f'<text:list-level-style-number text:level="{lv}" style:num-suffix="." '
                              f'style:num-format="{"1" if lv == 1 else "a"}">{props}</text:list-level-style-number>')
            else:
                levels.append(f'<text:list-level-style-bullet text:level="{lv}" text:bullet-char="{"•" if lv == 1 else "◦"}">'
                              f'{props}</text:list-level-style-bullet>')
        return f'<text:list-style style:name="{name}">{"".join(levels)}</text:list-style>'

    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<office:document-styles {ROOT_NS} office:version="1.3">'
            f'<office:font-face-decls><style:font-face style:name="{xml_attr(font)}" svg:font-family="&apos;{xml_attr(font)}&apos;"/>'
            '</office:font-face-decls><office:styles>'
            '<style:default-style style:family="paragraph"><style:paragraph-properties fo:orphans="2" fo:widows="2"/>'
            f'<style:text-properties style:font-name="{xml_attr(font)}" fo:font-size="{size:g}pt" '
            f'style:font-size-asian="{size:g}pt" style:font-size-complex="{size:g}pt" fo:language="none"/></style:default-style>'
            '<style:style style:name="Standard" style:family="paragraph" style:class="text"/>'
            + para("Heading", "Heading", "Standard", 'fo:margin-top="0.42cm" fo:margin-bottom="0.21cm" fo:keep-with-next="always"',
                   "", "text", "Text_20_body")
            + para("Text_20_body", "Text body", "Standard", 'fo:margin-top="0cm" fo:margin-bottom="0.25cm" fo:line-height="115%"')
            + para("List_20_Paragraph", "List Paragraph", "Standard", 'fo:margin-top="0cm" fo:margin-bottom="0.1cm"', "", "list")
            + heading(1, h1) + heading(2, h2) + heading(3, h3)
            + para("Table_20_Contents", "Table Contents", "Standard", "", "", "extra")
            + para("Table_20_Heading", "Table Heading", "Table_20_Contents", "",
                   'fo:font-weight="bold" style:font-weight-asian="bold" style:font-weight-complex="bold"', "extra")
            + para("Footer", "Footer", "Standard", 'fo:text-align="center"', "", "extra")
            + para("Contents_20_Heading", "Contents Heading", "Heading", "",
                   f'fo:font-size="{h2}pt" fo:font-weight="bold"', "index")
            + para("Contents_20_1", "Contents 1", "Standard", 'fo:margin-left="0cm"', "", "index")
            + para("Contents_20_2", "Contents 2", "Standard", 'fo:margin-left="0.5cm"', "", "index")
            + para("Contents_20_3", "Contents 3", "Standard", 'fo:margin-left="1cm"', "", "index")
            + list_style("L_bullet", False) + list_style("L_number", True)
            + '</office:styles><office:automatic-styles><style:page-layout style:name="pm1">'
            f'<style:page-layout-properties fo:page-width="{w:.2f}cm" fo:page-height="{h:.2f}cm" '
            f'style:print-orientation="{layout.get("orientation", "portrait")}" fo:margin-top="{m:g}cm" '
            f'fo:margin-bottom="{m:g}cm" fo:margin-left="{m:g}cm" fo:margin-right="{m:g}cm"/>{footer_style}'
            '</style:page-layout></office:automatic-styles><office:master-styles>'
            f'<style:master-page style:name="Standard" style:page-layout-name="pm1">{footer}</style:master-page>'
            '</office:master-styles></office:document-styles>')


def meta_xml(title, layout, created=None):
    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<office:document-meta {ROOT_NS} office:version="1.3"><office:meta>'
            f"<meta:generator>{GENERATOR}</meta:generator><dc:title>{xml_text(title)}</dc:title>"
            f"<meta:creation-date>{xml_text(created or now)}</meta:creation-date><dc:date>{now}</dc:date>"
            f'<meta:user-defined meta:name="Falken layout">{xml_text(json.dumps(layout, sort_keys=True))}</meta:user-defined>'
            "</office:meta></office:document-meta>")


MANIFEST = ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<manifest:manifest xmlns:manifest="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0" manifest:version="1.3">'
            f'<manifest:file-entry manifest:full-path="/" manifest:version="1.3" manifest:media-type="{MIMETYPE}"/>'
            '<manifest:file-entry manifest:full-path="content.xml" manifest:media-type="text/xml"/>'
            '<manifest:file-entry manifest:full-path="styles.xml" manifest:media-type="text/xml"/>'
            '<manifest:file-entry manifest:full-path="meta.xml" manifest:media-type="text/xml"/>'
            '</manifest:manifest>')


def odt_bytes(title, blocks, layout, created=None):
    """A whole .odt file: mimetype first and stored, as ODF requires."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(zipfile.ZipInfo("mimetype", (2026, 1, 1, 0, 0, 0)), MIMETYPE, compress_type=zipfile.ZIP_STORED)
        for name, data in (("content.xml", content_xml(blocks, layout)), ("styles.xml", styles_xml(layout)),
                           ("meta.xml", meta_xml(title, layout, created)), ("META-INF/manifest.xml", MANIFEST)):
            z.writestr(zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0)), data.encode("utf-8"),
                       compress_type=zipfile.ZIP_DEFLATED)
    return buf.getvalue()


# --- Reading: the zip and the XML, with limits ------------------------------------------------

def open_zip(data):
    """The members of a zip, checked: {name: bytes} is read lazily by `member`."""
    if len(data) > MAX_FILE:
        raise Refused("the file is too big to read")
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
        infos = z.infolist()
    except (zipfile.BadZipFile, ValueError, OSError):
        raise Refused("it is not a document of that kind (not a zip)")
    if len(infos) > MAX_MEMBERS:
        raise Refused("it has too many parts inside")
    total = 0
    for inf in infos:
        name = inf.filename
        if name.startswith("/") or "\\" in name or ".." in name.split("/"):
            raise Refused("it has a part with a dangerous name")
        total += inf.file_size
        if inf.file_size > (1 << 20) and inf.file_size > MAX_RATIO * max(inf.compress_size, 1):
            raise Refused("it unpacks to far more than its size (a zip bomb)")
    if total > MAX_UNPACKED:
        raise Refused("it unpacks to more than 100 MB")
    return z


def member(z, name, limit=MAX_UNPACKED):
    try:
        with z.open(name) as fh:
            data = fh.read(limit + 1)
    except KeyError:
        return None
    if len(data) > limit:
        raise Refused("a part of it is too big")
    return data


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
    """XML without DOCTYPE (no entities: no entity bomb, no outside file pulled in), in UTF-8 only."""
    import xml.etree.ElementTree as ET   # (needs pyexpat: only here, so writing works without it)
    if not_utf8(data):
        raise Refused("its XML is not in UTF-8, which documents always are")
    if re.search(rb"<!\s*(DOCTYPE|ENTITY)", data, re.I):
        raise Refused("it carries a DOCTYPE, which documents never need")
    try:
        return ET.fromstring(data)
    except ET.ParseError:
        raise Refused("its XML is broken")


def q(prefix, local):
    return "{%s}%s" % (NS[prefix] if prefix in NS else W if prefix == "w" else R, local)


# --- Reading ODF ------------------------------------------------------------------------------

class Reading:
    """What reading a document gives: blocks, title, layout, whether it is one of ours, and what a copy
    of it would lose (or what was left out because nobody sees it)."""

    def __init__(self):
        self.blocks, self.title, self.layout, self.own, self.kind = [], "", None, False, ""
        self.lost, self.hidden, self.macros, self.links = set(), 0, False, True


def read_odt(data):
    r = Reading()
    r.kind = "odt"
    z = open_zip(data)
    names = set(z.namelist())
    mt = member(z, "mimetype", 200)
    if mt is not None and mt.strip() not in (MIMETYPE.encode(), b"application/vnd.oasis.opendocument.text-template"):
        raise Refused("it is not a text document")
    if any(n.startswith(("Basic/", "Scripts/")) for n in names):
        r.macros = True
    if any(n.startswith(("Pictures/", "media/")) for n in names):
        r.lost.add("pictures")
    meta = member(z, "meta.xml", 1 << 20)
    generator = ""
    if meta:
        m = parse_xml(meta)
        g = m.find(".//" + q("meta", "generator"))
        generator = (g.text or "") if g is not None else ""
        t = m.find(".//" + q("dc", "title"))
        r.title = clean(t.text or "").strip() if t is not None else ""
        for u in m.iter(q("meta", "user-defined")):
            if u.get(q("meta", "name")) == "Falken layout":
                try:
                    lay = json.loads(u.text or "")
                    if isinstance(lay, dict):
                        r.layout = {**default_layout(lay.get("look", "plain")), **lay}
                except ValueError:
                    pass
    content = member(z, "content.xml")
    if content is None:
        raise Refused("it has no content")
    root = parse_xml(content)
    reader = OdfText(root, member(z, "styles.xml", 8 << 20))
    r.blocks = reader.blocks()
    r.lost |= reader.lost
    r.hidden = reader.hidden
    r.own = generator.startswith(GENERATOR) and not reader.foreign and r.layout is not None
    if not r.own:
        r.links = False
    return r


class OdfText:
    STYLE_PROPS = ("text-properties", "paragraph-properties")

    def __init__(self, root, styles_data):
        self.root = root
        self.lost, self.hidden, self.foreign = set(), 0, False
        self.style = {}   # name: {"flags", "hidden", "break", "parent"}
        self.containers = [root] + ([parse_xml(styles_data)] if styles_data else [])
        for container in self.containers:
            for st in container.iter(q("style", "style")):
                self._style(st)

    def _style(self, st):
        name = st.get(q("style", "name"))
        info = {"flags": "", "hidden": False, "break": False, "parent": st.get(q("style", "parent-style-name"))}
        tp = st.find(q("style", "text-properties"))
        if tp is not None:
            if tp.get(q("fo", "font-weight")) == "bold":
                info["flags"] += "b"
            if tp.get(q("fo", "font-style")) == "italic":
                info["flags"] += "i"
            if tp.get(q("style", "text-underline-style")) not in (None, "none"):
                info["flags"] += "u"
            color = (tp.get(q("fo", "color")) or "").lower()
            size = tp.get(q("fo", "font-size")) or ""
            m = re.fullmatch(r"([\d.]+)(pt|%)", size)
            if (tp.get(q("text", "display")) == "none" or color in ("#ffffff", "#fff", "white")
                    or (m and float(m.group(1)) < (2 if m.group(2) == "pt" else 20))):
                info["hidden"] = True
        pp = st.find(q("style", "paragraph-properties"))
        if pp is not None and pp.get(q("fo", "break-before")) == "page":
            info["break"] = True
        if name:
            self.style[name] = info

    def _get(self, name, key, depth=0):
        info = self.style.get(name)
        if not info or depth > 8:
            return "" if key == "flags" else False
        v = info[key]
        if key == "flags":
            return "".join(sorted(set(v + self._get(info["parent"], key, depth + 1))))
        return v or self._get(info["parent"], key, depth + 1)

    def blocks(self):
        body = self.root.find(q("office", "body"))
        text = body.find(q("office", "text")) if body is not None else None
        if text is None:
            raise Refused("it is not a text document")
        out = []
        self._children(text, out)
        return out

    def _children(self, el, out, level=0):
        for c in el:
            tag = c.tag
            if len(out) >= MAX_BLOCKS:
                return
            if tag == q("text", "h"):
                lv = int(c.get(q("text", "outline-level")) or 1)
                if lv > 3:
                    self.foreign = True
                out.append({"t": "h", "level": max(1, min(lv, 3)), "text": self.inline(c)})
            elif tag == q("text", "p"):
                st = c.get(q("text", "style-name"))
                if self._get(st, "hidden"):
                    self.hidden += 1
                    continue
                txt = self.inline(c)
                if self._get(st, "break"):
                    if st != "P_break":
                        self.foreign = True
                    out.append({"t": "break"})
                    if txt.strip():
                        out.append({"t": "p", "text": txt})
                elif txt.strip() or st in ("Text_20_body",):
                    out.append({"t": "p", "text": txt})
            elif tag == q("text", "list"):
                self._list(c, out, 0)
            elif tag == q("table", "table"):
                out.append(self._table(c))
            elif tag == q("text", "table-of-content"):
                out.append({"t": "toc"})
            elif tag in (q("text", "section"), q("text", "index-body")):
                self.foreign = True
                self._children(c, out)
            elif tag in (q("text", "sequence-decls"), q("office", "forms"), q("text", "variable-decls"),
                         q("text", "user-field-decls"), q("text", "soft-page-break"), q("table", "table-columns")):
                if tag == q("office", "forms") and len(c):
                    self.lost.add("forms")
                    self.foreign = True
            elif tag in (q("text", "tracked-changes"),):
                self.lost.add("tracked changes")
                self.foreign = True
            else:
                self.foreign = True
                if tag.endswith("}frame") or tag.endswith("}custom-shape"):
                    self.lost.add("pictures and shapes")

    def _list(self, el, out, level):
        style = el.get(q("text", "style-name")) or ""
        kind = "number" if style == "L_number" else "bullet"
        if style not in ("L_bullet", "L_number"):
            self.foreign = True
            kind = self._list_kind(style)
        for item in el:
            if item.tag not in (q("text", "list-item"), q("text", "list-header")):
                continue
            for c in item:
                if c.tag == q("text", "list"):
                    self._list(c, out, level + 1)
                elif c.tag in (q("text", "p"), q("text", "h")):
                    if self._get(c.get(q("text", "style-name")), "hidden"):
                        self.hidden += 1
                        continue
                    out.append({"t": "li", "list": kind, "level": min(level, 1), "text": self.inline(c)})
                    if level > 1:
                        self.foreign = True

    def _list_kind(self, style):
        for container in self.containers:
            for ls in container.iter(q("text", "list-style")):
                if ls.get(q("style", "name")) == style:
                    first = next(iter(ls), None)
                    return "number" if first is not None and first.tag == q("text", "list-level-style-number") \
                        else "bullet"
        return "bullet"

    def _table(self, el):
        rows, header = [], False
        for part in el:
            if part.tag == q("table", "table-header-rows"):
                for row in part:
                    rows.append(self._row(row))
                header = header or bool(rows)
            elif part.tag == q("table", "table-row"):
                rows.append(self._row(part))
            elif part.tag == q("table", "table-rows"):
                for row in part:
                    rows.append(self._row(row))
        width = max((len(r) for r in rows), default=0)
        return {"t": "table", "header": header, "rows": [r + [""] * (width - len(r)) for r in rows][:500]}

    def _row(self, row):
        cells = []
        for c in row:
            if c.tag == q("table", "table-cell"):
                n = min(int(c.get(q("table", "number-columns-repeated")) or 1), 50)
                txt = " ".join(self.inline(p).replace("\n", " ") for p in c
                               if p.tag in (q("text", "p"), q("text", "h")))
                cells += [txt] * n
            elif c.tag == q("table", "covered-table-cell"):
                cells.append("")
        while cells and not cells[-1]:
            cells.pop()
        return cells[:60]

    def inline(self, el):
        runs = []
        self._runs(el, "", None, runs)
        return clean(md_of(runs))

    def _runs(self, el, flags, href, runs):
        if el.text:
            runs.append((el.text, flags, href))
        for c in el:
            tag = c.tag
            if tag == q("text", "span"):
                st = c.get(q("text", "style-name"))
                if self._get(st, "hidden"):
                    self.hidden += 1
                else:
                    if st not in STYLE_OF.values():
                        self.foreign = self.foreign or bool(st)
                    self._runs(c, "".join(sorted(set(flags + self._get(st, "flags")))), href, runs)
            elif tag == q("text", "a"):
                self._runs(c, flags, c.get(q("xlink", "href")) or href, runs)
            elif tag == q("text", "s"):
                runs.append((" " * min(int(c.get(q("text", "c")) or 1), 100), flags, href))
            elif tag == q("text", "tab"):
                runs.append(("\t", flags, href))
            elif tag == q("text", "line-break"):
                runs.append(("\n", flags, href))
            elif tag in (q("text", "hidden-text"), q("text", "hidden-paragraph")):
                self.hidden += 1
            elif tag == q("office", "annotation") or tag == q("office", "annotation-end"):
                self.lost.add("comments")
                self.foreign = True
            elif tag == q("text", "note"):
                self.lost.add("footnotes")
                self.foreign = True
            elif tag in (q("text", "bookmark"), q("text", "bookmark-start"), q("text", "bookmark-end"),
                         q("text", "soft-page-break"), q("text", "change-start"), q("text", "change-end")):
                pass
            elif tag.endswith("}frame"):
                self.lost.add("pictures and shapes")
                self.foreign = True
            else:   # a field (date, page number...): what it shows is its text
                self.foreign = True
                if tag.startswith("{%s}" % NS["text"]):
                    self.lost.add("fields")
                self._runs(c, flags, href, runs)
            if c.tail:
                runs.append((c.tail, flags, href))


# --- Reading OOXML (.docx) ---------------------------------------------------------------------

def read_docx(data):
    r = Reading()
    r.kind = "docx"
    r.links = False
    z = open_zip(data)
    names = set(z.namelist())
    if "word/document.xml" not in names:
        raise Refused("it is not a Word document")
    if any(n.lower().endswith("vbaproject.bin") for n in names):
        r.macros = True
    if any(n.startswith("word/media/") for n in names):
        r.lost.add("pictures")
    if "word/comments.xml" in names:
        r.lost.add("comments")
    if "word/footnotes.xml" in names or "word/endnotes.xml" in names:
        r.lost.add("footnotes")
    r.lost.add("styles")
    rels = {}
    data_rels = member(z, "word/_rels/document.xml.rels", 4 << 20)
    if data_rels:
        for rel in parse_xml(data_rels):
            rels[rel.get("Id")] = rel.get("Target") if rel.get("TargetMode") == "External" else None
    styles = DocxStyles(member(z, "word/styles.xml", 8 << 20), member(z, "word/numbering.xml", 8 << 20))
    core = member(z, "docProps/core.xml", 1 << 20)
    if core:
        t = parse_xml(core).find("{http://purl.org/dc/elements/1.1/}title")
        r.title = clean(t.text or "").strip() if t is not None else ""
    root = parse_xml(member(z, "word/document.xml"))
    body = root.find(f"{{{W}}}body")
    reader = DocxText(styles, rels)
    if body is not None:
        reader.children(body, r.blocks)
    r.hidden = reader.hidden
    r.lost |= reader.lost
    return r


def _on(el):
    """A w:b, w:i...: on unless its value says off."""
    return el is not None and (el.get(f"{{{W}}}val") or "true").lower() not in ("0", "false", "off", "none")


class DocxStyles:
    def __init__(self, styles, numbering):
        self.head, self.hidden, self.flags, self.parent = {}, set(), {}, {}
        if styles:
            for st in parse_xml(styles).iter(f"{{{W}}}style"):
                sid = st.get(f"{{{W}}}styleId") or ""
                name_el = st.find(f"{{{W}}}name")
                name = (name_el.get(f"{{{W}}}val") if name_el is not None else sid).lower()
                m = re.fullmatch(r"heading\s*([1-9])", name) or re.fullmatch(r"heading([1-9])", sid.lower())
                if m:
                    self.head[sid] = min(int(m.group(1)), 3)
                elif name == "title":
                    self.head[sid] = 1
                based = st.find(f"{{{W}}}basedOn")
                if based is not None:
                    self.parent[sid] = based.get(f"{{{W}}}val")
                rpr = st.find(f"{{{W}}}rPr")
                if rpr is not None:
                    self.flags[sid] = run_flags(rpr)
                    if run_hidden(rpr):
                        self.hidden.add(sid)
        self.num_kind = {}
        if numbering:
            root = parse_xml(numbering)
            abstract = {}
            for a in root.iter(f"{{{W}}}abstractNum"):
                lv = {}
                for l in a.iter(f"{{{W}}}lvl"):
                    fmt = l.find(f"{{{W}}}numFmt")
                    lv[l.get(f"{{{W}}}ilvl")] = "bullet" if fmt is None or fmt.get(f"{{{W}}}val") == "bullet" else "number"
                abstract[a.get(f"{{{W}}}abstractNumId")] = lv
            for n in root.iter(f"{{{W}}}num"):
                a = n.find(f"{{{W}}}abstractNumId")
                if a is not None:
                    self.num_kind[n.get(f"{{{W}}}numId")] = abstract.get(a.get(f"{{{W}}}val"), {})

    def is_hidden(self, sid, depth=0):
        return bool(sid) and depth < 8 and (sid in self.hidden or self.is_hidden(self.parent.get(sid), depth + 1))


def run_flags(rpr):
    f = ""
    if _on(rpr.find(f"{{{W}}}b")):
        f += "b"
    if _on(rpr.find(f"{{{W}}}i")):
        f += "i"
    if _on(rpr.find(f"{{{W}}}u")):
        f += "u"
    return f


def run_hidden(rpr):
    if _on(rpr.find(f"{{{W}}}vanish")) or _on(rpr.find(f"{{{W}}}specVanish")) or _on(rpr.find(f"{{{W}}}webHidden")):
        return True
    color = rpr.find(f"{{{W}}}color")
    if color is not None and (color.get(f"{{{W}}}val") or "").upper() in ("FFFFFF", "FFF"):
        return True
    sz = rpr.find(f"{{{W}}}sz")
    try:
        if sz is not None and int(sz.get(f"{{{W}}}val") or 24) < 4:   # half-points: under 2 pt
            return True
    except ValueError:
        pass
    return False


class DocxText:
    def __init__(self, styles, rels):
        self.styles, self.rels = styles, rels
        self.hidden, self.lost = 0, set()

    def children(self, el, out):
        for c in el:
            if len(out) >= MAX_BLOCKS:
                return
            tag = c.tag
            if tag == f"{{{W}}}p":
                self.para(c, out)
            elif tag == f"{{{W}}}tbl":
                rows = []
                for tr in c.iter(f"{{{W}}}tr"):
                    cells = []
                    for tc in tr.findall(f"{{{W}}}tc"):
                        sub = []
                        self.children(tc, sub)
                        cells.append(" ".join(b.get("text", "").replace("\n", " ") for b in sub if "text" in b))
                    rows.append(cells[:60])
                width = max((len(r) for r in rows), default=0)
                out.append({"t": "table", "header": False, "rows": [r + [""] * (width - len(r)) for r in rows][:500]})
            elif tag == f"{{{W}}}sdt":
                content = c.find(f"{{{W}}}sdtContent")
                if content is not None:
                    self.children(content, out)
            elif tag in (f"{{{W}}}ins", f"{{{W}}}customXml", f"{{{W}}}smartTag"):
                self.children(c, out)
            elif tag == f"{{{W}}}del":
                self.lost.add("tracked changes")

    def para(self, p, out):
        ppr = p.find(f"{{{W}}}pPr")
        sid, num, ilvl = "", None, 0
        pflags = ""
        if ppr is not None:
            ps = ppr.find(f"{{{W}}}pStyle")
            sid = ps.get(f"{{{W}}}val") if ps is not None else ""
            np_ = ppr.find(f"{{{W}}}numPr")
            if np_ is not None:
                n = np_.find(f"{{{W}}}numId")
                lv = np_.find(f"{{{W}}}ilvl")
                num = n.get(f"{{{W}}}val") if n is not None else None
                ilvl = int(lv.get(f"{{{W}}}val") or 0) if lv is not None else 0
                if num == "0":
                    num = None
            if ppr.find(f"{{{W}}}pageBreakBefore") is not None and _on(ppr.find(f"{{{W}}}pageBreakBefore")):
                out.append({"t": "break"})
            prpr = ppr.find(f"{{{W}}}rPr")
            if prpr is not None and run_hidden(prpr):
                self.hidden += 1
                return
        if self.styles.is_hidden(sid):
            self.hidden += 1
            return
        pflags = self.styles.flags.get(sid, "")
        runs, breaks = [], []
        self.runs(p, pflags, None, runs, breaks)
        text = clean(md_of(runs, links=False))
        if breaks and not text.strip():
            out.append({"t": "break"})
            return
        if not text.strip():
            return
        if sid in self.styles.head:
            out.append({"t": "h", "level": self.styles.head[sid], "text": text.replace("\n", " ")})
        elif num is not None:
            kind = self.styles.num_kind.get(num, {}).get(str(ilvl), "bullet")
            out.append({"t": "li", "list": kind, "level": min(ilvl, 1), "text": text.replace("\n", " ")})
        else:
            out.append({"t": "p", "text": text})
        if breaks:
            out.append({"t": "break"})

    def runs(self, el, pflags, href, runs, breaks, field=None):
        field = field if field is not None else [False]
        for c in el:
            tag = c.tag
            if tag == f"{{{W}}}r":
                rpr = c.find(f"{{{W}}}rPr")
                flags = pflags
                if rpr is not None:
                    rs = rpr.find(f"{{{W}}}rStyle")
                    rsid = rs.get(f"{{{W}}}val") if rs is not None else ""
                    if run_hidden(rpr) or self.styles.is_hidden(rsid):
                        self.hidden += 1
                        continue
                    flags = "".join(sorted(set(pflags + self.styles.flags.get(rsid, "") + run_flags(rpr))))
                for x in c:
                    if x.tag == f"{{{W}}}fldChar":
                        kind = x.get(f"{{{W}}}fldCharType")
                        field[0] = kind == "begin" or (field[0] and kind != "separate" and kind != "end")
                        if kind == "begin":
                            self.lost.add("fields")
                    elif x.tag == f"{{{W}}}instrText":
                        continue   # a field's code is never text
                    elif field[0]:
                        continue
                    elif x.tag == f"{{{W}}}t":
                        runs.append((x.text or "", flags, href))
                    elif x.tag == f"{{{W}}}tab":
                        runs.append(("\t", flags, href))
                    elif x.tag in (f"{{{W}}}br", f"{{{W}}}cr"):
                        if x.get(f"{{{W}}}type") == "page":
                            breaks.append(True)
                        else:
                            runs.append(("\n", flags, href))
                    elif x.tag in (f"{{{W}}}drawing", f"{{{W}}}pict", f"{{{W}}}object"):
                        self.lost.add("pictures")
            elif tag == f"{{{W}}}hyperlink":
                rid = c.get(f"{{{R}}}id")
                self.runs(c, pflags, self.rels.get(rid) if rid else href, runs, breaks, field)
            elif tag in (f"{{{W}}}ins", f"{{{W}}}smartTag", f"{{{W}}}customXml", f"{{{W}}}fldSimple"):
                if tag == f"{{{W}}}fldSimple":
                    self.lost.add("fields")
                self.runs(c, pflags, href, runs, breaks, field)
            elif tag == f"{{{W}}}sdt":
                content = c.find(f"{{{W}}}sdtContent")
                if content is not None:
                    self.runs(content, pflags, href, runs, breaks, field)
            elif tag == f"{{{W}}}del":
                self.lost.add("tracked changes")
            elif tag in (f"{{{W}}}commentRangeStart", f"{{{W}}}commentReference"):
                self.lost.add("comments")


# --- Plain text ---------------------------------------------------------------------------------

def read_plain(text, kind="txt"):
    r = Reading()
    r.kind, r.links = kind, False
    paras = re.split(r"\n\s*\n", clean(text).replace("\r\n", "\n").replace("\f", "\n\n"))
    r.blocks = [{"t": "p", "text": p.strip("\n")} for p in paras if p.strip()][:MAX_BLOCKS]
    return r


def zip_parts(data):
    """The names inside a zip, or None: what kind of file an export made (the checks)."""
    try:
        return zipfile.ZipFile(io.BytesIO(data)).namelist()
    except (zipfile.BadZipFile, ValueError):
        return None
