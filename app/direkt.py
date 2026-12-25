"""Direktverbindung zwischen zwei Rechnern ohne VPN und ohne Port am Router (die Technik von WebRTC: ICE und DTLS). Der
Gastgeber (Host) wartet unter einer Kennung beim Vermittlungsdienst PeerJS, der Gast (Guest) ruft dort an; danach geht
alles verschlüsselt von Rechner zu Rechner.

Der Dienst reicht nur zwei Verbindungsbeschreibungen weiter. Die Adressen gehen verschlossen mit, gebunden an Absender,
Empfänger und Beschreibung: Wer den gemeinsamen Schlüssel nicht kennt, kann nichts lesen oder ändern und bekommt keine
Antwort."""

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import socket
import ssl
import threading
from collections import deque
from time import perf_counter

from direkt_ice import Ice
from direkt_kanal import Streams
from i18n import tr

SERVICE = ("0.peerjs.com", 443, True)     # Host, Port, TLS
CONNECT_WITHIN = 20               # Sekunden, bis ein Weg gefunden sein muss
ANSWER_WITHIN = 12                # Sekunden bis zur Antwort des Gastgebers
LOST_AFTER = 12                   # Sekunden ohne Lebenszeichen
IDLE = 300                        # Sekunden ohne Nutzung, dann beendet der Gast die Verbindung
MAX_LINKS = 32
MAX_MESSAGE = 262_144             # Byte je Nachricht des Vermittlungsdienstes
IDENT_RE = re.compile(r"[0-9a-f]{16}")
SECRET_RE = re.compile(r"[0-9a-f]{32}")

NOT_THERE = ("Dort antwortet niemand auf die Direktverbindung – läuft Monhip auf dem anderen Rechner, und ist sie dort "
             "eingeschaltet?")
NO_WAY = ("Zwischen den beiden Netzen ließ sich keine Direktverbindung aufbauen (meist sperrt sie ein Router) – hier "
          "hilft ein VPN wie Tailscale.")


class DirectError(ConnectionError):
    """Mit einer Meldung für den Nutzer."""


def _dtls():
    try:
        import direkt_dtls  # erst bei Bedarf: braucht das OpenSSL von Python
    except ImportError as e:
        raise DirectError(str(e)) from None
    return direkt_dtls


def missing() -> str:
    """Warum hier keine Direktverbindung geht – sonst leer."""
    try:
        _dtls()
    except DirectError as e:
        return str(e)
    return ""


def how_it_works(tor: bool) -> str:
    """Für die Frage vor dem Einschalten."""
    return tr('Die Rechner verbinden sich direkt und verschlüsselt übers Internet. Damit sie sich finden, hilft der '
              'kostenlose Dienst PeerJS: Er, Cloudflare und die Gegenseite sehen dabei deine IP-Adresse. Sperrt ein '
              'Router die Verbindung, braucht ihr weiter ein VPN.') + (
        " " + tr('Tor gilt hier nicht – nur für die Suche der KI.') if tor else "")


def new_ident() -> str:
    return secrets.token_hex(8)


def _address(ident: str) -> str:
    """Unter dieser Adresse wartet der Gastgeber beim Vermittlungsdienst."""
    return hashlib.sha256(b"direkt/" + ident.encode()).hexdigest()[:32]


# ---------------------------------------------------------------- Verbindung

class Link:
    """neu → wartet → steht → beendet (mit Grund). serve(sock) bekommt beim Gastgeber jede TCP-Verbindung des Gasts."""

    def __init__(self, leads: bool, serve=None, on_end=None):
        self.leads, self._on_end = leads, on_end
        self.state, self.reason = "neu", ""
        self.changed = threading.Event()         # steht oder beendet
        self._certificate = _dtls().Certificate()
        self._crypt = self._path = None
        self._lock, self._crypt_lock = threading.Lock(), threading.RLock()
        self._begun = self._heard = 0.0
        self._called = False
        self.streams = Streams(self._send, serve)
        self.ice = Ice(leads, self._data, self._tick, lambda e: self.end(f"{type(e).__name__}: {e}"))

    # ------------------------------------------------------------ Beschreibungen (SDP)

    def offer(self) -> str:
        self.ice.gather()
        return self._describe("actpass")

    def answer(self, sdp: str, candidates: list[str]) -> str:
        self.ice.gather()
        self.accept(sdp, candidates)
        return self._describe("passive")

    def accept(self, sdp: str, candidates: list[str]):
        """Beschreibung der Gegenstelle: Ab jetzt wird ein Weg gesucht."""
        name, password, fingerprint = (re.search(rf"^a={p}\s*$", sdp, re.M) for p in (
            r"ice-ufrag:(\S{4,64})", r"ice-pwd:(\S{22,128})", r"fingerprint:sha-256 ([0-9A-Fa-f:]{95})"))
        if not (name and password and fingerprint):
            raise ValueError("Die Beschreibung der Gegenstelle ist unvollständig.")
        self._crypt = _dtls().Dtls(self._certificate, not self.leads, fingerprint[1])
        self._begun = perf_counter()
        with self._lock:
            if self.state == "neu":
                self.state = "wartet"
        self.ice.remote(name[1], password[1], candidates)

    def _describe(self, setup: str) -> str:
        return "\r\n".join((
            "v=0", f"o=- {secrets.randbits(62)} 2 IN IP4 127.0.0.1", "s=-", "t=0 0", "a=group:BUNDLE 0",
            "a=msid-semantic: WMS *", "m=application 9 UDP/DTLS/SCTP webrtc-datachannel", "c=IN IP4 0.0.0.0",
            f"a=ice-ufrag:{self.ice.name}", f"a=ice-pwd:{self.ice.password}",
            f"a=fingerprint:sha-256 {self._certificate.fingerprint}", f"a=setup:{setup}", "a=mid:0",
            "a=sctp-port:5000", "a=max-message-size:65536", ""))

    # ------------------------------------------------------------ Netzwerk-Thread

    def _send(self, packet: bytes):
        with self._crypt_lock:
            for p in self._crypt.send(packet):
                self.ice.send(p)

    def _data(self, packet: bytes):
        if self._crypt is None or not 20 <= packet[0] <= 63:
            return
        try:
            with self._crypt_lock:
                packets = self._crypt.receive(packet)
                inside, self._crypt.received = self._crypt.received, []
        except _dtls().DtlsError as e:
            self.end(str(e))
            return
        for p in packets:
            self.ice.send(p)
        now = perf_counter()
        if self._crypt.done:
            self._heard = now
            with self._lock:
                if self.state == "wartet":
                    self.state = "steht"
            self.changed.set()
        for p in inside:
            self.streams.channel.receive(p, now)
        if self._crypt.closed:
            self.end("Die Gegenstelle hat die Direktverbindung beendet.")

    def _tick(self, now: float):
        if self._crypt is None or self.state == "beendet":
            return
        if self.state != "steht":
            with self._crypt_lock:
                packets = self._crypt.tick()
                if self.leads and not self._called and self.ice.path:
                    self._called, packets = True, self._crypt.begin()
            for p in packets:
                self.ice.send(p)
            if now - self._begun > CONNECT_WITHIN:
                self.end(NO_WAY)
            return
        if self.ice.path is not self._path:
            self._path = self.ice.path
            self.streams.channel.new_path()
        self.streams.channel.tick(now)
        if now - max(self.ice.heard, self._heard) > LOST_AFTER:
            self.end("Die Direktverbindung ist abgerissen.")

    # ------------------------------------------------------------ Ende

    def close(self):
        """Von uns aus beenden: Die Gegenstelle erfährt es sofort. Blockiert nicht."""
        if self.state == "steht":
            with self._crypt_lock:
                packets = self._crypt.close()
            for p in packets * 3:                # eines darf verloren gehen
                self.ice.send(p)
        self.end("")

    def end(self, reason: str):
        with self._lock:
            if self.state == "beendet":
                return
            self.state, self.reason = "beendet", reason
        self.changed.set()
        self.streams.close()
        self.ice.close()
        if self._on_end:
            self._on_end(self)


# ---------------------------------------------------------------- Vermittlungsdienst

def _bound(kind: str, src: str, dst: str, sdp: str) -> bytes:
    return "/".join(("direkt-1", kind, src, dst, sdp)).encode()


def _box_key(key: bytes) -> bytes:
    return hmac.digest(key, b"direktverbindung", "sha256")[:16]


def _pack(kind: str, src: str, dst: str, link: Link, sdp: str, key: bytes) -> dict:
    """OFFER oder ANSWER in der Form, die auch die Bibliothek von PeerJS schickt."""
    box = _dtls().seal(_box_key(key), _bound(kind, src, dst, sdp), json.dumps(link.ice.candidates).encode())
    name = "dc_" + secrets.token_hex(6)
    return {"type": kind, "dst": dst, "payload": {
        "type": "data", "connectionId": name, "label": name, "reliable": True, "serialization": "raw",
        "sdp": {"type": kind.lower(), "sdp": sdp}, "metadata": {"box": base64.b64encode(box).decode()}}}


def _unpack(message: dict, kind: str, src: str, dst: str, key: bytes) -> tuple[str, list[str]] | None:
    """Beschreibung und Adressen von jemandem, der den Schlüssel kennt; alles andere ergibt None."""
    try:
        sdp = message["payload"]["sdp"]["sdp"]
        if message["type"] != kind or message["src"] != src or not isinstance(sdp, str):
            return None
        box = base64.b64decode(message["payload"]["metadata"]["box"], validate=True)
        plain = _dtls().unseal(_box_key(key), _bound(kind, src, dst, sdp), box)
        candidates = json.loads(plain) if plain is not None else None
    except (ValueError, KeyError, TypeError, RecursionError):
        return None
    return (sdp, [c for c in candidates if isinstance(c, str)]) if isinstance(candidates, list) else None


class _Wire:
    """WebSocket (RFC 6455) zum Vermittlungsdienst; nur für einen Thread."""

    def __init__(self, address: str, token: str):
        host, port, secure = SERVICE
        self._sock = socket.create_connection((host, port), 10)
        self._buffer, self._parts = b"", b""
        self.heard = perf_counter()
        try:
            if secure:
                self._sock = ssl.create_default_context().wrap_socket(self._sock, server_hostname=host)
            nonce = base64.b64encode(os.urandom(16)).decode()
            self._sock.sendall((
                f"GET /peerjs?key=peerjs&id={address}&token={token} HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\n"
                f"Connection: Upgrade\r\nSec-WebSocket-Key: {nonce}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
            while b"\r\n\r\n" not in self._buffer:
                if not self._fetch(10) or len(self._buffer) > 16384:
                    raise ConnectionError("keine Antwort")
            head, _, self._buffer = self._buffer.partition(b"\r\n\r\n")
            proof = hashlib.sha1((nonce + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()
            if b" 101 " not in head.split(b"\r\n")[0] or base64.b64encode(proof) not in head:
                raise ConnectionError(head.split(b"\r\n")[0].decode("latin-1")[:80])
            first = self.read(10) or {}
            if first.get("type") != "OPEN":
                raise ConnectionError(str(first.get("type") or "keine Antwort")[:40])
        except BaseException:
            self._sock.close()
            raise

    def _fetch(self, wait: float) -> bool:
        """Auf neue Daten warten; False, wenn keine kamen."""
        self._sock.settimeout(max(0.001, wait))
        try:
            data = self._sock.recv(65536)
        except TimeoutError:
            return False
        if not data:
            raise ConnectionError("Verbindung beendet")
        self._buffer += data
        self.heard = perf_counter()
        return True

    def read(self, wait: float) -> dict | None:
        """Nächste Nachricht; None, wenn in der Zeit keine kam. OSError am Ende der Verbindung."""
        end = perf_counter() + wait
        while True:
            frame = self._frame()
            if frame is None:
                left = end - perf_counter()
                if left <= 0 or not self._fetch(left):
                    return None
                continue
            kind, final, data = frame
            if kind == 8:
                raise ConnectionError("Verbindung beendet")
            if kind == 9:
                self._write(10, data)
            elif kind in (0, 1, 2):
                self._parts += data
                if len(self._parts) > MAX_MESSAGE:
                    raise ConnectionError("Nachricht zu groß")
                if final:
                    text, self._parts = self._parts, b""
                    try:
                        message = json.loads(text)
                    except (ValueError, RecursionError):
                        continue
                    if isinstance(message, dict):
                        return message

    def _frame(self) -> tuple[int, bool, bytes] | None:
        b = self._buffer
        if len(b) < 2:
            return None
        n, i = b[1] & 127, 2
        if n > 125:
            i = 4 if n == 126 else 10
            if len(b) < i:
                return None
            n = int.from_bytes(b[2:i])
        if n > MAX_MESSAGE or b[1] & 128:        # nur wir maskieren
            raise ConnectionError("ungültige Nachricht")
        if len(b) < i + n:
            return None
        self._buffer = b[i + n:]
        return b[0] & 15, bool(b[0] & 128), b[i:i + n]

    def _write(self, kind: int, data: bytes):
        n, mask = len(data), os.urandom(4)
        head = bytes((128 | kind, 128 | n)) if n < 126 else (
            bytes((128 | kind, 254)) + n.to_bytes(2) if n < 65536 else bytes((128 | kind, 255)) + n.to_bytes(8))
        masked = int.from_bytes(data) ^ int.from_bytes((mask * (n // 4 + 1))[:n])
        self._sock.settimeout(10)
        self._sock.sendall(head + mask + masked.to_bytes(n))

    def send(self, message: dict):
        self._write(1, json.dumps(message, ensure_ascii=False).encode())

    def ping(self):
        self._write(9, b"")

    def close(self):
        try:
            self._write(8, b"")
        except OSError:
            pass
        self._sock.close()


# ---------------------------------------------------------------- Gastgeber

class Host:
    """Macht einen Server unter ident erreichbar, bis close() kommt. keys(): Schlüssel aller, die hereindürfen;
    serve(sock): eine neue Verbindung für den Server; on_change(): state oder die Zahl der Gäste hat sich geändert."""

    def __init__(self, ident: str, secret: bytes, keys, serve, on_change=None):
        self.ident, self.address = ident, _address(ident)
        # immer dieselbe Marke: So bekommt der Gastgeber nach einem Abbruch seine Adresse sofort zurück
        self._token = hmac.digest(secret, b"direkt-marke", "sha256").hex()[:32]
        self._keys, self._serve_socket, self._on_change = keys, serve, on_change or (lambda: None)
        self.state = "verbindet"                 # verbindet | bereit | gestört
        self.problem = ""
        self._stop_event = threading.Event()
        self._post: deque[dict] = deque()
        self._links: set[Link] = set()
        self._answering: set[str] = set()        # Antworten, die gerade entstehen

    @property
    def guests(self) -> int:
        return sum(link.state == "steht" for link in list(self._links))

    def describe(self) -> str:
        """Stand für die Leiste „Netzwerk“."""
        if self.state == "gestört":
            return tr('Vermittlungsdienst nicht erreichbar – neuer Versuch folgt')
        if self.state != "bereit":
            return tr('wird eingerichtet …')
        n = self.guests
        return tr('bereit · {0} verbunden', n) if n else tr('bereit')

    def _set(self, state: str, problem: str = ""):
        if (state, problem) != (self.state, self.problem):
            self.state, self.problem = state, problem
            self._on_change()

    def start(self):
        threading.Thread(target=self._run, name="Direktverbindung", daemon=True).start()

    def _run(self):
        pause = 2
        while not self._stop_event.is_set():
            wire = None
            try:
                wire = _Wire(self.address, self._token)
                pause = 2
                self._set("bereit")
                self._attend(wire)
            except OSError as e:                 # auch Zeitüberschreitung und TLS-Fehler
                if not self._stop_event.is_set():
                    self._set("gestört", str(e) or type(e).__name__)
            finally:
                if wire:
                    wire.close()
            self._stop_event.wait(pause)
            pause = min(60, pause * 2)

    def _attend(self, wire: _Wire):
        beat = asked = 0.0
        while not self._stop_event.is_set():
            now = perf_counter()
            if now >= beat:                      # sonst vergisst uns der Dienst
                beat = now + 5
                wire.send({"type": "HEARTBEAT"})
            if now - wire.heard > 20 and now - asked > 10:
                if now - wire.heard > 45:        # etwa nach dem Ruhezustand: Die Leitung ist tot, ohne es zu melden
                    raise ConnectionError("keine Antwort")
                asked = now
                wire.ping()
            while self._post:
                wire.send(self._post.popleft())
            message = wire.read(0.02 if self._answering else 0.2)
            if message:
                self._message(message)

    def _message(self, message: dict):
        src = message.get("src")
        if message.get("type") != "OFFER" or not isinstance(src, str) or not re.fullmatch(r"[0-9a-f]{32}", src):
            return
        if len(self._links) >= MAX_LINKS:
            return
        for key in self._keys():
            inside = _unpack(message, "OFFER", src, self.address, key)
            if inside:
                self._answering.add(src)
                threading.Thread(target=self._answer, args=(src, key, *inside), daemon=True).start()
                return

    def _answer(self, src: str, key: bytes, sdp: str, candidates: list[str]):
        link = None
        try:
            link = Link(False, self._serve_socket, self._ended)
            self._links.add(link)
            if self._stop_event.is_set():        # gerade abgeschaltet
                raise ConnectionError
            own = link.answer(sdp, candidates)
            self._post.append(_pack("ANSWER", self.address, src, link, own, key))
        except (OSError, ValueError):
            if link:
                link.close()
            return
        finally:
            self._answering.discard(src)
        link.changed.wait(CONNECT_WITHIN + 5)
        self._on_change()

    def _ended(self, link: Link):
        self._links.discard(link)
        self._on_change()

    def close(self):
        self._stop_event.set()
        self._on_change = lambda: None
        for link in list(self._links):
            link.close()


# ---------------------------------------------------------------- Gast

class Guest:
    """Weg zu einem Gastgeber: ein Anschluss auf 127.0.0.1 (port), dessen Verbindungen dort beim Server ankommen.
    Aufgebaut wird erst bei Bedarf, nach einer Weile ohne Nutzung wieder beendet."""

    def __init__(self, ident: str, key: bytes):
        self.ident, self.key = ident, key
        self.closed = False
        self._address = _address(ident)
        self._lock = threading.Lock()
        self._link: Link | None = None
        self._failed: DirectError | None = None
        self._server = socket.create_server(("127.0.0.1", 0), backlog=32)
        self._server.settimeout(1.0)
        self.port = self._server.getsockname()[1]
        threading.Thread(target=self._accept, name="Direktverbindung", daemon=True).start()

    @property
    def connected(self) -> bool:
        return self._link is not None and self._link.state == "steht"

    def connect(self):
        """Blockiert, bis die Verbindung steht (meist zwei bis vier Sekunden); DirectError mit dem Grund, wenn nicht."""
        failed = self._failed
        with self._lock:
            if self.connected:
                return
            if self._failed is not failed:       # ein anderer Thread hat es gerade vergeblich versucht
                raise DirectError(str(self._failed))
            try:
                self._link = self._establish()
            except DirectError as e:
                self._failed = e
                raise

    def close(self):
        self.closed = True
        self._server.close()
        link, self._link = self._link, None
        if link:
            link.close()

    # ------------------------------------------------------------ Aufbau

    def _check(self):
        if self.closed:
            raise DirectError("Die Direktverbindung wurde beendet.")

    def _establish(self) -> Link:
        self._check()
        me, wire, box = secrets.token_hex(16), None, {}
        try:
            link = Link(True)
        except DirectError:
            raise
        except OSError as e:
            raise DirectError(str(e)) from None
        gather = threading.Thread(target=lambda: box.update(sdp=link.offer()), daemon=True)
        gather.start()
        try:
            try:
                wire = _Wire(me, secrets.token_hex(16))
                gather.join(10)
                wire.send(_pack("OFFER", me, self._address, link, box["sdp"], self.key))
                self._await_answer(wire, link, me)
            except DirectError:
                raise
            except (OSError, KeyError, ValueError) as e:
                raise DirectError(
                    f"Der Vermittlungsdienst für die Direktverbindung ist nicht erreichbar ({e}).") from None
            while not link.changed.wait(0.25):
                self._check()
            if link.state != "steht":
                raise DirectError(link.reason or NO_WAY)
            return link
        except BaseException:
            link.close()
            raise
        finally:
            if wire:
                wire.close()

    def _await_answer(self, wire: _Wire, link: Link, me: str):
        end = perf_counter() + ANSWER_WITHIN
        while link.state == "neu":
            self._check()
            if perf_counter() > end:
                raise DirectError(NOT_THERE)
            message = wire.read(0.25)
            if not message or message.get("src") != self._address:
                continue
            if message.get("type") == "EXPIRE":  # unter der Adresse wartet niemand
                raise DirectError(NOT_THERE)
            inside = _unpack(message, "ANSWER", self._address, me, self.key)
            if inside:
                link.accept(*inside)

    # ------------------------------------------------------------ Verbindungen

    def _accept(self):
        while not self.closed:
            try:
                sock, _ = self._server.accept()
            except TimeoutError:
                link = self._link
                if link and not len(link.streams) and perf_counter() - link.streams.last_used > IDLE:
                    link.close()
                continue
            except OSError:
                return
            threading.Thread(target=self._carry, args=(sock,), name="Direktverbindung", daemon=True).start()

    def _carry(self, sock: socket.socket):
        try:
            self.connect()
            self._link.streams.open(sock)
        except (DirectError, AttributeError):
            sock.close()
