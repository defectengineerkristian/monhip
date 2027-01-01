"""Der echte Browser-Prozess (app/browser_host.py mit pywebview) an eigenen Seiten auf 127.0.0.1: Tabs, neue Fenster,
gemeinsame Anmeldungen, Cookie-Meldungen – und über ein nachgestelltes Tor, an dem nichts vorbeigehen darf. Ohne
pywebview übersprungen; unter Windows ohne sichtbares Fenster:
python -m unittest discover -s progress/tests -p test_browser_echt.py"""

import http.server
import json
import shutil
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "app"))

import browser
import plattform
import themes
import tor
import web
from fehler import ToolError
from test_tor import FakeTor

BANNER = """<main><h1>Laden</h1><p>Inhalt der Seite.</p></main><p id=wahl>offen</p>
<div role=dialog id=banner style="position:fixed;bottom:0;left:0;right:0;background:#eee">Wir verwenden Cookies und
geben Daten an unsere Partner. <button onclick="wahl.textContent='zugestimmt';banner.remove()">Alle akzeptieren</button>
<button onclick="wahl.textContent='abgelehnt';banner.remove()">Alle ablehnen</button></div>"""
WALL = """<main><h1>Zeitung</h1></main><div role=dialog style="position:fixed;bottom:0;background:#eee">Weiterlesen mit
Werbung: Wir verwenden Cookies und Tracking. <button>Akzeptieren und weiter</button> Oder werbefrei für 3,99 € im Monat.
<button>Jetzt abonnieren</button></div>"""
PAGES = {
    "eins": "<p>Seite eins</p><a href=/zwei target=_blank>Zwei öffnen</a>"
            "<button onclick=\"window.open('/anmeldung', 'login', 'width=400,height=300')\">Anmelden</button>"
            "<p id=stand>abgemeldet</p><script>onmessage = e => stand.textContent = e.data</script>",
    "zwei": "<p>Seite zwei</p><a href=/drei>Weiter</a>",
    "drei": "<p>Seite drei</p>",
    "anmeldung": "<p>Anmeldung</p><script>setTimeout(() => { if (opener) opener.postMessage('angemeldet', '*'); "
                 "window.close(); }, 1500)</script>",
    "werbung": "<p>Werbung</p><script>window.open('/drei')</script>",
    "setzen": "<p>gesetzt</p><script>document.cookie = 'nutzer=kim; path=/'</script>",
    "zeigen": "<p id=keks></p><script>keks.textContent = 'Keks: ' + document.cookie</script>",
    "banner": BANNER, "schranke": WALL, "langsam": "<p>endlich</p>",
}
# Versucht auf allen Wegen, diesen Rechner direkt zu erreichen (%(tcp)d und %(udp)d sind Ports von Watch)
SPY = """<p>Spion</p><p id=rtc></p><img src="http://127.0.0.1:%(tcp)d/bild"><img src="http://localhost:%(tcp)d/bild">
<iframe src="http://127.0.0.1:%(tcp)d/rahmen"></iframe><iframe id=leer></iframe><script>
rtc.textContent = 'WebRTC: ' + typeof RTCPeerConnection;
for (const w of [window, leer.contentWindow]) try {
  const pc = new w.RTCPeerConnection({iceServers: [{urls: 'stun:127.0.0.1:%(udp)d'}]});
  pc.createDataChannel('x'); pc.createOffer().then(o => pc.setLocalDescription(o));
} catch (e) {}
try { new WebSocket('ws://127.0.0.1:%(tcp)d/'); } catch (e) {}
try { new WebTransport('https://127.0.0.1:%(udp)d/'); } catch (e) {}
fetch('http://127.0.0.1:%(tcp)d/abruf', {mode: 'no-cors'}).catch(() => {});</script>"""


class Watch:
    """Merkt sich, was auf diesem Rechner direkt ankommt."""

    def __init__(self):
        self.tcp, self.udp = socket.create_server(("127.0.0.1", 0)), socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.udp.bind(("127.0.0.1", 0))
        self.seen = []
        for target in (self._tcp, self._udp):
            threading.Thread(target=target, daemon=True).start()

    def page(self) -> str:
        return SPY % {"tcp": self.tcp.getsockname()[1], "udp": self.udp.getsockname()[1]}

    def _tcp(self):
        try:
            while True:
                self.tcp.accept()[0].close()
                self.seen.append("TCP")
        except OSError:
            pass

    def _udp(self):
        try:
            while self.udp.recvfrom(2000):
                self.seen.append("UDP")
        except OSError:
            pass

    def close(self):
        self.tcp.close()
        self.udp.close()


class Pages(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        name = self.path.strip("/")
        if name == "langsam":
            time.sleep(2)
        body = (f"<!doctype html><meta charset=utf-8><title>{name.capitalize()}</title><body>"
                + PAGES.get(name, "")).encode("utf-8")
        self.send_response(200 if name in PAGES else 404)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:  # Tab inzwischen zu
            pass

    def log_message(self, *_args):
        pass


class WithPages(unittest.TestCase):
    """Ein Browser für die ganze Klasse und die Seiten PAGES."""

    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Pages)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}/"
        cls.dir = Path(tempfile.mkdtemp())
        cls.events = []
        cls.host = cls.start()

    @classmethod
    def start(cls, proxy=None) -> browser.Host:
        host = browser.Host(cls.events.append, proxy)
        with mock.patch.object(browser, "STORAGE", cls.dir / "browser"):
            host.start(themes.THEMES["dark"], size=(900, 700))
        return host

    @classmethod
    def tearDownClass(cls):
        cls.host.stop()
        cls.server.shutdown()
        cls.server.server_close()
        for _ in range(20):  # WebView2 gibt seine Dateien erst kurz danach frei
            shutil.rmtree(cls.dir, ignore_errors=True)
            if not cls.dir.exists():
                break
            time.sleep(0.25)

    def setUp(self):
        for tab in self.tabs()[1:]:
            self.host.request("close", tab=tab)
        self.tab = self.tabs()[0]

    def tabs(self) -> list[int]:
        return [tab["tab"] for tab in self.host.request("tabs")["tabs"]]

    def open(self, name: str, tab: int | None = None) -> dict:
        tab = tab or self.tab
        self.assertTrue(self.host.request("open", tab=tab, url=self.base + name)["loaded"], name)
        return self.read(tab)

    def read(self, tab: int) -> dict:
        return self.host.request("read", tab=tab)

    def click(self, tab: int, label: str) -> dict:
        nr = next(item["nr"] for item in self.read(tab)["items"] if item["label"] == label)
        return self.host.request("click", tab=tab, nr=nr)

    def until(self, check, message: str, timeout: float = 8):
        end = time.monotonic() + timeout
        while not check():
            self.assertLess(time.monotonic(), end, message)
            time.sleep(0.1)


@unittest.skipUnless(browser.available() and not plattform.MAC, "pywebview ist nicht installiert")
class RealBrowser(WithPages):
    def test_open_switch_and_close_tabs(self):
        self.assertIn("Seite eins", self.open("eins")["text"])
        second = self.host.request("new")["tab"]
        self.assertGreater(second, self.tab)
        self.assertIn("Seite zwei", self.open("zwei", second)["text"])
        page = self.read(self.tab)  # die erste Seite blieb offen
        self.assertIn("Seite eins", page["text"])
        self.assertEqual([(t["tab"], t["title"]) for t in page["tabs"]], [(self.tab, "Eins"), (second, "Zwei")])
        self.host.request("show", tab=second)
        self.assertEqual(self.host.request("read")["tab"], second)  # ohne Angabe: der sichtbare
        self.assertTrue(self.click(second, "Weiter")["navigated"])
        self.assertIn("Seite drei", self.read(second)["text"])
        self.host.request("close", tab=self.tab)
        with self.assertRaisesRegex(ToolError, f"Tab {self.tab} gibt es nicht"):
            self.read(self.tab)
        self.host.request("close", tab=second)  # der letzte bleibt und zeigt die Startseite
        self.until(lambda: "Browser" == self.read(second)["title"], "Startseite kam nicht")
        self.assertEqual(self.tabs(), [second])

    def test_closing_the_visible_tab(self):
        """Ohne Nummer gilt dann sofort ein anderer: Das Modell schließt und liest manchmal in einem Zug."""
        self.open("eins")
        second = self.host.request("new")["tab"]
        self.host.request("show", tab=second)
        self.host.request("close", tab=second)
        self.assertIn("Seite eins", self.host.request("read")["text"])

    def test_back(self):
        back = lambda: self.host.request("back", tab=self.tab)["result"]  # noqa: E731
        new = self.host.request("new")["tab"]
        self.host.request("close", tab=self.tab)  # ein frischer Tab: vor der ersten Seite nur die Startseite
        self.tab = new
        self.open("eins")
        self.open("zwei")
        self.click(self.tab, "Weiter")
        self.assertIn("Seite drei", self.read(self.tab)["text"])
        self.assertEqual(back(), "ok")
        self.assertIn("Seite zwei", self.read(self.tab)["text"])
        self.assertTrue(self.click(self.tab, "Weiter")["navigated"])  # die Seite ist wieder voll bedienbar
        self.assertEqual([back(), back()], ["ok", "ok"])
        self.assertIn("Seite eins", self.read(self.tab)["text"])
        self.assertEqual(back(), "none")
        self.assertIn("Seite eins", self.read(self.tab)["text"])

    def test_links_open_in_new_tabs(self):
        self.open("eins")
        out = self.click(self.tab, "Zwei öffnen")
        self.assertEqual(len(out["opened"]), 1)
        self.host.request("settle", tab=out["opened"][0])
        self.assertIn("Seite zwei", self.read(out["opened"][0])["text"])
        event = next(e for e in self.events if e.get("event") == "tab" and e["tab"] == out["opened"][0])
        self.assertEqual((event["opener"], event["front"]), (self.tab, True))

    @unittest.skipUnless(plattform.WINDOWS, "WebKitGTK: ohne window.opener")
    def test_login_window_reports_back(self):
        self.open("eins")
        login = self.click(self.tab, "Anmelden")["opened"][0]
        self.until(lambda: "angemeldet" in self.read(self.tab)["text"], "Die Anmeldung kam nicht an")
        self.until(lambda: login not in self.tabs(), "Das Fenster der Anmeldung blieb offen")

    def test_unreachable_page(self):
        """Danach geht der Tab weiter – unter Linux hing er."""
        with socket.create_server(("127.0.0.1", 0)) as server:
            port = server.getsockname()[1]  # gleich wieder frei
        self.host.request("open", tab=self.tab, url=f"http://127.0.0.1:{port}/")
        self.assertNotIn("Seite eins", self.read(self.tab)["text"])
        self.open("eins")
        self.assertIn("Seite eins", self.read(self.tab)["text"])

    def test_pages_do_not_open_windows_on_their_own(self):
        self.open("werbung")
        time.sleep(1)
        self.assertEqual(self.tabs(), [self.tab])

    def test_tabs_share_logins(self):
        self.open("setzen")
        self.assertIn("nutzer=kim", self.open("zeigen", self.host.request("new")["tab"])["text"])

    def test_a_loading_tab_does_not_block_the_others(self):
        other = self.host.request("new")["tab"]
        done = []
        waiting = threading.Thread(target=lambda: done.append(self.host.request("open", tab=other,
                                                                                url=self.base + "langsam")))
        waiting.start()
        time.sleep(0.3)
        self.assertIn("Seite eins", self.open("eins")["text"])
        self.assertEqual(done, [])
        waiting.join(15)
        self.assertTrue(done[0]["loaded"])
        self.assertIn("endlich", self.read(other)["text"])

    def test_closing_answers_who_waits(self):
        other = self.host.request("new")["tab"]
        errors = []

        def wait():
            try:
                self.host.request("open", tab=other, url=self.base + "langsam")
            except ToolError as e:
                errors.append(str(e))

        waiting = threading.Thread(target=wait)
        waiting.start()
        time.sleep(0.5)
        self.host.request("close", tab=other)
        waiting.join(3)
        self.assertEqual(errors, ["Der Tab wurde geschlossen."])

    def test_cookie_notices(self):
        page = self.open("banner")
        self.assertIn("abgelehnt", page["text"])
        self.assertNotIn("Alle akzeptieren", json.dumps(page["items"]))
        self.assertFalse(page["wall"])
        self.assertIn("abgelehnt", self.open("banner")["text"])  # auch beim zweiten Mal, dieselbe Adresse noch einmal
        page = self.open("schranke")  # Zustimmen oder zahlen: bleibt, mit Hinweis fürs Modell
        self.assertTrue(page["wall"])
        self.assertIn("Akzeptieren und weiter", json.dumps(page["items"]))
        self.assertIn("Stimme nicht zu", browser.page_text(page))

    def test_limit(self):
        while len(self.tabs()) < browser.MAX_TABS:
            self.host.request("new")
        with self.assertRaisesRegex(ToolError, "schon 12 Tabs offen"):
            self.host.request("new")

    @unittest.skipUnless(plattform.WINDOWS, "WebKitGTK: ohne WebRTC")
    def test_spy_gets_through_without_tor(self):
        """Gegenprobe zu OverTor.test_nothing_bypasses_tor: Ohne Tor kommt der Spion durch."""
        watch = Watch()
        self.addCleanup(watch.close)
        with mock.patch.dict(PAGES, spion=watch.page()):
            self.assertIn("WebRTC: function", self.open("spion")["text"])
        self.until(lambda: {"TCP", "UDP"} <= set(watch.seen), f"Der Spion erreicht nichts: {watch.seen}")


@unittest.skipUnless(browser.available() and not plattform.MAC, "pywebview ist nicht installiert")
class OverTor(WithPages):
    """Der Browser über tor.Proxy und ein nachgestelltes Tor, das jede Verbindung zum Webserver mit PAGES bringt."""

    @classmethod
    def setUpClass(cls):
        cls.proxy = tor.Proxy()
        super().setUpClass()
        cls.tor = FakeTor(cls.server.server_address)
        cls.ports = mock.patch.object(web, "TOR_PORTS", (cls.tor.port,))
        cls.ports.start()
        web.use_tor(True)
        cls.base = "http://laden.test/"

    @classmethod
    def start(cls, proxy=None) -> browser.Host:
        return super().start(proxy or cls.proxy)

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        web.use_tor(False)
        cls.ports.stop()
        cls.tor.close()
        cls.proxy.close()

    def test_nothing_bypasses_tor(self):
        watch = Watch()
        self.addCleanup(watch.close)
        with mock.patch.dict(PAGES, spion=watch.page()):
            self.assertIn("WebRTC: undefined", self.open("spion")["text"])
            time.sleep(3)
        self.assertEqual(watch.seen, [])
        self.assertIn((3, "laden.test", 80), self.tor.seen)  # Tor bekommt den Namen, aufgelöst wird er nicht hier
        self.assertFalse([host for _kind, host, _port in self.tor.seen if web.is_local(host)])

    def test_own_computer_is_out_of_reach(self):
        self.host.request("open", tab=self.tab, url=f"http://127.0.0.1:{self.server.server_address[1]}/eins")
        self.assertNotIn("Seite eins", self.read(self.tab)["text"])

    def test_tabs_share_logins_until_the_browser_closes(self):
        self.open("setzen")
        self.assertIn("nutzer=kim", self.open("zeigen", self.host.request("new")["tab"])["text"])
        other = self.start()
        try:
            other.request("open", url=self.base + "zeigen")
            self.assertNotIn("nutzer=kim", other.request("read")["text"])
        finally:
            other.stop()
        for path in (self.dir / "browser").rglob("*"):
            try:
                data = path.read_bytes() if path.is_file() else b""
            except OSError:  # noch gesperrt
                continue
            self.assertFalse(b"laden.test" in data or "laden.test".encode("utf-16-le") in data, path)

    def test_stays_closed_if_it_does_not_reach_the_proxy(self):
        host = self.start(SimpleNamespace(port=self.tor.port, check=self.proxy.check))  # ein anderer Proxy
        self.addCleanup(host.stop)
        with self.assertRaisesRegex(ToolError, "nicht über Tor leiten"):
            host.request("read")
        self.assertIn("direct", [event.get("event") for event in self.events])


if __name__ == "__main__":
    unittest.main()
