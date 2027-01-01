"""Browser der Seitenleiste in eigenem Prozess (pywebview: WebView2 bzw. WebKitGTK) – pywebview braucht den
Hauptthread, den in Monhip schon Tk hat. Jeder Tab ist ein eigenes Fenster. Spricht JSON-Zeilen: Befehle über stdin,
Antworten und Ereignisse über stdout. Aufruf: python browser_host.py <Angaben als JSON, siehe browser.Host.start>.

Mit proxy (tor.Proxy) geht alles über ihn: Seiten, Namensauflösung, WebSockets. WebRTC ginge an jedem Proxy vorbei und
ist deshalb aus. Kommt der Browser dort nicht an, beendet er sich, statt direkt ins Netz zu gehen."""

import ctypes
import itertools
import json
import os
import queue
import sys
import threading
import time
import webbrowser
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import webview

import cookiehinweise

LOAD_TIMEOUT = 30   # Sekunden, die open höchstens auf das Laden der Seite wartet
CLICK_SETTLE = 2.5  # nach einem Klick so lange auf eine neue Seite warten
SETTLE_TIMEOUT = 15  # hat dann eine neue Seite begonnen, höchstens so lange, bis sie fertig ist
NOTICE_DELAY = 1.2  # so lange auf eine Cookie-Meldung warten: Sie kommt oft erst kurz nach der Seite …
NOTICE_TIMEOUT = 4  # … und so lange, bis sie abgelehnt ist
AFTER_CLICK = 5     # so lange gilt ein neues Fenster als Folge eines Klicks des Modells (sonst ist es Werbung)
CHECK_TIMEOUT = 15  # so lange auf das Bild warten, das es nur am Proxy gibt

# WebView2 nur über den Proxy: Namen löst er auf, auch Adressen auf diesem PC gehen an ihn, und der Browser meldet sich
# nicht von selbst beim Hersteller. Die WebRTC-Einstellung heißt je nach Fassung anders.
PROXY_FLAGS = ('--proxy-server=socks5://127.0.0.1:%d --proxy-bypass-list=<-loopback> '
               '--host-resolver-rules="MAP * ~NOTFOUND , EXCLUDE 127.0.0.1" '
               '--webrtc-ip-handling-policy=disable_non_proxied_udp '
               '--force-webrtc-ip-handling-policy=disable_non_proxied_udp --disable-background-networking '
               '--disable-component-update --disable-domain-reliability --disable-sync --no-pings')
NO_WEBRTC_JS = """for (const name of Object.getOwnPropertyNames(window))
  if (/^(webkit)?RTC/.test(name)) delete window[name];"""
CHECK_JS = """(() => { window.__check = 'wartet'; const image = new Image();
  image.onload = () => { window.__check = 'da'; }; image.onerror = () => { window.__check = 'fehlt'; };
  image.src = %s; })()"""

_out = threading.Lock()


def send(**msg):
    with _out:
        sys.stdout.write(json.dumps(msg) + "\n")  # nur ASCII: unter Windows schreibt stdout sonst in der Codepage
        sys.stdout.flush()


class Refused(Exception):
    """Fehler, dessen Text so ans Modell geht."""


# Liest die Seite wie ein Mensch: sichtbarer Text, nummerierte Bedienelemente (data-monhip-nr, damit klicken und
# eingeben genau das Gezählte treffen), Hinweise auf Passwortfeld und Captcha
READ_JS = r"""
(() => {
  const visible = el => { const r = el.getBoundingClientRect(), s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'; };
  const clean = t => (t || '').replace(/\s+/g, ' ').trim().slice(0, 80);
  document.querySelectorAll('[data-monhip-nr]').forEach(el => el.removeAttribute('data-monhip-nr'));
  const found = Array.from(document.querySelectorAll(
    'a[href], button, input:not([type=hidden]), select, textarea, [role=button], [role=link], [contenteditable=true]'))
    .filter(visible).slice(0, 150);
  const items = found.map((el, i) => {
    el.setAttribute('data-monhip-nr', String(i + 1));
    const tag = el.tagName.toLowerCase(), type = (el.getAttribute('type') || '').toLowerCase();
    const role = (el.getAttribute('role') || '').toLowerCase();
    let kind = 'field';
    if (tag === 'a' || role === 'link') kind = 'link';
    else if (tag === 'button' || role === 'button' || ['submit', 'button', 'reset', 'image'].includes(type)) kind = 'button';
    else if (tag === 'select') kind = 'select';
    else if (type === 'password') kind = 'password';
    else if (type === 'checkbox' || type === 'radio') kind = type;
    let label = clean(el.getAttribute('aria-label') || el.innerText || el.title || el.alt);
    if (!label && el.labels && el.labels.length) label = clean(el.labels[0].innerText);
    if (!label) label = clean(el.placeholder || el.name || el.id);
    const value = kind === 'password' ? '' : clean(tag === 'select' ? (el.selectedOptions[0] || {}).text : el.value);
    return {nr: i + 1, kind, label, value, href: tag === 'a' ? el.href : '',
            checked: kind === 'checkbox' || kind === 'radio' ? !!el.checked : null};
  });
  const captcha = !!document.querySelector('iframe[src*="recaptcha"], iframe[src*="hcaptcha"], ' +
    'iframe[src*="challenges.cloudflare"], .g-recaptcha, .h-captcha, .cf-turnstile, #captcha, [name*="captcha" i]');
  return JSON.stringify({url: location.href, title: document.title,
                         text: document.body ? document.body.innerText : '', items, captcha,
                         password: !!document.querySelector('input[type=password]'),
                         wall: !!(window.__cookieNotice && window.__cookieNotice.state().wall)});
})()
"""

CLICK_JS = r"""
((nr) => {
  const el = document.querySelector('[data-monhip-nr="' + nr + '"]');
  if (!el) return 'missing';
  if (window.__cookieNotice) window.__cookieNotice.used = true;
  el.scrollIntoView({block: 'center'});
  el.focus();
  el.click();
  return 'ok';
})(%s)
"""

TYPE_JS = r"""
((nr, text, enter) => {
  const el = document.querySelector('[data-monhip-nr="' + nr + '"]');
  if (!el) return 'missing';
  if ((el.getAttribute('type') || '').toLowerCase() === 'password') return 'password';
  if (window.__cookieNotice) window.__cookieNotice.used = true;
  el.scrollIntoView({block: 'center'});
  el.focus();
  if (el.isContentEditable) {
    el.innerText = text;
  } else {
    const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype :
                  el.tagName === 'SELECT' ? HTMLSelectElement.prototype : HTMLInputElement.prototype;
    const setter = Object.getOwnPropertyDescriptor(proto, 'value').set;  // so merken es auch React & Co.
    setter.call(el, text);
  }
  el.dispatchEvent(new Event('input', {bubbles: true}));
  el.dispatchEvent(new Event('change', {bubbles: true}));
  if (enter) {
    for (const t of ['keydown', 'keypress', 'keyup'])
      el.dispatchEvent(new KeyboardEvent(t, {key: 'Enter', code: 'Enter', keyCode: 13, which: 13, bubbles: true}));
    if (el.form) { if (el.form.requestSubmit) el.form.requestSubmit(); else el.form.submit(); }
  }
  return 'ok';
})(%s, %s, %s)
"""


class Tab:
    """Ein Fenster mit einer Webseite. Seine Befehle laufen der Reihe nach in einem eigenen Thread – lädt hier eine
    Seite, bleiben die anderen Tabs bedienbar."""

    def __init__(self, tabs, opener=None):
        self.tabs, self.opener = tabs, opener
        self.number = next(tabs.numbers)
        self.win = None
        self.title = self.address = ""
        self.loads = 0                        # wie oft schon eine Seite fertig geladen wurde
        self.url = ""                         # zuletzt fertig geladene Adresse
        self.opened: list[int] = []           # Tabs, die diese Seite geöffnet hat
        self.acted = -AFTER_CLICK             # wann das Modell hier zuletzt geklickt oder geschrieben hat
        self.handled = (0, 0)                 # (Seite, Klicks): so weit hat das Cookie-Skript schon abgelehnt
        self.changed = threading.Condition()  # eine Seite ist fertig, ein Tab kam dazu oder dieser ist zu
        self.closed = False
        self._waiting: set = set()            # Nummern der unbeantworteten Befehle
        self._lock = threading.Lock()
        self._commands = queue.Queue()
        threading.Thread(target=self._work, daemon=True).start()

    # ------------------------------------------------------------ Befehle

    def submit(self, cmd: dict):
        with self._lock:
            self._waiting.add(cmd.get("id"))
        self._commands.put(cmd)

    def _work(self):
        while (cmd := self._commands.get()) is not None:
            try:
                answer = {"ok": True, "data": self.handle(cmd)}
            except Exception as e:  # noqa: BLE001 – Fehler gehen als Antwort zurück, der Browser läuft weiter
                answer = failure(e)
            with self._lock:
                waiting = cmd.get("id") in self._waiting
                self._waiting.discard(cmd.get("id"))
            if waiting:  # sonst beim Schließen schon beantwortet
                send(id=cmd.get("id"), **answer)

    def end(self):
        """Der Tab ist zu: Wer noch auf eine Antwort wartet, erfährt es."""
        self.closed = True
        with self._lock:
            waiting, self._waiting = self._waiting, set()
        for number in waiting:
            send(id=number, **failure(Refused("Der Tab wurde geschlossen.")))
        self._commands.put(None)
        with self.changed:
            self.changed.notify_all()

    def handle(self, cmd: dict) -> dict:
        op = cmd.get("op")
        if op == "open":
            self.acted = -AFTER_CLICK
            loaded = self.navigate(lambda: self.win.load_url(cmd["url"]))
            return {"loaded": self.settle() and loaded, "tab": self.number}  # leitet sie weiter, auch darauf warten
        if op == "settle":
            return {"ready": self.settle(float(cmd.get("timeout", SETTLE_TIMEOUT)))}
        if op == "read":
            return {**json.loads(self.js(READ_JS) or "{}"), "tab": self.number, "tabs": self.tabs.overview()}
        if op == "back":
            return {"result": "ok" if self.back() else "none"}
        if op == "click":
            return self.act(CLICK_JS % int(cmd["nr"]))
        if op == "type":
            enter = bool(cmd.get("enter"))
            return self.act(TYPE_JS % (int(cmd["nr"]), json.dumps(str(cmd["text"])), "true" if enter else "false"),
                            enter)
        raise ValueError(f"unbekannter Befehl {op!r}")

    # ------------------------------------------------------------ Seite

    def js(self, code: str):
        return self.win.evaluate_js(code)

    def over_proxy(self) -> bool:
        """Kommt der Browser wirklich am Proxy an? Das Bild unter dieser Adresse gibt es nur dort."""
        try:
            self.js(CHECK_JS % json.dumps(self.tabs.options["check"]))
            end = time.monotonic() + CHECK_TIMEOUT
            while (state := self.js("window.__check")) == "wartet" and time.monotonic() < end:
                time.sleep(0.05)
            return state == "da"
        except Exception:  # noqa: BLE001 – ohne Antwort gilt er als nicht umgeleitet
            return False

    def go(self, where: str):
        """Zurück, vor, neu laden oder eine Adresse – ohne zu warten, auch mitten im Laden."""
        code = {"back": "history.back()", "forward": "history.forward()", "reload": "location.reload()"}.get(where)
        self.js(code) if code else self.win.load_url(where)

    def back(self) -> bool:
        """Eine Seite zurück und warten. False: Davor war keine, der Tab bleibt auf seiner Seite."""
        before, since, end = self.where(), self.loads, time.monotonic() + CLICK_SETTLE
        self.js("history.back()")
        while (now := self.where()) in ("", before) and self.loads == since:
            if self.closed or time.monotonic() > end:
                return False
            time.sleep(0.05)
        if now == "about:blank":  # die Startseite
            self.navigate(lambda: self.js("history.forward()"), SETTLE_TIMEOUT)
            return False
        self.settle()
        return True

    def where(self) -> str:
        """Adresse der Seite; leer, solange gerade gewechselt wird."""
        try:
            return self.js("location.href") or ""
        except Exception:  # noqa: BLE001
            return ""

    def home(self):
        self.win.load_html(self.tabs.start_page() or "")

    def act(self, code: str, may_navigate: bool = True) -> dict:
        """Klick oder Eingabe; lädt danach eine neue Seite oder geht ein Tab auf, darauf warten."""
        since, opened = self.loads, len(self.opened)
        self.acted = time.monotonic()
        result = self.js(code)
        navigated = may_navigate and result == "ok" and self.wait(since, CLICK_SETTLE, opened)
        if may_navigate and result == "ok" and not navigated and len(self.opened) == opened:
            self.settle()
        return {"result": result, "navigated": navigated or self.loads > since, "opened": self.opened[opened:]}

    def navigate(self, action, timeout: float = LOAD_TIMEOUT) -> bool:
        since = self.loads
        action()
        return self.wait(since, timeout)

    def wait(self, since: int, timeout: float, opened: int | None = None) -> bool:
        """Wartet auf eine neu geladene Seite (die leere Startseite about:blank zählt nicht); mit opened auch nur, bis
        ein Tab dazukommt."""
        loaded = lambda: self.loads > since and self.url != "about:blank"  # noqa: E731
        with self.changed:
            self.changed.wait_for(lambda: self.closed or loaded() or opened is not None and len(self.opened) > opened,
                                  timeout)
            return loaded()

    def ready(self, timeout: float) -> bool:
        end = time.monotonic() + timeout
        while time.monotonic() < end and not self.closed:
            try:
                if (self.js("document.readyState") == "complete"
                        and (self.js("location.href") or "") not in ("", "about:blank")):
                    return True
            except Exception:  # noqa: BLE001 – mitten im Wechsel der Seite
                pass
            time.sleep(0.25)
        return False

    def settle(self, timeout: float = SETTLE_TIMEOUT) -> bool:
        """Wartet, bis die Seite fertig geladen und eine Cookie-Meldung darauf abgelehnt ist."""
        ready = self.ready(timeout)
        if ready and self.tabs.script and self.declined():
            ready = self.ready(timeout)  # manche Seiten laden danach neu
        return ready

    def declined(self) -> bool:
        """Wartet, bis cookiehinweise.SCRIPT mit einer Meldung fertig ist, beim ersten Besuch einer Website auch darauf,
        dass eine kommt. → Wurde etwas abgelehnt?"""
        site = urlsplit(self.js("location.href") or "").hostname
        begin, limit = time.monotonic(), 0 if site in self.tabs.known else NOTICE_DELAY
        self.tabs.known.add(site)
        while True:
            state = json.loads(self.js(cookiehinweise.STATE_JS) or "null")
            if state is None or state["wall"]:
                return False
            if state["open"]:
                limit = NOTICE_TIMEOUT
            elif state["clicks"] and self.handled != (self.loads, state["clicks"]):
                self.handled = self.loads, state["clicks"]
                time.sleep(0.3)
                return True
            if time.monotonic() - begin >= limit:
                return False
            time.sleep(0.2)

    # ------------------------------------------------------------ Ereignisse des Fensters

    def on_loaded(self):
        try:
            url = self.win.get_current_url() or ""
        except Exception:  # noqa: BLE001
            url = ""
        with self.changed:
            self.loads, self.url = self.loads + 1, url
            self.changed.notify_all()
        try:
            self.title, self.address = self.js("document.title") or "", url
            send(event="loaded", tab=self.number, url=url, title=self.title)
        except Exception:  # noqa: BLE001 – ein Ereignis darf den Browser nie beenden
            pass

    def renamed(self, title: str, address: str):
        """Neuer Titel oder neue Adresse ohne neu geladene Seite."""
        if (title, address) != (self.title, self.address):
            self.title, self.address = title, address
            send(event="title", tab=self.number, url=address, title=title)


def failure(error: Exception) -> dict:
    return {"ok": False, "error": str(error) if isinstance(error, Refused) else f"{type(error).__name__}: {error}"}


class Tabs:
    """Alle Tabs und die Befehle an den Browser selbst."""

    def __init__(self, options: dict):
        self.options = options
        self.all: dict[int, Tab] = {}
        self.shown = 1                    # diesen Tab sieht der Nutzer
        self.numbers = itertools.count(1)
        self.known = {None}               # Websites, auf denen schon auf eine Cookie-Meldung gewartet wurde
        self.script = cookiehinweise.SCRIPT if options.get("decline") else ""
        self.proxy = options.get("proxy")
        self.quitting = False
        self._lock = threading.Lock()

    def scripts(self) -> list[str]:
        """Laufen auf jeder Seite zuerst."""
        return [script for script in (NO_WEBRTC_JS if self.proxy else "", self.script) if script]

    def start_page(self) -> str | None:
        """Startseite von Monhip (Suchfeld und Hinweis, im Design der App)."""
        try:
            return Path(self.options["start"]).read_text(encoding="utf-8")
        except (KeyError, OSError):
            return None

    def of(self, win) -> Tab | None:
        return next((tab for tab in list(self.all.values()) if tab.win is win), None)

    def find(self, number: int | None) -> Tab | None:
        """Ohne Nummer der sichtbare Tab; wurde der gerade geschlossen, der neueste."""
        if number:
            return self.all.get(number)
        return self.all.get(self.shown) or next(reversed(list(self.all.values())), None)

    def overview(self) -> list[dict]:
        return [{"tab": tab.number, "title": tab.title, "url": tab.address} for tab in list(self.all.values())]

    # ------------------------------------------------------------ Öffnen, zeigen, schließen

    def create(self, url: str | None = None, opener: Tab | None = None, front: bool = True, first: bool = False) -> Tab:
        tab, embedded = Tab(self, opener), self.options["embedded"]
        (w, h), (x, y) = self.options["size"], self.options["pos"]
        start = None if url else self.start_page()
        tab.win = webview.create_window(
            "Monhip – Browser", url or (None if start else "about:blank"), html=start, width=w, height=h,
            x=None if embedded else x, y=None if embedded else y, frameless=embedded, hidden=embedded,
            focus=not embedded,  # eingebettet: dem Nutzer beim Tippen nicht den Fokus nehmen
            text_select=True, zoomable=True)  # wie in jedem Browser: markieren, Strg+Mausrad
        tab.win.events.loaded += tab.on_loaded
        tab.win.events.closed += lambda: self.gone(tab)
        self.all[tab.number] = tab
        if not first:
            self.announce(tab, front)
        return tab

    def announce(self, tab: Tab, front: bool = True):
        hwnd = None
        if sys.platform == "win32":
            for _ in range(200):
                try:
                    hwnd = int(tab.win.native.Handle.ToInt64())
                    break
                except Exception:  # noqa: BLE001 – das Fenster entsteht gerade erst
                    time.sleep(0.05)
            tab.win.focus = True  # ab jetzt wie jedes Fenster
        opener = tab.opener
        send(event="tab", tab=tab.number, hwnd=hwnd, opener=opener.number if opener else None, front=front)
        if opener:
            with opener.changed:
                opener.opened.append(tab.number)
                opener.changed.notify_all()

    def from_page(self, url: str, opener: Tab | None, asked: bool = True):
        """Neues Fenster, das eine Seite öffnen will (Link, window.open), als Tab. asked: Der Nutzer hat geklickt."""
        if url.startswith(("mailto:", "tel:")):
            open_outside(url)
        elif (asked or opener and time.monotonic() - opener.acted < AFTER_CLICK) and (
                url.startswith(("http://", "https://"))):
            full = len(self.all) >= self.options["limit"]
            # eigener Thread: aus dem Hauptthread (GTK) legt pywebview keine weiteren Fenster an
            threading.Thread(target=(opener or self.find(None)).go if full else self.create,
                             args=(url,) if full else (url, opener), daemon=True).start()

    def from_link(self, url: str, *_args, **_options):
        """Ersetzt webbrowser.open: So öffnet pywebview unter Linux Links, ohne den Tab zu nennen. Es ist der, in dem das
        Modell gerade geklickt hat, sonst der sichtbare."""
        last = max(list(self.all.values()), key=lambda tab: tab.acted, default=None)
        self.from_page(url, last if last and time.monotonic() - last.acted < AFTER_CLICK else self.find(None))

    def show(self, tab: Tab):
        """Unter Linux hat jeder Tab sein eigenes Fenster: das gewählte an dieselbe Stelle, das bisherige weg. Unter
        Windows liegen alle in der Seitenleiste, dort wechselt Monhip selbst."""
        before, self.shown = self.all.get(self.shown), tab.number
        if self.options["embedded"]:
            return
        if before and before is not tab:
            try:
                x, y, w, h = before.win.x, before.win.y, before.win.width, before.win.height
                tab.win.resize(w, h)
                tab.win.move(x, y)
            except Exception:  # noqa: BLE001 – dann legt es die Oberfläche hin
                pass
        tab.win.show()
        if before and before is not tab:
            before.win.hide()

    def close(self, tab: Tab):
        """Der letzte Tab bleibt und zeigt die Startseite."""
        if len(self.all) > 1:
            tab.win.destroy()
            self.gone(tab)
        else:
            tab.home()

    def gone(self, tab: Tab):
        with self._lock:
            if self.all.pop(tab.number, None) is None:
                return
        tab.end()
        send(event="closed", tab=tab.number)

    # ------------------------------------------------------------ Befehle

    def control(self):
        """Eigener Thread (ruft pywebview nach dem Start auf): Befehle verteilen."""
        if self.proxy and not self.all[1].over_proxy():
            send(event="direct")
        else:
            self.announce(self.all[1])
            send(event="ready")
            self.listen()
        self.quitting = True
        for tab in list(self.all.values()):
            tab.win.destroy()

    def listen(self):
        for line in sys.stdin:
            try:
                cmd = json.loads(line)
            except ValueError:
                continue
            if cmd.get("op") == "quit":
                break
            tab = self.find(cmd.get("tab"))
            if tab and cmd.get("op") in ("open", "settle", "read", "back", "click", "type"):
                tab.submit(cmd)
            elif tab and cmd.get("op") == "go":
                threading.Thread(target=tab.go, args=(cmd["where"],), daemon=True).start()
            else:
                self.run(cmd)

    def run(self, cmd: dict):
        try:
            answer = {"ok": True, "data": self.handle(cmd)}
        except Exception as e:  # noqa: BLE001 – Fehler gehen als Antwort zurück, der Browser läuft weiter
            answer = failure(e)
        if cmd.get("id") is not None:
            send(id=cmd["id"], **answer)

    def handle(self, cmd: dict) -> dict:
        op, tab = cmd.get("op"), self.find(cmd.get("tab"))
        if op == "decline":  # gilt für neue Tabs
            self.script = cookiehinweise.SCRIPT if cmd.get("on") else ""
            return {}
        if op == "new":
            if len(self.all) >= self.options["limit"]:
                raise Refused(f"Es sind schon {len(self.all)} Tabs offen – schließe erst einen.")
            return {"tab": self.create().number}
        if tab is None:
            raise Refused(f"Tab {cmd.get('tab')} gibt es nicht (mehr).")
        if op == "show":
            self.show(tab)
        elif op == "close":
            self.close(tab)
        elif op != "tabs":
            raise ValueError(f"unbekannter Befehl {op!r}")
        return {"tabs": self.overview()}


# ---------------------------------------------------------------- Neue Fenster, Titel und Skript: am Browser selbst

open_outside = webbrowser.open


def hook_windows(tabs: Tabs):
    from webview.platforms import edgechromium
    EdgeChrome = edgechromium.EdgeChrome
    start, load = EdgeChrome.on_webview_ready, EdgeChrome.load_url

    def on_ready(self, sender, args):
        core, popup = sender.CoreWebView2 if args.IsSuccess else None, getattr(self, "popup", None)

        def on_title(*_):
            if tab := tabs.of(self.pywebview_window):
                tab.renamed(str(core.DocumentTitle), str(core.Source))

        def on_close(*_):
            if tab := tabs.of(self.pywebview_window):
                threading.Thread(target=tabs.close, args=(tab,), daemon=True).start()

        if core:
            for script in tabs.scripts():
                core.AddScriptToExecuteOnDocumentCreatedAsync(script)
            core.DocumentTitleChanged += on_title
            core.SourceChanged += on_title
            core.WindowCloseRequested += on_close
        if popup:
            self.load_html = lambda *_: None  # die Seite kommt vom öffnenden Fenster
        start(self, sender, args)
        if popup:
            request, deferral = popup
            if core:
                request.NewWindow = core  # so bleibt window.opener, etwa für Anmeldungen
            request.Handled = True
            deferral.Complete()

    def on_new_window(self, _sender, args):
        opener, url = tabs.of(self.pywebview_window), str(args.Uri)
        clicked = args.IsUserInitiated or opener and time.monotonic() - opener.acted < AFTER_CLICK
        if clicked and url.startswith(("http", "about:", "blob:")) and len(tabs.all) < tabs.options["limit"]:
            deferral = args.GetDeferral()
            in_background = ctypes.windll.user32.GetAsyncKeyState(0x11) & 0x8000  # Strg+Klick
            tabs.create(opener=opener, front=not in_background).win.native.browser.popup = (args, deferral)
            return
        args.Handled = True
        tabs.from_page(url, opener, bool(clicked))

    def load_url(self, url):  # pywebview setzt nur Source; dieselbe Adresse noch einmal lüde dann nicht neu
        if self.webview.CoreWebView2:
            self.ishtml = False
            self.webview.CoreWebView2.Navigate(url)
        else:
            load(self, url)

    EdgeChrome.on_webview_ready, EdgeChrome.on_new_window_request = on_ready, on_new_window
    EdgeChrome.load_url = load_url
    if tabs.proxy:
        edgechromium.WebView2 = proxy_webview(edgechromium.WebView2, tabs.proxy)


def proxy_webview(webview2, port: int):
    """Für pywebview anstelle von WebView2: nur über den Proxy und InPrivate, damit nichts auf die Platte kommt. Die
    Umgebungsvariable für die Schalter gilt nicht, wenn Monhip als Administrator läuft; mit private_mode löschte
    pywebview bei jedem neuen Tab alle Cookies."""

    class ProxyWebView2(webview2):
        def EnsureCoreWebView2Async(self, *args):  # noqa: N802
            options = self.CreationProperties
            options.AdditionalBrowserArguments += " " + PROXY_FLAGS % port
            options.set_IsInPrivateModeEnabled(True)
            return super().EnsureCoreWebView2Async(*args)

    return ProxyWebView2


class ProxyWebKit:
    """Für pywebview anstelle des Moduls WebKit2: Jede Ansicht gehört zu einem Kontext, der nichts speichert und nur
    über den Proxy ins Netz geht."""

    def __init__(self, webkit, port: int):
        self.webkit, self.context = webkit, webkit.WebContext.new_ephemeral()
        self.context.get_website_data_manager().set_network_proxy_settings(
            webkit.NetworkProxyMode.CUSTOM, webkit.NetworkProxySettings.new(f"socks5://127.0.0.1:{port}", None))

    def __getattr__(self, name: str):
        return getattr(self.webkit, name)

    def WebView(self, user_content_manager=None, **_):  # noqa: N802
        if user_content_manager is None:  # pywebview 5: WebView().new_with_user_content_manager(…)
            return SimpleNamespace(new_with_user_content_manager=self.WebView)
        return self.webkit.WebView(web_context=self.context, user_content_manager=user_content_manager)


def hook_gtk(tabs: Tabs):
    from webview.platforms import gtk
    webkit, View = gtk.webkit, gtk.BrowserView
    build, contexts = View.__init__, []
    finish = webkit.WebView.evaluate_javascript_finish

    def finish_js(view, task):
        """Ohne Ergebnis, wenn die Seite gerade wechselt (etwa zur Fehlerseite): pywebview 5 wartete sonst für immer."""
        try:
            return finish(view, task)
        except gtk.glib.Error:
            return None

    webkit.WebView.evaluate_javascript_finish = finish_js
    if tabs.proxy:
        gtk.webkit = ProxyWebKit(webkit, tabs.proxy)
    if hasattr(webkit.WebContext, "new_with_website_data_manager"):  # ein Speicher für alle: Anmeldungen teilen
        create_context = webkit.WebContext.new_with_website_data_manager

        def shared(manager):
            if not contexts:
                contexts.append(create_context(manager))
            return contexts[0]

        webkit.WebContext.new_with_website_data_manager = staticmethod(shared)

    def init(self, window):
        build(self, window)
        view = self.webview

        def on_title(*_):
            if tab := tabs.of(window):
                tab.renamed(view.get_title() or "", view.get_uri() or "")

        def on_create(_view, action):
            tabs.from_page(action.get_request().get_uri() or "", tabs.of(window), action.is_user_gesture())

        def on_close(*_):
            if tab := tabs.of(window):
                threading.Thread(target=tabs.close, args=(tab,), daemon=True).start()

        for script in tabs.scripts():
            view.get_user_content_manager().add_script(webkit.UserScript.new(
                script, webkit.UserContentInjectedFrames.ALL_FRAMES, webkit.UserScriptInjectionTime.START, None, None))
        for name in ("enable-webrtc", "enable-media-stream", "enable-dns-prefetching") if tabs.proxy else ():
            try:
                view.get_settings().set_property(name, False)
            except TypeError:  # gibt es in dieser Fassung nicht
                pass
        view.connect("notify::title", on_title)
        view.connect("notify::uri", on_title)
        view.connect("create", on_create)
        view.connect("close", on_close)

    View.__init__ = init


def main():
    options = json.loads(sys.argv[1])
    tabs = Tabs(options)
    webbrowser.open = tabs.from_link
    try:
        (hook_windows if sys.platform == "win32" else hook_gtk)(tabs)
    except Exception as e:  # noqa: BLE001 – ohne geht es auch: Links öffnen Tabs, nur ohne window.opener und Skript
        if tabs.proxy:
            send(event="direct")
            raise
        tabs.script = ""
        print(f"Browser: {type(e).__name__}: {e}", file=sys.stderr)
    tabs.create(first=True)
    webview.start(tabs.control, private_mode=False, storage_path=options["storage"],
                  gui="gtk" if tabs.proxy and sys.platform != "win32" else None)  # unter KDE nähme pywebview sonst Qt
    if not tabs.quitting:
        os._exit(0)  # der Nutzer hat das letzte Fenster geschlossen; control wartet noch auf stdin


if __name__ == "__main__":
    main()
