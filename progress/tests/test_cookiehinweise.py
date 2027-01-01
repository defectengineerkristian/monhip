"""app/cookiehinweise.py: Was klickt das Skript auf nachgestellten Seiten, was lässt es in Ruhe? In Firefox und in einem
Chromium-Browser ohne Fenster, soweit installiert, ohne Netz:
python -m unittest discover -s progress/tests -p test_cookiehinweise.py"""

import http.server
import json
import os
import re
import sys
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "app"))

import webansicht
from cookiehinweise import SCRIPT

ELSEWHERE = SCRIPT.replace("test(location.hostname)", "test('')")  # sonst hielte es sich auf diesem PC heraus

BROWSERS = dict(reversed(webansicht.find_browsers()))  # Art → Programm
ROOT_USER = hasattr(os, "geteuid") and os.geteuid() == 0  # Chromium läuft als root nur ohne Schutz

HEAD = """<!doctype html><meta charset=utf-8><script>log = []; klick = (el, zu = true) => {
  log.push(el.textContent); if (zu) el.closest('.kasten').remove(); }</script>"""
MAIN = "<main><h1>Seite</h1>" + "<p>Inhalt der Seite, ganz normaler Text ohne Besonderes.</p>" * 30 + "</main>"
FIXED = "position:fixed;bottom:0;left:0;right:0;background:#eee;padding:20px;z-index:9"


def button(label: str, attributes: str = "", closes: str = "true") -> str:
    return f'<button {attributes} onclick="klick(this, {closes})">{label}</button>'


def box(text: str, *labels: str, attributes: str = "role=dialog", main: str = MAIN) -> str:
    """Seite mit einem schwebenden Kasten; labels: Beschriftungen seiner Knöpfe oder fertiges HTML."""
    inner = "".join(label if label.startswith("<") else button(label) for label in labels)
    return f'{main}<div class=kasten {attributes} style="{FIXED}">{text} {inner}</div>'


SETTINGS = box("Wir verwenden Cookies.", "Alle akzeptieren",
               """<button onclick="klick(this); zwei.style.display = 'block'">Einstellungen</button>""") + f"""
<div class=kasten id=zwei role=dialog style="display:none;position:fixed;top:50px;left:50px;background:#fff">
Cookie-Einstellungen: Wir verwenden Cookies für <label><input type=checkbox checked disabled> Notwendig</label>
<label><input type=checkbox checked id=werbung onchange="log.push('Werbung ' + this.checked)"> Werbung</label>
{button("Alle akzeptieren")}{button("Auswahl speichern")}</div>"""
SHADOW = MAIN + f"""<div id=wirt class=kasten></div><script>const s = wirt.attachShadow({{mode: 'open'}});
s.innerHTML = `<div role=dialog style="{FIXED}">Wir verwenden Cookies. <button>Alle akzeptieren</button>
<button>Alle ablehnen</button></div>`; s.querySelectorAll('button').forEach(b => b.onclick = () => {{
log.push(b.textContent); wirt.remove(); }})</script>"""
LATE = MAIN + "<script>setTimeout(() => document.body.insertAdjacentHTML('beforeend', " + json.dumps(
    box("Wir verwenden Cookies.", "Alle akzeptieren", "Ablehnen", main="")).replace("</", "<\\/") + "), 1500)</script>"
FRAME = MAIN + """<div id=halter style="position:fixed;top:40px;left:40px;background:#fff"><iframe src=/consent width=600
height=400></iframe></div><script>onmessage = e => { if (e.data === 'zu') { log.push('im Rahmen'); halter.remove(); } }
</script>"""
CONSENT = """Wir und unsere Partner verwenden Cookies. <button>Alle akzeptieren</button>
<button onclick="parent.postMessage('zu', '*')">Ablehnen</button>"""
PURPOSES = box("Wir verwenden Cookies für diese Zwecke: Werbung", button("Zustimmen", closes="false"),
               button("Ablehnen", closes="false"), "Statistik", button("Zustimmen", closes="false"),
               button("Ablehnen", closes="false"), "Allen zustimmen", "Einstellungen anwenden")
HINT = """<style>body{overflow:hidden}</style><div id=dunkel style="position:fixed;inset:0;background:#0008"></div>""" + box(
    "Diese Website verwendet Cookies.", "OK")

DECLINED = {  # Seite → was geklickt wird
    "einfach": (box("Wir verwenden Cookies, um die Seite zu verbessern.", "Alle akzeptieren", "Ablehnen",
                    attributes=""), ["Ablehnen"]),
    "alle": (box("Wir nutzen Cookies und Partner.", "Ablehnen", "Alle akzeptieren", "Alle ablehnen"), ["Alle ablehnen"]),
    "notwendige": (box("Ihre Privatsphäre ist uns wichtig.", "Akzeptieren", "Nur notwendige Cookies"),
                   ["Nur notwendige Cookies"]),
    "nicht": (box("Wir verwenden Cookies.", "Ich stimme zu", "Ich stimme nicht zu"), ["Ich stimme nicht zu"]),
    "englisch": (box("This site uses cookies.", "Accept all", "Allow necessary only"), ["Allow necessary only"]),
    "franzoesisch": (box("Nous utilisons des cookies.", "Tout accepter", "Continuer sans accepter"),
                     ["Continuer sans accepter"]),
    "bekannt": (box("Cookies", button("Accept All Cookies"), button("Reject All", "id=onetrust-reject-all-handler")),
                ["Reject All"]),
    "einstellungen": (SETTINGS, ["Einstellungen", "Werbung false", "Auswahl speichern"]),
    "zwecke": (PURPOSES, ["Ablehnen", "Ablehnen", "Einstellungen anwenden"]),
    "schatten": (SHADOW, ["Alle ablehnen"]), "spaet": (LATE, ["Ablehnen"]), "rahmen": (FRAME, ["im Rahmen"]),
}
WALLS = {  # Zustimmen oder zahlen: bleibt, wie es ist
    "abo": box("Mit Werbung weiterlesen: Wir verwenden Cookies und Tracking.", "Akzeptieren und weiter",
               "Jetzt abonnieren", "Einstellungen") + "<p>Werbefrei für 3,99 € im Monat</p>",
    "abo_ablehnen": box("Personalised advertising for £5 per month. We use cookies.", "Accept all",
                        "Reject all and subscribe"),
    "abo_link": box("Weiter mit Werbung und Tracking. Die Zustimmung ist widerrufbar.",
                    "<a href='/x?ja'>Zustimmen & weiter</a>", "<a href='/x?abo'>PUR-Abo kaufen</a>"),
}
HIDDEN = {  # nichts abzulehnen: verschwindet ohne Klick
    "hinweis": HINT, "fuehrt_weg": box("Wir verwenden Cookies.", "OK", "<a href='/x?ablehnen'>Ablehnen</a>"),
}
UNTOUCHED = {  # keine Cookie-Meldungen
    "einladung": "<h1>Einladung</h1><p>Kekse backen am Samstag.</p>" + button("Annehmen") + button("Ablehnen")
                 + "<footer>Datenschutz · Cookies · Cookie-Einstellungen</footer>",
    "termin": box("Cookies backen, Samstag, 15:00. Teilnehmen?", "Ja", "Nein", "Ablehnen", "Speichern"),
    "zeiten": box("Time tracking for December: 160 h submitted by Kim.", "Approve", "Reject"),
    "loeschen": box("Datei cookies.txt wirklich löschen?", "Ja", "Nein"),
    "anmeldung": box("Anmelden. Mit der Anmeldung akzeptierst du die Cookie-Richtlinie.", "<input name=mail>", "Weiter",
                     "Nein danke"),
    "artikel": "<nav style='position:sticky;top:0'><a href='#a'>Cookies</a> <a href='#b'>Einstellungen im Browser</a> Wir "
               "nutzen Cookies: Datenschutz</nav><article><h2 id=a>Cookies</h2><p>Webseiten verwenden Cookies. Nutzer "
               "können sie ablehnen.</p><h2 id=b>Cookie-Einstellungen</h2>" + button("Ablehnen") + "</article>",
}
LOOP = box("Wir verwenden Cookies.", "Alle akzeptieren", "<button onclick='sessionStorage.mal = 1 + "
           "(+sessionStorage.mal || 0); location.reload()'>Ablehnen</button>")  # vergisst die Wahl gleich wieder
PAGES = {name: page[0] if isinstance(page, tuple) else page for group in (DECLINED, WALLS, HIDDEN, UNTOUCHED)
         for name, page in group.items()} | {"schleife": LOOP, "consent": CONSENT}


class Pages(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        body = (HEAD + PAGES.get(re.sub(r"[/?].*", "", self.path[1:]), "falsche Seite")).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


class Notices:
    """Für jede Art von Browser eine Klasse"""
    KIND = ""

    @classmethod
    def setUpClass(cls):
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Pages)
        cls.addClassCleanup(server.server_close)
        cls.addClassCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        cls.browser = (webansicht.Firefox if cls.KIND == "firefox" else webansicht.Chromium)(BROWSERS[cls.KIND], "off", None)
        cls.addClassCleanup(cls.browser.close)
        if cls.KIND == "firefox":
            cls.browser.call("script.addPreloadScript", {"functionDeclaration": f"() => {{ {ELSEWHERE} }}"})
        # alle gleichzeitig, jede in einem eigenen Fenster (dort laufen die Zeitgeber normal)
        cls.sessions = {name: cls.window(f"http://127.0.0.1:{server.server_port}/{name}") for name in PAGES}
        cls.browser.listen(6)
        end = time.monotonic() + 20  # so lange höchstens auf langsamen Rechnern
        while time.monotonic() < end and not (all(cls.state(name)["log"] == DECLINED[name][1] for name in DECLINED) and
                                              all(cls.state(name)["wall"] for name in WALLS) and
                                              all(cls.state(name)["did"] for name in HIDDEN)):
            cls.browser.listen(.5)

    @classmethod
    def window(cls, url: str) -> str:
        browser = cls.browser
        if cls.KIND == "firefox":
            browser.context = browser.call("browsingContext.create", {"type": "window"})["context"]
            browser.size(1100, 800, 1, False)
            browser.navigate(url)
            return browser.context
        target = browser.call("Target.createTarget", {"url": "about:blank", "newWindow": True})["targetId"]
        browser.session = browser.call("Target.attachToTarget", {"targetId": target, "flatten": True})["sessionId"]
        browser.size(1100, 800, 1, False)
        browser.page("Page.enable")
        browser.page("Page.addScriptToEvaluateOnNewDocument", {"source": ELSEWHERE})
        browser.page("Page.navigate", {"url": url})
        return browser.session

    @classmethod
    def state(cls, name: str) -> dict:
        cls.browser.session = cls.browser.context = cls.sessions[name]
        return json.loads(cls.browser.run("""JSON.stringify({...__cookieNotice.state(), log, did: __cookieNotice.clicks,
            error: __cookieNotice.error || '', path: location.pathname + location.search, again: +sessionStorage.mal || 0,
            scrolls: getComputedStyle(document.body).overflowY, dark: !!document.querySelector('#dunkel') &&
            getComputedStyle(dunkel).display !== 'none', box: [...document.querySelectorAll('.kasten')].some(
            e => e.getClientRects().length)})"""))

    def look(self, name: str) -> dict:
        page = self.state(name)
        self.assertEqual((page["error"], page["open"], page["path"]), ("", False, "/" + name), page)
        return page

    def test_declines(self):
        for name, (_html, clicks) in DECLINED.items():
            with self.subTest(name):
                page = self.look(name)
                self.assertEqual((page["log"], page["wall"], page["box"]), (clicks, False, False))

    def test_pay_or_consent_stays(self):
        for name in WALLS:
            with self.subTest(name):
                page = self.look(name)
                self.assertEqual((page["log"], page["did"], page["wall"], page["box"]), ([], [], True, True))

    def test_mere_hints_disappear(self):
        for name in HIDDEN:
            with self.subTest(name):
                page = self.look(name)
                self.assertEqual((page["log"], page["did"], page["wall"], page["box"]), ([], ["hidden"], False, False))
        self.assertEqual((self.look("hinweis")["scrolls"], self.look("hinweis")["dark"]), ("auto", False))

    def test_other_dialogs_stay(self):
        for name in UNTOUCHED:
            with self.subTest(name):
                page = self.look(name)
                self.assertEqual((page["log"], page["did"], page["wall"]), ([], [], False))

    def test_no_endless_reloading(self):
        first = self.look("schleife")["again"]
        time.sleep(1)
        self.assertEqual(self.look("schleife")["again"], first)
        self.assertLess(first, 10)


@unittest.skipIf("chromium" not in BROWSERS or ROOT_USER, "kein Chromium-Browser installiert")
class InChromium(Notices, unittest.TestCase):
    KIND = "chromium"


@unittest.skipIf("firefox" not in BROWSERS or ROOT_USER, "Firefox ist nicht installiert")
class InFirefox(Notices, unittest.TestCase):
    KIND = "firefox"


if __name__ == "__main__":
    unittest.main()
