"""Direktverbindung: der Weg zur Gegenstelle (ICE, RFC 8445). Eigene Adressen sammeln, die öffentliche per STUN
erfragen, bei allen Adressen der Gegenstelle anklopfen und den besten Weg nehmen, der antwortet."""

import binascii
import hmac
import ipaddress
import os
import secrets
import select
import socket
import struct
import threading
from time import perf_counter

STUN_SERVER = ("stun.cloudflare.com", 3478)
MAGIC = 0x2112A442
REQUEST, RESPONSE = 0x0001, 0x0101
USERNAME, INTEGRITY, XOR_ADDRESS, PRIORITY, USE = 0x0006, 0x0008, 0x0020, 0x0024, 0x0025
FINGERPRINT, CONTROLLED, CONTROLLING = 0x8028, 0x8029, 0x802A
KNOCKS = (0, 0.1, 0.25, 0.5, 1, 1.5, 2, 3, 4, 5, 6, 8, 10, 12, 15, 18, 21)  # Klopfzeichen je Weg, Sekunden
MAX_PATHS = 200
SETTLE = 0.3                      # Sekunden nach der ersten Antwort, in denen sich ein besserer Weg melden kann
ALIVE = 6                         # Sekunden ohne Antwort, dann gilt ein Weg als tot
BUFFER = 2 << 20                  # Byte im System, damit ein Schwung Pakete nicht verloren geht

Address = tuple[str, int]


# ---------------------------------------------------------------- STUN

def message(kind: int, tid: bytes, attributes: list[tuple[int, bytes]], key: bytes | None = None) -> bytes:
    """Mit key: signiert und mit Prüfsumme, wie ICE es verlangt."""
    body = b"".join(struct.pack(">HH", a, len(v)) + v + bytes(-len(v) % 4) for a, v in attributes)

    def head(more: int) -> bytes:
        return struct.pack(">HHI", kind, len(body) + more, MAGIC) + tid

    if key is None:
        return head(0) + body
    body += struct.pack(">HH", INTEGRITY, 20) + hmac.digest(key, head(24) + body, "sha1")
    return head(8) + body + struct.pack(">HHI", FINGERPRINT, 4, binascii.crc32(head(8) + body) ^ 0x5354554E)


def attributes(packet: bytes) -> dict[int, tuple[int, bytes]]:
    """Merkmal → (Stelle im Paket, Wert)."""
    found, i = {}, 20
    while i + 4 <= len(packet):
        kind, n = struct.unpack_from(">HH", packet, i)
        found.setdefault(kind, (i, packet[i + 4:i + 4 + n]))
        i += 4 + n + (-n % 4)
    return found


def genuine(packet: bytes, found: dict, key: bytes) -> bool:
    at, value = found.get(INTEGRITY, (0, b""))
    if len(value) != 20:
        return False
    before = packet[:2] + (at + 4).to_bytes(2) + packet[4:at]  # Länge bis einschließlich dieses Merkmals
    return hmac.compare_digest(hmac.digest(key, before, "sha1"), value)


def _mask(raw: bytes, tid: bytes) -> bytes:
    return bytes(a ^ b for a, b in zip(raw, MAGIC.to_bytes(4) + tid))


def write_address(address: Address, tid: bytes) -> bytes:
    raw = ipaddress.ip_address(address[0]).packed
    return struct.pack(">BBH", 0, 1 if len(raw) == 4 else 2, address[1] ^ MAGIC >> 16) + _mask(raw, tid)


def read_address(value: bytes, tid: bytes) -> Address | None:
    if len(value) not in (8, 20):
        return None
    return str(ipaddress.ip_address(_mask(value[4:], tid))), int.from_bytes(value[2:4]) ^ MAGIC >> 16


# ---------------------------------------------------------------- Adressen

def own_addresses() -> list[str]:
    """Die wahrscheinlichste zuerst; von IPv6 nur die, die nach außen benutzt wird."""
    found = []
    for family, target in ((socket.AF_INET6, "2606:4700:4700::1111"), (socket.AF_INET, "1.1.1.1")):
        try:
            with socket.socket(family, socket.SOCK_DGRAM) as s:  # connect sendet bei UDP nichts, es wählt nur den Weg
                s.connect((target, 53))
                found.append(s.getsockname()[0])
        except OSError:
            pass
    try:
        found += [a[4][0] for a in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET, socket.SOCK_DGRAM)]
    except OSError:
        pass
    usable = [a for a in dict.fromkeys(found) if not (ip := ipaddress.ip_address(a)).is_loopback
              and not ip.is_link_local and not ip.is_unspecified]
    return usable or ["127.0.0.1"]


class Path:
    """Eigener Anschluss ↔ Adresse der Gegenstelle."""

    def __init__(self, sock: socket.socket, address: Address, priority: int):
        self.sock, self.address, self.priority = sock, address, priority
        self.begun: float | None = None    # erstes Klopfzeichen
        self.tries = 0
        self.works = self.wanted = False   # antwortet · vom Führenden gewählt
        self.heard = self.asked = 0.0


class Ice:
    """on_data(Paket) meldet alles, was kein STUN ist, on_tick(Zeit) kommt nach jedem Schwung Pakete und mindestens alle
    50 ms, on_error(Fehler), falls daran etwas scheitert. Alle drei laufen im Netzwerk-Thread."""

    def __init__(self, leads: bool, on_data, on_tick, on_error):
        self.leads = leads                       # wer anruft, wählt auch den Weg
        self.on_data, self.on_tick, self.on_error = on_data, on_tick, on_error
        self.name, self.password = secrets.token_hex(4), secrets.token_hex(16)
        self.candidates: list[str] = []
        self.path: Path | None = None
        self.heard = 0.0                         # letztes echte Lebenszeichen der Gegenstelle
        self.closed = False
        self._remote: tuple[str, bytes] | None = None
        self._paths: dict[tuple[socket.socket, Address], Path] = {}
        self._asked: dict[bytes, tuple[Path | None, socket.socket, bool]] = {}
        self._dice = os.urandom(8)
        self._lock = threading.RLock()
        self._stun: dict[int, Address] = {}      # Adressfamilie → STUN-Server
        self._silent: set[socket.socket] = set()  # Anschlüsse, die der STUN-Server noch nicht gesehen hat
        self._found = threading.Event()
        self._first_answer = 0.0
        self._ranks: dict[socket.socket, int] = {}
        for i, address in enumerate(own_addresses()):
            s = socket.socket(socket.AF_INET6 if ":" in address else socket.AF_INET, socket.SOCK_DGRAM)
            try:
                s.bind((address, 0))
            except OSError:
                s.close()
                continue
            s.setblocking(False)
            for option in (socket.SO_SNDBUF, socket.SO_RCVBUF):
                s.setsockopt(socket.SOL_SOCKET, option, BUFFER)
            self._ranks[s] = 65535 - i
            self._candidate("host", s, s.getsockname()[:2])
        if not self._ranks:
            raise ConnectionError("Dieser Rechner hat keine Netzwerkverbindung.")
        threading.Thread(target=self._run, name="Direktverbindung", daemon=True).start()

    # ------------------------------------------------------------ Außen

    def gather(self, seconds: float = 3.0):
        """Öffentliche Adressen erfragen; danach steht alles in candidates."""
        for family in {s.family for s in self._ranks}:
            try:
                self._stun[family] = socket.getaddrinfo(*STUN_SERVER, family, socket.SOCK_DGRAM)[0][4][:2]
            except OSError:
                pass
        self._silent = {s for s in self._ranks if s.family in self._stun}
        begun = perf_counter()
        while self._silent and not self.closed and perf_counter() - begun < seconds:
            self._ask_stun()
            if self._found.wait(0.4) or perf_counter() - begun > 1 and any("srflx" in c for c in self.candidates):
                break  # ein Anschluss ohne Internet (VPN, virtuelle Netze) soll nicht aufhalten

    def remote(self, name: str, password: str, candidates: list[str]):
        """Zugang und Adressen der Gegenstelle aus ihrer Beschreibung: Ab jetzt wird angeklopft."""
        with self._lock:
            self._remote = name, password.encode()
        for line in candidates[:64]:
            self._remote_candidate(line)

    def send(self, packet: bytes):
        """Über den gewählten Weg. Was der Rechner gerade nicht loswird, geht verloren wie im Netz auch."""
        path = self.path
        if path is not None:
            try:
                path.sock.sendto(packet, path.address)
            except OSError:
                pass

    def close(self):
        """Kehrt sofort zurück; die Anschlüsse schließt der Netzwerk-Thread."""
        self.closed = True

    # ------------------------------------------------------------ Adressen beider Seiten

    def _candidate(self, kind: str, sock: socket.socket, address: Address):
        rank = self._ranks[sock]
        priority = {"host": 126, "srflx": 100}[kind] << 24 | rank << 8 | 255
        line = f"candidate:{65536 - rank}{len(kind)} 1 udp {priority} {address[0]} {address[1]} typ {kind}"
        if kind == "srflx":
            own = sock.getsockname()
            line += f" raddr {own[0]} rport {own[1]}"
        if line not in self.candidates:
            self.candidates.append(line)

    def _remote_candidate(self, line: str):
        parts = line.removeprefix("a=").removeprefix("candidate:").split()
        if len(parts) < 8 or parts[1] != "1" or parts[2].lower() != "udp":
            return
        try:
            ip, port, priority = ipaddress.ip_address(parts[4]), int(parts[5]), int(parts[3])
        except ValueError:
            return
        if (not 0 < port < 65536 or not 0 <= priority < 1 << 32 or ip.is_link_local or ip.is_multicast
                or ip.is_unspecified):
            return
        family = socket.AF_INET6 if ip.version == 6 else socket.AF_INET
        with self._lock:
            for s in self._ranks:
                if s.family == family and len(self._paths) < MAX_PATHS:
                    address = str(ip), port
                    self._paths.setdefault((s, address), Path(s, address, self._pair_priority(s, priority)))

    def _pair_priority(self, sock: socket.socket, theirs: int) -> int:
        own = 126 << 24 | self._ranks[sock] << 8 | 255
        g, d = (own, theirs) if self.leads else (theirs, own)
        return min(g, d) << 32 | max(g, d) << 1 | (g > d)

    # ------------------------------------------------------------ Netzwerk-Thread

    def _run(self):
        socks, due = list(self._ranks), 0.0
        try:
            while not self.closed:
                for s in select.select(socks, [], [], 0.02 if self.path is None else 0.05)[0]:
                    for _ in range(64):
                        try:
                            packet, address = s.recvfrom(2048)
                        except BlockingIOError:
                            break
                        except OSError:  # Windows meldet hier, dass am Ziel niemand zuhört
                            continue
                        if packet:
                            self._packet(s, packet, address[:2])
                now = perf_counter()
                if now >= due:
                    due = now + (0.02 if self.path is None else 0.1)
                    self._clock(now)
                self.on_tick(now)
        except Exception as e:  # noqa: BLE001 – es fällt nur diese Verbindung aus
            self.on_error(e)
        finally:
            for s in socks:
                s.close()

    def _packet(self, s: socket.socket, packet: bytes, address: Address):
        if packet[0] > 3:
            path = self._paths.get((s, address))
            if path is not None and path.heard:  # nur von einer Adresse, die sich schon ausgewiesen hat
                self.on_data(packet)
            return
        if len(packet) < 20 or int.from_bytes(packet[4:8]) != MAGIC:
            return
        kind, tid, found = int.from_bytes(packet[:2]), packet[8:20], attributes(packet)
        with self._lock:
            if kind == REQUEST:
                self._requested(s, packet, found, tid, address)
            elif kind == RESPONSE and tid in self._asked:
                self._answered(packet, found, tid, address)

    def _requested(self, s: socket.socket, packet: bytes, found: dict, tid: bytes, address: Address):
        name = found.get(USERNAME, (0, b""))[1]
        key = self.password.encode()
        if not name.startswith(self.name.encode() + b":") or not genuine(packet, found, key):
            return
        try:
            s.sendto(message(RESPONSE, tid, [(XOR_ADDRESS, write_address(address, tid))], key), address)
        except OSError:
            return
        path = self._paths.get((s, address))
        if path is None:  # der Router der Gegenstelle zeigt eine andere Adresse als angekündigt
            if len(self._paths) >= MAX_PATHS:
                return
            theirs = int.from_bytes(found.get(PRIORITY, (0, b"\0"))[1][:4])
            path = self._paths[s, address] = Path(s, address, self._pair_priority(s, theirs))
        self.heard = path.heard = perf_counter()
        if USE in found and not self.leads:
            path.wanted = True
        if not path.works and self._remote:
            self._knock(path)
        self._choose()

    def _answered(self, packet: bytes, found: dict, tid: bytes, address: Address):
        path, s, chosen = self._asked.pop(tid)
        if path is None:  # Antwort des STUN-Servers
            public = read_address(found.get(XOR_ADDRESS, (0, b""))[1], tid)
            if public and public != s.getsockname()[:2]:
                self._candidate("srflx", s, public)
            self._silent.discard(s)
            if not self._silent:
                self._found.set()
            return
        if address != path.address or not self._remote or not genuine(packet, found, self._remote[1]):
            return
        self.heard = path.heard = now = perf_counter()
        path.works = True
        path.wanted |= chosen
        self._first_answer = self._first_answer or now
        self._choose()

    def _choose(self):
        now = perf_counter()
        good = [p for p in self._paths.values() if p.works and p.wanted and now - p.heard < ALIVE]
        if good:
            self.path = max(good, key=lambda p: p.priority)

    # ------------------------------------------------------------ Anklopfen

    def _clock(self, now: float):
        with self._lock:
            if not self._remote:
                return
            for path in sorted(self._paths.values(), key=lambda p: -p.priority):
                if path.begun is None:
                    path.begun = now
                if self.path is not None:
                    if path.works and now - path.asked > (2 if path is self.path else 5):
                        self._knock(path)
                elif path.tries < len(KNOCKS) and now - path.begun >= KNOCKS[path.tries]:
                    path.tries += 1
                    self._knock(path)
            if self.leads and self._first_answer and now - self._first_answer > SETTLE:
                alive = self.path is not None and now - self.path.heard < ALIVE
                good = [p for p in self._paths.values() if p.works and now - p.heard < ALIVE]
                if good and not alive:
                    best = max(good, key=lambda p: p.priority)
                    if now - best.asked > 0.2:
                        self._knock(best, choose=True)
            if len(self._asked) > 2000:
                self._asked.clear()

    def _knock(self, path: Path, choose: bool = False):
        name, password = self._remote
        tid = os.urandom(12)
        priority = 110 << 24 | self._ranks[path.sock] << 8 | 255
        parts = [(USERNAME, f"{name}:{self.name}".encode()), (PRIORITY, priority.to_bytes(4)),
                 (CONTROLLING if self.leads else CONTROLLED, self._dice)]
        if choose:
            parts.append((USE, b""))
        self._asked[tid] = path, path.sock, choose
        path.asked = perf_counter()
        try:
            path.sock.sendto(message(REQUEST, tid, parts, password), path.address)
        except OSError:
            pass

    def _ask_stun(self):
        with self._lock:
            for s in self._silent:
                tid = os.urandom(12)
                self._asked[tid] = None, s, False
                try:
                    s.sendto(message(REQUEST, tid, []), self._stun[s.family])
                except OSError:
                    pass
