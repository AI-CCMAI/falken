"""Photo editing for Photos: what the user asks in words ("the left half", "more light", "for WhatsApp") made
into steps, and the steps made into a picture.

An edit never touches the photo itself. Its steps are kept (photos_app.py keeps them, one list per photo) and the
edited copy is made again from the original each time, all the steps in order: so undo is only "one step fewer",
and a JPEG is compressed once however many edits it had.

The pixels are Pillow's (BR2_PACKAGE_PYTHON_PILLOW in OSYR's image): decoding a JPEG in pure Python is far too slow
for a photo of a phone. Without Pillow, `available()` is False and the application says so instead of editing;
everything else of Photos works without it.

What a photo says about itself is kept in the copy: its Exif block (the date it was taken, the camera and the GPS
position too, unless the user asks to remove the location). Its orientation is applied to the pixels and the tag set
to 1 ("as stored"), so that every viewer shows the copy the right way up. The Exif thumbnail and the maker's notes
are not copied: they would keep a small picture of what an edit cropped or blurred.
"""
import io
import math
import re
import unicodedata

try:
    from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps
    Image.MAX_IMAGE_PIXELS = None  # (the size is checked here, with a sentence, before decoding)
    Image.init()  # every reader registered, so that the formats a photo may be read as can be named (MPO, WebP...)
except ImportError:  # pragma: no cover - the image without Pillow
    Image = None

MAX_PIXELS = 64_000_000      # a photo bigger than this (in pixels) is not edited
MAX_TEXT = 200               # characters of a caption
MIN_SIDE = 8                 # pixels: a crop or a size smaller than this is refused
JPEG_QUALITY = 92            # the copy is made from the original each time: one compression only
WEBP_QUALITY = 88
FONTS = ["/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
         "/usr/share/fonts/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"]
FORMATS = {"jpeg": "JPEG", "png": "PNG", "webp": "WEBP"}
EXT = {"jpeg": ".jpg", "png": ".png", "webp": ".webp"}
TAG_ORIENTATION, TAG_EXIF, TAG_GPS, TAG_MAKERNOTE = 0x0112, 0x8769, 0x8825, 0x927C
# Ready-made sizes for sending: (longest side in pixels, most kilobytes)
PRESETS = {"mail": (1600, 500), "whatsapp": (1600, 300), "web": (1280, 300), "small": (1024, None)}


class EditError(ValueError):
    """An edit that cannot be done as asked: a code and a sentence for the agent."""

    def __init__(self, code, text):
        super().__init__(text)
        self.code = code


def available():
    return Image is not None


def version():
    if Image is None:
        return None
    import PIL
    return getattr(PIL, "__version__", "?")


def fold(text):
    return "".join(c for c in unicodedata.normalize("NFKD", str(text or "").casefold())
                   if not unicodedata.combining(c))


def words(text):
    return re.findall(r"[a-z]+|\d+(?:[.,]\d+)?", fold(text))


def has(ws, *stems):
    """Whether one of the words starts with one of these stems."""
    return any(w.startswith(s) for w in ws for s in stems)


# --- Words into steps ------------------------------------------------------------------------------
# English and Spanish first (the bench's two languages), with the commonest French and German words.

LEFT = ("left", "izquierd", "gauche", "link")
RIGHT = ("right", "derech", "droit", "recht")
TOP = ("top", "upper", "arriba", "superior", "haut", "oben", "cielo", "sky")
BOTTOM = ("bottom", "lower", "abajo", "inferior", "bas", "unten", "suelo", "ground")
CENTRE = ("cent", "middle", "medio", "milieu", "mitte")
HALF = ("half", "mitad", "moitie", "halft", "halbe")
THIRD = ("third", "tercio", "tiers", "drittel")
QUARTER = ("quarter", "cuarto", "corner", "esquina", "quart", "coin", "viertel", "ecke", "quadrant", "cuadrante")
EDGES = ("edge", "border", "borde", "bord", "rand", "margin", "margen", "tight", "closer", "zoom", "acerc",
         "ajust", "trim", "recort", "cerrad", "apretad", "cerca",
         "except", "excepto", "salvo")
# Every side at once ("a bit off each side", "ambos lados"): the edges trimmed
EACH = ("each", "both", "every", "cada", "ambos", "ambas", "todos los lados")
FACE = ("face", "cara", "rostro", "visage", "gesicht", "person", "persona", "head", "cabeza", "eye", "ojo")
ALL = ("all", "whole", "entire", "everything", "toda", "todo", "entera", "entero", "tout", "ganz")
SQUARE = ("square", "cuadrad", "carre", "quadrat", "instagram")
WIDE = ("wide", "panoram", "landscape", "apaisad", "horizontal")
REMOVE = ("remov", "quit", "without", "sin", "elimin", "drop", "off", "rid", "fuera", "borra", "sans", "ohne",
          "enleve", "weg")
TALL = ("tall", "portrait", "vertical", "retrato", "story", "stories", "historia")


# Words that say how a part is asked for without naming a place or a thing in it ("keep only the left part
# of the photo"): with the place words above, every other word of a part names something in the picture
# (run of 8 Dec 2026: "the infrastructure diagram, without the window's borders" was read as "a bit
# tighter", and "the centre, where the diagram is, so that all its elements show" as the whole photo)
FILLER = {"the", "a", "an", "of", "to", "it", "in", "on", "at", "and", "or", "for", "from", "with", "by", "so", "its",
          "this", "that", "one", "two", "three", "part", "parts", "side", "sides", "area", "zone", "region",
          "keep", "only", "just", "leave", "crop", "cut", "make", "photo", "picture", "pic", "image", "shape",
          "format", "version", "percent", "per", "cent", "more", "less", "please",
          "de", "del", "la", "el", "los", "las", "lo", "le", "les", "un", "una", "uno", "y", "o", "en", "con", "para",
          "por", "que", "al", "su", "sus", "esta", "este", "eso", "parte", "partes", "lado", "lados", "zona",
          "solo", "sola", "deja", "dejala", "dejar", "dejando", "quede", "quedar", "mantener", "manten", "foto",
          "imagen", "forma", "formato", "version", "ciento", "menos", "favor", "corta", "cortar", "haz", "hazla",
          "pon", "ponla", "du", "des", "et", "und", "der", "die", "das", "profile", "perfil", "whatsapp", "post",
          "dos", "tres", "out", "away", "but", "pero", "hand", "strip", "band", "franja", "banda", "tira",
          "first", "second", "last", "primer", "primero", "primera", "segundo", "segunda", "ultimo", "ultima",
          "each", "both", "every", "cada", "ambos", "ambas"}
# Words before a noun: one unknown word after one of them ("the tower", "la torre") names a thing
DETERMINERS = {"the", "a", "an", "her", "his", "my", "our", "their", "your", "la", "el", "los", "las", "un", "una",
               "su", "sus", "mi", "mis", "tu", "tus", "le", "les", "der", "die", "das"}


def unknown_words(ws):
    """The words of a part that are neither a place, a shape, a size nor a filler word: they name a thing."""
    return [w for w in ws if w.isalpha() and len(w) > 2 and w not in FILLER
            and not any(w.startswith(s) for s in KNOWN_STEMS)]


def region(text, ratios=True):
    """What part of a photo the words name: {"box": [left, top, right, bottom]} as fractions of its width and
    height, or (ratios) {"ratio": [w, h], "at": [x, y]}: the biggest part of that shape, at that side. EditError
    when the words name nothing this can find: a face (there is no face finder here) or any other thing in the
    picture (a diagram, a window, a tree: what a photo shows is not seen here), which would otherwise be read
    from its place words alone and crop the wrong part with no word said."""
    ws = words(text)
    if has(ws, *FACE):
        return place_of(text, ratios)  # (its own answer: there is no face finder)
    things = unknown_words(ws)
    # A thing is named when two or more words are unknown, or one comes right after "the", "la", "her"...
    # (one unknown word alone, "the right-hand side", is more likely a place said otherwise: if the place
    # cannot be read, the answer is that it could not be read, not that it names a thing)
    named = len(things) >= 2 or any(w in things and i and ws[i - 1] in DETERMINERS for i, w in enumerate(ws))
    if named:
        raise EditError("NOT_POSSIBLE", f"'{' '.join(things[:4])}' name{'s' if len(things) == 1 else ''} something "
                                        "in the picture, and what a photo shows is not seen here: a part is found "
                                        "only by its place. Nothing was changed. Ask the user where it is in the "
                                        "photo (the right half, the top right corner, the top third, the right "
                                        "60%), then give that place alone.")
    return place_of(text, ratios)


def place_of(text, ratios=True):
    t = fold(text)
    ws = words(t)
    if not ws:
        raise EditError("BAD_ARGS", "Say which part: the left half, the top, the centre, square, 16:9.")
    if has(ws, *FACE):
        raise EditError("NOT_POSSIBLE", "Faces, eyes and people are not recognised here, so a part cannot be found "
                                        "around them. Offer a part by its place (the left half, the centre, the top "
                                        "right corner) or a shape (square, 4:3).")
    x = 0.5 if not (has(ws, *LEFT) or has(ws, *RIGHT)) else (0.0 if has(ws, *LEFT) else 1.0)
    y = 0.5 if not (has(ws, *TOP) or has(ws, *BOTTOM)) else (0.0 if has(ws, *TOP) else 1.0)
    m = re.search(r"(\d+(?:[.,]\d+)?)\s*(?::|x|/|by|por)\s*(\d+(?:[.,]\d+)?)", t)
    if ratios and m:
        a, b = (float(g.replace(",", ".")) for g in m.groups())
        if not (a > 0 and b > 0 and 0.1 <= a / b <= 10):
            raise EditError("BAD_ARGS", f"{m.group(0)} is not a shape a photo can have.")
        return {"ratio": [a, b], "at": [x, y]}
    if ratios and has(ws, *SQUARE):
        return {"ratio": [1, 1], "at": [x, y]}
    if ratios and has(ws, *WIDE) and not (has(ws, *HALF) or has(ws, *THIRD)):
        return {"ratio": [16, 9], "at": [x, y]}
    if ratios and has(ws, *TALL) and not (has(ws, *HALF) or has(ws, *THIRD)):
        return {"ratio": [9, 16], "at": [x, y]}
    if has(ws, *EACH) and not (has(ws, *LEFT) or has(ws, *RIGHT) or has(ws, *TOP) or has(ws, *BOTTOM)):
        return {"box": [0.1, 0.1, 0.9, 0.9]}  # (a bit off each side)
    if has(ws, *ALL) and not (has(ws, *HALF) or has(ws, *THIRD) or has(ws, *QUARTER) or has(ws, *EDGES)):
        return {"box": [0.0, 0.0, 1.0, 1.0]}
    pct = re.search(r"(\d+(?:[.,]\d+)?)\s*(?:%|percent|por ciento|pour cent|prozent)", t)
    sides = [s for s in (LEFT, RIGHT, TOP, BOTTOM) if has(ws, *s)]
    if pct and not sides:  # "the middle 60%": that much of each side, centred
        f = float(pct.group(1).replace(",", ".")) / 100
        if not 0.05 <= f <= 1:
            raise EditError("BAD_ARGS", "Give a part between 5% and 100% of the photo.")
        m_ = (1 - f) / 2
        return {"box": [m_, m_, 1 - m_, 1 - m_]}
    frac = 1 / 3 if has(ws, *THIRD) else 0.5
    if pct and sides:
        frac = max(0.05, min(1.0, float(pct.group(1).replace(",", ".")) / 100))
    if has(ws, "two", "dos", "deux", "zwei") and has(ws, *THIRD):
        frac = 2 / 3
    horizontal = [s for s in sides if s in (LEFT, RIGHT)]
    vertical = [s for s in sides if s in (TOP, BOTTOM)]
    if sides and has(ws, *REMOVE) and not (horizontal and vertical):
        # "take off the bottom", "without the left third": the rest is kept (a strip of a quarter if no size said)
        if not (pct or has(ws, *HALF) or has(ws, *THIRD)):
            frac = 0.25
        side = sides[0]
        return {"box": {LEFT: [frac, 0.0, 1.0, 1.0], RIGHT: [0.0, 0.0, 1 - frac, 1.0],
                        TOP: [0.0, frac, 1.0, 1.0], BOTTOM: [0.0, 0.0, 1.0, 1 - frac]}[side]}
    if sides:
        l, t_, r, b = 0.0, 0.0, 1.0, 1.0
        if has(ws, *QUARTER) and not (horizontal and vertical):
            raise EditError("BAD_ARGS", "Say which corner: top left, top right, bottom left or bottom right.")
        if horizontal:
            l, r = (0.0, frac) if horizontal[0] is LEFT else (1 - frac, 1.0)
        if vertical:
            t_, b = (0.0, frac) if vertical[0] is TOP else (1 - frac, 1.0)
        return {"box": [l, t_, r, b]}
    if has(ws, *CENTRE):
        return {"box": [0.25, 0.25, 0.75, 0.75]}
    if has(ws, *EDGES):
        return {"box": [0.1, 0.1, 0.9, 0.9]}
    raise EditError("BAD_ARGS", "That part could not be read. Say it as the left half, the right third, the top, "
                                "the centre, the top left corner, a bit tighter, square or 16:9.")


UP = ("more", "mas", "plus", "mehr", "increas", "raise", "sube", "subir", "aument", "boost", "up", "higher",
      "extra", "brighter", "lighter", "aclar", "clar", "luz", "luminos", "bright", "light", "vivid", "viv",
      "intens", "satur", "color", "colour", "hell", "lumin", "sharper", "stronger", "fuerte", "punch")
DOWN = ("less", "menos", "moins", "weniger", "reduc", "decreas", "lower", "baj", "down", "minus", "quit", "dark",
        "oscur", "sombr", "dim", "apag", "soft", "suav", "flat", "muted", "palid", "pale", "dunkel", "fonce",
        "sombre", "lav", "desatur", "weaker", "flojo")
NOT = ("not", "no", "ni", "nicht", "pas")
LITTLE = ("bit", "little", "slight", "touch", "poco", "poquito", "algo", "ligera", "leve", "peu", "etwas",
          "tiny", "tad")
LOT = ("much", "lot", "very", "really", "mucho", "mucha", "bastante", "muy", "beaucoup", "tres", "viel", "sehr",
       "way", "lots", "far", "super", "huge", "strong")
KNOWN_STEMS = (LEFT + RIGHT + TOP + BOTTOM + CENTRE + HALF + THIRD + QUARTER + EDGES + FACE + ALL + SQUARE + WIDE
               + REMOVE + TALL + LITTLE + LOT + UP + DOWN + EACH)


def amount(text):
    """A change of light, contrast or colour said in words or a percent: the factor to multiply by (1.2 is 20%
    more). 'less dark' is more light; 'a bit' is 10%, nothing said 20%, 'much' 40%."""
    t = fold(text)
    ws = words(t)
    m = re.search(r"([+-])?\s*(\d+(?:[.,]\d+)?)\s*(%|percent|por ciento|pour cent|prozent)?", t)
    sign = 1
    flips = 0
    # A word of the other way ("less", "dark") flips it; two of them ("less dark") flip it back
    for w in ws:
        if any(w.startswith(s) for s in DOWN) and not w.startswith(("light",)):
            flips += 1
        if w in NOT:
            flips += 1
    if not any(any(w.startswith(s) for s in UP + DOWN) for w in ws) and not m:
        raise EditError("BAD_ARGS", f"'{text}': say more or less (a bit more light, much less colour) or a "
                                    "percent (+20%, -10%).")
    sign = -1 if flips % 2 else 1
    if m:
        n = float(m.group(2).replace(",", "."))
        if m.group(1) == "-":
            sign = -1
        elif m.group(1) == "+":
            sign = 1
        if not m.group(3) and n <= 3 and "." in m.group(2):   # 1.2: a factor already
            return max(0.1, min(3.0, n))
        f = 1 + sign * n / 100
    else:
        step = 0.1 if has(ws, *LITTLE) else 0.4 if has(ws, *LOT) else 0.2
        f = 1 + sign * step
    return max(0.1, min(3.0, round(f, 3)))


RIGHT_TURN = ("right", "clockwise", "derech", "horario", "droit", "rechts", "uhrzeigersinn")
LEFT_TURN = ("left", "anticlockwise", "counterclockwise", "counter", "izquierd", "antihorario", "gauche", "links")
UPSIDE = ("upside", "boca", "half", "media", "180", "around", "vuelta", "envers", "kopf")


def turn(text):
    """A rotation said in words or degrees: ('rotate', 90|180|270 clockwise) or ('straighten', degrees) for a
    small angle (a tilted horizon)."""
    t = fold(text)
    ws = words(t)
    m = re.search(r"([+-])?\s*(\d+(?:[.,]\d+)?)", t)
    if m:
        deg = float(m.group(2).replace(",", "."))
        if m.group(1) == "-" or (has(ws, *LEFT_TURN) and not has(ws, "clockwise") or has(ws, "anticlockwise",
                                                                                           "counterclockwise")):
            deg = -deg
        if abs(deg) <= 20 and abs(deg) % 90:
            return "straighten", deg
        if deg % 90:
            raise EditError("BAD_ARGS", "Turn it by a quarter (90), a half (180), or straighten it by a few "
                                        "degrees (up to 20).")
        return "rotate", int(deg) % 360
    if has(ws, *UPSIDE):
        return "rotate", 180
    if has(ws, *LEFT_TURN) and not has(ws, "clockwise"):
        return "rotate", 270
    if has(ws, *RIGHT_TURN) or has(ws, "quarter", "cuarto", "turn", "gira", "rota", "vertical", "horizontal"):
        return "rotate", 90
    raise EditError("BAD_ARGS", "Say which way: right (clockwise), left, upside down, or degrees (90, 180, 3).")


def size_wanted(text):
    """(longest side in pixels or None, most kilobytes or None, a factor or None) of 'for mail', 'for WhatsApp',
    '1600', '500 KB', '2 MB', 'half'."""
    t = fold(text)
    ws = words(t)
    side = kb = factor = None
    for name, (s, k) in PRESETS.items():
        if name in ws or (name == "mail" and has(ws, "correo", "email", "gmail")) or \
                (name == "whatsapp" and has(ws, "whats", "wasap", "guasap", "telegram", "signal", "message",
                                            "mensaje", "chat")) or \
                (name == "small" and has(ws, "small", "pequen", "smaller", "chic", "reduc", "shrink", "less",
                                         "menos", "lighter", "ligera", "liger")):
            side, kb = s, k
            break
    for n, unit in re.findall(r"(\d+(?:[.,]\d+)?)\s*(kb|k|kilo|mb|mega|m|px|pixel|pixeles|pixels|%|percent)?(?![a-z])",
                              t):
        v = float(n.replace(",", "."))
        if unit in ("kb", "k", "kilo"):
            kb = int(v)
        elif unit in ("mb", "mega", "m"):
            kb = int(v * 1024)
        elif unit in ("%", "percent"):
            factor = v / 100
        elif v >= MIN_SIDE:
            side = int(v)
    if has(ws, *HALF):
        factor = 0.5
    if has(ws, *QUARTER):
        factor = 0.25
    if side is None and kb is None and factor is None:
        raise EditError("BAD_ARGS", f"'{text}': give the size as for mail, for WhatsApp, the longest side in "
                                    "pixels (1600), at most so many KB (500 KB) or half.")
    if kb is not None and kb < 10:
        raise EditError("BAD_ARGS", "A photo cannot be made smaller than 10 KB.")
    if factor is not None and not 0.02 <= factor <= 1:
        raise EditError("BAD_ARGS", "Only smaller: half, a quarter, or a percent under 100.")
    return side, kb, factor


def described(step):
    """A step in a few words, for the answer and the window."""
    op = step["op"]
    if op == "rotate":
        return {90: "turned right", 180: "turned upside down", 270: "turned left"}[step["deg"]]
    if op == "straighten":
        return f"straightened {step['deg']:+g}°"
    if op == "flip":
        return "mirrored" if step["dir"] == "h" else "flipped upside down"
    if op in ("crop", "blur"):
        if "ratio" in step:
            a, b = step["ratio"]
            return f"cropped to {'a square' if a == b else f'{a:g}:{b:g}'}"
        l, t, r, b = step["box"]
        what = "cropped to" if op == "crop" else "blurred"
        return f"{what} {round((r - l) * 100)}% x {round((b - t) * 100)}% from {round(l * 100)}%, {round(t * 100)}%"
    if op in ("light", "contrast", "saturation"):
        pct = round((step["f"] - 1) * 100)
        return f"{op} {pct:+d}%"
    if op == "auto":
        return "auto-improved"
    if op == "look":
        return {"bw": "black and white", "sepia": "sepia"}[step["as"]]
    if op == "text":
        # its colour and place said, so that the answer tells what the copy really shows (run of 8 Dec 2026:
        # "the text always comes out black", of a white one)
        colour = step.get("color", "white")
        colour = "white with a dark outline" if colour == "white" else colour
        return f"text added ({len(step['text'])} characters, {colour}, {place_said(step.get('at'))})"
    return op


# --- Steps into a picture -------------------------------------------------------------------------

def open_picture(data):
    """(the picture upright, its Exif, its ICC profile, its format, a place outside its GPS?) from a photo's bytes. EditError if it
    cannot be read or is too big."""
    if Image is None:
        raise EditError("NO_ENGINE", "Editing needs Pillow, which this system does not have.")
    try:
        img = Image.open(io.BytesIO(data), formats=["JPEG", "PNG", "WEBP", "GIF", "BMP", "TIFF"])  # (an MPO is read by the JPEG reader)
        w, h = img.size
        if w * h > MAX_PIXELS:
            raise EditError("TOO_BIG", f"The photo is {w}x{h}: more than {MAX_PIXELS // 1_000_000} million pixels "
                                       "are not edited here.")
        fmt = (img.format or "").upper()
        exif = img.getexif()
        icc = img.info.get("icc_profile")
        elsewhere = location_elsewhere(exif, img.info)
        img.load()
    except EditError:
        raise
    except Exception as e:  # noqa: BLE001 (Pillow raises many kinds for a file that is not a picture)
        raise EditError("CANNOT_READ", f"The photo could not be read as a picture ({type(e).__name__}).") from None
    img = ImageOps.exif_transpose(img) or img
    if img.mode not in ("RGB", "L"):
        if img.mode in ("RGBA", "LA", "P", "PA") and ("transparency" in img.info or "A" in img.mode):
            rgba = img.convert("RGBA")
            flat = Image.new("RGB", rgba.size, (255, 255, 255))
            flat.paste(rgba, mask=rgba.getchannel("A"))
            img = flat
        else:
            img = img.convert("RGB")
    return img, exif, icc, fmt, elsewhere


def straight_box(w, h, deg):
    """The biggest upright rectangle inside a w x h picture turned by deg: (width, height)."""
    a = math.radians(abs(deg))
    if a == 0:
        return w, h
    long_, short = (w, h) if w >= h else (h, w)
    s, c = math.sin(a), math.cos(a)
    if short <= 2 * s * c * long_ or abs(s - c) < 1e-10:
        x = 0.5 * short
        wr, hr = (x / s, x / c) if w >= h else (x / c, x / s)
    else:
        c2 = c * c - s * s
        wr, hr = (w * c - h * s) / c2, (h * c - w * s) / c2
    return int(wr), int(hr)


def pixels_of(box, w, h):
    l, t, r, b = box
    px = (int(round(l * w)), int(round(t * h)), int(round(r * w)), int(round(b * h)))
    if px[2] - px[0] < MIN_SIDE or px[3] - px[1] < MIN_SIDE:
        raise EditError("TOO_SMALL", "That part of the photo is too small to keep.")
    return px


def ratio_box(ratio, at, w, h):
    a, b = ratio
    if w / h > a / b:
        cw, ch = int(round(h * a / b)), h
    else:
        cw, ch = w, int(round(w * b / a))
    x = int(round((w - cw) * at[0]))
    y = int(round((h - ch) * at[1]))
    return x, y, x + cw, y + ch


def font(size):
    for path in FONTS:
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size)
    except TypeError:  # pragma: no cover - an old Pillow
        return ImageFont.load_default()


def lines_of(draw, text, f, width):
    out, line = [], ""
    for word in text.split():
        trial = f"{line} {word}".strip()
        if draw.textlength(trial, font=f) <= width or not line:
            line = trial
        else:
            out.append(line)
            line = word
    if line:
        out.append(line)
    return out


def place_said(where):
    """Where a caption goes, in words (as caption() reads them)."""
    ws = words(where or "")
    v = "top" if has(ws, *TOP) else "centre" if (has(ws, *CENTRE) and not has(ws, *BOTTOM)) else "bottom"
    h = " left" if has(ws, *LEFT) else " right" if has(ws, *RIGHT) else ""
    return f"at the {v}{h}" if (h or v != "centre") else "in the centre"


# The colours a caption can have: (fill, outline). A light colour gets a dark outline, a dark one a light one,
# so that it reads on any photo.
COLOURS = {"white": ((255, 255, 255), (0, 0, 0)), "black": ((0, 0, 0), (255, 255, 255)),
           "red": ((220, 20, 20), (255, 255, 255)), "yellow": ((255, 220, 0), (0, 0, 0)),
           "blue": ((20, 60, 220), (255, 255, 255)), "green": ((20, 160, 40), (255, 255, 255))}
COLOUR_WORDS = {"white": ("white", "blanc", "weiss"), "black": ("black", "negr", "noir", "schwarz"),
                "red": ("red", "roj", "roug", "rot"), "yellow": ("yellow", "amarill", "jaune", "gelb"),
                "blue": ("blue", "azul", "bleu", "blau"), "green": ("green", "verde", "vert", "grun")}


def colour_of(text):
    """The caption colour these words name (red, rojo, rouge), or None."""
    w = fold(text).strip()
    return next((c for c, stems in COLOUR_WORDS.items() if any(w.startswith(s) for s in stems)), None)


def caption(img, text, where, colour="white"):
    """Text written on the picture: white with a dark outline (or the colour said), at the bottom (or where said),
    wrapped. A coloured text on a black and white photo makes the copy a colour picture again."""
    w, h = img.size
    ws = words(where or "")
    draw = ImageDraw.Draw(img)
    size = max(12, int(min(w, h) / 12))
    while True:
        f = font(size)
        lines = lines_of(draw, text, f, w * 0.9)
        if len(lines) <= 3 or size <= 12:
            break
        size = int(size * 0.85)
    gap = int(size * 0.25)
    heights = [draw.textbbox((0, 0), ln, font=f)[3] for ln in lines]
    block = sum(heights) + gap * (len(lines) - 1)
    margin = int(size * 0.6)
    y = margin if has(ws, *TOP) else (h - block) // 2 if (has(ws, *CENTRE) and not has(ws, *BOTTOM)) \
        else h - block - margin
    fill, edge = COLOURS.get(colour, COLOURS["white"])
    if img.mode == "L" and colour not in ("white", "black"):
        img = img.convert("RGB")
        draw = ImageDraw.Draw(img)
    if img.mode == "L":
        fill, edge = fill[0], edge[0]
    stroke = max(1, size // 12)
    for ln, lh in zip(lines, heights):
        lw = draw.textlength(ln, font=f)
        x = margin if has(ws, *LEFT) else w - lw - margin if has(ws, *RIGHT) else (w - lw) / 2
        draw.text((x, y), ln, font=f, fill=fill, stroke_width=stroke, stroke_fill=edge)
        y += lh + gap
    return img


def apply(img, step):
    op = step["op"]
    w, h = img.size
    if op == "rotate":
        return img.transpose({90: Image.Transpose.ROTATE_270, 180: Image.Transpose.ROTATE_180,
                              270: Image.Transpose.ROTATE_90}[step["deg"]])
    if op == "straighten":
        turned = img.rotate(-step["deg"], resample=Image.Resampling.BICUBIC, expand=False)
        cw, ch = straight_box(w, h, step["deg"])
        x, y = (w - cw) // 2, (h - ch) // 2
        return turned.crop((x, y, x + cw, y + ch))
    if op == "flip":
        return img.transpose(Image.Transpose.FLIP_LEFT_RIGHT if step["dir"] == "h" else Image.Transpose.FLIP_TOP_BOTTOM)
    if op == "crop":
        box = ratio_box(step["ratio"], step["at"], w, h) if "ratio" in step else pixels_of(step["box"], w, h)
        return img.crop(box)
    if op == "light":
        return ImageEnhance.Brightness(img).enhance(step["f"])
    if op == "contrast":
        return ImageEnhance.Contrast(img).enhance(step["f"])
    if op == "saturation":
        return ImageEnhance.Color(img).enhance(step["f"]) if img.mode == "RGB" else img
    if op == "auto":
        # Each colour stretched to the full range, the darkest and brightest 0.5% left out: levels and a colour
        # cast (a white balance of the simplest kind) in one
        return ImageOps.autocontrast(img, cutoff=0.5)
    if op == "look":
        gray = ImageOps.grayscale(img)
        if step["as"] == "bw":
            return gray
        return ImageOps.colorize(gray, black=(38, 25, 12), mid=(150, 112, 74), white=(255, 244, 222))
    if op == "blur":
        box = pixels_of(step["box"], w, h)
        part = img.crop(box)
        radius = max(4, min(part.size) / 8)
        part = part.filter(ImageFilter.GaussianBlur(radius)).filter(ImageFilter.GaussianBlur(radius))
        img = img.copy()
        img.paste(part, box[:2])
        return img
    if op == "text":
        return caption(img.copy(), step["text"], step.get("at"), step.get("color", "white"))
    raise EditError("BAD_STEP", f"unknown step {op}")


# The tags of the first directory a copy keeps: what describes the photo (camera, date, author, resolution, the
# Windows title and comments). Nothing else: XMP (700), IPTC (33723) and Photoshop's block (34377) can hold the
# place it was taken; sub-directories other than Exif's and GPS's (0x014A, 0x8773 ICC) and a TIFF's strips and
# tiles are the file's own structure, not the photo's description.
IFD0_KEPT = {0x010E, 0x010F, 0x0110, 0x0112, 0x011A, 0x011B, 0x0128, 0x0131, 0x0132, 0x013B, 0x8298,
             0x9C9B, 0x9C9C, 0x9C9D, 0x9C9E, 0x9C9F}
LOCATION_WORDS = (b"GPSLatitude", b"GPSLongitude", b"GPSPosition", b"photoshop:City", b"Iptc4xmpCore:Location",
                  b"Iptc4xmpExt:LocationShown", b"Iptc4xmpExt:LocationCreated")


def location_elsewhere(exif, info):
    """Whether the photo carries a place outside the Exif GPS directory: in XMP (in the Exif block's tag 700 or
    a JPEG's own XMP segment) or in IPTC (city, place, province, country: datasets 2:90 to 2:101). The copy never
    takes them (IFD0_KEPT), so such a place is always removed."""
    blobs = [exif.get(700), info.get("xmp"), info.get("XML:com.adobe.xmp")]
    for b in blobs:
        if isinstance(b, str):
            b = b.encode("utf-8", "replace")
        if isinstance(b, (bytes, bytearray)) and any(w in b for w in LOCATION_WORDS):
            return True
    iptc = exif.get(33723)
    if isinstance(iptc, (bytes, bytearray)):
        i = 0
        while i + 5 <= len(iptc):
            if iptc[i] != 0x1C:
                break
            rec, ds, n = iptc[i + 1], iptc[i + 2], int.from_bytes(iptc[i + 3:i + 5], "big")
            if rec == 2 and 90 <= ds <= 101 and n:
                return True
            i += 5 + n
    return False


def kept_exif(exif, no_gps):
    """The Exif to write in the copy: upright, only the tags of IFD0_KEPT, without the thumbnail and the maker's
    notes, and without the GPS position if the user asked. A fresh block is built, so that nothing Pillow keeps
    aside comes back."""
    out = Image.Exif()
    for tag, value in exif.items():
        if tag in IFD0_KEPT:
            out[tag] = value
    if TAG_ORIENTATION in out:
        out[TAG_ORIENTATION] = 1
    sub = {k: v for k, v in exif.get_ifd(TAG_EXIF).items() if k != TAG_MAKERNOTE and k != 0xA005}
    if sub:
        out[TAG_EXIF] = sub
    gps = exif.get_ifd(TAG_GPS)
    if gps and not no_gps:
        out[TAG_GPS] = dict(gps)
    return out


def encode(img, fmt, exif, icc, quality=None):
    buf = io.BytesIO()
    kw = {}
    data = exif.tobytes() if len(exif) else b""
    if data and len(data) < 65000:
        kw["exif"] = data
    if icc and fmt != "png":
        kw["icc_profile"] = icc
    if fmt == "jpeg":
        img.save(buf, "JPEG", quality=quality or JPEG_QUALITY, optimize=True, **kw)
    elif fmt == "webp":
        img.save(buf, "WEBP", quality=quality or WEBP_QUALITY, method=4, **kw)
    else:
        if icc:
            kw["icc_profile"] = icc
        img.save(buf, "PNG", optimize=True, **kw)
    return buf.getvalue()


def fit(img, fmt, exif, icc, kb):
    """The smallest change that brings the file under kb: a lower quality first (JPEG and WebP, not under 45),
    then fewer pixels. (bytes, picture, met?)"""
    most = kb * 1024
    # A photo far too big for the target is brought near it first, so that a phone's 48 million pixels are not
    # compressed again and again: a JPEG or WebP photo takes a twelfth of a byte per pixel at the least, a PNG about one
    room = most * (12 if fmt in ("jpeg", "webp") else 1)
    w, h = img.size
    if w * h > room:
        k = math.sqrt(room / (w * h))
        img = img.resize((max(MIN_SIDE, int(w * k)), max(MIN_SIDE, int(h * k))), Image.Resampling.LANCZOS)
    data = encode(img, fmt, exif, icc)
    if len(data) <= most:
        return data, img, True
    for _ in range(12):
        if fmt in ("jpeg", "webp"):
            lo, hi, best = 45, (JPEG_QUALITY if fmt == "jpeg" else WEBP_QUALITY), None
            while lo <= hi:
                q = (lo + hi) // 2
                d = encode(img, fmt, exif, icc, q)
                if len(d) <= most:
                    best, lo = d, q + 1
                else:
                    hi = q - 1
            if best is not None:
                return best, img, True
        w, h = img.size
        if min(w, h) * 0.8 < MIN_SIDE * 4:
            break
        img = img.resize((max(1, int(w * 0.8)), max(1, int(h * 0.8))), Image.Resampling.LANCZOS)
        data = encode(img, fmt, exif, icc)
        if len(data) <= most:
            return data, img, True
    return data, img, False


def render(data, steps, out):
    """The edited copy: (its bytes, {"w", "h", "format", "kb", "gps": kept|removed|none, "met": size reached?}).
    out: {"format": jpeg|png|webp|None (the original's), "side", "kb", "factor", "no_gps"}."""
    img, exif, icc, fmt, elsewhere = open_picture(data)
    for step in steps:
        img = apply(img, step)
    w, h = img.size
    side, factor = out.get("side"), out.get("factor")
    if factor:
        w, h = max(1, int(w * factor)), max(1, int(h * factor))
    if side and max(w, h) > side:
        k = side / max(w, h)
        w, h = max(1, int(round(w * k))), max(1, int(round(h * k)))
    if (w, h) != img.size:
        img = img.resize((w, h), Image.Resampling.LANCZOS)
    fmt_out = out.get("format") or {"JPEG": "jpeg", "MPO": "jpeg", "WEBP": "webp"}.get(fmt, "png")
    if fmt_out == "jpeg" and img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    ex = kept_exif(exif, out.get("no_gps"))
    if out.get("kb"):
        body, img, met = fit(img, fmt_out, ex, icc, out["kb"])
    else:
        body, met = encode(img, fmt_out, ex, icc), True
    if exif.get_ifd(TAG_GPS):
        gps = "removed" if out.get("no_gps") else "kept"
    else:
        gps = "removed" if elsewhere else "none"
    return body, {"w": img.size[0], "h": img.size[1], "format": fmt_out, "kb": max(1, round(len(body) / 1024)),
                  "gps": gps, "met": met, "from_format": fmt.lower() or "?"}
