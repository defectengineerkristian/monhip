"""Rechenstation – Netzwerkteil. Ein PC gibt sein Sprachmodell frei (StationServer), andere nutzen es (StationLink,
Relay). Weitergereicht wird nur, was am PC nichts ändert – keine Dateien, Befehle oder /slots.

Koppeln wie das Anklopfen im Teamwork: gleicher Prüfcode auf beiden Seiten, „Zulassen“ am PC; den Schlüssel berechnen
beide per Diffie-Hellman. Jede Anfrage und jede Antwort ist signiert (HMAC-SHA256, Anfrage-ID nur einmal gültig), aber
nicht verschlüsselt – fürs Heimnetz und VPNs; ohne VPN geht es verschlüsselt durch die Direktverbindung (direkt.py).
„Stopp“ trennt alle Verbindungen bis zu llama-server.

Fernarbeit: Ein Gerät holt signierte Aufträge selbst ab (/api/auftrag, Long-Polling) und meldet zurück (/api/bericht,
/api/datei)."""

import base64
import hashlib
import hmac
import http.client
import ipaddress
import json
import queue
import re
import secrets
import select
import socket
import struct
import tempfile
import threading
import time
import urllib.parse
from collections import deque
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import direkt
import teamwork_netz as room  # Diffie-Hellman, Adressen, Rundfrage, Server mit Verbindungsgrenze

PROTOCOL = 1
PORT = 47822                      # TCP (Freigabe) und UDP (Suche im Heimnetz)
DISCOVERY_MAGIC = b"MONHIP-RECHENSTATION/1"
REMOTE_PREFIX = "rechenstation:"  # Einträge in config.json („last_model“)
MAX_BODY = 64 * 1024 * 1024       # Bilder kommen als data-URL mit
MAX_JSON = 16 * 1024 * 1024  # Antwort ohne Strom
MAX_PENDING = 4  # gleichzeitig eingelesene Anfragen, bevor die Signatur geprüft ist
READ_TIMEOUT = 60                 # Sekunden ohne Daten → Verbindung zu
MODEL_TIMEOUT = 900  # wie backend.chat_turn
CONNECT_TIMEOUT = 4               # je Adresse
HEAD_START = 0.3                  # Sekunden Vorsprung für die bevorzugte Adresse
LOAD_TIMEOUT = 900
FRAME_MAX = 1 << 20               # Daten je Rahmen einer Antwort
NAME_RE = re.compile(r"[^A-Za-z0-9ÄÖÜäöüß._-]+")
SID_RE = re.compile(r"[0-9a-f]{16}")       # Rechenstation
DEVICE_RE = re.compile(r"[0-9a-f]{16}")    # gekoppeltes Gerät
RID_RE = re.compile(r"[0-9a-f]{24}")       # Anfrage
MODEL_ID_RE = re.compile(r"[0-9a-f]{16}")  # model_id
CODE_RE = re.compile(r"MSPC-([A-Z2-7]{39})(?![A-Z0-9])")
# nur, was am PC nichts ändert – nie /slots
FORWARD = {("POST", "/v1/chat/completions"), ("POST", "/v1/chat/completions/control"), ("POST", "/tokenize"),
           ("POST", "/detokenize"), ("GET", "/props"), ("GET", "/health")}
REMOTE_WAIT = 20                  # Sekunden, die /api/auftrag auf einen Auftrag wartet
REMOTE_READY = 45                 # so lange ohne Abfrage → Gerät gilt als nicht bereit
MAX_REMOTE_FILE = MAX_BODY
_END = struct.pack(">I", 0)
_DONE_RE = re.compile(rb"(?m)^data:[ \t]*\[DONE\][ \t\r]*$")  # Ende eines Stroms


class StationError(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code


# ---------------------------------------------------------------- Hilfsfunktionen

def clean_name(text, fallback: str = "") -> str:
    """Buchstaben, Ziffern, . - _, 2–24 Zeichen."""
    name = NAME_RE.sub("-", str(text or "")).strip("-._")[:24].strip("-._")
    return name if len(name) >= 2 else fallback


def this_device() -> str:
    return clean_name(socket.gethostname(), "Monhip")


def model_id(path) -> str:
    """Aus dem Pfad, ohne ihn zu verraten (Benutzername, Ordner)."""
    return hashlib.sha256(str(path).lower().encode("utf-8")).hexdigest()[:16]


def device_key(secret: bytes, kid: str) -> tuple[bytes, str]:
    """Aus dem gemeinsamen Geheimnis: (Schlüssel, vierstelliger Prüfcode) – mit anderen Kennwörtern als im Teamwork."""
    key = hmac.new(secret, b"monhip-rechenstation-schluessel:" + kid.encode(), hashlib.sha256).digest()
    code = int.from_bytes(hmac.new(secret, b"monhip-rechenstation-pruefcode:" + kid.encode(),
                                   hashlib.sha256).digest()[:4], "big")
    return key, f"{code % 10000:04d}"


def _request_mac(key: bytes, method: str, path: str, ts: str, rid: str, model: str) -> "hmac.HMAC":
    """Der Inhalt kommt mit update() dazu."""
    return hmac.new(key, f"anfrage\n{method}\n{path}\n{ts}\n{rid}\n{model}\n".encode(), hashlib.sha256)


def _reply_mac(key: bytes, rid: str, status: int, ctype: str) -> "hmac.HMAC":
    """Gebunden an die Anfrage – die Daten kommen mit update() dazu."""
    return hmac.new(key, f"antwort\n{rid}\n{status}\n{ctype}\n".encode(), hashlib.sha256)


def _valid_ip(text) -> bool:
    try:
        ipaddress.ip_address(str(text))
        return True
    except ValueError:
        return False


def parse_address(text: str, default_port: int = PORT) -> tuple[str, int]:
    """„pc-zuhause“, „192.168.0.20:47822“, „[fd7a::1]:47822“ → (Host, Port)."""
    text = str(text or "").strip()
    if "://" in text:
        text = urllib.parse.urlsplit(text).netloc
    text = text.strip("/ ")
    try:
        parts = urllib.parse.urlsplit("//" + text)
        host, port = parts.hostname, parts.port
    except ValueError:
        host, port = None, None
    if not host or any(c.isspace() for c in host):
        raise ValueError("Bitte eine Adresse wie 192.168.0.20 oder pc-zuhause eingeben (Port nach Doppelpunkt).")
    return host, port or default_port


def make_code(sid: str, secret: str) -> str:
    """Kopplungscode für unterwegs, nur aus Großbuchstaben und Ziffern (Messenger formen anderes gern um)."""
    return "MSPC-" + base64.b32encode(bytes.fromhex(sid + secret)).decode().rstrip("=")


def parse_code(text: str) -> tuple[str, bytes] | None:
    """(Rechenstation, Schlüssel zum Anfragen) – None, wenn es kein Kopplungscode ist."""
    found = CODE_RE.search("".join(str(text or "").split()).upper())
    raw = base64.b32decode(found[1] + "=") if found else b""
    return (raw[:8].hex(), raw[8:]) if found else None


def connect_any(hosts: list[str], port: int, timeout: float) -> tuple[socket.socket, str]:
    """Alle Adressen kurz nacheinander anrufen; die erste, die antwortet, zählt."""
    answers: queue.SimpleQueue = queue.SimpleQueue()
    lock, chosen = threading.Lock(), []

    def call(host: str):
        try:
            sock = socket.create_connection((host, port), timeout)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError as e:
            answers.put(e)
            return
        with lock:
            first = not chosen
            chosen.append(host)
        if first:
            answers.put((sock, host))
        else:
            sock.close()

    problem, waiting = None, 0
    for i, host in enumerate(hosts):
        threading.Thread(target=call, args=(host,), daemon=True).start()
        waiting += 1
        last = i == len(hosts) - 1
        while waiting:
            try:
                answer = answers.get(timeout=None if last else HEAD_START)
            except queue.Empty:
                break
            if isinstance(answer, tuple):
                return answer
            problem, waiting = problem or answer, waiting - 1
    raise problem or OSError("keine Adresse")


def _hard_close(sock):
    """Auch ein wartendes recv in einem anderen Thread kehrt zurück (unter Windows erst durch Schließen)."""
    if sock is None:
        return
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
    try:
        socket.close(sock.detach())
    except OSError:
        pass


def _when_closed(sock: socket.socket, action, done: threading.Event, poll: float = 0.1):
    """action() aufrufen, sobald die Gegenseite die Verbindung schließt (bis done gesetzt ist)."""
    def run():
        while not done.is_set():
            try:
                ready = select.select([sock], [], [], poll)[0]
            except (OSError, ValueError):
                return
            if not ready:
                continue
            try:
                gone = not sock.recv(1, socket.MSG_PEEK)
            except (BlockingIOError, InterruptedError, TimeoutError):
                continue
            except OSError:
                gone = True
            if gone:
                if not done.is_set():
                    action()
                return
            done.wait(poll)  # es kam doch etwas – nicht ständig nachsehen

    threading.Thread(target=run, daemon=True).start()


def _read_exact(stream, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        part = stream.read(n - len(buf))
        if not part:
            raise ConnectionError("Die Verbindung zur Rechenstation ist abgebrochen.")
        buf += part
    return bytes(buf)


def _frames(resp, mac, limit: int | None = None):
    """Daten einer Antwort Rahmen für Rahmen; am Ende die Signatur – fehlt sie oder stimmt sie nicht, StationError."""
    total = 0
    while True:
        n = struct.unpack(">I", _read_exact(resp, 4))[0]
        if n == 0:
            if not hmac.compare_digest(_read_exact(resp, 32), mac.digest()):
                raise StationError(502, "Die Antwort der Rechenstation wurde unterwegs verändert (Signatur stimmt "
                                        "nicht) – sie wird verworfen.")
            return
        total += n
        if n > FRAME_MAX or (limit is not None and total > limit):
            raise StationError(502, "Ungültige Antwort der Rechenstation.")
        data = _read_exact(resp, n)
        mac.update(data)
        yield data


class _Frames:
    """Antwort in Rahmen (4 Byte Länge + Daten); am Ende Länge 0 und der HMAC über alles."""

    def __init__(self, h: BaseHTTPRequestHandler, key: bytes, rid: str, status: int, ctype: str):
        self.h, self.mac = h, _reply_mac(key, rid, status, ctype)
        h.send_response(200)
        h.send_header("Content-Type", "application/octet-stream")
        h.send_header("Cache-Control", "no-store")
        h.send_header("X-MS-Status", str(status))
        h.send_header("X-MS-Typ", ctype)
        h.end_headers()
        h.ms_started = True

    def send(self, data: bytes):
        for i in range(0, len(data), FRAME_MAX):
            part = data[i:i + FRAME_MAX]
            self.mac.update(part)
            self.h.wfile.write(struct.pack(">I", len(part)) + part)

    def finish(self):
        self.h.wfile.write(_END + self.mac.digest())


def _clean_chat(body: bytes) -> bytes:
    """Ohne festen Platz (id_slot) – den braucht der PC für den Rechenstand."""
    try:
        payload = json.loads(body)
    except ValueError:
        raise StationError(400, "Ungültige Anfrage.") from None
    if not isinstance(payload, dict):
        raise StationError(400, "Ungültige Anfrage.")
    if "id_slot" not in payload and "slot_id" not in payload:
        return body
    payload.pop("id_slot", None)
    payload.pop("slot_id", None)
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


# ---------------------------------------------------------------- Freigabe (PC mit dem Modell)

class StationServer:
    """Rückrufe aus Server-Threads: backend(), loaded(), models(), load(id), on_knock(anfrage), on_activity(),
    on_report, on_file, on_remote."""

    def __init__(self, name: str, sid: str, devices: dict, bind: str = "0.0.0.0", port: int = PORT,
                 allow_switch: bool = True, owner: str = ""):
        self.name, self.sid, self.bind, self.port = name, sid, bind, port
        # Kennung → {"name", "owner", "key", "client", "time"} – dasselbe Objekt wie in config.json
        self.devices = devices
        self.allow_switch, self.owner = allow_switch, owner
        self.backend = self.loaded = self.models = self.load = None
        self.on_knock = self.on_activity = None
        self.knocks: dict[str, dict] = {}
        self.active: dict[str, int] = {}   # Gerät → laufende Anfragen ans Modell
        self.seen: dict[str, float] = {}   # Gerät → letzte Anfrage
        self.cond = threading.Condition()
        self.discoverable = True
        self.discovery_port = PORT         # Tests: ein anderer
        self.httpd: ThreadingHTTPServer | None = None
        self._udp: socket.socket | None = None
        self._reading = threading.BoundedSemaphore(MAX_PENDING)
        self._request_ids: dict[str, int] = {}
        self._request_lock = threading.Lock()
        self._open: set = set()            # Verbindungen zum eigenen llama-server (stop() trennt sie)
        self.direct: direkt.Host | None = None   # zusätzlich ohne VPN erreichbar
        # Fernarbeit: Gerät → {"seen", "status", "queue"}
        self.remote: dict[str, dict] = {}
        self.on_report = self.on_file = self.on_remote = None

    # ------------------------------------------------------------ Start/Stopp

    def start(self):
        server = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"  # eine Anfrage je Verbindung
            timeout = READ_TIMEOUT

            def log_message(self, *args):
                pass

            def do_GET(self):
                server._dispatch(self, "GET")

            def do_POST(self):
                server._dispatch(self, "POST")

        self.httpd = room._LimitedHTTPServer((self.bind, self.port), Handler)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        if self.discoverable and (room.in_lan(self.bind) or self.bind == "127.0.0.1" and self.discovery_port != PORT):
            threading.Thread(target=room.answer_search, args=(self, DISCOVERY_MAGIC, self.info), daemon=True).start()

    def open_direct(self, secret: str, on_change=None):
        """Auch ohne VPN erreichbar. Hinein kommen gekoppelte Geräte und, zum Koppeln, wer den Code mit secret hat."""
        self.close_direct()
        self.direct = direkt.Host(self.sid, bytes.fromhex(secret), lambda: [
            bytes.fromhex(d["key"]) for d in list(self.devices.values())] + [bytes.fromhex(secret)],
            lambda sock: self.httpd.adopt(sock), on_change)
        self.direct.start()

    def close_direct(self):
        direct, self.direct = self.direct, None
        if direct:
            direct.close()

    def stop(self):
        self.close_direct()
        httpd, self.httpd = self.httpd, None
        if httpd:
            httpd.shutdown()
            httpd.server_close()
        udp, self._udp = self._udp, None
        if udp:
            try:
                udp.close()
            except OSError:
                pass
        with self.cond:
            socks = list(self._open)
            self.cond.notify_all()
        for sock in socks:  # laufende Antworten enden mit der Freigabe
            _hard_close(sock)

    def info(self) -> dict:
        return {"v": PROTOCOL, "name": self.name, "sid": self.sid, "port": self.port, "owner": self.owner,
                "direkt": self.direct is not None}

    def addresses(self) -> list[str]:
        """Bekommen die Geräte beim Koppeln."""
        if self.bind not in ("0.0.0.0", ""):
            return [self.bind]
        return [ip for ip, _kind in room.local_addresses()][:8]

    def active_devices(self) -> list[str]:
        with self.cond:
            return [kid for kid, n in self.active.items() if n > 0]

    # ------------------------------------------------------------ HTTP

    def _dispatch(self, h: BaseHTTPRequestHandler, method: str):
        h.ms_started = False
        h.close_connection = True
        auth = None
        try:
            route = urllib.parse.urlsplit(h.path)
            if route.path == "/api/koppeln":  # ohne Signatur – den Schlüssel gibt es erst danach
                self._reply(h, 200, self._pair_route(h, method, route))
                return
            if route.path == "/api/info" and method == "GET":
                self._reply(h, 200, self.info())
                return
            auth = self._authenticate(h, method)
            self._serve(h, method, route, *auth)
        except StationError as e:
            self._fail(h, auth, e.code, str(e))
        except (ValueError, KeyError, TypeError, RecursionError) as e:
            self._fail(h, auth, 400, f"Ungültige Anfrage: {e}")
        except (OSError, http.client.HTTPException):
            pass  # ohne letzten Rahmen verwirft das Relay die Antwort

    def _fail(self, h, auth, code: int, message: str):
        """Einem schon geprüften Gerät signiert (dem Relay ist nur das echt)."""
        if h.ms_started:
            return
        try:
            if auth:
                self._reply_signed(h, auth[1], auth[2], code, {"error": message})
            else:
                self._reply(h, code, {"error": message})
        except OSError:
            pass

    def _authenticate(self, h, method: str) -> tuple:
        """→ (Gerät, Schlüssel, Anfrage-ID, Modell, Inhalt)."""
        dev = h.headers.get("X-MS-Geraet", "")
        with self.cond:
            d = self.devices.get(dev) if DEVICE_RE.fullmatch(dev) else None
            key = bytes.fromhex(d["key"]) if d else None
        if not key:
            raise StationError(401, f"Dieses Gerät ist bei „{self.name}“ nicht (mehr) gekoppelt – bitte neu koppeln "
                                    "(Netzwerk → Im Heimnetz suchen).")
        ts, rid = h.headers.get("X-MS-Zeit", ""), h.headers.get("X-MS-Anfrage", "")
        if not (ts.isascii() and ts.isdigit()) or abs(time.time() - int(ts)) > room.MAX_CLOCK_SKEW:
            raise StationError(401, "Zeitstempel fehlt oder weicht zu stark ab (Uhrzeit der Rechner prüfen).")
        model = h.headers.get("X-MS-Modell", "")
        if not RID_RE.fullmatch(rid) or (model and not MODEL_ID_RE.fullmatch(model)):
            raise StationError(400, "Ungültige Anfrage.")
        length = h.headers.get("Content-Length") or "0"
        # nur Ziffern: „-1“ läse sonst ohne Grenze
        if not (length.isascii() and length.isdigit()):
            raise StationError(400, "Ungültige Länge der Anfrage.")
        if int(length) > MAX_BODY:
            raise StationError(413, "Anfrage zu groß.")
        mac = _request_mac(key, method, h.path, ts, rid, model)
        with self._read_body(h, int(length), mac) as f:
            if not hmac.compare_digest(h.headers.get("X-MS-Signatur", "").encode(), mac.hexdigest().encode()):
                raise StationError(401, "Falsche Signatur – bitte das Gerät neu koppeln.")
            self._check_replay(rid, int(ts))
            body = f.read()
        with self.cond:
            self.seen[dev] = time.time()
        return dev, key, rid, model, body

    def _read_body(self, h, length: int, mac):
        """In eine temporäre Datei: Vor der Prüfung soll niemand den Speicher füllen."""
        if not self._reading.acquire(timeout=30):
            raise StationError(503, "Gerade kommen zu viele Anfragen an – bitte gleich noch einmal versuchen.")
        f = tempfile.SpooledTemporaryFile(max_size=1 << 20)
        try:
            left = length
            while left:
                chunk = h.rfile.read(min(left, 1 << 20))
                if not chunk:
                    raise ConnectionError("Verbindung abgebrochen.")
                mac.update(chunk)
                f.write(chunk)
                left -= len(chunk)
            f.seek(0)
            return f
        except BaseException:
            f.close()
            raise
        finally:
            self._reading.release()

    def _check_replay(self, rid: str, ts: int):
        """Jede Anfrage-ID gilt nur einmal (gegen mitgeschnittene Anfragen)."""
        now = time.time()
        with self._request_lock:
            if rid in self._request_ids:
                raise StationError(409, "Diese Anfrage kam schon einmal – Wiederholung abgewiesen.")
            if len(self._request_ids) >= 4096:  # abgelaufene vergessen (ihr Zeitstempel wird ohnehin abgelehnt)
                self._request_ids = {k: v for k, v in self._request_ids.items() if v >= now}
            self._request_ids[rid] = ts + room.MAX_CLOCK_SKEW + 1

    @staticmethod
    def _reply(h, code: int, data: dict):
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        h.send_response(code)
        h.send_header("Content-Type", "application/json; charset=utf-8")
        h.send_header("Content-Length", str(len(raw)))
        h.end_headers()
        h.wfile.write(raw)

    @staticmethod
    def _reply_signed(h, key: bytes, rid: str, code: int, data: dict):
        frames = _Frames(h, key, rid, code, "application/json")
        frames.send(json.dumps(data, ensure_ascii=False).encode("utf-8"))
        frames.finish()

    def _serve(self, h, method: str, route, dev: str, key: bytes, rid: str, model: str, body: bytes):
        if (method, route.path) in FORWARD:
            self._forward(h, method, dev, key, rid, model, body)
            return
        if (method, route.path) == ("GET", "/api/modelle"):
            data = self._model_list()
        elif (method, route.path) == ("POST", "/api/datei"):
            name = room.safe_file_name(urllib.parse.parse_qs(route.query).get("name", [""])[0]) or "Datei"
            if self.on_file:
                self.on_file(dev, name, body)
            data = {"ok": True, "name": name}
        elif method == "POST" and route.path in ("/api/laden", "/api/auftrag", "/api/bericht"):
            d = json.loads(body or b"{}")
            if not isinstance(d, dict):
                raise StationError(400, "Ungültige Anfrage.")
            if route.path == "/api/laden":
                data = {"modell": self._load(str(d.get("id", "")))}
            elif route.path == "/api/auftrag":
                data = self._fetch(dev, d)
            else:
                events = [e for e in (d.get("ereignisse") or [])[:500] if isinstance(e, dict)]
                if events and self.on_report:
                    self.on_report(dev, events)
                data = {"ok": True}
        else:
            raise StationError(404, "Unbekannter Pfad.")
        self._reply_signed(h, key, rid, 200, data)

    # ------------------------------------------------------------ Fernarbeit

    def _fetch(self, dev: str, d: dict) -> dict:
        """Das Gerät holt Aufträge ab (wartet bis REMOTE_WAIT) und meldet, was es kann."""
        wait = min(REMOTE_WAIT, max(0.0, float(d.get("wait", REMOTE_WAIT))))
        status = d.get("status") if isinstance(d.get("status"), dict) else {}
        now = time.time()
        with self.cond:
            r = self.remote.setdefault(dev, {"queue": deque(), "seen": 0.0, "status": {}})
            fresh = now - r["seen"] > REMOTE_READY
            r["seen"], r["status"] = now, _clean_status(status)
        if fresh and self.on_remote:
            self.on_remote()
        deadline = now + wait
        with self.cond:
            while (not r["queue"] and time.time() < deadline and self.httpd is not None
                   and dev in self.devices):
                self.cond.wait(max(0.05, deadline - time.time()))
            cmds = [c for t, c in r["queue"] if time.time() - t <= REMOTE_READY]
            r["queue"].clear()
            r["seen"] = time.time()
        return {"befehle": cmds}

    def send(self, dev: str, cmd: dict) -> bool:
        """Befehl an ein Gerät; False, wenn es gerade nicht bereit ist."""
        with self.cond:
            r = self.remote.get(dev)
            if not r or dev not in self.devices or time.time() - r["seen"] > REMOTE_READY:
                return False
            r["queue"].append((time.time(), dict(cmd)))
            self.cond.notify_all()
        return True

    def ready(self, dev: str) -> dict | None:
        """Stand eines Geräts, das gerade Aufträge abholt."""
        with self.cond:
            r = self.remote.get(dev)
            if r and dev in self.devices and time.time() - r["seen"] <= REMOTE_READY:
                return dict(r["status"])
        return None

    # ------------------------------------------------------------ Modelle

    def _model_list(self) -> dict:
        loaded = self.loaded() if self.loaded else None
        models = (self.models() if self.models else []) if self.allow_switch else ([loaded] if loaded else [])
        return {"v": PROTOCOL, "name": self.name, "sid": self.sid, "wechseln": self.allow_switch,
                "direkt": self.direct is not None,
                "geladen": (loaded or {}).get("id", ""), "info": loaded,
                "modelle": [{"id": m["id"], "name": m["name"], "size": int(m.get("size") or 0),
                             "vision": bool(m.get("vision"))} for m in models]}

    def _load(self, mid: str) -> dict:
        loaded = self.loaded() if self.loaded else None
        if loaded and loaded["id"] == mid:
            return loaded
        if not self.allow_switch:
            now = f"„{loaded['name']}“" if loaded else "kein Modell"
            raise StationError(403, f"Auf „{self.name}“ dürfen Geräte keine Modelle laden – dort ist gerade {now} "
                                    "geladen.")
        if not self.models or not any(m["id"] == mid for m in self.models()):
            raise StationError(404, f"Dieses Modell gibt es auf „{self.name}“ nicht (mehr) – bitte die Modelle "
                                    "aktualisieren.")
        if not self.load:
            raise StationError(503, "Hier lassen sich keine Modelle laden.")
        return self.load(mid)

    def _forward(self, h, method: str, dev: str, key: bytes, rid: str, model: str, body: bytes):
        """Anfrage an den eigenen llama-server, dessen Antwort Stück für Stück signiert zurück."""
        target = self.backend() if self.backend else None
        if not target:
            raise StationError(503, f"Auf „{self.name}“ ist gerade kein Sprachmodell geladen.")
        base_url, api_key, loaded_id = target
        if model and model != loaded_id:
            raise StationError(409, f"Auf „{self.name}“ ist inzwischen ein anderes Modell geladen – bitte das Modell "
                                    "neu laden.")
        if urllib.parse.urlsplit(h.path).path == "/v1/chat/completions":
            body = _clean_chat(body)
        url = urllib.parse.urlsplit(base_url)
        conn = http.client.HTTPConnection(url.hostname, url.port, timeout=MODEL_TIMEOUT)
        done, sock = threading.Event(), None
        self._busy(dev, 1)
        try:
            try:
                conn.connect()
                sock = conn.sock  # conn gibt ihn her, sobald die Antwort begonnen hat
                with self.cond:
                    self._open.add(sock)
                _when_closed(h.connection, lambda: _hard_close(sock), done)
                if self.httpd is None:  # gerade beendet
                    _hard_close(sock)
                conn.request(method, h.path, body=body if method == "POST" else None,
                             headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"})
                resp = conn.getresponse()
            except (OSError, http.client.HTTPException) as e:
                raise StationError(502, f"Das Sprachmodell auf „{self.name}“ antwortet nicht ({e}).") from None
            frames = _Frames(h, key, rid, resp.status, (resp.getheader("Content-Type") or "")[:100])
            while data := resp.read1(65536):
                frames.send(data)
            frames.finish()
        finally:
            done.set()
            conn.close()
            with self.cond:
                self._open.discard(sock)
            self._busy(dev, -1)

    def _busy(self, dev: str, delta: int):
        with self.cond:
            before = self.active.get(dev, 0) > 0
            n = self.active.get(dev, 0) + delta
            if n > 0:
                self.active[dev] = n
            else:
                self.active.pop(dev, None)
            self.seen[dev] = time.time()
        if before != (n > 0) and self.on_activity:
            self.on_activity()

    # ------------------------------------------------------------ Koppeln

    def _pair_route(self, h, method: str, route) -> dict:
        query = {k: v[0] for k, v in urllib.parse.parse_qs(route.query).items()}
        if method == "GET":
            return self._pair_status(query)
        length = h.headers.get("Content-Length") or "0"
        if not (length.isascii() and length.isdigit()) or int(length) > 4096:
            raise StationError(413, "Anfrage zu groß.")
        body = h.rfile.read(int(length)) if int(length) else b""
        data = json.loads(body) if body else {}
        if not isinstance(data, dict):
            raise StationError(400, "Ungültige Anfrage.")
        return self._pair(data, h.client_address[0])

    def _pair(self, d: dict, ip: str) -> dict:
        """Schlüssel berechnen (er bleibt hier), die Oberfläche fragen lassen."""
        device = clean_name(d.get("geraet"))
        if not device:
            raise StationError(400, "Der Gerätename fehlt.")
        owner = clean_name(d.get("name"))
        try:
            peer = int(str(d.get("pub", ""))[:600], 16)
        except ValueError:
            raise StationError(400, "Ungültige Anfrage.") from None
        now = time.time()
        with self.cond:
            for kid, k in list(self.knocks.items()):
                if now - k["time"] > room.KNOCK_TTL:
                    self.knocks.pop(kid, None)
            waiting = [k for k in self.knocks.values() if k["status"] == "wartet"]
            if len(waiting) >= room.MAX_KNOCKS:
                raise StationError(429, "Gerade warten zu viele Anfragen – bitte später noch einmal.")
            if any(k["ip"] == ip for k in waiting):
                raise StationError(429, "Von diesem Rechner wartet schon eine Anfrage.")
            if any(k["ip"] == ip and k["status"] == "abgelehnt" and now - k["time"] < room.REJECT_PAUSE
                   for k in self.knocks.values()):
                raise StationError(429, "Die Anfrage wurde gerade abgelehnt – bitte etwas warten.")
            kid, private = secrets.token_hex(8), room.dh_private()
            try:
                key, code = device_key(room.dh_secret(private, peer), kid)
            except ValueError:
                raise StationError(400, "Ungültige Anfrage.") from None
            self.knocks[kid] = {"id": kid, "geraet": device, "name": owner, "client": str(d.get("client", ""))[:40],
                                "ip": ip, "time": now, "status": "wartet", "key": key.hex(), "code": code}
        if self.on_knock:
            self.on_knock({"id": kid, "geraet": device, "name": owner, "ip": ip, "code": code})
        return {**self.info(), "id": kid, "pub": format(room.dh_public(private), "x"), "adressen": self.addresses()}

    def _pair_status(self, q: dict) -> dict:
        """Long-Polling: „wartet“, „zugelassen“, „abgelehnt“ oder „unbekannt“ – nie der Schlüssel."""
        kid = str(q.get("id", ""))
        deadline = time.time() + min(room.KNOCK_WAIT, max(0.0, float(q.get("wait", room.KNOCK_WAIT))))
        with self.cond:
            while True:
                k = self.knocks.get(kid)
                if not k:
                    return {"status": "unbekannt"}
                if k["status"] != "wartet" or time.time() >= deadline or not self.httpd:
                    return {"status": k["status"]}
                self.cond.wait(max(0.05, deadline - time.time()))

    def decide(self, kid: str, allow: bool) -> bool:
        """Nur aus der eigenen Oberfläche; False, wenn die Anfrage nicht mehr offen ist."""
        with self.cond:
            k = self.knocks.get(kid)
            if not k or k["status"] != "wartet":
                return False
            k["status"] = "zugelassen" if allow else "abgelehnt"
            if allow:
                self.devices[kid] = {"name": k["geraet"], "owner": k["name"], "key": k["key"], "client": k["client"],
                                     "time": datetime.now().isoformat(timespec="seconds")}
            self.cond.notify_all()
        return True

    def revoke(self, kid: str) -> bool:
        """Gerät entfernen – seine nächste Anfrage scheitert."""
        with self.cond:
            gone = self.devices.pop(kid, None)
            self.active.pop(kid, None)
            self.remote.pop(kid, None)
            self.cond.notify_all()
        return bool(gone)


def _clean_status(status: dict) -> dict:
    """Nur bekannte Felder und begrenzte Länge."""
    tools = status.get("werkzeuge") if isinstance(status.get("werkzeuge"), list) else []
    return {"werkzeuge": [str(t)[:40] for t in tools[:12]], "beschaeftigt": bool(status.get("beschaeftigt")),
            "modell": str(status.get("modell") or "")[:80]}


# ---------------------------------------------------------------- Gerät (nutzt das Modell)

def _plain(url: str, data: dict | None = None, timeout: float = 15) -> dict:
    try:
        return room.ask_plain(url, data, timeout)
    except room.RoomError as e:
        raise StationError(e.code, str(e)) from None


def _station_info(d: dict, host: str, port: int) -> dict:
    name, sid = clean_name(d.get("name")), str(d.get("sid", ""))
    if not name or not SID_RE.fullmatch(sid):
        raise StationError(502, "Unter dieser Adresse läuft keine Monhip-Rechenstation.")
    try:
        p = int(d.get("port") or port)
    except (TypeError, ValueError):
        p = port
    return {"host": host, "port": p if 0 < p < 65536 else port, "name": name, "sid": sid,
            "owner": clean_name(d.get("owner")), "direkt": bool(d.get("direkt"))}


def probe(host: str, port: int = PORT, timeout: float = 5) -> dict:
    """Läuft unter host:port eine Rechenstation?"""
    return _station_info(_plain(room.base_url(host, port) + "/api/info", timeout=timeout), host, port)


def probe_direct(sid: str, secret: bytes) -> dict:
    """Wie probe, mit einem Kopplungscode und von überall; „guest“ ist der offene Weg dorthin (Aufrufer schließt)."""
    guest = direkt.Guest(sid, secret)
    try:
        guest.connect()
        info = _station_info(_plain(room.base_url("127.0.0.1", guest.port) + "/api/info"), room.DIRECT, PORT)
        if info["sid"] != sid:
            raise StationError(502, "Unter dieser Adresse läuft keine Monhip-Rechenstation.")
        return {**info, "guest": guest}
    except BaseException:
        guest.close()
        raise


def discover(timeout: float = room.DISCOVERY_WAIT, port: int = PORT, targets=None) -> list[dict]:
    """[{"host", "port", "name", "sid", "owner", "direkt"}] im Heimnetz; blockiert etwa timeout Sekunden."""
    def read(d: dict, host: str) -> dict:
        try:
            return _station_info(d, host, port)
        except StationError as e:
            raise ValueError(str(e)) from None

    return sorted(room.ask_lan(DISCOVERY_MAGIC, port, timeout, targets, read), key=lambda s: (s["name"].lower(), s["host"]))


class Pairing:
    """Bei einer Rechenstation koppeln (wie teamwork_netz.Knock); station() ist danach der Eintrag für config.json.
    guest: über diese Direktverbindung statt über die Adresse."""

    def __init__(self, host: str, port: int, device: str, owner: str = "", client: str = "",
                 guest: direkt.Guest | None = None):
        self.host, self.port = host, port
        self.base = room.base_url("127.0.0.1", guest.port) if guest else room.base_url(host, port)
        private = room.dh_private()
        res = _plain(self.base + "/api/koppeln", {"geraet": device, "name": owner, "client": client,
                                                 "pub": format(room.dh_public(private), "x")})
        try:
            self.id = str(res["id"])
            if not DEVICE_RE.fullmatch(self.id):
                raise ValueError(self.id)
            info = _station_info(res, host, port)
            key, self.code = device_key(room.dh_secret(private, int(str(res["pub"]), 16)), self.id)
        except (KeyError, ValueError, TypeError, StationError):
            raise StationError(502, "Die Rechenstation hat unerwartet geantwortet.") from None
        self.name, self.sid, self.station_port = info["name"], info["sid"], info["port"]
        self._key, self.direct = key.hex(), info["direkt"]
        extra = res.get("adressen") if isinstance(res.get("adressen"), list) else []
        self.addrs = list(dict.fromkeys(([] if guest else [host]) + [
            a for a in extra[:8] if isinstance(a, str) and _valid_ip(a)]))

    def status(self, wait: float = room.KNOCK_WAIT) -> str:
        res = _plain(f"{self.base}/api/koppeln?id={self.id}&wait={wait:g}", timeout=wait + 15)
        return str(res.get("status", "unbekannt"))

    def station(self) -> dict:
        return {"sid": self.sid, "name": self.name, "addrs": self.addrs, "port": self.station_port,
                "geraet": self.id, "key": self._key, "models": [], "direkt": self.direct}


def valid_station(st) -> bool:
    try:
        return (isinstance(st, dict) and bool(SID_RE.fullmatch(str(st["sid"])))
                and bool(DEVICE_RE.fullmatch(str(st["geraet"]))) and len(bytes.fromhex(str(st["key"]))) == 32
                and isinstance(st.get("addrs"), list) and bool(st["addrs"] or st.get("direkt")))
    except (KeyError, ValueError, TypeError):
        return False


# Rechenstation (sid) → offener Weg, gemeinsam für alle StationLinks; er schließt sich nach einer Weile ohne Nutzung
_guests: dict[str, direkt.Guest] = {}
_guests_lock = threading.Lock()


def direct_guest(sid: str, key: bytes) -> direkt.Guest:
    with _guests_lock:
        guest = _guests.get(sid)
        if guest is None or guest.key != key or guest.closed:
            if guest:
                guest.close()
            guest = _guests[sid] = direkt.Guest(sid, key)
        return guest


def direct_connected(sid: str) -> bool:
    guest = _guests.get(sid)
    return guest is not None and guest.connected


def close_direct(sid: str | None = None):
    """Die Direktverbindung zu einer oder zu allen Rechenstationen beenden."""
    with _guests_lock:
        for s in [sid] if sid else list(_guests):
            guest = _guests.pop(s, None)
            if guest:
                guest.close()


class StationLink:
    """Signierte Anfragen, geprüfte Antworten; die zuletzt erreichbare Adresse zuerst, die Direktverbindung zuletzt."""

    def __init__(self, station: dict):
        self.name, self.sid = str(station.get("name") or "Rechenstation"), str(station.get("sid", ""))
        self.direct = bool(station.get("direkt"))
        self.key = bytes.fromhex(str(station["key"]))
        self.device = str(station["geraet"])
        self.port = int(station.get("port") or PORT)
        self.addrs = [a for a in dict.fromkeys(station.get("addrs") or []) if isinstance(a, str) and a]
        self.host: str | None = None  # zuletzt erreichbar

    def _hosts(self) -> list[str]:
        return sorted(self.addrs, key=lambda a: a != self.host)

    def open(self, method: str, path: str, body: bytes = b"", timeout: float = MODEL_TIMEOUT, model: str = "",
             on_connect=None):
        """→ (Anschluss, Antwort, Status, Inhaltstyp, Prüfer); Anschluss und Antwort schließt der Aufrufer.
        on_connect(Anschluss) kommt vor dem Senden: Wer ihn schließt, beendet auch das Warten auf die Antwort."""
        rid, ts = secrets.token_hex(12), str(int(time.time()))
        mac = _request_mac(self.key, method, path, ts, rid, model)
        mac.update(body)
        headers = {"X-MS-Geraet": self.device, "X-MS-Zeit": ts, "X-MS-Anfrage": rid,
                   "X-MS-Signatur": mac.hexdigest(), "Content-Type": "application/json"}
        if model:
            headers["X-MS-Modell"] = model
        sock, host = self._connect()
        if on_connect:
            on_connect(sock)
        conn = http.client.HTTPConnection(host, self.port)
        conn.sock = sock
        try:
            sock.settimeout(timeout)
            conn.request(method, path, body=body if method == "POST" else None, headers=headers)
            resp = conn.getresponse()
        except (OSError, http.client.HTTPException) as e:
            sock.close()
            raise ConnectionError(f"Die Verbindung zu „{self.name}“ ist abgebrochen ({e}).") from None
        self.host = host
        status = resp.getheader("X-MS-Status", "")
        if not status.isdigit():  # unsignierte Absage (z. B. nicht mehr gekoppelt)
            with sock, resp:
                message = room.reply_error(resp.read(65536)) or f"HTTP {resp.status}"
            raise StationError(resp.status if resp.status >= 400 else 502, message)
        ctype = resp.getheader("X-MS-Typ", "")
        return sock, resp, int(status), ctype, _reply_mac(self.key, rid, int(status), ctype)

    def _connect(self) -> tuple[socket.socket, str]:
        if self.direct and direct_connected(self.sid):
            return self._through_direct()
        try:
            return connect_any(self._hosts(), self.port, room.REACH_TIMEOUT if self.direct else CONNECT_TIMEOUT)
        except OSError as e:
            if self.direct:
                return self._through_direct()
            raise ConnectionError(f"„{self.name}“ ist nicht erreichbar – läuft Monhip dort mit „Modell freigeben“, und "
                                  f"bist du im Heimnetz bzw. im VPN? ({e})") from None

    def _through_direct(self) -> tuple[socket.socket, str]:
        guest = direct_guest(self.sid, self.key)
        guest.connect()
        return socket.create_connection(("127.0.0.1", guest.port), CONNECT_TIMEOUT), room.DIRECT

    def send_file(self, path, name: str) -> dict:
        with open(path, "rb") as f:
            data = f.read(MAX_REMOTE_FILE + 1)
        if len(data) > MAX_REMOTE_FILE:
            raise StationError(413, f"Die Datei ist zu groß (höchstens {MAX_REMOTE_FILE // 1024 ** 2} MB).")
        return self.call("POST", "/api/datei?" + urllib.parse.urlencode({"name": name}), raw=data, timeout=600)

    def call(self, method: str, path: str, data: dict | None = None, timeout: float = 15,
             raw: bytes | None = None) -> dict:
        """Signierte JSON-Anfrage → geprüfte Antwort. raw: diese Bytes statt JSON."""
        body = raw if raw is not None else (
            json.dumps(data, ensure_ascii=False).encode("utf-8") if data is not None else b"")
        sock, resp, status, _ctype, mac = self.open(method, path, body, timeout)
        try:
            with sock, resp:
                raw = b"".join(_frames(resp, mac, MAX_JSON))
        except (OSError, http.client.HTTPException) as e:
            raise ConnectionError(f"Die Verbindung zu „{self.name}“ ist abgebrochen ({e}).") from None
        if status >= 400:
            raise StationError(status, room.reply_error(raw) or f"HTTP {status}")
        try:
            result = json.loads(raw or b"{}")
        except ValueError:
            result = None
        if not isinstance(result, dict):
            raise StationError(502, "Ungültige Antwort der Rechenstation.")
        return result


class Relay:
    """Für Monhip ein lokaler llama-server: reicht jede Anfrage signiert weiter und gibt eine Antwort erst frei, wenn
    ihre Signatur stimmt – bei einem Strom die Zeilen sofort, sein Ende erst danach."""

    def __init__(self, link: StationLink, model: str, local_key):
        self.link, self.model, self.local_key = link, model, local_key
        self.httpd: ThreadingHTTPServer | None = None
        self.port: int | None = None
        self._open: set = set()
        self._lock = threading.Lock()

    @property
    def running(self) -> bool:
        return self.httpd is not None

    def start(self):
        relay = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"  # für den Strom in Stücken (chunked)
            timeout = READ_TIMEOUT

            def log_message(self, *args):
                pass

            def do_GET(self):
                relay._handle(self, "GET")

            def do_POST(self):
                relay._handle(self, "POST")

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        httpd.daemon_threads = True
        self.httpd, self.port = httpd, httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()

    def stop(self):
        httpd, self.httpd = self.httpd, None
        if httpd:
            httpd.shutdown()
            httpd.server_close()
        with self._lock:
            socks, self._open = list(self._open), set()
        for sock in socks:
            _hard_close(sock)

    @staticmethod
    def _stream(h, resp, mac):
        """Ganze Zeilen sofort, „data: [DONE]“ erst, wenn die Signatur der ganzen Antwort stimmt; sonst ein Fehler im
        Strom, an dem Monhip abbricht."""
        def chunk(data: bytes):
            if data:
                h.wfile.write(b"%x\r\n%s\r\n" % (len(data), data))

        line, hold = bytearray(), None
        try:
            for data in _frames(resp, mac):
                if hold is not None:
                    hold += data
                    continue
                line += data
                cut = line.rfind(b"\n") + 1
                if not cut:
                    continue
                ready, line = bytes(line[:cut]), bytearray(line[cut:])
                m = _DONE_RE.search(ready)
                if m:
                    hold, ready = bytearray(ready[m.start():]) + line, ready[:m.start()]
                    line = bytearray()
                chunk(ready)
        except (StationError, OSError, http.client.HTTPException) as e:
            message = str(e) if isinstance(e, StationError) else "Die Verbindung zur Rechenstation ist abgebrochen."
            event = json.dumps({"error": {"code": 502, "message": message, "type": "rechenstation"}},
                               ensure_ascii=False)
            chunk(f"\ndata: {event}\n\n".encode("utf-8"))  # angefangene Zeilen bleiben weg
        else:
            chunk(bytes(hold or b"") + bytes(line))
        h.wfile.write(b"0\r\n\r\n")

    @staticmethod
    def _error(h, code: int, message: str):
        """Fehler wie von llama.cpp – so zeigt Monhip ihn wie jeden anderen."""
        raw = json.dumps({"error": {"code": code, "message": message, "type": "rechenstation"}},
                         ensure_ascii=False).encode("utf-8")
        try:
            h.send_response(code)
            h.send_header("Content-Type", "application/json; charset=utf-8")
            h.send_header("Content-Length", str(len(raw)))
            h.send_header("Connection", "close")
            h.end_headers()
            h.wfile.write(raw)
        except OSError:
            pass

    def _handle(self, h, method: str):
        h.close_connection = True
        path = urllib.parse.urlsplit(h.path).path
        if not hmac.compare_digest(h.headers.get("Authorization", "").encode(),
                                   f"Bearer {self.local_key()}".encode()):
            self._error(h, 401, "Falscher Schlüssel.")
            return
        if (method, path) not in FORWARD:
            self._error(h, 404, "Über eine Rechenstation nicht verfügbar.")
            return
        length = h.headers.get("Content-Length") or "0"
        if not (length.isascii() and length.isdigit()) or int(length) > MAX_BODY:
            self._error(h, 413, "Anfrage zu groß.")
            return
        done, sock, h.ms_started = threading.Event(), None, False

        def connected(s: socket.socket):
            """„Stopp“ wirkt so auch, solange das Modell noch liest und nichts zurückkommt."""
            nonlocal sock
            sock = s
            with self._lock:
                self._open.add(s)
            _when_closed(h.connection, lambda: _hard_close(s), done)
            if self.httpd is None:  # gerade beendet
                _hard_close(s)

        try:
            body = _read_exact(h.rfile, int(length)) if int(length) else b""
            _sock, resp, status, ctype, mac = self.link.open(method, h.path, body, model=self.model,
                                                             on_connect=connected)
            with resp:
                self._answer(h, resp, status, ctype, mac)
        except (StationError, OSError, http.client.HTTPException) as e:
            if not h.ms_started:  # mitten im Strom: ohne Abschluss verwertet Monhip die Antwort nicht
                self._error(h, e.code if isinstance(e, StationError) else 502,
                            str(e) or "Die Verbindung zur Rechenstation ist abgebrochen.")
        finally:
            done.set()
            if sock:
                sock.close()
                with self._lock:
                    self._open.discard(sock)

    def _answer(self, h, resp, status: int, ctype: str, mac):
        stream = ctype.startswith("text/event-stream")
        data = b"" if stream else b"".join(_frames(resp, mac, MAX_JSON))
        h.send_response(status)
        h.send_header("Content-Type", ctype or "application/json")
        if stream:
            h.send_header("Cache-Control", "no-cache")
            h.send_header("Transfer-Encoding", "chunked")
        else:
            h.send_header("Content-Length", str(len(data)))
        h.send_header("Connection", "close")
        h.end_headers()
        h.ms_started = True
        if stream:
            self._stream(h, resp, mac)
        else:
            h.wfile.write(data)


class RemoteModel:
    """In der Modellauswahl wie eine Modelldatei (str() ist der Eintrag für „last_model“)."""

    def __init__(self, station: dict, info: dict):
        self.sid = str(station.get("sid", ""))
        self.station = clean_name(station.get("name"), "Rechenstation")
        self.id = str(info.get("id", ""))
        self.title = str(info.get("name") or "Modell")[:80]
        try:
            self.size = max(0, int(info.get("size") or 0))
        except (TypeError, ValueError):
            self.size = 0
        self.vision = bool(info.get("vision"))

    @property
    def name(self) -> str:
        return f"{self.title} · {self.station}"

    stem = name

    def __str__(self) -> str:
        return f"{REMOTE_PREFIX}{self.sid}/{self.id}"

    def __repr__(self) -> str:
        return f"RemoteModel({self})"

    def __eq__(self, other) -> bool:
        return isinstance(other, RemoteModel) and str(other) == str(self)

    def __hash__(self) -> int:
        return hash(str(self))
