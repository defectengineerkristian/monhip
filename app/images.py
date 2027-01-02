"""Bilder: prüfen, umwandeln und verkleinern (Tk kann kein JPG), die Fassung fürs Modell, Zwischenablage und
Bildschirmfoto. Windows über GDI+, sonst Pillow, sips (macOS) oder ImageMagick und die Programme des Desktops."""

import base64
import hashlib
import os
import struct
import subprocess
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path

import filedrop
import gdiplus
import plattform
from documents import Document

SUFFIXES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".bmp": "image/bmp",
            ".gif": "image/gif"}
MAX_BYTES = 30 * 1024 * 1024
MODEL_PIXELS = 2048 * 2048  # mehr verarbeiten die Modelle in llama.cpp nicht
TEMP_DIR = Path(tempfile.gettempdir()) / "Monhip"  # Vorschaubilder/Screenshots vor dem Senden
BROKEN = "Das Bild lässt sich nicht öffnen – Datei beschädigt?"


def is_image(path) -> bool:
    return Path(path).suffix.lower() in SUFFIXES


# ---------------------------------------------------------------- Dateikopf

def _tags(f, start: int) -> dict[int, int]:
    """Zahlen aus dem ersten Verzeichnis einer TIFF-Struktur ab start (TIFF-Datei oder EXIF im JPG)."""
    f.seek(start)
    order = "<" if f.read(4)[:2] == b"II" else ">"
    f.seek(start + struct.unpack(order + "I", f.read(4))[0])
    tags = {}
    for _ in range(struct.unpack(order + "H", f.read(2))[0]):
        tag, kind, _count, value = struct.unpack(order + "HHI4s", f.read(12))
        if kind in (3, 4):  # SHORT, LONG
            tags[tag] = struct.unpack(order + ("H2x" if kind == 3 else "I"), value)[0]
    return tags


def _jpeg_head(f) -> tuple[int, int, int]:
    turn = 1
    f.seek(2)
    while f.read(1) == b"\xff":
        while (kind := f.read(1)) == b"\xff":  # Füllbytes
            pass
        length, at = struct.unpack(">H", f.read(2))[0], f.tell()
        part = f.read(6)
        if kind == b"\xe1" and part == b"Exif\0\0":
            try:
                turn = _tags(f, at + 6).get(0x0112, 1)
            except struct.error:
                pass
        elif 0xC0 <= kind[0] <= 0xCF and kind[0] not in (0xC4, 0xC8, 0xCC):
            h, w = struct.unpack(">HH", part[1:5])
            return w, h, turn if 1 <= turn <= 8 else 1
        f.seek(at + length - 2)
    raise ValueError(BROKEN)


def _head(path: Path) -> tuple[int, int, int]:
    """Gespeicherte Breite und Höhe sowie die Drehung (EXIF, 1 = aufrecht) – ohne das Bild zu entpacken."""
    with open(path, "rb") as f:
        head = f.read(26)
        try:
            if head[:8] == b"\x89PNG\r\n\x1a\n" and head[12:16] == b"IHDR":
                return *struct.unpack(">II", head[16:24]), 1
            if head[:4] == b"GIF8":
                return *struct.unpack("<HH", head[6:10]), 1
            if head[:2] == b"BM":
                w, h = struct.unpack("<ii", head[18:26])
                return abs(w), abs(h), 1
            if head[:2] == b"\xff\xd8":
                return _jpeg_head(f)
            if head[:4] in (b"II*\0", b"MM\0*"):
                tags = _tags(f, 0)
                return tags[0x0100], tags[0x0101], tags.get(0x0112, 1)
        except (struct.error, KeyError, IndexError):
            pass
    raise ValueError(BROKEN)


def size(path: Path) -> tuple[int, int]:
    """Breite und Höhe des aufrechten Bildes."""
    w, h, turn = _head(path)
    return (h, w) if turn >= 5 else (w, h)


def check(path: Path):
    """Bild, das llama.cpp lesen kann (Endung, Größe, Dateikopf)? Sonst ValueError mit verständlichem Text."""
    if not path.is_file():
        raise ValueError(f"{path} ist keine Datei.")
    if not is_image(path):
        raise ValueError("Nur PNG-, JPG-, BMP- und GIF-Bilder können angesehen werden.")
    nbytes = path.stat().st_size
    if nbytes > MAX_BYTES:
        raise ValueError(f"Das Bild ist zu groß ({nbytes / 1024 ** 2:.0f} MB, höchstens "
                         f"{MAX_BYTES // 1024 ** 2} MB).")
    try:
        _head(path)
    except ValueError:
        raise ValueError("Die Datei ist kein lesbares PNG-, JPG-, BMP- oder GIF-Bild.") from None


# ---------------------------------------------------------------- Umwandeln

_CODERS = {".png": "png", ".jpg": "jpeg", ".jpeg": "jpeg", ".bmp": "bmp", ".gif": "gif", ".tif": "tiff",
           ".tiff": "tiff"}
_OPAQUE = (".jpg", ".jpeg", ".bmp")  # ohne Transparenz: weißer Grund


def convert(path: Path, target: Path, max_w: int = 0, max_h: int = 0, turn: int = 0,
            quality: int = 92) -> tuple[int, int]:
    """Aufrechte, um turn Grad (im Uhrzeigersinn) gedrehte Kopie in höchstens max_w × max_h (0: egal), nie vergrößert.
    Das Format bestimmt die Endung von target. → Breite und Höhe der Kopie"""
    target.parent.mkdir(parents=True, exist_ok=True)
    max_w, max_h = max_w or 100_000, max_h or 100_000
    if plattform.WINDOWS:
        return gdiplus.convert(path, target, max_w, max_h, turn, quality)
    image = pillow()
    if image:
        return _with_pillow(image, path, target, max_w, max_h, turn, quality)
    if plattform.MAC and plattform.which("sips"):
        return _with_sips(path, target, max_w, max_h, turn, quality)
    return _with_magick(path, target, max_w, max_h, turn, quality)


def pillow():
    """PIL.Image, wenn Pillow installiert ist, sonst None."""
    try:
        from PIL import Image
        return Image
    except ImportError:
        return None


def _with_pillow(image, path, target, max_w, max_h, turn, quality) -> tuple[int, int]:
    from PIL import ImageOps
    try:
        with image.open(path) as img:
            img = ImageOps.exif_transpose(img)
            img = img.convert("RGBA") if img.mode not in ("RGB", "RGBA") else img.copy()
    except Exception:  # auch DecompressionBombError
        raise ValueError(BROKEN) from None
    if turn % 360:
        img = img.rotate(-turn, expand=True)
    img.thumbnail((max_w, max_h), getattr(image, "Resampling", image).LANCZOS)
    suffix = target.suffix.lower()
    if suffix in _OPAQUE and img.mode == "RGBA":
        flat = image.new("RGB", img.size, "white")
        flat.paste(img, mask=img.getchannel("A"))
        img = flat
    img.save(target, **({"quality": quality, "optimize": True} if _CODERS[suffix] == "jpeg" else {}))
    return img.size


def _program(args: list[str], target: Path) -> tuple[int, int]:
    try:
        subprocess.run(args, capture_output=True, timeout=120, stdin=subprocess.DEVNULL)
        return size(target)
    except (OSError, subprocess.SubprocessError):
        raise ValueError(BROKEN) from None


def _with_sips(path, target, max_w, max_h, turn, quality) -> tuple[int, int]:
    w, h, exif = _head(path)
    turn = (turn + {3: 180, 6: 90, 8: 270}.get(exif, 0)) % 360  # sips beachtet EXIF nicht
    if turn % 180:
        max_w, max_h = max_h, max_w
    f = min(1.0, max_w / w, max_h / h)
    coder = _CODERS[target.suffix.lower()]
    options = ["-s", "formatOptions", str(quality)] if coder == "jpeg" else []
    done = _program(["sips", "-s", "format", coder, *options, "-z", str(max(1, round(h * f))), str(max(1, round(w * f))),
                     str(path), "--out", str(target)], target)
    return _program(["sips", "-r", str(turn), str(target)], target) if turn else done


def _magick_input(path) -> str:
    """Mit festem Format nach der Endung – sonst ginge eine als .png getarnte SVG/MVG/MSL an Decoder, die Dateien lesen
    und Programme starten können."""
    coder = _CODERS.get(Path(path).suffix.lower())
    if not coder:
        raise ValueError("Nur PNG-, JPG-, BMP-, GIF- und TIFF-Bilder.")
    return f"{coder}:{path}[0]"


def _with_magick(path, target, max_w, max_h, turn, quality) -> tuple[int, int]:
    magick = plattform.which("magick", "convert")
    if not magick:
        raise ValueError("Für Bilder ist unter Linux Pillow (Paket python3-pil) oder ImageMagick nötig.")
    suffix = target.suffix.lower()
    options = (["-background", "white", "-flatten"] if suffix in _OPAQUE else []) + (
        ["-quality", str(quality)] if _CODERS[suffix] == "jpeg" else [])
    coder = "png32" if suffix == ".png" else _CODERS[suffix]  # sonst je nach Bild Palette, Graustufen oder 16 Bit
    return _program([magick, _magick_input(path), "-auto-orient", "-rotate", str(turn), "-thumbnail",
                     f"{max_w}x{max_h}>", *options, f"{coder}:{target}"], target)


# ---------------------------------------------------------------- Für Chat und Modell

def for_model(path: Path) -> Path:
    """Fassung für llama.cpp: aufrecht (die Drehung von Handyfotos beachtet es nicht) und nicht größer, als die Modelle
    auflösen – es entpackt jedes Bild bei jeder Anfrage neu. Meist die Datei selbst, sonst eine Kopie in TEMP_DIR."""
    w, h, turn = _head(path)
    f = min(1.0, (MODEL_PIXELS / max(1, w * h)) ** 0.5)
    suffix = path.suffix.lower()
    if turn == 1 and f > 0.8 and suffix != ".bmp":
        return path
    st = path.stat()
    key = hashlib.sha1(f"{path}|{st.st_mtime_ns}|{st.st_size}".encode()).hexdigest()[:10]
    copy = TEMP_DIR / f"{path.stem}-{key}{'.jpg' if _CODERS[suffix] == 'jpeg' else '.png'}"
    if not copy.is_file():
        w, h = size(path)
        new = copy.with_name(f"neu-{os.getpid()}-{threading.get_ident()}-{copy.name}")
        convert(path, new, max(1, int(w * f)), max(1, int(h * f)))
        os.replace(new, copy)
    return copy


def read(path, thumb: Path, px: int) -> Document:
    """Angehängtes Bild: geprüft, mit PNG-Vorschau unter thumb (höchstens px × px) und der Fassung fürs Modell."""
    path = Path(path)
    check(path)
    convert(path, thumb, px, px)
    kind = path.suffix[1:].upper().replace("JPEG", "JPG")
    return Document(path, f"Bild ({kind})", "", image=size(path), thumb=thumb, shown=for_model(path))


_urls: dict[tuple, str] = {}  # (Pfad, Änderungszeit, Größe) → data-URL
_urls_lock = threading.Lock()   # Chat und eigene KI im Raum senden evtl. gleichzeitig
URL_CACHE_CHARS = 64 * 1024 * 1024


def data_url(path: Path) -> str:
    """Bild als data-URL für llama-server, zwischengespeichert: jeder Schritt einer Antwort schickt alle Bilder des
    Verlaufs erneut."""
    st = path.stat()
    key = (str(path), st.st_mtime_ns, st.st_size)
    with _urls_lock:
        url = _urls.get(key)
    if url is None:
        mime = SUFFIXES.get(path.suffix.lower(), "image/png")
        url = f"data:{mime};base64," + base64.b64encode(path.read_bytes()).decode("ascii")
        with _urls_lock:
            _urls[key] = url
            while len(_urls) > 1 and sum(len(u) for u in _urls.values()) > URL_CACHE_CHARS:
                _urls.pop(next(iter(_urls)))  # die ältesten zuerst
    return url


# ---------------------------------------------------------------- Zwischenablage und Bildschirmfoto

def stamped(name: str) -> Path:
    """Neue PNG-Datei in TEMP_DIR mit Datum und Uhrzeit im Namen."""
    TEMP_DIR.mkdir(parents=True, exist_ok=True)
    return TEMP_DIR / datetime.now().strftime(f"{name} %Y-%m-%d %H-%M-%S.png")


def save_clipboard() -> Path | None:
    """Bild aus der Zwischenablage (z. B. Screenshot mit Win+Umschalt+S) als PNG. Nicht im Tk-Thread aufrufen."""
    target = stamped("Screenshot")
    return target if filedrop.clipboard_image(target) else None


def copy_image(path: Path):
    """Bild in die Zwischenablage legen (zum Einfügen in andere Programme). Nicht im Tk-Thread aufrufen."""
    TEMP_DIR.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="kopieren-", dir=TEMP_DIR) as folder:
        png, bmp = Path(path), Path(folder, "bild.bmp")
        if png.suffix.lower() != ".png":
            png = Path(folder, "bild.png")
            convert(path, png)
        if plattform.WINDOWS:
            convert(path, bmp)
        filedrop.set_clipboard_image(png, bmp)


def screenshot() -> tuple[Path, int, int]:
    """Bildschirmfoto des Hauptbildschirms → (PNG, Breite, Höhe)."""
    target = stamped("Bildschirmfoto")
    return target, *(gdiplus.grab(target) if plattform.WINDOWS else _desktop_shot(target))


# Programme für Bildschirmfotos (Wayland erlaubt nur die des Desktops)
_SHOT_WAYLAND = (("grim", ()), ("gnome-screenshot", ("-f",)), ("spectacle", ("-b", "-n", "-o")))
_SHOT_X11 = (("import", ("-window", "root")), ("scrot", ("-o",)), ("maim", ()), ("gnome-screenshot", ("-f",)),
             ("spectacle", ("-b", "-n", "-o")))
_SHOT_MAC = (("screencapture", ("-x",)),)  # eingebaut; -x ohne Auslöseton (fragt einmal nach „Bildschirmaufnahme“)


def _desktop_shot(target: Path) -> tuple[int, int]:
    """Ganzer Bildschirm. X11: Pillow (ImageGrab) oder ein Programm, Wayland: grim, GNOME oder KDE."""
    if pillow() and not plattform.WAYLAND:
        try:
            from PIL import ImageGrab
            shot = ImageGrab.grab()
            shot.save(target, "PNG")
            return shot.size
        except (OSError, ImportError):
            pass
    tools = _SHOT_MAC if plattform.MAC else _SHOT_WAYLAND if plattform.WAYLAND else _SHOT_X11
    for name, args in tools:
        exe = plattform.which(name)
        if not exe:
            continue
        try:
            subprocess.run([exe, *args, str(target)], capture_output=True, timeout=30, stdin=subprocess.DEVNULL)
            return size(target)
        except (OSError, subprocess.SubprocessError, ValueError):
            target.unlink(missing_ok=True)
    names = ", ".join(name for name, _ in tools)
    raise RuntimeError(f"Das Bildschirmfoto konnte nicht aufgenommen werden – dafür braucht es eines dieser "
                       f"Programme: {names}.")


def cleanup_temp(max_age_hours: float = 24):
    """Alte Dateien aus TEMP_DIR entfernen (gesendete Bilder liegen längst im Chat)."""
    limit = time.time() - max_age_hours * 3600
    for f in TEMP_DIR.rglob("*") if TEMP_DIR.is_dir() else []:  # auch teamwork/ (geteilte Bilder)
        try:
            if f.is_file() and f.stat().st_mtime < limit:
                f.unlink()
        except OSError:
            pass
