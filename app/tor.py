"""Tor für „Suchen über Tor“ (web.py). Läuft schon ein Tor – der Tor Browser oder ein Tor-Dienst –, nutzt Monhip ihn.
Sonst bringt Monhip auf Wunsch das offizielle Tor mit: das „Tor Expert Bundle“ von dist.torproject.org (nur das
Programm, kein Browser, etwa 25 MB; Prüfsumme aus der Liste derselben Ausgabe) nach server/tor-b<Version>-expert/.
Das geschieht nur aus dem Programm heraus (Einstellungen → Werkzeuge → „Suchen über“), nie im Installer.

TorProcess startet es im Hintergrund auf einem freien Port nur für Monhip, wartet, bis es mit dem Tor-Netz verbunden
ist („Bootstrapped 100%“), und meldet den Port an web.py. Es endet mit Monhip – auch nach einem Absturz
(__OwningControllerProcess, unter Windows zusätzlich das Job-Objekt). Seine Daten (das Verzeichnis der Tor-Rechner,
damit der nächste Start schneller geht) liegen in tor/."""

from i18n import tr

import os
import platform
import re
import shlex
import subprocess
import threading
import time
from pathlib import Path

import downloads
import llamacpp
import plattform
import web
from backend import _end_with_app, _free_port

DIST_URL = "https://dist.torproject.org/torbrowser/"
SERVER_DIR = llamacpp.SERVER_DIR
DATA_DIR = plattform.DATA_DIR / "tor"
TOR_EXE = plattform.exe("tor")
_FOLDER_RE = re.compile(r"tor-b(\d+)-(.+)$")  # server/tor-b160004-expert
BOOT_TIMEOUT = 180                            # so lange darf das Verbinden mit dem Tor-Netz dauern
VERSIONS_TRIED = 3                            # so viele der neuesten Ausgaben werden nach einem Paket durchsucht
LICENSE = "Tor: BSD-Lizenz (3 Klauseln) – The Tor Project."


def bundle_platform(machine: str | None = None, windows: bool | None = None, mac: bool | None = None) -> str | None:
    """Name des Systems in den Paketnamen („windows-x86_64“, „linux-aarch64“, „macos-aarch64“ …) – None ohne Paket."""
    machine = (platform.machine() if machine is None else machine).lower()
    windows = plattform.WINDOWS if windows is None else windows
    mac = plattform.MAC if mac is None else mac
    arm, x64 = machine in ("arm64", "aarch64"), machine in ("amd64", "x86_64", "x64")
    if windows:  # Windows auf ARM führt die x64-Fassung aus
        return "windows-x86_64" if x64 or arm else "windows-i686" if machine in ("x86", "i386", "i686") else None
    if mac:
        return "macos-aarch64" if arm else "macos-x86_64" if x64 else None
    return "linux-aarch64" if arm else "linux-x86_64" if x64 else None


def find_exe() -> Path | None:
    """Monhips eigenes Tor (server/tor-b…-expert/tor/), sonst eines aus dem PATH (Linux-Paket, Homebrew). Das Paket
    bleibt, wie es ist: Unter Linux und macOS heißen Programm und Ordner beide „tor“ – hochziehen ginge dort nicht."""
    found = []
    for folder in SERVER_DIR.glob("tor-b*-expert") if SERVER_DIR.is_dir() else []:
        m = _FOLDER_RE.fullmatch(folder.name)
        exe = folder / "tor" / TOR_EXE
        if m and exe.is_file():
            found.append((int(m.group(1)), exe))
    if found:
        return max(found)[1]
    system = None if plattform.WINDOWS else plattform.which("tor")
    return Path(system) if system else None


def _own_folder(exe: Path) -> re.Match | None:
    """Versionsordner von Monhips eigenem Tor (server/tor-b…-expert/), None bei einem Tor aus dem System."""
    return _FOLDER_RE.fullmatch(exe.parent.parent.name) if exe.parent.name == "tor" else None


def _build(version: str) -> int:
    """„16.0.4“ → 160004 (Ordnername, neuere Ausgaben größer)."""
    parts = [int(x) for x in version.split(".")[:3]] + [0, 0]
    return parts[0] * 10000 + parts[1] * 100 + parts[2]


def plan() -> dict:
    """Neuestes stabiles Tor für dieses System (Netzwerk – im Thread aufrufen): tag, program = [(name, url, größe,
    sha256)], target, size. Alpha-Ausgaben (z. B. „17.0a1“) zählen nicht."""
    system = bundle_platform()
    if not system:
        raise RuntimeError(tr('Für diesen Prozessor gibt es kein fertiges Tor – bitte Tor selbst installieren.'))
    listing = downloads.get_text(DIST_URL)
    versions = sorted({tuple(int(x) for x in v.split(".")) for v in re.findall(r'href="(\d+(?:\.\d+){1,3})/"', listing)},
                      reverse=True)
    for numbers in versions[:VERSIONS_TRIED]:
        version = ".".join(str(n) for n in numbers)
        name = f"tor-expert-bundle-{system}-{version}.tar.gz"
        sums = downloads.get_text(f"{DIST_URL}{version}/sha256sums-signed-build.txt")
        m = re.search(rf"^([0-9a-f]{{64}})\s+{re.escape(name)}\s*$", sums, re.M)
        if m:
            url = f"{DIST_URL}{version}/{name}"
            size = downloads.head_size(url)
            target = SERVER_DIR / f"tor-b{_build(version)}-expert"
            return {"tag": version, "kind": "expert", "target": target, "program": [(name, url, size, m.group(1))],
                    "size": size, "installed": (target / "tor" / TOR_EXE).is_file()}
    raise RuntimeError(tr('Auf torproject.org wurde kein passendes Tor für dieses System gefunden.'))


def install(p: dict, progress, cancel) -> Path:
    """Lädt plan() (Prüfsumme) und entpackt es nach server/tor-b<Version>-expert/ – wie im Paket: das Programm samt
    Bibliotheken in tor/, die geoip-Dateien in data/. Ältere Fassungen fliegen raus."""
    SERVER_DIR.mkdir(parents=True, exist_ok=True)
    downloads.clean_leftovers(SERVER_DIR)
    downloads.install_zips(p["program"], p["target"], f"tor/{TOR_EXE}", progress, cancel, total=p["size"])
    downloads.remove_older(p["target"], _FOLDER_RE)
    return p["target"] / "tor" / TOR_EXE


def describe() -> str:
    exe = find_exe()
    if not exe:
        return tr('Tor ist noch nicht eingerichtet.')
    m = _own_folder(exe)
    if not m:
        return tr('Tor aus dem System ({0})', exe)
    build = int(m.group(1))
    return f"Tor {build // 10000}.{build // 100 % 100}.{build % 100}"


class TorProcess:
    """Monhips eigenes Tor im Hintergrund. log_cb(zeile) bekommt die Ausgabe (Server-Log)."""

    def __init__(self, log_cb=None):
        self.log_cb = log_cb or (lambda _t: None)
        self.proc: subprocess.Popen | None = None
        self.port: int | None = None
        self._lock = threading.Lock()

    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self, cancel: threading.Event | None = None, timeout: float = BOOT_TIMEOUT) -> int:
        """Tor starten und warten, bis es mit dem Tor-Netz verbunden ist (blockiert – im Thread aufrufen) → Port."""
        with self._lock:
            if self.running() and self.port:
                return self.port
        exe = find_exe()
        if not exe:
            raise RuntimeError(tr('Tor ist noch nicht eingerichtet.'))
        port = _free_port()
        DATA_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)  # Tor verlangt einen privaten Datenordner
        args = [str(exe), "--SocksPort", f"127.0.0.1:{port}", "--DataDirectory", str(DATA_DIR),
                "--Log", "notice stdout", "--ClientOnly", "1",
                "--__OwningControllerProcess", str(os.getpid())]  # endet, sobald Monhip nicht mehr läuft
        for option, name in (("--GeoIPFile", "geoip"), ("--GeoIPv6File", "geoip6")):
            path = exe.parent.parent / "data" / name  # server/tor-b…-expert/data/ neben tor/
            if _own_folder(exe) and path.is_file():
                args += [option, str(path)]
        env = plattform.add_library_dirs(os.environ.copy(), [str(exe.parent)])
        self.log_cb("> " + (subprocess.list2cmdline(args) if plattform.WINDOWS else shlex.join(args)) + "\n")
        proc = plattform.popen(args, bound=True, env=env, cwd=str(exe.parent), stdin=subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        _end_with_app(proc)
        ready, tail = threading.Event(), []

        def pump():
            for raw in proc.stdout:
                line = raw.decode("utf-8", "replace")
                self.log_cb("[tor] " + line)
                tail.append(line.strip())
                del tail[:-5]
                if "Bootstrapped 100%" in line:
                    ready.set()

        threading.Thread(target=pump, daemon=True).start()
        with self._lock:
            self.proc, self.port = proc, port
        deadline = time.time() + timeout
        while not ready.is_set():
            if cancel is not None and cancel.is_set():
                self.stop()
                raise RuntimeError(tr('Abgebrochen.'))
            if proc.poll() is not None:
                self.stop()
                raise RuntimeError(tr('Tor hat sich beendet: {0}', tail[-1] if tail else proc.returncode))
            if time.time() > deadline:
                self.stop()
                raise RuntimeError(tr('Tor hat sich nicht rechtzeitig mit dem Tor-Netz verbunden.'))
            ready.wait(0.25)
        web.set_own_tor(port)
        return port

    def stop(self):
        with self._lock:
            proc, self.proc, self.port = self.proc, None, None
        web.set_own_tor(None)
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(5)
            except subprocess.TimeoutExpired:
                proc.kill()
