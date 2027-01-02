"""Spracherkennung mit Cohere Transcribe 2 Nano: llama.cpp, das auch den Chat rechnet, schreibt auf dem Prozessor ab –
der Grafikspeicher bleibt dem Sprachmodell. Modell in modelle/spracherkennung/. Beim Diktieren entsteht der Text schon,
während das Mikrofon läuft."""

import array
import base64
import ctypes
import heapq
import io
import json
import os
import random
import re
import secrets
import signal
import struct
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
import wave
from collections import deque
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
TOKENS = 17                  # gut das Doppelte von dem, was jemand in einer Sekunde sagt

# Diktieren
EVERY = 0.5                  # so oft (Sekunden) hört das Modell neu hin
THREADS = 4                  # mehr macht es kaum schneller, belastet den Rechner aber doppelt
HUSH = 3 * BLOCK             # so lange nach dem letzten Ton ist das letzte Wort sicher zu Ende
FAINT = 30                   # leiser als das spricht niemand: das Mikrofon ist stumm
ENOUGH = 8 * RATE            # ab dieser Länge wird ein fertiger Satz festgeschrieben …
TOO_MUCH = 20 * RATE         # … und ab dieser auf jeden Fall etwas, sonst dauert jeder Durchgang zu lange
SURE = 5                     # so viele Wörter später weiß das Modell, ob der Satz zu Ende war
UNHEARD = 3 * RATE           # so viel bleibt, wenn nichts zu verstehen war – vielleicht fängt gerade ein Wort an
SLOWEST = 10                 # mehr Blöcke braucht niemand für ein Wort – sonst hat das Modell etwas überhört
ENDING = " .,;:!?…"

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
    return _with_noise(array.array("h", raw[:len(raw) // 2 * 2]))


def _with_noise(samples: array.array) -> array.array:
    """Zu völliger Stille (stummes Mikrofon) erfindet das Modell Sätze, zu leisestem Rauschen nicht."""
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
        cut = _quietest(samples, start + LONGEST - 20 * RATE, start + LONGEST)
        yield samples[start:cut]
        start = cut
    yield samples[start:]


def _once(text: str) -> str:
    """Bei viel Lärm verfängt sich das Modell manchmal und schreibt dieselben Wörter bis zum Schluss."""
    return re.sub(r"\b(\w.{0,80}?)(?:\W+\1\b){7,}", r"\1", text, flags=re.S)


def _power(samples: array.array) -> list[int]:
    """Wie laut jeder volle Block ist."""
    return [sum(v * v for v in samples[i:i + BLOCK:4]) for i in range(0, len(samples) - BLOCK + 1, BLOCK)]


def _quietest(samples: array.array, first: int, last: int) -> int:
    """Mitte der leisesten halben Sekunde zwischen first und last."""
    loud = _power(samples[first:last])
    quiet = min(range(len(loud) - PAUSE + 1), key=lambda i: sum(loud[i:i + PAUSE]))
    return first + quiet * BLOCK + PAUSE * BLOCK // 2


def _pauses(voice: str, after: int) -> list[int]:
    """Stellen kurz nach dem letzten Ton vor jeder Pause, hinter der noch mindestens so viele Blöcke kommen."""
    return [(pause.start() + max(pause[0].find("--"), 0) + 2) * BLOCK
            for pause in re.finditer(r"(?<=x)[-o]{3,}(?=x)|(?<=[xo])-{3,}(?=o)", voice)
            if len(voice) - pause.end() >= after]


def _voice(samples: array.array) -> str:
    """Für jeden vollen Block „x“, wenn jemand spricht, „o“ für alles Leisere (jemand atmet oder ist vom Mikrofon weg)
    und „-“, wenn nur noch das Grundrauschen zu hören ist."""
    loud = _power(samples)
    speech = min(heapq.nlargest(10, loud), default=0) / 100  # ein Zehntel so laut wie die lauteste Sekunde
    noise = max(heapq.nsmallest(PAUSE, loud), default=0) * 10  # dreimal so laut wie die leiseste halbe
    some = max(min(speech, noise), FAINT ** 2 * BLOCK / 4)
    return "".join("x" if v >= max(speech, some) else "o" if v >= some else "-" for v in loud)


class Engine(ManagedServer):
    """llama-server mit dem Modell. Er läuft nur, solange jemand etwas abschreiben lässt („with“); mehrere Aufnahmen
    zugleich teilen sich einen."""

    def __init__(self, threads: int = 0):
        """threads: 0 überlässt es llama.cpp."""
        self.lines = deque(maxlen=40)  # letzte Zeilen für die Fehlermeldung
        super().__init__(self.lines.append)
        self._users, self._key, self._threads = 0, "", threads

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
                "--port", str(self.port), "--no-webui", "--device", "none", "--no-mmproj-offload",
                *(["--threads", str(self._threads)] if self._threads else [])]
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

    def texts(self, samples: array.array, language: str) -> list[str]:
        """Beliebig lange Aufnahme abschreiben, Stück für Stück."""
        return [text for piece in _pieces(samples) if (text := self.write(piece, language))]

    def words(self, samples: array.array, language: str) -> list[str]:
        return " ".join(self.texts(samples, language)).split()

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
                "temperature": 0, "max_tokens": TOKENS * (2 + len(samples) // RATE)}
        request = urllib.request.Request(f"{self.base_url}/v1/chat/completions", json.dumps(body).encode(), {
            "Content-Type": "application/json", "Authorization": f"Bearer {self._key}"})
        try:
            with _local.open(request, timeout=600) as r:
                return _once((json.load(r)["choices"][0]["message"]["content"] or "").strip())
        except urllib.error.HTTPError as e:
            with e:
                raise self._error(_error_message(e.read().decode("utf-8", "replace"))) from None
        except OSError as e:
            raise self._error("" if not self.is_running() else str(e)) from e


_engine, _dictating = Engine(), Engine(THREADS)


def transcribe(audio: Path, language: str = "de") -> str:
    """Audiodatei → Text, ein Stück pro Zeile. Blockiert – im Thread aufrufen."""
    if not ready():
        raise RuntimeError(tr('Die Spracherkennung ist noch nicht installiert (Einstellungen → Sprache).'))
    samples = _samples(Path(audio))
    if len(samples) < SHORTEST:
        return ""
    with _engine:
        return "\n".join(_engine.texts(samples, language))


def dictate(recorder, language: str, show) -> bool:
    """Abschreiben, während recorder noch aufnimmt; am Ende: Wurde etwas erkannt? Blockiert – im Thread aufrufen.

    Das laufende Stück hört sich das Modell immer wieder ganz an, denn mit mehr Zusammenhang ändern sich seine Wörter
    noch. show(fertig, vorläufig) setzt beides ein. Antwortet es False, hat der Nutzer den vorläufigen Text angefasst:
    Der bleibt dann, wie er ist, und danach geht es weiter."""
    begin = heard = 0       # Anfang des laufenden Stücks und wie viel davon das Modell kennt
    since = missed = 0      # seit wann dabei zu wenige Wörter herauskommen, und wie viele Blöcke zu viel das sind
    words, shown = [], ""   # sein Text und was davon dasteht
    going_on, before, found = "", {}, False  # erstes Wort, wenn nur ein Satz weitergeht; für _settle
    with _dictating:
        while True:
            started, last = time.monotonic(), not recorder.active  # erst fragen, dann lesen, sonst fehlt das Ende
            samples = _with_noise(recorder.sound(begin))
            voice = _voice(samples)
            size, over = len(samples), len(voice.rstrip("-")) * BLOCK + HUSH  # dann ist das letzte Wort sicher zu Ende
            known, cut, done, rest = heard, 0, [], words
            if "x" in voice and heard < min(size, over) and size >= SHORTEST:  # sonst hat niemand weitergeredet
                rest, heard = _dictating.words(samples, language), size
                gained = max(len(rest) - len(words), _bare(rest) != _bare(words))
                missed = max(0, missed + len(voice[known // BLOCK:].replace("-", "")) - SLOWEST * gained)
                since = since if missed else size
                if rest and _bare(rest[:1]) == going_on:
                    rest[0] = rest[0][0].lower() + rest[0][1:]
            if not rest:
                cut, since, missed = max(0, size - UNHEARD), size, 0
            elif missed >= (SLOWEST / 2 if last else 2 * SLOWEST):
                cut, done, rest = _overheard(samples, voice, rest, since, before, language)
                since, missed = size, 0
            if size >= ENOUGH and not cut and not last:
                cut, done, rest = _settle(samples, voice, rest, before, language)
            if last:
                done, rest = done + rest, []
            text = " ".join(rest)
            if size < over:  # mitten im Satz ist noch kein Satzende
                text = text.rstrip(ENDING)
                if text == shown.rstrip(ENDING):  # erst ein halbes Wort mehr: nichts flackern lassen
                    text = shown
            if (done or text != shown) and not show(" ".join(done), text):
                begin, heard, since, missed, words, shown, going_on, before = begin + known, 0, 0, 0, [], "", "", {}
                continue
            found = found or bool(done or rest)
            if last:
                return found
            begin, heard, since, words, shown = begin + cut, max(0, heard - cut), max(0, since - cut), rest, text
            if cut:
                going_on, before = _bare(rest[:1]) if rest and rest[0][0].islower() else "", {}
            while recorder.active and time.monotonic() < started + EVERY:
                time.sleep(0.02)


def _settle(samples: array.array, voice: str, words: list[str], before: dict, language: str) -> tuple[int, list, list]:
    """(Ende, Wörter, Wörter danach) vom fertigen Teil des laufenden Stücks. Geschnitten wird in einer Pause nach einem
    Satz. Ob er dort zu Ende war oder jemand nur nachdachte, weiß das Modell erst ein paar Wörter später. Welche Wörter
    vor der Pause kamen und welche danach, verraten ihm die beiden Teile (before merkt sich den ersten)."""
    long = len(samples) >= TOO_MUCH
    ends = [n for n, word in enumerate(words[:-SURE], 1) if re.search(r"[.?!]\W*$", word)]
    if not ends and not long:
        return 0, [], words
    spots = _pauses(voice, 10)
    if long:  # zur Not mitten im Satz, zuletzt an der leisesten Stelle
        spots.insert(0, _quietest(samples, len(samples) - 15 * RATE, len(samples)))
    for end in reversed(spots):
        new = end not in before
        if new:
            before[end] = _dictating.words(samples[:end], language)
        n = len(before[end])
        if long or n in ends:
            after = _dictating.words(samples[end:], language)
            if _bare(after)[:6] == _bare(words[n:])[:6]:  # manchmal übergeht es, was kurz vor der Pause kam
                return end, words[:n], words[n:]
        if new and not long:  # eine Pause je Durchgang, sonst hinkt der Text hinterher
            break
    return (end, before[end], after) if long else (0, [], words)


def _overheard(samples: array.array, voice: str, words: list[str], since: int, before: dict,
               language: str) -> tuple[int, list, list]:
    """Wie _settle, wenn jemand spricht, aber seit since kaum Wörter dazukommen: Nach einem Satz hört das Modell
    manchmal nicht weiter zu, etwa wenn nun jemand anders spricht. Den Rest schreibt es dann für sich ab."""
    spots = _pauses(voice, 3)
    if not spots or _bare(words).endswith(_bare(_dictating.words(samples[max(since, spots[-1]):], language))):
        return 0, [], words  # nichts verpasst, das war nur ein Geräusch
    for end in spots:
        if end not in before:
            before[end] = _dictating.words(samples[:end], language)
        if _bare(before[end]) == _bare(words):  # bis hierher reicht der Text
            return end, words, _dictating.words(samples[end:], language)
    return 0, [], words


def _bare(words: list[str]) -> str:
    """Nur die Buchstaben und Ziffern, klein: So sind Wörter auch mit anderen Satzzeichen gleich."""
    return re.sub(r"\W", "", "".join(words)).lower()


def shutdown():
    """Beim Schließen von Monhip mitten im Abschreiben – unter macOS liefe llama-server sonst weiter."""
    _engine.stop()
    _dictating.stop()


# ---------------------------------------------------------------- Mikrofon

# Linux: Aufnahmeprogramme (Name, Argumente vor der Zieldatei) – WAV 16 kHz mono, 16 Bit
RECORDERS = (("pw-record", ("--rate", "16000", "--channels", "1", "--format", "s16")),
             ("parecord", ("--rate=16000", "--channels=1", "--format=s16le", "--file-format=wav",
                           "--latency-msec=100")),  # sonst käme der Ton in Happen von bis zu zwei Sekunden
             ("arecord", ("-q", "-f", "S16_LE", "-r", "16000", "-c", "1", "-t", "wav")))
# macOS hat kein Aufnahmeprogramm: ffmpeg (AVFoundation „:0“) oder rec aus SoX, beide über Homebrew; beide
# schließen die Datei nach SIGINT sauber ab.
MAC_RECORDERS = (("ffmpeg", ("-hide_banner", "-loglevel", "error", "-f", "avfoundation", "-i", ":0", "-ar", "16000",
                             "-ac", "1", "-sample_fmt", "s16", "-flush_packets", "1", "-y")),
                 ("rec", ("-q", "-r", "16000", "-c", "1", "-b", "16")))


class _Buffer(ctypes.Structure):
    """Ein Block der Aufnahme, den Windows füllt (WAVEHDR)."""
    _fields_ = [("data", ctypes.c_void_p), ("size", ctypes.c_uint32), ("filled", ctypes.c_uint32),
                ("user", ctypes.c_size_t), ("flags", ctypes.c_uint32), ("loops", ctypes.c_uint32),
                ("next", ctypes.c_void_p), ("reserved", ctypes.c_size_t)]
    DONE = 1

    def __init__(self):
        self.space = ctypes.create_string_buffer(2 * BLOCK)
        super().__init__(ctypes.addressof(self.space), 2 * BLOCK)


class Recorder:
    """Aufnahme vom Standard-Mikrofon, 16 kHz mono (wie das Modell es erwartet). sound() liest schon mit, während sie
    läuft; sie bleibt bis cancel() oder zur nächsten. Alles außer sound() nur aus dem Tk-Thread."""

    BUFFERS = 50  # fünf Sekunden: so lange darf der Rechner stocken, ohne dass etwas fehlt

    def __init__(self):
        self.active = False  # wird erst falsch, wenn sound() alles hat
        self.started = 0.0
        self._recorded = bytearray()
        self._device = self._collector = None
        self._ending = threading.Event()
        if os.name == "nt":
            self._winmm = ctypes.WinDLL("winmm")

    def _wave(self, function: str, *args):
        """waveIn… von Windows aufrufen; RuntimeError sagt, warum es nicht ging."""
        error = getattr(self._winmm, "waveIn" + function)(*args)
        if error:
            reason = ctypes.create_unicode_buffer(256)
            self._winmm.waveInGetErrorTextW(error, reason, 256)
            raise RuntimeError(reason.value or tr('Windows-Fehler {0}', error))

    def start(self):
        self.cancel()
        device, standard = ctypes.c_void_p(), ctypes.c_uint(-1)
        self._wave("Open", ctypes.byref(device), standard, struct.pack("<HHIIHHH", 1, 1, RATE, 2 * RATE, 2, 16, 0),
                   None, None, 0)
        self._device, self._buffers, self._next = device, [_Buffer() for _ in range(self.BUFFERS)], 0
        self._ending.clear()
        try:
            for buffer in self._buffers:
                self._wave("PrepareHeader", device, ctypes.byref(buffer), ctypes.sizeof(buffer))
                self._wave("AddBuffer", device, ctypes.byref(buffer), ctypes.sizeof(buffer))
            self._wave("Start", device)
        except RuntimeError:
            self.cancel()
            raise
        self._collector = threading.Thread(target=self._keep_collecting, daemon=True)
        self._collector.start()
        self.active, self.started = True, time.time()

    def _keep_collecting(self):
        while not self._ending.wait(0.05):
            self._collect()

    def _collect(self):
        """Volle Puffer der Reihe nach leeren und wieder anhängen."""
        while (buffer := self._buffers[self._next]).flags & buffer.DONE:
            self._recorded += ctypes.string_at(buffer.data, buffer.filled)
            buffer.flags &= ~buffer.DONE
            if not self._ending.is_set():
                self._winmm.waveInAddBuffer(self._device, ctypes.byref(buffer), ctypes.sizeof(buffer))
            self._next = (self._next + 1) % len(self._buffers)

    def sound(self, start: int = 0) -> array.array:
        """Was bis jetzt aufgenommen ist, ab dem Wert Nummer start."""
        return array.array("h", bytes(self._recorded[2 * start:]))

    def seconds(self) -> float:
        return time.time() - self.started if self.active else 0.0

    def stop(self):
        """Beenden. Die Aufnahme bleibt für sound()."""
        if self._device:
            self._ending.set()
            if self._collector:
                self._collector.join()
            self._winmm.waveInReset(self._device)  # gibt auch den angefangenen Puffer her
            self._collect()
            for buffer in self._buffers:
                self._winmm.waveInUnprepareHeader(self._device, ctypes.byref(buffer), ctypes.sizeof(buffer))
            self._winmm.waveInClose(self._device)
            self._device = self._collector = None
        self.active = False

    def cancel(self):
        """Beenden und verwerfen."""
        self.stop()
        self._recorded = bytearray()


class LinuxRecorder(Recorder):
    """Ein Aufnahmeprogramm schreibt eine WAV-Datei, sound() liest sie mit. stop() beendet es mit SIGINT, dann schreibt
    es noch alles hinein."""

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
            self.cancel()
            raise RuntimeError(str(e)) from e
        time.sleep(0.2)
        if self._proc.poll() is not None:  # kein Mikrofon, Gerät belegt …
            err = self._proc.stderr.read().decode("utf-8", "replace").strip()
            self.cancel()
            raise RuntimeError(err.splitlines()[-1] if err else tr('{0} hat sofort aufgehört.', name))
        self.active, self.started = True, time.time()

    def sound(self, start: int = 0) -> array.array:
        raw = b""
        try:
            with open(self._file or "", "rb") as f:
                head, at = f.read(4096), 12
                while head[at:at + 4] not in (b"data", b""):  # davor stehen das Format und manchmal Notizen
                    size = int.from_bytes(head[at + 4:at + 8], "little")
                    at += 8 + size + size % 2
                if head[at:]:
                    f.seek(at + 8 + 2 * start)
                    raw = f.read()
        except OSError:  # noch keine Aufnahme oder schon verworfen
            pass
        return array.array("h", raw[:len(raw) // 2 * 2])

    def stop(self):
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
        self.active = False

    def cancel(self):
        self.stop()
        if self._file:
            self._file.unlink(missing_ok=True)
            self._file = None


if os.name != "nt":
    Recorder = LinuxRecorder  # noqa: F811 – monhip.py legt speech.Recorder() an
