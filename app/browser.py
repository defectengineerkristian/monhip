"""Browser in der Seitenleiste – Nutzer und Modell teilen ihn: Das Modell liest, klickt und füllt aus, Anmeldungen
und Captchas erledigt der Nutzer (browser_nutzer_fragen). Er läuft in eigenem Prozess (browser_host.py): unter Windows
das installierte Firefox mit eigenem Profil, mitten in der Seitenleiste, unter Linux Fenster daneben (pywebview).
Anmeldungen in DATA_DIR/browser. Mit „Suchen über Tor“ geht er über tor.Proxy, mit einem Profil, das nichts behält."""

import importlib.util
import itertools
import json
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

import plattform
import web
import webansicht
from fehler import ToolError
from i18n import tr

HOST = Path(__file__).with_name("browser_host.py")
STORAGE = plattform.DATA_DIR / "browser"   # Cookies und Anmeldungen
MIN_FIREFOX = 140
FIREFOX_PAGE = "https://www.mozilla.org/firefox/new/"
WEBVIEW = ("python3 -m pip install pywebview" if plattform.MAC else  # womit man pywebview installiert
           "sudo apt install python3-webview gir1.2-webkit2-4.1")
TEXT_CHARS = 6000                          # so viel Seitentext je browser_lesen
MAX_ITEMS = 80                             # so viele Bedienelemente je browser_lesen
MAX_TABS = 12
EMBED = plattform.WINDOWS                  # Firefox liegt in der Seitenleiste, das GTK-Fenster lässt sich nicht in Tk setzen
CAN_TOR = not plattform.MAC                # unter macOS ginge er an Tor vorbei – dort nutzt ihn das Modell dann nicht
CAN_SEE = not plattform.MAC                # Bild, Maus und Tastatur für das Modell (browser_bedienung.py)


# Warum sich der Browser selbst beendet hat, fürs Modell
PROBLEMS = {"direct": "Der Browser lässt sich hier nicht über Tor leiten und bleibt deshalb zu.",
            "failed": "Firefox startet nicht."}


# ---------------------------------------------------------------- Verfügbar?

def available() -> bool:
    """Ist der Browser da: unter Windows Firefox, sonst pywebview für den Python, mit dem Monhip läuft?"""
    if plattform.WINDOWS:
        return firefox() is not None
    importlib.invalidate_caches()
    return importlib.util.find_spec("webview") is not None


def firefox() -> Path | None:
    """Das installierte Firefox (Windows), wenn es neu genug ist."""
    exe = next((exe for kind, exe in webansicht.find_browsers() if kind == "firefox"), None)
    try:
        version = re.search(r"(?m)^Version=(\d+)", exe.with_name("application.ini").read_text("utf-8")) if exe else None
    except (OSError, ValueError):
        version = None
    return exe if version and int(version[1]) >= MIN_FIREFOX else None


def over_tor() -> bool:
    return CAN_TOR and web.tor_enabled()


def python_exe() -> str:
    """Python für den Browser-Prozess, unter Windows ohne Konsolenfenster"""
    windowless = Path(sys.executable).with_name("pythonw.exe")
    return str(windowless) if plattform.WINDOWS and windowless.is_file() else sys.executable


# ---------------------------------------------------------------- Adressen

def normalize_url(url: str) -> str:
    """„example.org“ → https://example.org; nur http(s) – keine Dateien, kein javascript: o. Ä."""
    url = (url or "").strip()
    if not url:
        raise ToolError("Keine Adresse angegeben.")
    if re.match(r"^[a-z][a-z0-9+.-]*:", url, re.I) and not re.match(r"^https?://", url, re.I):
        if not re.match(r"^[\w.-]+:\d+(/|$)", url):  # „localhost:8000“ ist eine Adresse, kein Schema
            raise ToolError(f"Nur http- und https-Adressen: {url}")
    if not re.match(r"^https?://", url, re.I):
        url = ("http://" if re.match(r"^(localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1\])([:/]|$)", url, re.I)
               else "https://") + url
    url = re.sub(r"^(https?://)0\.0\.0\.0(?=[:/]|$)", r"\g<1>127.0.0.1", url, flags=re.I)  # so nennen sich manche Server
    host = urlsplit(url).hostname or ""
    if over_tor() and web.is_local(host) and not web.is_own(host):
        raise ToolError(f"Über Tor erreicht der Browser nur Seiten im Internet und auf diesem PC, nicht {host}.")
    return url


def own_site(url: str | None) -> str:
    """„localhost:5173“ bei einer Seite auf diesem PC, sonst leer."""
    parts = urlsplit(url or "")
    return parts.netloc if web.is_own(parts.hostname or "") else ""


# Womit Befehle eine Seite in einem anderen Browser öffnen
OPENERS = {"start", "start-process", "saps", "explorer", "invoke-item", "ii", "open", "xdg-open", "gio", "kde-open",
           "sensible-browser", "x-www-browser", "www-browser", "wslview", "rundll32"}
BROWSERS = {"firefox", "firefox-esr", "librewolf", "chrome", "google-chrome", "google-chrome-stable", "chromium",
            "chromium-browser", "msedge", "microsoft-edge", "microsoft-edge-stable", "brave", "brave-browser", "opera",
            "vivaldi", "vivaldi-stable", "safari"}
SHELLS = {"cmd", "powershell", "pwsh", "bash", "sh", "sudo", "nohup", "setsid", "call", "exec", "env"}
PAGE = re.compile(r"(?i)^(microsoft-edge:)?(https?://|file:/|www\.|(localhost|127\.0\.0\.1)([:/]|$))|\.x?html?([?#].*)?$")


WORDS = re.compile(r"\"[^\"]*\"|'[^']*'|[^\s\"']+")


def opens_elsewhere(command: str) -> bool:
    """Öffnet dieser Befehl eine Seite in einem anderen Browser, z. B. start firefox http://localhost:8080?"""
    def program(word: str) -> str:
        return re.split(r"[\\/]", word)[-1].lower().lstrip("(@$").removesuffix(".exe")

    command = str(command)
    all_words = [w.strip("\"',()") for w in WORDS.findall(command)]
    if (re.search(r"(?i)(start-process|saps|start|&)\s+(-filepath\s+)?\(?[\"']?\$", command)  # $ff = "…\firefox.exe"; & $ff …
            and any(program(w) in BROWSERS for w in all_words) and any(PAGE.search(w) for w in all_words)):
        return "headless" not in command.lower()
    for part in re.split(r"[;|&\n]", command):
        found = [w for w in WORDS.findall(part) if w.strip("\"'")]
        words, quoted = [w.strip("\"'") for w in found], {w.strip("\"'") for w in found if w[0] in "\"'"}
        while words and (program(words[0]) in SHELLS or re.match(r"(/[a-z]|-\w+|\w+=.*)$", words[0], re.I)):
            words.pop(0)
        if not words:
            continue
        if " " in words[0] and opens_elsewhere(words[0]):  # cmd /c "start http://…"
            return True
        name, rest = program(words[0]), words[1:]
        pages = [w for w in rest if PAGE.search(w)]
        if any("headless" in w for w in rest):  # ohne Fenster, etwa für Tests
            continue
        if name in BROWSERS and pages or name in ("python", "python3", "py") and "webbrowser" in rest:
            return True
        targets = [w for w in rest if not re.match(r"(/[a-z]{1,6}|-[\w-]+)$", w, re.I)]
        opens = [w in pages or program(w) in BROWSERS for w in targets]
        if name in ("gio", "rundll32") or name == "start" and targets and targets[0] in quoted and not opens[0]:
            opens = opens[1:]  # „open“, eine DLL oder der Titel des neuen Fensters
        if name in OPENERS and pages and opens and opens[0]:
            return True
    return False


# ---------------------------------------------------------------- Startseite

START_HTML = r"""<!doctype html><html><head><meta charset="utf-8"><title>{title}</title><style>
html{{color-scheme:{scheme}}}
html,body{{height:100%;margin:0;background:{bg};color:{fg};font-family:system-ui,sans-serif}}
main{{max-width:540px;margin:0 auto;padding:16vh 24px 0}}
h1{{font-weight:600;font-size:22px;margin:0 0 18px}}
form{{display:flex;gap:8px}}
input{{flex:1;padding:10px 12px;border-radius:8px;border:1px solid {border};background:{surface};color:{fg};
font-size:15px;outline:none}}
input:focus{{border-color:{accent}}}
button{{padding:10px 18px;border:0;border-radius:8px;background:{accent};color:{accent_fg};font-weight:600;
font-size:14px;cursor:pointer}}
p{{color:{muted};font-size:14px;line-height:1.55;margin-top:22px}}
</style></head><body><main><h1>{title}</h1>
<form onsubmit="var q=document.getElementById('q').value.trim();if(q){{location.href=
/^[\w-]+(\.[\w-]+)+([/:?#]|$)/.test(q)&&q.indexOf(' ')<0?'https://'+q.replace(/^https?:\/\//,''):
'{search}'+encodeURIComponent(q);}}return false;">
<input id="q" autofocus placeholder="{placeholder}"><button>{go}</button></form>
<p>{hint}</p>{tor}</main></body></html>"""
TOR_HTML = """<p>{hint}</p><p id="off" hidden style="color:{fg}">{off}</p>
<script>fetch('{check}tor').then(answer=>{{if(!answer.ok)throw 0}}).catch(()=>{{
document.getElementById('off').hidden=false}});</script>"""


def start_page(colors: dict, proxy=None) -> str:
    """Startseite im Design von Monhip (colors: Palette aus themes.THEMES); proxy: tor.Proxy, geht er über Tor."""
    esc = lambda t: t.replace("&", "&amp;").replace("<", "&lt;").replace('"', "&quot;")  # noqa: E731
    tor = TOR_HTML.format(check=proxy.check, fg=colors["fg"], hint=esc(tr(
        'Dieser Browser geht gerade über Tor: Websites sehen deine IP-Adresse nicht, manche sperren Tor aber. '
        'Anmeldungen und Cookies vergisst er, sobald Monhip endet.')), off=esc(tr(
            'Tor läuft gerade nicht, deshalb lädt hier keine Seite. In den Einstellungen unter „Werkzeuge“ startet es '
            'der Knopf „Erneut prüfen“.'))) if proxy else ""
    return START_HTML.format(
        title=esc(tr('Browser')), placeholder=esc(tr('Suchen oder Adresse eingeben')), go=esc(tr('Los')), tor=tor,
        search="https://duckduckgo.com/?q=" if proxy else "https://www.google.com/search?q=",  # Google sperrt Tor
        hint=esc(tr('Das Modell benutzt diesen Browser gerade nicht: Er geht direkt ins Netz, eingestellt ist aber die '
                    'Suche über Tor. Ändern kannst du das in den Einstellungen unter „Werkzeuge“ bei „Suchen über“.')
                 if web.tor_enabled() and not proxy else
                 tr('Das Modell kann hier Seiten öffnen, lesen und bedienen – frag im Chat zum Beispiel „Googel '
                    'nach …“ oder „Öffne …“. Anmeldungen und Captchas erledigst du selbst, danach oben '
                    '„Fertig – weiter“.')),
        scheme="dark" if colors["dark"] else "light",
        **{k: colors[k] for k in ("bg", "fg", "muted", "border", "surface", "accent", "accent_fg")})


# ---------------------------------------------------------------- Seite fürs Modell

KINDS = {"link": "Link", "button": "Knopf", "field": "Eingabefeld", "select": "Auswahl", "checkbox": "Kästchen",
         "radio": "Option", "password": "Passwortfeld"}


def tab_name(tab: dict) -> str:
    name = tab.get("title") or re.sub(r"^https?://(www\.)?", "", tab.get("url") or "").replace("about:blank", "") or "leer"
    return name if len(name) <= 60 else name[:59] + "…"


def tab_list(tabs: list[dict], current: int | None = None) -> str:
    """Offene Tabs für das Modell; ihre Nummern bleiben, solange sie offen sind."""
    return "Offene Tabs: " + ", ".join(f"{t['tab']} „{tab_name(t)}“" + (" (dieser)" if t["tab"] == current else "")
                                       for t in tabs)


def page_text(page: dict, start: int = 0, chars: int = TEXT_CHARS, items: int = MAX_ITEMS) -> str:
    """Seite (READ_JS) als Text für das Modell: Titel, Adresse, Text ab start und nummerierte Bedienelemente – mit
    Hinweis, wenn der Nutzer etwas tun muss, und den offenen Tabs, wenn es mehrere sind."""
    text = re.sub(r"\n{3,}", "\n\n", (page.get("text") or "").strip())
    start = max(0, min(int(start), len(text)))
    part = text[start:start + chars]
    tabs = page.get("tabs") or []
    lines = [tab_list(tabs, page.get("tab"))] if len(tabs) > 1 else []
    lines += [f"Seite: {page.get('title') or '(ohne Titel)'}", f"Adresse: {page.get('url') or ''}", ""]
    lines.append(part if part else "(kein Text)")
    if start + chars < len(text):
        lines.append(f"…(weiter mit browser_lesen, start={start + chars}; insgesamt {len(text)} Zeichen)")
    controls = page.get("items") or []
    if controls and start == 0:
        lines += ["", "Bedienelemente (Nummer für browser_klicken bzw. browser_eingeben):"]
        for it in controls[:items]:
            kind = KINDS.get(it.get("kind"), "Element")
            desc = f"[{it.get('nr')}] {kind}"
            if it.get("label"):
                desc += f": {it['label']}"
            if it.get("kind") == "password":
                desc += " – gibt der Nutzer selbst ein"
            elif it.get("value"):
                desc += f" (Inhalt: {it['value']})"
            if it.get("checked") is not None:
                desc += " (an)" if it["checked"] else " (aus)"
            lines.append(desc)
        if len(controls) > items:
            lines.append(f"…und {len(controls) - items} weitere")
    if page.get("wall"):
        lines += ["", "Hinweis: Diese Seite verlangt, Cookies zuzustimmen oder ein Abo abzuschließen. Stimme nicht zu, "
                      "sondern nimm eine andere Quelle oder lass den Nutzer mit browser_nutzer_fragen entscheiden."]
    need = []
    if page.get("password"):
        need.append("ein Passwortfeld")
    if page.get("captcha"):
        need.append("ein Captcha")
    if need:
        lines += ["", f"Hinweis: Auf der Seite ist {' und '.join(need)}. Das erledigt der Nutzer selbst – bitte ihn "
                      "mit browser_nutzer_fragen darum und lies danach weiter."]
    return "\n".join(lines)


def picture_text(page: dict, full: bool) -> str:
    """Was auf einem Bild der Seite zu sehen ist (SIZE_JS)."""
    top, height, total, shown = (int(page.get(key) or 0) for key in ("top", "height", "total", "shown"))
    text = f"Bild der Seite „{page.get('title') or '(ohne Titel)'}“ ({page.get('url') or ''}) angehängt"
    if full:
        cut = f", gezeigt sind die ersten {shown}" if shown < total else ""
        return f"{text}: die ganze Seite, {total} Pixel hoch{cut}. Zum Klicken erst ein Bild des sichtbaren Teils aufnehmen."
    part = f": zu sehen sind die Pixel {top} bis {top + height} von {total}" if total > height + 2 else ""
    return f"{text}{part}. Klickstellen relativ zum Bild angeben (x, y von 0 bis 1000)."


def news_text(messages: list[str], errors: list[str], files: list[str] = ()) -> str:
    """Meldungsfenster, Fehler und angebotene Dateien der Seite, die es seit dem letzten Werkzeug gab."""
    parts = [f"{title}:\n" + "\n".join(f"- {line}" for line in lines) for title, lines in (
        ("Meldungsfenster der Seite", messages), ("JavaScript-Fehler der Seite", errors),
        ("Die Seite bietet eine Datei zum Herunterladen an, gespeichert ist sie nicht. Die Adresse ist", files)) if lines]
    return "".join("\n\n" + part for part in parts)


# ---------------------------------------------------------------- Prozess

class Host:
    """Der Browser-Prozess. request() wartet auf die Antwort (Hintergrund-Thread), tell() nicht; on_event bekommt aus dem
    Lese-Thread tab, loaded, title, closed (je mit der Nummer tab), file (Stand eines Downloads), ready und exit, von
    Firefox auch window, selected, address und failed. proxy: tor.Proxy, geht er über Tor."""
    prefs: dict = {}  # weitere Einstellungen für Firefox, nur für Tests

    def __init__(self, on_event=None, proxy=None):
        self.on_event = on_event or (lambda msg: None)
        self.proxy = proxy
        self.problem = ""                 # Schlüssel aus PROBLEMS
        self.profile: str | None = None   # Ordner dieser Sitzung über Tor
        self.proc: subprocess.Popen | None = None
        self.ready = threading.Event()
        self._ids = itertools.count(1)
        self._waiting: dict[int, queue.Queue] = {}
        self._lock = threading.Lock()

    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self, colors: dict, size=(900, 800), pos=(0, 0), decline: bool = True, view: int | None = None,
              argv: list[str] | None = None):
        """Startet den Browser, falls er nicht läuft. colors: Palette für die Startseite, size und pos: Fenster unter
        Linux, decline: Cookie-Meldungen ablehnen, view: winfo_id() der Fläche für Firefox, argv nur für Tests."""
        if self.running():
            return
        STORAGE.mkdir(parents=True, exist_ok=True)
        self.write_start_page(colors)
        for old in STORAGE.glob("tor-*"):  # Profile früherer Sitzungen über Tor
            shutil.rmtree(old, ignore_errors=True)
        self.profile = tempfile.mkdtemp(prefix="tor-", dir=STORAGE) if self.proxy else None
        args = argv or [python_exe(), str(HOST), json.dumps({
            "storage": self.profile or str(STORAGE / "firefox" if plattform.WINDOWS else STORAGE),
            "start": str(STORAGE / "start.html"), "size": [int(v) for v in size], "pos": [int(v) for v in pos],
            "decline": decline, "limit": MAX_TABS, "downloads": str(plattform.downloads_dir()),
            **({"firefox": str(firefox()), "view": view, "prefs": self.prefs} if plattform.WINDOWS else {}),
            **({"proxy": self.proxy.port, "check": self.proxy.check} if self.proxy else {})})]
        self.ready.clear()
        self.problem = ""
        self.proc = plattform.popen(args, bound=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, cwd=str(HOST.parent))
        threading.Thread(target=self._read, args=(self.proc,), daemon=True).start()

    def _read(self, proc):
        for raw in proc.stdout:
            try:
                msg = json.loads(raw.decode("utf-8", "replace"))
            except ValueError:
                continue
            if "id" in msg:
                with self._lock:
                    box = self._waiting.pop(msg["id"], None)
                if box:
                    box.put(msg)
                continue
            if msg.get("event") == "ready":
                self.ready.set()
            elif msg.get("event") in PROBLEMS:
                self.problem = msg["event"]
            self.on_event(msg)
        proc.stdout.close()
        with self._lock:  # Prozess beendet: Wartende bekommen einen Fehler
            waiting, self._waiting = self._waiting, {}
        for box in waiting.values():
            box.put({"ok": False, "error": "Der Browser wurde geschlossen."})
        self.ready.set()
        self.on_event({"event": "exit"})

    def allow(self, url: str):
        """Diese Seite auf diesem PC soll er auch laden, wenn er sonst nur über Tor geht."""
        if self.proxy and own_site(url):
            parts = urlsplit(url)
            self.proxy.own.add(parts.port or (443 if parts.scheme == "https" else 80))

    def write_start_page(self, colors: dict):
        """Startseite für neue Tabs, im Design von Monhip."""
        if STORAGE.is_dir():
            (STORAGE / "start.html").write_text(start_page(colors, self.proxy), encoding="utf-8")

    def tell(self, op: str, **args):
        """Befehl ohne Antwort; startet der Browser noch, führt er ihn danach aus."""
        if self.running():
            try:
                self._write({"op": op, **args})
            except OSError:
                pass

    def _write(self, cmd: dict):
        with self._lock:
            self.proc.stdin.write((json.dumps(cmd) + "\n").encode("utf-8"))
            self.proc.stdin.flush()

    def request(self, op: str, timeout: float = 45, stop: threading.Event | None = None, **args):
        """Befehl ausführen und auf die Antwort warten – höchstens timeout Sekunden oder bis stop gesetzt ist."""
        if not self.running():
            raise ToolError(PROBLEMS.get(self.problem, "Der Browser ist nicht geöffnet."))
        if not self.ready.wait(45) or self.problem or not self.running():
            raise ToolError(PROBLEMS.get(self.problem, "Der Browser startet nicht."))
        rid, box = next(self._ids), queue.Queue()
        with self._lock:
            self._waiting[rid] = box
        try:
            self._write({"id": rid, "op": op, **args})
        except OSError:
            with self._lock:
                self._waiting.pop(rid, None)
            raise ToolError("Der Browser wurde geschlossen.") from None
        msg, end = None, time.monotonic() + timeout
        while msg is None:
            try:
                msg = box.get(timeout=max(0.01, min(0.2, end - time.monotonic())))
            except queue.Empty:
                stopped = stop is not None and stop.is_set()
                if stopped or time.monotonic() >= end:
                    with self._lock:
                        self._waiting.pop(rid, None)
                    raise ToolError("Abgebrochen." if stopped else "Der Browser antwortet nicht.") from None
        if not msg.get("ok"):
            raise ToolError(msg.get("error") or "Fehler im Browser.")
        return msg.get("data")

    def stop(self):
        proc = self.proc
        if proc and proc.poll() is None:
            try:
                proc.stdin.write(b'{"op": "quit"}\n')
                proc.stdin.flush()
                proc.wait(6)
            except (OSError, subprocess.TimeoutExpired):
                plattform.kill_tree(proc)
        if proc:
            try:
                proc.stdin.close()
            except OSError:
                pass
        if self.profile:  # was noch gesperrt ist, geht beim nächsten Start
            shutil.rmtree(self.profile, ignore_errors=True)
        self.proc = None


# ---------------------------------------------------------------- Firefox in der Seitenleiste (Windows)

if plattform.WINDOWS:
    import ctypes
    from ctypes import wintypes

    _user32 = ctypes.WinDLL("user32")
    _user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, *[ctypes.c_int] * 4, wintypes.UINT]
    _user32.GetWindowRect.argtypes = _user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    _user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]


def fit(hwnd: int | None, width: int, height: int):
    """Firefox füllt die Fläche in der Seitenleiste; den Rand, den sein Fenster für sich behält, sieht man nicht. Ohne zu
    warten: Eine hängende Seite soll Monhip nicht anhalten."""
    if not plattform.WINDOWS or not hwnd:
        return
    outer, inner, corner = wintypes.RECT(), wintypes.RECT(), wintypes.POINT(0, 0)
    _user32.GetWindowRect(hwnd, ctypes.byref(outer))
    _user32.GetClientRect(hwnd, ctypes.byref(inner))
    _user32.ClientToScreen(hwnd, ctypes.byref(corner))
    more = outer.right - outer.left - inner.right, outer.bottom - outer.top - inner.bottom
    SWP_NOACTIVATE, SWP_ASYNCWINDOWPOS = 0x0010, 0x4000
    _user32.SetWindowPos(hwnd, None, outer.left - corner.x, outer.top - corner.y, max(1, width) + more[0],
                         max(1, height) + more[1], SWP_NOACTIVATE | SWP_ASYNCWINDOWPOS)
