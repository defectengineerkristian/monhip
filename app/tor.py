"""Tor für „Suchen über Tor“ (web.py). Läuft schon ein Tor (Tor Browser, Tor-Dienst), nutzt Monhip es; sonst lädt es auf
Wunsch das offizielle „Tor Expert Bundle“ (mit Prüfsumme) nach server/tor-b<Version>-expert/ – nur aus dem Programm, nie
im Installer. Es endet mit Monhip, auch nach einem Absturz. Daten liegen in tor/. Proxy bringt den Browser der
Seitenleiste zu Tor."""

import os
import platform
import re
import secrets
import socket
import subprocess
import threading
import time
from pathlib import Path

import downloads
import engines
import llamacpp
import plattform
import web
from backend import _free_port
from i18n import tr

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
    """Monhips eigenes Tor (server/tor-b…-expert/tor/), sonst eines aus dem PATH. Das Paket bleibt, wie es ist: unter
    Linux und macOS heißen Programm und Ordner beide „tor“."""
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
    """„16.0.4“ → 160004"""
    parts = [int(x) for x in version.split(".")[:3]] + [0, 0]
    return parts[0] * 10000 + parts[1] * 100 + parts[2]


def plan() -> dict:
    """Neuestes stabiles Tor für dieses System (Netzwerk, im Thread)."""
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
                    "size": size}
    raise RuntimeError(tr('Auf torproject.org wurde kein passendes Tor für dieses System gefunden.'))


def install(p: dict, progress, cancel) -> Path:
    """Programm samt Bibliotheken nach tor/, geoip nach data/."""
    engines.install(p, SERVER_DIR, f"tor/{TOR_EXE}", _FOLDER_RE, progress, cancel)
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
    """log_cb(zeile) bekommt die Ausgabe (Server-Log)."""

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
        self.log_cb("> " + plattform.command_line(args) + "\n")
        proc = plattform.popen(args, bound=True, env=plattform.program_env(exe), cwd=str(exe.parent),
                               stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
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
        plattform.end(proc)


class Proxy:
    """SOCKS5 auf diesem Rechner für den Browser der Seitenleiste: Jede Verbindung geht an das Tor, das gerade läuft (es
    darf wechseln), nie daran vorbei und nie ins eigene Netz – außer zu den Ports dieses PCs in own, unter denen das
    Modell oder der Nutzer eigene Seiten geöffnet hat. Unter check antwortet nur er selbst: Daran erkennt
    browser_host.py, dass der Browser wirklich hier ankommt."""

    def __init__(self):
        self.own: set[int] = set()
        self.missed: set[int] = set()  # andere Ports dieses PCs, die eine Seite vergeblich erreichen wollte
        self.check = f"http://{secrets.token_hex(8)}.invalid/"  # geheim: Websites sollen Monhip daran nicht erkennen
        self.server = socket.create_server(("127.0.0.1", 0))
        self.port = self.server.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def close(self):
        self.server.close()

    def _serve(self):
        while True:
            try:
                client, _address = self.server.accept()
            except OSError:  # zu
                return
            threading.Thread(target=self._handle, args=(client,), daemon=True).start()

    def _handle(self, client: socket.socket):
        with client:
            try:
                client.settimeout(web.TOR_TIMEOUT)
                host, port = self._asked(client)
                if host == self.check.split("/")[2]:
                    self._reply(client, 0)
                    self._answer(client)
                elif web.is_own(host) and port in self.own:
                    self._connect(client, self._own_server, host, port)
                elif web.is_local(host):
                    if web.is_own(host):
                        self.missed.add(port)
                    self._reply(client, 2)  # nicht erlaubt
                else:
                    self._connect(client, web.tor_connect, (host, port), web.TOR_TIMEOUT)
            except (OSError, ValueError):
                pass

    @staticmethod
    def _asked(client: socket.socket) -> tuple[str, int]:
        """Wohin der Browser will – den Namen löst erst Tor auf."""
        web.recv_exact(client, web.recv_exact(client, 2)[1])  # angebotene Anmeldearten
        client.sendall(b"\x05\x00")  # keine nötig
        _version, command, _reserved, kind = web.recv_exact(client, 4)
        if kind == 3:
            host = web.recv_exact(client, web.recv_exact(client, 1)[0]).decode("ascii")
        else:
            family, size = (socket.AF_INET, 4) if kind == 1 else (socket.AF_INET6, 16)
            host = socket.inet_ntop(family, web.recv_exact(client, size))
        port = int.from_bytes(web.recv_exact(client, 2), "big")
        if command != 1:
            Proxy._reply(client, 7)
            raise ValueError("Nur ausgehende Verbindungen (CONNECT)")
        return host, port

    @staticmethod
    def _reply(client: socket.socket, code: int):
        client.sendall(bytes((5, code, 0, 1, 0, 0, 0, 0, 0, 0)))

    @staticmethod
    def _own_server(host: str, port: int) -> socket.socket:
        """„localhost“ unter der Adresse, auf der der Server wirklich lauscht."""
        for ip in (host,) if host in ("127.0.0.1", "::1") else ("127.0.0.1", "::1"):
            try:
                return socket.create_connection((ip, port), 1)
            except OSError:
                continue
        raise ConnectionRefusedError

    def _connect(self, client: socket.socket, connect, *target):
        try:
            remote = connect(*target)
        except OSError:
            self._reply(client, 4)  # nicht erreichbar
            return
        with remote:
            self._reply(client, 0)
            for sock in (client, remote):
                sock.settimeout(None)
            back = threading.Thread(target=self._pass_on, args=(remote, client), daemon=True)
            back.start()
            self._pass_on(client, remote)
            back.join()

    @staticmethod
    def _pass_on(source: socket.socket, target: socket.socket):
        try:
            while data := source.recv(1 << 16):
                target.sendall(data)
            target.shutdown(socket.SHUT_WR)  # die Gegenrichtung läuft weiter
        except OSError:
            for sock in (source, target):
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

    @staticmethod
    def _answer(client: socket.socket):
        """„/“: immer 200. „/tor“: nur, wenn Tor läuft – danach fragt die Startseite."""
        request = b""
        while b"\r\n\r\n" not in request:
            request += web.recv_exact(client, 1)
        status = b"200 OK"
        if request.startswith(b"GET /tor"):
            try:
                web.tor_port()
            except OSError:
                status = b"503 Service Unavailable"
        client.sendall(b"HTTP/1.1 %s\r\nContent-Length: 0\r\nCache-Control: no-store\r\n"
                       b"Access-Control-Allow-Origin: *\r\nConnection: close\r\n\r\n" % status)
