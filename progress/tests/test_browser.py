"""Browser in der Seitenleiste (app/browser.py, app/browserpanel.py, Werkzeuge in app/agent.py) ohne Firefox, pywebview und
Netz: Adressen, Aufbereitung einer Seite fürs Modell, das Protokoll mit einem Ersatz-Browser-Prozess, Tabs, das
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
import browser_bedienung
import browserpanel
import cookiehinweise
import icons
import images
import plattform
import steuerung
import themes
import tor
import web
import webansicht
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
        for name in ("0.0.0.0:8080/a", "http://0.0.0.0:8080/a"):  # so nennen manche Server ihre Adresse
            self.assertEqual(browser.normalize_url(name), "http://127.0.0.1:8080/a")

    def test_only_http(self):
        for bad in ("", "javascript:alert(1)", "file:///C:/Windows/win.ini", "data:text/html,<b>x</b>"):
            with self.subTest(url=bad), self.assertRaises(ToolError):
                browser.normalize_url(bad)

    def test_over_tor_only_the_internet_and_this_computer(self):
        self.addCleanup(web.use_tor, False)
        web.use_tor(True)
        with mock.patch.object(browser, "CAN_TOR", True):
            self.assertEqual(browser.normalize_url("example.org"), "https://example.org")
            for own in ("http://localhost:8000", "http://127.0.0.1", "http://[::1]/"):
                self.assertEqual(browser.normalize_url(own), own)
            for local in ("192.168.178.1", "http://drucker.local/", "http://[fe80::1]/"):
                with self.subTest(url=local), self.assertRaisesRegex(ToolError, "im Internet und auf diesem PC"):
                    browser.normalize_url(local)

    def test_pages_on_this_computer(self):
        for url, site in (("http://localhost:5173/a?b#c", "localhost:5173"), ("https://app.localhost/", "app.localhost"),
                          ("http://[::1]:80/", "[::1]:80"), ("http://localhost.example.org/", ""),
                          ("https://example.org/?u=http://localhost/", ""), ("about:blank", ""), (None, "")):
            with self.subTest(url=url):
                self.assertEqual(browser.own_site(url), site)


class Elsewhere(unittest.TestCase):
    """browser.opens_elsewhere: Befehle, die eine Seite in einem anderen Browser öffnen."""

    def test_found(self):
        for command in (
                'start "" firefox --new-window http://127.0.0.1:8080/', 'cmd.exe /c start "" firefox http://127.0.0.1:8080/',
                'Start-Process firefox -ArgumentList "--new-window","http://localhost:8080"',
                'Start-Process -FilePath "msedge" -ArgumentList "http://localhost:3000"', 'start http://localhost:5173/?a=1&b=2',
                '& "C:\\Program Files\\Mozilla Firefox\\firefox.exe" -P test http://localhost:8080', 'xdg-open index.html',
                'explorer.exe http://localhost:1', 'nohup firefox http://localhost:8000 &', 'cd spiel; start index.html',
                'python -m webbrowser http://localhost', 'npm run build && start http://localhost:4173',
                'cmd /c "start firefox http://localhost:8080"', 'start microsoft-edge:https://example.org',
                'start "Spiel" firefox http://localhost:8080', 'start "C:\\Projekte\\Mein Spiel\\index.html"',
                'powershell -NoProfile -Command "Start-Process \'http://localhost:1\'"', 'gio open seite.html',
                'rundll32 url.dll,FileProtocolHandler http://localhost', 'DISPLAY=:0 firefox http://localhost',
                '$pf = @("C:\\Program Files\\Mozilla Firefox\\firefox.exe", "C:\\x\\firefox.exe"); $ff = $pf | Where-Object '
                '{ Test-Path $_ } | Select-Object -First 1; if ($ff) { Start-Process $ff -ArgumentList "a\\index.html" }',
                '$e = "C:\\Edge\\msedge.exe"\n$p = Resolve-Path "index.html"\n& $e $p'):
            with self.subTest(command=command):
                self.assertTrue(browser.opens_elsewhere(command))

    def test_left_alone(self):
        for command in (
                "npm start -- --host http://localhost:3000", "curl http://localhost:8080 | findstr chrome", "",
                "firefox --version", "taskkill /im firefox.exe /f", "npx playwright test --project=firefox", "start .",
                "start notepad readme.html", "py -m http.server 8080 --bind 127.0.0.1", "git clone https://github.com/a/b",
                "msedge --headless --screenshot=a.png http://localhost:3000", "Invoke-WebRequest http://localhost:8080",
                "Get-Content index.html", "start bericht.pdf", "docker start web", "copy index.html dist",
                "explorer C:\\Projekte", "ping www.example.org", "Start-Process notepad index.html",
                "Start-Process node server.js", 'Write-Host "öffne http://localhost:8080 in firefox"',
                '$n = "node"; Start-Process $n -ArgumentList "server.js index.html"',
                '$c = "C:\\x\\chrome.exe"; & $c --headless --screenshot=a.png http://localhost:3000'):
            with self.subTest(command=command):
                self.assertFalse(browser.opens_elsewhere(command))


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

    def test_picture(self):
        page = {"title": "Laden", "url": "https://example.org/", "width": 900, "height": 700, "top": 0, "total": 700}
        out = browser.picture_text(page, full=False)
        self.assertIn("„Laden“ (https://example.org/)", out)
        self.assertNotIn("Pixel", out)
        self.assertIn("von 0 bis 1000", out)
        page |= {"top": 300, "total": 5000}
        self.assertIn("die Pixel 300 bis 1000 von 5000", browser.picture_text(page, full=False))
        self.assertIn("5000 Pixel hoch. Zum Klicken erst", browser.picture_text({**page, "shown": 5000}, full=True))
        self.assertIn("gezeigt sind die ersten 1700.", browser.picture_text({**page, "shown": 1700}, full=True))

    def test_messages_and_errors(self):
        self.assertEqual(browser.news_text([], []), "")
        self.assertEqual(browser.news_text(["Gewonnen!"], ["x is not defined", "y"]),
                         "\n\nMeldungsfenster der Seite:\n- Gewonnen!"
                         "\n\nJavaScript-Fehler der Seite:\n- x is not defined\n- y")
        self.assertTrue(browser.news_text([], [], ["https://example.org/a.zip"]).endswith(":\n- https://example.org/a.zip"))


FAKE_HOST = r'''
import json, sys, time
print(json.dumps({"event": "tab", "tab": 1}), flush=True)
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


def load_host():
    """browser_host.py läuft sonst in einem eigenen Prozess."""
    import browser_host
    return browser_host


def load_webkit():
    """Der Teil für Linux, ohne pywebview"""
    with mock.patch.dict(sys.modules, webview=ModuleType("webview")):
        import browser_webkit
    return browser_webkit


class HostTabs(unittest.TestCase):
    def test_scripts_are_plain_ascii(self):
        """Unter Linux schneidet pywebview ein Skript mit Umlauten hinten ab."""
        scripts = {name: text for name, text in vars(load_host()).items() if name.endswith("_JS")}
        self.assertLessEqual({"READ_JS", "TYPE_JS", "AT_JS", "SIZE_JS", "NEW_ERRORS_JS"}, set(scripts))
        for name, text in {**scripts, "STATE_JS": cookiehinweise.STATE_JS}.items():
            with self.subTest(script=name):
                self.assertTrue(text.isascii())

    def tabs(self, number: int = 1):
        """browser_host samt Tabs, hinter denen kein Browser steht"""
        host = load_host()
        tabs = host.Tabs({})
        tabs.engine = mock.Mock()
        made = [tabs.add(mock.Mock()) for _ in range(number)]
        for tab in made:
            self.addCleanup(tab.end)
        return host, tabs, *made

    def test_message_boxes(self):
        """Hat das Modell sie ausgelöst, schließen sie sich und stehen in seiner nächsten Antwort."""
        _host, _tabs, tab = self.tabs()

        def ask(kind, address, working=True, text="Wirklich?"):
            tab.working, tab.address, tab.messages = working, address, []
            return tab.dialog(kind, text), tab.messages

        own, other = "http://localhost:8080/", "https://example.org/"
        self.assertEqual(ask("alert", other, text="Moin\n\nKim"), (True, ["Moin Kim"]))
        self.assertEqual(ask("confirm", own), (True, ["Wirklich? – mit OK beantwortet"]))
        agree, (message,) = ask("confirm", other)
        self.assertFalse(agree)
        self.assertIn("zustimmen kann nur der Nutzer", message)
        self.assertEqual(ask("beforeunload", other), (True, []))
        self.assertEqual(ask("login", own), (None, []))  # Name und Passwort gibt immer der Nutzer ein
        self.assertEqual(ask("confirm", own, working=False), (None, []))  # der Nutzer antwortet selbst
        self.assertEqual(ask("alert", own, working=False), (None, ["Wirklich?"]))
        self.assertEqual(ask("alert", other, working=False), (None, []))  # wo er selbst surft, geht es niemanden an
        tab.worked = time.monotonic()  # gerade noch hat das Modell dort geklickt
        self.assertEqual(ask("alert", other, working=False)[0], True)

    def test_an_open_question_goes_to_the_user(self):
        _host, _tabs, tab = self.tabs()
        tab.working = True
        with mock.patch.object(browser_bedienung, "hand") as hand:
            answer = hand.return_value.answer
            tab.address = "https://example.org/"
            tab.asks("login", "Name und Passwort", "")
            self.assertEqual(tab.asking, ("login", "Name und Passwort", ""))
            with self.assertRaisesRegex(ToolError, "gibt der Nutzer selbst ein"):
                tab.close_dialog(leaving=False)
            tab.asking = "confirm", "Kaufen?", ""
            with self.assertRaisesRegex(ToolError, "„Kaufen\\?“"):
                tab.close_dialog(leaving=False)
            answer.assert_not_called()
            tab.close_dialog(leaving=True)  # das Modell öffnet eine andere Seite
            answer.assert_called_once_with(False, "")
            tab.address, tab.asking = "http://localhost/", ("prompt", "Name?", "Kim")
            tab.close_dialog(leaving=False)
            answer.assert_called_with(True, "Kim")
            tab.asks("alert", "Fertig", "")  # schließt sich gleich
            self.assertEqual(answer.call_count, 3)
        self.assertIsNone(tab.asking)

    def test_a_question_ends_the_waiting(self):
        """Eine Seite, die Name und Passwort will, lädt erst danach fertig. Auch eine Datei ist keine neue Seite."""
        _host, tabs, tab = self.tabs()
        for event in (lambda: tab.asks("login", "Name?", ""), lambda: tabs.wanted(tab, "https://example.org/a.zip")):
            tab.working, begin = True, time.monotonic()
            threading.Timer(0.1, event).start()
            tab.wait(tab.loads, 10)
            self.assertLess(time.monotonic() - begin, 5)

    def test_files_for_the_user_and_for_the_model(self):
        """Was der Nutzer anklickt, wird gespeichert. Das Modell erfährt nur die Adresse."""
        host, tabs, page = self.tabs()
        popup = tabs.add(mock.Mock(), page)  # ein Link mit target=_blank auf eine Datei
        self.addCleanup(popup.end)
        page.url, url = "https://example.org/", "https://example.org/a.zip"
        with mock.patch.object(tabs, "close") as close, mock.patch.object(
                host.threading, "Timer", lambda _seconds, do, args: SimpleNamespace(start=lambda: do(*args))):
            self.assertTrue(tabs.wanted(page, url))
            page.worked = time.monotonic()  # gerade noch hat das Modell hier geklickt
            self.assertFalse(tabs.wanted(page, url))
            close.assert_not_called()
            self.assertFalse(tabs.wanted(popup, url + "2"))
            self.assertEqual((page.files, popup.files), ([url, url + "2"], []))
            page.worked = -host.AFTER_CLICK
            self.assertTrue(tabs.wanted(popup, url))
            self.assertEqual(close.call_args_list, [mock.call(popup)] * 2)
            popup.url = "https://example.org/zwei"  # zeigt inzwischen eine Seite
            self.assertTrue(tabs.wanted(popup, url))
            self.assertEqual(close.call_count, 2)

    def test_progress_of_a_file(self):
        host = load_host()
        with mock.patch.object(host, "send") as send, mock.patch.object(host.time, "monotonic") as clock:
            clock.return_value = 100
            file = host.Tabs({}).save("a.zip", None)
            file.update("running", 5, 9)  # so schnell nicht noch einmal
            clock.return_value += 1
            file.update("running", 6, 9)
            file.update("done", 9, 9)
            file.update("failed")  # zu spät
            host.Tabs({}).save("b.zip", None).update("done", 4, 9)  # die Verbindung riss ab
        self.assertEqual([(c.kwargs["file"], c.kwargs["state"], c.kwargs["got"]) for c in send.call_args_list],
                         [(1, "running", 0), (1, "running", 6), (1, "done", 9), (1, "running", 0), (1, "failed", 4)])

    def test_a_free_name(self):
        webkit = load_webkit()
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("a.tar.gz", "a.tar (1).gz", "a.tar (2).gz"):
                path = webkit.free_path(Path(tmp), "a.tar.gz")
                self.assertEqual(path.name, name)
                path.touch()

    def test_links_without_a_tab(self):
        """Unter Linux nennt pywebview bei einem Link den Tab nicht, in dem er steht."""
        host, tabs, first, second = self.tabs(2)
        webkit = load_webkit()
        with mock.patch.object(webkit, "hook_gtk"), mock.patch.object(webkit.webbrowser, "open"):
            engine = webkit.WebKit(tabs)
        with mock.patch.object(engine, "from_page") as opened:
            def opener():
                engine.from_link("https://example.org/", 2, True)  # so ruft pywebview webbrowser.open auf
                return opened.call_args.args[1]

            self.assertIs(opener(), first)  # der sichtbare
            second.acted = time.monotonic()
            self.assertIs(opener(), second)  # hier hat das Modell gerade geklickt
            second.acted = -host.AFTER_CLICK
            del tabs.all[1]
            self.assertIs(opener(), second)  # der sichtbare ist gerade zu

    def test_new_windows_under_linux(self):
        """Ohne einen Klick des Nutzers oder des Modells ist es Werbung."""
        _host, tabs, tab = self.tabs()
        tabs.options["limit"] = 2
        webkit = load_webkit()
        with mock.patch.object(webkit, "hook_gtk"), mock.patch.object(webkit.webbrowser, "open"):
            engine = webkit.WebKit(tabs)
        opened, url = threading.Event(), "https://example.org/"
        with mock.patch.object(engine, "open", side_effect=lambda *_: opened.set()) as new:
            engine.from_page(url, tab, asked=False)
            self.assertFalse(opened.wait(0.2))
            tab.acted = time.monotonic()
            engine.from_page(url, tab, asked=False)
            self.assertTrue(opened.wait(2))
            new.assert_called_once_with(url, tab)


class Keys(unittest.TestCase):
    """browser_bedienung: Maus und Tasten, so wie Firefox sie bekommt"""

    def sent(self, method: str, *args) -> list[tuple[str, dict]]:
        win, events = mock.Mock(), []
        win.keys.side_effect = events.extend
        getattr(browser_bedienung.Firefox(win), method)(*args)
        return events

    def test_every_key_the_model_may_press(self):
        for name in steuerung.VK:
            if name not in ("win", "windows"):
                (_kind, keys), = steuerung.parse([{"taste": name}])
                self.assertIn(keys[0], browser_bedienung.KEYS, name)
        self.assertEqual(steuerung.parse([{"halten": "ArrowRight", "ms": 50}, {"taste": " "}]),
                         [("halten", ["right"], 50), ("taste", ["space"])])

    def test_combinations(self):
        down = self.sent("keys", ["ctrl", "a"], True)
        self.assertEqual([(kind, key["code"], key.get("ctrlKey")) for kind, key in down],
                         [("keydown", "ControlLeft", True), ("keydown", "KeyA", True)])
        up = self.sent("keys", ["ctrl", "a"], False)
        self.assertEqual([(kind, key["code"], key.get("ctrlKey")) for kind, key in up],
                         [("keyup", "KeyA", True), ("keyup", "ControlLeft", None)])
        self.assertEqual([(key["key"], key["printable"], key["location"]) for _kind, key in
                          self.sent("keys", ["shift", "a"], True) + self.sent("keys", ["left"], True)],
                         [("Shift", False, 1), ("A", True, 0), ("ArrowLeft", False, 0)])

    def test_text(self):
        events = self.sent("text", "Ä€b\n")
        self.assertEqual([(key["key"], key["printable"], key.get("shiftKey")) for kind, key in events if kind == "keydown"],
                         [("Ä", True, True), ("€", True, None), ("b", True, None), ("Enter", False, None)])
        self.assertEqual(len(self.sent("text", "x" * 250)), 500)

    def test_mouse(self):
        win = mock.Mock()
        hand = browser_bedienung.Firefox(win)
        hand.click(1, 2, "left", 2)
        steps = [step for call in win.mouse.call_args_list for step in call.args[2:]]
        self.assertEqual([step[0] for step in steps], ["mousemove", *["mousedown", "mouseup"] * 2])
        self.assertEqual([step[3] for step in steps], [0, 1, 1, 2, 2])
        hand.click(1, 2, "right", 1)
        self.assertEqual(win.mouse.call_args.args[2:], (("mouseup", 2, 0, 1), ("contextmenu", 2, 0, 1)))
        hand.scroll(1, 2, -3)
        win.mouse.assert_called_with(1, 2, ("wheel", -300))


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
        self.assertEqual(direct["storage"], str(self.dir / "store" / ("firefox" if plattform.WINDOWS else "")))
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

    def test_reaches_what_was_opened_here(self):
        proxy = tor.Proxy()
        self.addCleanup(proxy.close)
        host = browser.Host(proxy=proxy)
        for url in ("http://localhost:5173/a", "http://127.0.0.1/", "https://localhost/", "http://example.org:81/"):
            host.allow(url)
        self.assertEqual(proxy.own, {5173, 80, 443})
        browser.Host().allow("http://localhost:5173/")  # ohne Tor nichts zu tun


class FakeHost:
    """Browser mit mehreren Tabs: merkt sich die Befehle, read zeigt immer PAGE. Eine Antwort kann ein Fehler sein."""

    def __init__(self, panel, answers):
        self.panel, self.answers, self.calls, self.stop = panel, answers, [], None
        self.proxy, self.allowed, self.told = None, [], []

    def running(self):
        return True

    def allow(self, url):
        self.allowed.append(url)

    def tell(self, op, **args):
        self.told.append((op, args))

    def request(self, op, stop=None, **args):
        self.calls.append((op, args))
        self.stop = stop
        tab = args.get("tab") or self.panel.shown
        if op == "new":
            self.panel.tabs.append(browserpanel.Tab(self.panel.tabs[-1].number + 1))
            return {"tab": self.panel.tabs[-1].number}
        if op == "close":
            self.panel.tabs = [t for t in self.panel.tabs if t.number != tab]
        tabs = [{"tab": t.number, "title": t.title, "url": t.url} for t in self.panel.tabs]
        if op == "open":
            self.panel.tab(tab).url = args["url"]
        page = {**PAGE, "tab": tab, "tabs": tabs} if op == "read" else {"tab": tab, "tabs": tabs}
        if op == "input":
            page["site"] = "https://example.org"
        answer = self.answers.get(op, {})
        if isinstance(answer, list):  # eine je Aufruf
            answer = answer.pop(0) if answer else {}
        if isinstance(answer, Exception):
            raise answer
        return {**page, **answer}


class FakePanel:
    """Wie BrowserPanel für BrowserTools: ui() führt sofort aus, ask() merkt sich die Bitte."""

    def __init__(self, answers):
        self.host = FakeHost(self, answers)
        self.tabs, self.shown = [browserpanel.Tab(1)], 1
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
        panel.tabs.append(browserpanel.Tab(2))
        self.assertTrue(tools.back(2).startswith("Offene Tabs: 1 „"))
        self.assertEqual(panel.host.calls, [("back", {"tab": 2}), ("read", {"tab": 2})])
        self.assertEqual((panel.shown, tools.tab), (2, 2))  # der Nutzer sieht mit
        tools, _panel = self.tools(back={"result": "none"})
        self.assertTrue(tools.back().startswith("Davor war hier keine andere Seite.\n\nSeite: "))

    def test_links_into_new_tabs(self, _available):
        tools, panel = self.tools(click={"result": "ok", "opened": [7]})
        panel.tabs.append(browserpanel.Tab(7, 1))
        self.assertTrue(tools.click(1).startswith("Geklickt, neuer Tab 7 geöffnet.\n\nOffene Tabs: 1 „"))
        self.assertEqual((panel.shown, tools.tab), (7, 7))
        self.assertIn(("settle", {"tab": 7}), panel.host.calls)

    def test_each_answer_starts_where_the_user_looks(self, _available):
        tools, panel = self.tools()
        panel.tabs.append(browserpanel.Tab(2))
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

    def test_picture(self, _available):
        page = {"url": "https://example.org/", "title": "Laden", "width": 900, "height": 700, "total": 700, "shown": 700}
        tools, panel = self.tools(picture=page)
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(images, "TEMP_DIR", Path(tmp)):
            path, text = tools.picture()
            self.assertEqual(path.parent, Path(tmp))
            op, args = panel.host.calls[-1]
            self.assertEqual((op, args["path"], args["full"], args["pixels"]),
                             ("picture", str(path), False, images.MODEL_PIXELS))
            self.assertIn("„Laden“", text)
            self.assertEqual(tools.tab, 1)
            with self.assertRaisesRegex(ToolError, "noch keine Seite offen"):
                self.tools(picture={"url": "about:blank"})[0].picture(full=True)

    def test_messages_and_errors_come_once(self, _available):
        tools, _panel = self.tools(read=[{"errors": ["kaputt"]}, {}], click={"result": "ok", "messages": ["Gewonnen!"]})
        out = tools.click(1)  # was der Klick auslöst, steht mit in der Antwort
        self.assertIn("Meldungsfenster der Seite:\n- Gewonnen!", out)
        self.assertTrue(out.endswith("JavaScript-Fehler der Seite:\n- kaputt"))
        self.assertNotIn("kaputt", tools.read())
        tools, _panel = self.tools(type={"result": "ok", "errors": ["y"]})
        self.assertTrue(tools.type(2, "x").endswith("- y"))

    def test_plan_names_what_is_there(self, _available):
        tools, panel = self.tools(point=[{"label": "Kaufen"}, {"label": ""}])
        panel.tabs[0].title, panel.tabs[0].url = "Laden", "https://example.org/"
        steps = steuerung.parse([{"klick": [500, 20]}, {"text": "Kim"}, {"klick": [1, 2]}, *[{"taste": "w"}] * 30,
                                 {"text": "x" * 600}])
        lines = tools.plan(steps).split("\n")
        self.assertEqual(lines[:6], ["Laden", "https://example.org/", "", "Klick bei 500, 20 – „Kaufen“", "Text: 'Kim'",
                                     "Klick bei 1, 2"])
        self.assertEqual(len(lines), 3 + 34)  # er sieht alles, was er erlaubt
        self.assertEqual(lines[-1], f"Text: {'x' * 600!r}")
        self.assertEqual([op for op, _ in panel.host.calls], ["tabs", "point", "point"])

    def test_mouse_and_keys(self, _available):
        tools, panel = self.tools(rest={"opened": []})
        steps = steuerung.parse([{"klick": [500, 20], "doppelt": True}, {"scrollen": 3}, {"text": "Kim"},
                                 {"taste": "ctrl+a"}, {"halten": "w", "ms": 20}, {"warten": 10}])
        self.assertEqual(tools.operate(steps), "6 Aktionen ausgeführt.")
        sent = [args for op, args in panel.host.calls if op == "input"]
        self.assertEqual([a["kind"] for a in sent], ["click", "scroll", "text", "keys", "keys"])
        self.assertEqual([a["site"] for a in sent], [None, *["https://example.org"] * 4])  # ab dann nur noch dort
        self.assertEqual((sent[0]["x"], sent[0]["y"], sent[0]["count"], sent[1]["x"]), (500, 20, 2, 500))
        self.assertEqual([args["keys"] for _op, args in panel.host.told], [["ctrl", "a"], ["w"]])  # wieder losgelassen
        self.assertFalse(any(args["down"] for _op, args in panel.host.told))
        self.assertEqual(panel.host.calls[-1][0], "rest")
        panel.host.calls.clear()
        tools.operate([("warten", 1)])
        self.assertEqual(panel.host.calls, [])
        with self.assertRaisesRegex(ToolError, "außerhalb des Bildes"):
            tools.operate([("text", "x"), ("klick", (20, 1100), "left", False)])
        self.assertEqual(panel.host.calls, [])  # geprüft, bevor etwas geschieht

    def test_steps_until_something_is_refused(self, _available):
        refused = ToolError("Inzwischen ist eine andere Website offen.")
        steps = steuerung.parse([{"text": "a"}, {"halten": "w"}, {"text": "b"}])
        tools, panel = self.tools(input=[{}, refused], rest={"opened": [7]})
        panel.tabs.append(browserpanel.Tab(7, 1))
        self.assertEqual(tools.operate(steps), "1 von 3 Aktionen ausgeführt. Dann abgebrochen: Inzwischen ist eine andere "
                                               "Website offen. Dabei ging Tab 7 auf.")
        self.assertEqual(tools.tab, 7)
        self.assertEqual(len(panel.host.told), 1)  # die Taste ist in jedem Fall wieder oben
        with self.assertRaisesRegex(ToolError, "andere Website"):
            self.tools(input=refused)[0].operate(steps)

    def test_stop_releases_the_key(self, _available):
        tools, panel = self.tools()
        stop = threading.Event()
        tools.begin(stop)
        threading.Timer(0.1, stop.set).start()
        begin = time.monotonic()
        with self.assertRaisesRegex(ToolError, "gestoppt"):
            tools.operate([("text", "a"), ("halten", ["w"], 5000)])
        self.assertLess(time.monotonic() - begin, 2)
        self.assertEqual(panel.host.told[-1][1]["keys"], ["w"])

    def test_own_pages_need_no_tor(self, _available):
        tools, panel = self.tools(open={"loaded": True})
        self.addCleanup(web.use_tor, False)
        web.use_tor(True)
        with mock.patch.object(browser, "CAN_TOR", True), mock.patch.object(web, "find_tor", return_value=None):
            tools.open("localhost:5173")
            self.assertEqual(panel.host.allowed, ["http://localhost:5173"])
            tools.read()  # dort arbeitet es auch weiter
            panel.host.proxy = SimpleNamespace(missed={3001})
            self.assertIn("http://localhost:3001 einmal mit browser_oeffnen", tools.read())
            self.assertNotIn("3001", tools.read())
        with mock.patch.object(browserpanel.lokalweb, "BLOCKED_PORTS", {5999}), self.assertRaisesRegex(ToolError, "5999"):
            tools.open("http://localhost:5999/")

    def test_a_tab_only_for_a_file(self, _available):
        """Ein Link mit target=_blank auf eine Datei: Der neue Tab ist gleich wieder zu, und das ist kein Fehler."""
        tools, _panel = self.tools(settle=ToolError("Der Tab wurde geschlossen."),
                                   click={"result": "ok", "opened": [2], "files": ["https://example.org/a.zip"]},
                                   rest={"opened": [2]})
        tools.read()
        text = tools.click(1)
        self.assertTrue(text.startswith("Geklickt.\n"), text)
        self.assertIn("gespeichert ist sie nicht. Die Adresse ist:\n- https://example.org/a.zip", text)
        self.assertEqual(tools.operate([("text", "a")]), "1 Aktionen ausgeführt.")
        tools.begin(stop := threading.Event())
        stop.set()
        with self.assertRaises(ToolError):
            tools.click(1)

    def test_files_get_an_address(self, _available):
        tools, _panel = self.tools()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / "a b.html").write_text("x", encoding="utf-8")
            first, again = (tools.serve(root / "a b.html", root) for _ in range(2))
            self.addCleanup(tools.servers[root].close)
        self.assertEqual(first, again)
        self.assertRegex(first, r"^http://127\.0\.0\.1:\d+/[\w-]+/a%20b\.html$")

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
        tools.page.return_value = {"url": "https://example.org/"}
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

    def agent(self, answer="yes", **kw) -> tuple[agent.Agent, mock.Mock, list]:
        """(Agent mit Browser, Dateien und Befehlen im Ordner self.root, sein Browser, die Rückfragen)"""
        if not hasattr(self, "root"):
            self.root = Path(tempfile.mkdtemp()).resolve()
            self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        tools, asked = mock.Mock(), []
        tools.is_open.return_value = False
        tools.page.return_value = {"url": "https://example.org/"}
        tools.picture.return_value = self.root / "bild.png", "Bild der Seite angehängt."
        tools.plan.return_value = "Klick bei 1, 2"
        tools.operate.return_value = "1 Aktionen ausgeführt."
        kw = {"web_access": True, "files": True, "commands": True, "vision": True, "workspace": str(self.root)} | kw
        return (agent.Agent(lambda title, text: asked.append((title, text)) or answer, browser=tools, **kw), tools, asked)

    def test_pictures_need_a_model_that_sees(self):
        names = lambda a: {t["function"]["name"] for t in a.tools} & {"browser_bild", "browser_bedienen"}  # noqa: E731
        a, tools, _asked = self.agent()
        self.assertEqual(len(names(a)), 2)
        self.assertIn(werkzeugtexte.BROWSER_SEE_PROMPT, a.system_prompt())
        a = self.agent(vision=False)[0]
        self.assertEqual(names(a), set())
        self.assertNotIn(werkzeugtexte.BROWSER_SEE_PROMPT, a.system_prompt())
        tools.can_see = False  # macOS
        self.assertEqual(names(agent.Agent(lambda *a: "yes", web_access=True, vision=True, browser=tools)), set())

    def test_picture_goes_to_the_model(self):
        a, tools, asked = self.agent()
        with mock.patch.object(images, "for_model", lambda path: path):
            self.assertEqual(a.execute("browser_bild", json.dumps({"ganze_seite": "true"})), "Bild der Seite angehängt.")
            tools.picture.assert_called_with(True, None)
            self.assertEqual(a.pop_images(), [self.root / "bild.png"])
            steps = {"aktionen": [{"klick": [1, 2]}]}
            self.assertEqual(a.execute("browser_bedienen", json.dumps(steps)),
                             "1 Aktionen ausgeführt.\n\nBild der Seite angehängt.")
            self.assertEqual(len(a.pop_images()), 1)
            self.assertEqual(a.execute("browser_bedienen", json.dumps({**steps, "bild": False, "tab": 3})),
                             "1 Aktionen ausgeführt.")
            tools.operate.assert_called_with([("klick", (1, 2), "left", False)], 3)
            self.assertEqual(a.pop_images(), [])
        self.assertEqual(asked, [("Im Browser klicken und tippen?", "Klick bei 1, 2")] * 2)
        a, tools, _asked = self.agent(answer="no")
        self.assertEqual(a.execute("browser_bedienen", json.dumps(steps)), "Vom Nutzer abgelehnt.")
        tools.operate.assert_not_called()

    def test_own_pages_ask_once(self):
        a, tools, asked = self.agent()
        tools.describe.return_value = "[1] Knopf: Start"
        act = lambda: a.execute("browser_klicken", json.dumps({"nr": 1}))  # noqa: E731
        tools.page.return_value = {"url": "http://localhost:5173/spiel"}
        for _ in range(3):
            act()
        self.assertEqual(len(asked), 1)
        self.assertIn("localhost:5173", asked[0][1])
        tools.page.return_value = {"url": "http://localhost:8000/"}  # ein anderer Server
        act()
        self.assertEqual(len(asked), 2)
        tools.page.return_value = {"url": "https://example.org/"}  # im Internet jedes Mal
        act()
        act()
        self.assertEqual(len(asked), 4)
        self.assertEqual(tools.click.call_count, 6)

    def test_pages_open_here_and_not_elsewhere(self):
        a, _tools, asked = self.agent()
        ran = []
        with mock.patch.object(a, "_run", side_effect=lambda argv, *_: ran.append(argv) or mock.Mock(
                returncode=0, stdout=b"", stderr=b"")), mock.patch.object(agent, "_process_output", return_value="lief"):
            start = json.dumps({"command": "start http://localhost:8080"})
            self.assertEqual(a.execute("run_command", start), werkzeugtexte.ELSEWHERE)
            self.assertEqual(a.execute("prozess_starten", json.dumps({"command": "firefox http://localhost:81"})),
                             werkzeugtexte.ELSEWHERE)
            code = json.dumps({"code": "import webbrowser\nwebbrowser.open('http://localhost')"})
            self.assertEqual(a.execute("run_python", code), werkzeugtexte.ELSEWHERE)
            self.assertEqual((ran, asked), ([], []))
            self.assertEqual(a.execute("run_command", start), "lief")  # der Nutzer will es wirklich so
            self.assertEqual(a.execute("run_python", code), "lief")
            self.assertEqual(a.execute("run_command", json.dumps({"command": "curl http://localhost:8080"})), "lief")
            self.assertEqual(len(ran), 3)
            without = agent.Agent(lambda *a: "yes", commands=True, workspace=str(self.root))
            with mock.patch.object(without, "_run", a._run):
                self.assertEqual(without.execute("run_command", start), "lief")  # ohne Browser geht es nur dort

    def test_servers_do_not_open_a_browser(self):
        a, _tools, _asked = self.agent()
        self.assertEqual(a._command_env(None, "npm start")["BROWSER"], "none")
        self.assertIn("PATH", {name.upper() for name in a._command_env(None, "npm start")})
        command = "start http://localhost:3000"
        self.assertTrue(a._opens_elsewhere(command))
        self.assertNotEqual((a._command_env(None, command) or {}).get("BROWSER"), "none")
        self.assertIsNone(agent.Agent(lambda *a: "yes", commands=True)._command_env(None, "npm start"))

    def test_html_files(self):
        a, tools, asked = self.agent()
        site = self.root / "mein spiel #1"
        site.mkdir()
        (site / "index.html").write_text("x", encoding="utf-8")
        (self.root / "a.txt").write_text("x", encoding="utf-8")
        tools.serve.side_effect = lambda file, root: f"http://127.0.0.1:1/{file.relative_to(root).as_posix()}"
        page = "http://127.0.0.1:1/mein spiel #1/index.html"
        for url, opened in (("mein spiel #1/index.html", page), (str(site / "index.html"), page), (str(site), page),
                            ((site / "index.html").as_uri(), page), ("mein spiel #1/index.html#unten", page + "#unten"),
                            ("example.org/index.html", "example.org/index.html"), ("localhost:5173", "localhost:5173"),
                            ("https://example.org/a.html", "https://example.org/a.html"), ("example.org", "example.org")):
            with self.subTest(url=url):
                tools.open.reset_mock()
                a.execute("browser_oeffnen", json.dumps({"url": url, "neuer_tab": "false"}))
                tools.open.assert_called_once_with(opened, False)
        tools.open.reset_mock()
        for url in ("fehlt.html", str(self.root / "a.txt"), "../geheim.html", str(self.root.parent / "index.html")):
            with self.subTest(url=url):
                self.assertTrue(a.execute("browser_oeffnen", json.dumps({"url": url})).startswith("Fehler"))
        tools.open.assert_not_called()
        with mock.patch.object(agent.plattform, "open_path") as elsewhere:
            a.execute("open_path", json.dumps({"path": str(site / "index.html")}))
            self.assertEqual(tools.open.call_args.args[0], page)
            elsewhere.assert_not_called()
            self.assertEqual(asked, [])
            a.execute("open_path", json.dumps({"path": "a.txt"}))
            elsewhere.assert_called_once()


@unittest.skipUnless(os.environ.get("DISPLAY") or sys.platform == "win32", "braucht einen Bildschirm")
class Panel(unittest.TestCase):
    """Die Tab-Leiste in einem echten Tk-Fenster; statt des Browsers nur seine Ereignisse."""

    @classmethod
    def tearDownClass(cls):
        gc.collect()  # Tk-Reste hier: In einem anderen Thread wartet jede Schrift eine Sekunde auf Tk

    def setUp(self):
        gc.collect()  # ebenso die Bilder des vorigen Tests
        self.root = tk.Tk()
        self.addCleanup(self.root.destroy)
        self.root.geometry("1200x700+5000+40")  # neben dem Bildschirm
        self.patch(mock.patch.dict(icons._images, clear=True), mock.patch.dict(icons._colors),  # gehören zum Fenster
                   mock.patch.object(icons, "_root", None), mock.patch.object(icons, "_scale", 1.0))
        theme = themes.ThemeManager(self.root)
        theme.apply("dark")
        app = self.app = SimpleNamespace(
            root=self.root, theme=theme, ui_scale=theme.scale, ui=lambda fn, *a: fn(*a), notify_done=mock.Mock(),
            cfg={"web_decline_cookies": True, "browser_width": 0}, background=mock.Mock(), save_config=mock.Mock())
        before = self.chat = ttk.Frame(self.root)
        before.pack(side=tk.RIGHT, fill=tk.BOTH, expand=True)
        self.fit, = self.patch(mock.patch.object(browser, "fit"))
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
        self.event(event="tab", tab=number, opener=opener, front=front)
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
        self.tab(2, "Zwei")
        self.assertEqual((panel.shown, panel.url_var.get(), self.names()), (2, "https://zwei.de/", ["Eins", "Zwei"]))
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

    def test_firefox_in_the_panel(self):
        """Ein Fenster für alle Tabs: Es ist erst zu sehen, wenn Firefox fertig ist, und wechselt sie auch von selbst."""
        panel = self.panel
        self.event(event="window", hwnd=100)
        self.fit.assert_called_with(100, panel.view.winfo_width(), panel.view.winfo_height())
        self.event(event="selected", tab=1)  # noch nicht gemeldet
        self.assertFalse(panel.stage.winfo_ismapped())
        self.assertTrue(panel.note.winfo_manager())
        self.tab(1, "Eins")
        size = panel.view.winfo_width(), panel.view.winfo_height()  # jetzt mit der Tab-Leiste darüber
        self.fit.assert_called_with(100, *size)
        self.assertEqual((panel.stage.winfo_width(), panel.stage.winfo_height()), size)
        self.assertTrue(panel.stage.winfo_ismapped())
        self.assertFalse(panel.note.winfo_manager())
        self.tab(2, "Zwei", front=False)
        self.told()
        self.event(event="selected", tab=2)  # etwa mit Strg+Tab
        self.assertEqual((panel.shown, panel.url_var.get(), self.told()), (2, "https://zwei.de/", []))
        panel.set_width(size[0] - 50)
        self.root.update()
        self.fit.assert_called_with(100, size[0] - 50, size[1])
        panel.strip.focus_force()
        self.root.update()
        self.event(event="address")  # Strg+L auf der Seite
        self.assertEqual(str(self.root.focus_get()), str(panel.url_entry))
        self.assertTrue(panel.url_entry.selection_present())
        self.event(event="exit")
        self.assertFalse(panel.stage.winfo_ismapped())

    def test_note_never_covers_the_page(self):
        """Der Hinweis steht nur da, solange keine Seite zu sehen ist – auch nach dem Zu- und wieder Aufklappen."""
        panel = self.panel
        self.assertTrue(panel.note.winfo_ismapped())
        self.tab(1, "Eins")
        for act in (panel.toggle, panel.toggle, panel.new_tab, lambda: panel.navigate("https://zwei.de/")):
            act()
            self.root.update()
            self.assertFalse(panel.note.winfo_ismapped())
        self.assertTrue(panel.stage.winfo_ismapped())
        self.event(event="exit")
        self.assertTrue(panel.note.winfo_ismapped())

    def pull(self, *steps, clicks=1, drop=True):
        """Die Kante zum Chat anfassen (clicks-mal), um so viele Pixel nach rechts ziehen und loslassen."""
        sash, self.clock = self.panel.sash, getattr(self, "clock", 0) + 5000  # lange nach dem letzten Klick
        x = sash.winfo_rootx() + 2
        for i in range(clicks):
            sash.event_generate("<Button-1>", rootx=x, rooty=300, time=self.clock + 100 * i)
            if i < clicks - 1:
                sash.event_generate("<ButtonRelease-1>", rootx=x, rooty=300)
        for dx in steps:
            sash.event_generate("<B1-Motion>", rootx=x + dx, rooty=300)
            self.root.update()
        if drop:
            sash.event_generate("<ButtonRelease-1>")
        self.root.update()

    def resize(self, width):
        self.root.geometry(f"{width}x700")
        end = time.monotonic() + 5
        while self.root.winfo_width() != width and time.monotonic() < end:
            self.root.update()
            time.sleep(0.01)
        self.root.update()

    def test_width_is_up_to_the_user(self):
        """Die Kante ziehen ändert nur Leiste und Chat, und die Breite bleibt. Doppelklick: wieder die übliche."""
        panel, chat, cfg, saved, s = self.panel, self.chat, self.app.cfg, self.app.save_config, self.app.ui_scale
        side = ttk.Frame(self.root, width=40)
        side.pack(side=tk.LEFT, fill=tk.Y, before=chat)
        panel.hide()
        self.root.update()
        panel.show()
        self.root.update()

        def widths():
            return panel.outer.winfo_width(), chat.winfo_width()

        (usual, rest), window, edge = widths(), self.root.winfo_width(), panel.sash.winfo_width()
        self.assertEqual(usual + rest + edge + 40, window)
        self.pull(-10, -30, drop=False)
        self.assertEqual(widths(), (usual + 30, rest - 30))
        saved.assert_not_called()  # erst beim Loslassen
        self.pull(-10)  # die Breite, von der sie diesmal ausgeht
        self.assertEqual((widths(), cfg["browser_width"]), ((usual + 40, rest - 40), round((usual + 40) / s)))
        saved.assert_called_once()
        panel.hide()
        self.root.update()
        self.assertFalse(panel.sash.winfo_ismapped())
        panel.show()
        self.root.update()
        self.assertEqual(widths(), (usual + 40, rest - 40))
        self.pull(-3000)  # für den Chat bleibt immer genug
        self.assertEqual(widths()[1], round(browserpanel.CHAT_WIDTH * s))
        self.pull(3000)
        self.assertEqual(widths()[0], round(browserpanel.NARROWEST * s))
        self.assertEqual((side.winfo_width(), self.root.winfo_width()), (40, window))
        self.pull(clicks=2)
        self.assertEqual((widths(), cfg["browser_width"]), ((usual, rest), 0))
        self.pull(-30, clicks=2)  # gleich nach dem Doppelklick weitergezogen
        self.assertEqual(widths(), (usual + 30, rest - 30))
        saved.reset_mock()
        self.pull()  # nur geklickt
        saved.assert_not_called()

    def test_small_windows_keep_the_chat(self):
        panel, chat, s = self.panel, self.chat, self.app.ui_scale
        window = self.root.winfo_width()
        self.pull(-3000)
        wide = panel.outer.winfo_width()
        self.resize(window - 200)
        self.assertEqual(chat.winfo_width(), round(browserpanel.CHAT_WIDTH * s))
        self.assertEqual(panel.outer.winfo_width(), wide - 200)
        self.resize(window)
        self.assertEqual(panel.outer.winfo_width(), wide)  # wieder Platz: so breit wie gewünscht
        small = wide - 50  # auf einen Schlag so klein, dass die Leiste allein nicht mehr hineinpasst
        self.resize(small)
        room = small - panel.sash.winfo_width()
        narrow = max(round(browserpanel.NARROWEST * s), room - round(browserpanel.CHAT_WIDTH * s))
        self.assertTrue(chat.winfo_ismapped())
        self.assertEqual((panel.outer.winfo_width(), chat.winfo_width()), (narrow, room - narrow))
        self.resize(window)
        self.assertEqual(panel.outer.winfo_width(), wide)
        self.assertEqual(self.app.cfg["browser_width"], round(wide / s))

    def test_next_to_another_panel(self):
        """Öffnet sich daneben noch eine Leiste, macht der Browser Platz, und ist sie zu, nimmt er ihn wieder ein."""
        panel, chat, s = self.panel, self.chat, self.app.ui_scale
        usual = panel.outer.winfo_width()
        other = ttk.Frame(self.root, width=round(250 * s))
        for again in (False, True):  # auch, wenn der Browser als Zweiter aufgeht
            if again:
                panel.hide()
            other.pack(side=tk.RIGHT, fill=tk.Y, before=chat)
            if again:
                panel.show()
            self.root.update()
            self.assertEqual(chat.winfo_width(), round(browserpanel.CHAT_WIDTH * s))
            self.assertLess(panel.outer.winfo_width(), usual)
            other.pack_forget()
            self.root.update()
            self.assertEqual(panel.outer.winfo_width(), usual)

    def test_edge_and_notes(self):
        """Die Kante wird unter der Maus dicker, und die Hinweise brechen auch in der schmalsten Leiste um."""
        panel, sash = self.panel, self.panel.sash

        def line():
            return round(sash.coords(sash.find_all()[0])[2])

        self.assertEqual(line(), max(1, round(self.app.ui_scale)))
        sash.event_generate("<Enter>")
        self.assertEqual(line(), sash.winfo_width())
        sash.event_generate("<Leave>")
        self.assertEqual(line(), max(1, round(self.app.ui_scale)))
        panel.set_width(1)
        panel.ask("Bitte melde dich auf der Seite an und löse das Captcha. Danach geht es mit dem Formular weiter.",
                  threading.Event())
        panel.note_var.set("Der Browser lässt sich hier nicht über Tor leiten und bleibt deshalb zu. " * 2)
        self.root.update()
        for part in (panel.banner, panel.note):
            self.assertTrue(part.winfo_ismapped())
            self.assertLessEqual(part.winfo_reqwidth(), panel.view.winfo_width(), part)

    def test_firefox_is_missing_or_does_not_start(self):
        panel, after = self.panel, []
        with mock.patch.object(browser, "available", lambda: False), mock.patch.object(plattform, "WINDOWS", True), \
                mock.patch.object(self.root, "after", lambda ms, do: after.append(do) or len(after)), \
                mock.patch.object(browserpanel.webbrowser, "open") as opened:
            panel._start()
            panel._start()
            self.assertEqual(len(after), 1)  # sieht von selbst nach, aber nicht doppelt
            self.assertIn(str(browser.MIN_FIREFOX), panel.note_var.get())
            self.assertTrue(panel.install_btn.winfo_manager())
            panel.install_btn.invoke()
            self.assertIn("mozilla.org", opened.call_args.args[0])
            after[0]()
            self.assertEqual(len(after), 2)
        after[1]()  # inzwischen ist er da
        self.assertFalse(panel.install_btn.winfo_manager())
        self.host.problem = "failed"
        with mock.patch.object(browserpanel.protokoll, "record") as record:
            self.event(event="failed", text="OSError: kaputt")
            self.assertIn("kaputt", str(record.call_args.args[0]))
        self.event(event="exit")
        self.assertIn(tr('Firefox startet nicht. Näheres steht im Fehlerprotokoll in den Einstellungen unter „Erweitert“.'),
                      panel.note_var.get())

    def file(self, number, state="running", name="a.zip", got=0, total=0, problem=""):
        self.event(event="file", file=number, path=str(Path("Downloads") / name), state=state, got=got, total=total,
                   problem=problem)

    def rows(self):
        return [(row.path.name, row.text.get()) for row in self.panel.rows.values()]

    def test_downloads(self):
        panel = self.panel
        self.assertFalse(panel.files.winfo_manager())
        self.file(1, total=4 * 1024 ** 2)
        self.file(1, got=1024 ** 2, total=4 * 1024 ** 2)
        self.assertEqual(self.rows(), [("a.zip", tr('{0} von {1}', "1,0 MB", "4,0 MB"))])
        self.assertTrue(panel.files.winfo_ismapped())
        row, = panel.rows.values()
        self.assertFalse(any(button.winfo_ismapped() for button in row.buttons))
        self.told()
        panel._close_file(next(iter(panel.rows)))  # ✕ bricht ab, die Zeile geht erst mit der Meldung des Browsers
        self.assertEqual((self.told(), len(panel.rows)), ([("cancel", {"file": 1})], 1))
        self.file(1, "canceled")
        self.assertFalse(panel.files.winfo_manager())
        self.file(2, "done", got=1024)
        row, = panel.rows.values()
        self.assertEqual(self.rows(), [("a.zip", "1,0 KB")])
        self.assertTrue(all(button.winfo_ismapped() for button in row.buttons))
        panel.app.notify_done.assert_called_once_with(tr('Heruntergeladen'), "a.zip", row.started)
        with mock.patch.object(plattform, "open_path") as opened, mock.patch.object(plattform, "show_in_folder") as shown, \
                mock.patch.object(browserpanel.dialogs, "showerror") as error:
            for button in row.buttons:
                button.invoke()
            shown.assert_called_once_with(str(row.path))
            opened.side_effect = FileNotFoundError("weg")
            row.buttons[1].invoke()
            error.assert_called_once()
        self.told()
        panel._close_file(next(iter(panel.rows)))
        self.assertEqual((self.told(), panel.rows), ([], {}))

    def test_many_downloads_and_the_end_of_the_browser(self):
        for number, state in ((1, "running"), (2, "done"), (3, "done"), (4, "done"), (5, "done")):
            self.file(number, state, name=f"{number}.zip")
        self.assertEqual([name for name, _text in self.rows()], ["1.zip", "4.zip", "5.zip"])  # was läuft, bleibt
        self.event(event="exit")
        self.assertEqual(self.rows()[0][1], tr('Nicht gespeichert: Die Verbindung brach ab.'))
        self.panel.host = mock.Mock(problem="")  # ein neuer Browser zählt wieder von vorn
        self.file(4, "failed", name="neu.zip", problem="disk")
        self.assertEqual(self.rows()[-1], ("neu.zip", tr(
            'Nicht gespeichert: Im Ordner „Downloads“ ist kein Platz oder er ist gesperrt.')))
        self.assertEqual(len(self.panel.rows), 3)

    def test_keys_of_every_browser(self):
        self.tab(1, "Eins")
        self.told()
        for widget in (self.panel.url_entry, self.panel.strip):
            widget.focus_force()
            self.root.update()
            widget.event_generate("<Control-f>")
            widget.event_generate("<F5>")
            self.assertEqual(self.told(), [("find", {"tab": 1}), ("go", {"tab": 1, "where": "reload"})])
        self.panel.navigate("example.org")
        self.assertEqual(self.told()[-2:], [("go", {"tab": 1, "where": "https://example.org"}), ("focus", {"tab": 1})])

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
            self.panel.host.on_event({"event": "tab", "tab": 1, "front": True})
            self.assertEqual(len(self.panel.tabs), 1)
            tor, self.panel.visible = self.panel.host, False  # zugeklappt: erst beim nächsten Öffnen starten
            tor.proc = mock.Mock(poll=lambda: None)
            web.use_tor(False)
            with mock.patch.object(tor, "stop"):
                self.panel.reroute()
            self.assertIsNone(self.panel.host.proxy)
            self.assertEqual(started, [tor])
            tor.on_event({"event": "tab", "tab": 2, "front": True})  # Nachzügler des alten Browsers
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

    def test_links(self):
        """Links aus Antworten und Quellen: im eigenen Browser, mit Tor also über Tor. Was dort nicht geht, öffnet der
        Standardbrowser, an Tor vorbei erst nach Rückfrage."""
        self.addCleanup(web.use_tor, False)
        link, can_tor = self.panel.open_link, self.patch(mock.patch.object(browser, "over_tor", lambda: False))
        outside, ask = self.patch(mock.patch.object(browserpanel.webbrowser, "open"),
                                  mock.patch.object(browserpanel.dialogs, "askyesno", return_value=False))
        url = "https://example.org/"
        link(url)  # startet erst
        self.tab(1)
        link(url)
        self.assertEqual([told for told in self.told() if told[0] != "show"],
                         [("go", {"tab": None, "where": url}), ("focus", {"tab": None}),
                          ("go", {"tab": 1, "where": url}), ("focus", {"tab": 1})])
        self.event(event="loaded", tab=1, url=url, title="Beispiel")
        self.panel.hide()
        link(url)
        self.assertTrue(self.panel.visible)
        self.assertIn(("new", {"url": url}), self.told())  # die offene Seite bleibt
        with mock.patch.object(browser, "MAX_TABS", 1):
            link(url)
        self.assertIn(("go", {"tab": 1, "where": url}), self.told())
        link("mailto:a@example.org")
        outside.assert_called_once_with("mailto:a@example.org")
        web.use_tor(True)
        link("http://192.168.0.1/")  # das eigene Netz erreicht Tor nicht
        outside.assert_called_with("http://192.168.0.1/")
        ask.assert_not_called()
        link(url)  # hier geht der eigene Browser nicht über Tor
        self.assertEqual((ask.call_count, outside.call_count), (1, 2))
        with mock.patch.object(browser, "over_tor", lambda: True):
            link(url)
            self.assertIn(("new", {"url": url}), self.told())
            link("http://localhost:8000/")
            self.assertIn(("new", {"url": "http://localhost:8000/"}), self.told())
            with mock.patch.object(browser, "available", lambda: False):
                link(url)
        self.assertEqual((ask.call_count, outside.call_count), (2, 2))
        ask.return_value = True
        link(url)
        outside.assert_called_with(url)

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


class Firefox(unittest.TestCase):
    """Unter Windows das installierte Firefox, sonst pywebview"""

    def test_new_enough(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe, about = Path(tmp) / "firefox.exe", Path(tmp) / "application.ini"
            with mock.patch.object(webansicht, "find_browsers", lambda: [("chromium", Path("chrome.exe")), ("firefox", exe)]):
                self.assertIsNone(browser.firefox())
                for version, found in (("139.0.4", None), ("140.0", exe), ("162.0.2", exe), ("", None)):
                    about.write_text(f"[App]\nName=Firefox\nVersion={version}\n[Gecko]\nMinVersion=999\n", "utf-8")
                    self.assertEqual(browser.firefox(), found, version)
                with mock.patch.object(plattform, "WINDOWS", True):
                    self.assertFalse(browser.available())
            with mock.patch.object(webansicht, "find_browsers", list):
                self.assertIsNone(browser.firefox())

    def start(self, proxy=None, before=None) -> tuple[list[str], str]:
        """(Befehlszeile, Einstellungen), mit denen Firefox starten soll"""
        import browser_firefox
        with tempfile.TemporaryDirectory() as tmp:
            storage = Path(tmp) / "browser/firefox"
            if before:
                before(browser_firefox.Firefox(SimpleNamespace(options={"storage": str(storage), "start": tmp})))
            options = {"storage": str(storage), "start": str(Path(tmp) / "start.html"), "downloads": tmp,
                       "firefox": "firefox.exe", "proxy": proxy}
            with mock.patch.object(plattform, "popen") as popen, \
                    mock.patch.object(browser_firefox, "Link", side_effect=ToolError("nur bis hierher")):
                with self.assertRaisesRegex(ToolError, "nur bis hierher"):
                    browser_firefox.Firefox(SimpleNamespace(options=options))._start()
            return popen.call_args.args[0], (storage / "user.js").read_text(encoding="utf-8")

    @unittest.skipUnless(plattform.WINDOWS, "nur unter Windows")
    def test_start(self):
        """Ohne seinen vorgeschalteten Startprozess kennt Firefox „-wait-for-browser“ nicht und überspringt, was danach
        kommt: Die Startseite fehlte dann, und über Tor blieb der Browser zu."""
        command, prefs = self.start()
        self.assertTrue(command[command.index("-url") + 1].endswith("/start.html"))
        self.assertEqual(command[-1], "-wait-for-browser")
        self.assertNotIn("network.proxy", prefs)
        prefs = self.start(proxy=1234)[1]
        for line in ('"network.proxy.socks_port", 1234', '"network.proxy.failover_direct", false',
                     '"browser.privatebrowsing.autostart", true'):
            self.assertIn(line, prefs)

    @unittest.skipUnless(plattform.WINDOWS, "nur unter Windows")
    def test_terms_are_accepted_once(self):
        """Was der Nutzer in Firefox bestätigt hat, gilt auch für das nächste, frische Profil."""
        def accept(firefox):
            (Path(firefox.options["storage"]).parent).mkdir(parents=True)
            firefox._event({"what": "terms", "version": 0, "date": "0"})
            self.assertEqual(firefox._terms(), {})
            firefox._event({"what": "terms", "version": 7, "date": "1798800000000"})

        self.assertNotIn("termsofuse", self.start()[1])
        prefs = self.start(proxy=1234, before=accept)[1]
        self.assertIn('user_pref("termsofuse.acceptedVersion", 7);', prefs)
        self.assertIn('user_pref("termsofuse.acceptedDate", "1798800000000");', prefs)

    def test_linux_points_to_packages(self):
        if plattform.LINUX:
            self.assertIn("apt install python3-webview", browser.WEBVIEW)
        with mock.patch.object(plattform, "WINDOWS", False), \
                mock.patch.object(browser.importlib.util, "find_spec", side_effect=[None, object()]):
            self.assertEqual((browser.available(), browser.available()), (False, True))


if __name__ == "__main__":
    unittest.main()
