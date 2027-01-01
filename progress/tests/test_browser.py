"""Browser in der Seitenleiste (app/browser.py, app/browserpanel.py, Werkzeuge in app/agent.py) ohne pywebview und
ohne Netz: Adressen, Aufbereitung einer Seite fürs Modell, das Protokoll mit einem Ersatz-Browser-Prozess, Tabs, das
Warten auf den Nutzer und die Werkzeuge des Modells: python -m unittest discover -s progress/tests -p test_browser.py"""

import ctypes
import gc
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import tkinter as tk
import unittest
from pathlib import Path
from tkinter import ttk
from types import ModuleType, SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "app"))

import agent
import browser
import browserpanel
import icons
import themes
import web
import werkzeugtexte
from fehler import ToolError
from i18n import tr

PAGE = {"url": "https://example.org/login", "title": "Anmelden", "text": "Willkommen\n\n\n\nBitte anmelden.",
        "items": [{"nr": 1, "kind": "link", "label": "Startseite", "value": "", "href": "https://example.org/",
                   "checked": None},
                  {"nr": 2, "kind": "field", "label": "E-Mail", "value": "a@b.de", "href": "", "checked": None},
                  {"nr": 3, "kind": "password", "label": "Passwort", "value": "", "href": "", "checked": None},
                  {"nr": 4, "kind": "checkbox", "label": "Angemeldet bleiben", "value": "", "href": "",
                   "checked": True},
                  {"nr": 5, "kind": "button", "label": "Anmelden", "value": "", "href": "", "checked": None}],
        "captcha": True, "password": True}

TABS = [{"tab": 1, "title": "Startseite", "url": "https://example.org/"},
        {"tab": 4, "title": "", "url": "https://www.example.org/login"}, {"tab": 5, "title": "", "url": "about:blank"}]


class Urls(unittest.TestCase):
    def test_normalize(self):
        self.assertEqual(browser.normalize_url("example.org/a?b=1"), "https://example.org/a?b=1")
        self.assertEqual(browser.normalize_url(" HTTP://x.de "), "HTTP://x.de")
        self.assertEqual(browser.normalize_url("localhost:8000/app"), "http://localhost:8000/app")
        self.assertEqual(browser.normalize_url("127.0.0.1"), "http://127.0.0.1")

    def test_only_http(self):
        for bad in ("", "javascript:alert(1)", "file:///C:/Windows/win.ini", "data:text/html,<b>x</b>"):
            with self.subTest(url=bad), self.assertRaises(ToolError):
                browser.normalize_url(bad)

    def test_over_tor_only_the_internet(self):
        self.addCleanup(web.use_tor, False)
        web.use_tor(True)
        with mock.patch.object(browser, "CAN_TOR", True):
            self.assertEqual(browser.normalize_url("example.org"), "https://example.org")
            for local in ("localhost:8000", "127.0.0.1", "192.168.178.1", "http://[::1]/"):
                with self.subTest(url=local), self.assertRaisesRegex(ToolError, "nur Seiten im Internet"):
                    browser.normalize_url(local)


class PageText(unittest.TestCase):
    def test_controls_and_hints(self):
        out = browser.page_text(PAGE)
        self.assertTrue(out.startswith("Seite: Anmelden\nAdresse: https://example.org/login\n\nWillkommen\n\nBitte"))
        self.assertIn("[1] Link: Startseite", out)
        self.assertIn("[2] Eingabefeld: E-Mail (Inhalt: a@b.de)", out)
        self.assertIn("[3] Passwortfeld: Passwort – gibt der Nutzer selbst ein", out)
        self.assertIn("[4] Kästchen: Angemeldet bleiben (an)", out)
        self.assertIn("ein Passwortfeld und ein Captcha", out)
        self.assertIn("browser_nutzer_fragen", out)

    def test_long_text_continues_and_lists_controls_once(self):
        page = {**PAGE, "text": "x" * 250, "captcha": False, "password": False}
        first = browser.page_text(page, chars=100, items=2)
        self.assertIn("browser_lesen, start=100; insgesamt 250 Zeichen", first)
        self.assertIn("…und 3 weitere", first)
        self.assertNotIn("Hinweis:", first)
        later = browser.page_text(page, start=200, chars=100)
        self.assertNotIn("Bedienelemente", later)
        self.assertNotIn("weiter mit", later)

    def test_open_tabs_and_wall(self):
        self.assertNotIn("Offene Tabs", browser.page_text({**PAGE, "tab": 1, "tabs": TABS[:1]}))
        out = browser.page_text({**PAGE, "tab": 4, "tabs": TABS, "wall": True})
        self.assertTrue(out.startswith("Offene Tabs: 1 „Startseite“, 4 „example.org/login“ (dieser), 5 „leer“\nSeite: "))
        self.assertIn("Stimme nicht zu", out)
        self.assertEqual(browser.tab_name({"title": "x" * 90}), "x" * 59 + "…")


FAKE_HOST = r'''
import json, sys, time
print(json.dumps({"event": "tab", "tab": 1, "hwnd": 42}), flush=True)
print(json.dumps({"event": "ready"}), flush=True)
for line in sys.stdin:
    cmd = json.loads(line)
    op = cmd.get("op")
    if op == "quit":
        break
    if op == "slow" or "id" not in cmd:
        told = cmd
        continue
    if op == "die":
        sys.exit(1)
    if op == "fail":
        print(json.dumps({"id": cmd["id"], "ok": False, "error": "kaputt"}), flush=True)
    else:
        print(json.dumps({"id": cmd["id"], "ok": True, "data": {"op": op, "args": told if op == "told" else cmd}}),
              flush=True)
'''


class HostProtocol(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        (self.dir / "host.py").write_text(FAKE_HOST, encoding="utf-8")
        self.events = []
        self.host = browser.Host(on_event=self.events.append)
        self.addCleanup(self.host.stop)
        with mock.patch.object(browser, "STORAGE", self.dir / "store"):
            self.host.start(themes.THEMES["dark"], argv=[sys.executable, str(self.dir / "host.py")])
        self.start = (self.dir / "store/start.html").read_text(encoding="utf-8")

    def test_request_answer_events(self):
        data = self.host.request("read", start=3)
        self.assertEqual(data["op"], "read")
        self.assertEqual(data["args"]["start"], 3)
        self.assertEqual([e["event"] for e in self.events[:2]], ["tab", "ready"])
        self.assertIn(themes.THEMES["dark"]["accent"], self.start)

    def test_tell_does_not_wait(self):
        self.host.tell("show", tab=7)
        self.assertEqual(self.host.request("told")["args"], {"op": "show", "tab": 7})
        self.host.stop()
        self.host.tell("show", tab=7)  # Browser zu: nichts zu tun

    def test_stop_ends_the_waiting(self):
        stop = threading.Event()
        threading.Timer(0.2, stop.set).start()
        begin = time.monotonic()
        with self.assertRaisesRegex(ToolError, "Abgebrochen"):
            self.host.request("slow", timeout=20, stop=stop)
        self.assertLess(time.monotonic() - begin, 5)

    def test_error_and_timeout(self):
        with self.assertRaisesRegex(ToolError, "kaputt"):
            self.host.request("fail")
        with self.assertRaisesRegex(ToolError, "antwortet nicht"):
            self.host.request("slow", timeout=0.3)
        self.assertEqual(self.host.request("read")["op"], "read")  # danach geht es normal weiter

    def test_exit_releases_waiters(self):
        t = time.monotonic()
        with self.assertRaisesRegex(ToolError, "geschlossen"):
            self.host.request("die", timeout=20)
        self.assertLess(time.monotonic() - t, 10)
        deadline = time.monotonic() + 5
        while self.host.running() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertFalse(self.host.running())
        with self.assertRaises(ToolError):
            self.host.request("read")


class HostTabs(unittest.TestCase):
    def test_links_without_a_tab(self):
        """Unter Linux nennt pywebview bei einem Link den Tab nicht, in dem er steht."""
        with mock.patch.dict(sys.modules, webview=ModuleType("webview")):
            import browser_host
        tabs = browser_host.Tabs({})
        first, second = browser_host.Tab(tabs), browser_host.Tab(tabs)
        tabs.all = {1: first, 2: second}
        with mock.patch.object(tabs, "from_page") as opened:
            def opener():
                tabs.from_link("https://example.org/", 2, True)  # so ruft pywebview webbrowser.open auf
                return opened.call_args.args[1]

            self.assertIs(opener(), first)  # der sichtbare
            second.acted = time.monotonic()
            self.assertIs(opener(), second)  # hier hat das Modell gerade geklickt
            second.acted = -browser_host.AFTER_CLICK
            del tabs.all[1]
            self.assertIs(opener(), second)  # der sichtbare ist gerade zu
        for tab in (first, second):
            tab.end()


class OverTor(unittest.TestCase):
    """Der Browser-Prozess bekommt den Weg über tor.Proxy und ein Profil für genau eine Sitzung."""

    PROXY = SimpleNamespace(port=1234, check="http://geheim.invalid/")

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        patch = mock.patch.object(browser, "STORAGE", self.dir / "store")
        patch.start()
        self.addCleanup(patch.stop)

    def options(self, proxy) -> dict:
        host = browser.Host(proxy=proxy)
        proc = mock.Mock(stdout=mock.MagicMock())
        with mock.patch.object(browser.plattform, "popen", return_value=proc) as popen:
            host.start(themes.THEMES["dark"])
        return json.loads(popen.call_args.args[0][-1])

    def test_own_profile(self):
        direct = self.options(None)
        self.assertEqual(direct["storage"], str(self.dir / "store"))
        self.assertNotIn("proxy", direct)
        first = self.options(self.PROXY)
        self.assertEqual((first["proxy"], first["check"]), (1234, "http://geheim.invalid/"))
        self.assertEqual(Path(first["storage"]).parent, self.dir / "store")
        self.assertTrue(Path(first["storage"]).is_dir())
        second = self.options(self.PROXY)
        self.assertNotEqual(first["storage"], second["storage"])
        self.assertFalse(Path(first["storage"]).exists())  # nichts bleibt für die nächste Sitzung
        self.options(None)
        self.assertFalse(Path(second["storage"]).exists())

    def test_start_page(self):
        page = browser.start_page(themes.THEMES["dark"], self.PROXY)
        for part in ("duckduckgo.com/?q=", "http://geheim.invalid/tor", "über Tor", "kann hier Seiten öffnen"):
            self.assertIn(part, page)
        self.assertNotIn("google", page.replace("Googel", ""))
        self.assertIn("www.google.com/search?q=", browser.start_page(themes.THEMES["dark"]))

    def test_closes_itself_rather_than_going_direct(self):
        (self.dir / "host.py").write_text("import json, time\nprint(json.dumps({'event': 'direct'}), flush=True)\n"
                                          "time.sleep(0.3)\n", encoding="utf-8")
        host = browser.Host(proxy=self.PROXY)
        self.addCleanup(host.stop)
        host.start(themes.THEMES["dark"], argv=[sys.executable, str(self.dir / "host.py")])
        with self.assertRaisesRegex(ToolError, "nicht über Tor leiten"):
            host.request("read")


class FakeHost:
    """Browser mit mehreren Tabs: merkt sich die Befehle, read zeigt immer PAGE."""

    def __init__(self, panel, answers):
        self.panel, self.answers, self.calls, self.stop = panel, answers, [], None

    def running(self):
        return True

    def request(self, op, stop=None, **args):
        self.calls.append((op, args))
        self.stop = stop
        tab = args.get("tab") or self.panel.shown
        if op == "new":
            self.panel.tabs.append(browserpanel.Tab(self.panel.tabs[-1].number + 1, None))
            return {"tab": self.panel.tabs[-1].number}
        if op == "close":
            self.panel.tabs = [t for t in self.panel.tabs if t.number != tab]
        tabs = [{"tab": t.number, "title": t.title, "url": t.url} for t in self.panel.tabs]
        if op == "open":
            self.panel.tab(tab).url = args["url"]
        page = {**PAGE, "tab": tab, "tabs": tabs} if op == "read" else {"tab": tab, "tabs": tabs}
        return {**page, **self.answers.get(op, {})}


class FakePanel:
    """Wie BrowserPanel für BrowserTools: ui() führt sofort aus, ask() merkt sich die Bitte."""

    def __init__(self, answers):
        self.host = FakeHost(self, answers)
        self.tabs, self.shown = [browserpanel.Tab(1, None)], 1
        self.visible = True
        self.url_var = mock.Mock()
        self.asked = []
        self._result = ""
        self._answer = None
        self.app = mock.Mock()
        self.app.ui.side_effect = lambda fn, *a: fn(*a)

    def show(self):
        self.visible = True

    def tab(self, number):
        return next((t for t in self.tabs if t.number == number), None)

    def show_tab(self, number):
        self.shown = number

    def ask(self, message, answer):
        self.asked.append(message)
        self._answer = answer

    def _finish(self, done):
        self._result = "done" if done else "cancel"
        answer, self._answer = self._answer, None
        if answer:
            answer.set()


@mock.patch.object(browser, "available", return_value=True)
class Tools(unittest.TestCase):
    def tools(self, **answers):
        panel = FakePanel(answers)
        return browserpanel.BrowserTools(panel), panel

    def test_open_reads_the_page(self, _available):
        tools, panel = self.tools(open={"loaded": True})
        out = tools.open("example.org/login")
        self.assertEqual(panel.host.calls[0], ("open", {"url": "https://example.org/login", "tab": None, "timeout": 60}))
        self.assertIn("[5] Knopf: Anmelden", out)
        self.assertEqual(tools.describe(5), "[5] Knopf: Anmelden\nAnmelden\nhttps://example.org/login")
        self.assertIn("lädt noch", self.tools(open={"loaded": False})[0].open("example.org"))

    def test_password_and_missing_elements(self, _available):
        tools, _panel = self.tools(type={"result": "password"}, click={"result": "missing"})
        with self.assertRaisesRegex(ToolError, "Passwörter gibt der Nutzer selbst ein"):
            tools.type(3, "geheim")
        with self.assertRaisesRegex(ToolError, "gibt es nicht"):
            tools.click(9)

    def test_tabs(self, _available):
        tools, panel = self.tools(open={"loaded": True}, click={"result": "ok"})
        ops = lambda: [(op, args.get("tab")) for op, args in panel.host.calls]  # noqa: E731
        tools.open("example.org", new_tab=True)
        self.assertEqual(len(panel.tabs), 1)  # der leere erste Tab genügt
        panel.host.calls.clear()
        tools.open("example.com", new_tab=True)
        self.assertEqual((ops(), panel.shown), ([("tabs", None), ("new", None), ("open", 2), ("read", 2)], 2))
        self.assertEqual(tools.tabs("zeigen"), "Offene Tabs: 1 „example.org“, 2 „example.com“ (dieser)")
        panel.shown = 1  # der Nutzer schaut woanders hin: das Modell arbeitet in seinem Tab weiter
        panel.host.calls.clear()
        tools.click(1)
        self.assertEqual((ops(), panel.shown), ([("click", 2), ("read", 2)], 2))
        self.assertIn("(dieser), 2 „", tools.tabs("wechseln", "1"))
        self.assertEqual(panel.shown, 1)
        tools.read()
        self.assertEqual(panel.host.calls[-1], ("read", {"tab": 1}))
        self.assertEqual(tools.tabs("schliessen", 2), "Tab 2 geschlossen. Offene Tabs: 1 „example.org“")
        with self.assertRaisesRegex(ToolError, r"Tab 2 gibt es nicht \(mehr\)\. Offene Tabs: 1 "):
            tools.click(1, tab=2)
        with self.assertRaisesRegex(ToolError, "Nummer eines Tabs"):
            tools.read(tab="zwei")

    def test_back(self, _available):
        tools, panel = self.tools(back={"result": "ok"})
        panel.tabs.append(browserpanel.Tab(2, None))
        self.assertTrue(tools.back(2).startswith("Offene Tabs: 1 „"))
        self.assertEqual(panel.host.calls, [("back", {"tab": 2}), ("read", {"tab": 2})])
        self.assertEqual((panel.shown, tools.tab), (2, 2))  # der Nutzer sieht mit
        tools, _panel = self.tools(back={"result": "none"})
        self.assertTrue(tools.back().startswith("Davor war hier keine andere Seite.\n\nSeite: "))

    def test_links_into_new_tabs(self, _available):
        tools, panel = self.tools(click={"result": "ok", "opened": [7]})
        panel.tabs.append(browserpanel.Tab(7, None, 1))
        self.assertTrue(tools.click(1).startswith("Geklickt, neuer Tab 7 geöffnet.\n\nOffene Tabs: 1 „"))
        self.assertEqual((panel.shown, tools.tab), (7, 7))
        self.assertIn(("settle", {"tab": 7}), panel.host.calls)

    def test_each_answer_starts_where_the_user_looks(self, _available):
        tools, panel = self.tools()
        panel.tabs.append(browserpanel.Tab(2, None))
        stop = threading.Event()
        tools.begin(stop)
        tools.read(tab=2)
        self.assertIs(panel.host.stop, stop)  # „Stopp“ bricht auch das Warten auf den Browser ab
        panel.shown = 1
        tools.read()
        self.assertEqual(panel.shown, 2)
        panel.shown = 1
        tools.begin(None)
        tools.read()
        self.assertEqual((panel.shown, tools.tab), (1, 1))

    def test_ask_user_done_cancel_and_stop(self, _available):
        tools, panel = self.tools()
        threading.Timer(0.2, panel._finish, (True,)).start()
        self.assertTrue(tools.ask_user("Bitte anmelden").startswith("Der Nutzer ist fertig."))
        self.assertEqual(panel.asked, ["Bitte anmelden"])
        threading.Timer(0.2, panel._finish, (False,)).start()
        self.assertEqual(tools.ask_user("Captcha"), "Der Nutzer hat abgebrochen.")
        stop = threading.Event()
        threading.Timer(0.2, stop.set).start()
        self.assertIn("gestoppt", tools.ask_user("Warte", stop))
        self.assertIsNone(panel._answer)

    def test_over_tor_says_when_tor_is_missing(self, _available):
        tools, panel = self.tools(open={"loaded": True})
        self.addCleanup(web.use_tor, False)
        web.use_tor(True)
        with mock.patch.object(browser, "CAN_TOR", True), mock.patch.object(web, "find_tor", return_value=None) as tor:
            with self.assertRaisesRegex(ToolError, "^Tor ist nicht erreichbar"):
                tools.open("example.org")
            self.assertEqual(panel.host.calls, [])
            tor.return_value = 9050
            self.assertIn("[5] Knopf: Anmelden", tools.open("example.org"))

    def test_not_installed(self, available):
        available.return_value = False
        tools, _panel = self.tools()
        with self.assertRaisesRegex(ToolError, "nicht eingerichtet"):
            tools.open("example.org")


class AgentTools(unittest.TestCase):
    def test_only_with_web_access(self):
        tools = mock.Mock()
        tools.is_open.return_value = False
        names = lambda a: {t["function"]["name"] for t in a.tools}  # noqa: E731
        with_web = agent.Agent(lambda *a: "yes", web_access=True, browser=tools)
        self.assertLessEqual({"browser_oeffnen", "browser_zurueck", "browser_tabs", "browser_nutzer_fragen"},
                             names(with_web))
        self.assertIn(werkzeugtexte.BROWSER_TABS, with_web.system_prompt())
        self.assertIn("browser_nutzer_fragen", with_web.system_prompt())
        self.assertIn("googeln", with_web.system_prompt())  # Suchen und Seiten zeigen: im Browser
        self.assertIn("web_search", names(with_web))  # Browser zu: auch die Suche im Hintergrund
        tools.is_open.return_value = True  # offen: das Web nur über den Browser (der Nutzer sieht mit)
        browser_only = agent.Agent(lambda *a: "yes", web_access=True, browser=tools)
        self.assertFalse(names(browser_only) & {"web_search", "fetch_url"})
        self.assertIn("browser_oeffnen", names(browser_only))
        self.assertIn(werkzeugtexte.BROWSER_OPEN_PROMPT, browser_only.system_prompt())
        self.assertNotIn(werkzeugtexte.WEB_PROMPT, browser_only.system_prompt())
        tools.is_open.return_value = False  # Einstellung „über den Browser“: auch wenn er gerade zu ist
        setting = agent.Agent(lambda *a: "yes", web_access=True, browser=tools, browser_only=True)
        self.assertFalse(names(setting) & {"web_search", "fetch_url"})
        self.assertIn("web_search", names(agent.Agent(lambda *a: "yes", web_access=True, browser_only=True)))
        self.assertFalse(names(agent.Agent(lambda *a: "yes", web_access=False, browser=tools)) & {"browser_oeffnen"})
        self.assertFalse(names(agent.Agent(lambda *a: "yes", web_access=True)) & {"browser_oeffnen"})

    def test_over_tor(self):
        """Dieselben Werkzeuge, gesucht wird aber mit DuckDuckGo."""
        self.addCleanup(web.use_tor, False)
        tools = mock.Mock()
        google, duck = "https://www.google.com/", "https://duckduckgo.com/"
        for tor, here, there in ((False, google, duck), (True, duck, google)):
            web.use_tor(tor)
            for only in (False, True):
                a = agent.Agent(lambda *a: "yes", web_access=True, browser=tools, browser_only=only)
                self.assertEqual(werkzeugtexte.BROWSER_OVER_TOR_PROMPT in a.system_prompt(), tor)
                for text in (a.system_prompt(), json.dumps(a.tools)):
                    self.assertIn(here, text)
                    self.assertNotIn(there, text)

    def test_mac_over_tor(self):
        """Unter macOS ginge der Browser direkt ins Netz: Das Modell bekommt ihn nicht, weiß aber, woran es liegt."""
        a = agent.Agent(lambda *a: "yes", web_access=True, browser_tor=True)
        self.assertFalse([t for t in a.tools if t["function"]["name"].startswith("browser_")])
        self.assertIn(werkzeugtexte.BROWSER_NO_TOR_PROMPT, a.system_prompt())
        self.assertNotIn(werkzeugtexte.BROWSER_NO_TOR_PROMPT,
                         agent.Agent(lambda *a: "yes", web_access=True).system_prompt())
        self.addCleanup(web.use_tor, False)
        for tor, hint in ((True, "benutzt diesen Browser gerade nicht"), (False, "kann hier Seiten öffnen")):
            web.use_tor(tor)
            self.assertIn(hint, browser.start_page(themes.THEMES["dark"]))
            a = agent.Agent(lambda *a: "yes", web_access=True, commands=True)
            self.assertEqual(werkzeugtexte.TOR_PROMPT in a.system_prompt(), tor)  # Befehle gingen an Tor vorbei

    def test_click_and_type_ask_first(self):
        tools = mock.Mock()
        tools.is_open.return_value = False
        tools.describe.return_value = "[5] Knopf: Kaufen"
        asked = []
        a = agent.Agent(lambda title, text: asked.append((title, text)) or "no", web_access=True, browser=tools)
        self.assertEqual(a.execute("browser_klicken", json.dumps({"nr": 5})), "Vom Nutzer abgelehnt.")
        self.assertEqual(a.execute("browser_eingeben", json.dumps({"nr": 2, "text": "x"})), "Vom Nutzer abgelehnt.")
        tools.click.assert_not_called()
        tools.type.assert_not_called()
        self.assertEqual(asked[0], ("Im Browser klicken?", "[5] Knopf: Kaufen"))
        tools.read.return_value = "Seite"
        self.assertEqual(a.execute("browser_lesen", "{}"), "Seite")  # lesen fragt nicht
        a.execute("browser_oeffnen", json.dumps({"url": "example.org", "neuer_tab": True}))
        tools.open.assert_called_once_with("example.org", True)
        tools.back.return_value = "Liste"
        self.assertEqual(a.execute("browser_zurueck", "{}"), "Liste")
        tools.tabs.return_value = "Offene Tabs: 1 „Seite“"
        self.assertEqual(a.execute("browser_tabs", json.dumps({"aktion": "zeigen"})), "Offene Tabs: 1 „Seite“")
        self.assertEqual(len(asked), 2)
        tools.ask_user.side_effect = ToolError("weg")
        self.assertEqual(a.execute("browser_nutzer_fragen", json.dumps({"nachricht": "x"})), "Fehler: weg")


@unittest.skipUnless(os.environ.get("DISPLAY") or sys.platform == "win32", "braucht einen Bildschirm")
class Panel(unittest.TestCase):
    """Die Tab-Leiste in einem echten Tk-Fenster; statt des Browsers nur seine Ereignisse."""

    @classmethod
    def tearDownClass(cls):
        gc.collect()  # Tk-Reste hier: In einem anderen Thread wartet jede Schrift eine Sekunde auf Tk

    def setUp(self):
        self.root = tk.Tk()
        self.addCleanup(self.root.destroy)
        self.root.geometry("1200x700+5000+40")  # neben dem Bildschirm
        self.patch(mock.patch.dict(icons._images, clear=True), mock.patch.dict(icons._colors),  # gehören zum Fenster
                   mock.patch.object(icons, "_root", None), mock.patch.object(icons, "_scale", 1.0))
        theme = themes.ThemeManager(self.root)
        theme.apply("dark")
        app = SimpleNamespace(root=self.root, theme=theme, ui_scale=theme.scale, ui=lambda fn, *a: fn(*a),
                              cfg={"web_decline_cookies": True}, notify_done=mock.Mock(), background=mock.Mock())
        before = ttk.Frame(self.root)
        before.pack(side=tk.RIGHT, fill=tk.BOTH, expand=True)
        self.embed, _fit, self.show = self.patch(*(mock.patch.object(browser, name) for name in ("embed", "fit", "show")))
        self.patch(mock.patch.object(browser, "available", lambda: True), mock.patch.object(browser, "EMBED", True))
        self.panel = browserpanel.BrowserPanel(app, before)
        self.host = self.panel.host = mock.Mock(problem="")
        self.host.running.return_value = True
        self.root.update()  # beim ersten Aufbau gibt Tk dem Fenster den Fokus
        self.panel.show()
        self.root.update()

    def patch(self, *patches):
        for patch in patches:
            self.addCleanup(patch.stop)
        return [patch.start() for patch in patches]

    def event(self, **msg):
        self.panel._on_event(msg)
        self.root.update()

    def tab(self, number, title="", front=True, opener=None):
        self.event(event="tab", tab=number, hwnd=number * 100, opener=opener, front=front)
        if title:
            self.event(event="loaded", tab=number, url=f"https://{title.lower()}.de/", title=title)

    def names(self):
        """Beschriftungen in der Leiste, wie sie zu sehen sind."""
        strip = self.panel.strip
        return [strip.itemcget(i, "text") for i in strip.find_all() if strip.type(i) == "text"]

    def click(self, number, share=0.3, button=1):
        strip = self.panel.strip
        x, width = next((x, width) for n, x, width in strip._cells if n == number)
        for event in ("<Motion>", f"<Button-{button}>", f"<ButtonRelease-{button}>"):
            strip.event_generate(event, x=round(x + width * share), y=12)
        self.root.update()

    def told(self):
        out = [(c.args[0], c.kwargs) for c in self.host.tell.call_args_list]
        self.host.tell.reset_mock()
        return out

    def test_switch_and_close(self):
        panel = self.panel
        self.assertFalse(panel.strip.winfo_manager())  # noch kein Tab, keine Leiste
        self.tab(1, "Eins")
        self.assertTrue(panel.strip.winfo_ismapped())
        self.assertLess(panel.strip.winfo_rooty(), panel.head.winfo_rooty())
        self.embed.assert_called_with(100, panel.view.winfo_id())
        self.tab(2, "Zwei")
        self.assertEqual((panel.shown, panel.url_var.get(), self.names()), (2, "https://zwei.de/", ["Eins", "Zwei"]))
        self.assertEqual(self.show.call_args_list[-2:], [mock.call(200), mock.call(100, False)])
        self.told()
        self.click(1)
        self.assertEqual((panel.shown, panel.url_var.get()), (1, "https://eins.de/"))
        self.assertEqual(self.told(), [("show", {"tab": 1})])
        self.click(1)  # schon zu sehen
        self.click(2, share=.95)  # ✕
        self.click(1, button=2)
        self.assertEqual(self.told(), [("close", {"tab": 2}), ("close", {"tab": 1})])
        self.event(event="closed", tab=1)
        self.assertEqual((panel.shown, self.names()), (2, ["Zwei"]))
        self.click("new")
        self.assertIn(("new", {}), self.told())
        self.event(event="exit")
        self.assertEqual((panel.tabs, panel.shown, panel.url_var.get()), ([], None, ""))
        self.assertFalse(panel.strip.winfo_manager())
        self.assertIn(tr('Der Browser ist zu. Gib oben eine Adresse ein, um ihn wieder zu öffnen.'), panel.note_var.get())

    def test_order_and_return_to_the_opener(self):
        for number, title in ((1, "Eins"), (2, "Zwei")):
            self.tab(number, title)
        self.tab(3, "Drei", opener=1)
        self.tab(4, "Vier", opener=1, front=False)
        self.assertEqual(self.names(), ["Eins", "Drei", "Vier", "Zwei"])  # neben der Seite, die sie geöffnet hat
        self.assertEqual(self.panel.shown, 3)
        self.event(event="closed", tab=3)
        self.assertEqual(self.panel.shown, 1)
        self.event(event="closed", tab=1)
        self.assertEqual(self.panel.shown, 4)  # sonst zum Nachbarn

    def test_keys_and_limit(self):
        for number in range(1, browser.MAX_TABS):
            self.tab(number)
        self.assertEqual(self.panel.strip._cells[-1][0], "new")
        self.tab(browser.MAX_TABS)
        self.assertEqual(len(self.panel.strip._cells), browser.MAX_TABS)  # voll: kein + mehr
        right = self.panel.strip._cells[-1]
        self.assertLessEqual(right[1] + right[2], self.panel.strip.winfo_width())
        self.told()
        self.panel.new_tab()
        self.assertEqual(self.told(), [])
        for step, shown in ((-1, 11), (-99, 1), (-1, 1), (1, 2), (99, 12)):
            self.panel.strip.step(step)
            self.assertEqual(self.panel.shown, shown)

    def test_switching_to_tor_starts_over(self):
        self.addCleanup(web.use_tor, False)
        direct, started = self.host, []
        start = lambda host, *_: started.append(host)  # noqa: E731
        self.tab(1, "Eins")
        with mock.patch.object(browser, "CAN_TOR", True), mock.patch.object(browser.Host, "write_start_page"), \
                mock.patch.object(browser.Host, "start", autospec=True, side_effect=start):
            web.use_tor(True)
            self.panel.reroute()
            self.addCleanup(self.panel.proxy.close)
            self.assertEqual((self.panel.tabs, started), ([], [self.panel.host]))
            self.assertFalse(self.panel.strip.winfo_manager())
            self.assertIs(self.panel.host.proxy, self.panel.proxy)
            direct.stop.assert_called_once()
            self.panel.host.on_event({"event": "tab", "tab": 1, "hwnd": 7, "front": True})
            self.assertEqual(len(self.panel.tabs), 1)
            tor, self.panel.visible = self.panel.host, False  # zugeklappt: erst beim nächsten Öffnen starten
            tor.proc = mock.Mock(poll=lambda: None)
            web.use_tor(False)
            with mock.patch.object(tor, "stop"):
                self.panel.reroute()
            self.assertIsNone(self.panel.host.proxy)
            self.assertEqual(started, [tor])
            tor.on_event({"event": "tab", "tab": 2, "hwnd": 8, "front": True})  # Nachzügler des alten Browsers
            self.assertEqual(self.panel.tabs, [])

    @unittest.skipUnless(sys.platform == "win32", "nur unter Windows liegt er im Fenster von Monhip")
    def test_closing_does_not_wait_for_each_other(self):
        """Die Fenster des Browsers schließen erst, wenn das von Monhip ihnen antwortet."""
        window, answered = self.panel.view.winfo_id(), []

        def stop():  # wie der Browser: fragt aus einem anderen Thread und wartet auf die Antwort
            other = threading.Thread(target=lambda: answered.append(
                ctypes.windll.user32.SendMessageTimeoutW(window, 0, 0, 0, 0, 2000, None)))
            other.start()
            other.join()

        self.host.stop.side_effect = stop
        self.panel.shutdown()
        self.assertEqual(answered, [1])

    def test_opening_outside_warns_over_tor(self):
        self.addCleanup(web.use_tor, False)
        self.panel.url_var.set("https://example.org/")
        with mock.patch.object(browser, "CAN_TOR", True), \
                mock.patch.object(browserpanel.webbrowser, "open") as outside, \
                mock.patch.object(browserpanel.dialogs, "askyesno", return_value=False) as ask:
            self.panel._external()
            ask.assert_not_called()
            outside.assert_called_once_with("https://example.org/")
            web.use_tor(True)
            self.panel._external()
            outside.assert_called_once()
            ask.return_value = True
            self.panel._external()
            self.assertEqual(outside.call_count, 2)

    def test_typed_address_stays(self):
        self.tab(1, "Eins")
        self.tab(2)
        typing = SimpleNamespace(tk=SimpleNamespace(call=lambda *_: str(self.panel.url_entry)))
        with mock.patch.object(self.panel.app, "root", typing):  # der Cursor steht im Adressfeld
            self.panel.url_var.set("example.o")
            self.event(event="loaded", tab=2, url="about:blank", title="")
            self.assertEqual(self.panel.url_var.get(), "example.o")
            self.panel.show_tab(1)
            self.assertEqual(self.panel.url_var.get(), "https://eins.de/")
            self.event(event="loaded", tab=1, url="https://eins.de/zwei", title="Eins")  # nichts getippt
            self.assertEqual(self.panel.url_var.get(), "https://eins.de/zwei")
        self.event(event="title", tab=1, url="https://eins.de/neu", title="Neu")
        self.assertEqual((self.panel.url_var.get(), self.names()[0]), ("https://eins.de/neu", "Neu"))


class Install(unittest.TestCase):
    def test_command(self):
        with mock.patch.object(browser.os, "access", return_value=False), \
                mock.patch.object(browser.sys, "prefix", browser.sys.base_prefix):
            cmd = browser.install_command()
        self.assertEqual(cmd[1:4], ["-m", "pip", "install"])
        self.assertIn("--user", cmd)
        self.assertEqual(cmd[-1], "pywebview")
        with mock.patch.object(browser.os, "access", return_value=True):
            self.assertNotIn("--user", browser.install_command())

    def test_linux_points_to_packages(self):
        with mock.patch.object(browser.plattform, "WINDOWS", False), \
                self.assertRaisesRegex(ToolError, "apt install python3-webview"):
            browser.install()


if __name__ == "__main__":
    unittest.main()
