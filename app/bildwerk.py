"""Viele Bilder auf einmal bearbeiten (Werkzeug bilder_bearbeiten): verkleinern, umwandeln, drehen – Ergebnisse in einen
eigenen Ordner."""

import fnmatch
import os
from pathlib import Path

import images
from fehler import ToolError
from i18n import tr
from speicher import size_text

SUFFIXES = {".png", ".jpg", ".jpeg", ".bmp", ".gif", ".tif", ".tiff"}
FORMATS = {"jpg": ".jpg", "jpeg": ".jpg", "png": ".png", "bmp": ".bmp", "gif": ".gif", "tif": ".tif",
           "tiff": ".tif"}
MAX_IMAGES = 500


def is_image(p: Path) -> bool:
    return p.is_file() and p.suffix.lower() in SUFFIXES


def collect(items, resolve) -> list[Path]:
    """Bilder aus Dateien, Ordnern (ohne Unterordner) und Mustern wie 'Urlaub/*.jpg'; resolve(pfad) → Path in einem
    freigegebenen Ordner."""
    items = [items] if isinstance(items, str) else list(items or [])
    if not items:
        raise ToolError("dateien ist leer – Bilder, Ordner oder Muster wie 'Fotos/*.jpg' angeben.")
    found, seen = [], set()
    for item in items:
        raw = str(item).strip().strip('"')
        if any(c in raw for c in "*?["):
            folder, pattern = os.path.split(raw)
            base = resolve(folder or ".")
            hits = [p for p in base.iterdir() if is_image(p) and fnmatch.fnmatch(p.name.lower(), pattern.lower())]
        else:
            p = resolve(raw)
            if p.is_dir():
                hits = [c for c in p.iterdir() if is_image(c)]
            elif is_image(p):
                hits = [p]
            elif p.exists():
                raise ToolError(f"{p.name} ist kein unterstütztes Bild (PNG, JPG, BMP, GIF, TIFF; kein HEIC/WebP).")
            else:
                raise ToolError(f"{p} gibt es nicht.")
        for h in sorted(hits, key=lambda x: x.name.lower()):
            if os.path.normcase(str(h)) not in seen:
                seen.add(os.path.normcase(str(h)))
                found.append(h)
    if not found:
        raise ToolError("Keine Bilder gefunden (unterstützt: PNG, JPG, BMP, GIF, TIFF).")
    if len(found) > MAX_IMAGES:
        raise ToolError(f"{len(found)} Bilder – höchstens {MAX_IMAGES} je Aufruf.")
    return found


def options(max_kante=None, format="", qualitaet=None, drehen=None) -> dict:
    """Geprüfte Einstellungen; mindestens eine Änderung muss dabei sein."""
    fmt = str(format or "").strip().lower().lstrip(".")
    if fmt and fmt not in FORMATS:
        raise ToolError(f"Format '{format}' gibt es nicht – möglich: jpg, png, bmp, gif, tif.")
    try:
        edge = int(max_kante) if max_kante not in (None, "", 0, "0") else 0
        quality = int(qualitaet) if qualitaet not in (None, "") else 85
        turn = int(drehen) if drehen not in (None, "") else 0
    except (TypeError, ValueError):
        raise ToolError("max_kante, qualitaet und drehen müssen Zahlen sein.") from None
    if edge and not 16 <= edge <= 20000:
        raise ToolError("max_kante zwischen 16 und 20000 Pixeln.")
    if not 1 <= quality <= 100:
        raise ToolError("qualitaet zwischen 1 und 100.")
    if turn % 360 not in (0, 90, 180, 270):
        raise ToolError("drehen nur um 90, 180 oder 270 Grad.")
    if not (edge or fmt or turn % 360 or qualitaet not in (None, "")):
        raise ToolError("Nichts zu tun – max_kante, format, qualitaet oder drehen angeben.")
    return {"max": edge, "fmt": FORMATS.get(fmt, ""), "q": quality, "turn": turn % 360}


def describe(opts: dict) -> str:
    """Für den Bestätigungsdialog (in der Sprache der Oberfläche)."""
    parts = []
    if opts["max"]:
        parts.append(tr('längste Seite höchstens {0} Pixel', opts['max']))
    if opts["fmt"]:
        parts.append(tr('als {0} speichern', opts['fmt'][1:].upper()))
    if opts["turn"]:
        parts.append(tr('um {0}° im Uhrzeigersinn drehen', opts['turn']))
    parts.append(tr('JPG-Qualität {0}', opts['q']))
    return ", ".join(parts)


def plan(files: list[Path], target: Path, opts: dict) -> list[tuple[Path, Path]]:
    """[(Original, Ergebnis)] – Ergebnisnamen ohne Überschreiben: 'bild.jpg', sonst 'bild (2).jpg' …"""
    jobs, taken = [], set()
    for src in files:
        suffix = opts["fmt"] or (".jpg" if src.suffix.lower() == ".jpeg" else src.suffix.lower())
        n, dst = 1, target / (src.stem + suffix)
        while dst.exists() or os.path.normcase(str(dst)) in taken:
            n += 1
            dst = target / f"{src.stem} ({n}){suffix}"
        taken.add(os.path.normcase(str(dst)))
        jobs.append((src, dst))
    return jobs


def run(jobs, opts: dict, stop=None) -> tuple[list[tuple[Path, Path, str]], list[str]]:
    """→ ([(Original, Ergebnis, 'B×H')], Fehler). „Stopp“ bricht zwischen zwei Bildern ab."""
    done, errors = [], []
    for src, dst in jobs:
        if stop is not None and stop.is_set():
            errors.append("Vom Nutzer gestoppt.")
            break
        try:
            w, h = images.convert(src, dst, opts["max"], opts["max"], opts["turn"], opts["q"])
            done.append((src, dst, f"{w}×{h}"))
        except (OSError, ValueError) as e:
            dst.unlink(missing_ok=True)
            errors.append(f"{src.name}: {e}")
    return done, errors


def summary(done, errors, target: Path) -> str:
    def size(paths):
        return sum(p.stat().st_size for p in paths if p.exists())
    before, after = size(s for s, _, _ in done), size(d for _, d, _ in done)
    lines = [f"{len(done)} Bilder bearbeitet → {target}"]
    if done:
        lines[0] += f" (vorher {size_text(before)}, jetzt {size_text(after)})"
        lines += [f"  {d.name}  {dims}" for _, d, dims in done[:10]]
        if len(done) > 10:
            lines.append(f"  …und {len(done) - 10} weitere")
    if errors:
        lines.append(f"{len(errors)} Fehler:")
        lines += [f"  {e}" for e in errors[:10]]
    return "\n".join(lines)
