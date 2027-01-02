"""Vorlesen mit Supertonic 3: ein Modell mit zehn Stimmen, das Deutsch und Englisch spricht. audio.cpp hält es als
Server geladen und rechnet auf dem Prozessor. Programm nach server/vorlesen-b909-cpu/, Modell nach
modelle/stimmen/Supertonic-3/."""

import array
import http.client
import io
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import time
import unicodedata
import urllib.error
import urllib.request
import wave
from collections import deque
from pathlib import Path

import downloads
import engines
import llamacpp
import plattform
from backend import ManagedServer, _error_message, _free_port, _local
from i18n import tr

NAME = "Supertonic 3"
SERVER_DIR = llamacpp.SERVER_DIR
MODEL_DIR = plattform.DATA_DIR / "modelle" / "stimmen" / "Supertonic-3"
TAG, FOLDER = "v0.9.9", "vorlesen-b909-cpu"  # geprüfte Fassung von audio.cpp; v0.9.5 kennt dieses Modell noch nicht
RELEASE_URL = "https://api.github.com/repos/0xShug0/audio.cpp/releases/tags/" + TAG
MODEL = "supertonic-3-q8_0.gguf"
MODEL_URL = ("https://huggingface.co/audio-cpp/audio.cpp-gguf/resolve/0dc9c9307387635eb7731ae879671026c6994824/"
             "Supertonic-3-GGUF/" + MODEL)
MODEL_SHA256 = "9afe45ae82a5ffa0a4f0ec4d375ad280a7a2c126e8e1d0699d90514eabc7b918"
LICENSE = tr('Supertonic 3: Lizenz OpenRAIL-M – frei nutzbar, auch kommerziell, nur nicht für schädliche Zwecke.')
EXE = plattform.exe("audiocpp_server")
_FOLDER_RE = re.compile(r"vorlesen-b(\d+)-(.+)$")
THREADS = max(2, min(8, (os.cpu_count() or 4) // 2))
START_TIMEOUT = 60           # Sekunden fürs Laden von einer langsamen Platte
SPEED = 1.05                 # übliches Tempo des Modells
GAIN = 7                     # dB – so laut wie Piper
PAUSE, SHORT_PAUSE = 0.35, 0.15  # Sekunden nach einem Satz bzw. mitten in einem geteilten
# Alles außer den Zeichen, die das Modell kennt (soweit für Deutsch und Englisch nötig) – an anderen scheitert es
_UNKNOWN = re.compile("[^ !\"$%&'()*+,./0-9:;<=>?A-Za-z^{}~£§°±×÷€ÆæØøŁłŒœß\u0300-\u0304\u0306-\u030c\u0327\u0328"
                      "Α-Ρα-ωΣ-ΩА-ИК-ик-я-]+")


# ---------------------------------------------------------------- Installiert?

def find_server() -> Path | None:
    return engines.find_program(SERVER_DIR, _FOLDER_RE, EXE, kind="cpu")


def model_ready() -> bool:
    return (MODEL_DIR / MODEL).is_file()


def ready() -> bool:
    return bool(find_server() and model_ready())


def describe() -> str:
    if not find_server():
        return tr('Noch nicht installiert.')
    return f"{NAME} (audio.cpp)" + ("" if model_ready() else tr(' · Modell fehlt noch'))


# ---------------------------------------------------------------- Herunterladen

def asset_ending(windows: bool | None = None, machine: str | None = None, mac: bool | None = None) -> str | None:
    """Endung des passenden Programms auf GitHub, None ohne. „portable“ läuft auf jedem Prozessor, ohne den Zusatz
    stürzt es ohne AVX-512 ab."""
    if plattform.WINDOWS if windows is None else windows:
        return "windows-x64-cpu-portable.zip"
    machine = (platform.machine() if machine is None else machine).lower()
    arm = machine in ("arm64", "aarch64")
    if not arm and machine not in ("x86_64", "amd64"):
        return None
    if plattform.MAC if mac is None else mac:
        return "macos-arm64-metal.tar.gz" if arm else "macos-x64-cpu.tar.gz"
    return f"ubuntu-{'arm64' if arm else 'x64'}-cpu-portable.tar.gz"


def plan() -> dict:
    """Was fehlt (Netzwerk, im Thread)."""
    p = {"tag": TAG, "target": SERVER_DIR / FOLDER, "program": []}
    if not (p["target"] / EXE).is_file():
        ending = asset_ending()
        if not ending:
            raise RuntimeError(tr('Für diesen Prozessor gibt es {0} nicht als fertiges Programm.', "audio.cpp"))
        asset = next((a for a in downloads.get_json(RELEASE_URL).get("assets", [])
                      if "-bin-" in a["name"] and a["name"].endswith(ending)), None)
        if not asset:
            raise RuntimeError(tr('Auf GitHub wurde keine passende Version von {0} gefunden.', "audio.cpp"))
        p["program"] = [downloads.asset_file(asset)]
    p["weights"] = engines.weights([(MODEL_DIR / MODEL, MODEL_URL, MODEL_SHA256)])
    p["size"] = engines.total_size(p)
    return p


def install(p: dict, progress, cancel):
    engines.install(p, SERVER_DIR, EXE, _FOLDER_RE, progress, cancel)


# ---------------------------------------------------------------- Sprechen

class Server(ManagedServer):
    """audiocpp_server mit dem Modell: say(satz) → WAV-Datei in folder; startet von selbst. Nur aus einem Thread."""

    key = NAME  # Stimme und Tempo wechseln ohne neuen Start

    def __init__(self, folder: Path):
        self.lines: deque = deque(maxlen=20)  # letzte Zeilen für die Fehlermeldung
        super().__init__(self.lines.append)
        self.folder, self.count = folder, 0

    def _launch(self):
        exe = find_server()
        self.port = _free_port()
        config = self.folder / "server.json"
        config.write_text(json.dumps({
            "host": "127.0.0.1", "port": self.port, "backend": "cpu", "threads": THREADS, "lazy_load": False,
            "output_gain_db": GAIN, "peak_policy": "lookahead", "ceiling_dbfs": -1,
            "models": [{"id": "tts", "family": "supertonic", "path": str(MODEL_DIR / MODEL), "task": "tts",
                        "mode": "offline"}]}), encoding="utf-8")
        # Beim Laden legt er Beilagen des Modells (57 MB) im Temp-Ordner ab und lässt sie dort liegen
        temp = self.folder / "modell"
        temp.mkdir(exist_ok=True)
        self.proc = self._spawn([str(exe), "--config", str(config), "--no-ui"], exe,
                                dict.fromkeys(("TMP", "TEMP", "TMPDIR"), str(temp)))
        self._watch(self.proc, "")
        deadline = time.monotonic() + START_TIMEOUT
        while self.is_running() and time.monotonic() < deadline:
            with socket.socket() as s:
                s.settimeout(0.05)  # sonst probiert es Windows zwei Sekunden lang, solange noch niemand zuhört
                if not s.connect_ex(("127.0.0.1", self.port)):
                    return
            time.sleep(0.02)  # lädt noch
        error = self._error()
        self.close()
        raise error

    def _error(self, text: str = "") -> RuntimeError:
        if not self.is_running():
            self._pump.join(2)  # erst alles lesen
        return RuntimeError(tr('Die Sprachausgabe ({0}) ist gescheitert: {1}', NAME, text or engines.reason(
            [line.strip() for line in self.lines if line.strip()])))

    def _crashed(self) -> bool:
        """Die Verbindung reißt ab, kurz bevor das Programm zu Ende ist."""
        proc = self.proc
        try:
            return proc is None or proc.wait(1) is not None
        except subprocess.TimeoutExpired:
            return False

    def say(self, sentence: str, voice: str, speed: float, language: str) -> Path:
        """Ein Satz → fertige WAV-Datei (blockiert); speed: 1 = üblich, größer = schneller."""
        text = speakable(sentence)
        self.count += 1
        path = self.folder / f"{self.count:05d}.wav"
        if not text:
            path.write_bytes(_silence(PAUSE))
            return path
        if not self.is_running():
            self._launch()
        body = {"model": "tts", "input": text, "voice": voice, "language": language, "seed": 1234,
                "options": {"speed": round(SPEED * speed, 3)}}  # mit festem seed klingt ein Satz immer gleich
        request = urllib.request.Request(f"{self.base_url}/v1/audio/speech", json.dumps(body).encode(),
                                         {"Content-Type": "application/json"})
        try:
            with _local.open(request, timeout=120) as r:
                wav = r.read()
        except urllib.error.HTTPError as e:
            with e:
                raise self._error(_error_message(e.read().decode("utf-8", "replace"))) from None
        except (OSError, http.client.HTTPException) as e:
            raise self._error("" if self._crashed() else str(e)) from e
        path.write_bytes(trimmed(wav, PAUSE if sentence[-1:] in ".!?:;…" else SHORT_PAUSE))
        return path

    def close(self):
        self.stop()
        shutil.rmtree(self.folder / "modell", ignore_errors=True)


def speakable(text: str) -> str:
    """Nur Zeichen, die das Modell kennt; "" = darin ist nichts zum Sprechen."""
    text = _UNKNOWN.sub(" ", unicodedata.normalize("NFKD", text))  # es zerlegt „é“ selbst in e und Akzent
    text = " ".join(unicodedata.normalize("NFC", text).split())
    return text if any(c.isalnum() for c in text) else ""


def _silence(seconds: float, rate: int = 44100) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(bytes(2 * int(rate * seconds)))
    return out.getvalue()


def trimmed(wav: bytes, pause: float) -> bytes:
    """Das Modell legt zusammen über eine Sekunde Stille um jeden Satz – stattdessen dahinter pause Sekunden."""
    with wave.open(io.BytesIO(wav), "rb") as w:
        params, samples = w.getparams(), array.array("h", w.readframes(w.getnframes()))
    block = params.framerate // 100
    loud = [max(max(b), -min(b)) for i in range(0, len(samples) - block + 1, block) if (b := samples[i:i + block])]
    heard = [i for i, v in enumerate(loud) if v > max(loud) / 300]  # leiser ist auch kein ausklingendes „s“
    samples = samples[max(0, heard[0] - 3) * block:(heard[-1] + 5) * block] if heard else samples[:0]
    samples.frombytes(bytes(2 * int(params.framerate * pause)))
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setparams(params)
        w.writeframes(samples.tobytes())
    return out.getvalue()
