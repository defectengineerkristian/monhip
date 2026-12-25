"""Tests für die Direktverbindung (app/direkt*.py): Wegsuche, Verschlüsselung, zuverlässiger Kanal bei Verlust, Tunnel,
Teamwork und Rechenstation darüber – alles auf 127.0.0.1 mit einem nachgebauten Vermittlungsdienst.
python -m unittest discover -s progress/tests -p test_direkt.py"""

import base64
import hashlib
import http.client
import json
import os
import random
import re
import secrets
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "app"))

import backend
import direkt
import direkt_dtls
import direkt_ice
import direkt_kanal
import rechenstation_netz as net
import teamwork_netz as room
import test_rechenstation as station_test


class Service:
    """Vermittlungsdienst wie PeerJS (ohne TLS) und STUN-Server."""

    def __init__(self):
        self.tcp = socket.create_server(("127.0.0.1", 0))
        self.udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.udp.bind(("127.0.0.1", 0))
        self.clients: dict[str, socket.socket] = {}
        self.seen: list = []                     # alles, was der Dienst erfährt
        self.down = False                        # nimmt an und legt gleich wieder auf
        for work in (self._accept, self._stun):
            threading.Thread(target=work, daemon=True).start()

    def close(self):
        self.tcp.close()
        self.udp.close()
        self.drop()

    def drop(self):
        """Alle Verbindungen abreißen lassen."""
        for s in list(self.clients.values()):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def _stun(self):
        while True:
            try:
                packet, address = self.udp.recvfrom(2048)
            except ConnectionResetError:
                continue
            except OSError:
                return
            tid = packet[8:20]
            self.udp.sendto(direkt_ice.message(direkt_ice.RESPONSE, tid, [
                (direkt_ice.XOR_ADDRESS, direkt_ice.write_address(address, tid))]), address)

    def _accept(self):
        while True:
            try:
                s, _ = self.tcp.accept()
            except OSError:
                return
            if self.down:
                s.close()
            else:
                threading.Thread(target=self._client, args=(s,), daemon=True).start()

    @staticmethod
    def _send(s: socket.socket, message: dict):
        data = json.dumps(message).encode()
        n = len(data)
        s.sendall((bytes((0x81, n)) if n < 126 else bytes((0x81, 126)) + n.to_bytes(2)) + data)

    def _client(self, s: socket.socket):
        me = ""
        try:
            with s, s.makefile("rb") as f:
                head = b""
                while not head.endswith(b"\r\n\r\n"):
                    head += f.readline() or b"\r\n\r\n"
                self.seen.append(head.decode())
                me = re.search(r"id=(\w+)", head.decode())[1]
                key = re.search(rb"Sec-WebSocket-Key: (\S+)", head)[1]
                proof = hashlib.sha1(key + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest()
                s.sendall(b"HTTP/1.1 101 Switching Protocols\r\nSec-WebSocket-Accept: "
                          + base64.b64encode(proof) + b"\r\n\r\n")
                self.clients[me] = s
                self._send(s, {"type": "OPEN"})
                while True:
                    kind, n = f.read(2)
                    n = n & 127
                    n = int.from_bytes(f.read(2)) if n == 126 else n
                    mask, data = f.read(4), f.read(n)
                    data = bytes(b ^ mask[i & 3] for i, b in enumerate(data))
                    if kind & 15 == 8:
                        return
                    if kind & 15 == 9:
                        s.sendall(b"\x8a\x00")
                        continue
                    message = json.loads(data)
                    if message["type"] == "HEARTBEAT":
                        continue
                    self.seen.append(message)
                    target = self.clients.get(message["dst"])
                    if target:
                        self._send(target, {**message, "src": me})
                    else:
                        self._send(s, {"type": "EXPIRE", "src": message["dst"], "dst": me})
        except (OSError, ValueError, TypeError):
            pass
        finally:
            if self.clients.get(me) is s:
                del self.clients[me]


def wait_for(condition, seconds: float = 5) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.01)
    return False


class Local(unittest.TestCase):
    """Nachgebauter Dienst, nur die eigene Adresse 127.0.0.1 – ohne eigene Tests."""

    def setUp(self):
        self.service = Service()
        self.addCleanup(self.service.close)
        for target, name, value in (
                (direkt, "SERVICE", ("127.0.0.1", self.service.tcp.getsockname()[1], False)),
                (direkt_ice, "STUN_SERVER", ("127.0.0.1", self.service.udp.getsockname()[1])),
                (direkt_ice, "own_addresses", lambda: ["127.0.0.1"]), (direkt_ice, "SETTLE", 0.02),
                (room, "REACH_TIMEOUT", 0.2), (net, "CONNECT_TIMEOUT", 0.2),
                (room._LimitedHTTPServer, "serve_forever", lambda s: ThreadingHTTPServer.serve_forever(s, 0.02))):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def dead_port(self) -> int:
        """Hier antwortet niemand (und Windows wiederholt den Versuch nicht sekundenlang)."""
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            return s.getsockname()[1]


# ---------------------------------------------------------------- Teile

class Stun(unittest.TestCase):
    """Prüfwerte aus RFC 5769."""
    PASSWORD, TID = b"VOkJxbRl1RmTxUk/WvJxBt", bytes.fromhex("b7e7a701bc34d686fa87dfae")

    def test_known_request_and_response(self):
        request = bytes.fromhex(
            "000100582112a442b7e7a701bc34d686fa87dfae802200105354554e207465737420636c69656e74002400046e0001ff80290008"
            "932ff9b151263b36000600096576746a3a68367659202020000800149aeaa70cbfd8cb56781ef2b5b2d3f249c1b571a280280004"
            "e57a3bcf")
        found = direkt_ice.attributes(request)
        self.assertEqual(found[direkt_ice.USERNAME][1], b"evtj:h6vY")
        self.assertTrue(direkt_ice.genuine(request, found, self.PASSWORD))
        self.assertFalse(direkt_ice.genuine(request, found, b"falsch"))
        changed = request[:30] + b"X" + request[31:]
        self.assertFalse(direkt_ice.genuine(changed, direkt_ice.attributes(changed), self.PASSWORD))
        self.assertEqual(direkt_ice.read_address(bytes.fromhex("0001a147e112a643"), self.TID), ("192.0.2.1", 32853))
        self.assertEqual(direkt_ice.read_address(bytes.fromhex(
            "0002a1470113a9faa5d3f179bc25f4b5bed2b9d9"), self.TID), ("2001:db8:1234:5678:11:2233:4455:6677", 32853))

    def test_own_messages(self):
        for address in (("203.0.113.9", 47821), ("2001:db8::7", 5)):
            value = direkt_ice.write_address(address, self.TID)
            self.assertEqual(direkt_ice.read_address(value, self.TID), address)
        m = direkt_ice.message(direkt_ice.REQUEST, self.TID, [(direkt_ice.USERNAME, b"abc")], b"k")
        self.assertTrue(direkt_ice.genuine(m, direkt_ice.attributes(m), b"k"))

    def test_garbage_is_survived(self):
        rnd = random.Random(1)
        for n in range(300):
            packet = rnd.randbytes(n % 60)
            found = direkt_ice.attributes(packet)
            direkt_ice.genuine(packet, found, b"k")
            direkt_ice.read_address(packet[:20], self.TID)


class Box(unittest.TestCase):
    def test_seal(self):
        key = os.urandom(16)
        box = direkt_dtls.seal(key, b"an wen", b"Inhalt")
        self.assertEqual(direkt_dtls.unseal(key, b"an wen", box), b"Inhalt")
        for k, bound, b in ((os.urandom(16), b"an wen", box), (key, b"an andere", box), (key, b"an wen", box[:-1]),
                            (key, b"an wen", box[:14] + b"X" + box[15:]), (key, b"an wen", b"kurz")):
            self.assertIsNone(direkt_dtls.unseal(k, bound, b))
        self.assertEqual(direkt_dtls.unseal(key, b"", direkt_dtls.seal(key, b"", b"")), b"")

    def test_known_value(self):
        """AES-GCM nach NIST (Prüffall 4 aus „The Galois/Counter Mode of Operation“)."""
        key, iv = bytes.fromhex("feffe9928665731c6d6a8f9467308308"), bytes.fromhex("cafebabefacedbaddecaf888")
        plain = bytes.fromhex("d9313225f88406e5a55909c5aff5269a86a7a9531534f7da2e4c303d8a318a721c3c0c95956809532fcf0e24"
                              "49a6b525b16aedf5aa0de657ba637b39")
        bound = bytes.fromhex("feedfacedeadbeeffeedfacedeadbeefabaddad2")
        out = direkt_dtls._aes(key, iv, bound, plain, None)
        self.assertEqual((out[:8].hex(), out[-16:].hex()), ("42831ec221777424", "5bc94fbc3221a5db94fae95ae7121a47"))


class Lossy:
    """Zwei Kanäle an einer schlechten Leitung, in gespielter Zeit."""

    def __init__(self, seed: int, loss: float, delay: float = 0.02, jitter: float = 0.0):
        self.now, self.rnd, self.loss, self.delay, self.jitter = 100.0, random.Random(seed), loss, delay, jitter
        self.wires: list = []
        self.got = [bytearray(), bytearray()]
        self.ends = [direkt_kanal.Channel(lambda p, i=i: self._send(1 - i, p), self.got[i].extend) for i in (0, 1)]

    def _send(self, to: int, packet: bytes):
        if self.rnd.random() >= self.loss:
            self.wires.append((self.now + self.delay + self.rnd.random() * self.jitter, len(self.wires), to, packet))

    def run(self, seconds: float, done=lambda: False) -> bool:
        end = self.now + seconds
        while self.now < end and not done():
            self.now += 0.005
            due = sorted(w for w in self.wires if w[0] <= self.now)
            self.wires = [w for w in self.wires if w[0] > self.now]
            for _, _, to, packet in due:
                self.ends[to].receive(packet, self.now)
            for end_ in self.ends:
                end_.tick(self.now)
        return done()


class Reliable(unittest.TestCase):
    def transfer(self, size: int, **line) -> Lossy:
        net_ = Lossy(**line)
        a, b = os.urandom(size), os.urandom(size // 3)
        with mock.patch.object(direkt_kanal, "perf_counter", lambda: net_.now):
            net_.ends[0].write(a, wait=False)
            net_.ends[1].write(b, wait=False)
            done = net_.run(120, lambda: len(net_.got[1]) == len(a) and len(net_.got[0]) == len(b))
            self.assertTrue(done, "nicht alles angekommen")
            net_.run(1)
        self.assertEqual(net_.got[1], a)
        self.assertEqual(net_.got[0], b)
        self.assertFalse(net_.ends[0]._open or net_.ends[1]._open)      # alles bestätigt, nichts wird wiederholt
        return net_

    def test_everything_arrives_in_order(self):
        for seed, line in enumerate(({"loss": 0}, {"loss": 0.05}, {"loss": 0.3}, {"loss": 0.02, "jitter": 0.06},
                                     {"loss": 0, "jitter": 0.1})):
            with self.subTest(**line):
                self.transfer(400_000, seed=seed, **line)

    def test_single_losses_do_not_slow_it_down(self):
        fast, lossy = self.transfer(3_000_000, seed=1, loss=0), self.transfer(3_000_000, seed=2, loss=0.01)
        self.assertLess(lossy.now - 100, 3 * (fast.now - 100))

    def test_last_packet_lost(self):
        """Danach kommt nichts mehr, woran der Verlust auffiele."""
        line = Lossy(3, 0)
        with mock.patch.object(direkt_kanal, "perf_counter", lambda: line.now):
            line.loss = 1
            line.ends[0].write(b"allein", wait=False)
            line.loss = 0
            self.assertTrue(line.run(1.5, lambda: line.got[1] == b"allein"))

    def test_garbage_is_survived(self):
        rnd, got = random.Random(4), []
        channel = direkt_kanal.Channel(lambda p: None, got.append)
        channel.write(b"x" * 5000, wait=False)
        for n in range(1, 400):
            channel.receive(bytes((n % 4,)) + rnd.randbytes(n % 40), 1.0)
        channel.tick(2.0)
        self.assertLess(len(channel._early), direkt_kanal.AHEAD)

    def test_end_releases_waiting_writers(self):
        channel, result = direkt_kanal.Channel(lambda p: None, lambda d: None), []
        channel.write(b"x" * 500_000)
        t = threading.Thread(target=lambda: result.append(channel.write(b"y")))
        t.start()
        time.sleep(0.05)
        self.assertEqual(result, [])
        channel.close()
        t.join(2)
        self.assertEqual(result, [False])


# ---------------------------------------------------------------- Verbindung

BIG = random.Random(5).randbytes(3_000_000)


class Echo(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    gone = threading.Event()

    def log_message(self, *args):
        pass

    def _reply(self, data: bytes):
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/endlos":
            self.send_response(200)
            self.end_headers()
            try:
                while True:
                    self.wfile.write(b"wort ")
                    time.sleep(0.02)
            except OSError:
                Echo.gone.set()
            return
        self._reply(BIG if self.path == "/gross" else self.client_address[0].encode())

    def do_POST(self):
        self._reply(hashlib.sha256(self.rfile.read(int(self.headers["Content-Length"]))).hexdigest().encode())


class Tunnel(Local):
    def setUp(self):
        super().setUp()
        Echo.gone.clear()
        self.httpd = room._LimitedHTTPServer(("127.0.0.1", 0), Echo)
        self.addCleanup(self.httpd.server_close)
        self.ident, self.key = direkt.new_ident(), b"geheim"
        self.host = self.open_host()
        self.guest = self.open_guest(self.key)

    def open_host(self) -> direkt.Host:
        host = direkt.Host(self.ident, b"marke", lambda: [b"von jemand anderem", self.key], self.httpd.adopt)
        host.start()
        self.addCleanup(host.close)
        self.assertTrue(wait_for(lambda: host.state == "bereit"))
        return host

    def open_guest(self, key: bytes, ident: str = "") -> direkt.Guest:
        guest = direkt.Guest(ident or self.ident, key)
        self.addCleanup(guest.close)
        return guest

    def ask(self, path: str = "/", body: bytes | None = None) -> bytes:
        c = http.client.HTTPConnection("127.0.0.1", self.guest.port, timeout=20)
        try:
            c.request("GET" if body is None else "POST", path, body)
            return c.getresponse().read()
        finally:
            c.close()

    def test_requests_and_files_both_ways(self):
        self.assertEqual(self.ask().decode(), "Direktverbindung")
        answers = []
        jobs = [threading.Thread(target=lambda: answers.append(self.ask("/gross") == BIG)),
                threading.Thread(target=lambda: answers.append(
                    self.ask("/", BIG).decode() == hashlib.sha256(BIG).hexdigest()))]
        jobs += [threading.Thread(target=lambda: answers.append(self.ask() == b"Direktverbindung")) for _ in range(12)]
        for t in jobs:
            t.start()
        for t in jobs:
            t.join(30)
        self.assertEqual(answers, [True] * 14)
        self.assertEqual(self.host.guests, 1)                        # alles durch dieselbe Verbindung
        self.assertTrue(wait_for(lambda: not len(self.guest._link.streams)))

    def test_the_service_learns_no_names_and_no_addresses(self):
        self.guest.connect()
        text = json.dumps(self.service.seen)
        for word in ("candidate:", "srflx", "monhip", "geheim", self.ident, socket.gethostname()):
            self.assertNotIn(word.lower(), text.lower())
        self.assertEqual({m["type"] for m in self.service.seen if isinstance(m, dict)}, {"OFFER", "ANSWER"})

    def test_wrong_key_wrong_ident_and_no_service(self):
        with mock.patch.object(direkt, "ANSWER_WITHIN", 0.7):
            for guest in (self.open_guest(b"falsch"), self.open_guest(self.key, direkt.new_ident())):
                with self.assertRaises(direkt.DirectError) as cm:
                    guest.connect()
                self.assertEqual(str(cm.exception), direkt.NOT_THERE)
        self.assertEqual(self.host.guests, 0)
        self.service.down = True
        with self.assertRaises(direkt.DirectError) as cm:
            self.open_guest(self.key).connect()
        self.assertIn("Vermittlungsdienst", str(cm.exception))
        c = http.client.HTTPConnection("127.0.0.1", self.guest.port, timeout=10)
        with self.assertRaises(OSError):                             # kein Hängen, sondern ein Fehler
            c.request("GET", "/")
            c.getresponse()

    def test_changed_description_is_refused(self):
        """Der Dienst könnte die Beschreibungen vertauschen – dann passt die Bindung nicht mehr."""
        link = direkt.Link(True)
        self.addCleanup(link.close)
        a, b = secrets.token_hex(16), secrets.token_hex(16)
        m = {**direkt._pack("OFFER", a, b, link, link.offer(), b"k"), "src": a}
        self.assertEqual(direkt._unpack(m, "OFFER", a, b, b"k")[1], link.ice.candidates)
        self.assertIsNone(direkt._unpack(m, "OFFER", a, b, b"anderer"))
        self.assertIsNone(direkt._unpack(m, "OFFER", a, secrets.token_hex(16), b"k"))
        m["payload"]["sdp"]["sdp"] = m["payload"]["sdp"]["sdp"].replace("fingerprint:sha-256 ", "fingerprint:sha-256 0")
        self.assertIsNone(direkt._unpack(m, "OFFER", a, b, b"k"))
        for bad in ({}, {"payload": None}, {"payload": {"sdp": []}}, {**m, "payload": 7}):
            self.assertIsNone(direkt._unpack(bad, "OFFER", a, b, b"k"))

    def test_other_certificate_is_refused(self):
        a, b = direkt.Link(True), direkt.Link(False)
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        offer, foreign = a.offer(), direkt_dtls.Certificate().fingerprint
        answer = b.answer(offer, a.ice.candidates)
        a.accept(re.sub(r"(sha-256 )\S+", rf"\g<1>{foreign}", answer), b.ice.candidates)
        self.assertTrue(a.changed.wait(10))
        self.assertEqual(a.state, "beendet")
        self.assertIn("anderes Zertifikat", a.reason)

    def test_closing_reaches_the_server(self):
        c = http.client.HTTPConnection("127.0.0.1", self.guest.port, timeout=10)
        c.request("GET", "/endlos")
        r = c.getresponse()
        self.assertEqual(r.read(10), b"wort wort ")
        r.close()
        c.close()
        self.assertTrue(Echo.gone.wait(3))

    def test_broken_connection_is_an_error_not_an_end(self):
        c = http.client.HTTPConnection("127.0.0.1", self.guest.port, timeout=10)
        c.request("GET", "/endlos")
        r = c.getresponse()
        r.read(10)
        self.guest._link.close()
        with self.assertRaises(OSError):
            while r.read(10):
                pass
        c.close()
        self.assertEqual(self.ask(), b"Direktverbindung")            # die nächste Anfrage baut neu auf
        self.assertTrue(Echo.gone.wait(3))

    def test_host_ends_and_comes_back(self):
        self.guest.connect()
        self.host.close()
        self.assertTrue(wait_for(lambda: not self.guest.connected))
        self.assertTrue(wait_for(lambda: not self.service.clients))
        self.open_host()
        self.assertEqual(self.ask(), b"Direktverbindung")

    def test_switched_off_while_someone_calls(self):
        keys = self.host._keys
        self.host._keys = lambda: self.host.close() or keys()        # genau während ein Anruf ankommt
        with mock.patch.object(direkt, "ANSWER_WITHIN", 0.7), self.assertRaises(direkt.DirectError):
            self.guest.connect()
        self.assertTrue(wait_for(lambda: not self.host._links, 1))   # nichts halb Aufgebautes bleibt liegen

    def test_service_may_fail_while_connected(self):
        self.guest.connect()
        self.service.drop()
        self.assertTrue(wait_for(lambda: self.host.state == "gestört"))
        self.assertEqual(self.ask(), b"Direktverbindung")
        self.assertTrue(wait_for(lambda: self.host.state == "bereit"))   # meldet sich von selbst wieder an

    def test_idle_connection_ends(self):
        self.ask()
        with mock.patch.object(direkt, "IDLE", 0.1):
            self.assertTrue(wait_for(lambda: not self.guest.connected))
        self.assertEqual(self.ask(), b"Direktverbindung")

    def test_no_threads_are_left(self):
        self.ask()
        self.guest.close()
        self.host.close()
        self.assertTrue(wait_for(lambda: not [t for t in threading.enumerate() if t.name == "Direktverbindung"]))


# ---------------------------------------------------------------- Teamwork und Rechenstation

class Room(Local):
    def setUp(self):
        super().setUp()
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.server = room.RoomServer("Raum", room.new_key(), "127.0.0.1", 0, self.dir / "raum" / "raum.json")
        self.server.discoverable = False
        self.server.start()
        self.addCleanup(self.server.stop)
        self.ident = direkt.new_ident()

    def client(self, key: str = "", guest: str = "") -> room.RoomClient:
        inv = room.parse_invite(room.make_invite("127.0.0.1", self.dead_port(), key or self.server.key, "Raum",
                                                 guest, self.ident))
        self.assertEqual(inv["direct"], self.ident)
        c = room.RoomClient(inv["host"], inv["port"], inv["key"], {"name": "Max", "ai": "Max-KI"}, lambda *a: None,
                            inv["guest"], inv["direct"])
        self.addCleanup(c.stop)
        return c

    def open_direct(self):
        self.server.open_direct(self.ident)
        self.assertTrue(wait_for(lambda: self.server.direct.state == "bereit"))

    def test_join_post_and_files_without_vpn(self):
        self.open_direct()
        c = self.client()
        self.assertEqual(c.join()["members"][0]["name"], "Max")
        self.assertTrue(c.direct.connected)
        c.post("human", "Hallo")
        self.assertEqual([m["text"] for m in self.server.messages.values()][-1], "Hallo")
        (self.dir / "bild.png").write_bytes(BIG[:900_000])
        info = c.upload(self.dir / "bild.png", "bild.png")
        c.download(info["id"], self.dir / "zurueck.png")
        self.assertEqual((self.dir / "zurueck.png").read_bytes(), BIG[:900_000])
        c.leave()
        self.assertTrue(wait_for(lambda: not self.server.direct.guests))

    def test_known_address_needs_no_direct_connection(self):
        self.open_direct()
        c = room.RoomClient("127.0.0.1", self.server.port, self.server.key, {"name": "Max", "ai": "Max-KI"},
                            lambda *a: None, direct=self.ident)
        self.addCleanup(c.stop)
        c.join()
        self.assertIsNone(c.direct)
        self.assertEqual(len(self.service.seen), 1)                  # nur die Anmeldung des Gastgebers

    def test_back_to_the_address_once_it_answers(self):
        """Wieder zu Hause oder VPN eingeschaltet: Nach einem Abbruch zählt erst die Adresse."""
        self.open_direct()
        c = self.client()
        c.join()
        c.start()
        c.address = "127.0.0.1", self.server.port
        with mock.patch.object(direkt, "ANSWER_WITHIN", 0.7):
            self.server.close_direct()
            self.assertTrue(wait_for(lambda: c.direct is None, 8))
        c.post("human", "wieder da")
        self.assertTrue(wait_for(lambda: c.state == "ok"))

    def test_own_key_of_a_guest_and_revoking(self):
        self.open_direct()
        knock = room.Knock("127.0.0.1", self.server.port, "Max", "Max-KI")
        self.server.decide(knock.id, True)
        inv = room.parse_invite(knock.invite())
        self.assertEqual(inv["direct"], self.ident)
        c = self.client(inv["key"], inv["guest"])
        c.join()
        self.server.revoke(knock.id)
        with self.assertRaises(room.RoomError):
            c.post("human", "noch da?")
        with mock.patch.object(direkt, "ANSWER_WITHIN", 0.7), self.assertRaises(direkt.DirectError):
            self.client(inv["key"], inv["guest"]).join()

    def test_old_invites_and_switched_off(self):
        self.assertEqual(room.parse_invite(room.make_invite("h", 1, "k", "R"))["direct"], "")
        self.assertEqual(room.parse_invite(room.make_invite("h", 1, "k", "R", direct="../x"))["direct"], "")
        with self.assertRaises(direkt.DirectError):
            self.client().join()

    def test_short_file_is_an_error(self):
        """Ein Abbruch mitten in der Datei darf keine halbe Datei als fertig hinterlassen."""
        class Half(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Length", "5000")
                self.end_headers()
                self.wfile.write(b"x" * 1000)

        httpd = station_test._serve(Half)
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        c = room.RoomClient("127.0.0.1", httpd.server_address[1], "k", {}, lambda *a: None)
        with self.assertRaises(OSError):
            c.download("0" * 24, self.dir / "halb.bin")
        self.assertEqual([p.name for p in self.dir.iterdir()], ["raum"] if (self.dir / "raum").exists() else [])


class Station(Local):
    """Rechenstation, deren Adressen vom Gerät aus nicht erreichbar sind."""

    def setUp(self):
        super().setUp()
        station_test.StationBase.setUp(self)
        self.addCleanup(net.close_direct)
        self.secret = secrets.token_hex(16)
        self.srv.addresses = lambda: ["127.0.0.1"]
        self.srv.info = lambda: {**net.StationServer.info(self.srv), "port": self.closed}
        self.closed = self.dead_port()

    def open_direct(self):
        self.srv.open_direct(self.secret)
        self.assertTrue(wait_for(lambda: self.srv.direct.state == "bereit"))

    def pair(self) -> dict:
        sid, secret = net.parse_code("Hier ist er: " + net.make_code(self.srv.sid, self.secret).lower() + ".")
        info = net.probe_direct(sid, secret)
        self.addCleanup(info["guest"].close)
        self.assertEqual((info["name"], info["host"]), ("PC-Test", "Direktverbindung"))
        k = net.Pairing(info["host"], info["port"], "Laptop-Test", guest=info["guest"])
        self.assertEqual(k.status(wait=1), "zugelassen")
        self.assertEqual((self.knocks[-1]["code"], self.knocks[-1]["ip"]), (k.code, "Direktverbindung"))
        return k.station()

    def test_code(self):
        code = net.make_code("0123456789abcdef", "ff" * 16)
        self.assertRegex(code, r"^MSPC-[A-Z2-7]{39}$")
        self.assertEqual(net.parse_code(code), ("0123456789abcdef", b"\xff" * 16))
        for bad in ("", "192.168.0.20", "MSPC-ABC", code + "A", "MSRAUM-abc"):
            self.assertIsNone(net.parse_code(bad))

    def test_pair_and_chat_without_vpn(self):
        self.open_direct()
        st = self.pair()
        self.assertTrue(net.valid_station(st) and st["direkt"])
        link = net.StationLink(st)
        self.assertTrue(link.call("GET", "/api/modelle")["direkt"])
        self.assertEqual(link.host, "Direktverbindung")
        self.assertTrue(net.direct_connected(self.srv.sid))
        text, calls, _ = backend.chat_turn(station_test.StationBase.relay(self, st), [
            {"role": "user", "content": "Hi"}], {}, None, threading.Event(), lambda kind, data: None)
        self.assertEqual((text, calls[0]["function"]["name"]), ("Hallo Welt", "rechnen"))

    def test_stop_reaches_the_model(self):
        self.open_direct()
        base = station_test.StationBase.relay(self, self.pair())
        station_test.FakeLlama.slow.set()
        stop = threading.Event()
        backend.chat_turn(base, [{"role": "user", "content": "Hi"}], {}, None, stop,
                          lambda kind, data: stop.set() if kind == "content" else None)
        self.assertTrue(station_test.FakeLlama.closed.wait(2))

    def test_removed_device_and_switched_off(self):
        self.open_direct()
        st = self.pair()
        link = net.StationLink(st)
        link.call("GET", "/api/modelle")
        self.srv.revoke(st["geraet"])
        with self.assertRaises(net.StationError) as cm:              # die offene Verbindung nützt nichts mehr
            link.call("GET", "/api/modelle")
        self.assertEqual(cm.exception.code, 401)
        net.close_direct()
        with mock.patch.object(direkt, "ANSWER_WITHIN", 0.7), self.assertRaises(direkt.DirectError):
            link.call("GET", "/api/modelle")
        with self.assertRaises(ConnectionError) as cm:               # ohne Direktverbindung: gar nicht erst versuchen
            net.StationLink({**st, "direkt": False}).call("GET", "/api/modelle")
        self.assertIn("VPN", str(cm.exception))

    def test_address_first(self):
        self.open_direct()
        st = {**self.pair(), "port": self.srv.port}
        seen = len(self.service.seen)
        link = net.StationLink(st)
        link.call("GET", "/api/modelle")
        self.assertEqual((link.host, len(self.service.seen)), ("127.0.0.1", seen))

    def test_first_reachable_address_counts(self):
        with socket.create_server(("127.0.0.1", 0)) as server:
            port = server.getsockname()[1]
            begun = time.monotonic()
            sock, host = net.connect_any(["192.0.2.1", "192.0.2.2", "127.0.0.1"], port, 3)
            sock.close()
        self.assertEqual(host, "127.0.0.1")
        self.assertLess(time.monotonic() - begun, 1.5)
        for hosts in ([], ["127.0.0.1"]):
            with self.assertRaises(OSError):
                net.connect_any(hosts, self.closed, 0.3)


# ---------------------------------------------------------------- Bedienung

def gui_worker():
    """Raum und Freigabe über ihre Knöpfe, dann koppelt sich dieser Rechner mit sich selbst per Kopplungscode."""
    import tkinter as tk
    import dialogs
    import monhip
    import teamwork
    service = Service()
    direkt.SERVICE = ("127.0.0.1", service.tcp.getsockname()[1], False)
    direkt_ice.STUN_SERVER = ("127.0.0.1", service.udp.getsockname()[1])
    direkt_ice.own_addresses = lambda: ["127.0.0.1"]
    teamwork._discover_all = lambda: ([], [])
    room.REACH_TIMEOUT = net.CONNECT_TIMEOUT = 0.2
    root = tk.Tk()
    errors, copied, shown, report = [], [], [], {}
    root.report_callback_exception = lambda *args: errors.append(repr(args[1]))
    root.clipboard_clear, root.clipboard_append = copied.clear, copied.append  # nie die echte Zwischenablage
    dialogs.askyesno = lambda title, text, parent=None: shown.append(text) or True
    dialogs.showinfo = dialogs.showerror = lambda title, text, parent=None: shown.append(text)
    dialogs.ask_with_option = lambda *args, **kwargs: (True, False)
    app = monhip.App(root)
    root.geometry("+5000+40")

    def widgets(parent):
        for w in parent.winfo_children():
            yield w
            yield from widgets(w)

    def press(text, parent=root):
        next(w for w in widgets(parent) if w.winfo_class() == "TButton" and w.cget("text") == text).invoke()

    def labels() -> list[str]:
        return [str(w.cget("text")) for w in widgets(app.room.panel) if w.winfo_class() in ("TLabel", "TButton")]

    def answer(opened, title, button, switch=False) -> list:
        """Fenster öffnen, das auf eine Antwort wartet; darin das Häkchen umschalten und einen Knopf drücken.
        → [(Häkchen, wird PeerJS erklärt?)] beim Öffnen und danach."""
        seen = []

        def act():
            win = next(w for w in root.winfo_children() if w.winfo_class() == "Toplevel" and w.title() == title)
            box = next(w for w in widgets(win) if w.winfo_class() == "TCheckbutton" and "VPN" in w.cget("text"))

            def look():
                shown_labels = [w for w in widgets(win) if w.winfo_class() == "TLabel" and w.grid_info()]
                seen.append((box.instate(["selected"]), any("PeerJS" in str(w.cget("text")) for w in shown_labels)))
            try:
                look()
                if switch:
                    box.invoke()
                    look()
                press(button, win)
            finally:
                if win.winfo_exists():
                    win.destroy()
        root.after(50, act)
        opened()
        return seen

    def find_window():
        app.room.dialog_find()
        return next(w for w in root.winfo_children()
                    if w.winfo_class() == "Toplevel" and w.title() == "Im Heimnetz suchen")

    def until(condition) -> bool:
        end = time.monotonic() + 10
        while not condition() and time.monotonic() < end:
            root.update()
            time.sleep(0.01)
        return bool(condition())

    app.set_mode("room")
    show_invite, teamwork.RoomMode.show_invite = app.room.show_invite, lambda self: None
    app.room.create("Projekt", "127.0.0.1", 0, room.new_key())
    until(lambda: app.room.connected)
    before = room.parse_invite(app.room.invite_code())["direct"]
    press("Ohne VPN erreichbar machen")
    report["Raum"] = until(lambda: "bereit" in labels())
    ident = room.parse_invite(app.room.invite_code())["direct"]
    report["Einladung"] = (before, ident == app.cfg["room_hosted"]["direkt_id"], bool(direkt.IDENT_RE.fullmatch(ident)))
    app.room.shutdown()
    app.room.refresh_panel()
    press("Letzten Raum wieder öffnen")
    until(lambda: app.room.connected)
    report["wieder offen"] = room.parse_invite(app.room.invite_code())["direct"] == ident
    press("Direktverbindung beenden")
    report["beendet"] = (room.parse_invite(app.room.invite_code())["direct"], app.cfg["room_hosted"]["direkt"])
    app.room.shutdown()

    room.local_addresses, room.DEFAULT_PORT = lambda: [("127.0.0.1", "Heimnetz")], 0
    new_room = app.room.dialog_create, "Raum erstellen"
    report["Raum: Häkchen"] = answer(*new_room, "Raum erstellen", switch=True)
    until(lambda: app.room.connected)
    ident = room.parse_invite(app.room.invite_code())["direct"]
    report["Raum: damit erreichbar"] = bool(ident) and ident == app.cfg["room_hosted"]["direkt_id"]
    show_invite()
    invitation = next(w for w in root.winfo_children() if w.winfo_class() == "Toplevel" and w.title() == "Einladung")
    report["Einladung nennt es"] = any("auch ohne VPN beitreten" in str(w.cget("text")) for w in widgets(invitation)
                                       if w.winfo_class() == "TLabel")
    invitation.destroy()
    app.room.shutdown()
    report["Raum: gemerkt"] = answer(*new_room, "Abbrechen")
    missing, direkt.missing = direkt.missing, lambda: "Fehlt hier."
    report["Raum: geht hier nicht"] = answer(*new_room, "Abbrechen", switch=True), shown.pop()
    direkt.missing = missing
    app.room.refresh_panel()

    share = app.cfg["freigabe"]
    share.update(name="PC-Test", bind="127.0.0.1", port=Local.dead_port(None))
    report["Freigabe: Häkchen"] = answer(app.station.share_dialog, "Modell freigeben", "Freigeben", switch=True)
    report["Freigabe: damit erreichbar"] = (until(lambda: "bereit" in labels()), share["direkt"],
                                            bool(direkt.SECRET_RE.fullmatch(share["direkt_code"])))
    app.station.stop_sharing()
    share["port"] = Local.dead_port(None)                           # der alte schließt noch
    report["Freigabe: abgewählt"] = answer(app.station.share_dialog, "Modell freigeben", "Freigeben", switch=True)
    report["Freigabe: danach"] = share["direkt"], share["direkt_code"], app.station.server.direct is None
    until(lambda: "Ohne VPN erreichbar machen" in labels())
    press("Ohne VPN erreichbar machen")
    report["Freigabe"] = until(lambda: "bereit" in labels())
    press("Kopplungscode kopieren")
    code = copied[-1]
    win = find_window()
    tree = next(w for w in widgets(win) if w.winfo_class() == "Treeview")
    dialogs.askstring = lambda *args, **kwargs: f" {code.lower()} "
    press("Adresse oder Code…", win)
    until(tree.get_children)
    report["gefunden"] = [tree.item(i, "text") + "|" + tree.item(i, "values")[2] for i in tree.get_children()]
    press("Anklopfen", win)
    until(app.station.stations)
    report["gekoppelt"] = [(s["name"], s["direkt"]) for s in app.station.stations()]
    app.station.stations()[0]["direkt"] = False
    win = find_window()                                             # noch einmal: nur die Erlaubnis kommt dazu
    press("Adresse oder Code…", win)
    report["Code danach"] = until(lambda: app.station.stations()[0]["direkt"])
    win.destroy()
    press("Direktverbindung beenden")
    report["Code gilt nicht mehr"] = app.cfg["freigabe"]["direkt_code"] == "" and not app.station.server.direct
    report["PeerJS erwähnt"] = sum("PeerJS" in text for text in shown)
    report["Fehler"] = errors
    print("REPORT " + json.dumps(report, ensure_ascii=False))
    app.on_close()


@unittest.skipUnless(os.environ.get("DISPLAY") or sys.platform == "win32", "GUI benötigt einen Bildschirm")
class Window(unittest.TestCase):
    def test_buttons_and_pairing_code(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            Path(directory, "config.json").write_text(json.dumps({
                "ui_language": "de", "room_name": "Anna", "room_ai": "Anna-KI", "update_prompt": False}), "utf-8")
            result = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--gui-worker"], text=True,
                                    capture_output=True, timeout=100, encoding="utf-8",
                                    env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1",
                                         "MONHIP_DATA": directory})
        lines = [ln for ln in result.stdout.splitlines() if ln.startswith("REPORT ")]
        self.assertTrue(lines, result.stdout + result.stderr)
        self.assertEqual(json.loads(lines[-1][7:]), {
            "Raum": True, "Einladung": ["", True, True], "wieder offen": True, "beendet": ["", False],
            "Raum: Häkchen": [[False, False], [True, True]], "Raum: damit erreichbar": True, "Einladung nennt es": True,
            "Raum: gemerkt": [[True, True]], "Raum: geht hier nicht": [[[False, False], [False, False]], "Fehlt hier."],
            "Freigabe: Häkchen": [[False, False], [True, True]], "Freigabe: damit erreichbar": [True, True, True],
            "Freigabe: abgewählt": [[True, True], [False, False]], "Freigabe: danach": [False, "", True],
            "Freigabe": True, "gefunden": ["PC-Test|Direktverbindung"], "gekoppelt": [["PC-Test", True]],
            "Code danach": True, "Code gilt nicht mehr": True, "PeerJS erwähnt": 2, "Fehler": []}, result.stderr)


if __name__ == "__main__":
    if "--gui-worker" in sys.argv:
        gui_worker()
    else:
        unittest.main()
