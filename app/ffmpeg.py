"""ffmpeg (LGPL) für Videos und Hörbücher: aus server/ffmpeg-b<Version>-lgpl/ bzw. dem PATH, sonst von GitHub."""

import platform
import re
import shutil
import subprocess
import threading
from pathlib import Path

import downloads
import engines
import llamacpp
import plattform
from i18n import tr

RELEASE_URL = "https://api.github.com/repos/FFmpeg-Builds/FFmpeg-Builds/releases/tags/latest"
EXE = plattform.exe("ffmpeg")
_FOLDER_RE = re.compile(r"ffmpeg-b(\d+)-(.+)$")  # server/ffmpeg-b900-lgpl


def find() -> Path | None:
    exe = engines.find_program(llamacpp.SERVER_DIR, _FOLDER_RE, EXE, kind="lgpl") or plattform.which("ffmpeg")
    return Path(exe) if exe else None


def offer() -> tuple[tuple, Path]:
    """Neuestes ffmpeg auf GitHub (Netzwerk, im Thread) → ((Name, Adresse, Größe, SHA-256), Zielordner)."""
    if plattform.MAC:
        raise RuntimeError(tr('ffmpeg fehlt – unter macOS bitte mit Homebrew installieren: brew install ffmpeg'))
    arch = "linuxarm64" if platform.machine().lower() in ("aarch64", "arm64") else "linux64"
    system, ending = ("win64", "zip") if plattform.WINDOWS else (arch, "tar.xz")
    pattern = re.compile(rf"ffmpeg-n(\d+)\.(\d+)-latest-{system}-lgpl-[\d.]+\.{re.escape(ending)}$")
    found = {(int(m.group(1)), int(m.group(2))): a for a in downloads.get_json(RELEASE_URL).get("assets", [])
             if (m := pattern.search(a["name"]))}
    if not found:
        raise RuntimeError(tr('ffmpeg wurde auf GitHub nicht gefunden – unter Linux: sudo apt install ffmpeg'))
    major, minor = max(found)
    return downloads.asset_file(found[major, minor]), llamacpp.SERVER_DIR / f"ffmpeg-b{major * 100 + minor}-lgpl"


def install(file: tuple, target: Path, progress, cancel, done: int = 0, total: int = 0) -> int:
    """Lädt, was offer() liefert; vom Paket bleiben nur Programm und Lizenz. → geladene Bytes"""
    target.parent.mkdir(parents=True, exist_ok=True)
    done = downloads.install_zips([file], target, EXE, progress, cancel, done=done, total=total)
    for f in target.iterdir():
        if f.name not in (EXE, "LICENSE.txt", "LICENSE"):
            shutil.rmtree(f, ignore_errors=True) if f.is_dir() else f.unlink(missing_ok=True)
    return done


def concat(files: list[Path], listing: Path) -> list[str]:
    """Argumente, mit denen ffmpeg files hintereinander liest; die Liste dafür kommt nach listing."""
    quote = lambda p: p.resolve().as_posix().replace("'", "'\\''")  # noqa: E731 – Apostroph im Pfad
    listing.write_text("".join(f"file '{quote(p)}'\n" for p in files), encoding="utf-8")
    return ["-y", "-f", "concat", "-safe", "0", "-i", str(listing)]


def run(args: list[str], timeout: float, stop: threading.Event | None = None) -> bytes:
    """ffmpeg ausführen → stdout. Fehler als RuntimeError mit seiner letzten Zeile; stop beendet es (engines.Cancelled)."""
    exe = find()
    if not exe:
        raise RuntimeError(tr('ffmpeg fehlt – bitte unter Einstellungen → Medien die Engine herunterladen.'))
    proc = plattform.popen([str(exe), "-hide_banner", "-loglevel", "error", *args], bound=True,
                           stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def watch():
        while proc.poll() is None:
            if stop.wait(0.1):
                proc.kill()
                return

    if stop is not None:
        threading.Thread(target=watch, daemon=True).start()
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
        raise RuntimeError(tr('ffmpeg hat zu lange gebraucht.')) from None
    if stop is not None and stop.is_set():
        raise engines.Cancelled(tr('Abgebrochen.'))
    if proc.returncode != 0:
        lines = err.decode("utf-8", "replace").strip().splitlines()
        raise RuntimeError(tr('ffmpeg: {0}', lines[-1] if lines else proc.returncode))
    return out
