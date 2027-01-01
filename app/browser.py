"""Browser in der Seitenleiste – Nutzer und Modell teilen ihn: Das Modell liest, klickt und füllt aus, Anmeldungen
und Captchas erledigt der Nutzer (browser_nutzer_fragen). pywebview in eigenem Prozess (browser_host.py); unter
Windows liegen die Tabs in der Seitenleiste, unter Linux sind es Fenster daneben. Anmeldungen in DATA_DIR/browser.
Mit „Suchen über Tor“ geht er über tor.Proxy, mit eigenem Profil, das nichts behält."""

import importlib.util
import itertools
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

import plattform
import web
from fehler import ToolError
from i18n import tr

HOST = Path(__file__).with_name("browser_host.py")
STORAGE = plattform.DATA_DIR / "browser"   # Cookies und Anmeldungen
PACKAGE = "pywebview"
LINUX_PACKAGES = "python3-webview gir1.2-webkit2-4.1"  # Debian/Ubuntu: pywebview samt WebKitGTK aus dem System
TEXT_CHARS = 6000                          # so viel Seitentext je browser_lesen
MAX_ITEMS = 80                             # so viele Bedienelemente je browser_lesen
MAX_TABS = 12
EMBED = plattform.WINDOWS                  # unter Linux lässt sich das GTK-Fenster nicht in Tk setzen
CAN_TOR = not plattform.MAC                # unter macOS ginge er an Tor vorbei – dort nutzt ihn das Modell dann nicht


# ---------------------------------------------------------------- Verfügbar? Installieren

def available() -> bool:
    """pywebview für den Python, mit dem Monhip läuft, installiert? (ohne es hier zu laden)"""
    importlib.invalidate_caches()
    return importlib.util.find_spec("webview") is not None


def over_tor() -> bool:
    return CAN_TOR and web.tor_enabled()


def python_exe(console: bool = False) -> str:
    """Python für den Browser-Prozess (pythonw ohne Konsolenfenster) bzw. für pip (python)."""
    exe = Path(sys.executable)
    if plattform.WINDOWS:
        name = "python.exe" if console else "pythonw.exe"
        if exe.with_name(name).is_file():
            return str(exe.with_name(name))
    return str(exe)


def install_command() -> list[str]:
    """pip-Aufruf für pywebview in den Python von Monhip (--user, außer in einer virtuellen Umgebung)."""
    cmd = [python_exe(console=True), "-m", "pip", "install", "--disable-pip-version-check", "--upgrade", PACKAGE]
    if sys.prefix == sys.base_prefix and not os.access(sysconfig.get_paths()["purelib"], os.W_OK):
        cmd.insert(4, "--user")
    return cmd


def install(cancel: threading.Event | None = None) -> str:
    """Installiert pywebview (Netzwerk, im Thread aufrufen); unter Linux nur mit Hinweis auf die Paketverwaltung.
    → Ausgabe von pip; Fehler als ToolError."""
    if not plattform.WINDOWS:
        raise ToolError(tr('Bitte über die Paketverwaltung installieren: sudo apt install {0}', LINUX_PACKAGES))
    proc = plattform.popen(install_command(), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
    lines = []
    for raw in proc.stdout:
        lines.append(raw.decode("utf-8", "replace").rstrip())
        if cancel is not None and cancel.is_set():
            plattform.kill_tree(proc)
            raise ToolError(tr('Abgebrochen.'))
    proc.wait()
    if proc.returncode or not available():
        raise ToolError(tr('pywebview ließ sich nicht installieren:\n{0}', "\n".join(lines[-12:])))
    return "\n".join(lines)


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
        url = ("http://" if re.match(r"^(localhost|127\.0\.0\.1|\[::1\])([:/]|$)", url, re.I) else "https://") + url
    if over_tor() and web.is_local(host := urlsplit(url).hostname or ""):
        raise ToolError(f"Über Tor erreicht der Browser nur Seiten im Internet, nicht {host}.")
    return url


# ---------------------------------------------------------------- Startseite

START_HTML = r"""<!doctype html><html><head><meta charset="utf-8"><title>{title}</title><style>
html{{color-scheme:{scheme}}}
html,body{{height:100%;margin:0;background:{bg};color:{fg};font-family:"Segoe UI",system-ui,sans-serif}}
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
<script>addEventListener('load',()=>{{const image=new Image();  // erst danach: Solange Tor startet, kommt keine Antwort
image.onerror=()=>{{document.getElementById('off').hidden=false}};image.src='{check}tor';}});</script>"""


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


# ---------------------------------------------------------------- Prozess

class Host:
    """Der Browser-Prozess. request() wartet auf die Antwort (Hintergrund-Thread), tell() nicht; on_event bekommt tab,
    loaded, title, closed (je mit der Nummer tab), ready und exit aus dem Lese-Thread. proxy: tor.Proxy, geht er über
    Tor."""

    def __init__(self, on_event=None, proxy=None):
        self.on_event = on_event or (lambda msg: None)
        self.proxy = proxy
        self.problem = ""                 # warum er sich selbst beendet hat
        self.profile: str | None = None   # Ordner dieser Sitzung über Tor
        self.proc: subprocess.Popen | None = None
        self.ready = threading.Event()
        self._ids = itertools.count(1)
        self._waiting: dict[int, queue.Queue] = {}
        self._lock = threading.Lock()

    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self, colors: dict, size=(900, 800), pos=(0, 0), decline: bool = True, argv: list[str] | None = None):
        """Startet den Browser, falls er nicht läuft. colors: Palette für die Startseite, decline: Cookie-Meldungen
        ablehnen, argv nur für Tests."""
        if self.running():
            return
        STORAGE.mkdir(parents=True, exist_ok=True)
        self.write_start_page(colors)
        for old in STORAGE.glob("tor-*"):  # Profile früherer Sitzungen über Tor
            shutil.rmtree(old, ignore_errors=True)
        self.profile = tempfile.mkdtemp(prefix="tor-", dir=STORAGE) if self.proxy else None
        args = argv or [python_exe(), str(HOST), json.dumps({
            "storage": self.profile or str(STORAGE), "start": str(STORAGE / "start.html"), "embedded": EMBED,
            "size": [int(v) for v in size], "pos": [int(v) for v in pos], "decline": decline, "limit": MAX_TABS,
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
            elif msg.get("event") == "direct":
                self.problem = "Der Browser lässt sich hier nicht über Tor leiten und bleibt deshalb zu."
            self.on_event(msg)
        proc.stdout.close()
        with self._lock:  # Prozess beendet: Wartende bekommen einen Fehler
            waiting, self._waiting = self._waiting, {}
        for box in waiting.values():
            box.put({"ok": False, "error": "Der Browser wurde geschlossen."})
        self.ready.set()
        self.on_event({"event": "exit"})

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
            raise ToolError(self.problem or "Der Browser ist nicht geöffnet.")
        if not self.ready.wait(30) or self.problem or not self.running():
            raise ToolError(self.problem or "Der Browser startet nicht.")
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
                proc.wait(3)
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


# ---------------------------------------------------------------- Einbetten (Windows)

if plattform.WINDOWS:
    import ctypes
    from ctypes import wintypes

    _user32 = ctypes.windll.user32
    _user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
    _user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
    _user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
    _user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
    _user32.SetParent.argtypes = [wintypes.HWND, wintypes.HWND]
    _user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                     ctypes.c_int, wintypes.UINT]
    _user32.ShowWindowAsync.argtypes = [wintypes.HWND, ctypes.c_int]


def embed(hwnd: int | None, parent: int):
    """Fenster eines Tabs ohne Rahmen als Kind in parent (winfo_id eines Tk-Frames) setzen; sichtbar mit show."""
    if not plattform.WINDOWS or not hwnd:
        return
    GWL_STYLE, WS_CHILD, WS_POPUP, WS_CAPTION, WS_THICKFRAME = -16, 0x40000000, 0x80000000, 0x00C00000, 0x00040000
    GWL_EXSTYLE, WS_EX_NOACTIVATE = -20, 0x08000000  # ohne Fokus entstanden, ab jetzt soll er hinein
    style, extra = _user32.GetWindowLongPtrW(hwnd, GWL_STYLE), _user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
    _user32.SetWindowLongPtrW(hwnd, GWL_STYLE, (style & ~(WS_POPUP | WS_CAPTION | WS_THICKFRAME)) | WS_CHILD)
    _user32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, extra & ~WS_EX_NOACTIVATE)
    _user32.SetParent(hwnd, parent)


def fit(hwnd: int | None, width: int, height: int):
    """Größe der Seitenleiste übernehmen, über den anderen Tabs. Ohne zu warten: Eine hängende Seite soll Monhip nicht
    anhalten."""
    if plattform.WINDOWS and hwnd:
        SWP_NOACTIVATE, SWP_ASYNCWINDOWPOS = 0x0010, 0x4000
        _user32.SetWindowPos(hwnd, None, 0, 0, max(1, width), max(1, height), SWP_NOACTIVATE | SWP_ASYNCWINDOWPOS)


def show(hwnd: int | None, visible: bool = True):
    if plattform.WINDOWS and hwnd:
        _user32.ShowWindowAsync(hwnd, 8 if visible else 0)  # SW_SHOWNA: zeigen, ohne den Fokus zu nehmen
