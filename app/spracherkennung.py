"""Spracherkennung mit Cohere Transcribe 2 Nano: llama.cpp, das auch den Chat rechnet, schreibt auf dem Prozessor ab –
der Grafikspeicher bleibt dem Sprachmodell. Modell in modelle/spracherkennung/. Aufnahme über MCI (Windows) bzw.
pw-record, parecord oder arecord (Linux)."""

import array
import base64
import ctypes
import io
import json
import os
import random
import re
import secrets
import signal
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
import wave
from collections import deque
from datetime import datetime
from pathlib import Path

import engines
import ffmpeg
import llamacpp
import plattform
from backend import ManagedServer, _error_message, _free_port, _local
from i18n import tr
from images import TEMP_DIR

NAME = "Cohere Transcribe 2 Nano"
MODEL_DIR = plattform.DATA_DIR / "modelle" / "spracherkennung"
MODEL_URL = ("https://huggingface.co/ggml-org/cohere-transcribe-2.0-nano-GGUF/resolve/"
             "b136349f147af4160b079e667e00601eda37a4a8/")
MODEL, PROJECTOR = "cohere-transcribe-2.0-nano-Q8_0.gguf", "mmproj-cohere-transcribe-2.0-nano-Q8_0.gguf"
FILES = {MODEL: "f74c2d3aad7fd4d21a35d4f073c52f773174f23f08e45714310defbc5ca711b7",  # Datei → SHA-256
         PROJECTOR: "8d63b09ac86cea21f190e35a3e7dabd0a1357499590fa9c7984c6e72c51ef90c"}
MIN_BUILD = 13263            # erstes llama.cpp, in dem das Modell läuft
LANGUAGES = {tr('Deutsch'): "de", tr('Englisch'): "en"}  # bewusst ohne „Automatisch erkennen“
AUDIO_SUFFIXES = {".wav", ".mp3", ".flac", ".ogg"}
RATE = 16000                 # so hört das Modell: 16 kHz mono
LONGEST = 35 * RATE          # mehr nimmt es nicht auf einmal
SHORTEST = RATE // 5         # kürzer ist kein Wort, nur ein Klick
BLOCK = RATE // 10           # in diesen Schritten wird nach einer Pause gesucht …
PAUSE = 5                    # … und so viele davon lang soll sie sein
START_TIMEOUT = 180          # Sekunden fürs Laden von einer langsamen Platte
MAX_TOKENS = 600             # gut das Doppelte von dem, was in ein Stück passt – falls es sich wiederholt

# Bis v0.1.7 schrieb whisper.cpp ab
_OLD_PROGRAM = re.compile(r"whisper-b\d+-.+$")
_OLD_MODEL_DIR = plattform.DATA_DIR / "modelle" / "whisper"
_OLD_MODELS = ("ggml-large-v3-turbo-q8_0.bin", "ggml-large-v3-turbo-q5_0.bin", "ggml-small.bin")


def is_audio(path) -> bool:
    return Path(path).suffix.lower() in AUDIO_SUFFIXES


# ---------------------------------------------------------------- Installiert?

def find_server() -> str | None:
    """llama-server, der das Modell versteht; eine unbekannte Fassung (von Hand abgelegt, aus dem PATH) zuletzt."""
    usable = [s for s in llamacpp.find_llama_servers() if not s["build"] or s["build"] >= MIN_BUILD]
    return next((s["exe"] for s in sorted(usable, key=lambda s: not s["build"])), None)


def _model_there() -> bool:
    return all((MODEL_DIR / name).is_file() for name in FILES)


def ready() -> bool:
    return bool(_model_there() and find_server())


def describe() -> str:
    if not _model_there():
        return tr('Noch nicht installiert.')
    return NAME + ("" if find_server() else tr(' · llama.cpp fehlt noch oder ist zu alt'))


# ---------------------------------------------------------------- Herunterladen

def plan() -> dict:
    """Was fehlt (Netzwerk, im Thread): das Modell, ein passendes llama.cpp und ffmpeg (liest angehängte Aufnahmen;
    unter macOS kommt es über Homebrew)."""
    p = {"tag": "", "kind": "", "gpu": "", "target": None, "program": []} if find_server() else llamacpp.plan()
    p["ffmpeg"], p["ffmpeg_target"] = (None, None) if ffmpeg.find() or plattform.MAC else ffmpeg.offer()
    p["weights"] = engines.weights([(MODEL_DIR / name, MODEL_URL + name, sha) for name, sha in FILES.items()])
    p["size"] = engines.total_size(p) + (p["ffmpeg"][2] if p["ffmpeg"] else 0)
    return p


def install(p: dict, progress, cancel):
    done = ffmpeg.install(p["ffmpeg"], p["ffmpeg_target"], progress, cancel, 0, p["size"]) if p["ffmpeg"] else 0
    engines.install(p, llamacpp.SERVER_DIR, llamacpp.SERVER_EXE, llamacpp._FOLDER_RE, progress, cancel, done)


def old_files() -> list[Path]:
    """Programm und Modelle von whisper.cpp, die nichts mehr braucht."""
    programs = [d for d in llamacpp.SERVER_DIR.glob("whisper-b*") if _OLD_PROGRAM.match(d.name) and d.is_dir()]
    return programs + [f for name in _OLD_MODELS if (f := _OLD_MODEL_DIR / name).is_file()]


def old_size() -> int:
    """So viele Bytes belegen sie."""
    return sum(f.stat().st_size for old in old_files() for f in ([old] if old.is_file() else old.rglob("*"))
               if f.is_file())


def remove_old_files():
    """In den Papierkorb damit; was sonst noch im Ordner liegt, bleibt."""
    for old in old_files():
        plattform.recycle(old)
    if _OLD_MODEL_DIR.is_dir() and not any(_OLD_MODEL_DIR.iterdir()):
        _OLD_MODEL_DIR.rmdir()


# ---------------------------------------------------------------- Abschreiben

def _samples(audio: Path) -> array.array:
    """Aufnahme in 16 kHz mono. Die vom Mikrofon ist schon so, alles andere wandelt ffmpeg um."""
    raw = None
    try:
        with wave.open(str(audio), "rb") as w:
            if (w.getnchannels(), w.getsampwidth(), w.getframerate()) == (1, 2, RATE):
                raw = w.readframes(w.getnframes())
    except (wave.Error, EOFError):
        pass
    if raw is None:
        if not ffmpeg.find():
            raise RuntimeError(tr('Zum Lesen von „{0}“ fehlt ffmpeg – bitte unter Einstellungen → Sprache die '
                                  'Spracherkennung aktualisieren.', audio.name) if not plattform.MAC else tr(
                'ffmpeg fehlt – unter macOS bitte mit Homebrew installieren: brew install ffmpeg'))
        raw = ffmpeg.run(["-i", str(audio), "-vn", "-ac", "1", "-ar", str(RATE), "-f", "s16le", "-"], timeout=1800)
    samples = array.array("h", raw[:len(raw) // 2 * 2])
    # Zu völliger Stille (stummes Mikrofon) erfindet das Modell Sätze, zu leisestem Rauschen nicht
    silence, noise = array.array("h", bytes(2 * BLOCK)), array.array("h", random.choices((-1, 0, 1), k=BLOCK))
    for i in range(0, len(samples), BLOCK):
        block = samples[i:i + BLOCK]
        if block == silence[:len(block)]:
            samples[i:i + BLOCK] = noise[:len(block)]
    return samples


def _pieces(samples: array.array):
    """Stücke, die das Modell auf einmal nimmt. Getrennt wird in der leisesten halben Sekunde der letzten 20 – meist
    zwischen zwei Sätzen."""
    start = 0
    while len(samples) - start > LONGEST:
        first = start + LONGEST - 20 * RATE
        loud = [sum(v * v for v in samples[i:i + BLOCK:4]) for i in range(first, start + LONGEST, BLOCK)]
        quiet = min(range(len(loud) - PAUSE + 1), key=lambda i: sum(loud[i:i + PAUSE]))
        cut = first + quiet * BLOCK + PAUSE * BLOCK // 2
        yield samples[start:cut]
        start = cut
    yield samples[start:]


class Engine(ManagedServer):
    """llama-server mit dem Modell. Er läuft nur, solange jemand etwas abschreiben lässt („with“); mehrere Aufnahmen
    zugleich teilen sich einen."""

    def __init__(self):
        self.lines = deque(maxlen=40)  # letzte Zeilen für die Fehlermeldung
        super().__init__(self.lines.append)
        self._users, self._key = 0, ""

    def __enter__(self):
        with self._start_lock:
            if not self.is_running():
                self._launch()
            self._users += 1
        return self

    def __exit__(self, *_):
        with self._start_lock:
            self._users -= 1
            if not self._users:
                self.stop()

    def _launch(self):
        exe = find_server()
        self.lines.clear()
        self.port, self._key = _free_port(), secrets.token_urlsafe(32)
        # Kein --no-warmup: damit stürzt llama.cpp bei diesem Modell ab
        args = [exe, "-m", str(MODEL_DIR / MODEL), "--mmproj", str(MODEL_DIR / PROJECTOR), "--host", "127.0.0.1",
                "--port", str(self.port), "--no-webui", "--device", "none", "--no-mmproj-offload"]
        # CHAT_INPUT_SPECIAL: die Marken in write() auswerten – Vorgabe, aber für „clean“ unverzichtbar
        self.proc = self._spawn(args, exe, {"LLAMA_API_KEY": self._key, "LLAMA_ARG_CHAT_INPUT_SPECIAL": "1"})
        self._watch(self.proc, "")
        deadline = time.monotonic() + START_TIMEOUT
        while self.is_running() and time.monotonic() < deadline:
            try:
                with _local.open(f"{self.base_url}/health", timeout=2):
                    return
            except OSError:  # lädt noch
                time.sleep(0.05)
        error = self._error()
        self.stop()
        raise error

    def _error(self, text: str = "") -> RuntimeError:
        """Warum es nicht ging: text, sonst was llama-server zuletzt gemeldet hat."""
        if not self.is_running():
            self._pump.join(2)  # erst alles lesen
        lines = [line.strip() for line in self.lines if line.strip()]
        if any("unknown model architecture" in line or "unknown projector type" in line for line in lines):
            return RuntimeError(tr('Dein llama.cpp ist zu alt für die Spracherkennung – bitte unter Einstellungen → '
                                   'Modelle aktualisieren.'))
        return RuntimeError(tr('Spracherkennung fehlgeschlagen: ') + (text or engines.reason(lines)))

    def write(self, samples: array.array, language: str) -> str:
        """Ein Stück abschreiben."""
        wav = io.BytesIO()
        with wave.open(wav, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(RATE)
            w.writeframes(samples.tobytes())
        audio = {"data": base64.b64encode(wav.getvalue()).decode(), "format": "wav"}
        # „clean“ lässt „ähm“ und Wiederholungen weg – /v1/audio/transcriptions schreibt immer wörtlich
        body = {"messages": [{"role": "system", "content": f"<|clean|><|{language}|>"},
                             {"role": "user", "content": [{"type": "input_audio", "input_audio": audio}]}],
                "temperature": 0, "max_tokens": MAX_TOKENS}
        request = urllib.request.Request(f"{self.base_url}/v1/chat/completions", json.dumps(body).encode(), {
            "Content-Type": "application/json", "Authorization": f"Bearer {self._key}"})
        try:
            with _local.open(request, timeout=600) as r:
                return (json.load(r)["choices"][0]["message"]["content"] or "").strip()
        except urllib.error.HTTPError as e:
            with e:
                raise self._error(_error_message(e.read().decode("utf-8", "replace"))) from None
        except OSError as e:
            raise self._error("" if not self.is_running() else str(e)) from e


_engine = Engine()


def transcribe(audio: Path, language: str = "de") -> str:
    """Audiodatei → Text, ein Stück pro Zeile. Blockiert – im Thread aufrufen."""
    if not ready():
        raise RuntimeError(tr('Die Spracherkennung ist noch nicht installiert (Einstellungen → Sprache).'))
    samples = _samples(Path(audio))
    if len(samples) < SHORTEST:
        return ""
    with _engine:
        return "\n".join(text for piece in _pieces(samples) if (text := _engine.write(piece, language)))


def shutdown():
    """Beim Schließen von Monhip mitten im Abschreiben – unter macOS liefe llama-server sonst weiter."""
    _engine.stop()


# ---------------------------------------------------------------- Mikrofon

# Linux: Aufnahmeprogramme (Name, Argumente vor der Zieldatei) – WAV 16 kHz mono, 16 Bit
RECORDERS = (("pw-record", ("--rate", "16000", "--channels", "1", "--format", "s16")),
             ("parecord", ("--rate=16000", "--channels=1", "--format=s16le", "--file-format=wav")),
             ("arecord", ("-q", "-f", "S16_LE", "-r", "16000", "-c", "1", "-t", "wav")))
# macOS hat kein Aufnahmeprogramm: ffmpeg (AVFoundation „:0“) oder rec aus SoX, beide über Homebrew; beide
# schließen die Datei nach SIGINT sauber ab.
MAC_RECORDERS = (("ffmpeg", ("-hide_banner", "-loglevel", "error", "-f", "avfoundation", "-i", ":0", "-ar", "16000",
                             "-ac", "1", "-sample_fmt", "s16", "-y")),
                 ("rec", ("-q", "-r", "16000", "-c", "1", "-b", "16")))


class Recorder:
    """Aufnahme vom Standard-Mikrofon als WAV 16 kHz mono (wie das Modell es erwartet). Nur aus dem Tk-Thread."""

    ALIAS = "monhip_aufnahme"

    def __init__(self):
        self.active = False
        self.started = 0.0
        if os.name == "nt":
            self._send = ctypes.windll.winmm.mciSendStringW
            self._send.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint, ctypes.c_void_p]
            self._error = ctypes.windll.winmm.mciGetErrorStringW
            self._error.argtypes = [ctypes.c_uint, ctypes.c_wchar_p, ctypes.c_uint]

    def _mci(self, command: str):
        if os.name != "nt":
            raise RuntimeError(tr('Aufnahme geht nur unter Windows.'))
        err = self._send(command, None, 0, None)
        if err:
            buf = ctypes.create_unicode_buffer(256)
            self._error(err, buf, 255)
            raise RuntimeError(buf.value or tr('MCI-Fehler {0}', err))

    def _close(self):
        try:
            self._mci(f"close {self.ALIAS}")
        except RuntimeError:
            pass

    def start(self):
        self._close()
        self._mci(f"open new type waveaudio alias {self.ALIAS}")
        try:
            self._mci(f"set {self.ALIAS} time format ms bitspersample 16 channels 1 samplespersec 16000 "
                      "bytespersec 32000 alignment 2")
            self._mci(f"record {self.ALIAS}")
        except RuntimeError:
            self._close()
            raise
        self.active, self.started = True, time.time()

    def seconds(self) -> float:
        return time.time() - self.started if self.active else 0.0

    def stop(self) -> Path:
        TEMP_DIR.mkdir(parents=True, exist_ok=True)
        path = TEMP_DIR / datetime.now().strftime("Diktat %Y-%m-%d %H-%M-%S.wav")
        try:
            self._mci(f"stop {self.ALIAS}")
            self._mci(f'save {self.ALIAS} "{path}"')
        finally:
            self._close()
            self.active = False
        return path

    def cancel(self):
        self._close()
        self.active = False


class LinuxRecorder(Recorder):
    """stop() beendet das Aufnahmeprogramm mit SIGINT – die WAV wird sauber abgeschlossen."""

    def __init__(self):
        super().__init__()
        self._proc: subprocess.Popen | None = None
        self._file: Path | None = None

    def start(self):
        self.cancel()
        for name, args in MAC_RECORDERS if plattform.MAC else RECORDERS:
            exe = plattform.which(name)
            if exe:
                break
        else:
            if plattform.MAC:
                raise RuntimeError(tr('Für die Aufnahme braucht Monhip unter macOS ffmpeg oder SoX – mit Homebrew: '
                                      'brew install ffmpeg'))
            raise RuntimeError(tr('Für die Aufnahme fehlt pw-record, parecord oder arecord (Paket pipewire-bin, '
                                  'pulseaudio-utils bzw. alsa-utils).'))
        TEMP_DIR.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix="aufnahme-", suffix=".wav", dir=TEMP_DIR)
        os.close(fd)  # nur den Namen reservieren
        self._file = Path(name)
        try:
            self._proc = plattform.popen([exe, *args, str(self._file)], bound=True, stdin=subprocess.DEVNULL,
                                         stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        except OSError as e:
            self._cleanup()
            raise RuntimeError(str(e)) from e
        time.sleep(0.2)
        if self._proc.poll() is not None:  # kein Mikrofon, Gerät belegt …
            err = self._proc.stderr.read().decode("utf-8", "replace").strip()
            self._cleanup()
            raise RuntimeError(err.splitlines()[-1] if err else tr('{0} hat sofort aufgehört.', name))
        self.active, self.started = True, time.time()

    def _finish(self):
        proc, self._proc = self._proc, None
        if proc and proc.poll() is None:
            proc.send_signal(signal.SIGINT)
            try:
                proc.wait(5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        if proc and proc.stderr:
            proc.stderr.close()

    def _cleanup(self):
        self._finish()
        if self._file:
            self._file.unlink(missing_ok=True)
            self._file = None

    def stop(self) -> Path:
        TEMP_DIR.mkdir(parents=True, exist_ok=True)
        path = TEMP_DIR / datetime.now().strftime("Diktat %Y-%m-%d %H-%M-%S.wav")
        try:
            self._finish()
            if not self._file or not self._file.is_file() or self._file.stat().st_size <= 44:  # nur der WAV-Kopf
                raise RuntimeError(tr('Die Aufnahme ist leer – war das Mikrofon an?'))
            self._file.replace(path)
            self._file = None
        finally:
            self._cleanup()
            self.active = False
        return path

    def cancel(self):
        self._cleanup()
        self.active = False


if os.name != "nt":
    Recorder = LinuxRecorder  # noqa: F811 – monhip.py legt speech.Recorder() an
