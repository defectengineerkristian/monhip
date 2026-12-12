"""Videos im Bereich „Medien“: erstes Bild als PNG (für die Galerie) und die Einzelbilder zum Abspielen in Monhip –
beides mit ffmpeg (hoerbuch.find_ffmpeg; wird mit dem Videomodell geladen, falls es fehlt). Tk kann selbst keine Videos
zeigen: ffmpeg liefert die Bilder als PPM in der Größe der Vorschaufläche, die tauscht sie im Takt der Bildrate aus
(etwa 3 ms je Bild bei 960 × 528). Ton spielt Monhip nicht ab – „Öffnen“ zeigt das Video im Player des Systems."""

from i18n import tr

import subprocess
import threading
from pathlib import Path

import hoerbuch
import plattform

MAX_FRAMES = 600        # so viele Bilder werden höchstens zum Abspielen geladen (25 s bei 24 Bildern je Sekunde)


def find_ffmpeg() -> Path | None:
    return hoerbuch.find_ffmpeg()


def _ffmpeg() -> Path:
    exe = find_ffmpeg()
    if not exe:
        raise RuntimeError(tr('ffmpeg fehlt – bitte unter Einstellungen → Medien die Engine herunterladen.'))
    return exe


def _run(args: list[str], timeout: float, stop: threading.Event | None = None) -> bytes:
    """ffmpeg ausführen → seine Ausgabe (stdout). Fehler mit der letzten Zeile von ffmpeg als RuntimeError; stop
    beendet es (dann RuntimeError „Abgebrochen.“)."""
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


def parse_ppm(data: bytes, limit: int = MAX_FRAMES) -> list[bytes]:
    """Hintereinander stehende PPM-Bilder (P6, wie ffmpeg sie mit -f image2pipe -vcodec ppm schreibt) trennen – jedes
    bleibt ein vollständiges PPM, das Tk direkt annimmt."""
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


def fit(width: int, height: int, box_w: int, box_h: int) -> tuple[int, int]:
    """Größe des Videos in der Fläche box_w × box_h (Seitenverhältnis bleibt, nie größer als das Video)."""
    f = min(box_w / max(1, width), box_h / max(1, height), 1.0)
    return max(2, round(width * f)), max(2, round(height * f))
