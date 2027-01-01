"""Der Prozess des Browsers in der Seitenleiste: Tabs, Befehle und die Skripte auf den Seiten. Den Browser selbst
steuern browser_firefox.py (Windows) und browser_webkit.py (Linux, macOS). Spricht JSON-Zeilen: Befehle über stdin,
Antworten und Ereignisse über stdout. Aufruf: python browser_host.py <Angaben als JSON, siehe browser.Host.start>.

Mit proxy (tor.Proxy) geht alles über ihn: Seiten, Namensauflösung, WebSockets. WebRTC ginge an jedem Proxy vorbei und
ist deshalb aus. Kommt der Browser dort nicht an, beendet er sich, statt direkt ins Netz zu gehen."""

import itertools
import json
import queue
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

import browser_bedienung
import cookiehinweise
from fehler import ToolError

LOAD_TIMEOUT = 30   # Sekunden, die open höchstens auf das Laden der Seite wartet
CLICK_SETTLE = 2.5  # nach einem Klick so lange auf eine neue Seite warten
SETTLE_TIMEOUT = 15  # hat dann eine neue Seite begonnen, höchstens so lange, bis sie fertig ist
NOTICE_DELAY = 1.2  # so lange auf eine Cookie-Meldung warten: Sie kommt oft erst kurz nach der Seite …
NOTICE_TIMEOUT = 4  # … und so lange, bis sie abgelehnt ist
AFTER_CLICK = 5     # so lange gilt ein neues Fenster als Folge eines Klicks des Modells (sonst ist es Werbung)
PROGRESS = 0.3      # so oft meldet ein Download höchstens seinen Stand
EMPTY_TAB = 1       # so lange bleibt ein Tab offen, der nur eine Datei brachte
CHECK_TIMEOUT = 15  # so lange auf die Antwort warten, die es nur am Proxy gibt
AFTER_INPUT = 0.35  # so lange hat die Seite nach Maus und Tastatur Zeit, sich zu ändern oder eine neue zu laden

NO_WEBRTC_JS = """for (const name of Object.getOwnPropertyNames(window))
  if (/^(webkit)?RTC/.test(name)) delete window[name];"""
CHECK_JS = """(() => { if (!window.__check) { window.__check = 'wartet';
  fetch(%s).then(answer => { window.__check = answer.ok ? 'da' : 'fehlt'; }, () => { window.__check = 'fehlt'; });
} return window.__check; })()"""

# Eigene Seiten auf diesem PC: JavaScript-Fehler und fehlende Dateien sammeln, das Modell bekommt sie mit der nächsten Antwort
ERRORS_JS = r"""
(() => {
  if (!/^(localhost|127\.0\.0\.1|\[::1\]|.*\.localhost)$/.test(location.hostname) || window.__errors) return;
  const list = [];
  const add = text => { text = String(text).slice(0, 300); if (list.length < 20 && !list.includes(text)) list.push(text); };
  const show = v => { try { return v instanceof Error ? String(v) : typeof v === 'object' ? JSON.stringify(v) : String(v); }
                      catch (e) { return String(v); } };
  Object.defineProperty(window, '__errors', {value: list});
  addEventListener('error', e => {
    const file = e.target !== window && e.target && (e.target.src || e.target.href);
    if (file) add('Nicht geladen: ' + file);
    else if (e.message) add(e.message + (e.filename ? ' (' + e.filename.split('/').pop() + ':' + e.lineno + ')' : ''));
  }, true);
  addEventListener('unhandledrejection', e => add(show(e.reason)));
  const log = console.error;
  console.error = (...args) => { add(args.map(show).join(' ')); log.apply(console, args); };
})();
"""

NEW_ERRORS_JS = "JSON.stringify(window.__errors ? window.__errors.splice(0) : [])"
READY_JS = r"document.readyState === 'complete' || /^about:\w+error\?/.test(document.documentURI)"  # nie ganz fertig

_out = threading.Lock()


def send(**msg):
    with _out:
        sys.stdout.write(json.dumps(msg) + "\n")  # nur ASCII: unter Windows schreibt stdout sonst in der Codepage
        sys.stdout.flush()


# Captchas löst nur der Nutzer. Ein unsichtbares hängt am Knopf zum Absenden, der bleibt bedienbar.
CAPTCHA = ('iframe[src*="recaptcha"], iframe[src*="hcaptcha"], iframe[src*="challenges.cloudflare"], '
           '.g-recaptcha:not(button, [data-size=invisible]), .h-captcha:not(button, [data-size=invisible]), '
           '.cf-turnstile, #captcha, [name*="captcha" i]')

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
  const captcha = !!window._cf_chl_opt || !!document.querySelector(CAPTCHA);
  return JSON.stringify({url: location.href, title: document.title,
                         text: document.body ? document.body.innerText : '', items, captcha,
                         password: !!document.querySelector('input[type=password]'),
                         wall: !!(window.__cookieNotice && window.__cookieNotice.state().wall)});
})()
""".replace("CAPTCHA", json.dumps(CAPTCHA))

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
  if (el.matches(CAPTCHA)) return 'captcha';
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
""".replace("CAPTCHA", json.dumps(CAPTCHA))

# Was liegt an dieser Stelle des Bildes (x, y von 0 bis 1000) bzw. welches Element hat die Tastatur (null)?
AT_JS = r"""
((x, y, used) => {
  if (used && window.__cookieNotice) window.__cookieNotice.used = true;
  const px = Math.min(innerWidth - 1, x * innerWidth / 1000), py = Math.min(innerHeight - 1, y * innerHeight / 1000);
  let el = null, captcha = !!window._cf_chl_opt;
  for (let root = document; root; root = el.shadowRoot) {
    const next = x === null ? root.activeElement : root.elementFromPoint(px, py);
    if (!next || next === el) break;
    el = next;
    captcha = captcha || !!el.closest(CAPTCHA);
  }
  const clean = t => (t || '').replace(/\s+/g, ' ').trim();
  const control = el && el.closest('a, button, input, select, textarea, label, summary, [onclick], [role=button], ' +
    '[role=link], [role=tab], [role=menuitem], [role=option], [role=checkbox]');
  const password = !!control && (control.type || '').toLowerCase() === 'password';
  let label = clean(control ? control.getAttribute('aria-label') || control.innerText || control.title ||
    control.placeholder || control.name : el && el.innerText);
  if (!control && label.length > 60) label = '';
  return JSON.stringify({x: px, y: py, site: location.origin, captcha, password, label: label.slice(0, 60)});
})(%s, %s, %s)
""".replace("CAPTCHA", json.dumps(CAPTCHA))

SIZE_JS = """
(() => {
  const d = document.documentElement, b = document.body || d;
  return JSON.stringify({title: document.title, url: location.href, width: innerWidth, height: innerHeight,
    top: Math.round(scrollY), total: Math.max(d.scrollHeight, b.scrollHeight, innerHeight), density: devicePixelRatio});
})()
"""


class Tab:
    """Eine offene Seite. Ihre Befehle laufen der Reihe nach in einem eigenen Thread – lädt sie gerade, bleiben die
    anderen Tabs bedienbar. win: browser_firefox.Page bzw. das Fenster von pywebview."""

    def __init__(self, tabs, win, opener=None):
        self.tabs, self.win, self.opener = tabs, win, opener
        self.number = next(tabs.numbers)
        self.title = self.address = ""
        self.loads = 0                        # wie oft schon eine Seite fertig geladen wurde
        self.url = ""                         # zuletzt fertig geladene Adresse
        self.opened: list[int] = []           # Tabs, die diese Seite geöffnet hat
        self.acted = -AFTER_CLICK             # wann das Modell hier zuletzt geklickt oder geschrieben hat
        self.before = 0                       # so viele davon gab es vor den Eingaben mit Maus und Tastatur
        self.loading = False                  # eine neue Seite ist unterwegs
        self.working, self.worked = False, -AFTER_CLICK  # führt es gerade einen Befehl aus; wann endete der letzte
        self.messages: list[str] = []         # Meldungsfenster der Seite, von denen das Modell noch nichts weiß
        self.files: list[str] = []            # … und Adressen von Dateien, die sie speichern wollte
        self.asking: tuple | None = None      # (Art, Text, Vorgabe) eines offenen Meldungsfensters (Firefox)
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
            self.working = True
            try:
                if self.asking:
                    self.close_dialog(leaving=cmd.get("op") == "open")
                answer = {"ok": True, "data": {**self.handle(cmd), **self.news()}}
            except Exception as e:  # noqa: BLE001 – Fehler gehen als Antwort zurück, der Browser läuft weiter
                answer = failure(e)
            self.working, self.worked = False, time.monotonic()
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
            send(id=number, **failure(ToolError("Der Tab wurde geschlossen.")))
        self._commands.put(None)
        with self.changed:
            self.changed.notify_all()

    def handle(self, cmd: dict) -> dict:
        op = cmd.get("op")
        if op == "open":
            self.acted, (page, _, part) = -AFTER_CLICK, cmd["url"].partition("#")
            if part and page == self.where().partition("#")[0]:  # lädt nicht neu, sondern springt nur zu der Stelle
                self.js(f"location.href = {json.dumps(cmd['url'])}")
                if not own_page(page):
                    return {"loaded": True, "tab": self.number}
                loaded = self.navigate(lambda: self.js("location.reload()"))  # vielleicht gerade geändert
            else:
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
        if op == "picture":
            return self.picture(cmd["path"], bool(cmd.get("full")), int(cmd["pixels"]))
        if op == "point":
            return self.at(cmd["x"], cmd["y"])
        if op == "input":
            return self.input(cmd)
        if op == "rest":
            return self.rest()
        raise ValueError(f"unbekannter Befehl {op!r}")

    def seen(self, on: bool):
        """Zeichnet die Seite? Sieht sie niemand, soll sie es nicht, die Grafikkarte gehört dem Modell."""
        self.tabs.engine.seen(self.win, on)

    def acts(self):
        """Das Modell klickt oder schreibt: Öffnet die Seite gleich ein Fenster, war es gewollt."""
        self.acted = time.monotonic()
        self.tabs.engine.acts(AFTER_CLICK)

    def clicked(self) -> bool:
        """Hat das Modell hier gerade geklickt oder geschrieben?"""
        return time.monotonic() - self.acted < AFTER_CLICK

    def news(self) -> dict:
        """Was das Modell noch nicht weiß: Meldungsfenster und Dateien, auf eigenen Seiten auch Fehler."""
        found, files, self.messages, self.files = self.messages, self.files, [], []
        errors = json.loads(self.js(NEW_ERRORS_JS) or "[]") if own_page(self.address) else []
        return {key: value for key, value in (("messages", found), ("errors", errors), ("files", files)) if value}

    # ------------------------------------------------------------ Bild, Maus und Tastatur

    def picture(self, path: str, full: bool, pixels: int) -> dict:
        """Bild der Seite als Datei: der sichtbare Teil oder alles, soweit es mit so vielen Pixeln geht."""
        self.seen(True)
        page = json.loads(self.js(SIZE_JS) or "{}")
        if not page:
            raise ToolError("Die Seite lädt gerade noch.")
        most = int(pixels / page["density"] ** 2 / page["width"])
        if full:  # einmal durchscrollen: Manche Inhalte laden erst, wenn sie an der Reihe sind
            for top in [*range(0, min(page["total"], most), page["height"]), page["top"]]:
                self.js(f"scrollTo({{top: {top}, behavior: 'instant'}})")
                time.sleep(0.06)
            time.sleep(AFTER_INPUT)
            page = json.loads(self.js(SIZE_JS) or "{}") or page
        page["shown"] = min(page["total"], most) if full else page["height"]
        browser_bedienung.hand(self.win).picture(path, page["width"], page["shown"], full)
        return {**page, "tab": self.number}

    def at(self, x=None, y=None, used: bool = False) -> dict:
        found = json.loads(self.js(AT_JS % (json.dumps(x), json.dumps(y), json.dumps(used))) or "{}")
        if not found:
            raise ToolError("Die Seite lädt gerade noch.")
        return found

    def input(self, cmd: dict) -> dict:
        """Ein Schritt mit Maus oder Tastatur. site: Nur diese Website ist gemeint – ist schon eine andere da, geschieht
        nichts mehr. → die Website"""
        kind, names, site = cmd["kind"], cmd.get("keys") or [], cmd.get("site")
        hand = browser_bedienung.hand(self.win)
        if kind == "keys" and not cmd["down"]:  # loslassen geht immer
            hand.keys(names, False)
            return {"site": site}
        if site is None:
            self.seen(True)
            self.before = len(self.opened)
        self.arrive()
        self.acts()
        spot = self.at(cmd.get("x"), cmd.get("y"), used=True)
        if site not in (None, spot["site"]):
            raise ToolError(f"Inzwischen ist eine andere Website offen ({spot['site']}).")
        writes = kind == "text" or kind == "keys" and not {"ctrl", "alt"} & set(names) and any(
            len(name) == 1 or name == "space" for name in names)
        if spot["captcha"] and kind != "scroll":
            raise ToolError("Das gehört zu einem Captcha. Das löst der Nutzer selbst – bitte ihn mit "
                            "browser_nutzer_fragen.")
        if spot["password"] and writes:
            raise ToolError("Passwörter gibt der Nutzer selbst ein – bitte ihn mit browser_nutzer_fragen.")
        if kind == "click":
            hand.click(spot["x"], spot["y"], cmd["button"], cmd["count"])
        elif kind == "scroll":
            hand.scroll(spot["x"], spot["y"], cmd["notches"])
        elif kind == "text":
            hand.text(cmd["text"].replace("\r\n", "\n"))
        elif set(names) in ({"f5"}, {"ctrl", "r"}, {"ctrl", "f5"}, {"ctrl", "shift", "r"}):
            self.js("location.reload()")  # die Tasten des Modells bekommt nur die Seite, nicht der Browser
        else:
            hand.keys(names, True)
        return {"site": spot["site"]}

    def rest(self) -> dict:
        """Nach den Eingaben: Lädt eine neue Seite, auf sie warten. → Tabs, die dabei aufgegangen sind"""
        time.sleep(AFTER_INPUT)
        if self.arrive():
            self.settle()
        return {"opened": self.opened[self.before:]}

    def arrive(self) -> bool:
        """Wartet, falls gerade eine neue Seite unterwegs ist."""
        with self.changed:
            if not self.loading:
                return False
            self.changed.wait_for(lambda: self.closed or not self.loading, SETTLE_TIMEOUT)
            return True

    def moves(self, loading: bool):
        with self.changed:
            self.loading = loading
            self.changed.notify_all()

    def busy(self) -> bool:
        """Arbeitet hier gerade das Modell?"""
        return self.working or time.monotonic() - self.worked <= AFTER_CLICK

    def dialog(self, kind: str, text: str) -> bool | None:
        """Die Seite zeigt ein Meldungsfenster. Arbeitet hier gerade das Modell, schließt es sich, sonst stünde alles
        still: mit OK (True), Fragen fremder Websites mit Abbrechen (False). None: Der Nutzer antwortet selbst."""
        if kind == "login":
            return None
        if not self.busy():
            if kind == "alert" and own_page(self.address):  # etwa „Gewonnen!“ im Spiel, das es gerade gebaut hat
                self.messages = [*self.messages[-4:], " ".join(text.split())[:300]]
            return None
        if kind.startswith("before"):  # „Seite verlassen?“
            return True
        agree = kind == "alert" or own_page(self.address)
        self.messages.append(" ".join(text.split())[:300] + (
            "" if kind == "alert" else " – mit OK beantwortet" if agree else
            " – mit Abbrechen beantwortet; zustimmen kann nur der Nutzer (browser_nutzer_fragen)"))
        return agree

    def find(self):
        """Das Suchfeld des Browsers öffnen (Strg+F)."""
        browser_bedienung.hand(self.win).find()

    def focus(self):
        """Die Tastatur gehört der Seite."""
        browser_bedienung.hand(self.win).focus()

    def asks(self, kind: str, text: str, preset: str):
        """Firefox zeigt ein Meldungsfenster der Seite."""
        agree = self.dialog(kind, text)
        if agree is not None:
            browser_bedienung.hand(self.win).answer(agree, preset)
            return
        with self.changed:
            self.asking = kind, text, preset
            self.changed.notify_all()

    def close_dialog(self, leaving: bool):
        """Ein Meldungsfenster, das seit vorhin offen ist, hielte jeden Befehl auf. leaving: Es kommt eine andere Seite."""
        kind, text, preset = self.asking
        if kind == "login" and not leaving:
            raise ToolError("Die Seite verlangt in einem Fenster Name und Passwort. Die gibt der Nutzer selbst ein – bitte "
                            "ihn mit browser_nutzer_fragen.")
        if kind in ("confirm", "prompt") and not leaving and not own_page(self.address):
            raise ToolError(f"Die Seite fragt den Nutzer gerade: „{text}“ – bitte ihn mit browser_nutzer_fragen zu "
                            "antworten.")
        self.asking = None
        browser_bedienung.hand(self.win).answer(not leaving and self.dialog(kind, text), preset)

    # ------------------------------------------------------------ Seite

    def js(self, code: str):
        return self.win.evaluate_js(code)

    def over_proxy(self) -> bool:
        """Kommt der Browser wirklich am Proxy an? Nur der antwortet unter dieser Adresse."""
        code, end = CHECK_JS % json.dumps(self.tabs.options["check"]), time.monotonic() + CHECK_TIMEOUT
        try:
            while (state := self.js(code)) == "wartet" and time.monotonic() < end:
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
        self.acts()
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
        """Wartet auf eine neu geladene Seite (die leere Startseite about:blank zählt nicht) oder statt ihrer auf eine
        Datei; mit opened auch nur, bis ein Tab dazukommt."""
        files = len(self.files)
        loaded = lambda: self.loads > since and self.url != "about:blank" or len(self.files) > files  # noqa: E731
        with self.changed:
            self.changed.wait_for(lambda: self.closed or self.asking or loaded()
                                  or opened is not None and len(self.opened) > opened, timeout)
            return loaded()

    def ready(self, timeout: float) -> bool:
        end = time.monotonic() + timeout
        while time.monotonic() < end and not self.closed:
            try:
                if self.js(READY_JS) and (self.js("location.href") or "") not in ("", "about:blank"):
                    return True
            except Exception:  # noqa: BLE001 – mitten im Wechsel der Seite
                pass
            time.sleep(0.25)
        return False

    def settle(self, timeout: float = SETTLE_TIMEOUT) -> bool:
        """Wartet, bis die Seite fertig geladen und eine Cookie-Meldung darauf abgelehnt ist."""
        ready = self.ready(timeout)
        if ready and self.tabs.script and not own_page(self.where()) and self.declined():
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

    # ------------------------------------------------------------ Ereignisse des Browsers

    def loaded(self, url: str, title: str):
        """Eine Seite ist fertig geladen."""
        with self.changed:
            self.title, self.address = title, url
            self.loads, self.url = self.loads + 1, url
            self.changed.notify_all()
        send(event="loaded", tab=self.number, url=url, title=title)

    def renamed(self, title: str, address: str):
        """Neuer Titel oder neue Adresse ohne neu geladene Seite."""
        if (title, address) != (self.title, self.address):
            self.title, self.address = title, address
            send(event="title", tab=self.number, url=address, title=title)


class Saving:
    """Eine Datei, die der Nutzer herunterlädt. cancel() bricht ab, der Stand geht an die Seitenleiste."""

    def __init__(self, number: int, path: str, cancel):
        self.number, self.path, self.cancel = number, path, cancel
        self.state, self.sent = "running", -PROGRESS

    def update(self, state: str, got: int = 0, total: int = 0, problem: str = ""):
        """state: running, done, failed oder canceled"""
        if state == "done" and got < total:  # die Verbindung riss ab, für den Browser ist die Datei trotzdem fertig
            state = "failed"
        if self.state == "running" and (state != "running" or time.monotonic() - self.sent >= PROGRESS):
            self.state, self.sent = state, time.monotonic()
            send(event="file", file=self.number, path=self.path, state=state, got=max(0, got), total=max(0, total),
                 problem=problem)


def own_page(url: str) -> bool:
    """Seite auf diesem PC?"""
    host = urlsplit(url).hostname or ""
    return host in ("localhost", "127.0.0.1", "::1") or host.endswith(".localhost")


def failure(error: Exception) -> dict:
    return {"ok": False, "error": str(error) if isinstance(error, ToolError) else f"{type(error).__name__}: {error}"}


class Tabs:
    """Alle Tabs und die Befehle an den Browser selbst."""

    send = staticmethod(send)

    def __init__(self, options: dict):
        self.options = options
        self.engine = None                # browser_firefox.Firefox bzw. browser_webkit.WebKit
        self.all: dict[int, Tab] = {}
        self.shown = 1                    # diesen Tab sieht der Nutzer
        self.numbers = itertools.count(1)
        self.known = {None}               # Websites, auf denen schon auf eine Cookie-Meldung gewartet wurde
        self.script = cookiehinweise.SCRIPT if options.get("decline") else ""
        self.proxy = options.get("proxy")
        self.saving: dict[int, Saving] = {}
        self.ready = self.quitting = False
        self._lock = threading.Lock()

    def scripts(self) -> list[str]:
        """Laufen auf jeder Seite zuerst."""
        return [script for script in (NO_WEBRTC_JS if self.proxy else "", ERRORS_JS, self.script) if script]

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

    def acting(self) -> Tab | None:
        """Der Tab, in dem das Modell gerade geklickt hat, sonst der sichtbare."""
        last = max(list(self.all.values()), key=lambda tab: tab.acted, default=None)
        return last if last and last.clicked() else self.find(None)

    def overview(self) -> list[dict]:
        return [{"tab": tab.number, "title": tab.title, "url": tab.address} for tab in list(self.all.values())]

    # ------------------------------------------------------------ Öffnen, zeigen, schließen

    def add(self, win, opener: Tab | None = None, front: bool = True) -> Tab:
        """Ein Tab ist aufgegangen. Den ersten meldet control(): Über Tor darf ihn vor der Prüfung niemand benutzen."""
        tab = Tab(self, win, opener)
        self.all[tab.number] = tab
        if self.ready:
            self.announce(tab, front)
        return tab

    def announce(self, tab: Tab, front: bool = True):
        opener = tab.opener
        send(event="tab", tab=tab.number, opener=opener.number if opener else None, front=front)
        if opener:
            with opener.changed:
                opener.opened.append(tab.number)
                opener.changed.notify_all()

    def show(self, tab: Tab):
        before, self.shown = self.all.get(self.shown), tab.number
        self.engine.show(tab, before)

    def selected(self, tab: Tab):
        """Firefox hat selbst gewechselt, etwa zu einem neuen Tab."""
        self.shown = tab.number
        if self.ready:
            send(event="selected", tab=tab.number)

    def close(self, tab: Tab):
        """Der letzte Tab bleibt und zeigt die Startseite."""
        if len(self.all) > 1 and not tab.closed:
            tab.win.destroy()
            self.gone(tab)
        elif not tab.closed:
            tab.home()

    def wanted(self, tab: Tab | None, url: str) -> bool:
        """Eine Seite will eine Datei speichern. Der Nutzer bekommt sie, das Modell nur ihre Adresse: Es lädt mit seinem
        eigenen Werkzeug, das vorher fragt."""
        if tab and tab.opener and tab.url in ("", "about:blank"):  # ging nur für die Datei auf
            threading.Timer(EMPTY_TAB, self.close, (tab,)).start()
            tab = tab.opener
        if tab and tab.busy():
            with tab.changed:
                tab.files.append(url[:2000])
                tab.changed.notify_all()
            return False
        return True

    def save(self, path: str, cancel) -> Saving:
        number = len(self.saving) + 1
        self.saving[number] = Saving(number, path, cancel)
        self.saving[number].update("running")
        return self.saving[number]

    def gone(self, tab: Tab):
        with self._lock:
            if self.all.pop(tab.number, None) is None:
                return
        tab.end()
        send(event="closed", tab=tab.number)

    # ------------------------------------------------------------ Befehle

    def control(self):
        """Befehle verteilen, bis Monhip den Browser beendet."""
        first = next(iter(self.all.values()))
        if self.proxy and not first.over_proxy():
            send(event="direct")
        else:
            self.ready = True
            self.announce(first)
            send(event="ready")
            self.listen()
        self.quitting = True
        for file in self.saving.values():
            if file.state == "running":
                file.cancel()  # sonst bliebe ein halber Download liegen
        self.engine.quit()

    def listen(self):
        for line in sys.stdin:
            try:
                cmd = json.loads(line)
            except ValueError:
                continue
            if cmd.get("op") == "quit":
                break
            tab = self.find(cmd.get("tab"))
            if tab and cmd.get("op") in ("open", "settle", "read", "back", "click", "type", "picture", "point", "input",
                                         "rest"):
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
        if op == "decline":  # gilt für neue Seiten bzw. Tabs
            self.script = cookiehinweise.SCRIPT if cmd.get("on") else ""
            self.engine.install()
            return {}
        if op == "hide":  # die Seitenleiste ist zu
            for each in list(self.all.values()):
                each.seen(False)
            return {}
        if op == "cancel":
            self.saving[cmd["file"]].cancel()
            return {}
        if op == "new":
            if len(self.all) >= self.options["limit"]:
                raise ToolError(f"Es sind schon {len(self.all)} Tabs offen – schließe erst einen.")
            return {"tab": self.engine.open(cmd.get("url")).number}
        if tab is None:
            raise ToolError(f"Tab {cmd.get('tab')} gibt es nicht (mehr).")
        if op == "show":
            self.show(tab)
        elif op == "close":
            self.close(tab)
        elif op == "find":
            tab.find()
        elif op == "focus":
            tab.focus()
        elif op != "tabs":
            raise ValueError(f"unbekannter Befehl {op!r}")
        return {"tabs": self.overview()}


def main():
    tabs = Tabs(json.loads(sys.argv[1]))
    if sys.platform == "win32":
        from browser_firefox import Firefox as Engine
    else:
        from browser_webkit import WebKit as Engine
    tabs.engine = Engine(tabs)
    tabs.engine.run()


if __name__ == "__main__":
    main()
