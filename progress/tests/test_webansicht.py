"""Eigene Webseiten ansehen (webseite_ansehen): was der kleine Server herausgibt, welche Seiten erlaubt sind – und, wo ein
Browser installiert ist, Bilder und Meldungen einer echten Seite."""
import json
import os
import socket
from fnmatch import fnmatch
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "app"))

import agent  # noqa: E402
import images  # noqa: E402
import web  # noqa: E402
import webansicht  # noqa: E402
from fehler import ToolError  # noqa: E402

PAGE = """<!doctype html><html lang="de"><head><meta charset="utf-8"><title>Probe</title>
<meta name="viewport" content="width=device-width, initial-scale=1"><link rel="stylesheet" href="fehlt.css"></head>
<body style="margin:0"><h1>Hallo Welt</h1><div class="breit" style="width:600px;height:20px;background:#fc8">breit</div>
<img src="http://beispiel.invalid/bild.png"><img src="../geheim.png">
<script>console.warn("Achtung"); alert("Moin"); setTimeout(() => nichtDa(), 50)</script></body></html>"""


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.top = Path(self.tmp.name).resolve()
        self.root = self.top / "seite"
        self.root.mkdir()
        (self.root / "index.html").write_bytes(PAGE.encode())
        (self.top / "geheim.png").write_text("geheim")
        patch = mock.patch.object(images, "TEMP_DIR", self.top / "temp")
        patch.start()
        self.addCleanup(patch.stop)

    def tearDown(self):
        self.tmp.cleanup()


class SmallServer(Case):
    def setUp(self):
        super().setUp()
        self.server = webansicht.Files(self.root)
        self.addCleanup(self.server.close)

    def get(self, url, **headers):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=5) as r:
                return r.status, r.read().decode("utf-8")
        except urllib.error.HTTPError as e:
            return e.code, ""

    def test_only_files_below_the_folder(self):
        url = self.server.url(self.root / "index.html")
        self.assertEqual(self.get(url), (200, PAGE))
        base = url.removesuffix("index.html")
        for path in ("../geheim.png", "%2e%2e/geheim.png", "..%5cgeheim.png", "", "fehlt.css",
                     (self.top / "geheim.png").as_posix()):
            self.assertEqual(self.get(base + path)[0], 404, path)
        self.assertEqual(self.get(f"{self.server.base}/index.html")[0], 404)  # ohne den zufälligen Anfang
        self.assertEqual(self.get(url, Host="boese.example")[0], 404)  # fremder Name für diese Adresse

    def test_keeps_hidden_files_to_itself(self):
        """Eine fremde Seite könnte sie sonst lesen und weitergeben."""
        (self.root / ".git").mkdir()
        for name in (".env", ".git/config", "a.env"):
            (self.root / name).write_text("geheim")
            self.assertEqual(self.get(self.server.url(self.root / name))[0], 200 if name == "a.env" else 404, name)

    def test_notes_what_a_double_click_would_not_load(self):
        (self.root / "daten.json").write_text("{}")
        url = self.server.url(self.root / "daten.json")
        self.get(url)
        self.assertEqual(self.server.blocked, [])
        self.get(url, **{"Sec-Fetch-Mode": "cors", "Sec-Fetch-Dest": "empty"})
        self.assertEqual(self.server.blocked, ["daten.json"])


class Tool(Case):
    def setUp(self):
        super().setUp()
        self.asked, self.calls = [], []

        def look(url, views, full, file, root, network, vision, stop):
            self.calls.append((url, views, full, file, root, network, vision))
            return [], "gesehen"
        patch = mock.patch.object(webansicht, "look", look)
        patch.start()
        self.addCleanup(patch.stop)

    def agent(self, **kw):
        kw.setdefault("files", True)
        return agent.Agent(lambda *a: self.asked.append(a) or "yes", workspace=str(self.root), **kw)

    def view(self, seite, a=None, **kw):
        return (a or self.agent()).execute("webseite_ansehen", json.dumps({"seite": seite, **kw}))

    def test_files_only_from_released_folders(self):
        page = self.root / "index.html"
        for seite in ("index.html", ".", str(page), page.as_uri()):
            self.assertEqual(self.view(seite), "gesehen", seite)
        self.assertEqual(self.calls[0], ("index.html", ["pc", "handy"], False, page, self.root, "off", False))
        self.assertEqual({c[3] for c in self.calls}, {page})
        self.calls.clear()
        (self.root / "a.txt").write_text("x")
        for seite in ("../geheim.png", "a.txt", "fehlt.html", "https://example.com/", "http://192.168.1.1/"):
            self.assertIn("Fehler", self.view(seite), seite)
        self.assertEqual((self.calls, self.asked), ([], []))

    def test_local_servers_ask_once_per_port(self):
        a = self.agent()
        self.view("http://localhost:5173/a", a)
        self.view("localhost:5173", a, ansicht="handy", ganze_seite=True)
        self.assertEqual(len(self.asked), 1)
        self.assertEqual(self.calls[1][:3], ("http://localhost:5173", ["handy"], True))
        self.assertIn("beide, pc oder handy", self.view("index.html", ansicht="uhr"))

    def test_internet_like_the_web_search(self):
        for on, tor, port, expected in ((False, False, 0, "off"), (True, False, 0, "direct"), (True, True, 9050, "tor:9050"),
                                        (True, True, None, "off")):
            with mock.patch.object(web, "tor_enabled", lambda: tor), mock.patch.object(web, "find_tor", lambda: port):
                self.view("index.html", self.agent(web_access=on))
            self.assertEqual(self.calls[-1][5], expected)

    def test_needs_the_group(self):
        names = lambda **kw: {s["function"]["name"] for s in self.agent(**kw).tools}  # noqa: E731
        self.assertIn("webseite_ansehen", names())
        self.assertNotIn("webseite_ansehen", names(groups={"preview": False}))
        self.assertNotIn("webseite_ansehen", names(files=False, web_access=True))


class Without(Case):
    def test_clear_words_without_a_browser_or_server(self):
        page = dict(file=self.root / "index.html", root=self.root)
        with mock.patch.object(webansicht, "find_browsers", list), self.assertRaisesRegex(ToolError, "keiner installiert"):
            webansicht.look("", ["pc"], **page)
        with mock.patch.object(webansicht, "find_browsers", lambda: [NO_BROWSER]):
            with self.assertRaisesRegex(ToolError, "antwortet kein Server"):
                webansicht.look("http://localhost:9/", ["pc"])
            with self.assertRaisesRegex(ToolError, "nicht ohne Fenster starten"):
                webansicht.look("", ["pc"], **page)
        self.assertEqual([p.name for p in images.TEMP_DIR.iterdir()], [])  # auch dann bleibt kein Profil liegen


NO_BROWSER = "chromium", Path(sys.executable)  # beendet sich gleich mit einem Fehler
BROWSERS = webansicht.find_browsers()
ROOT_USER = hasattr(os, "geteuid") and os.geteuid() == 0  # Chromium läuft als root nur ohne Schutz


@unittest.skipIf(not BROWSERS or ROOT_USER, "kein Browser installiert")
class RealBrowser(Case):
    def size(self, path: Path) -> tuple[int, int]:
        head = path.read_bytes()[:24]
        self.assertEqual(head[:4], b"\x89PNG")
        return int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")

    def test_page_on_both_screens(self):
        shots, text = webansicht.look("", ["pc", "handy"], file=self.root / "index.html", root=self.root, network="off")
        self.assertEqual(self.size(shots[0]), (1280, 800))
        self.assertEqual(self.size(shots[1])[1], 1266)
        self.assertIn("nichtDa", text)
        self.assertRegex(text, r"index\.html:\d+")
        self.assertIn("Moin", text)
        self.assertIn("fehlt.css: nicht gefunden (404)", text)
        self.assertIn("beispiel.invalid", text)
        self.assertIn("breit", text)  # div.breit ist zu breit fürs Handy
        self.assertEqual([p.name for p in images.TEMP_DIR.iterdir() if p.is_dir()], [])  # Profil wieder weg

    def test_over_tor_only_the_page_itself(self):
        """Nachgestellter Tor-Zugang: Alles Fremde geht dort hindurch, samt Namen. Der Browser meldet sich nicht beim
        Hersteller."""
        asked, proxy = [], socket.create_server(("127.0.0.1", 0), backlog=50)
        self.addCleanup(proxy.close)

        def serve():
            while True:
                try:
                    c, _ = proxy.accept()
                    with c:
                        c.settimeout(5)
                        c.recv(c.recv(2)[1])
                        c.sendall(b"\x05\x00")
                        named = c.recv(4)[3] == 3
                        asked.append(c.recv(c.recv(1)[0]).decode() if named else "IP")
                        c.recv(2)
                        c.sendall(b"\x05\x05\x00\x01" + bytes(6))
                except (OSError, IndexError):
                    if proxy.fileno() < 0:
                        return
        threading.Thread(target=serve, daemon=True).start()
        webansicht.look("", ["pc"], file=self.root / "index.html", root=self.root,
                        network=f"tor:{proxy.getsockname()[1]}")
        self.assertIn("beispiel.invalid", asked)
        self.assertNotIn("IP", asked)  # sonst hätte der Rechner den Namen selbst aufgelöst, an Tor vorbei
        calls = webansicht.CHROMIUM_CALLS + webansicht.FIREFOX_CALLS
        self.assertEqual([h for h in asked if any(fnmatch(h, c) for c in calls)], [])
        if others := sorted(set(asked) - {"beispiel.invalid"}):
            print("Der Browser fragte von selbst nach:", ", ".join(others), file=sys.stderr)

    def test_webrtc_does_not_bypass_tor(self):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
            udp.bind(("127.0.0.1", 0))
            udp.settimeout(1)
            (self.root / "anruf.html").write_text(
                "<title>Anruf</title><script>const pc = new RTCPeerConnection({iceServers: [{urls: 'stun:127.0.0.1:"
                f"{udp.getsockname()[1]}'}}]}}); pc.createDataChannel('x'); pc.createOffer().then(o => "
                "pc.setLocalDescription(o));</script>", encoding="utf-8")
            webansicht.look("", ["pc"], file=self.root / "anruf.html", root=self.root, network="tor:9")
            with self.assertRaises(TimeoutError):
                udp.recvfrom(2000)

    def test_local_server_without_vision(self):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write("<title>Laden</title><p>Drei Äpfel</p>".encode())
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        with mock.patch.object(webansicht, "find_browsers", lambda: [NO_BROWSER, *BROWSERS]):  # der erste startet nicht
            shots, text = webansicht.look(f"http://localhost:{server.server_port}/", ["handy"], network="off", vision=False)
        self.assertEqual(shots, [])
        self.assertIn("Drei Äpfel", text)


if __name__ == "__main__":
    unittest.main()
