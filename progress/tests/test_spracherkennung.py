"""Tests für app/spracherkennung.py: Aufnahmen lesen und zerlegen, der Austausch mit llama-server (nachgestellt), Suchen
und Herunterladen – ohne Modell, Mikrofon und Netz: python -m unittest discover -s progress/tests -p
test_spracherkennung.py"""

import array
import json
import sys
import tempfile
import threading
import unittest
import wave
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "app"))

import downloads
import engines
import konfig
import spracherkennung as speech

RATE = speech.RATE
# Tut wie llama-server: lädt kurz, prüft den Schlüssel, nimmt höchstens 35 Sekunden und schreibt alles mit
LLAMA = '''
import base64, http.server, io, json, os, sys, time, wave
if os.environ["FAKE_ENDS"]:
    sys.exit(os.environ["FAKE_ENDS"])
ready = time.monotonic() + 0.3
def note(entry):
    with open(os.environ["FAKE_LOG"], "a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\\n")
class Llama(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass
    def answer(self, code, body):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)
    def do_GET(self):
        self.answer(200 if time.monotonic() > ready else 503, {})
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.headers["Authorization"] != "Bearer " + os.environ["LLAMA_API_KEY"]:
            return self.answer(401, {"error": {"message": "Invalid API Key"}})
        system, user = body["messages"]
        sound = user["content"][0]["input_audio"]
        with wave.open(io.BytesIO(base64.b64decode(sound["data"]))) as w:
            seconds, kind = w.getnframes() / w.getframerate(), [w.getnchannels(), w.getsampwidth(), w.getframerate()]
        if seconds > 35:
            return self.answer(400, {"error": {"message": "the audio may be too long"}})
        note({"system": system["content"], "seconds": seconds, "kind": kind, "pid": os.getpid()})
        self.answer(200, {"choices": [{"message": {"content": f" {seconds:.1f} " if seconds > 1 else None}}]})
note({"args": sys.argv[1:], "marks": os.environ.get("LLAMA_ARG_CHAT_INPUT_SPECIAL")})
http.server.ThreadingHTTPServer(("127.0.0.1", int(sys.argv[sys.argv.index("--port") + 1])), Llama).serve_forever()
'''


def loud(seconds: float) -> array.array:
    return array.array("h", [6000, -6000] * round(seconds * RATE / 2))


def quiet(seconds: float) -> array.array:
    return array.array("h", [3, -3] * round(seconds * RATE / 2))


class WithFolder(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.patch(speech, MODEL_DIR=self.dir / "modell")
        self.patch(speech.llamacpp, SERVER_DIR=self.dir / "server")

    def patch(self, target, **values):
        for name, value in values.items():
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def record(self, samples, rate=RATE, channels=1) -> Path:
        path = self.dir / "aufnahme.wav"
        with wave.open(str(path), "wb") as w:
            w.setnchannels(channels)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(samples.tobytes())
        return path

    def add_model(self):
        speech.MODEL_DIR.mkdir(parents=True, exist_ok=True)
        for name in speech.FILES:
            (speech.MODEL_DIR / name).touch()

    def add_llama(self, folder: str) -> str:
        exe = speech.llamacpp.SERVER_DIR / folder / speech.llamacpp.SERVER_EXE
        exe.parent.mkdir(parents=True)
        exe.touch()
        return str(exe)


class Samples(WithFolder):
    def test_long_recordings_are_cut_in_pauses(self):
        pauses, samples = [], array.array("h")
        for seconds in (28, 33, 30, 20, 12):
            samples += loud(seconds)
            pauses.append((len(samples), len(samples) + round(0.7 * RATE)))
            samples += quiet(0.7)
        pieces = list(speech._pieces(samples))
        self.assertEqual(sum(pieces, array.array("h")), samples)  # nichts fehlt, nichts doppelt
        self.assertLessEqual(max(map(len, pieces)), speech.LONGEST)
        cut = 0
        for piece in pieces[:-1]:
            cut += len(piece)
            self.assertTrue(any(start < cut < end for start, end in pauses), cut / RATE)

    def test_without_a_pause_it_cuts_anyway(self):
        pieces = list(speech._pieces(loud(80)))
        self.assertEqual(sum(map(len, pieces)), 80 * RATE)
        self.assertTrue(all(RATE < len(p) <= speech.LONGEST for p in pieces))

    def test_up_to_35_seconds_stay_in_one_piece(self):
        for samples in (array.array("h"), loud(1), loud(35)):
            self.assertEqual([len(p) for p in speech._pieces(samples)], [len(samples)])

    def test_dead_silence_gets_a_little_noise(self):
        """Zu völliger Stille erfindet das Modell Sätze."""
        speech_part = loud(0.5)
        zeros = lambda n: array.array("h", bytes(2 * n))  # noqa: E731
        got = speech._samples(self.record(zeros(RATE) + speech_part + zeros(350)))
        self.assertEqual(len(got), RATE + len(speech_part) + 350)
        self.assertEqual(got[RATE:RATE + len(speech_part)], speech_part)
        for silent in (got[:RATE], got[-350:]):
            self.assertEqual(set(silent), {-1, 0, 1})

    def test_own_recordings_need_no_ffmpeg(self):
        with mock.patch.object(speech.ffmpeg, "find", return_value=None), \
                mock.patch.object(speech.ffmpeg, "run") as run:
            self.assertEqual(speech._samples(self.record(loud(1))), loud(1))
        run.assert_not_called()

    def test_other_recordings_go_through_ffmpeg(self):
        other = self.dir / "Notiz „Ü“.mp3"
        other.write_bytes(b"ID3")
        for path in (other, self.record(loud(1), rate=44100, channels=2)):
            with mock.patch.object(speech.ffmpeg, "find", return_value=Path("ffmpeg")), \
                    mock.patch.object(speech.ffmpeg, "run", return_value=loud(1).tobytes() + b"\1") as run:
                self.assertEqual(speech._samples(path), loud(1))
            args = run.call_args.args[0]
            self.assertEqual(args[args.index("-i") + 1], str(path))
            self.assertEqual((args[args.index("-ar") + 1], args[args.index("-ac") + 1]), (str(RATE), "1"))

    def test_missing_ffmpeg_is_named(self):
        other = self.dir / "Notiz.mp3"
        other.write_bytes(b"ID3")
        with mock.patch.object(speech.ffmpeg, "find", return_value=None):
            for mac, text in ((False, "Notiz.mp3"), (True, "brew install ffmpeg")):
                with mock.patch.object(speech.plattform, "MAC", mac), self.assertRaisesRegex(RuntimeError, text):
                    speech._samples(other)


class Transcribe(WithFolder):
    def setUp(self):
        super().setUp()
        self.add_model()
        script, self.log = self.dir / "llama.py", self.dir / "log.jsonl"
        script.write_text(LLAMA, encoding="utf-8")
        self.env = {"FAKE_LOG": str(self.log), "FAKE_ENDS": "", "PYTHONIOENCODING": "utf-8"}
        spawn = speech.ManagedServer._spawn
        self.engine = speech.Engine()
        self.addCleanup(self.engine.stop)
        self.patch(speech, _engine=self.engine, find_server=lambda: "llama-server")
        self.patch(speech.Engine, _spawn=lambda engine, args, exe, env: spawn(
            engine, [sys.executable, str(script), *args[1:]], sys.executable, {**env, **self.env}))

    def entries(self) -> list[dict]:
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]

    def test_recording_becomes_text(self):
        text = speech.transcribe(self.record(loud(20) + quiet(1) + loud(20) + quiet(0.8)), "en")
        start, *asked = self.entries()
        lengths = [e["seconds"] for e in asked]
        self.assertEqual(text, "\n".join(f"{s:.1f}" for s in lengths))
        self.assertEqual((len(asked), round(sum(lengths), 1)), (2, 41.8))
        self.assertEqual({(e["system"], tuple(e["kind"])) for e in asked}, {("<|clean|><|en|>", (1, 2, RATE))})
        self.assertEqual(start["marks"], "1")  # sonst läse das Modell „<|clean|>“ als Text
        args = start["args"]
        self.assertEqual(args[args.index("-m") + 1], str(speech.MODEL_DIR / speech.MODEL))
        self.assertEqual(args[args.index("--mmproj") + 1], str(speech.MODEL_DIR / speech.PROJECTOR))
        self.assertEqual(args[args.index("--device") + 1], "none")  # der Grafikspeicher gehört dem Chat
        self.assertIn("--no-mmproj-offload", args)
        self.assertNotIn("--no-warmup", args)  # damit stürzt llama.cpp ab
        self.assertNotIn(self.engine._key, " ".join(args))
        self.assertFalse(self.engine.is_running())

    def test_nothing_recognized(self):
        self.assertEqual(speech.transcribe(self.record(loud(0.9))), "")
        self.assertEqual(len(self.entries()), 2)

    def test_a_click_is_no_dictation(self):
        for samples in (array.array("h"), loud(0.1)):
            self.assertEqual(speech.transcribe(self.record(samples)), "")
        self.assertFalse(self.log.exists())

    def test_recordings_at_the_same_time_share_one_server(self):
        path, got = self.record(loud(2)), []
        threads = [threading.Thread(target=lambda: got.append(speech.transcribe(path))) for _ in range(4)]
        with self.engine:
            for t in threads:
                t.start()
            for t in threads:
                t.join(20)
            self.assertTrue(self.engine.is_running())
        self.assertEqual(got, ["2.0"] * 4)
        self.assertEqual(len({e["pid"] for e in self.entries()[1:]}), 1)
        self.assertFalse(self.engine.is_running())

    def test_a_crashed_server_is_started_again(self):
        path = self.record(loud(2))
        with self.engine:
            self.engine.proc.kill()
            self.engine.proc.wait(10)
            self.assertEqual(speech.transcribe(path), "2.0")
        self.assertFalse(self.engine.is_running())

    def test_closing_the_app_ends_it(self):
        with self.engine:
            proc = self.engine.proc
            speech.shutdown()
            self.assertIsNotNone(proc.poll())
            with self.assertRaises(RuntimeError):
                self.engine.write(loud(2), "de")

    def test_reason_when_it_does_not_start(self):
        for output, text in (("error loading model: unknown model architecture: 'cohere_asr_v2'", "llama.cpp"),
                             ("info\nerror: out of memory\nexiting", "out of memory")):
            self.env["FAKE_ENDS"] = output
            with self.assertRaisesRegex(RuntimeError, text):
                speech.transcribe(self.record(loud(1)))
            self.assertFalse(self.engine.is_running())
            self.assertEqual(self.engine._users, 0)

    def test_reason_when_an_answer_fails(self):
        with mock.patch.object(speech, "LONGEST", 60 * RATE), self.assertRaisesRegex(RuntimeError, "may be too long"):
            speech.transcribe(self.record(loud(40)))
        self.assertFalse(self.engine.is_running())

    def test_not_installed(self):
        (speech.MODEL_DIR / speech.PROJECTOR).unlink()
        with self.assertRaises(RuntimeError):
            speech.transcribe(self.record(loud(1)))
        self.assertFalse(self.log.exists())


class Setup(WithFolder):
    def test_which_llama_cpp(self):
        self.patch(speech.llamacpp.plattform, which=lambda *_: None)
        self.assertIsNone(speech.find_server())
        old = self.add_llama(f"llama-b{speech.MIN_BUILD - 1}-bin-win-cuda-13.5-x64")
        self.assertIsNone(speech.find_server())
        unknown = self.add_llama("selbst-gebaut")  # Fassung unbekannt: einen Versuch wert
        self.assertEqual(speech.find_server(), unknown)
        new = self.add_llama(f"llama-b{speech.MIN_BUILD}-bin-ubuntu-cpu-x64")
        self.assertEqual(speech.find_server(), new)
        self.assertNotEqual(new, old)

    def test_ready_and_described(self):
        self.patch(speech.llamacpp.plattform, which=lambda *_: None)
        nothing = speech.describe()
        self.add_model()
        self.assertFalse(speech.ready())
        self.assertIn("llama.cpp", speech.describe())
        self.add_llama(f"llama-b{speech.MIN_BUILD}-bin-win-vulkan-x64")
        self.assertTrue(speech.ready())
        self.assertEqual(speech.describe(), speech.NAME)
        self.assertNotIn(speech.NAME, nothing)

    def plan(self, ffmpeg=None, mac=False):
        llama = {"tag": "b13886", "kind": "CPU", "gpu": "", "target": self.dir / "server" / "llama", "weights": [],
                 "program": [("llama.zip", "url", 10, None)], "size": 10}
        with mock.patch.object(speech.llamacpp, "plan", return_value=llama), \
                mock.patch.object(speech.ffmpeg, "find", return_value=ffmpeg), \
                mock.patch.object(speech.ffmpeg, "offer", return_value=(("ffmpeg.zip", "url", 200, None), self.dir)), \
                mock.patch.object(speech.plattform, "MAC", mac), \
                mock.patch.object(speech.llamacpp.plattform, "which", return_value=None), \
                mock.patch.object(downloads, "head_size", return_value=3000):
            return speech.plan()

    def test_plan_loads_only_what_is_missing(self):
        p = self.plan()
        self.assertEqual((p["tag"], len(p["program"]), p["ffmpeg"][0], p["size"]), ("b13886", 1, "ffmpeg.zip", 6210))
        for name, url, _size, dest, sha in p["weights"]:
            self.assertEqual((dest, sha), (speech.MODEL_DIR / name, speech.FILES[name]))
            self.assertTrue(url.startswith("https://huggingface.co/ggml-org/") and url.endswith("/" + name))
        self.assertIsNone(self.plan(mac=True)["ffmpeg"])  # kommt dort über Homebrew
        self.add_llama(f"llama-b{speech.MIN_BUILD}-bin-win-cpu-x64")
        self.assertEqual(self.plan()["program"], [])
        self.add_model()
        p = self.plan(ffmpeg=Path("ffmpeg"))
        self.assertEqual((p["program"], p["ffmpeg"], p["weights"], p["size"]), ([], None, [], 0))

    def test_install_counts_over_all_parts(self):
        p, seen = self.plan(), []
        with mock.patch.object(speech.ffmpeg, "install", return_value=200) as ffmpeg, \
                mock.patch.object(engines, "install") as rest:
            speech.install(p, seen.append, threading.Event())
        self.assertEqual(ffmpeg.call_args.args[4:], (0, 6210))
        self.assertEqual(rest.call_args.args[-1], 200)
        with mock.patch.object(speech.ffmpeg, "install") as ffmpeg, mock.patch.object(engines, "install") as rest:
            speech.install({**p, "ffmpeg": None}, seen.append, threading.Event())
        ffmpeg.assert_not_called()
        self.assertEqual(rest.call_args.args[-1], 0)

    def test_what_whisper_left_behind(self):
        """Weg kommt nur, was Monhip selbst geladen hatte."""
        models, servers = self.dir / "whisper", speech.llamacpp.SERVER_DIR
        self.patch(speech, _OLD_MODEL_DIR=models)
        self.assertEqual((speech.old_files(), speech.old_size()), ([], 0))
        for path in (models / "ggml-small.bin", models / "eigenes.bin", servers / "whisper-bin-x64" / "whisper-cli",
                     servers / "whisper-b5454-cuda-12.4" / "a" / "b.dll"):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"1234")
        self.assertEqual({p.name for p in speech.old_files()}, {"ggml-small.bin", "whisper-b5454-cuda-12.4"})
        self.assertEqual(speech.old_size(), 8)
        trash = self.dir / "papierkorb"
        trash.mkdir()
        with mock.patch.object(speech.plattform, "recycle", lambda p: p.rename(trash / p.name)):
            speech.remove_old_files()
            self.assertEqual([p.name for p in models.iterdir()], ["eigenes.bin"])
            self.assertEqual([p.name for p in servers.iterdir()], ["whisper-bin-x64"])
            (models / "eigenes.bin").unlink()
            speech.remove_old_files()
        self.assertFalse(models.exists())

    def test_old_setting_is_forgotten(self):
        config = self.dir / "config.json"
        config.write_text(json.dumps({"speech_model": "ggml-small.bin", "speech_language": "en"}), encoding="utf-8")
        with mock.patch.object(konfig, "CONFIG_FILE", config):
            cfg = konfig.load_config()
        self.assertNotIn("speech_model", cfg)
        self.assertEqual(cfg["speech_language"], "en")


if __name__ == "__main__":
    unittest.main()
