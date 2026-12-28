"""Backend: findet Modelle, startet/stoppt llama-server und spricht mit seiner OpenAI-kompatiblen API."""

import contextlib
import http.client
import json
import os
import re
import secrets
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import denkstufen
import images
import plattform
import startoptionen
from denkstufen import NO_THINKING
from i18n import tr


# ---------------------------------------------------------------- Modelle

# Aufgeteiltes Modell („Name-00001-of-00003.gguf“): llama-server lädt die übrigen Teile selbst
_SHARD_RE = re.compile(r"^(.*)-(\d{5})-of-(\d{5})\.gguf$", re.I)

# Empfohlene Sprachmodelle; die mit Q8_0 bietet auch der Windows-Installer an (installer/windows/src/Model.cs).
# "gb" = Download in GiB, "need_gb" = empfohlener Arbeits- + Grafikspeicher.
HF_URL = "https://huggingface.co/{repo}/resolve/main/{path}"
CATALOG = {
    "qwen4-35b-a3b": {
        "name": "Qwen4-35B-A3B · Q8_0", "repo": "unsloth/Qwen4-35B-A3B-GGUF", "folder": "Qwen4-35B-A3B",
        "files": ("Q8_0/Qwen4-35B-A3B-Q8_0-00001-of-00002.gguf", "Q8_0/Qwen4-35B-A3B-Q8_0-00002-of-00002.gguf",
                  "mmproj-F16.gguf"),
        "gb": 56.7, "need_gb": 64},
    "qwen4-35b-a3b-q4": {
        "name": "Qwen4-35B-A3B · Q4_K_M", "repo": "unsloth/Qwen4-35B-A3B-GGUF", "folder": "Qwen4-35B-A3B",
        "files": ("UD-Q4_K_M/Qwen4-35B-A3B-UD-Q4_K_M-00001-of-00002.gguf",
                  "UD-Q4_K_M/Qwen4-35B-A3B-UD-Q4_K_M-00002-of-00002.gguf", "mmproj-F16.gguf"),
        "gb": 33.6, "need_gb": 40},
    # dasselbe Modell ohne die üblichen Ablehnungen
    "qwen4-35b-a3b-uncensored": {
        "name": "Qwen4-35B-A3B Uncensored · Q8_0", "repo": "AtomicChat/Qwen4-35B-A3B-Uncensored-GGUF",
        "folder": "Qwen4-35B-A3B-Uncensored",
        "files": ("Qwen4-35B-A3B-Uncensored-Q8_0-00001-of-00002.gguf",
                  "Qwen4-35B-A3B-Uncensored-Q8_0-00002-of-00002.gguf", "mmproj-Qwen4-35B-A3B-F16.gguf"),
        "gb": 56.7, "need_gb": 64},
}


def suggested(ram: int) -> str:
    """Das erste empfohlene Modell, das in ram Bytes Arbeitsspeicher passt (0 = unbekannt), sonst das kleinste."""
    fitting = [key for key, e in CATALOG.items() if not ram or e["need_gb"] <= ram / 2 ** 30 + 1]
    return fitting[0] if fitting else min(CATALOG, key=lambda key: CATALOG[key]["need_gb"])


def catalog_files(key: str, model_dir: Path) -> list[tuple[str, Path]]:
    """(URL, Zieldatei) aller Dateien eines empfohlenen Modells – Modell zuerst, mmproj zuletzt."""
    entry = CATALOG[key]
    folder = model_dir / entry["folder"]
    return [(HF_URL.format(repo=entry["repo"], path=f), folder / f.rsplit("/", 1)[-1]) for f in entry["files"]]


def link_files(url: str, model_dir: Path) -> list[tuple[str, Path]] | None:
    """Direktlink zu einer .gguf-Datei → [(URL, Zieldatei)] aller Teile, sonst None."""
    url = url.strip().replace("/blob/", "/resolve/")
    base, _, query = url.partition("?")
    base = base.rstrip("/")
    name = base.split("/")[-1]
    if not name.lower().endswith(".gguf") or "://" not in base:
        return None
    prefix = base[:-len(name)]
    return [(prefix + p.name + ("?" + query if query else ""), model_dir / p.name) for p in shard_parts(Path(name))]


def shard_parts(model: Path) -> list[Path]:
    """Alle Teile eines aufgeteilten Modells (model = erster Teil), sonst nur die Datei selbst."""
    m = _SHARD_RE.match(model.name)
    if not m:
        return [model]
    count = int(m.group(3))
    return [model.with_name(f"{m.group(1)}-{i:05d}-of-{count:05d}.gguf") for i in range(1, count + 1)]


def model_name(model: Path) -> str:
    """Anzeigename: Dateiname ohne .gguf und ohne „-00001-of-00003“."""
    m = _SHARD_RE.match(model.name)
    return m.group(1) if m else model.stem


def model_size(model: Path) -> int:
    """Bytes aller Teile."""
    return sum(p.stat().st_size for p in shard_parts(model) if p.is_file())


def find_models(folders: list[str]) -> list[Path]:
    """Alle Modelle der Ordner, ohne Bild-Projektoren; von aufgeteilten nur der erste Teil."""
    seen, models = set(), []
    for folder in folders:
        root = Path(folder)
        if not root.is_dir():
            continue
        for p in root.rglob("*.gguf"):
            if p.name.lower().startswith("mmproj") or p in seen:
                continue
            m = _SHARD_RE.match(p.name)
            if m and int(m.group(2)) != 1:
                continue
            seen.add(p)
            models.append(p)
    return sorted(models, key=lambda p: p.name.lower())


def find_mmproj(model: Path) -> Path | None:
    """Bild-Projektor (mmproj-*.gguf) neben dem Modell – bei mehreren der mit dem ähnlichsten Namen."""
    found = sorted(model.parent.glob("mmproj*.gguf"))
    if not found:
        return None
    name = model_name(model).lower()
    return max(found, key=lambda p: len(os.path.commonprefix([p.stem.lower()[6:].lstrip("-_."), name])))


# Schlüssel für llama-server, je Start neu: sonst könnten Webseiten über 127.0.0.1 das Modell nutzen oder Chats lesen.
# Übergabe als Umgebungsvariable, damit er in keiner Befehlszeile steht.
API_KEY = secrets.token_urlsafe(32)
# nie über einen Proxy der Umgebung – HTTP_PROXY gilt in urllib auch für 127.0.0.1
_local = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _auth(headers: dict | None = None) -> dict:
    return {"Authorization": f"Bearer {API_KEY}", **(headers or {})}


def _relative(path: Path, start: Path) -> str:
    """Pfad ohne den gemeinsamen Teil: --lora trennt Dateien mit Kommas, dort könnte eines stehen."""
    try:
        return os.path.relpath(path, start)
    except ValueError:  # anderes Laufwerk
        return str(path)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ---------------------------------------------------------------- Server-Prozess

# So melden sich Engines, die für ein Modell zu alt sind
_TOO_OLD = re.compile(r"unknown (?:model architecture|pre-tokenizer type|projector type): '?([\w.-]+)")


class ServerExited(RuntimeError):
    """Der Server hat sich beim Laden selbst beendet."""


class ManagedServer:
    """Gemeinsam für llama-server und sd-server: ein Programm im Hintergrund, das ein Modell geladen hält."""

    def __init__(self, log_cb):
        self.proc: subprocess.Popen | None = None
        self.port: int | None = None
        self.model = None
        self.log_cb = log_cb
        self._lock = threading.Lock()  # Entladen und neues Laden können sich überschneiden
        self._start_lock = threading.Lock()  # nie zwei Starts zugleich

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def is_running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def _spawn(self, args: list[str], exe, env: dict | None = None, adjust=None, cwd=None) -> subprocess.Popen:
        """Startet exe; env = zusätzliche Variablen, adjust(umgebung) passt sie zuletzt an, cwd = Arbeitsordner."""
        environ = {**plattform.program_env(exe), **(env or {})}
        if adjust:
            environ = adjust(environ)
        self.log_cb("> " + plattform.command_line(args) + "\n")
        return plattform.popen(args, bound=True, env=environ, cwd=str(cwd or Path(exe).parent),
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)

    def _watch(self, proc: subprocess.Popen, unbound_hint: str):
        if not proc.monhip_bound:
            self.log_cb(unbound_hint)
        self._pump = threading.Thread(target=self._pump_log, args=(proc,), daemon=True)
        self._pump.start()

    def _pump_log(self, proc):
        with proc.stdout:
            for raw in proc.stdout:
                self._output(raw.decode("utf-8", "replace"))

    def _output(self, line: str):
        """Eine Zeile, die das Programm ausgibt."""
        self.log_cb(line)

    def _forget(self):
        """Nach dem Ende: was zum geladenen Modell gehört, zurücksetzen."""
        self.model = None

    def stop(self, proc: subprocess.Popen | None = None):
        """Beendet proc (Standard: den laufenden Server). Ein inzwischen neu gestarteter bleibt der aktuelle."""
        proc = proc or self.proc
        plattform.end(proc)
        with self._lock:
            if self.proc is proc:
                self.proc = None
                self._forget()


class LlamaServer(ManagedServer):
    def __init__(self, log_cb):
        super().__init__(log_cb)
        self.model: Path | None = None
        self.vision = False  # Modell versteht Bilder (mit mmproj geladen, laut /props)
        self.n_ctx: int | None = None  # tatsächlicher Kontext je Anfrage (laut /props)
        self.thinking = denkstufen.Thinking()  # welche Denkstufen das Modell kennt
        self.last: dict | None = None  # womit zuletzt gestartet wurde (restart)
        self.unknown = ""  # Modellart, für die llama.cpp beim letzten Start zu alt war
        self.slot_dir: Path | None = None  # für den Rechenstand langer Chats (rechenstand.py)
        # rechenstation_netz.Relay: das Modell läuft auf einem anderen Rechner und wirkt hier wie ein lokaler Server
        self.remote = None

    def _forget(self):
        self.model, self.vision, self.n_ctx, self.thinking = None, False, None, denkstufen.Thinking()

    def _output(self, line: str):
        super()._output(line)
        if found := _TOO_OLD.search(line):
            self.unknown = found.group(1)

    def is_running(self) -> bool:
        relay = self.remote
        if relay is not None:
            return relay.running
        return super().is_running()

    @property
    def grown(self) -> int:
        """Generation des gewachsenen Modells (Experimenteller Modus), 0 beim Original."""
        lora = self.model and (self.last or {}).get("lora")
        return int(Path(lora).stem.rpartition("-")[2]) if lora else 0

    def uses_gpu(self) -> bool:
        """Belegt das Sprachmodell hier Grafikspeicher? Nicht bei einer Rechenstation."""
        return self.remote is None and super().is_running()

    def connect_remote(self, relay, model, vision: bool, n_ctx: int | None, thinking=denkstufen.UNKNOWN):
        """Modell einer Rechenstation nutzen; ein eigener llama-server wird beendet. Kein Rechenstand, kein
        restart()."""
        with self._start_lock:
            self.stop()
            relay.start()
            with self._lock:
                self.remote, self.port = relay, relay.port
                self.model, self.vision, self.n_ctx, self.thinking = model, vision, n_ctx, thinking
                self.last = None

    def stop(self, proc: subprocess.Popen | None = None):
        relay = None
        with self._lock:
            if proc is None and self.remote is not None:
                relay, self.remote = self.remote, None
                self._forget()
        if relay is not None:
            relay.stop()
            return
        super().stop(proc)

    def start(self, server: dict, model: Path, ctx: int, ngl: str, extra: str,
              cancel: threading.Event, timeout: float = 900, mmproj: Path | None = None,
              image_tokens: int | None = None, lora: Path | None = None):
        """Startet den Server und blockiert, bis das Modell geladen ist; cancel bricht ab. Startet es mit den Optionen
        fürs Tempo (startoptionen) nicht, folgt ein Versuch mit weniger davon. lora: Gewachsenes (wachstum.py)"""
        while True:
            proc, port, fast = self._launch(server, model, ctx, ngl, extra, cancel, mmproj, image_tokens, lora)
            try:
                self._wait_ready(proc, port, model, ctx, cancel, time.time() + timeout)
                return
            except ServerExited:
                if self.unknown:  # da helfen auch andere Optionen nicht
                    build = startoptionen.abilities(server["exe"])[1]
                    name = f"llama.cpp b{build}" if build else "llama.cpp"
                    raise RuntimeError(f"{name} kennt diese Modellart („{self.unknown}“) noch nicht – dafür braucht es "
                                       "eine neuere Version.") from None
                if not fast:
                    raise
                startoptionen.failed(server["exe"], model)
                self.log_cb(tr('Mit {0} startet dieses Modell nicht – neuer Versuch.\n', " ".join(fast)))

    def _launch(self, server: dict, model: Path, ctx: int, ngl: str, extra: str, cancel: threading.Event,
                mmproj: Path | None, image_tokens: int | None,
                lora: Path | None) -> tuple[subprocess.Popen, int, list[str]]:
        """Alten Server beenden, neuen starten → (Prozess, Port, Optionen fürs Tempo)."""
        global API_KEY
        with self._start_lock:
            self.stop()
            self.unknown = ""
            if cancel.is_set():
                raise RuntimeError("Laden abgebrochen.")
            port = _free_port()
            args = [server["exe"], "-m", str(model), "--host", "127.0.0.1", "--port", str(port), "--jinja",
                    "--no-webui", "-c", str(ctx)]
            basic, fast = startoptionen.choose(server["exe"], shard_parts(model), model_size(model), ctx, ngl, extra,
                                               mmproj)
            args += basic + fast
            if ngl and ngl.lower() != "auto":
                args += ["-ngl", ngl]
            if mmproj:
                args += ["--mmproj", str(mmproj)]
                if image_tokens and "--image-max-tokens" not in extra:
                    args += ["--image-max-tokens", str(image_tokens)]
            if lora:
                args += ["--lora", _relative(lora, Path(server["exe"]).parent)]
            if self.slot_dir and "--slot-save-path" not in extra:
                Path(self.slot_dir).mkdir(parents=True, exist_ok=True)
                args += ["--slot-save-path", str(self.slot_dir)]
            args += startoptionen.split(extra)
            if "--api-key" in args[:-1]:  # eigener Schlüssel in den Extra-Argumenten (auch „a,b“)
                API_KEY = args[args.index("--api-key") + 1].split(",")[0]
            self.last = {"server": server, "model": model, "ctx": ctx, "ngl": ngl, "extra": extra, "mmproj": mmproj,
                         "image_tokens": image_tokens, "fast": fast, "lora": lora}
            proc = self._spawn(args, server["exe"], {"LLAMA_API_KEY": API_KEY})
            with self._lock:
                self.proc, self.port = proc, port
        self._watch(proc, tr('Hinweis: llama-server konnte nicht an das Programm gebunden werden – nach einem Absturz '
                             'läuft er evtl. weiter (Task-Manager: llama-server.exe).\n'))
        return proc, port, fast

    def _wait_ready(self, proc: subprocess.Popen, port: int, model: Path, ctx: int, cancel: threading.Event,
                    deadline: float):
        """Warten, bis das Modell geladen ist. Beobachtet wird nur proc – self.proc kann inzwischen ein anderer sein."""
        url = f"http://127.0.0.1:{port}"
        while time.time() < deadline:
            if cancel.is_set() or self.proc is not proc:
                self.stop(proc)
                raise RuntimeError("Laden abgebrochen.")
            if proc.poll() is not None:
                self._pump.join(2)  # erst alles lesen, was er noch gemeldet hat
                raise ServerExited(f"Server beendet (Code {proc.returncode}). Details unter Einstellungen → "
                                   "Erweitert (Server-Log).")
            try:
                with _local.open(url + "/health", timeout=2) as r:
                    ready = r.status == 200
            except (urllib.error.URLError, ConnectionError, TimeoutError, OSError):
                ready = False
            if ready:
                threading.Thread(target=plattform.release_memory, args=(proc,), daemon=True).start()
                (vision, n_ctx), thinking = self._props(ctx, url), self._thinking(url)
                with self._lock:
                    if self.proc is proc:
                        self.model, self.vision, self.n_ctx, self.thinking = model, vision, n_ctx, thinking
                        return
                continue  # gerade entladen bzw. ersetzt – oben wird abgebrochen
            time.sleep(0.2)
        self.stop(proc)
        raise RuntimeError("Zeitüberschreitung beim Laden des Modells.")

    def restart(self, cancel: threading.Event, last: dict | None = None):
        """Modell wie zuletzt (oder wie in last gemerkt) wieder laden, z. B. nach einem Bild; blockiert."""
        p = last or self.last
        if not p:
            raise RuntimeError("Es wurde noch kein Modell geladen.")
        self.start(p["server"], p["model"], p["ctx"], p["ngl"], p["extra"], cancel, mmproj=p["mmproj"],
                   image_tokens=p["image_tokens"], lora=p.get("lora"))

    def _props(self, ctx: int, url: str | None = None) -> tuple[bool, int]:
        """(versteht Bilder, Kontext je Anfrage) laut /props – der Kontext kann vom angeforderten abweichen."""
        try:
            with _local.open(urllib.request.Request((url or self.base_url) + "/props", headers=_auth()), timeout=5) as r:
                props = json.load(r)
        except (OSError, ValueError):
            return False, ctx
        if not isinstance(props, dict):
            return False, ctx
        n_ctx = (props.get("default_generation_settings") or {}).get("n_ctx")
        vision = bool((props.get("modalities") or {}).get("vision"))
        return vision, int(n_ctx) if isinstance(n_ctx, int) and n_ctx > 0 else ctx

    def _thinking(self, url: str) -> denkstufen.Thinking:
        """Welche Denkstufen kennt das geladene Modell?"""
        def ask(path, key, body=None):
            req = urllib.request.Request(url + path, data=json.dumps(body).encode("utf-8") if body else None,
                                         headers=_auth({"Content-Type": "application/json"}))
            try:
                with _local.open(req, timeout=5) as r:
                    return json.load(r).get(key)
            except (OSError, ValueError, AttributeError):
                return None

        messages = [{"role": "user", "content": "Hallo"}]
        return denkstufen.detect(lambda **extra: ask("/apply-template", "prompt", {"messages": messages, **extra}),
                                 str(ask("/props", "chat_template")))


# ---------------------------------------------------------------- Chat-API

def _api_messages(messages: list) -> list:
    """Nachrichten für den Server: Schlüssel mit "_" bleiben hier, "_image_files" werden Bilder, leere Anweisungen
    entfallen."""
    out = []
    for m in messages:
        if m.get("role") == "system" and not m.get("content"):
            continue
        msg = {k: v for k, v in m.items() if not k.startswith("_")}
        files = [Path(f) for f in m.get("_image_files") or [] if Path(f).is_file()]
        if m.get("tool_calls"):
            msg["tool_calls"] = [{**c, "function": {**c["function"], "arguments": whole_args(c["function"]["arguments"])}}
                                 for c in m["tool_calls"]]
        if files:
            pics = [{"type": "image_url", "image_url": {"url": images.data_url(f)}} for f in files]
            text = [{"type": "text", "text": msg["content"]}] if msg.get("content") else []
            msg["content"] = pics + text if m.get("role") == "user" else text + pics
        out.append(msg)
    return out


def whole_args(raw: str) -> str:
    """Argumente eines Werkzeugaufrufs als JSON-Objekt; mitten im Text abgeschnittene werden geschlossen. Mit
    kaputten Argumenten im Verlauf lehnt llama-server jede weitere Anfrage ab."""
    closers, quoted, escaped = "", False, False
    if not _is_object(raw):
        for c in raw:
            if escaped:
                escaped = False
            elif quoted:
                quoted, escaped = c != '"', c == "\\"
            elif c == '"':
                quoted = True
            elif c in "{[":
                closers = ("}" if c == "{" else "]") + closers
            elif c in "}]":
                closers = closers[1:]
        cut = re.sub(r"\\(u[0-9a-fA-F]{0,3})?$", "", raw) if quoted else raw.rstrip(", \n")
        whole = (cut + end + closers for end in ("", '"', '": ""', '""', ': ""'))
        raw = next(filter(_is_object, whole), "{}")
    return raw


def _is_object(raw: str) -> bool:
    try:
        return isinstance(json.loads(raw), dict)
    except ValueError:
        return False


class _ThinkSplitter:
    """Trennt <think>…</think> am Anfang ab – für Modelle ohne reasoning_content."""

    OPEN, CLOSE = "<think>", "</think>"

    def __init__(self):
        self.state = "start"
        self.buf = ""

    def feed(self, text: str) -> list[tuple[str, str]]:
        out = []
        self.buf += text
        while self.buf:
            if self.state == "start":
                head = self.buf.lstrip()
                if head.startswith(self.OPEN):
                    self.state, self.buf = "think", head[len(self.OPEN):]
                    continue
                if self.OPEN.startswith(head):   # könnte noch ein <think> werden
                    break
                self.state = "content"
            elif self.state == "think":
                i = self.buf.find(self.CLOSE)
                if i >= 0:
                    out.append(("reasoning", self.buf[:i]))
                    self.state, self.buf = "content", self.buf[i + len(self.CLOSE):].lstrip("\n")
                    continue
                keep = next((n for n in range(len(self.CLOSE) - 1, 0, -1) if self.buf.endswith(self.CLOSE[:n])), 0)
                out.append(("reasoning", self.buf[:len(self.buf) - keep]))
                self.buf = self.buf[len(self.buf) - keep:]
                break
            else:
                out.append(("content", self.buf))
                self.buf = ""
        return [(k, t) for k, t in out if t]

    def flush(self) -> list[tuple[str, str]]:
        rest, self.buf = self.buf, ""
        return [("reasoning" if self.state == "think" else "content", rest)] if rest else []


class ContextFull(RuntimeError):
    """Der Server lehnt ab, weil die Anfrage nicht in den Kontext passt (llama.cpp: exceed_context_size_error)."""

    def __init__(self, n_prompt: int, n_ctx: int):
        self.n_prompt, self.n_ctx = n_prompt, n_ctx
        fmt = lambda n: f"{n:,}".replace(",", ".")
        size = f"Die Anfrage braucht {fmt(n_prompt)} Tokens, der Kontext fasst {fmt(n_ctx)}. " if n_prompt else ""
        super().__init__(f"Kontextfenster voll: {size}Weiter komprimieren lässt sich die Unterhaltung nicht – bitte den "
                         "Kontext erhöhen (Einstellungen → Modelle), weniger Werkzeuge einschalten oder einen neuen Chat "
                         "beginnen.")


def _context_full(code: int, body: str) -> ContextFull | None:
    if code != 400 or ("exceed_context_size" not in body and "exceeds the available context" not in body):
        return None
    n_prompt = n_ctx = 0
    try:
        err = json.loads(body).get("error") or {}
        n_prompt, n_ctx = int(err.get("n_prompt_tokens") or 0), int(err.get("n_ctx") or 0)
    except (ValueError, AttributeError, TypeError):
        pass
    if not (n_prompt and n_ctx):
        m = re.search(r"\((\d+) tokens\) exceeds the available context size \((\d+) tokens\)", body)
        if m:
            n_prompt, n_ctx = int(m.group(1)), int(m.group(2))
    return ContextFull(n_prompt, n_ctx)


def _error_message(body: str) -> str:
    """Meldung aus einer Fehlerantwort, sonst deren Text."""
    try:
        err = json.loads(body).get("error")
    except (ValueError, AttributeError):
        return body
    if isinstance(err, dict):
        err = err.get("message")
    return str(err) if err else body


STOP_POLL = 0.05  # so schnell trennt „Stopp“ eine laufende Anfrage (Sekunden)


@contextlib.contextmanager
def _cancel_on(stop: threading.Event, conn: http.client.HTTPConnection):
    """Ein gesetztes stop trennt die Verbindung sofort – sonst wirkte „Stopp“ erst mit dem nächsten Textstück, beim
    Einlesen also minutenlang nicht."""
    done, sock = threading.Event(), conn.sock  # conn gibt ihn her, sobald die Antwort begonnen hat

    def watch():
        while not done.wait(STOP_POLL):
            if stop.is_set():
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                try:  # shutdown allein weckt unter Windows kein wartendes recv
                    socket.close(sock.detach())
                except OSError:
                    pass
                return

    threading.Thread(target=watch, daemon=True).start()
    try:
        yield
    finally:
        done.set()


def without_thoughts(text: str) -> str:
    """Nur die Antwort. Qwen4 schreibt seine Gedanken auch bei abgeschaltetem Denken manchmal davor – ohne „<think>“."""
    return re.sub(r"(?s)^.*</think>|<think>.*", "", text).strip()


def end_thinking(base_url: str, request: str) -> bool:
    """Die laufende Anfrage (Ereignis "request") überlegt nicht weiter, sondern antwortet. False: geht nicht (mehr)."""
    req = urllib.request.Request(base_url + "/v1/chat/completions/control",
                                 data=json.dumps({"id": request, "action": "reasoning_end"}).encode("utf-8"),
                                 headers=_auth({"Content-Type": "application/json"}))
    try:
        with _local.open(req, timeout=15) as r:
            return bool(json.loads(r.read()).get("success"))
    except (OSError, ValueError, AttributeError):
        return False


def chat_turn(base_url: str, messages: list, params: dict, tools: list | None,
              stop: threading.Event, on_event) -> tuple[str, list, str]:
    """Gestreamter Modell-Aufruf → (Antworttext, Werkzeugaufrufe, Denkprozess); nach stop das, was da war. on_event:
    "request" (Kennung für end_thinking), "reasoning", "content", "stats", "usage", "info" (Hinweis für den Nutzer)."""
    payload = {"messages": _api_messages(messages), "stream": True, **params}
    if tools:
        payload["tools"] = tools
        # sonst erlaubt llama.cpp nur einen Aufruf je Antwort
        payload.setdefault("parallel_tool_calls", True)
    url = urllib.parse.urlsplit(base_url)
    conn = http.client.HTTPConnection(url.hostname, url.port or 80, timeout=900)

    content, reasoning, calls, request, cut, written = [], [], {}, None, False, 0
    splitter = _ThinkSplitter()

    def emit(kind, text):
        (reasoning if kind == "reasoning" else content).append(text)
        on_event(kind, text)

    if stop.is_set():
        return "", [], ""
    try:
        conn.connect()
        with _cancel_on(stop, conn):
            conn.request("POST", url.path.rstrip("/") + "/v1/chat/completions", json.dumps(payload).encode("utf-8"),
                         _auth({"Content-Type": "application/json"}))
            resp = conn.getresponse()
            if resp.status >= 400:
                body = resp.read().decode("utf-8", "replace")
                full = _context_full(resp.status, body)
                if full:
                    raise full
                if "reasoning_effort" in params and re.search("reasoning.effort", body):  # kennt das Modell nicht
                    params = {k: v for k, v in params.items() if k != "reasoning_effort"}
                    return chat_turn(base_url, messages, params, tools, stop, on_event)
                raise RuntimeError(f"HTTP {resp.status}: {_error_message(body)[:500]}")
            for raw in resp:
                if stop.is_set():
                    break
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                chunk = json.loads(data)
                if isinstance(chunk, dict) and chunk.get("error"):  # Fehler mitten im Strom
                    err = chunk["error"]
                    raise RuntimeError(str((err.get("message") if isinstance(err, dict) else err) or err))
                if request is None and chunk.get("id") and params.get("reasoning_control"):
                    request = chunk["id"]
                    on_event("request", request)
                timings = chunk.get("timings") or {}
                if timings.get("predicted_per_second"):
                    on_event("stats", timings["predicted_per_second"])
                written = timings.get("predicted_n") or written
                used = _used_tokens(chunk.get("usage"), timings)
                if used:
                    on_event("usage", used)
                choices = chunk.get("choices") or []
                if not choices:
                    continue
                cut = choices[0].get("finish_reason") == "length"
                delta = choices[0].get("delta") or {}
                if delta.get("reasoning_content"):
                    emit("reasoning", delta["reasoning_content"])
                if delta.get("content"):
                    for kind, text in splitter.feed(delta["content"]):
                        emit(kind, text)
                for tc in delta.get("tool_calls") or []:
                    c = calls.setdefault(tc.get("index", 0), {
                        "id": "", "type": "function", "function": {"name": "", "arguments": ""}})
                    if tc.get("id"):
                        c["id"] = tc["id"]
                    fn = tc.get("function") or {}
                    c["function"]["name"] += fn.get("name") or ""
                    c["function"]["arguments"] += fn.get("arguments") or ""
    except (OSError, http.client.HTTPException) as e:
        if not stop.is_set():
            if isinstance(e, OSError):
                raise
            raise ConnectionError(f"{type(e).__name__}: {e}") from None
    finally:
        conn.close()
    for kind, text in splitter.flush():
        emit(kind, text)
    out = [calls[i] for i in sorted(calls)]
    for c in out:  # ohne Kennung ließen sich die Ergebnisse nicht zuordnen
        c["id"] = c["id"] or "call_" + secrets.token_hex(6)
    if cut and not out:
        most = params.get("max_tokens") or 0
        on_event("info", tr('Hier bricht die Antwort ab: „Max. Antwort-Tokens“ ({0}) ist erreicht. Schreib „weiter“ oder '
                            'erhöhe den Wert in den Einstellungen.', most) if 0 < most <= (written or most) else
                 tr('Hier bricht die Antwort ab, weil der Kontext voll ist. Schreib „weiter“, dann geht es weiter.'))
    return "".join(content), out, "".join(reasoning)


def _used_tokens(usage, timings: dict) -> int | None:
    """Belegter Kontext nach einer Antwort."""
    if isinstance(usage, dict):
        total = usage.get("total_tokens") or (usage.get("prompt_tokens") or 0) + (usage.get("completion_tokens") or 0)
        if total:
            return int(total)
    if timings.get("prompt_n") is not None and timings.get("predicted_n") is not None:
        return int((timings.get("cache_n") or 0) + timings["prompt_n"] + timings["predicted_n"]) or None
    return None


def count_tokens(base_url: str, text: str, timeout: float = 15) -> int:
    """Genaue Token-Zahl eines Textes."""
    req = urllib.request.Request(base_url + "/tokenize", data=json.dumps({"content": text}).encode("utf-8"),
                                 headers=_auth({"Content-Type": "application/json"}))
    with _local.open(req, timeout=timeout) as r:
        return len(json.loads(r.read()).get("tokens") or [])


TITLE_PROMPT = (
    "Fasse den folgenden Denkprozess eines KI-Assistenten als knappe deutsche Überschrift mit 3 bis 7 Wörtern "
    "zusammen, so wie eine Statuszeile: Was hat der Assistent überlegt oder getan? Beispiele: "
    "„Vergleicht Python-Bibliotheken für Excel“, „Plant die Ordnerstruktur des Projekts“, "
    "„Prüft die Rechnung Schritt für Schritt“. Antworte nur mit der Überschrift, ohne Anführungszeichen "
    "und ohne Punkt am Ende.")


def ask(base_url: str, system: str, user: str, max_tokens: int, temperature: float,
        stop: threading.Event | None = None) -> str:
    """Nebenfrage ans geladene Modell, ohne Denken → Antwort; nach stop nur ihr Anfang."""
    text, _calls, _reasoning = chat_turn(
        base_url, [{"role": "system", "content": system}, {"role": "user", "content": user}],
        {"max_tokens": max_tokens, "temperature": temperature, **NO_THINKING}, None, stop or threading.Event(),
        lambda *_: None)
    return without_thoughts(text)


def thinking_title(base_url: str, thinking: str, stop: threading.Event | None = None) -> str:
    """Kurze Überschrift für einen Denkprozess."""
    text = thinking.strip()
    if len(text) > 3000:
        text = text[:1200] + "\n…\n" + text[-1800:]
    title = ask(base_url, TITLE_PROMPT, f"<denkprozess>\n{text}\n</denkprozess>", 60, 0.2, stop)
    title = title.splitlines()[0] if title else ""
    title = re.sub(r"^(überschrift|titel)\s*:\s*", "", title, flags=re.I)
    title = title.strip(" \"'„“”«»*#.").strip()
    return title if len(title) <= 70 else title[:69].rstrip() + "…"
