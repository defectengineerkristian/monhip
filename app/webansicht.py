"""Eigene Webseiten ansehen (Werkzeug webseite_ansehen): Ein Browser ohne Fenster und mit leerem Profil öffnet die Seite
in PC- und Handybreite. Zurück kommen Bilder, JavaScript-Fehler und fehlende Dateien. Chromium-Browser (Edge, Chrome …)
steuert das DevTools-Protokoll, Firefox WebDriver BiDi.

Eine HTML-Datei liefert dafür ein kleiner Server auf 127.0.0.1 aus, nur aus dem freigegebenen Ordner: Über file:// könnte
die Seite jede Datei des Rechners einbinden."""

import base64
import json
import mimetypes
import os
import re
import secrets
import shutil
import socket
import subprocess
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

import images
import plattform
from fehler import ToolError
from web_socket import WebSocket

# Ansicht → Name, Breite, Höhe, Pixel je Punkt
VIEWS = {"pc": ("PC", 1280, 800, 1), "handy": ("Handy", 390, 844, 1.5)}
START_WITHIN = 25     # Sekunden, bis der Browser bereit ist
LOAD_WITHIN = 30      # … und die Seite geladen (Entwicklungsserver übersetzen erst beim ersten Aufruf)
QUIET = 0.6           # so lange ohne neue Anfrage gilt sie als fertig …
QUIET_WITHIN = 5      # … höchstens so lange nach dem Laden
SETTLE = 0.6          # für Einblendungen
MAX_MESSAGE = 80_000_000
MAX_LINES = 12        # Fehler bzw. Konsolenzeilen
TEXT_CHARS = 3000     # sichtbarer Text ohne Bildverständnis
PAGES = (".html", ".htm", ".xhtml", ".svg")
CHROMIUM = ("Google/Chrome/Application/chrome.exe", "Microsoft/Edge/Application/msedge.exe",
            "BraveSoftware/Brave-Browser/Application/brave.exe", "Chromium/Application/chrome.exe",
            "Vivaldi/Application/vivaldi.exe")
CHROMIUM_NAMES = ("google-chrome-stable", "google-chrome", "chromium", "chromium-browser", "microsoft-edge-stable",
                  "microsoft-edge", "brave-browser", "vivaldi-stable")
# Womit sich der Browser von selbst beim Hersteller meldet – das bleibt aus
CHROMIUM_CALLS = ("edge.microsoft.com", "*.bing.com", "*.office.com", "*.msn.com", "*.edge.skype.com",
                  "*.rewardsplatform.microsoft.com", "*.events.data.microsoft.com", "*.smartscreen.microsoft.com",
                  "*.cdp.microsoft.com", "update.googleapis.com", "clients*.google.com", "android.clients.google.com",
                  "mtalk.google.com", "optimizationguide-pa.googleapis.com",
                  "safebrowsing*.googleapis.com", "content-autofill.googleapis.com", "*.gvt1.com", "*.brave.com",
                  "*.vivaldi.com")
FIREFOX_CALLS = ("firefox.settings.services.mozilla.com", "firefox-settings-attachments.cdn.mozilla.net",
                 "content-signature-2.cdn.mozilla.net", "detectportal.firefox.com", "contile.services.mozilla.com",
                 "location.services.mozilla.com", "normandy.cdn.mozilla.net", "classify-client.services.mozilla.com",
                 "push.services.mozilla.com", "aus5.mozilla.org", "ads.mozilla.org", "merino.services.mozilla.com",
                 "incoming.telemetry.mozilla.org", "safebrowsing.googleapis.com", "shavar.services.mozilla.com",
                 "services.addons.mozilla.org", "versioncheck-bg.addons.mozilla.org", "archive.mozilla.org")
MAC_APPS = ("Google Chrome", "Microsoft Edge", "Brave Browser", "Chromium", "Vivaldi")
MISSING = ("Dafür braucht es einen Browser, der ohne Fenster laufen kann: Edge, Chrome, Chromium, Brave oder Firefox – "
           "hier ist keiner installiert. Der Nutzer kann einen installieren"
           + (" (z. B. sudo apt install chromium)." if plattform.LINUX else "."))

# Ganze Seite: einmal durchscrollen, damit Inhalte erscheinen, die erst beim Hinscrollen geladen werden
SCROLL = """(async () => { const h = innerHeight; for (let y = 0; y < Math.min(document.documentElement.scrollHeight, 20000);
y += h) { scrollTo(0, y); await new Promise(r => setTimeout(r, 60)); } scrollTo(0, 0); })()"""
MEASURE = """JSON.stringify((() => { const d = document.documentElement, b = document.body || d, wide = [];
if (d.scrollWidth > %(width)d + 1) for (const e of b.querySelectorAll("*")) { const r = e.getBoundingClientRect();
if (r.height && r.right > %(width)d + 1 && ![...e.children].some(c => c.getBoundingClientRect().right > %(width)d + 1))
wide.push([Math.round(r.width), e.tagName.toLowerCase() + (e.id ? "#" + e.id : e.classList[0] ? "." + e.classList[0] : "")]); }
return {title: document.title, url: location.href, width: d.scrollWidth, height: Math.max(d.scrollHeight, b.scrollHeight), wide: wide.sort((a, b) =>
b[0] - a[0]).slice(0, 3), viewport: !!document.querySelector("meta[name=viewport]"), text: (b.innerText || "").slice(0, %(text)d)};
})())"""


# ---------------------------------------------------------------- Browser finden

def find_browsers() -> list[tuple[str, Path]]:
    """[("chromium" | "firefox", Programm), …] – Chromium zuerst, es stellt ein Handy genauer nach."""
    if plattform.WINDOWS:
        bases = [Path(b) for b in dict.fromkeys(os.environ.get(k) for k in (
            "ProgramFiles", "ProgramW6432", "ProgramFiles(x86)", "LOCALAPPDATA")) if b]
        found = [b / rel for rel in CHROMIUM for b in bases]
        for b in bases:  # ohne sichtbares Edge: der Kern, den auch WebView2 benutzt
            cores = [p for p in (b / "Microsoft/EdgeCore").glob("*/msedge.exe") if re.match(r"[\d.]+$", p.parent.name)]
            found += sorted(cores, key=lambda p: [int(n) for n in p.parent.name.split(".") if n], reverse=True)
        firefox = [b / "Mozilla Firefox/firefox.exe" for b in bases]
    elif plattform.MAC:
        bases = [Path("/Applications"), Path.home() / "Applications"]
        found = [b / f"{name}.app/Contents/MacOS/{name}" for name in MAC_APPS for b in bases]
        firefox = [b / "Firefox.app/Contents/MacOS/firefox" for b in bases]
    else:
        found = [Path(p) for p in map(shutil.which, CHROMIUM_NAMES) if p]
        firefox = [Path(p) for p in map(shutil.which, ("firefox", "firefox-esr")) if p]
    out = {}
    for kind, paths in (("chromium", found), ("firefox", firefox)):
        for path in paths:
            if path.name not in out and path.is_file():
                out[path.name] = kind, path
    return list(out.values())


def _profile_base(exe: Path) -> Path:
    """Ordner für das leere Profil. Browser aus einem Snap (Ubuntu) dürfen nur in ihren eigenen."""
    images.TEMP_DIR.mkdir(parents=True, exist_ok=True)
    if not plattform.LINUX:
        return images.TEMP_DIR
    try:
        with open(exe, "rb") as f:
            script = f.read(4096)
    except OSError:
        script = b""
    snap = re.search(rb"/snap/bin/([\w.-]+)", str(exe).encode() + b"\n" + (script if script[:2] == b"#!" else b""))
    if not snap:
        return images.TEMP_DIR
    base = Path.home() / "snap" / snap[1].decode().split(".")[0] / "common"
    base.mkdir(parents=True, exist_ok=True)
    return base


# ---------------------------------------------------------------- HTML-Dateien ausliefern

class _Files(ThreadingHTTPServer):
    """Liefert Dateien unter root aus; der zufällige Anfang der Adressen hält andere Programme fern. blocked: was beim
    Öffnen per Doppelklick (file://) nicht geladen würde."""
    daemon_threads = True

    def __init__(self, root: Path):
        super().__init__(("127.0.0.1", 0), _FilesHandler)
        self.root, self.prefix, self.blocked = root.resolve(), f"/{secrets.token_urlsafe(9)}/", []
        self.base = f"http://127.0.0.1:{self.server_port}"
        threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True).start()

    def url(self, path: Path) -> str:
        return self.base + self.prefix + quote(path.resolve().relative_to(self.root).as_posix())

    def file(self, target: str) -> Path | None:
        path = urlsplit(target).path
        if not path.startswith(self.prefix):
            return None
        try:
            found = (self.root / unquote(path[len(self.prefix):])).resolve()
        except (OSError, ValueError):
            return None
        return found if found.is_file() and self.root in found.parents else None

    def close(self):
        self.shutdown()
        self.server_close()


class _FilesHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        srv, found = self.server, None
        if self.headers.get("Host") == f"127.0.0.1:{srv.server_port}":
            found = srv.file(self.path)
        if found is None:
            return self.send_error(404)
        if self.headers.get("Sec-Fetch-Mode") == "cors" and self.headers.get("Sec-Fetch-Dest") != "font":
            srv.blocked.append(found.name)
        kind = {".js": "text/javascript", ".mjs": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml",
                ".json": "application/json", ".wasm": "application/wasm"}.get(
            found.suffix.lower()) or mimetypes.guess_type(found.name)[0] or "application/octet-stream"
        try:
            with open(found, "rb") as f:
                self.send_response(200)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(os.fstat(f.fileno()).st_size))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                shutil.copyfileobj(f, self.wfile)
        except OSError:
            pass


# ---------------------------------------------------------------- Browser steuern

class _Browser:
    """Gemeinsames beider Protokolle. network: direct | tor:<Port> | off (dann nur Adressen auf diesem PC)."""
    ready_file = close_method = ""
    zooms = False  # verkleinert die Handyansicht, bis zu breiter Inhalt hineinpasst (wie ein echtes Handy)

    def __init__(self, exe: Path, network: str, stop: threading.Event | None):
        self.exe, self.stop, self._nr = exe, stop, 0
        self.messages: list[tuple[str, str, str]] = []  # (Art, Text, Ort) – Art: fehler, warnung, konsole, datei, dialog
        self.loaded = False
        self.last_request = 0.0
        self.wire = None
        self.profile = Path(tempfile.mkdtemp(prefix="webseite-", dir=_profile_base(exe)))
        try:
            self.prepare(network)
            self.proc = plattform.popen([str(exe), *self.arguments(network)], bound=True, group=not plattform.WINDOWS,
                                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except BaseException:
            shutil.rmtree(self.profile, ignore_errors=True)
            raise
        try:
            self.wire = self.connect(self._wait_ready())
            self.begin()
        except BaseException:
            self.close()
            raise

    def prepare(self, network: str):
        pass

    def _check_stop(self):
        if self.stop is not None and self.stop.is_set():
            raise ToolError("Abgebrochen – vom Nutzer gestoppt.")

    def _wait_ready(self) -> str:
        """Der Browser schreibt seine Adresse in eine Datei des Profils."""
        end, path = time.monotonic() + START_WITHIN, self.profile / self.ready_file
        while time.monotonic() < end:
            self._check_stop()
            try:
                text = path.read_text(encoding="utf-8").strip()
            except OSError:
                text = ""
            if text and self.complete(text):
                return text
            if self.proc.poll() not in (None, 0):
                break
            time.sleep(0.05)
        raise ToolError(f"Der Browser ließ sich nicht ohne Fenster starten: {self.exe}")

    def call(self, method: str, params: dict | None = None, wait: float = 20, **extra) -> dict:
        self._nr += 1
        me, end = self._nr, time.monotonic() + wait
        self.wire.send({"id": me, "method": method, "params": params or {}, **extra})
        while time.monotonic() < end:
            self._check_stop()
            answer = self.wire.read(0.2)
            if answer is None:
                continue
            if answer.get("id") == me:
                if answer.get("error"):
                    error = answer["error"]
                    raise ToolError(f"Der Browser meldet: {error.get('message') if isinstance(error, dict) else answer.get('message') or error}")
                return answer.get("result") or {}
            self.event(answer)
        raise ToolError("Der Browser antwortet nicht mehr.")

    def post(self, method: str, params: dict, **extra):
        """Ohne auf die Antwort zu warten (aus event heraus)."""
        self._nr += 1
        self.wire.send({"id": self._nr, "method": method, "params": params, **extra})

    def listen(self, secs: float):
        end = time.monotonic() + secs
        while (left := end - time.monotonic()) > 0:
            self._check_stop()
            message = self.wire.read(min(left, 0.2))
            if message:
                self.event(message)

    def add(self, kind: str, text: str, where: str = ""):
        self.messages.append((kind, " ".join(str(text).split())[:400], where))

    def open(self, url: str) -> bool:
        """Seite laden und warten, bis nichts mehr nachkommt; False, wenn sie nach LOAD_WITHIN noch lädt."""
        self.loaded = False
        self.navigate(url)
        end = time.monotonic() + LOAD_WITHIN
        while not self.loaded and time.monotonic() < end:
            self.listen(0.1)
        done, end = self.loaded, time.monotonic() + QUIET_WITHIN
        while time.monotonic() < end and time.monotonic() - self.last_request < QUIET:
            self.listen(0.1)
        self.listen(SETTLE)
        return done

    def close(self):
        if self.wire:
            try:
                self.wire.send({"id": 0, "method": self.close_method, "params": {}})
            except OSError:
                pass
            self.wire.close()
        try:
            self.proc.wait(2)
        except subprocess.TimeoutExpired:
            pass
        if self.proc.poll() is None or not plattform.WINDOWS:
            plattform.kill_tree(self.proc)
        for _ in range(20):  # Windows gibt die Dateien erst nach und nach frei
            shutil.rmtree(self.profile, ignore_errors=True)
            if not self.profile.exists():
                break
            time.sleep(0.1)


class Chromium(_Browser):
    ready_file, close_method, zooms = "DevToolsActivePort", "Browser.close", True

    def arguments(self, network: str) -> list[str]:
        args = ["--headless=new", "--remote-debugging-port=0", f"--user-data-dir={self.profile}", "--no-first-run",
                "--no-default-browser-check", "--disable-extensions", "--disable-sync", "--disable-component-update",
                "--disable-background-networking", "--disable-domain-reliability", "--no-pings", "--mute-audio",
                "--hide-scrollbars", "--disable-gpu", "--enable-unsafe-swiftshader"]  # Grafikkarte bleibt dem Modell
        names = [f"MAP {host} ~NOTFOUND" for host in CHROMIUM_CALLS]
        if network != "direct":  # Adressen auf diesem PC gehen immer am Proxy vorbei, CHROMIUM_CALLS dann ins Leere
            proxy = f"socks5://127.0.0.1:{network[4:]}" if network.startswith("tor:") else "http://127.0.0.1:9"
            args += [f"--proxy-server={proxy}", f"--proxy-bypass-list={';'.join(CHROMIUM_CALLS)}",
                     "--webrtc-ip-handling-policy=disable_non_proxied_udp",  # ältere Fassungen: mit „force“
                     "--force-webrtc-ip-handling-policy=disable_non_proxied_udp"]
            names = ["MAP * ~NOTFOUND", "EXCLUDE localhost", "EXCLUDE *.localhost", "EXCLUDE 127.0.0.1"]
        return args + ["--host-resolver-rules=" + " , ".join(names), "about:blank"]

    @staticmethod
    def complete(text: str) -> bool:
        return "\n" in text

    def connect(self, text: str) -> WebSocket:
        port, path = text.split("\n")[:2]
        return WebSocket("127.0.0.1", int(port), path.strip(), limit=MAX_MESSAGE)

    def begin(self):
        page = self.call("Target.createTarget", {"url": "about:blank"})["targetId"]
        self.session = self.call("Target.attachToTarget", {"targetId": page, "flatten": True})["sessionId"]
        for domain in ("Page", "Runtime", "Log", "Network"):
            self.page(f"{domain}.enable")

    def page(self, method: str, params: dict | None = None, wait: float = 20) -> dict:
        return self.call(method, params, wait, sessionId=self.session)

    def event(self, message: dict):
        method, p = message.get("method"), message.get("params") or {}
        if message.get("sessionId") != getattr(self, "session", None):
            return
        if method == "Network.requestWillBeSent":
            self.last_request = time.monotonic()
        elif method == "Page.loadEventFired":
            self.loaded = True
        elif method == "Page.javascriptDialogOpening":
            self.add("dialog", f"{p.get('type')}: {p.get('message')}")
            self.post("Page.handleJavaScriptDialog", {"accept": True}, sessionId=self.session)
        elif method == "Runtime.exceptionThrown":
            d = p.get("exceptionDetails") or {}
            text = (d.get("exception") or {}).get("description") or d.get("text") or "Fehler"
            self.add("fehler", text.split("\n")[0], _place(d.get("url"), d.get("lineNumber"), d.get("columnNumber")))
        elif method == "Runtime.consoleAPICalled":
            kind = {"error": "fehler", "assert": "fehler", "warning": "warnung"}.get(p.get("type"), "konsole")
            frame = ((p.get("stackTrace") or {}).get("callFrames") or [{}])[0]
            self.add(kind, " ".join(self._value(a) for a in p.get("args") or []),
                     _place(frame.get("url"), frame.get("lineNumber"), frame.get("columnNumber")))
        elif method == "Log.entryAdded":
            e = p.get("entry") or {}
            if e.get("source") == "network" and e.get("level") == "error":
                self.add("datei", _network_text(e.get("text") or ""), str(e.get("url") or ""))
            elif e.get("level") in ("error", "warning"):
                self.add("fehler" if e["level"] == "error" else "warnung", e.get("text") or "",
                         _place(e.get("url"), e.get("lineNumber"), None))

    @staticmethod
    def _value(arg: dict) -> str:
        preview = arg.get("preview")
        if preview and preview.get("properties") is not None and arg.get("subtype") != "error":
            items = [p.get("value", "") if preview.get("subtype") == "array" else f"{p['name']}: {p.get('value', '')}"
                     for p in preview["properties"]]
            text = ", ".join(items) + (", …" if preview.get("overflow") else "")
            return f"[{text}]" if preview.get("subtype") == "array" else "{" + text + "}"
        return str(arg.get("value", arg.get("description", arg.get("type", ""))))

    def size(self, width: int, height: int, density: float, phone: bool):
        self.page("Emulation.setDeviceMetricsOverride", {"width": width, "height": height, "deviceScaleFactor": density,
                                                         "mobile": phone})
        self.page("Emulation.setTouchEmulationEnabled", {"enabled": phone})

    def navigate(self, url: str):
        problem = self.page("Page.navigate", {"url": url}, LOAD_WITHIN).get("errorText")
        if problem and problem != "net::ERR_ABORTED":
            raise _unreachable(problem)

    def run(self, script: str):
        answer = self.page("Runtime.evaluate", {"expression": script, "awaitPromise": True, "returnByValue": True})
        return (answer.get("result") or {}).get("value")

    def picture(self, width: int, height: int, full: bool) -> bytes:
        params = {"format": "png"}
        if full:
            params.update(captureBeyondViewport=True, clip={"x": 0, "y": 0, "width": width, "height": height, "scale": 1})
        return base64.b64decode(self.page("Page.captureScreenshot", params, 40)["data"])


class Firefox(_Browser):
    ready_file, close_method = "WebDriverBiDiServer.json", "browser.close"

    def prepare(self, network: str):
        prefs = {"browser.shell.checkDefaultBrowser": False, "media.volume_scale": "0.0", "webgl.force-enabled": True,
                 "datareporting.policy.dataSubmissionEnabled": False, "app.normandy.enabled": False,
                 "network.dns.localDomains": ",".join(FIREFOX_CALLS)}  # zeigen auf diesen PC, also ins Leere
        if network != "direct":
            tor = network.startswith("tor:")
            prefs.update({"network.proxy.type": 1, "network.proxy.no_proxies_on": ", ".join(("localhost", "127.0.0.1", *FIREFOX_CALLS)),
                          "network.proxy.socks_remote_dns": True, "media.peerconnection.enabled": False,
                          "network.dns.disablePrefetch": True, "network.dns.disablePrefetchFromHTTPS": True,
                          "network.http.speculative-parallel-limit": 0, "network.trr.mode": 5})
            for kind in ("socks",) if tor else ("http", "ssl"):
                prefs.update({f"network.proxy.{kind}": "127.0.0.1", f"network.proxy.{kind}_port": int(network[4:]) if tor else 9})
        (self.profile / "user.js").write_text("".join(f"user_pref({json.dumps(k)}, {json.dumps(v)});\n"
                                                      for k, v in prefs.items()), encoding="utf-8")

    def arguments(self, network: str) -> list[str]:
        return ["--headless", "--no-remote", "--wait-for-browser", "--remote-debugging-port=0", "--profile",
                str(self.profile), "about:blank"]

    @staticmethod
    def complete(text: str) -> bool:
        return text.endswith("}")

    def connect(self, text: str) -> WebSocket:
        return WebSocket("127.0.0.1", int(json.loads(text)["ws_port"]), "/session", limit=MAX_MESSAGE)

    def begin(self):
        self.context, self.failed = None, ""
        self.call("session.new", {"capabilities": {"alwaysMatch": {"unhandledPromptBehavior": {"default": "ignore"}}}})
        self.call("session.subscribe", {"events": [
            "log.entryAdded", "network.beforeRequestSent", "network.fetchError", "network.responseCompleted",
            "browsingContext.userPromptOpened", "browsingContext.load", "browsingContext.navigationFailed"]})
        self.context = self.call("browsingContext.create", {"type": "tab"})["context"]

    def event(self, message: dict):
        method, p = message.get("method"), message.get("params") or {}
        if method == "network.beforeRequestSent":
            if p.get("context") == self.context:  # nicht die eigenen Anfragen von Firefox
                self.last_request = time.monotonic()
        elif method == "browsingContext.load":
            if p.get("context") == self.context and p.get("url") != "about:blank":
                self.loaded = True
        elif method == "browsingContext.navigationFailed":
            if p.get("context") == self.context:
                raise _unreachable(self.failed)
        elif method == "browsingContext.userPromptOpened":
            self.add("dialog", f"{p.get('type')}: {p.get('message')}")
            self.post("browsingContext.handleUserPrompt", {"context": p["context"], "accept": True})
        elif method in ("network.fetchError", "network.responseCompleted"):
            status = (p.get("response") or {}).get("status") or 0
            if method == "network.fetchError" or status >= 400:
                self.failed = p.get("errorText") or ""
                self.add("datei", _network_text(p.get("errorText") or f"status of {status}"), p["request"].get("url") or "")
        elif method == "log.entryAdded":
            kind = {"error": "fehler", "warn": "warnung"}.get(p.get("level"), "konsole")
            frame = ((p.get("stackTrace") or {}).get("callFrames") or [{}])[0]
            text = p.get("text") or ""
            if p.get("type") == "console":
                text = " ".join(_bidi_value(a) for a in p.get("args") or [])
            self.add(kind, text, _place(frame.get("url"), frame.get("lineNumber"), frame.get("columnNumber")))

    def size(self, width: int, height: int, density: float, phone: bool):
        self.call("browsingContext.setViewport", {"context": self.context, "devicePixelRatio": density,
                                                  "viewport": {"width": width, "height": height}})

    def navigate(self, url: str):
        self.last_request = time.monotonic()
        try:
            self.call("browsingContext.navigate", {"context": self.context, "url": url, "wait": "none"}, LOAD_WITHIN)
        except ToolError as e:
            raise _unreachable(str(e)) if "NS_ERROR" in str(e) else e from None

    def run(self, script: str):
        answer = self.call("script.evaluate", {"expression": script, "target": {"context": self.context},
                                               "awaitPromise": True})
        return (answer.get("result") or {}).get("value")

    def picture(self, width: int, height: int, full: bool) -> bytes:
        params = {"context": self.context, "origin": "document" if full else "viewport"}
        if full:
            params["clip"] = {"type": "box", "x": 0, "y": 0, "width": width, "height": height}
        return base64.b64decode(self.call("browsingContext.captureScreenshot", params, 40)["data"])


def _bidi_value(v: dict) -> str:
    kind, value = v.get("type"), v.get("value")
    if isinstance(value, list) and kind in ("array", "set"):
        return "[" + ", ".join(_bidi_value(x) for x in value[:20]) + "]"
    if isinstance(value, list) and kind in ("object", "map"):
        return "{" + ", ".join(f"{k if isinstance(k, str) else _bidi_value(k)}: {_bidi_value(x)}" for k, x in value[:20]) + "}"
    if isinstance(value, bool):
        return str(value).lower()
    return str(value) if value is not None and not isinstance(value, (dict, list)) else str(kind)


# ---------------------------------------------------------------- Meldungen

def _place(url, line, column) -> str:
    if not url:
        return ""
    return url + ("" if line is None else f":{line + 1}" + ("" if column is None else f":{column + 1}"))


_NETWORK = (("PROXY", "Internet ist gesperrt"), ("REFUSED", "keine Verbindung"), ("NAME_NOT_RESOLVED", "Adresse nicht erreichbar"),
            ("UNKNOWN_HOST", "Adresse nicht erreichbar"), ("BLOCKED", "vom Browser gesperrt"),
            ("TIMED_OUT", "Zeit überschritten"), ("TIMEOUT", "Zeit überschritten"), ("EMPTY_RESPONSE", "leere Antwort"))


def _network_text(text: str) -> str:
    status = re.search(r"status of (\d+)", text)
    if status:
        return "nicht gefunden (404)" if status[1] == "404" else f"Status {status[1]}"
    return next((german for key, german in _NETWORK if key in text.upper()), text.split(": ")[-1].removeprefix("net::"))


def _unreachable(problem: str) -> ToolError:
    return ToolError(f"Die Seite lässt sich nicht öffnen: {_network_text(problem) or 'Fehler beim Laden'}")


def _messages(entries: dict, shorten, clean) -> list[str]:
    """entries: (Art, Text, Ort) → Ansichten, in denen es auftrat."""
    parts = []
    for kind, title in (("fehler", "JavaScript-Fehler"), ("datei", "Nicht geladen"), ("dialog", "Meldungsfenster"),
                        ("warnung", "Warnungen"), ("konsole", "Konsole")):
        found = [(text, where, views) for (k, text, where), views in entries.items() if k == kind]
        if not found:
            continue
        lines = []
        for text, where, views in found[:MAX_LINES]:
            where, text = shorten(where), clean(text)
            only = f" (nur {views[0]})" if len(views) == 1 and entries.views > 1 else ""
            lines.append(f"- {where}: {text}{only}" if where else f"- {text}{only}")
        if len(found) > MAX_LINES:
            lines.append(f"…(+{len(found) - MAX_LINES} weitere)")
        parts.append(f"{title} ({len(found)}):\n" + "\n".join(lines))
    return parts


class _Entries(dict):
    views = 1


# ---------------------------------------------------------------- Ansehen

def views_for(choice: str) -> list[str]:
    choice = str(choice or "beide").strip().lower()
    if choice in VIEWS:
        return [choice]
    if choice in ("beide", "alle", ""):
        return list(VIEWS)
    raise ToolError("ansicht ist beide, pc oder handy.")


def _answers(url: str) -> bool:
    """Lauscht dort etwas? Der Browser bräuchte für die Absage mehrere Sekunden."""
    parts = urlsplit(url)
    for ip in ("127.0.0.1", "::1"):
        try:
            socket.create_connection((ip, parts.port or (443 if parts.scheme == "https" else 80)), 0.5).close()
            return True
        except OSError:
            continue
    return False


def look(url: str, views: list[str], full: bool = False, file: Path | None = None, root: Path | None = None,
         network: str = "direct", vision: bool = True, stop: threading.Event | None = None) -> tuple[list[Path], str]:
    """Seite unter url – oder die HTML-Datei file, die nur Dateien unter root einbinden darf – ansehen. → (Bilder, Text)"""
    found = find_browsers()
    if not found:
        raise ToolError(MISSING)
    if not file and not _answers(url):
        raise ToolError(f"Unter {url} antwortet kein Server – zuerst starten (prozess_starten).")
    server = _Files(root) if file else None
    entries, shots, about, browser, page = _Entries(), [], [], None, {}
    entries.views = len(views)
    try:
        address = server.url(file) if server else url
        for left, (kind, exe) in zip(range(len(found) - 1, -1, -1), found):
            try:
                browser = (Chromium if kind == "chromium" else Firefox)(exe, network, stop)
                break
            except ToolError:  # z. B. in Firmen gesperrt: der nächste
                if not left or stop is not None and stop.is_set():
                    raise
        for view in views:
            name, width, height, density = VIEWS[view]
            browser.messages.clear()
            browser.size(width, height, density, view == "handy")
            done = browser.open(address)
            if full:
                browser.run(SCROLL)
                browser.listen(SETTLE)
            page = json.loads(browser.run(MEASURE % {"width": width, "text": TEXT_CHARS}) or "{}")
            shown_w, shown_h = max(width, int(page.get("width") or 0)), max(height, int(page.get("height") or 0))
            note = f"{name} ({width} × {height}): " + ("" if done else f"lädt nach {LOAD_WITHIN} s noch; ")
            most = int(images.MODEL_PIXELS / (density ** 2 * shown_w))
            screen = height * shown_w / width if browser.zooms and view == "handy" else height
            if shown_h <= screen + 2:
                note += "passt ohne Scrollen."
            elif not vision:
                note += f"Seite {shown_h} px hoch."
            elif full:
                note += f"ganze Seite, {shown_h} px hoch" + (f" (gezeigt: die ersten {most})." if most < shown_h else ".")
            else:
                note += f"Seite {shown_h} px hoch, gezeigt ist der obere Teil."
            small = view == "handy" and not page.get("viewport")
            if shown_w > (max(width, 980) if small and browser.zooms else width) + 1:  # 980: so breit rechnen Handys dann
                wide = ", ".join(f"{tag} ({w} px)" for w, tag in page.get("wide") or [])
                note += f" Achtung: Der Inhalt ist {shown_w} px breit – man muss seitlich scrollen" + (
                    f" (zu breit: {wide})." if wide else ".")
            if small:
                note += (" Achtung: <meta name=\"viewport\" content=\"width=device-width, initial-scale=1\"> fehlt – Handys "
                         "zeigen die Seite dann verkleinert.")
            about.append(note)
            if vision:
                images.TEMP_DIR.mkdir(parents=True, exist_ok=True)
                shot = images.TEMP_DIR / f"webseite-{view}-{secrets.token_hex(4)}.png"
                shot.write_bytes(browser.picture(shown_w, min(shown_h, most), full and shown_h > screen + 2))
                shots.append(shot)
            for message in browser.messages:
                if not (message[0] == "datei" and message[2].endswith("/favicon.ico") or "GL Driver Message" in message[1]):
                    seen = entries.setdefault(message, [])
                    if name not in seen:
                        seen.append(name)
    except OSError as e:
        raise ToolError(f"Der Browser hat die Verbindung beendet ({e}).") from None
    finally:
        if browser:
            browser.close()
        if server:
            server.close()

    def shorten(where: str) -> str:
        if server and where.startswith(server.base):
            where = unquote(where.removeprefix(server.base).removeprefix(server.prefix))
            here = file.resolve().relative_to(server.root).parent.as_posix()
            return where.removeprefix(here + "/") if here != "." else where
        base = url.split("//", 1)[-1].split("/", 1)[0] if url else ""
        return where.split("//", 1)[-1].removeprefix(base) if base and f"//{base}/" in where else where

    head = f"Seite: {file.name if file else url}" + (f" – Titel „{page['title']}“" if page.get("title") else " – ohne Titel")
    if shots:
        head += "\nBilder angehängt: " + ", ".join(f"{i}. {VIEWS[v][0]}" for i, v in enumerate(views, 1))
    if urlsplit(page.get("url") or address)[:2] != urlsplit(address)[:2]:
        head += f"\nWeitergeleitet nach {page['url']}"
    parts = [head + "\n" + "\n".join(about)]
    parts += _messages(entries, shorten, lambda t: t.replace(server.base + server.prefix, "") if server else t)
    if not any(k in ("fehler", "datei") for k, _t, _w in entries):
        parts.append("Keine JavaScript-Fehler, alle Dateien geladen.")
    if server and server.blocked:
        parts.append("Achtung: Per Doppelklick geöffnet lädt der Browser diese Dateien nicht (fetch bzw. Module gehen nur "
                     "über einen Webserver): " + ", ".join(dict.fromkeys(server.blocked)))
    if not vision:
        parts.append("Sichtbarer Text:\n" + (page.get("text") or "(keiner)"))
    return shots, "\n\n".join(parts)
