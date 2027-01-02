"""Grafiken fürs Projekt (Werkzeug grafiken_erstellen): Das Sprachmodell bestellt Figuren, Gegenstände, Texturen und
Hintergründe, das Bildmodell malt sie, hier werden sie freigestellt, zugeschnitten und nahtlos gemacht. Ohne Tk und nur
mit der Standardbibliothek; verkleinert wird mit images.convert."""

import json
import re
import shutil
import statistics
import struct
import tempfile
import zlib
from array import array
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from functools import cache
from itertools import accumulate, groupby
from pathlib import Path

import images
from fehler import ToolError

KINDS = {"freigestellt": 512, "textur": 512, "bild": 1216}  # Art → längste Seite der fertigen Datei
ALSO = {"figur": "freigestellt", "objekt": "freigestellt", "sprite": "freigestellt", "texture": "textur",
        "szene": "bild", "hintergrund": "bild"}
SIZES = {"quadrat": (1024, 1024), "hochformat": (832, 1216), "querformat": (1216, 832)}  # so malt das Bildmodell
ENDLESS = {"waagerecht": "left and right", "senkrecht": "top and bottom"}  # Bilder, die sich ohne Naht wiederholen
SUFFIXES = (".png", ".jpg", ".jpeg")
MOST = 24          # Grafiken je Aufruf
MARGIN = 4         # Pixel Rand um ein freigestelltes Motiv
SPILL = 4          # so weit reicht die Farbe des Motivs in den durchsichtigen Teil hinein
EDGE = 5           # so breit ist der Übergang vom Motiv zu einem einfarbigen Hintergrund höchstens
ROOMY = 0.7        # so viel der Leinwand nimmt eine Figur höchstens ein, wenn eine weitere Haltung entsteht …
TIGHT = 0.86       # … und so viel, wenn sie am Bildrand abgeschnitten ist (Waffe in der Hand)
BLEND = 0.12       # Anteil einer Textur oder eines endlosen Bildes, in dem sich die Ränder treffen
SEAM = 12          # so breit ist die Naht
STRAY = 16         # so wenige Bildpunkte abseits vom Motiv sind ein Fehler des Bildmodells
CALM = 24          # weniger Unterschied am Bildrand: ruhige Fläche (Himmel)
LIGHT = 70         # mehr Unterschied zwischen zwei ruhigen Rändern: nicht das Licht, sondern ein anderer Gegenstand
# Deckkraft: Der Hintergrund ist meist nicht ganz durchsichtig (1–5), das Motiv nicht ganz deckend
ALPHA = bytes(0 if a <= 20 else 255 if a >= 235 else round((a - 20) * 255 / 215) for a in range(256))

WHOLE = " The complete subject with some empty space on every side, no floor, no cast shadow, no text."
TRANSPARENT = WHOLE + " Isolated cut-out on a fully transparent background (RGBA image with alpha channel)."
KEYED = WHOLE + " Isolated on a completely flat, uniform, solid pure {0} background."
# Ebenen vor dem Hintergrund („transparent sky above the trees“)
CLEAR = re.compile(r"(?<!no )(?<!not )\b(?:fully |completely )?transparent\b(?: empty)?(?: sky| background| backdrop)?"
                   r"(?![^,.;]*\bnot\b)", re.I)
LAYER = (" A single layer that runs across the full width of the picture, isolated cut-out on {0}, no sky, nothing "
         "behind it, no text.")
# Boden eines Laufspiels: Als Textur bestellt hat er trotzdem eine Oberkante
SOIL = re.compile(r"\b(?:ground|floor|soil|dirt|earth|grass\w*|path|platform)\b", re.I)
SIDE = re.compile(r"\b(?:(?:top|upper) (?:edge|layer)|(?:grass|moss|snow)\w* on (?:the )?top|side[- ]view|"
                  r"from the side|side[- ]scroll\w*|cross[- ]section|ground strip)\b", re.I)
STRIP = ("Side view of a strip of ground: {0}. Its upper edge runs level across the picture at half height, the ground "
         "fills everything below it down to the bottom edge of the picture, empty background above it")
GREENISH = re.compile(r"green|lime|emerald|olive|plant|lea[fv]|grass|tree|forest|slime|toxic|cactus", re.I)
BACKDROP = re.compile(r"(?:\b(?:on|against|over|with|in front of) (?:[\w#-]+ ){0,4}?|"
                      r"^(?:(?!(?:on|against|over|with|in) )[\w#-]+ ){0,4}?)back(?:ground|drop)s?\b", re.I)
# Worum es in einem Satzteil geht: „side view of a red fox sprite running to the right“ → „fox“
AFTER = re.compile(r"[,;.:(]| (?:in|with|on|at|from|for|to|as|and|that|seen|viewed|wearing|holding)\b")
FORM = r"(?:game|sprite|icon|art|style|image|silhouette|effect|character|object|item|obstacle|enemy)s?"
NOUN = re.compile(rf"\b(?!{FORM}\b)([\w'-]+)(?=(?: {FORM})*(?: \w+ing\b|$))")
BODY = re.compile(r"\b(?:fur|furry|hair|beard|skin|faces?|eyes|ears|snout|muzzle|whiskers|chest|belly|arms|hands|legs|"
                  r"feet|paws?|claws?|tails?|horns?|feathers?|armou?r|helmets?|capes?|cloth(?:es|ing)|boots|hats?)\b",
                  re.I)
NOT = re.compile(r"\b(?:no|not|without|never)(?: \w+){1,2}")
PURPOSE = re.compile(r"\bfor (?:an? |the )?(?:[\w-]+ ){0,4}(?:games?|apps?|websites?|platformers?|shooters?|"
                     r"runners?)\b", re.I)  # „for a runner game“: Im Himmel liefen zwei Männchen
CAST = re.compile(r"\b(?:clean|clear|crisp|readable|strong|bold|distinct)\b[\w -]*\bsilhouettes?\b|"
                  r"\b(?:characters?|sprites?|facing)\b", re.I)  # im Stil nur für Figuren
CEILING = re.compile(r"\bceiling(?= \w+(?:s|e)\b)|(\bceilings?\b)", re.I)
TEXTURE = (" Flat square game texture, seamless and tileable, straight frontal orthographic view, evenly lit, "
           "completely uniform brightness from edge to edge, the surface fills the whole image, no vignette, no text.")
# Kommt ein Raum im Auftrag vor, malt das Bildmodell einen Raum statt einer flachen Platte
ROOM = re.compile(r"\b(?:corridors?|hallways?|hall|rooms?|tunnels?|interiors?|dungeons?|chambers?|scenes?|levels?|maze|"
                  r"environments?|perspective|depth|cinematic|dramatic|volumetric|fog|haze|first[- ]person|isometric|"
                  r"third[- ]person|top[- ]down|camera|view(?:point)?|silhouettes?|characters?)\b", re.I)
AGAIN = {"freigestellt": "Change the subject of the reference image: {0}. Redraw it completely in this new state or "
                         "pose, nothing of the old one remains. Same design, same colors, same size.",
         "textur": "Same flat surface as in the reference image, same pattern, colors and even light, but now: {0}.",
         "bild": "Same picture as the reference image in the same style, but now: {0}."}


@dataclass
class Order:
    name: str                     # wie bestellt
    target: Path
    kind: str
    text: str
    size: tuple[int, int]
    edge: int
    template: Path | None = None  # abgewandelt wird diese Datei …
    source: int | None = None     # … oder der frühere Auftrag mit dieser Nummer
    group: int = 0                # Haltungen einer Figur: gleicher Ausschnitt
    endless: str = ""             # aus ENDLESS
    scale: tuple[float, float] = (1, 1)  # Breite und Höhe gegenüber der Vorlage, bei gleich großer Figur
    below: float = 0              # Anteil der Höhe, der unter der Figur frei ist (sie liegt, springt …)
    result: tuple[int, int] | None = None
    opaque: bool = False          # der Hintergrund ließ sich nicht entfernen
    cut: tuple[str, ...] = ()     # an diesen Bildrändern hört das Motiv nicht auf
    holes: bool = False           # Textur oder Bild mit durchsichtigen Stellen
    layer: bool = False           # Bild, das durchsichtige Stellen haben soll
    strip: bool = False           # Boden von der Seite: über und unter ihm abgeschnitten


# ---------------------------------------------------------------- Auftrag

def read_orders(raw, resolve) -> list[Order]:
    """Bestellung des Sprachmodells prüfen; resolve(pfad) → freigegebener Pfad."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raw = None
    raw = [raw] if isinstance(raw, dict) else raw
    if not isinstance(raw, list) or not raw or not all(isinstance(g, dict) for g in raw):
        raise ToolError("grafiken ist eine Liste von Objekten mit datei, art und beschreibung.")
    listed, figures = [], {str(g.get("datei")) for g in raw if g.get("beschreibung")}
    for g in raw:
        poses, file = _poses(g), str(g.get("datei"))
        there = poses and not g.get("beschreibung") and (  # die Figur selbst steht woanders oder ist schon gemalt
            file in figures or resolve(file if Path(file).suffix else file + ".png").is_file())
        listed += poses if there else [g, *poses]
    raw = listed
    if len(raw) > MOST:
        raise ToolError(f"Höchstens {MOST} Grafiken je Aufruf, Haltungen mitgezählt – bitte aufteilen.")
    orders: list[Order] = []
    for i, g in enumerate(raw):
        name, text = (str(g.get(k) or "").strip() for k in ("datei", "beschreibung"))
        if not name or not text:
            raise ToolError(f"Grafik {i + 1}: datei und beschreibung werden gebraucht.")
        kind = str(g.get("art") or "freigestellt").strip().lower()
        kind = ALSO.get(kind, kind)
        if kind not in KINDS:
            raise ToolError(f"{name}: art ist freigestellt, textur oder bild.")
        name += "" if Path(name).suffix else ".png"
        target = resolve(name)
        if target.suffix.lower() not in (SUFFIXES[:1] if kind == "freigestellt" else SUFFIXES):
            raise ToolError(f"{name}: Die Datei muss auf .png enden"
                            + (" – nur so bleibt der Hintergrund durchsichtig." if kind == "freigestellt" else
                               " oder auf .jpg."))
        if target.is_dir():
            raise ToolError(f"{name} ist ein Ordner.")
        if any(o.target == target for o in orders):
            raise ToolError(f"{name} kommt doppelt vor.")
        clear = target.suffix.lower() == SUFFIXES[0] and not g.get("vorlage")
        strip = clear and kind == "textur" and bool(SOIL.search(text) and SIDE.search(text))
        if strip:
            kind, g = "bild", {**g, "endlos": "waagerecht", "format": "querformat"}
        order = Order(name, target, kind, text, SIZES["quadrat"], KINDS[kind], group=i, strip=strip)
        order.layer = clear and kind == "bild" and bool(strip or CLEAR.search(text))
        size = SIZES.get(str(g.get("format") or "").strip().lower())
        if g.get("vorlage"):
            size = _template(order, orders, str(g["vorlage"]).strip(), resolve) or size
        order.size = SIZES["quadrat"] if kind == "textur" else size or order.size
        endless = str(g.get("endlos") or "").strip().lower()
        order.endless = endless if kind == "bild" and endless in ENDLESS else ""
        try:
            order.edge = max(16, min(max(SIZES["hochformat"]), int(g.get("kante") or order.edge)))
        except (TypeError, ValueError):
            pass
        orders.append(order)
    return orders


def _poses(figure: dict) -> list[dict]:
    """Aus haltungen werden eigene Aufträge mit der Figur als Vorlage: held.png → held-1.png, held-2.png …"""
    poses, file = figure.get("haltungen") or [], Path(str(figure.get("datei") or ""))
    if isinstance(poses, str):
        try:
            poses = json.loads(poses)
        except ValueError:
            poses = poses.strip().splitlines()
    if isinstance(poses, dict):
        poses = [{"datei": name, "beschreibung": text} for name, text in poses.items()]
    orders = []
    for i, pose in enumerate(poses if isinstance(poses, list) and file.name else [], 1):
        pose = pose if isinstance(pose, dict) else {"beschreibung": pose}
        name = "-".join(Path(str(pose.get("datei") or i)).stem.split())
        name = name if name.startswith(file.stem) else f"{file.stem}-{name}"
        orders.append({**figure, "datei": file.with_name(name + (file.suffix or ".png")).as_posix(),
                       "beschreibung": pose.get("beschreibung"), "vorlage": file.as_posix()})
    return orders


def _template(order: Order, before: list[Order], name: str, resolve) -> tuple[int, int] | None:
    """Vorlage eintragen. → dazu passendes Format"""
    path = resolve(name if Path(name).suffix else name + ".png")
    missing = not path.is_file()
    for i, o in enumerate(before):
        if o.target == path or missing and o.target.name == path.name:  # Sprachmodelle lassen den Ordner gern weg …
            order.source = i
            if o.kind == order.kind:
                order.group, order.edge = o.group, o.edge
            return o.size
    if missing and order.target.name == path.name:  # … oder nennen die Datei, die erst entsteht
        return None
    if missing or not images.is_image(path):
        raise ToolError(f"{order.name}: Die Vorlage {name} gibt es nicht. Sie muss schon als Bilddatei da sein oder in "
                        "der Liste weiter vorn stehen.")
    order.template = path
    order.group = next((o.group for o in before if (o.template, o.kind) == (path, order.kind)), order.group)
    w, h = images.size(path)
    if order.kind != "bild":
        order.edge = max(w, h)
    return _canvas(w, h)


def _canvas(w: float, h: float) -> tuple[int, int]:
    return SIZES["querformat" if w > 1.2 * h else "hochformat" if h > 1.2 * w else "quadrat"]


def _words(text: str, pattern=r"[\w'-]+") -> set[str]:
    """Wörter ohne Mehrzahl-Endung und Farbcodes."""
    return {re.sub("e?s?$", "", word) for word in re.findall(pattern, re.sub(r"\s*#\w+", "", text.lower()))}


def _nouns(text: str) -> set[str]:
    return _words(AFTER.split(" ".join(text.lower().split()))[0].strip(), NOUN) - PLAIN


PLAIN = _words("a an the one two single bright dark light soft warm cold old big small tiny round cute red blue green "
               "orange yellow purple pink white black brown golden")  # nie das Motiv selbst („bright glowing orb“)


def figures(orders: list[Order]) -> set[str]:
    """Worum es in den freigestellten Grafiken geht (Haltungen nennen ihre Figur nicht)."""
    return {noun for o in orders if o.kind == "freigestellt" and o.source is None and not o.template
            for noun in _nouns(o.text)}


def style_for(order: Order, orders: list[Order], style: str, earlier: set[str] = frozenset()) -> str:
    """Gemeinsamer Stil ohne das, was nur andere Grafiken angeht: Steht „fox with bushy tail“ darin, sitzt der Fuchs
    auch auf dem Baumstamm, mit „rich orange fur“ bekommt der Stamm ein Fell und mit „transparent background“ verliert
    der Wald seinen Himmel."""
    text = NOT.sub("", " ".join(o.text for o in orders if o.group == order.group).lower())
    own = _words(text)
    others = (figures(orders) | earlier) - own

    def fits(words: str) -> bool:
        return not others & _words(words) and bool(BODY.search(text) or not BODY.search(words))

    parts = []
    for part in re.split(r"[,;.]\s+", " ".join(style.split()).rstrip(" .")):
        part = PURPOSE.sub("", BACKDROP.sub("", part)).strip()
        if order.kind != "freigestellt" and CAST.search(part):
            continue
        head, *rest = re.split(r" (?=(?:with|and|in|on|for|of)\b)", part)
        if not own & _nouns(head):  # sonst geht es um diese Figur
            part = " ".join([head, *filter(fits, rest)]) if fits(head) else ""
        parts.append(part)
    return ", ".join(filter(None, parts))


def prompt(order: Order, style: str, transparent: bool) -> str:
    """Beschreibung fürs Bildmodell. transparent: Es kann durchsichtige Hintergründe malen."""
    text = " ".join(order.text.split()).rstrip(" .")
    again = order.source is not None or order.template
    if order.kind == "textur" and not again:
        text, style = _flat(text, "style"), _flat(style)
    elif order.kind == "freigestellt":  # „pure black background“ widerspräche dem Freistellen
        text = ", ".join(filter(None, (BACKDROP.sub("", part).strip() for part in re.split(r"[,;.]\s+", text))))
    elif order.layer:
        text = CLEAR.sub("empty background", STRIP.format(text) if order.strip else text)
    text = AGAIN[order.kind].format(text) if again else text + "." + (f" Style: {style}." if style else "")
    if order.kind == "textur":
        return text + TEXTURE
    if order.kind == "freigestellt":
        return text + (TRANSPARENT if transparent else KEYED.format(_key(order)[0]))
    if order.endless:
        text += (f" The picture continues evenly beyond its {ENDLESS[order.endless]} edges, with the same light and "
                 "colors on both sides, no vignette, no frame.")
    if order.layer:
        return text + LAYER.format("a fully transparent background (RGBA image with alpha channel)" if transparent else
                                   f"a completely flat, uniform, solid pure {_key(order)[0]} background")
    return text + f" The scene fills the whole picture{', fully opaque' if transparent else ''}, no text."


def _key(order: Order) -> tuple[str, tuple[int, int, int]]:
    """Farbe des Hintergrunds, wenn das Bildmodell keinen durchsichtigen malt."""
    return ("magenta #FF00FF", (255, 0, 255)) if GREENISH.search(order.text) else ("green #00FF00", (0, 255, 0))


def _flat(text: str, noun: str = "") -> str:
    """Räume und Blickwinkel aus der Beschreibung einer Textur nehmen: ganze Satzteile, mit noun nur das Wort."""
    parts = []
    for part in re.split(r"[,;.]\s+", text):
        if ROOM.search(part):
            if not noun or re.match(r"(?:no|without)\b", part, re.I):
                continue
            part = ROOM.sub("", re.sub(ROOM.pattern + r"$", noun, part, flags=re.I))
        part = CEILING.sub(lambda m: "flat panel" if m[1] else "flat", part)
        parts.append(" ".join(part.split()))
    return ", ".join(filter(None, parts))


# ---------------------------------------------------------------- Bildpunkte

class Picture:
    """Bild als Ebenen Rot, Grün, Blau und Deckkraft, je ein Byte je Bildpunkt."""

    def __init__(self, w: int, h: int, planes: list[bytes]):
        self.w, self.h, self.planes = w, h, planes

    @classmethod
    def plain(cls, w: int, h: int, color: tuple[int, int, int, int]) -> "Picture":
        return cls(w, h, [bytes([c]) * (w * h) for c in color])

    @classmethod
    def read(cls, data: bytes) -> "Picture":
        """PNG mit 8 Bit je Farbe, auch in Graustufen (so kommen sie vom Bildmodell und von images.convert)."""
        if data[:8] != b"\x89PNG\r\n\x1a\n":
            raise ValueError("kein PNG")
        w, h, depth, color, _, _, interlaced = struct.unpack(">IIBBBBB", data[16:29])
        n = {0: 1, 2: 3, 4: 2, 6: 4}.get(color)
        if depth != 8 or not n or interlaced:
            raise ValueError("diese Art PNG geht nicht")
        at, parts = 8, []
        while at + 8 <= len(data):
            size = struct.unpack_from(">I", data, at)[0]
            if data[at + 4:at + 8] == b"IDAT":
                parts.append(data[at + 8:at + 8 + size])
            at += 12 + size
        raw, line, rows, above = zlib.decompress(b"".join(parts)), w * n, [], bytes(w * n)
        for y in range(h):
            start = y * (line + 1)
            above = _unfilter(raw[start], bytearray(raw[start + 1:start + 1 + line]), above, n)
            rows.append(above)
        pixels = b"".join(rows)
        planes = [pixels[c::n] for c in range(n)]
        planes += [] if color & 4 else [b"\xff" * (w * h)]
        return cls(w, h, planes if color & 2 else [planes[0]] * 3 + planes[1:])

    def png(self) -> bytes:
        raw, line = bytearray(self.w * self.h * 4), self.w * 4
        for c, plane in enumerate(self.planes):
            raw[c::4] = plane
        rows = b"".join(b"\0" + raw[y * line:(y + 1) * line] for y in range(self.h))

        def part(kind: bytes, data: bytes) -> bytes:
            return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

        return (b"\x89PNG\r\n\x1a\n" + part(b"IHDR", struct.pack(">IIBBBBB", self.w, self.h, 8, 6, 0, 0, 0))
                + part(b"IDAT", zlib.compress(rows, 3)) + part(b"IEND", b""))

    def crop(self, x0: int, y0: int, x1: int, y1: int) -> "Picture":
        """Ausschnitt; was über das Bild hinausragt, ist durchsichtig."""
        left, right = max(0, -x0), max(0, x1 - self.w)
        empty, a, b = bytes(x1 - x0), max(0, x0), min(self.w, x1)
        return Picture(x1 - x0, y1 - y0, [b"".join(
            bytes(left) + p[y * self.w + a:y * self.w + b] + bytes(right) if 0 <= y < self.h else empty
            for y in range(y0, y1)) for p in self.planes])

    def enlarged(self, f: int) -> "Picture":
        return Picture(self.w * f, self.h * f, [b"".join(
            b"".join(p[i:i + 1] * f for i in range(y * self.w, (y + 1) * self.w)) * f for y in range(self.h))
            for p in self.planes])

    def turned(self) -> "Picture":
        """Zeilen und Spalten vertauscht."""
        return Picture(self.h, self.w, [b"".join(p[x::self.w] for x in range(self.w)) for p in self.planes])

    def box(self) -> tuple[int, int, int, int] | None:
        """Ausschnitt mit allem, was nicht durchsichtig ist."""
        alpha, w, h = self.planes[3], self.w, self.h
        rows = _span([w - alpha.count(0, y * w, (y + 1) * w) for y in range(h)])
        cols = _span([h - alpha[x::w].count(0) for x in range(w)])
        return (cols[0], rows[0], cols[1], rows[1]) if rows else None

    def paste(self, other: "Picture", x: int, y: int):
        """other nach seiner Deckkraft auf dieses deckende Bild legen."""
        planes = [bytearray(p) for p in self.planes]
        for row in range(other.h):
            a, b = row * other.w, (row + 1) * other.w
            to, alpha = (y + row) * self.w + x, other.planes[3][a:b]
            for plane, src in zip(planes, other.planes[:3]):
                plane[to:to + other.w] = bytes((s * k + g * (255 - k)) // 255 for s, k, g in zip(
                    src[a:b], alpha, plane[to:to + other.w]))
        self.planes = [bytes(p) for p in planes]


def _unfilter(kind: int, row: bytearray, above: bytes, n: int) -> bytes:
    if kind == 1:
        for c in range(n):
            row[c::n] = bytes(v & 255 for v in accumulate(row[c::n]))
    elif kind == 2:
        return bytes((a + b) & 255 for a, b in zip(row, above))
    elif kind == 3:
        for x, up in enumerate(above):
            row[x] = (row[x] + ((row[x - n] if x >= n else 0) + up >> 1)) & 255
    elif kind == 4:
        for x, up in enumerate(above):
            left, corner = (row[x - n], above[x - n]) if x >= n else (0, 0)
            a, b, c = abs(up - corner), abs(left - corner), abs(left + up - 2 * corner)
            row[x] = (row[x] + (left if a <= b and a <= c else up if b <= c else corner)) & 255
    return bytes(row)


def _span(counts: list[int]) -> tuple[int, int] | None:
    """(Anfang, Ende) der Zeilen oder Spalten, in denen etwas steht; einzelne Punkte abseits zählen nicht."""
    runs = [[*run] for full, run in groupby(range(len(counts)), lambda i: counts[i] > 0) if full]
    runs = [run for run in runs if sum(counts[i] for i in run) > STRAY] or runs
    return (runs[0][0], runs[-1][-1] + 1) if runs else None


def cut_out(pic: Picture, layer: bool = False) -> bool:
    """Hintergrund durchsichtig machen: nach der Deckkraft des Bildmodells, sonst nach der Farbe am Rand (layer: am
    oberen). False, wenn er nicht einfarbig ist."""
    alpha = pic.planes[3].translate(ALPHA)
    if alpha.count(0) < 0.03 * len(alpha):
        alpha = _keyed(pic, pic.h // 4 if layer else pic.h)
        if not alpha:
            pic.planes[3] = b"\xff" * (pic.w * pic.h)
            return False
    pic.planes[3] = alpha
    _spread(pic)
    return True


def _lines(w: int, h: int) -> list[tuple[int, int, int]]:
    """Alle Zeilen, dann alle Spalten als (Anfang, Ende, Schritt)."""
    return [(y * w, (y + 1) * w, 1) for y in range(h)] + [(x, w * h, w) for x in range(w)]


def _keyed(pic: Picture, reach: int, low: int = 70, high: int = 190) -> bytes | None:
    """Deckkraft nach dem Abstand zur Farbe am Bildrand, von oben bis reach. None: Der Rand ist nicht einfarbig."""
    w, h, colors = pic.w, pic.h, [bytearray(p) for p in pic.planes[:3]]
    border = [i for x in range(0, w, 3) for i in ((x, (h - 1) * w + x) if reach == h else (x,))]
    border += [i for y in range(0, reach, 3) for i in (y * w, y * w + w - 1)]
    ground = [int(statistics.median(p[i] for i in border)) for p in colors]
    far = [sum(abs(p[i] - g) for p, g in zip(colors, ground)) for i in border]
    if sum(d <= low for d in far) < 0.5 * len(far):  # ein Motiv darf bis an den Rand reichen
        return None
    soft = bytes(0 if d <= low else 255 if d >= high else round(255 * (d - low) / (high - low)) for d in range(766))
    r0, g0, b0 = ground
    away = array("H", (abs(r - r0) + abs(g - g0) + abs(b - b0) for r, g, b in zip(*colors)))
    alpha = bytearray(soft[d] for d in away)
    before = bytes(alpha)
    for start, end, step in _lines(w, h):  # am Rand des Motivs zählt der Abstand gegenüber seiner vollen Farbe
        for m in re.finditer(rb"[^\x00]+", before[start:end:step]):
            a, b = (start + k * step for k in m.span())
            inner = range(a, b, step)
            for part in ([inner[:EDGE]] if a > start else []) + ([inner[-EDGE:]] if b < end else []):
                full = max(away[i] for i in part)
                for i in part:
                    if away[i] < 0.95 * full:
                        alpha[i] = min(alpha[i], 255 * away[i] // full)
    for m in re.finditer(rb"[^\x00\xff]+", alpha):  # dort die Farbe des Hintergrunds herausrechnen
        for i in range(*m.span()):
            f = alpha[i] / 255
            for p, g in zip(colors, ground):
                p[i] = max(0, min(255, round((p[i] - (1 - f) * g) / f)))
    pic.planes[:3] = [bytes(p) for p in colors]
    return bytes(alpha)


def _spread(pic: Picture):
    """Durchsichtige Punkte werden schwarz, neben dem Motiv bekommen sie dessen Farbe – sonst mischt sich beim
    Verkleinern ein Saum hinein."""
    w, h, filled = pic.w, pic.h, bytearray(pic.planes[3])
    planes = [bytearray(p) for p in pic.planes[:3]]
    for m in re.finditer(rb"\x00+", pic.planes[3]):
        for p in planes:
            p[m.start():m.end()] = bytes(m.end() - m.start())
    for start, end, step in _lines(w, h):
        line = bytes(filled[start:end:step])
        if 0 not in line or not any(line):
            continue
        marks, colors = bytearray(line), [bytearray(p[start:end:step]) for p in planes]
        for m in re.finditer(rb"\x00+", line):
            a, b = m.span()
            first = min(SPILL, b - a) if a else 0
            last = min(SPILL, b - a - first) if b < len(line) else 0
            marks[a:a + first], marks[b - last:b] = b"\1" * first, b"\1" * last
            for c in colors:
                c[a:a + first], c[b - last:b] = c[a - 1:a] * first if a else b"", c[b:b + 1] * last
        filled[start:end:step] = marks
        for p, c in zip(planes, colors):
            p[start:end:step] = c
    pic.planes[:3] = [bytes(p) for p in planes]


def seamless(pic: Picture, across: bool = True, down: bool = True) -> Picture:
    """Bild, das sich zur Seite (across) und nach unten (down) ohne Naht wiederholt; es wird dabei um BLEND kleiner."""
    pic = _closed(pic) if across else pic
    return _closed(pic.turned(), across).turned() if down else pic


def _closed(pic: Picture, ring: bool = False) -> Picture:
    """Den rechten Rand an den linken anschließen. Die Naht läuft dort, wo sich beide am wenigsten unterscheiden –
    breit überblendet stünde da ein halb durchsichtiger Baum. ring: Sie hört auf, wo sie anfängt."""
    _level(pic)
    w, h, m = pic.w, pic.h, int(pic.w * BLEND)
    nw, wide, costs = w - m, min(SEAM, m // 2), []
    for at in range(0, w * h, w):
        gaps = zip(*([abs(a - b) for a, b in zip(p[at:at + m], p[at + nw:at + w])] for p in pic.planes))
        total = [0, *accumulate(map(sum, gaps))]
        costs.append([b - a for a, b in zip(total, total[wide:])])  # auf der ganzen Breite der Naht
    seam = _path(costs)
    seam = _path(costs, seam[-1]) if ring else seam
    shares, planes = [(i + 1) / (wide + 1) for i in range(wide)], []
    for p in pic.planes:
        rows = []
        for y, x in enumerate(seam):
            row = p[y * w:(y + 1) * w]
            rows.append(row[nw:nw + x] + bytes(round(a * f + b * (1 - f)) for f, a, b in zip(
                shares, row[x:], row[nw + x:])) + row[x + wide:nw])
        planes.append(b"".join(rows))
    return Picture(nw, h, planes)


def _path(costs: list[list[int]], start: int | None = None) -> list[int]:
    """Günstigster Weg von der ersten zur letzten Zeile, je Zeile höchstens eine Spalte zur Seite; mit start fängt er
    dort an und hört dort auf."""
    far = 1 << 30
    best, sums = [0 if start in (None, x) else far for x in range(len(costs[0]))], []
    for row in costs:
        best = [v + min(way) for v, way in zip(row, zip([far, *best], best, [*best[1:], far]))]
        sums.append(best)
    x, path = best.index(min(best)) if start is None else start, []
    for best in reversed(sums):
        x = min(range(max(0, x - 1), min(len(best), x + 2)), key=best.__getitem__)
        path.append(x)
    return path[::-1]


def _level(pic: Picture):
    """Licht ausgleichen, das von links nach rechts ab- oder zunimmt (Abendhimmel), sonst springt es bei jeder
    Wiederholung. Gemessen wird, wo beide Ränder ruhig und deckend sind, dazwischen mit fließendem Übergang."""
    w, h = pic.w, pic.h
    k, size, strips = max(1, w // 40), max(1, h // 32), []
    for top in range(0, h, size):
        gaps = []
        for y in range(top, min(h, top + size)):
            a, b = ([p[at:at + k] for p in pic.planes] for at in (y * w, (y + 1) * w - k))
            gap = [(sum(right) - sum(left)) / k for left, right in zip(a[:3], b)]
            if min(*a[3], *b[3]) == 255 and max(map(abs, gap)) < LIGHT and all(max(e) - min(e) < CALM for e in a + b):
                gaps.append(gap)
        if 3 * len(gaps) > size:
            strips.append((top + size / 2, [statistics.median(c) for c in zip(*gaps)]))
    if not strips:
        return
    planes = []
    for c, p in enumerate(pic.planes[:3]):
        rows, near = [], 0
        for y in range(h):
            while near < len(strips) - 1 and strips[near + 1][0] <= y:
                near += 1
            (y0, old), (y1, new) = strips[near], strips[min(near + 1, len(strips) - 1)]
            share = max(0, (y - y0) / (y1 - y0)) if y1 > y0 else 0
            rows.append(_ramp(p[y * w:(y + 1) * w], old[c] + (new[c] - old[c]) * share))
        planes.append(b"".join(rows))
    pic.planes[:3] = planes


def _ramp(row: bytes, gap: float) -> bytes:
    """Links die Hälfte von gap hinzuzählen, rechts abziehen, dazwischen gleichmäßig."""
    n, steps = len(row), max(1, round(abs(gap)))
    return b"".join(row[n * i // steps:n * (i + 1) // steps].translate(_lighter(round(gap * (0.5 - (i + 0.5) / steps))))
                    for i in range(steps))


@cache
def _lighter(by: int) -> bytes:
    return bytes(max(0, min(255, v + by)) for v in range(256))


def inlay(base: Picture, new: Picture) -> Picture:
    """Abgewandelte Textur: Zum Rand hin geht sie in die Vorlage über (gleich groß), die Helligkeit gleicht sich dort
    an – so passen beide aneinander."""
    w, h = base.w, base.h
    m, n = max(1, int(w * BLEND)), max(1, int(h * BLEND))
    across = [min(256, 256 * min(x, w - 1 - x) // m) for x in range(w)]
    edge = [i for y in range(h) for i in range(y * w, (y + 1) * w, 5 if y < n or y >= h - n else w - 1)]
    planes = []
    for old, p in zip(base.planes[:3], new.planes):
        f = max(0.2, min(5.0, (sum(old[i] for i in edge) + len(edge)) / (sum(p[i] for i in edge) + len(edge))))
        p, rows = p.translate(bytes(min(255, round(v * f)) for v in range(256))), []
        for y in range(h):
            k, a, b = 256 * min(y, h - 1 - y) // n, old[y * w:(y + 1) * w], p[y * w:(y + 1) * w]
            share = across if k >= 256 else [min(k, x) for x in across]
            rows.append(bytes(v * s + u * (256 - s) >> 8 for u, v, s in zip(a, b, share)))
        planes.append(b"".join(rows))
    return Picture(w, h, planes + [b"\xff" * (w * h)])


# ---------------------------------------------------------------- Malen und speichern

def paint(orders: list[Order], style: str, generate, transparent: bool, progress=lambda i, order: None,
          earlier: set[str] = frozenset()) -> Exception | None:
    """Aufträge nacheinander malen lassen und speichern (Order.result); generate(beschreibung, breite, höhe, vorlagen) →
    PNG, earlier: figures() früherer Bestellungen. → was den Rest verhindert hat (Abbruch, Fehler)"""
    images.TEMP_DIR.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix="grafiken-", dir=images.TEMP_DIR))
    studio, failure = _Studio(orders, folder, transparent), None
    last = {o.group: i for i, o in enumerate(orders)}
    try:
        with ThreadPoolExecutor(1) as pool:  # bereitet auf, während schon das nächste Bild entsteht
            ready, saved, unsaved = {}, [], {}
            for i, o in enumerate(orders):
                progress(i, o)
                try:
                    if o.source is not None:
                        ready[o.source].result()
                    refs, size = studio.references(i)
                    png = generate(prompt(o, style_for(o, orders, style, earlier), transparent), *size, refs)
                except Exception as e:  # noqa: BLE001 – Abbruch, Bild-Engine beendet …: Fertiges bleibt
                    failure = e
                    break
                ready[i] = pool.submit(studio.prepare, i, png)
                unsaved[o.group] = True
                if last[o.group] == i:
                    saved.append(pool.submit(studio.save, o.group))
                    del unsaved[o.group]
            saved += [pool.submit(studio.save, group) for group in unsaved]
            for job in [*ready.values(), *saved]:
                failure = failure or job.exception()
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    return failure


class _Studio:
    """Die Bilder einer Bestellung, bis sie zugeschnitten und gespeichert sind."""

    def __init__(self, orders: list[Order], folder: Path, transparent: bool):
        self.orders, self.folder, self.transparent = orders, folder, transparent
        self.raw: dict[int, bytes] = {}       # wie gemalt, soweit noch Vorlage
        self.pictures: dict[int, Picture] = {}
        self.surfaces: dict[int, Picture] = {}
        self.frames: dict[int, tuple] = {}    # Haltungen: wo auf ihrer Leinwand die Vorlage lag (x, y, Breite, Höhe)
        self.rooms: dict = {}                 # Vorlage → Leinwand mit Platz

    def references(self, i: int) -> tuple[list[bytes], tuple[int, int]]:
        """→ (Vorlagen fürs Bildmodell, Größe der Leinwand)"""
        o = self.orders[i]
        if o.kind == "freigestellt" and (o.template or o.group != i):
            key = o.template or o.source, self.transparent or _key(o)
            if key not in self.rooms:
                self.rooms[key] = self._room(o)
            png, size, self.frames[i] = self.rooms[key]
            return [png], size
        if o.template:
            return [self._fit(o.template, *o.size).png()], o.size
        return [self.raw[o.source]] if o.source is not None else [], o.size

    def _fit(self, file: Path, w: float, h: float) -> Picture:
        small = self.folder / "passend.png"
        images.convert(file, small, int(w), int(h))
        pic = Picture.read(small.read_bytes())
        f = int(min(w / pic.w, h / pic.h))
        return pic.enlarged(f) if f > 1 else pic

    def _room(self, o: Order) -> tuple[bytes, tuple[int, int], tuple[float, float, float, float]]:
        """Figur für eine weitere Haltung auf eine Leinwand mit Platz ringsum setzen, sonst malt das Modell sie kleiner.
        Wo sie abgeschnitten ist, bleibt sie am Rand. → (PNG, Größe, wo darauf der Rahmen der Vorlage liegt)"""
        if o.template:
            figure = self._fit(o.template, *SIZES["quadrat"])
            frame, cut = (0, 0, figure.w, figure.h), _straight(figure)
        else:
            pic, cut = self.pictures[o.source], self.orders[o.source].cut
            box = pic.box() or (0, 0, pic.w, pic.h)
            x, y, w, h = self.frames.get(o.source) or _framed(box)
            figure, frame = pic.crop(*box), (x - box[0], y - box[1], w, h)
        across = {"links", "rechts"} <= set(cut) or {"oben", "unten"} <= set(cut)
        size, share = (_canvas(figure.w, figure.h), 1 if across else TIGHT) if cut else (SIZES["quadrat"], ROOMY)
        file = self.folder / "figur.png"
        file.write_bytes(figure.png())
        pic = self._fit(file, size[0] * share, size[1] * share)
        f, box = pic.w / figure.w, pic.box() or (0, 0, pic.w, pic.h)
        x = -box[0] if "links" in cut else size[0] - box[2] if "rechts" in cut else (size[0] - pic.w) // 2
        y = -box[1] if "oben" in cut else size[1] - box[3] if "unten" in cut else (size[1] - pic.h) // 2
        pic = pic.crop(-x, -y, size[0] - x, size[1] - y)
        if not self.transparent:
            figure, pic = pic, Picture.plain(*size, (*_key(o)[1], 255))
            pic.paste(figure, 0, 0)
        return pic.png(), size, (x + frame[0] * f, y + frame[1] * f, frame[2] * f, frame[3] * f)

    def prepare(self, i: int, png: bytes):
        o, pic = self.orders[i], Picture.read(png)
        if any(later.source == i for later in self.orders):
            self.raw[i] = png
        if o.kind == "freigestellt" or o.layer:
            o.opaque = not cut_out(pic, o.layer)
            o.cut = () if o.opaque or o.layer else _cut_off(pic)
        else:
            pic.planes[3] = pic.planes[3].translate(ALPHA)
            if 0 in pic.planes[3]:
                _spread(pic)
        if o.endless:
            pic = seamless(pic, o.endless == "waagerecht", o.endless == "senkrecht")
            box = pic.box()
            if o.strip and box:
                pic = pic.crop(0, box[1], pic.w, box[3])
        elif o.kind == "textur":
            base = self.surfaces.get(o.source)
            if o.template:
                old, new, small = (self.folder / f"{n}.png" for n in ("alt", "neu", "neu-klein"))
                new.write_bytes(png)
                w, h = images.convert(new, small, *images.convert(o.template, old))
                pic, base = Picture.read(small.read_bytes()), Picture.read(old.read_bytes())
                base = base if (base.w, base.h) == (w, h) else None  # nicht quadratisch: dann wie eine neue
            pic = self.surfaces[i] = inlay(base, pic.crop(0, 0, base.w, base.h)) if base else seamless(pic)
        o.holes = o.kind != "freigestellt" and 0 in pic.planes[3]
        self.pictures[i] = pic

    def save(self, group: int):
        """Zusammengehörige Bilder gleich zuschneiden, verkleinern und speichern."""
        mine = [i for i, o in enumerate(self.orders) if o.group == group and i in self.pictures]
        crops, edge = self._crops(mine) if mine and self.orders[group].kind == "freigestellt" else ({}, 0)
        for i in mine:
            o, pic, png = self.orders[i], self.pictures.pop(i), self.folder / f"{i}.png"
            png.write_bytes((pic.crop(*crops[i]) if crops else pic).png())
            o.result = images.convert(png, o.target, edge or o.edge, edge or o.edge)
            png.unlink()

    def _crops(self, mine: list[int]) -> tuple[dict[int, tuple], int]:
        """Ausschnitte, in denen die Figur überall gleich groß ist und gleich steht, seitlich mit gleich viel Platz: So
        springt sie weder beim Wechsel der Haltung noch gespiegelt. → (Ausschnitt je Bild, längste Seite der Dateien)"""
        first, parts = self.orders[mine[0]], {}
        for i in mine:
            pic = self.pictures[i]
            outer = _framed(pic.box() or (0, 0, pic.w, pic.h))
            x, y, w, h = self.frames.setdefault(i, outer)
            parts[i] = [(outer[0] - x) / w, (outer[1] - y) / h,
                        (outer[0] + outer[2] - x) / w, (outer[1] + outer[3] - y) / h]
        every = [*parts.values()] + [[0, 0, 1, 1]] * bool(first.template)
        x0, y0, x1, y1 = (f(part[k] for part in every) for k, f in enumerate((min, min, max, max)))
        if len(every) > 1:
            half = max(0.5 - x0, x1 - 0.5)
            x0, x1 = 0.5 - half, 0.5 + half
        crops = {i: tuple(map(round, (x + x0 * w, y + y0 * h, x + x1 * w, y + y1 * h)))
                 for i, (x, y, w, h) in ((i, self.frames[i]) for i in mine)}
        for i in mine:
            self.orders[i].scale = (x1 - x0, y1 - y0) if first.template else (1, 1)
            self.orders[i].below = (y1 - parts[i][3]) / (y1 - y0)
        w, h = self.frames[mine[0]][2:]
        wide, high = (x1 - x0) * w, (y1 - y0) * h
        edge = first.edge * max(wide, high) / max(w, h)  # kante gilt für die Figur der Vorlage …
        edge = round(min(edge, *(max(c[2] - c[0], c[3] - c[1]) for c in crops.values())))  # … nichts wird vergrößert
        ratio = round(edge * min(wide, high) / max(wide, high)) / edge  # so sind am Ende alle Dateien genau gleich groß
        for i, (a, b, c, d) in crops.items():
            crops[i] = (a, d - round((c - a) * ratio), c, d) if wide >= high else (a, b, a + round((d - b) * ratio), d)
        return crops, edge


def _framed(box: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    """Kasten samt Rand als (x, y, Breite, Höhe)."""
    return box[0] - MARGIN, box[1] - MARGIN, box[2] - box[0] + 2 * MARGIN, box[3] - box[1] + 2 * MARGIN


def _cut_off(pic: Picture) -> tuple[str, ...]:
    """Seiten, an denen das gemalte Motiv über die Leinwand hinausgeht."""
    alpha, w = pic.planes[3], pic.w
    sides = {"oben": alpha[:w], "unten": alpha[-w:], "links": alpha[::w], "rechts": alpha[w - 1::w]}
    return tuple(side for side, line in sides.items() if sum(a > 128 for a in line) > len(line) / 50)


def _straight(pic: Picture) -> tuple[str, ...]:
    """Dasselbe für eine fertige Datei: Dort endet das Motiv an genau einer Seite in einer geraden Kante."""
    box, alpha = pic.box(), pic.planes[3]
    if not box or min(box[2] - box[0], box[3] - box[1]) < 16:
        return ()
    x0, y0, x1, y1 = box
    rows = {"oben": y0 + 3, "unten": y1 - 4}
    sides = {side: alpha[y * pic.w + x0:y * pic.w + x1] for side, y in rows.items()}
    sides |= {side: alpha[y0 * pic.w + x:y1 * pic.w:pic.w] for side, x in (("links", x0 + 3), ("rechts", x1 - 4))}
    cut = tuple(side for side, line in sides.items() if sum(a > 128 for a in line) > len(line) / 2)
    return cut if len(cut) == 1 else ()


# ---------------------------------------------------------------- Ergebnis

def report(orders: list[Order], failure: Exception | None, seen: bool) -> str:
    """Was das Sprachmodell erfährt; seen: es bekommt auch die Übersicht zu sehen."""
    done = [o for o in orders if o.result]
    lines = [f"{len(done)} von {len(orders)} Grafiken gemalt und gespeichert:"]
    for i, o in enumerate(orders):
        notes = []
        if o.opaque:
            notes.append("Hintergrund ließ sich nicht entfernen")
        if o.cut:
            notes.append(" und ".join(o.cut) + " angeschnitten")
        if o.endless:
            notes.append(o.endless + " endlos")
        if o.holes:
            notes.append("stellenweise durchsichtig")
        if o.strip:
            notes.append("Boden von der Seite, seine Kante liegt ganz oben")
        if o.result and o.below > 0.08:
            notes.append(f"unter der Figur sind {round(o.below * o.result[1])} Pixel frei")
        if max(o.scale) > 1.04:
            notes.append("gleicher Maßstab wie die Vorlage bei {:.2f}-facher Breite und {:.2f}-facher Höhe".format(
                *o.scale))
        lines.append(f"{i + 1}. {o.name} " + (f"({o.text[:60]}) " if o.source is not None else "") + "– " + (
            ", ".join(["{} × {} Pixel".format(*o.result), *notes]) if o.result else "nicht gemalt"))
    if failure:
        lines.append(f"Danach war Schluss: {failure}")
    if any(o.kind == "freigestellt" for o in done):
        lines.append(f"Freigestellte sind bis auf {MARGIN} Pixel Rand zugeschnitten, der Hintergrund ist durchsichtig. "
                     "Stark verkleinert werden ihre Kanten rau: passend groß bestellen oder mit bilder_bearbeiten "
                     "verkleinern.")
    if len({o.group for o in done if o.kind == "freigestellt"}) < sum(o.kind == "freigestellt" for o in done):
        lines.append("Haltungen derselben Figur haben denselben Ausschnitt und Maßstab – alle gleich groß zeichnen.")
    if any(o.kind == "textur" or o.endless for o in done):
        lines.append("Texturen und endlose Bilder passen lückenlos aneinander: in einer Schleife so oft zeichnen, bis "
                     "die Fläche auch beim Scrollen ganz bedeckt ist, Position und Größe auf ganze Pixel gerundet "
                     "(sonst zeigt sich an den Stößen eine feine Linie).")
    if done:
        lines.append("Öffnet der Nutzer eine Webseite per Doppelklick (file://), sperrt der Browser getImageData und "
                     "WebGL-Texturen für Bilddateien – dort drawImage oder createPattern nehmen.")
    if seen and done:
        lines.append("Die Übersicht zeigt sie auf grauem Grund, links oben die Nummer. Prüfe sie: Was nicht passt, "
                     "bestellst du einzeln noch einmal mit genauerer Beschreibung, eine Haltung mit ihrer Figur als "
                     "vorlage.")
    return "\n".join(lines)


# ---------------------------------------------------------------- Übersicht

GROUND = (112, 112, 120, 255)
_DIGITS = ("75557", "26227", "71747", "71717", "55711", "74717", "74757", "71122", "75757", "75717")  # 3 × 5 Punkte


def sheet(orders: list[Order], target: Path, tile: int = 288) -> Path | None:
    """Alle fertigen Grafiken auf einem Blatt, links oben die Nummer aus der Bestellung (ab 1)."""
    done = [(i + 1, o) for i, o in enumerate(orders) if o.result]
    if not done:
        return None
    columns = next(c for c in range(1, MOST + 1) if c * c >= len(done))
    gap, rows = 12, -(-len(done) // columns)
    out = Picture.plain(columns * (tile + gap) + gap, rows * (tile + gap) + gap, GROUND)
    with tempfile.TemporaryDirectory(prefix="uebersicht-", dir=target.parent) as folder:
        for k, (number, o) in enumerate(done):
            small = Path(folder) / "klein.png"
            images.convert(o.target, small, tile, tile)
            pic = Picture.read(small.read_bytes())
            x, y = gap + k % columns * (tile + gap), gap + k // columns * (tile + gap)
            out.paste(pic, x + (tile - pic.w) // 2, y + (tile - pic.h) // 2)
            out.paste(_label(number), x, y)
    target.write_bytes(out.png())
    return target


def _label(number: int, f: int = 4) -> Picture:
    digits = [_DIGITS[int(d)] for d in str(number)]
    w, h = 4 * len(digits) + 1, 7
    dots = bytearray(w * h)
    for k, digit in enumerate(digits):
        for y, line in enumerate(digit):
            for x in range(3):
                dots[(y + 1) * w + 4 * k + 1 + x] = 255 * (int(line) >> 2 - x & 1)
    return Picture(w, h, [bytes(dots)] * 3 + [b"\xff" * (w * h)]).enlarged(f)
