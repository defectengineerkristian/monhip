"""Videos im Bereich „Medien“: erstes Bild als PNG (Galerie) und Einzelbilder zum Abspielen, beides mit ffmpeg.
Tk zeigt keine Videos: ffmpeg liefert PPM-Bilder in Größe der Vorschau, die im Takt getauscht werden. Ohne Ton –
„Öffnen“ nutzt den Player des Systems."""

from i18n import tr

import subprocess
import threading
from pathlib import Path

import hoerbuch
import plattform

MAX_FRAMES = 1440  # höchstens so viele Bilder zum Abspielen (60 s bei 24 Bildern/s)
PLAY_BYTES = 600 * 2 ** 20  # … und zusammen höchstens so groß (lange Videos laufen kleiner)


def find_ffmpeg() -> Path | None:
    return hoerbuch.find_ffmpeg()


def _ffmpeg() -> Path:
    exe = find_ffmpeg()
    if not exe:
        raise RuntimeError(tr('ffmpeg fehlt – bitte unter Einstellungen → Medien die Engine herunterladen.'))
    return exe


def _run(args: list[str], timeout: float, stop: threading.Event | None = None) -> bytes:
    """ffmpeg ausführen → stdout. Fehler als RuntimeError mit der letzten Zeile von ffmpeg; stop bricht ab."""
    proc = plattform.popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    watch = None
    if stop is not None:
        def stopper():
            while proc.poll() is None:
                if stop.wait(0.1):
                    proc.kill()
                    return
        watch = threading.Thread(target=stopper, daemon=True)
        watch.start()
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
        raise RuntimeError(tr('ffmpeg hat zu lange gebraucht.')) from None
    if stop is not None and stop.is_set():
        raise RuntimeError(tr('Abgebrochen.'))
    if proc.returncode != 0:
        lines = err.decode("utf-8", "replace").strip().splitlines()
        raise RuntimeError(tr('ffmpeg: {0}', lines[-1] if lines else proc.returncode))
    return out


def poster(video: Path) -> bytes:
    """Erstes Bild des Videos als PNG-Bytes (für die Galerie)."""
    return _run([str(_ffmpeg()), "-hide_banner", "-loglevel", "error", "-i", str(video), "-frames:v", "1",
                 "-f", "image2pipe", "-vcodec", "png", "-"], timeout=60)


def last_frame(video: Path, target: Path) -> Path:
    """Letztes Bild des Videos als PNG nach target (Startbild für „Verlängern“)."""
    _run([str(_ffmpeg()), "-hide_banner", "-loglevel", "error", "-y", "-sseof", "-1", "-i", str(video), "-an",
          "-update", "1", "-vcodec", "png", str(target)], timeout=120)
    if not target.is_file():
        raise RuntimeError(tr('Das letzte Bild des Videos ließ sich nicht holen.'))
    return target


def join(parts: list[Path], target: Path):
    """Videos gleicher Größe und Bildrate ohne Neukodieren verbinden; geht das nicht, einmal neu kodieren (VP8)."""
    listing = target.with_suffix(".txt")
    quote = lambda p: p.resolve().as_posix().replace("'", "'\\''")  # noqa: E731 – Apostroph im Pfad
    listing.write_text("".join(f"file '{quote(p)}'\n" for p in parts), encoding="utf-8")
    base = [str(_ffmpeg()), "-hide_banner", "-loglevel", "error", "-y", "-f", "concat", "-safe", "0",
            "-i", str(listing), "-an"]
    try:
        try:
            _run(base + ["-c", "copy", str(target)], timeout=300)
        except RuntimeError:
            _run(base + ["-c:v", "libvpx", "-b:v", "40M", "-crf", "4", "-quality", "good", str(target)], timeout=1800)
    finally:
        listing.unlink(missing_ok=True)
    if not target.is_file() or not target.stat().st_size:
        raise RuntimeError(tr('Die Videos ließen sich nicht zusammenfügen.'))


def parse_ppm(data: bytes, limit: int = MAX_FRAMES) -> list[bytes]:
    """Hintereinander stehende PPM-Bilder (P6 aus ffmpeg image2pipe) trennen – jedes bleibt ein vollständiges PPM."""
    frames, pos, n = [], 0, len(data)
    while pos < n and len(frames) < limit:
        fields, i = [], pos
        while len(fields) < 4:  # „P6“, Breite, Höhe, Höchstwert – durch Leerraum getrennt
            while i < n and data[i:i + 1].isspace():
                i += 1
            j = i
            while j < n and not data[j:j + 1].isspace():
                j += 1
            if j >= n:
                return frames
            fields.append(data[i:j])
            i = j
        if fields[0] != b"P6":
            raise ValueError("kein PPM")
        w, h, top = int(fields[1]), int(fields[2]), int(fields[3])
        size = w * h * (3 if top < 256 else 6)
        end = i + 1 + size  # genau ein Leerzeichen nach dem Höchstwert
        if end > n:
            return frames
        frames.append(data[pos:end])
        pos = end
    return frames


def frames(video: Path, width: int, height: int, stop: threading.Event | None = None) -> list[bytes]:
    """Alle Bilder des Videos (höchstens MAX_FRAMES), auf width × height verkleinert, als PPM-Bytes."""
    w, h = max(2, width // 2 * 2), max(2, height // 2 * 2)
    out = _run([str(_ffmpeg()), "-hide_banner", "-loglevel", "error", "-i", str(video), "-an",
                "-vf", f"scale={w}:{h}:flags=bicubic", "-frames:v", str(MAX_FRAMES),
                "-f", "image2pipe", "-vcodec", "ppm", "-"], timeout=300, stop=stop)
    return parse_ppm(out)


def fit(width: int, height: int, box_w: int, box_h: int, frames: int = 0) -> tuple[int, int]:
    """Größe des Videos in box_w × box_h (Seitenverhältnis bleibt, nie größer); mit frames so klein, dass alle Bilder
    zusammen höchstens PLAY_BYTES belegen."""
    f = min(box_w / max(1, width), box_h / max(1, height), 1.0)
    if frames:
        f = min(f, (PLAY_BYTES / (3 * min(frames, MAX_FRAMES) * max(1, width * height))) ** 0.5)
    return max(2, round(width * f)), max(2, round(height * f))
