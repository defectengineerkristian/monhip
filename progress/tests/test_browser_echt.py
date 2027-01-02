"""Der echte Browser-Prozess (app/browser_host.py mit Firefox bzw. pywebview) an eigenen Seiten auf 127.0.0.1: Tabs, neue
Fenster, gemeinsame Anmeldungen, Cookie-Meldungen, Downloads, Bilder, Maus und Tastatur – und über ein nachgestelltes Tor,
an dem nichts vorbeigehen darf. Ohne Browser übersprungen; unter Windows mit eigenem Profil und neben dem Bildschirm:
python -m unittest discover -s progress/tests -p test_browser_echt.py"""

import ctypes
import ctypes.util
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
import images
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
STRICT = BANNER.replace(" onclick=", " data-do=") + """<script nonce=abc>for (const b of document.querySelectorAll('button'))
b.onclick = () => { wahl.textContent = b.dataset.do.split("'")[1]; banner.remove(); }</script>"""
# Farbige Flächen in Anteilen des Fensters: So liegen sie bei jeder Fenstergröße unter denselben Koordinaten (0 bis 1000)
HAND = """<style>body{margin:0}body>*{position:absolute;box-sizing:border-box;margin:0;width:50vw;height:20vh}</style>
<div style="left:0;top:0;background:#c00000" onclick="alert('Gewonnen!');stand.textContent='geklickt'">Rot</div>
<div style="left:50vw;top:0;background:#00a000" onclick="stand.textContent=confirm('Wirklich?')?'ja':'nein'">Frage</div>
<div style="left:0;top:20vh" onclick="kaputt.machen()">Fehler</div><input style="left:50vw;top:20vh;width:25vw" title=Feld>
<input type=password style="left:75vw;top:20vh;width:25vw"><div class=cf-turnstile style="left:0;top:40vh">Kein Roboter?</div>
<a href=/drei target=_blank style="left:50vw;top:40vh">Drei</a><p id=stand style="left:0;top:60vh">offen</p>
<p id=tasten style="left:50vw;top:60vh"></p><div id=sicht style="left:0;top:80vh"></div>
<div style="left:0;top:280vh;background:#0000c0">unten</div><script>
onkeydown = e => tasten.textContent += e.code + ' '; onkeyup = e => tasten.textContent += '-' + e.code + ' ';
ondblclick = () => stand.textContent = 'doppelt'; setInterval(() => sicht.textContent = document.visibilityState, 50);
document.write('<script src=/fehlt.js><' + '/script>')</script>"""
PAGES = {
    "hand": HAND,
    "eins": "<p>Seite eins</p><a href=/zwei target=_blank>Zwei öffnen</a>"
            "<button onclick=\"window.open('/anmeldung', 'login', 'width=400,height=300')\">Anmelden</button>"
            "<p id=stand>abgemeldet</p><script>onmessage = e => stand.textContent = e.data</script>",
    "zwei": "<p>Seite zwei</p><a href=/drei>Weiter</a>",
    "drei": "<p>Seite drei</p>", "laden": "<a href=/datei.zip>Datei</a> <a href=/datei.zip target=_blank>Datei, neuer Tab</a>",
    # Der Titel sagt, wohin gerade getippt wird und was gefunden ist
    "suchen": "<p>Heu, Heu, Nadel, Heu</p><p id=stand></p><script>document.onselectionchange = () => { "
              "if (String(getSelection())) document.title = sessionStorage.treffer = getSelection(); }; "
              "(onfocus = onblur = () => document.title = document.hasFocus() ? 'Seite' : 'Suchfeld')(); "
              "stand.textContent = 'Treffer: ' + sessionStorage.treffer</script>",
    "anmeldung": "<p>Anmeldung</p><script>setTimeout(() => { if (opener) opener.postMessage('angemeldet', '*'); "
                 "window.close(); }, 1500)</script>",
    "werbung": "<p>Werbung</p><script>window.open('/drei')</script>",
    "setzen": "<p>gesetzt</p><script>document.cookie = 'nutzer=kim; path=/'</script>",
    "zeigen": "<p id=keks></p><script>keks.textContent = 'Keks: ' + document.cookie</script>",
    "banner": BANNER, "schranke": WALL, "langsam": "<p>endlich</p>", "geheim": "<p>Nur für Kim</p>", "streng": STRICT,
    "lage": "<p id=stand>offen</p><script>onmousedown = () => stand.textContent = mozInnerScreenX + ' ' + mozInnerScreenY; "
            "oncontextmenu = () => stand.textContent = 'rechts'</script>",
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


FILE = b"PK, eine kleine Datei"


class UserKeys:
    """Tasten wie von einem Menschen: unter Windows an das Fenster von Firefox, unter Linux über die Test-Erweiterung von
    X11 – dafür steht der Mauszeiger über dem Fenster."""
    NUMBERS = {"Escape": 0x1B, "F5": 0x74}

    def __init__(self, hwnd: int | None):
        self.hwnd = hwnd
        if plattform.WINDOWS:
            self.user = ctypes.WinDLL("user32")
            return
        names = [ctypes.util.find_library(name) for name in ("X11", "Xtst")]
        if not all(names):
            raise unittest.SkipTest("ohne XTest")
        self.x11, self.test = map(ctypes.CDLL, names)
        self.x11.XOpenDisplay.restype = ctypes.c_void_p
        self.x11.XStringToKeysym.restype = ctypes.c_ulong
        self.x11.XKeysymToKeycode.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        self.x11.XFlush.argtypes = self.x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
        self.test.XTestFakeKeyEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong]
        self.test.XTestFakeMotionEvent.argtypes = [ctypes.c_void_p, *[ctypes.c_int] * 3, ctypes.c_ulong]
        self.display = self.x11.XOpenDisplay(None)
        if not self.display:
            raise unittest.SkipTest("ohne X11")
        self.test.XTestFakeMotionEvent(self.display, -1, 300, 300, 0)
        self.x11.XFlush(self.display)
        time.sleep(0.3)

    def press(self, key: str, ctrl: bool = False):
        """key: Name unter X11"""
        if plattform.WINDOWS:
            number = self.NUMBERS.get(key)
            self._windows(number or ord(key.upper()), ctrl, 0 if ctrl or number else ord(key))
        else:
            codes = [self.x11.XKeysymToKeycode(self.display, self.x11.XStringToKeysym(name.encode()))
                     for name in (["Control_L"] if ctrl else []) + [key]]
            for code, down in [(code, 1) for code in codes] + [(code, 0) for code in reversed(codes)]:
                self.test.XTestFakeKeyEvent(self.display, code, down, 0)
                self.x11.XFlush(self.display)
                time.sleep(0.05)
        time.sleep(0.3)

    def _windows(self, number: int, ctrl: bool, char: int):
        user, hwnd, me = self.user, ctypes.c_void_p(self.hwnd), ctypes.WinDLL("kernel32").GetCurrentThreadId()
        thread, held = user.GetWindowThreadProcessId(hwnd, None), (ctypes.c_ubyte * 256)()
        if ctrl:
            held[0x11] = held[0xA2] = 0x80
        user.AttachThreadInput(me, thread, 1)
        try:
            user.SetKeyboardState(held)
            scan = user.MapVirtualKeyW(number, 0) << 16
            # WM_KEYDOWN, WM_CHAR und WM_KEYUP; wartet jedes Mal auf Firefox, solange bleibt auch Strg gedrückt
            for message, what, bits in ((0x0100, number, 1), (0x0102, char, 1), (0x0101, number, 0xC0000001)):
                if what:
                    user.SendMessageTimeoutW(hwnd, message, what, ctypes.c_void_p(bits | scan), 0, 8000, None)
            user.SetKeyboardState((ctypes.c_ubyte * 256)())
        finally:
            user.AttachThreadInput(me, thread, 0)


class Stage:
    """Fläche für Firefox wie in der Seitenleiste, neben dem Bildschirm (Windows)."""
    SIZE = 900, 700

    def __init__(self):
        self.ready, self.hwnd = threading.Event(), None
        threading.Thread(target=self._run, daemon=True).start()
        self.ready.wait(5)

    def _run(self):
        user, message = ctypes.WinDLL("user32"), ctypes.create_string_buffer(64)
        user.CreateWindowExW.restype = ctypes.c_void_p
        user.CreateWindowExW.argtypes = [ctypes.c_uint, ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint,
                                         *[ctypes.c_int] * 4, *[ctypes.c_void_p] * 4]
        WS_EX_TOOLWINDOW, WS_EX_NOACTIVATE, WS_POPUP, WS_VISIBLE = 0x80, 0x08000000, 0x80000000, 0x10000000
        self.hwnd = user.CreateWindowExW(WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE, "Static", "", WS_POPUP | WS_VISIBLE, -9000, 40,
                                         *self.SIZE, None, None, None, None)
        self.thread = ctypes.WinDLL("kernel32").GetCurrentThreadId()
        self.ready.set()
        while user.GetMessageW(message, None, 0, 0) > 0:
            user.DispatchMessageW(message)
        user.DestroyWindow(ctypes.c_void_p(self.hwnd))

    def move(self, x: int, y: int):
        SWP_NOSIZE, SWP_NOZORDER, SWP_NOACTIVATE = 0x0001, 0x0004, 0x0010
        ctypes.WinDLL("user32").SetWindowPos(ctypes.c_void_p(self.hwnd), None, x, y, 0, 0,
                                             SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE)

    def close(self):
        ctypes.WinDLL("user32").PostThreadMessageW(self.thread, 0x0012, 0, 0)  # WM_QUIT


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
    slow = threading.Event()  # bis dahin lädt „langsam“

    def do_GET(self):  # noqa: N802
        name = self.path.strip("/")
        if name == "langsam":
            self.slow.wait(20)
        if name.endswith(".zip"):
            return self.file(name)
        body = (f"<!doctype html><meta charset=utf-8><title>{name.capitalize()}</title><body>"
                + PAGES.get(name, "")).encode("utf-8")
        login = name == "geheim" and not self.headers["Authorization"]
        self.send_response(401 if login else 200 if name in PAGES else 404)
        if login:
            self.send_header("WWW-Authenticate", 'Basic realm="Laden"')
        if name == "streng":  # lässt nur das eigene Skript zu
            self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'nonce-abc'")
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:  # Tab inzwischen zu
            pass

    def file(self, name: str):
        """abbruch.zip endet mittendrin, endlos.zip kommt nur tröpfchenweise."""
        whole = name not in ("abbruch.zip", "endlos.zip")
        self.send_response(200)
        self.send_header("Content-Type", "application/zip")
        self.send_header("Content-Length", str(len(FILE) if whole else 50_000_000))
        self.end_headers()
        try:
            self.wfile.write(FILE)
            for _ in range(200 if name == "endlos.zip" else 0):
                self.wfile.write(b"x" * 20_000)
                time.sleep(0.05)
        except OSError:  # abgebrochen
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
        cls.stage = Stage() if plattform.WINDOWS else None
        cls.window = None
        cls.host = cls.start()

    @classmethod
    def on_event(cls, msg: dict):
        cls.events.append(msg)
        cls.window = msg.get("hwnd") or cls.window
        if msg.get("event") == "tab":
            browser.fit(cls.window, *Stage.SIZE)

    @classmethod
    def start(cls, proxy=None) -> browser.Host:
        host = browser.Host(cls.on_event, proxy)
        host.prefs = {"termsofuse.bypassNotification": True}  # nur hier: zustimmen kann nur der Nutzer
        with mock.patch.object(browser, "STORAGE", cls.dir / "browser"), \
                mock.patch.object(plattform, "downloads_dir", lambda: cls.dir / "Downloads"):
            host.start(themes.THEMES["dark"], size=Stage.SIZE, view=cls.stage and cls.stage.hwnd)
        return host

    @classmethod
    def tearDownClass(cls):
        cls.host.stop()
        if cls.stage:
            cls.stage.close()
        cls.server.shutdown()
        cls.server.server_close()
        for _ in range(20):  # der Browser gibt seine Dateien manchmal erst kurz danach frei
            shutil.rmtree(cls.dir, ignore_errors=True)
            if not cls.dir.exists():
                break
            time.sleep(0.25)

    def setUp(self):
        for tab in self.tabs()[1:]:
            self.host.request("close", tab=tab)
        self.tab = self.tabs()[0]
        self.host.request("show", tab=self.tab)  # wie die Seitenleiste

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

    def strangers(self):
        """Ab jetzt kommen die Seiten von einer fremden Website."""
        server = http.server.ThreadingHTTPServer(("127.0.0.2", 0), Pages)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        patch = mock.patch.object(type(self), "base", f"http://127.0.0.2:{server.server_port}/")
        patch.start()
        self.addCleanup(patch.stop)

    def until(self, check, message: str, timeout: float = 8):
        end = time.monotonic() + timeout
        while not check():
            self.assertLess(time.monotonic(), end, message)
            time.sleep(0.1)


@unittest.skipUnless(browser.available() and not plattform.MAC, "ohne Browser")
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
        self.assertEqual(event["opener"], self.tab)
        self.assertTrue(event["front"] or {"event": "selected", "tab": event["tab"]} in self.events)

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
        other = self.slow_tab()
        done = []
        waiting = threading.Thread(target=lambda: done.append(self.host.request("open", tab=other,
                                                                                url=self.base + "langsam")))
        waiting.start()
        time.sleep(0.3)
        self.assertIn("Seite eins", self.open("eins")["text"])
        self.assertEqual(done, [])
        Pages.slow.set()
        waiting.join(15)
        self.assertTrue(done[0]["loaded"])
        self.assertIn("endlich", self.read(other)["text"])

    def slow_tab(self) -> int:
        Pages.slow.clear()
        self.addCleanup(Pages.slow.set)
        return self.host.request("new")["tab"]

    def test_closing_answers_who_waits(self):
        other = self.slow_tab()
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

    def test_files_for_the_model(self):
        """Es erfährt nur die Adresse und lädt sie mit seinem eigenen Werkzeug, das vorher fragt."""
        self.open("laden")
        for label in ("Datei", "Datei, neuer Tab"):
            found = self.click(self.tab, label).get("files", [])
            self.until(lambda: found + self.read(self.tab).get("files", []) == [self.base + "datei.zip"], label)
            self.until(lambda: self.tabs() == [self.tab], "Der leere Tab blieb offen")
        self.until(lambda: self.saved() == [], "Reste im Ordner „Downloads“")

    def saved(self) -> list[str]:
        return sorted(path.name for path in (self.dir / "Downloads").glob("*"))

    def fetch(self, name: str) -> list[dict]:
        """Eine Datei, wie sie der Nutzer lädt: In diesem Tab hat das Modell nichts getan. → ihr Stand, laufend ergänzt"""
        self.addCleanup(shutil.rmtree, self.dir / "Downloads", ignore_errors=True)
        states = []
        patch = mock.patch.object(type(self), "on_event", side_effect=lambda msg: (
            states.append(msg) if msg.get("event") == "file" else None, self.events.append(msg)))
        self.host.on_event = patch.start()
        self.addCleanup(patch.stop)
        self.host.tell("go", tab=self.host.request("new")["tab"], where=self.base + name)
        self.until(lambda: states, f"{name} kam nicht")
        return states

    def test_files_for_the_user(self):
        for name in ("datei.zip", "datei(1).zip" if plattform.WINDOWS else "datei (1).zip"):
            states = self.fetch("datei.zip")
            self.until(lambda: states[-1]["state"] == "done", str(states))
            self.assertEqual((states[-1]["path"], states[-1]["got"]), (str(self.dir / "Downloads" / name), len(FILE)))
            self.assertEqual(Path(states[-1]["path"]).read_bytes(), FILE)

    def test_cancelled_and_broken_downloads(self):
        states = self.fetch("endlos.zip")
        self.until(lambda: states[-1]["got"] and states[-1]["total"] == 50_000_000, str(states))
        self.host.request("cancel", file=states[-1]["file"])
        self.until(lambda: states[-1]["state"] == "canceled", str(states))
        self.until(lambda: self.saved() == [], "Ein halber Download blieb liegen")
        states = self.fetch("abbruch.zip")
        self.until(lambda: states[-1]["state"] == "failed", str(states))

    def test_cookie_notices(self):
        self.assertIn("offen", self.open("banner")["text"])  # auf eigenen Seiten bleibt die Meldung stehen
        self.strangers()
        page = self.open("banner")
        self.assertIn("abgelehnt", page["text"])
        self.assertNotIn("Alle akzeptieren", json.dumps(page["items"]))
        self.assertFalse(page["wall"])
        self.assertIn("abgelehnt", self.open("banner")["text"])  # auch beim zweiten Mal, dieselbe Adresse noch einmal
        page = self.open("schranke")  # Zustimmen oder zahlen: bleibt, mit Hinweis fürs Modell
        self.assertTrue(page["wall"])
        self.assertIn("Akzeptieren und weiter", json.dumps(page["items"]))
        self.assertIn("Stimme nicht zu", browser.page_text(page))

    def test_strict_pages(self):
        """Auch wo die Seite fremde Skripte verbietet, laufen die von Monhip."""
        self.strangers()
        self.assertIn("abgelehnt", self.open("streng")["text"])

    @unittest.skipUnless(plattform.WINDOWS, "unter Linux fragt WebKitGTK in der Seite")
    def test_name_and_password(self):
        """Das Fenster für Name und Passwort beantwortet der Nutzer, oder das Modell geht auf eine andere Seite."""
        self.assertFalse(self.host.request("open", tab=self.tab, url=self.base + "geheim")["loaded"])
        with self.assertRaisesRegex(ToolError, "Die gibt der Nutzer selbst ein"):
            self.read(self.tab)
        self.assertIn("Seite eins", self.open("eins")["text"])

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


@unittest.skipUnless(browser.available() and not plattform.MAC, "ohne Browser")
class Hand(WithPages):
    """Bild, Maus und Tastatur"""

    def setUp(self):
        super().setUp()
        self.news = {"messages": [], "errors": []}
        self.request("open", url=self.base + "hand")

    def request(self, op: str, **args) -> dict:
        out = self.host.request(op, tab=self.tab, **args)
        for kind, known in self.news.items():
            known += out.pop(kind, [])
        return out

    def do(self, kind: str, site=None, **args) -> dict:
        out = self.request("input", kind=kind, site=site, **args)
        return {**self.request("rest"), **out}

    def click_at(self, x: int, y: int, button: str = "left", count: int = 1, **args) -> dict:
        return self.do("click", x=x, y=y, button=button, count=count, **args)

    def press(self, *keys: str):
        self.request("input", kind="keys", keys=list(keys), down=True, site=None)
        self.request("input", kind="keys", keys=list(keys), down=False, site=None)

    def text(self) -> str:
        return self.request("read")["text"]

    def value(self) -> str:
        return next(item["value"] for item in self.request("read")["items"] if item["label"] == "Feld")

    def picture(self, full: bool = False, pixels: int = 50_000_000) -> tuple[dict, Path]:
        path = self.dir / "bild.png"
        return self.request("picture", path=str(path), full=full, pixels=pixels), path

    def color(self, path: Path, x: float, y: float) -> str:
        """Farbe an dieser Stelle (Anteile am Bild), über eine BMP-Datei gelesen, die unten beginnt."""
        bmp = self.dir / "bild.bmp"
        w, h = images.convert(path, bmp)
        data = bmp.read_bytes()
        start, bits = int.from_bytes(data[10:14], "little"), int.from_bytes(data[28:30], "little")
        at = start + (h - 1 - int(y * h)) * ((w * bits // 8 + 3) & ~3) + int(x * w) * bits // 8
        return bytes(reversed(data[at:at + 3])).hex()

    def test_picture(self):
        page, path = self.picture()
        w, h = images.size(path)
        self.assertEqual((w, h), (round(page["width"] * page["density"]), round(page["height"] * page["density"])))
        self.assertEqual([self.color(path, x, .1) for x in (.25, .75)], ["c00000", "00a000"])
        self.assertEqual((page["title"], page["top"], page["tab"]), ("Hand", 0, self.tab))
        self.assertEqual(round(page["total"] / page["height"]), 3)

    def test_whole_page(self):
        page, path = self.picture(full=True)
        self.assertEqual(page["shown"], page["total"])
        self.assertEqual([self.color(path, .25, y) for y in (.01, .99)], ["c00000", "0000c0"])
        width = page["width"] * page["density"]
        page, path = self.picture(full=True, pixels=int(width * page["height"] * page["density"]))  # nur ein Fenster hoch
        self.assertLess(page["shown"], page["total"])
        self.assertAlmostEqual(images.size(path)[1], page["height"] * page["density"], delta=3)
        self.assertEqual(self.color(path, .25, .1), "c00000")

    def test_message_boxes_do_not_block(self):
        self.click_at(250, 100)
        self.assertEqual(self.news["messages"], ["Gewonnen!"])
        self.assertIn("geklickt", self.text())
        self.click_at(750, 100)
        self.assertEqual(self.news["messages"][1:], ["Wirklich? – mit OK beantwortet"])
        self.assertIn("ja", self.text())

    def test_strangers_get_no_consent(self):
        self.strangers()
        self.news["errors"].clear()  # von der eigenen Seite davor
        self.request("open", url=self.base + "hand")
        self.click_at(750, 100)
        self.assertIn("mit Abbrechen beantwortet", self.news["messages"][0])
        self.assertIn("nein", self.text())
        self.assertEqual(self.news["errors"], [])  # Fehler nur von eigenen Seiten

    def test_errors_of_own_pages(self):
        self.assertEqual([e.split("/")[-1] for e in self.news["errors"]], ["fehlt.js"])
        self.click_at(250, 300)
        self.assertIn("kaputt", self.news["errors"][1])

    def test_mouse(self):
        self.click_at(250, 700, count=2)
        self.assertIn("doppelt", self.text())
        opened = self.click_at(750, 500)["opened"]
        self.assertEqual(len(opened), 1)
        self.host.request("settle", tab=opened[0])
        self.assertIn("Seite drei", self.read(opened[0])["text"])
        self.do("scroll", x=500, y=500, notches=3)
        self.assertGreater(self.picture()[0]["top"], 100)

    @unittest.skipUnless(plattform.WINDOWS, "unter Linux ist es ein Fenster für sich")
    def test_after_moving_the_window(self):
        """Firefox erfährt nicht von selbst, dass Monhip woanders steht. Auswahllisten gingen an der alten Stelle auf."""
        self.request("open", url=self.base + "lage")
        self.click_at(500, 500)
        x, y = map(float, self.text().split())
        self.stage.move(-8900, 90)
        self.addCleanup(self.stage.move, -9000, 40)
        self.click_at(500, 500)
        self.assertEqual([*map(float, self.text().split())], [x + 100, y + 50])
        self.click_at(500, 500, "right")
        self.assertIn("rechts", self.text())

    def test_keyboard(self):
        self.assertEqual(self.request("point", x=620, y=300)["label"], "Feld")
        self.click_at(620, 300)
        self.do("text", text="Größe 5 €")
        self.assertEqual(self.value(), "Größe 5 €")
        self.press("ctrl", "a")
        self.press("shift", "b")
        self.assertEqual(self.value(), "B")
        self.click_at(250, 700)
        self.request("input", kind="keys", keys=["left"], down=True, site=None)  # halten
        time.sleep(0.2)
        self.assertNotIn("-ArrowLeft", self.text())
        self.request("input", kind="keys", keys=["left"], down=False, site=None)
        time.sleep(0.2)
        self.assertIn("-ArrowLeft", self.text())
        self.press("f5")
        self.request("rest")
        self.assertNotIn("ArrowLeft", self.text())  # eine frische Seite

    def test_keys_of_the_browser(self):
        """F5 und Strg+F gehören dem Nutzer: Beim Modell ist F5 nur ein Neuladen, und Strg+F bekommt die Seite."""
        height = self.picture()[0]["height"]
        self.press("ctrl", "f")
        self.assertIn("KeyF", self.text())
        time.sleep(0.5)
        self.assertEqual(self.picture()[0]["height"], height)  # das Suchfeld von Firefox nähme der Seite Platz weg
        loads = lambda: [e for e in self.events if e.get("event") == "loaded" and e["url"].endswith("suchen")]  # noqa: E731
        tab, before = self.host.request("new")["tab"], len(loads())  # hier hat das Modell nichts getan
        self.host.request("show", tab=tab)
        self.host.tell("go", tab=tab, where=self.base + "suchen")
        self.until(lambda: len(loads()) > before, "Die Seite kam nicht")
        title = lambda: next(t["title"] for t in self.host.request("tabs")["tabs"] if t["tab"] == tab)  # noqa: E731
        self.host.request("focus", tab=tab)
        keys = UserKeys(self.window)
        if plattform.WINDOWS:
            self.until(lambda: title() == "Seite", "Die Seite bekommt die Tastatur nicht")
        keys.press("f", ctrl=True)
        if plattform.WINDOWS:
            self.until(lambda: title() == "Suchfeld", "Kein Suchfeld")
        for key in "nadel":
            keys.press(key)
        self.until(lambda: title() == "Nadel", "Nicht gefunden")
        keys.press("Escape")
        keys.press("F5")
        self.until(lambda: len(loads()) > before + 1, "F5 lädt nicht neu")
        self.assertIn("Treffer: Nadel", self.read(tab)["text"])

    def test_search_field_from_outside(self):
        """Strg+F im Adressfeld von Monhip"""
        height = self.picture()[0]["height"]
        self.request("find")
        if plattform.WINDOWS:
            self.until(lambda: self.picture()[0]["height"] < height, "Kein Suchfeld")

    def test_passwords_and_captchas_stay_with_the_user(self):
        self.click_at(870, 300)
        for kind, args in (("text", {"text": "geheim"}), ("keys", {"keys": ["a"], "down": True})):
            with self.assertRaisesRegex(ToolError, "Passwörter gibt der Nutzer selbst ein"):
                self.do(kind, **args)
        self.press("tab")  # weiter zum nächsten Feld darf es
        with self.assertRaisesRegex(ToolError, "Captcha"):
            self.click_at(250, 500)

    def test_stops_on_another_website(self):
        site = self.click_at(250, 700)["site"]
        self.click_at(250, 700, site=site)
        with self.assertRaisesRegex(ToolError, "andere Website"):
            self.click_at(250, 700, site="https://example.org")

    def test_same_page_again(self):
        """Auch mit „#“ in der Adresse zeigt es den neuen Stand einer Seite, die es gerade geändert hat."""
        self.click_at(250, 100)
        self.assertIn("geklickt", self.text())
        self.assertTrue(self.request("open", url=self.base + "hand#stand")["loaded"])
        self.assertIn("offen", self.text())

    @unittest.skipUnless(plattform.WINDOWS, "unter Linux hat jeder Tab ein eigenes Fenster")
    def test_hidden_tabs_rest(self):
        self.until(lambda: "visible" in self.text(), "Der Tab zeichnet nicht")
        self.host.request("hide")
        self.until(lambda: "hidden" in self.text(), "Der Tab zeichnet weiter")
        self.assertEqual(self.color(self.picture()[1], .25, .1), "c00000")  # ein Bild geht trotzdem
        self.host.request("hide")
        self.host.request("show", tab=self.tab)
        self.until(lambda: "visible" in self.text(), "Der Tab bleibt stehen")


@unittest.skipUnless(browser.available() and not plattform.MAC, "ohne Browser")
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

    def test_own_computer_only_if_asked_for(self):
        own = f"http://127.0.0.1:{self.server.server_address[1]}/"
        self.host.request("open", tab=self.tab, url=own + "eins")
        self.assertNotIn("Seite eins", self.read(self.tab)["text"])
        watch = Watch()
        self.addCleanup(watch.close)
        self.host.allow(own)
        self.addCleanup(self.proxy.own.clear)
        for name in ("127.0.0.1", "localhost"):
            self.host.request("open", tab=self.tab, url=own.replace("127.0.0.1", name) + "eins")
            self.assertIn("Seite eins", self.read(self.tab)["text"])
        with mock.patch.dict(PAGES, spion=watch.page()):  # auch eine eigene Seite erreicht nur diesen einen Port
            self.host.request("open", tab=self.tab, url=own + "spion")
            self.assertIn("WebRTC: undefined", self.read(self.tab)["text"])
            time.sleep(2)
        self.assertEqual(watch.seen, [])
        self.assertIn(watch.tcp.getsockname()[1], self.proxy.missed)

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

    def test_cookie_notices(self):
        """Auch im privaten Modus laufen die Skripte von Monhip."""
        self.assertIn("abgelehnt", self.open("banner")["text"])

    def test_stays_closed_if_it_does_not_reach_the_proxy(self):
        host = self.start(SimpleNamespace(port=self.tor.port, check=self.proxy.check))  # ein anderer Proxy
        self.addCleanup(host.stop)
        with self.assertRaisesRegex(ToolError, "nicht über Tor leiten"):
            host.request("read")
        self.assertIn("direct", [event.get("event") for event in self.events])


if __name__ == "__main__":
    unittest.main()
