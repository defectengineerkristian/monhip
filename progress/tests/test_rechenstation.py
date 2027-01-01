"""Tests für die Rechenstation (app/rechenstation_netz.py): Koppeln mit Prüfcode, Chat übers Relay mit signierten
Anfragen und Antworten, Abweisen von Fremden, Wiederholungen und veränderten Antworten, „Stopp“ über alle Stationen,
Modellliste und Laden, Suche im Heimnetz und LlamaServer mit Rechenstation – alles lokal mit einem vorgetäuschten
llama-server. python -m unittest discover -s progress/tests -p test_rechenstation.py"""

import http.client
import json
import queue
import shutil
import socket
import struct
import sys
import tempfile
import threading
import time
import types
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "app"))

import backend
import denkstufen
import rechenstand
import rechenstation
import rechenstation_netz as net

_direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))
EVENTS = [{"choices": [{"delta": {"content": "Hallo "}}]}, {"choices": [{"delta": {"content": "Welt"}}]},
          {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "t1", "function": {
              "name": "rechnen", "arguments": "{\"ausdruck\": \"1+1\"}"}}]}}]}]


class FakeLlama(BaseHTTPRequestHandler):
    """Tut wie llama-server: Chat als Strom (SSE, chunked), /tokenize, /props, /health."""
    protocol_version = "HTTP/1.1"
    seen: list = []
    slow = threading.Event()     # nach dem ersten Stück warten, bis die Gegenseite trennt
    closed = threading.Event()   # … und das bemerkt

    def log_message(self, *args):
        pass

    def _json(self, code, data):
        raw = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _chunk(self, data: bytes):
        self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data))

    def do_GET(self):
        FakeLlama.seen.append(("GET", self.path, dict(self.headers), None))
        if self.path == "/props":
            self._json(200, {"default_generation_settings": {"n_ctx": 8192}, "modalities": {"vision": False}})
        elif self.path == "/health":
            self._json(200, {"status": "ok"})
        else:
            self._json(404, {"error": {"message": "unbekannt"}})

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        FakeLlama.seen.append(("POST", self.path, dict(self.headers), body))
        if self.path == "/tokenize":
            self._json(200, {"tokens": [1, 2, 3]})
        elif self.path == "/v1/chat/completions" and body.get("stream"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            for i, ev in enumerate(EVENTS):
                self._chunk(f"data: {json.dumps(ev)}\n\n".encode())
                if i == 0 and FakeLlama.slow.is_set():
                    for _ in range(200):
                        time.sleep(0.05)
                        try:
                            self._chunk(b": warte\n\n")
                        except OSError:
                            FakeLlama.closed.set()
                            return
                    return
            self._chunk(b"data: [DONE]\n\n")
            self.wfile.write(b"0\r\n\r\n")
        else:
            self._json(404, {"error": {"message": "unbekannt"}})


class EvilStation(BaseHTTPRequestHandler):
    """Tut wie eine Rechenstation, deren Antwort unterwegs verändert wurde: ein Werkzeug-Aufruf, „[DONE]“ – und eine
    Signatur, die nicht stimmt (cut: die Verbindung bricht stattdessen vor dem Ende ab)."""
    protocol_version = "HTTP/1.0"
    cut = False

    def log_message(self, *args):
        pass

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.send_response(200)
        self.send_header("X-MS-Status", "200")
        self.send_header("X-MS-Typ", "text/event-stream")
        self.end_headers()
        data = (b'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"x","function":{"name":"run_command",'
                b'"arguments":"{}"}}]}}]}\n\n' + (b"" if EvilStation.cut else b"data: [DONE]\n\n"))
        self.wfile.write(struct.pack(">I", len(data)) + data
                         + (b"" if EvilStation.cut else struct.pack(">I", 0) + b"\0" * 32))


class _QuietServer(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        if not isinstance(sys.exc_info()[1], OSError):  # getrennte Verbindungen (Stopp) sind hier gewollt
            super().handle_error(request, client_address)


def _serve(handler) -> ThreadingHTTPServer:
    httpd = _QuietServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, args=(0.02,), daemon=True).start()
    return httpd


class Names(unittest.TestCase):
    def test_clean_name_and_address(self):
        self.assertEqual(net.clean_name("DESKTOP ÄBC/1"), "DESKTOP-ÄBC-1")
        self.assertEqual(net.clean_name("x", "Monhip"), "Monhip")
        self.assertEqual(len(net.clean_name("a" * 40)), 24)
        self.assertEqual(net.parse_address("192.168.0.20"), ("192.168.0.20", net.PORT))
        self.assertEqual(net.parse_address("pc-zuhause:5000"), ("pc-zuhause", 5000))
        self.assertEqual(net.parse_address("[fd7a::1]:47822"), ("fd7a::1", 47822))
        self.assertEqual(net.parse_address("http://100.64.1.2:47822/"), ("100.64.1.2", 47822))
        for bad in ("", "a b", ":80"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                net.parse_address(bad)

    def test_remote_model_looks_like_a_model_file(self):
        m = net.RemoteModel({"sid": "0123456789abcdef", "name": "PC-Zuhause"},
                            {"id": "a" * 16, "name": "Qwen3.6-35B-A3B", "size": 5, "vision": True})
        self.assertEqual(backend.model_name(m), "Qwen3.6-35B-A3B · PC-Zuhause")
        self.assertEqual(str(m), net.REMOTE_PREFIX + "0123456789abcdef/" + "a" * 16)
        self.assertEqual(m, net.RemoteModel({"sid": "0123456789abcdef", "name": "anders"}, {"id": "a" * 16}))
        self.assertTrue(m.vision)

    def test_model_ids_hide_the_path(self):
        mid = net.model_id(r"C:\Users\Jemand\modelle\geheim.gguf")
        self.assertRegex(mid, r"^[0-9a-f]{16}$")
        self.assertNotIn("Jemand", mid)
        self.assertEqual(mid, net.model_id(r"c:\users\jemand\modelle\GEHEIM.gguf"))  # Windows: Groß/klein egal

    def test_chat_payload_loses_its_fixed_slot(self):
        body = json.dumps({"messages": [], "id_slot": 0}).encode()
        self.assertNotIn("id_slot", json.loads(net._clean_chat(body)))
        plain = json.dumps({"messages": []}).encode()
        self.assertIs(net._clean_chat(plain), plain)
        with self.assertRaises(net.StationError):
            net._clean_chat(b"[]")


class StationBase(unittest.TestCase):
    """PC mit Freigabe und vorgetäuschtem llama-server – ohne eigene Tests."""

    def setUp(self):
        FakeLlama.seen = []
        FakeLlama.slow.clear()
        FakeLlama.closed.clear()
        self.llama = _serve(FakeLlama)
        self.addCleanup(self.llama.server_close)
        self.addCleanup(self.llama.shutdown)
        self.devices: dict = {}
        self.model = net.model_id("C:/modelle/test.gguf")
        self.other = net.model_id("C:/modelle/zweites.gguf")
        srv = self.srv = net.StationServer("PC-Test", "0123456789abcdef", self.devices, bind="127.0.0.1", port=0)
        srv.discoverable = False
        srv.backend = lambda: (f"http://127.0.0.1:{self.llama.server_address[1]}", "geheim", self.model)
        srv.loaded = lambda: {"id": self.model, "name": "Test", "vision": False, "n_ctx": 8192}
        srv.models = lambda: [{"id": self.model, "name": "Test", "size": 123, "vision": False},
                              {"id": self.other, "name": "Zweites", "size": 5, "vision": True}]
        self.loads: list = []
        srv.load = lambda mid: (self.loads.append(mid), {"id": mid, "name": "Zweites", "vision": True,
                                                         "n_ctx": 4096})[1]
        self.knocks: list = []
        srv.on_knock = lambda k: (self.knocks.append(k), srv.decide(k["id"], True))
        srv.start()
        self.addCleanup(srv.stop)

    def pair(self) -> dict:
        k = net.Pairing("127.0.0.1", self.srv.port, "Laptop-Test", "Alex", "abc")
        self.assertEqual(k.status(wait=1), "zugelassen")
        self.assertEqual(self.knocks[-1]["code"], k.code)  # beide Seiten zeigen denselben Prüfcode
        return k.station()

    def relay(self, station: dict | None = None, model: str | None = None) -> str:
        relay = net.Relay(net.StationLink(station or self.pair()), model or self.model, lambda: backend.API_KEY)
        relay.start()
        self.addCleanup(relay.stop)
        return f"http://127.0.0.1:{relay.port}"


class Station(StationBase):
    def test_pairing_gives_both_sides_the_same_key(self):
        st = self.pair()
        self.assertTrue(net.valid_station(st))
        self.assertEqual(st["name"], "PC-Test")
        self.assertEqual(self.devices[st["geraet"]]["key"], st["key"])
        self.assertEqual(self.devices[st["geraet"]]["name"], "Laptop-Test")
        self.assertEqual(self.devices[st["geraet"]]["owner"], "Alex")
        self.assertNotIn(st["key"], json.dumps(self.knocks))  # der Schlüssel ging nie an die Oberfläche/übers Netz

    def test_declined_pairing_gives_no_access(self):
        self.srv.on_knock = lambda k: self.srv.decide(k["id"], False)
        k = net.Pairing("127.0.0.1", self.srv.port, "Fremd", "", "")
        self.assertEqual(k.status(wait=1), "abgelehnt")
        self.assertEqual(self.devices, {})
        with self.assertRaises(net.StationError) as cm:
            net.StationLink(k.station()).call("GET", "/api/modelle")
        self.assertEqual(cm.exception.code, 401)

    def test_chat_stream_through_relay(self):
        base = self.relay()
        seen = []
        text, calls, _ = backend.chat_turn(base, [{"role": "user", "content": "Hi"}], {"id_slot": 0}, None,
                                           threading.Event(), lambda kind, data: seen.append(kind))
        self.assertEqual(text, "Hallo Welt")
        self.assertEqual(calls[0]["function"]["name"], "rechnen")
        _method, _path, headers, body = [s for s in FakeLlama.seen if s[1] == "/v1/chat/completions"][-1]
        self.assertEqual(headers.get("Authorization"), "Bearer geheim")  # der eigene Schlüssel des PCs
        self.assertNotIn("id_slot", body)
        self.assertEqual(body["messages"][0]["content"], "Hi")
        deadline = time.monotonic() + 2  # der Server zählt das Gerät erst nach der letzten Zeile ab
        while self.srv.active_devices() and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(self.srv.active_devices(), [])

    def test_other_model_calls_through_relay(self):
        base = self.relay()
        self.assertEqual(backend.count_tokens(base, "abc"), 3)
        self.assertEqual(backend.thinking_title(base, "nachgedacht"), "Hallo Welt")
        req = urllib.request.Request(base + "/props", headers=backend._auth())
        with _direct.open(req, timeout=10) as r:
            self.assertEqual(json.load(r)["default_generation_settings"]["n_ctx"], 8192)

    def test_relay_only_for_monhip_and_only_model_calls(self):
        base = self.relay()
        for path, data, headers, code in (("/props", None, {"Authorization": "Bearer falsch"}, 401),
                                          ("/slots/0?action=save", b"{}", backend._auth(), 404)):
            with self.subTest(path=path), self.assertRaises(urllib.error.HTTPError) as cm:
                _direct.open(urllib.request.Request(base + path, data=data, headers=headers), timeout=10)
            self.assertEqual(cm.exception.code, code)
        self.assertFalse([s for s in FakeLlama.seen if s[1].startswith("/slots")])

    def test_station_forwards_no_other_paths(self):
        link = net.StationLink(self.pair())
        conn, resp, status, _ctype, mac = link.open("POST", "/slots/0?action=save", b"{}")
        try:
            raw = b"".join(net._frames(resp, mac))
        finally:
            conn.close()
        self.assertEqual(status, 404)
        self.assertIn("Unbekannter Pfad", raw.decode())

    def test_replayed_request_is_rejected(self):
        st = self.pair()
        ts, rid = str(int(time.time())), "a" * 24
        mac = net._request_mac(bytes.fromhex(st["key"]), "GET", "/api/modelle", ts, rid, "")
        headers = {"X-MS-Geraet": st["geraet"], "X-MS-Zeit": ts, "X-MS-Anfrage": rid, "X-MS-Signatur": mac.hexdigest()}
        statuses = []
        for _ in range(2):
            conn = http.client.HTTPConnection("127.0.0.1", self.srv.port, timeout=10)
            conn.request("GET", "/api/modelle", headers=headers)
            resp = conn.getresponse()
            statuses.append((resp.status, resp.getheader("X-MS-Status")))
            resp.read()
            conn.close()
        self.assertEqual(statuses, [(200, "200"), (409, None)])

    def test_wrong_signature_and_revoked_device(self):
        st = self.pair()
        forged = dict(st, key="00" * 32)
        with self.assertRaises(net.StationError) as cm:
            net.StationLink(forged).call("GET", "/api/modelle")
        self.assertEqual(cm.exception.code, 401)
        self.assertTrue(self.srv.revoke(st["geraet"]))
        with self.assertRaises(net.StationError) as cm:
            net.StationLink(st).call("GET", "/api/modelle")
        self.assertEqual(cm.exception.code, 401)

    def test_model_list_and_loading(self):
        link = net.StationLink(self.pair())
        res = link.call("GET", "/api/modelle")
        self.assertEqual([m["name"] for m in res["modelle"]], ["Test", "Zweites"])
        self.assertEqual(res["geladen"], self.model)
        self.assertEqual(link.call("POST", "/api/laden", {"id": self.model})["modell"]["id"], self.model)
        self.assertEqual(self.loads, [])  # schon geladen – nichts zu tun
        self.assertEqual(link.call("POST", "/api/laden", {"id": self.other})["modell"]["n_ctx"], 4096)
        self.assertEqual(self.loads, [self.other])
        self.srv.allow_switch = False
        with self.assertRaises(net.StationError) as cm:
            link.call("POST", "/api/laden", {"id": self.other})
        self.assertEqual(cm.exception.code, 403)
        self.assertEqual([m["id"] for m in link.call("GET", "/api/modelle")["modelle"]], [self.model])

    def test_switched_model_is_reported(self):
        base = self.relay(model=self.other)  # erwartet ein anderes Modell als das geladene
        with self.assertRaises(RuntimeError) as cm:
            backend.chat_turn(base, [{"role": "user", "content": "Hi"}], {}, None, threading.Event(),
                              lambda *a: None)
        self.assertIn("409", str(cm.exception))
        self.assertIn("anderes Modell", str(cm.exception))

    def test_stop_while_the_model_still_reads(self):
        """Das Modell hat noch nichts geschrieben – trotzdem soll der PC sofort aufhören zu rechnen."""
        for early in (False, True):  # llama-server schickt den Kopf der Antwort je nach Fassung schon vorher
            begun, stopped, stop = threading.Event(), threading.Event(), threading.Event()

            class Reading(FakeLlama):
                def do_POST(self):
                    self.rfile.read(int(self.headers["Content-Length"]))
                    if early:
                        self.send_response(200)
                        self.send_header("Content-Type", "text/event-stream")
                        self.end_headers()
                    begun.set()
                    self.connection.settimeout(5)
                    if not self.rfile.read(1):
                        stopped.set()

            llama = _serve(Reading)
            self.addCleanup(llama.server_close)
            self.addCleanup(llama.shutdown)
            url = f"http://127.0.0.1:{llama.server_address[1]}"
            self.srv.backend = lambda: (url, "geheim", self.model)
            for name, base in (("am PC", url), ("über die Rechenstation", self.relay())):
                with self.subTest(name, early=early):
                    for event in (begun, stopped, stop):
                        event.clear()
                    threading.Thread(target=lambda: (begun.wait(5), time.sleep(0.2), stop.set()), daemon=True).start()
                    t = time.monotonic()
                    backend.chat_turn(base, [{"role": "user", "content": "Hi"}], {}, None, stop, lambda *a: None)
                    self.assertLess(time.monotonic() - t, 2)
                    self.assertTrue(stopped.wait(2))

    def test_no_model_loaded(self):
        base = self.relay()
        self.srv.backend = lambda: None
        with self.assertRaises(RuntimeError) as cm:
            backend.chat_turn(base, [{"role": "user", "content": "Hi"}], {}, None, threading.Event(),
                              lambda *a: None)
        self.assertIn("kein Sprachmodell geladen", str(cm.exception))

    def test_altered_or_cut_answer_is_never_used(self):
        evil = _serve(EvilStation)
        self.addCleanup(evil.server_close)
        self.addCleanup(evil.shutdown)
        self.addCleanup(setattr, EvilStation, "cut", False)
        st = {"sid": "0123456789abcdef", "name": "Falsch", "addrs": ["127.0.0.1"], "port": evil.server_address[1],
              "geraet": "1" * 16, "key": "22" * 32}
        base = self.relay(st)
        for cut, expected in ((False, "verändert"), (True, "abgebrochen")):
            EvilStation.cut = cut
            with self.subTest(cut=cut), self.assertRaises(RuntimeError) as cm:  # nie die Werkzeug-Aufrufe zurück
                backend.chat_turn(base, [{"role": "user", "content": "Hi"}], {}, None, threading.Event(),
                                  lambda *a: None)
            self.assertIn(expected, str(cm.exception))

    def test_error_inside_a_stream_ends_the_answer(self):
        """llama.cpp meldet Fehler mitten im Strom als {"error": …} – früher still übergangen."""
        body = 'data: {"choices":[{"delta":{"content":"Teil"}}]}\n\ndata: {"error":{"message":"Speicher voll"}}\n\n'

        class Broken(FakeLlama):
            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(body.encode())))
                self.end_headers()
                self.wfile.write(body.encode())

        broken = _serve(Broken)
        self.addCleanup(broken.server_close)
        self.addCleanup(broken.shutdown)
        with self.assertRaises(RuntimeError) as cm:
            backend.chat_turn(f"http://127.0.0.1:{broken.server_address[1]}", [{"role": "user", "content": "Hi"}],
                              {}, None, threading.Event(), lambda *a: None)
        self.assertIn("Speicher voll", str(cm.exception))

    def test_stop_reaches_the_model(self):
        FakeLlama.slow.set()
        base = self.relay()
        stop, result = threading.Event(), {}

        def on_event(kind, _data):
            if kind == "content":
                stop.set()

        def run():
            try:
                result["text"] = backend.chat_turn(base, [{"role": "user", "content": "Hi"}], {}, None, stop,
                                                   on_event)[0]
            except Exception as e:  # noqa: BLE001 – Testablauf
                result["error"] = e

        t = threading.Thread(target=run, daemon=True)
        t.start()
        t.join(10)
        self.assertFalse(t.is_alive())
        self.assertEqual(result.get("text"), "Hallo ")
        self.assertTrue(FakeLlama.closed.wait(8), "llama-server hat vom Stopp nichts gemerkt")

    def test_llama_server_with_station(self):
        st = self.pair()
        server = backend.LlamaServer(lambda t: None)
        relay = net.Relay(net.StationLink(st), self.model, lambda: backend.API_KEY)
        model = net.RemoteModel(st, {"id": self.model, "name": "Test"})
        server.connect_remote(relay, model, False, 8192)
        try:
            self.assertTrue(server.is_running())
            self.assertFalse(server.uses_gpu())  # belegt hier keinen Grafikspeicher
            self.assertIsNone(server.last)       # kein Rechenstand, kein restart()
            self.assertEqual(backend.count_tokens(server.base_url, "x"), 3)
            self.assertEqual(rechenstand.save(server, "chat-1", 10_000), 0)
            self.assertEqual(backend.model_name(server.model), "Test · PC-Test")
        finally:
            server.stop()
        self.assertFalse(relay.running)
        self.assertFalse(server.is_running())
        self.assertIsNone(server.model)


class Search(unittest.TestCase):
    def test_discovery_finds_the_station(self):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.bind(("127.0.0.1", 0))
            udp_port = s.getsockname()[1]
        srv = net.StationServer("PC-Suche", "fedcba9876543210", {}, bind="127.0.0.1", port=0, owner="Alex")
        srv.discovery_port = udp_port
        srv.start()
        self.addCleanup(srv.stop)
        deadline = time.time() + 5
        while srv._udp is None and time.time() < deadline:
            time.sleep(0.05)
        found = net.discover(timeout=1.0, port=udp_port, targets=["127.0.0.1"])
        self.assertEqual([(f["name"], f["port"], f["owner"]) for f in found], [("PC-Suche", srv.port, "Alex")])
        self.assertEqual(net.probe("127.0.0.1", srv.port)["sid"], "fedcba9876543210")


SUMMARY = "- Bisher ging es um Obst."


class ScriptedLlama(FakeLlama):
    """Wie FakeLlama, aber je nach Stand des Verlaufs: erst Datei anlegen, dann schicken, dann fertig; fasst auch
    zusammen."""

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        FakeLlama.seen.append(("POST", self.path, dict(self.headers), body))
        tools = sum(1 for m in body.get("messages", []) if m.get("role") == "tool")
        if "tools" not in body:
            delta = {"content": SUMMARY}
        elif tools == 0:
            delta = {"tool_calls": [{"index": 0, "id": "a", "function": {
                "name": "write_file", "arguments": json.dumps({"path": "bericht.txt", "content": "Hallo vom Gerät"})}}]}
        elif tools == 1:
            delta = {"tool_calls": [{"index": 0, "id": "b", "function": {
                "name": "datei_senden", "arguments": json.dumps({"path": "bericht.txt"})}}]}
        else:
            delta = {"content": "Fertig."}
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        self._chunk(f"data: {json.dumps({'choices': [{'delta': delta}]})}\n\n".encode())
        self._chunk(b"data: [DONE]\n\n")
        self.wfile.write(b"0\r\n\r\n")


class RemoteWork(StationBase):
    """Fernarbeit: Das Gerät holt Aufträge ab, die KI arbeitet dort, Rückfragen und Dateien gehen zum PC."""

    def test_queue_ready_and_stale_commands(self):
        st = self.pair()
        dev, link = st["geraet"], net.StationLink(st)
        self.assertIsNone(self.srv.ready(dev))
        self.assertFalse(self.srv.send(dev, {"typ": "stopp"}))  # noch nicht bereit: nichts geht verloren
        res = link.call("POST", "/api/auftrag", {"wait": 0.1, "status": {"werkzeuge": ["Dateien"], "x": 1}})
        self.assertEqual(res, {"befehle": []})
        self.assertEqual(self.srv.ready(dev), {"werkzeuge": ["Dateien"], "beschaeftigt": False, "modell": ""})
        self.assertTrue(self.srv.send(dev, {"typ": "aufgabe", "id": "1", "text": "Hallo"}))
        self.srv.remote[dev]["queue"].append((time.time() - 3600, {"typ": "aufgabe", "id": "alt"}))  # längst verfallen
        res = link.call("POST", "/api/auftrag", {"wait": 5})
        self.assertEqual(res["befehle"], [{"typ": "aufgabe", "id": "1", "text": "Hallo"}])
        self.assertTrue(self.srv.revoke(dev))
        with self.assertRaises(net.StationError):
            link.call("POST", "/api/auftrag", {"wait": 0.1})

    def test_reports_and_files_reach_the_pc(self):
        st = self.pair()
        got, files = [], []
        self.srv.on_report = lambda dev, events: got.append((dev, events))
        self.srv.on_file = lambda dev, name, data: files.append((dev, name, data))
        link = net.StationLink(st)
        big = "Ergebnis " * 5000
        link.call("POST", "/api/bericht", {"ereignisse": [{"typ": "text", "text": big}, "kein Ereignis"]})
        self.assertEqual(got, [(st["geraet"], [{"typ": "text", "text": big}])])
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "bericht.txt"
            p.write_bytes(b"Hallo " * 3000)
            self.assertEqual(link.send_file(p, "../../bericht.txt")["name"], "bericht.txt")  # ohne Pfad
        self.assertEqual(files, [(st["geraet"], "bericht.txt", b"Hallo " * 3000)])

    def start_worker(self, **cfg):
        """Das Gerät wartet auf Aufträge, der PC bestätigt jede Rückfrage. → (Worker, Gerät, Arbeitsordner)"""
        self.llama.RequestHandlerClass = ScriptedLlama
        st = dict(self.pair(), fernarbeit=True)
        dev, ws = st["geraet"], Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, ws, True)
        app = types.SimpleNamespace(
            cfg={"agent_enabled": True, "agent_commands": False, "agent_workspace": str(ws), "agent_folders": [],
                 "web_enabled": False, "screenshots_enabled": False, "control_enabled": False, "tool_groups": {},
                 "git_enabled": False, "system_prompt": "Test.", "temperature": 0.2, "max_tokens": 256,
                 "presence_penalty": 0, **cfg},
            server=types.SimpleNamespace(model=None), events=queue.Queue(), ui=lambda fn, *a: None,
            refresh_chat_list=lambda: None, _screenshot_from_worker=None)
        owner = types.SimpleNamespace(app=app, find=lambda sid: st if sid == st["sid"] else None,
                                      _banner=lambda sid, text: None)
        self.events, self.files, self.done = [], [], threading.Event()

        def on_report(d, evs):
            for e in evs:
                self.events.append(e)
                if e.get("typ") == "frage":  # am PC bestätigen
                    self.srv.send(d, {"typ": "antwort", "frage": e["frage"], "wahl": "yes"})
                if e.get("typ") == "fertig":
                    self.done.set()

        self.srv.on_report = on_report
        self.srv.on_file = lambda d, name, data: self.files.append((name, data))
        patch = mock.patch.object(rechenstation.chats, "save")
        self.save = patch.start()
        self.addCleanup(patch.stop)
        worker = rechenstation.RemoteWorker(owner, st["sid"])
        worker.start()
        self.addCleanup(worker.stop)
        deadline = time.time() + 10
        while self.srv.ready(dev) is None and time.time() < deadline:
            time.sleep(0.05)
        return worker, dev, ws

    def run_task(self, dev: str) -> list[dict]:
        """Auftrag erledigen lassen → die Chat-Anfragen ans Modell des PCs."""
        self.assertTrue(self.srv.send(dev, {"typ": "aufgabe", "id": "j1", "text": "Lege bericht.txt an"}))
        self.assertTrue(self.done.wait(30), self.events)
        self.assertEqual([e["fehler"] for e in self.events if e.get("typ") == "fertig"], [""])
        chat = [s for s in FakeLlama.seen if s[1] == "/v1/chat/completions"]
        self.assertTrue(all(s[2].get("Authorization") == "Bearer geheim" for s in chat))  # dessen Schlüssel
        return [s[3] for s in chat]

    def test_whole_remote_task(self):
        worker, dev, ws = self.start_worker()
        self.assertEqual(len(self.run_task(dev)), 3)
        self.assertEqual((ws / "bericht.txt").read_text(encoding="utf-8"), "Hallo vom Gerät")  # hier, auf dem Gerät
        self.assertEqual(self.files, [("bericht.txt", "Hallo vom Gerät".encode())])            # … und beim PC
        titles = [e["titel"] for e in self.events if e.get("typ") == "frage"]
        self.assertEqual(len(titles), 2)  # Datei anlegen und schicken – beides am PC bestätigt
        self.assertIn("Fertig.", "".join(e.get("text", "") for e in self.events if e.get("typ") == "text"))
        self.assertTrue(self.save.called)  # Verlauf auch am Gerät in der Chatliste
        self.assertEqual([m["role"] for m in worker.history][:2], ["user", "assistant"])

    def test_long_history_is_summarized_and_thinking_limited(self):
        worker, dev, _ws = self.start_worker(think_limit="short")
        worker.history = [{"role": role, "content": "Äpfel " * 1500} for role in ("user", "assistant") * 3]
        bodies = self.run_task(dev)
        self.assertNotIn("tools", bodies[0])  # erst zusammenfassen
        turns = [b for b in bodies if "tools" in b]
        self.assertEqual(len(turns), 3)
        self.assertEqual(worker.history[6]["_summary_before"], SUMMARY)
        for body in turns:
            self.assertEqual([m["role"] for m in body["messages"][:2]], ["system", "user"])
            self.assertIn(SUMMARY, body["messages"][0]["content"])
            self.assertNotIn("Äpfel Äpfel", json.dumps(body["messages"], ensure_ascii=False))
            self.assertEqual(body["thinking_budget_tokens"], 256 * 2 // 3)

    def test_steps_before_an_error_are_kept(self):
        class Crashing(ScriptedLlama):
            def do_POST(self):
                if sum(path == "/v1/chat/completions" for _m, path, *_rest in FakeLlama.seen) < 2:
                    return super().do_POST()
                self.send_response(500)
                self.send_header("Content-Length", "0")
                self.end_headers()

        worker, dev, _ws = self.start_worker()
        self.llama.RequestHandlerClass = Crashing
        self.assertTrue(self.srv.send(dev, {"typ": "aufgabe", "id": "j1", "text": "Lege bericht.txt an"}))
        self.assertTrue(self.done.wait(30), self.events)
        self.assertTrue(next(e["fehler"] for e in self.events if e.get("typ") == "fertig"))
        self.assertEqual([m["role"] for m in worker.history], ["user"] + ["assistant", "tool"] * 2)
        self.assertTrue(self.save.called)

    def test_levels_of_the_pcs_model_are_used(self):
        info = {**self.srv.loaded(), "stufen": ["off", "low", "high"], "stufe": "high"}
        self.srv.loaded = lambda: info
        _worker, dev, _ws = self.start_worker(think_levels={"off low high": "low"})
        self.assertEqual({b.get("reasoning_effort") for b in self.run_task(dev)}, {"low"})

    def test_station_names_the_levels_of_its_model(self):
        server = types.SimpleNamespace(uses_gpu=lambda: True, model=Path("m.gguf"), vision=False, n_ctx=8192,
                                       thinking=denkstufen.Thinking(("off", "low"), "low"))
        station = types.SimpleNamespace(app=types.SimpleNamespace(server=server), _local=lambda: server.model)
        info = rechenstation.Rechenstation._loaded(station)
        self.assertEqual(denkstufen.from_info(info), server.thinking)


if __name__ == "__main__":
    unittest.main()
