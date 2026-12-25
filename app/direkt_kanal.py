"""Direktverbindung: Aus Paketen, die verloren gehen oder sich überholen, wird ein zuverlässiger Bytestrom (Channel),
und darin laufen beliebig viele TCP-Verbindungen nebeneinander (Streams)."""

import socket
import struct
import threading
from time import perf_counter

DATA, ACK = 1, 2                  # Nummer (4), Sendezeit (6), Inhalt · erwartete Nummer (4), Sendezeit (6), Bits
START = 11
PIECE = 1150                      # Byte je Paket, mit Kopf und Verschlüsselung unter 1200
AHEAD = 8192                      # so viele Pakete darf eines vorauseilen, das auf ein verlorenes warten muss
WINDOW_MAX = 2048                 # Pakete unterwegs
QUEUE = 64 << 10                  # Byte, die auf den Versand warten dürfen; ist mehr unterwegs, die Hälfte davon
LOSS = 0.05                       # so viel Verlust je Umlauf ist noch kein Stau (etwa im WLAN)
JAM = 0.05, 0.1                   # Sekunden Rückstau im Router: ab da bei Verlust bremsen bzw. nicht mehr zulegen

OPEN, BYTES, CREDIT, CLOSE = 1, 2, 3, 4
HEAD = struct.Struct(">BIH")      # Art, Nummer der Verbindung, Länge
CHUNK = 16384
STREAM_WINDOW = 2 << 20           # Byte je Verbindung, die der Empfänger noch nicht weitergegeben hat
MAX_STREAMS = 64


class Channel:
    """send(Paket) schickt ein Paket los, on_bytes(Daten) meldet lückenlos Empfangenes. receive() und tick() gehören dem
    Netzwerk-Thread, write() darf jeder."""

    def __init__(self, send, on_bytes):
        self._send, self._on_bytes = send, on_bytes
        self._lock = threading.Condition(threading.RLock())
        self.closed = False
        # Empfang: nächste erwartete Nummer, zu früh Gekommenes und dasselbe als Bits (Bit 0 = erwartete + 1)
        self._want, self._early, self._bits, self._ack_due = 0, {}, 0, False
        self._stamp = 0                                      # jüngste empfangene Sendezeit; geht zurück
        # Versand: unterwegs sind Nummer → [Zeitpunkt, Inhalt, wiederholt?]
        self._out = bytearray()
        self._open: dict[int, list] = {}
        self._lost: dict[int, None] = {}
        self._next = self._base = self._seen = 0
        self._window, self._limit = 32.0, float(WINDOW_MAX)
        self._newest = self._moved = 0.0
        self._round, self._flown, self._missed = 0.0, 0, 0   # dieser Umlauf: Beginn, gesendet, verloren
        self._low = self._smooth = self._spread = 0.0   # Laufzeit: kleinste, mittlere, Schwankung
        self._timeout = 0.5

    # ------------------------------------------------------------ Empfang

    def receive(self, packet: bytes, now: float):
        if len(packet) < START:
            return
        number, stamp = int.from_bytes(packet[1:5]), int.from_bytes(packet[5:START])
        if packet[0] == ACK:
            self._acked(number, stamp / 1e6, int.from_bytes(packet[START:], "little"), now)
        elif packet[0] == DATA:
            self._ack_due, self._stamp = True, max(self._stamp, stamp)
            gap = number - self._want
            if gap == 0:
                pieces = [packet[START:]]
                while (piece := self._early.pop(self._want + len(pieces), None)) is not None:
                    pieces.append(piece)
                self._want += len(pieces)
                self._bits >>= len(pieces)
                self._on_bytes(b"".join(pieces))
            elif 0 < gap < AHEAD and number not in self._early:
                self._early[number] = packet[START:]
                self._bits |= 1 << gap - 1

    def tick(self, now: float):
        """Nach jedem Schwung Pakete und regelmäßig: Empfang bestätigen, bei Funkstille nachhaken."""
        if self._ack_due:
            self._ack_due = False
            self._send(bytes((ACK,)) + self._want.to_bytes(4) + self._stamp.to_bytes(6) +
                       self._bits.to_bytes((self._bits.bit_length() + 7) // 8, "little"))
        if self._open and now - self._moved > self._timeout:
            with self._lock:
                if self._open:
                    number = next(iter(self._open))
                    self._lost.pop(number, None)
                    self._moved, self._timeout = now, min(2.0, self._timeout * 2)
                    self._post(number, now)

    # ------------------------------------------------------------ Versand

    def write(self, data: bytes, wait: bool = True) -> bool:
        """Anhängen und abschicken; wait: solange schon viel wartet, blockieren. False nach dem Ende."""
        with self._lock:
            while wait and not self._room() and not self.closed:
                self._lock.wait(1)
            if self.closed:
                return False
            now = perf_counter()
            if not self._open and now - self._moved > 1:  # nach einer Pause vorsichtig anfangen
                self._window = min(self._window, 64.0)
            self._out += data
            self._push(now)
        return True

    def _room(self) -> bool:
        return len(self._out) <= max(QUEUE, int(self._window) * PIECE // 2)

    def _push(self, now: float):
        while len(self._open) - len(self._lost) < self._window:
            if self._lost:
                number = next(iter(self._lost))
                del self._lost[number]
                self._post(number, now)
            elif self._out:
                if not self._open:
                    self._moved = now
                self._open[self._next] = [0.0, bytes(self._out[:PIECE]), None]
                del self._out[:PIECE]
                self._next += 1
                self._post(self._next - 1, now)
            else:
                break

    def _post(self, number: int, now: float):
        entry = self._open[number]
        entry[0], entry[2] = now, entry[2] is not None
        self._flown += 1
        self._send(bytes((DATA,)) + number.to_bytes(4) + int(now * 1e6).to_bytes(6) + entry[1])

    def _acked(self, want: int, stamp: float, bits: int, now: float):
        """want: Alles davor ist da; bits: was dahinter schon da ist; stamp: Sendezeit des jüngsten Pakets dort."""
        with self._lock:
            if want < self._base or want > self._next:
                return
            busy = len(self._open) - len(self._lost) >= self._window / 2
            arrived = list(range(self._base, want))
            self._seen >>= want - self._base
            self._base = want
            fresh = bits & ~self._seen
            self._seen |= bits
            while fresh:
                low = fresh & -fresh
                arrived.append(want + low.bit_length())
                fresh ^= low
            count = 0
            for number in arrived:
                if self._open.pop(number, None):
                    count += 1
                    self._lost.pop(number, None)
            if self._newest < stamp <= now:
                self._newest = stamp
                self._measure(now - stamp)
                self._find_lost()
            if count:
                self._moved = now
                self._timeout = min(2.0, max(0.2, self._smooth + 4 * self._spread) + 0.05)
                self._steer(now, count if busy else 0)
            self._push(now)
            if self._room():
                self._lock.notify_all()

    def _measure(self, sample: float):
        if not self._low:
            self._low, self._smooth, self._spread = sample, sample, sample / 2
        self._low = min(self._low, sample)
        self._spread += (abs(sample - self._smooth) - self._spread) / 4
        self._smooth += (sample - self._smooth) / 8

    def _find_lost(self):
        """Verloren ist, was deutlich früher abging als etwas, das schon ankam (RFC 8985)."""
        edge = self._newest - max(0.01, self._smooth / 4)
        for number, (sent, _piece, again) in self._open.items():
            if sent <= edge:
                if number not in self._lost:
                    self._lost[number] = None
                    self._missed += 1
            elif not again:
                break

    def _steer(self, now: float, arrived: int):
        """Wie viel darf unterwegs sein? Gebremst wird bei Stau, nicht bei jedem verlorenen Paket."""
        jam = self._smooth - self._low
        if now - self._round > self._smooth:
            if self._missed > max(2, LOSS * self._flown) or self._missed and jam > JAM[0]:
                self._window = self._limit = max(8.0, self._window * 0.7)
            self._round, self._flown, self._missed = now, 0, 0
        elif jam < JAM[1]:
            self._window = min(WINDOW_MAX, self._window + (
                arrived if self._window < self._limit else 2 * arrived / self._window))

    def new_path(self):
        """Die Verbindung läuft jetzt über einen anderen Weg: Laufzeit neu messen."""
        with self._lock:
            self._low = 0.0

    def close(self):
        with self._lock:
            self.closed = True
            self._out.clear()
            self._open.clear()
            self._lost.clear()
            self._lock.notify_all()


# ---------------------------------------------------------------- TCP-Verbindungen im Kanal

def no_delay(sock: socket.socket):
    """Kleine Stücke sofort weitergeben, statt auf mehr zu warten."""
    try:
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    except OSError:  # unter Linux ist ein Paar kein TCP
        pass


class Streams:
    """serve(sock) bekommt jede Verbindung, die die Gegenstelle öffnet; ohne serve öffnet nur diese Seite."""

    def __init__(self, send, serve=None):
        self.channel = Channel(send, self._bytes)
        self.serve = serve
        self.last_used = perf_counter()
        self._lock = threading.Lock()
        self._open: dict[int, _Stream] = {}
        self._next = 0
        self._in = bytearray()

    def __len__(self) -> int:
        return len(self._open)

    def open(self, sock: socket.socket):
        """Diese lokale Verbindung durch den Kanal führen."""
        with self._lock:
            self._next += 1
            stream = self._open[self._next] = _Stream(self, self._next, sock)
        self.frame(OPEN, stream.number)
        stream.start()

    def frame(self, kind: int, number: int, data: bytes = b"", wait: bool = True) -> bool:
        return self.channel.write(HEAD.pack(kind, number, len(data)) + data, wait)

    def _bytes(self, data: bytes):
        """Netzwerk-Thread: darf nie warten."""
        self._in += data
        while len(self._in) >= HEAD.size:
            kind, number, n = HEAD.unpack_from(self._in)
            if len(self._in) < HEAD.size + n:
                return
            body = bytes(self._in[HEAD.size:HEAD.size + n])
            del self._in[:HEAD.size + n]
            stream = self._open.get(number)
            if kind == OPEN and stream is None and self.serve:
                self._accept(number)
            elif stream and kind == BYTES:
                stream.receive(body)
            elif stream and kind == CREDIT and n == 4:
                stream.grant(int.from_bytes(body))
            elif stream and kind == CLOSE:
                stream.end()

    def _accept(self, number: int):
        if len(self._open) >= MAX_STREAMS:
            self.frame(CLOSE, number, wait=False)
            return
        ours, theirs = socket.socketpair()
        stream = self._open[number] = _Stream(self, number, ours)
        stream.start()
        no_delay(theirs)
        try:
            self.serve(theirs)
        except Exception:  # noqa: BLE001 – der Server wird gerade beendet
            theirs.close()

    def gone(self, number: int):
        self._open.pop(number, None)
        self.last_used = perf_counter()

    def close(self):
        self.channel.close()
        for stream in list(self._open.values()):
            stream.kill()


class _Stream:
    """Eine TCP-Verbindung mit einem Thread je Richtung."""

    def __init__(self, owner: Streams, number: int, sock: socket.socket):
        self.owner, self.number, self.sock = owner, number, sock
        self._cond = threading.Condition()
        self._credit = STREAM_WINDOW    # so viel nimmt die Gegenstelle noch an
        self._inbox: list[bytes] = []
        self._waiting = self._written = 0
        self._ended = self._dead = False
        self._threads = 2
        sock.settimeout(1.0)
        no_delay(sock)

    def start(self):
        for work in (self._outward, self._inward):
            threading.Thread(target=work, name="Direktverbindung", daemon=True).start()

    # ------------------------------------------------------------ vom Netzwerk-Thread

    def receive(self, data: bytes):
        with self._cond:
            self._waiting += len(data)
            if self._waiting > 2 * STREAM_WINDOW:       # hält sich nicht an die Absprache
                self._dead = True
            else:
                self._inbox.append(data)
            self._cond.notify_all()

    def grant(self, amount: int):
        with self._cond:
            self._credit = min(self._credit + amount, STREAM_WINDOW)
            self._cond.notify_all()

    def end(self):
        """Die Gegenstelle hat geschlossen: noch schreiben, was da ist."""
        with self._cond:
            self._ended = True
            self._cond.notify_all()

    def kill(self):
        with self._cond:
            self._dead = True
            self._cond.notify_all()

    # ------------------------------------------------------------ die beiden Richtungen

    def _outward(self):
        try:
            while not self._dead:
                try:
                    data = self.sock.recv(CHUNK)
                except TimeoutError:
                    continue
                if not data:
                    break
                with self._cond:
                    while self._credit <= 0 and not (self._dead or self._ended):
                        self._cond.wait()
                    self._credit -= len(data)
                if not self.owner.frame(BYTES, self.number, data):
                    break
        except OSError:
            pass
        self.owner.frame(CLOSE, self.number)
        self.end()
        self._finished()

    def _inward(self):
        try:
            while True:
                with self._cond:
                    while not (self._inbox or self._ended or self._dead):
                        self._cond.wait()
                    data = b"".join(self._inbox)
                    self._inbox.clear()
                if self._dead:
                    raise ConnectionError
                if not data:
                    self.sock.shutdown(socket.SHUT_RDWR)  # weckt auch die andere Richtung
                    break
                self._write(data)
        except OSError:
            with self._cond:
                self._dead = True
                self._cond.notify_all()
        self._finished()

    def _write(self, data: bytes):
        view = memoryview(data)
        while view:
            if self._dead:
                raise ConnectionError
            try:
                view = view[self.sock.send(view):]
            except TimeoutError:
                pass
        with self._cond:
            self._waiting -= len(data)
        self._written += len(data)
        if self._written >= STREAM_WINDOW // 4:
            self.owner.frame(CREDIT, self.number, self._written.to_bytes(4))
            self._written = 0

    def _finished(self):
        with self._cond:
            self._threads -= 1
            if self._threads:
                return
        if self._dead:  # abgebrochen: Wer noch liest, soll es als Fehler sehen, nicht als Ende
            linger = struct.pack("hh" if hasattr(socket, "SO_EXCLUSIVEADDRUSE") else "ii", 1, 0)
            try:
                self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, linger)
            except OSError:
                pass
        self.sock.close()
        self.owner.gone(self.number)
