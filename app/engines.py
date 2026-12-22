"""Gemeinsam für die Programme in server/ (llama.cpp, stable-diffusion.cpp, trellis.cpp, whisper.cpp, audio.cpp, Piper):
finden, auf GitHub suchen, samt Modellen laden, ausführen."""

import re
import subprocess
import threading
from pathlib import Path

import downloads
import plattform
from i18n import tr

_LABELS = {"cuda": "CUDA", "rocm": "ROCm", "vulkan": "Vulkan", "cpu": "CPU", "sycl": "SYCL", "openvino": "OpenVINO",
           "metal": "Metal"}


class Cancelled(RuntimeError):
    """Abgebrochen („Stopp“)."""


# ---------------------------------------------------------------- Installiert?

def kind_rank(kind: str) -> int:
    """Reihenfolge der Arten: CUDA vor ROCm vor Vulkan vor Sonstigen vor CPU."""
    for rank, key in enumerate(("cuda", "rocm", "vulkan")):
        if key in kind:
            return rank
    return 4 if "cpu" in kind else 3


def kind_label(kind: str) -> str:
    """„cuda12“ → „CUDA 12“, „cuda-13.4“ → „CUDA 13.4“, „vulkan“ → „Vulkan“, „cpu“ → „CPU“."""
    m = re.match(r"([a-z]+)-?(.*)$", kind)
    name, version = (m.group(1), m.group(2)) if m else (kind, "")
    return f"{_LABELS.get(name, name)} {version}".strip()


def kind_of(exe: Path | None, folder_re: re.Pattern) -> str:
    """Art einer Fassung aus server/ („cuda12“, „vulkan“ …); "" ohne Programm oder für eines aus dem PATH."""
    m = folder_re.match(exe.parent.name) if exe else None
    return m.group(2) if m else ""


def describe(exe: Path | None, folder_re: re.Pattern, program: str, absent: str, version="b{0}".format) -> str:
    """„stable-diffusion.cpp b1060 (CUDA 12)“; aus dem PATH „sd-server (Pfad)“, ohne Programm absent."""
    m = folder_re.match(exe.parent.name) if exe else None
    if m:
        return f"{program} {version(m.group(1))} ({kind_label(m.group(2))})"
    return f"{exe.stem} ({exe})" if exe else absent


def newest_build(m: re.Match) -> int:
    """Sortierschlüssel für Ordner mit Build-Nummer in Gruppe 1 („sd-b1060-cuda12“): neueste zuerst."""
    return -int(m.group(1))


def find_program(base: Path, folder_re: re.Pattern, exe: str, order=newest_build, kind: str | None = None,
                 usable=None) -> Path | None:
    """exe in base/<Ordner>/: beste Art (kind_rank), darin die neueste Fassung (order); .part/.alt zählen nicht.
    kind: nur diese Art; usable(exe, art) → False überspringt eine Fassung. Ohne Treffer unter Linux das Programm aus
    dem PATH (nicht bei einer bestimmten Art)."""
    found = []
    for path in base.glob(f"*/{exe}") if base.is_dir() else []:
        folder = path.parent.name
        m = folder_re.match(folder)
        if not m or folder.endswith((".part", ".alt")) or kind not in (None, m.group(2)):
            continue
        if usable is None or usable(path, m.group(2)):
            found.append((kind_rank(m.group(2)), order(m), str(path)))
    if found:
        return Path(min(found)[2])
    system = None if plattform.WINDOWS or kind else plattform.which(Path(exe).stem)
    return Path(system) if system else None


# ---------------------------------------------------------------- Herunterladen (Netzwerk, im Thread)

def find_release(url: str, name: str, pick, installed: bool = False, missing: str = ""):
    """Erstes Release der GitHub-Liste, zu dem pick(Release) etwas liefert → dieses Ergebnis. Ohne Treffer oder Netz ein
    Fehler (missing: eigene Meldung), None nur, wenn schon ein Programm da ist (installed)."""
    try:
        releases = downloads.get_json(url)
    except (OSError, ValueError):
        if not installed:
            raise
        releases = []
    for release in releases:
        if not release.get("draft") and (found := pick(release)):
            return found
    if not installed:
        raise RuntimeError(missing or tr('Auf GitHub wurde keine passende Version von {0} gefunden.', name))
    return None


def weights(files) -> list[tuple]:
    """Fehlende der Modelldateien (Ziel, Adresse[, SHA-256]) → [(Name, Adresse, Größe, Ziel[, SHA-256])]."""
    from concurrent.futures import ThreadPoolExecutor
    gone = [f for f in files if not f[0].is_file()]
    if not gone:
        return []
    with ThreadPoolExecutor(min(8, len(gone))) as pool:
        sizes = list(pool.map(lambda f: downloads.head_size(f[1]), gone))
    return [(dest.name, url, size, dest, *sha) for (dest, url, *sha), size in zip(gone, sizes)]


def total_size(p: dict) -> int:
    return sum(f[2] for f in p["program"] + p["weights"])


def install(p: dict, base: Path, exe: str, folder_re: re.Pattern, progress, cancel, done: int = 0,
            check=None) -> int:
    """Lädt, was plan() aufzählt: Programm-Zips nach p["target"] (ältere derselben Art fliegen raus), dann die Modelle
    p["weights"] = [(name, url, größe, ziel[, sha256])] über .part-Dateien (setzt nach Abbruch fort). done = schon
    geladene Bytes; check(p) prüft das Programm, bevor ältere weichen. → geladene Bytes."""
    total = p["size"]
    if p.get("program"):
        base.mkdir(parents=True, exist_ok=True)
        downloads.clean_leftovers(base)
        done = downloads.install_zips(p["program"], p["target"], exe, progress, cancel, done=done, total=total)
    if check:
        check(p)
    if p.get("program"):
        downloads.remove_older(p["target"], folder_re)
    for _name, url, _size, dest, *digest in p.get("weights") or []:
        done = downloads.fetch_one(url, dest, progress, cancel, done, total, sha256=digest[0] if digest else None)
    return done


# ---------------------------------------------------------------- Ausführen

def run(args: list[str], exe: Path, stop: threading.Event, pump, log=None, env: dict | None = None,
        cwd: Path | None = None, stderr=subprocess.STDOUT) -> int:
    """Programm ausführen (blockiert) → Rückgabewert. pump(proc) liest in einem eigenen Thread die Ausgabe; stop beendet
    das Programm sofort (Cancelled)."""
    if log:
        log("> " + plattform.command_line(args) + "\n")
    proc = plattform.popen(args, bound=True, env=env or plattform.program_env(exe), cwd=str(cwd or exe.parent),
                           stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=stderr)
    reader = threading.Thread(target=pump, args=(proc,), daemon=True)
    reader.start()
    while proc.poll() is None:
        if stop.wait(0.1):
            proc.kill()
            proc.wait()
    reader.join(5)
    if not reader.is_alive():
        for pipe in (proc.stdout, proc.stderr):
            if pipe:
                pipe.close()
    if stop.is_set():
        raise Cancelled(tr('Abgebrochen.'))
    return proc.returncode


def reason(lines: list[str]) -> str:
    """Grund aus den letzten Zeilen eines Programms: die letzte, die nach einem Fehler aussieht, sonst die letzte."""
    return next((t for t in reversed(lines) if re.search(r"error|fail|cannot|require|out of memory", t, re.I)),
                lines[-1] if lines else "") or tr('Details unter Einstellungen → Erweitert (Server-Log)')
