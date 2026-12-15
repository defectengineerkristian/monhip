"""Bilder für Modelle mit Bildverständnis: prüfen, Vorschau, data-URL, Zwischenablage, Bildschirmfoto. Tk kann kein
JPG – unter Windows hilft PowerShell/System.Drawing, unter Linux Pillow bzw. ImageMagick und die
Bildschirmfoto-Programme des Desktops."""

import base64
import os
import re
import struct
import subprocess
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path

import plattform
from documents import Document

SUFFIXES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".bmp": "image/bmp",
            ".gif": "image/gif"}
_MAGIC = (b"\x89PNG", b"\xff\xd8", b"BM", b"GIF8")
MAX_BYTES = 30 * 1024 * 1024
TEMP_DIR = Path(tempfile.gettempdir()) / "Monhip"  # Vorschaubilder/Screenshots vor dem Senden
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def is_image(path) -> bool:
    return Path(path).suffix.lower() in SUFFIXES


_MAGICK_CODERS = {".png": "png", ".jpg": "jpeg", ".jpeg": "jpeg", ".bmp": "bmp", ".gif": "gif"}


def _magick_input(path) -> str:
    """ImageMagick-Eingabe mit festem Format nach der Endung – sonst ginge eine als .png getarnte SVG/MVG/MSL an
    Decoder, die Dateien lesen und Programme starten können."""
    coder = _MAGICK_CODERS.get(Path(path).suffix.lower())
    if not coder:
        raise ValueError("Nur PNG-, JPG-, BMP- und GIF-Bilder.")
    return f"{coder}:{path}[0]"


def _ps_str(path: Path) -> str:
    return plattform.ps_quote(path)  # PowerShell-Zeichenkette in einfachen Anführungszeichen


def powershell(script: str) -> str:
    """PowerShell-Skript ausführen (ohne Fenster) und die Ausgabe zurückgeben; bei Fehlern leer."""
    try:
        # PowerShell schreibt in der OEM-Codepage (Umlaute in Fehlermeldungen)
        r = subprocess.run(["powershell", "-NoProfile", "-STA", "-Command", script], capture_output=True,
                           encoding=plattform.CONSOLE_ENCODING, errors="replace", timeout=60, creationflags=_NO_WINDOW)
        return r.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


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
    with open(path, "rb") as f:
        if not f.read(4).startswith(_MAGIC):
            raise ValueError("Die Datei ist kein lesbares PNG-, JPG-, BMP- oder GIF-Bild.")


def read(path, thumb: Path, size: int) -> Document:
    """Prüft ein Bild und legt unter thumb eine PNG-Vorschau an (höchstens size × size). → Document mit image =
    (Breite, Höhe)."""
    path = Path(path)
    check(path)
    thumb.parent.mkdir(parents=True, exist_ok=True)
    if not plattform.WINDOWS:
        w, h = _thumbnail(path, thumb, size)
        kind = "Bild (" + {".jpeg": "JPG"}.get(path.suffix.lower(), path.suffix[1:].upper()) + ")"
        return Document(path, kind, "", image=(w, h), thumb=thumb)
    out = powershell(f"""
Add-Type -AssemblyName System.Drawing
$img = [System.Drawing.Image]::FromFile({_ps_str(path)})
try {{
  $w = $img.Width; $h = $img.Height
  $f = [Math]::Min(1.0, [Math]::Min({size} / $w, {size} / $h))
  $tw = [Math]::Max(1, [int]($w * $f)); $th = [Math]::Max(1, [int]($h * $f))
  $bmp = New-Object System.Drawing.Bitmap $tw, $th
  $g = [System.Drawing.Graphics]::FromImage($bmp)
  $g.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
  $g.DrawImage($img, 0, 0, $tw, $th)
  $bmp.Save({_ps_str(thumb)}, [System.Drawing.Imaging.ImageFormat]::Png)
  $g.Dispose(); $bmp.Dispose()
  "$w $h"
}} finally {{ $img.Dispose() }}""")
    try:
        w, h = (int(x) for x in out.split()[-2:])
    except ValueError:
        raise ValueError("Das Bild lässt sich nicht öffnen – Datei beschädigt?") from None
    kind = "Bild (" + {".jpeg": "JPG"}.get(path.suffix.lower(), path.suffix[1:].upper()) + ")"
    return Document(path, kind, "", image=(w, h), thumb=thumb)


def fit(path: Path, target: Path, max_w: int, max_h: int) -> tuple[int, int]:
    """Verkleinerte Kopie als PNG in max_w × max_h (nie vergrößert, gute Qualität – Tk kann nur grob verkleinern).
    → (Breite, Höhe)"""
    target.parent.mkdir(parents=True, exist_ok=True)
    if not plattform.WINDOWS:
        image = pillow()
        if image:
            with image.open(path) as img:
                small = img.convert("RGBA") if img.mode not in ("RGB", "RGBA") else img.copy()
            small.thumbnail((max_w, max_h), getattr(image, "Resampling", image).LANCZOS)
            small.save(target, "PNG")
            return small.size
        if plattform.MAC and plattform.which("sips"):
            return _sips_png(path, target, max_w, max_h)
        magick = plattform.which("magick", "convert")
        if not magick:
            raise ValueError("Für Bilder braucht Monhip unter Linux Pillow (Paket python3-pil) oder ImageMagick.")
        subprocess.run([magick, _magick_input(path), "-thumbnail", f"{max_w}x{max_h}>", f"png:{target}"],
                       capture_output=True, timeout=60, stdin=subprocess.DEVNULL)
        return png_size(target)
    size = fit_many([(path, target, max_w, max_h)])[0]
    if size is None:
        raise ValueError("Das Bild lässt sich nicht öffnen – Datei beschädigt?")
    return size


def fit_many(jobs: list[tuple[Path, Path, int, int]]) -> list[tuple[int, int] | None]:
    """fit() für viele Bilder [(Quelle, Ziel, max_w, max_h)] → je (Breite, Höhe) oder None. Unter Windows in einer
    einzigen PowerShell – jeder Start kostet etwa 0,3 s."""
    if not plattform.WINDOWS:
        out = []
        for path, target, max_w, max_h in jobs:
            try:
                out.append(fit(path, target, max_w, max_h))
            except (OSError, ValueError, subprocess.SubprocessError):
                out.append(None)
        return out
    if not jobs:
        return []
    for _, target, _, _ in jobs:
        target.parent.mkdir(parents=True, exist_ok=True)
    arr = lambda values: "@(" + ", ".join(values) + ")"
    out = powershell(f"""
Add-Type -AssemblyName System.Drawing
$src = {arr(_ps_str(j[0]) for j in jobs)}
$dst = {arr(_ps_str(j[1]) for j in jobs)}
$mw = {arr(str(int(j[2])) for j in jobs)}
$mh = {arr(str(int(j[3])) for j in jobs)}
for ($i = 0; $i -lt $src.Count; $i++) {{
  try {{
    $img = [System.Drawing.Image]::FromFile($src[$i])
    try {{
      $f = [Math]::Min(1.0, [Math]::Min($mw[$i] / $img.Width, $mh[$i] / $img.Height))
      $tw = [Math]::Max(1, [int]($img.Width * $f)); $th = [Math]::Max(1, [int]($img.Height * $f))
      $bmp = New-Object System.Drawing.Bitmap $tw, $th
      $g = [System.Drawing.Graphics]::FromImage($bmp)
      $g.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
      $g.PixelOffsetMode = [System.Drawing.Drawing2D.PixelOffsetMode]::HighQuality
      $g.DrawImage($img, 0, 0, $tw, $th)
      $bmp.Save($dst[$i], [System.Drawing.Imaging.ImageFormat]::Png)
      $g.Dispose(); $bmp.Dispose()
      "$i $tw $th"
    }} finally {{ $img.Dispose() }}
  }} catch {{ "$i -" }}
}}""")
    sizes: list[tuple[int, int] | None] = [None] * len(jobs)
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 3 and all(x.isdigit() for x in parts) and int(parts[0]) < len(jobs):
            sizes[int(parts[0])] = (int(parts[1]), int(parts[2]))
    return sizes


def copy_image(path: Path):
    """Bild in die Zwischenablage legen (zum Einfügen in andere Programme). Nicht im Tk-Thread aufrufen."""
    if plattform.MAC:
        _copy_image_mac(Path(path))
        return
    if not plattform.WINDOWS:
        if plattform.WAYLAND and plattform.which("wl-copy"):
            tool = ["wl-copy", "--type", "image/png"]
        elif plattform.which("xclip"):
            tool = ["xclip", "-selection", "clipboard", "-t", "image/png", "-i"]
        else:
            raise OSError("wl-copy oder xclip fehlt – bitte installieren (Paket wl-clipboard bzw. xclip).")
        # beide bleiben im Hintergrund, bis jemand anderes kopiert – nicht auf sie warten
        subprocess.run(tool, input=Path(path).read_bytes(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=10)
        return
    out = powershell(f"""
Add-Type -AssemblyName System.Windows.Forms, System.Drawing
$img = [System.Drawing.Image]::FromFile({_ps_str(path)})
try {{ [System.Windows.Forms.Clipboard]::SetImage($img); 'ok' }} finally {{ $img.Dispose() }}""")
    if not out.endswith("ok"):
        raise OSError("Das Bild konnte nicht in die Zwischenablage gelegt werden.")


# macOS: Bild (PNG) in die Zwischenablage – der Pfad als Argument, nie im Skripttext
_MAC_CLIPBOARD = ("on run argv", "set the clipboard to (read (POSIX file (item 1 of argv)) as «class PNGf»)", "end run")


def _copy_image_mac(path: Path):
    png, tmp = path, None
    if path.suffix.lower() != ".png":  # die Zwischenablage bekommt PNG – andere Formate erst umwandeln
        TEMP_DIR.mkdir(parents=True, exist_ok=True)
        tmp = png = TEMP_DIR / f"zwischenablage-{os.getpid()}.png"
        _sips_png(path, png, 100000, 100000)
    try:
        r = subprocess.run(["osascript", *(a for line in _MAC_CLIPBOARD for a in ("-e", line)), str(png)],
                           capture_output=True, stdin=subprocess.DEVNULL, timeout=30)
    finally:
        if tmp:
            tmp.unlink(missing_ok=True)
    if r.returncode != 0:
        raise OSError("Das Bild konnte nicht in die Zwischenablage gelegt werden.")


def _sips_size(path: Path) -> tuple[int, int]:
    """macOS: Breite und Höhe eines Bildes über sips (eingebaut)."""
    r = subprocess.run(["sips", "-g", "pixelWidth", "-g", "pixelHeight", str(path)], capture_output=True, text=True,
                       timeout=60, stdin=subprocess.DEVNULL)
    w, h = re.search(r"pixelWidth:\s*(\d+)", r.stdout), re.search(r"pixelHeight:\s*(\d+)", r.stdout)
    if r.returncode != 0 or not w or not h:
        raise ValueError("Das Bild lässt sich nicht öffnen – Datei beschädigt?")
    return int(w.group(1)), int(h.group(1))


def _sips_png(path: Path, target: Path, max_w: int, max_h: int) -> tuple[int, int]:
    """macOS ohne Pillow: verkleinerte PNG-Kopie mit sips (nie vergrößert) → (Breite, Höhe) der Kopie."""
    w, h = _sips_size(path)
    f = min(1.0, max_w / max(1, w), max_h / max(1, h))
    tw, th = max(1, round(w * f)), max(1, round(h * f))
    target.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["sips", "-s", "format", "png", "-z", str(th), str(tw), str(path), "--out", str(target)],
                   capture_output=True, timeout=120, stdin=subprocess.DEVNULL)
    if not target.is_file():
        raise ValueError("Das Bild lässt sich nicht öffnen – Datei beschädigt?")
    return png_size(target)


def pillow():
    """PIL.Image, wenn Pillow installiert ist (unter Linux für Vorschau und Bildbearbeitung), sonst None."""
    try:
        from PIL import Image
        return Image
    except ImportError:
        return None


def _thumbnail(path: Path, thumb: Path, size: int) -> tuple[int, int]:
    """Linux: PNG-Vorschau (höchstens size × size, nie vergrößert) mit Pillow, sonst ImageMagick → (Breite, Höhe)."""
    image = pillow()
    if image:
        try:
            with image.open(path) as img:
                w, h = img.size
                small = img.convert("RGBA") if img.mode not in ("RGB", "RGBA", "L", "LA") else img.copy()
            small.thumbnail((size, size), getattr(image, "Resampling", image).LANCZOS)
            small.save(thumb, "PNG")
            return w, h
        except (OSError, ValueError, image.DecompressionBombError):
            raise ValueError("Das Bild lässt sich nicht öffnen – Datei beschädigt?") from None
    if plattform.MAC and plattform.which("sips"):  # macOS ohne Pillow: sips ist eingebaut
        try:
            size_before = _sips_size(path)
            _sips_png(path, thumb, size, size)
            return size_before
        except (OSError, subprocess.SubprocessError):
            raise ValueError("Das Bild lässt sich nicht öffnen – Datei beschädigt?") from None
    magick = plattform.which("magick", "convert")
    if not magick:
        raise ValueError("Für Bilder braucht Monhip unter Linux Pillow (Paket python3-pil) oder ImageMagick.")
    try:
        r = subprocess.run([magick, _magick_input(path), "-format", "%w %h\n", "-write", "info:-", "-thumbnail",
                            f"{size}x{size}>", f"png:{thumb}"], capture_output=True, text=True, timeout=60,
                           stdin=subprocess.DEVNULL)
        w, h = (int(x) for x in r.stdout.split()[:2])
    except (OSError, subprocess.SubprocessError, ValueError):
        raise ValueError("Das Bild lässt sich nicht öffnen – Datei beschädigt?") from None
    if not thumb.is_file():
        raise ValueError("Das Bild lässt sich nicht öffnen – Datei beschädigt?")
    return w, h


def png_size(path: Path) -> tuple[int, int]:
    """Breite und Höhe aus dem Kopf einer PNG-Datei (IHDR) – ohne sie ganz zu lesen."""
    with open(path, "rb") as f:
        head = f.read(24)
    if head[:8] != b"\x89PNG\r\n\x1a\n" or head[12:16] != b"IHDR":
        raise ValueError("kein PNG")
    return struct.unpack(">II", head[16:24])


def cleanup_temp(max_age_hours: float = 24):
    """Alte Vorschaubilder/Screenshots aus TEMP_DIR entfernen (gesendete Bilder liegen längst im Chat)."""
    limit = time.time() - max_age_hours * 3600
    for f in TEMP_DIR.rglob("*") if TEMP_DIR.is_dir() else []:  # auch teamwork/ (geteilte Bilder)
        try:
            if f.is_file() and f.stat().st_mtime < limit:
                f.unlink()
        except OSError:
            pass


_urls: dict[tuple, str] = {}  # (Pfad, Änderungszeit, Größe) → data-URL
_urls_lock = threading.Lock()   # Chat und eigene KI im Raum senden evtl. gleichzeitig
URL_CACHE_CHARS = 64 * 1024 * 1024


def data_url(path: Path) -> str:
    """Bild als data-URL für llama-server (image_url), zwischengespeichert: jeder Schritt einer Antwort schickt alle
    Bilder des Verlaufs erneut."""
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


def screenshot() -> tuple[Path, int, int]:
    """Bildschirmfoto des Hauptbildschirms als PNG in TEMP_DIR → (Pfad, Breite, Höhe). SetProcessDPIAware, sonst nimmt
    PowerShell bei Skalierung nur einen Ausschnitt auf."""
    TEMP_DIR.mkdir(parents=True, exist_ok=True)
    target = TEMP_DIR / datetime.now().strftime("Bildschirmfoto %Y-%m-%d %H-%M-%S.png")
    if not plattform.WINDOWS:
        return _screenshot_linux(target)
    out = powershell(f"""
Add-Type -AssemblyName System.Windows.Forms, System.Drawing
Add-Type 'using System.Runtime.InteropServices; public class Dpi {{ [DllImport("user32.dll")] public static extern bool SetProcessDPIAware(); }}'
[Dpi]::SetProcessDPIAware() | Out-Null
$r = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds
$b = New-Object System.Drawing.Bitmap $r.Width, $r.Height
$g = [System.Drawing.Graphics]::FromImage($b)
$g.CopyFromScreen($r.Left, $r.Top, 0, 0, $b.Size)
$b.Save({_ps_str(target)}, [System.Drawing.Imaging.ImageFormat]::Png)
$g.Dispose(); $b.Dispose()
"$($r.Width) $($r.Height)\"""")
    try:
        w, h = (int(x) for x in out.split()[-2:])
    except ValueError:
        raise RuntimeError("Das Bildschirmfoto konnte nicht aufgenommen werden.") from None
    return target, w, h


# Linux: Programme für Bildschirmfotos (Wayland erlaubt nur die des Desktops)
_SHOT_WAYLAND = (("grim", ()), ("gnome-screenshot", ("-f",)), ("spectacle", ("-b", "-n", "-o")))
_SHOT_X11 = (("import", ("-window", "root")), ("scrot", ("-o",)), ("maim", ()), ("gnome-screenshot", ("-f",)),
             ("spectacle", ("-b", "-n", "-o")))
_SHOT_MAC = (("screencapture", ("-x",)),)  # eingebaut; -x ohne Auslöseton (fragt einmal nach „Bildschirmaufnahme“)


def _screenshot_linux(target: Path) -> tuple[Path, int, int]:
    """Ganzer Bildschirm als PNG. X11: Pillow (ImageGrab) oder ein Programm, Wayland: grim, GNOME oder KDE."""
    image = None if plattform.WAYLAND else pillow()
    if image:
        try:
            from PIL import ImageGrab
            shot = ImageGrab.grab()
            shot.save(target, "PNG")
            return target, shot.width, shot.height
        except (OSError, ImportError):
            pass
    tools = _SHOT_MAC if plattform.MAC else _SHOT_WAYLAND if plattform.WAYLAND else _SHOT_X11
    for name, args in tools:
        exe = plattform.which(name)
        if not exe:
            continue
        try:
            subprocess.run([exe, *args, str(target)], capture_output=True, timeout=30, stdin=subprocess.DEVNULL)
            w, h = png_size(target)
            return target, w, h
        except (OSError, subprocess.SubprocessError, ValueError):
            target.unlink(missing_ok=True)
    names = ", ".join(name for name, _ in tools)
    raise RuntimeError(f"Das Bildschirmfoto konnte nicht aufgenommen werden – dafür braucht es eines dieser "
                       f"Programme: {names}.")


def save_clipboard() -> Path | None:
    """Bild aus der Zwischenablage (z. B. Screenshot mit Win+Umschalt+S) als PNG speichern."""
    TEMP_DIR.mkdir(parents=True, exist_ok=True)
    target = TEMP_DIR / datetime.now().strftime("Screenshot %Y-%m-%d %H-%M-%S.png")
    if not plattform.WINDOWS:
        import filedrop
        data = filedrop.clipboard_image_png()
        if not data:
            return None
        target.write_bytes(data)
        return target
    out = powershell(f"""
Add-Type -AssemblyName System.Windows.Forms, System.Drawing
$img = [System.Windows.Forms.Clipboard]::GetImage()
if ($img) {{ $img.Save({_ps_str(target)}, [System.Drawing.Imaging.ImageFormat]::Png); $img.Dispose(); 'ok' }}""")
    return target if out.endswith("ok") and target.is_file() else None
