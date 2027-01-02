"""Tests für app/supertonic.py (Vorlesen mit Supertonic 3): Download-Plan, Zuschnitt und der Server – nachgestellt von
einem Python-Programm, ohne Modell und ohne Netz: python -m unittest discover -s progress/tests -p test_supertonic.py"""

import array
import io
import json
import math
import shutil
import sys
import tempfile
import threading
import unittest
import wave
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "app"))

import downloads
import supertonic

RATE = 44100
FAKE = '''
import http.server, io, json, os, sys, time, wave
config = json.load(open(sys.argv[sys.argv.index("--config") + 1], encoding="utf-8"))
if config["models"][0]["path"].endswith("kaputt.gguf"):
    print("error: invalid model file", flush=True)
    sys.exit(1)
open(os.path.join(os.environ["TMP"], "beilage.bin"), "wb").write(b"x")
if config["models"][0]["path"].endswith("haengt.gguf"):
    time.sleep(60)


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, code, data):
        self.send_response(code)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.reply(200, b"ok")

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        with open("anfragen.txt", "a", encoding="utf-8") as f:
            f.write(json.dumps({**body, "pid": os.getpid(), "config": config}) + "\\n")
        if body["input"] == "Absturz.":
            print("error: out of memory", flush=True)
            os._exit(3)
        if body["input"] == "Fehler.":
            return self.reply(500, json.dumps({"error": {"message": "das kann ich nicht"}}).encode())
        out = io.BytesIO()
        with wave.open(out, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(44100)
            w.writeframes(bytes(44100) + b"\\x00\\x20\\x00\\xe0" * 11025 + bytes(44100))
        self.reply(200, out.getvalue())


http.server.ThreadingHTTPServer(("127.0.0.1", config["port"]), Handler).serve_forever()
'''


def sound(*parts) -> bytes:
    """WAV aus (Sekunden, Lautstärke): ein Ton, bei 0 Stille."""
    samples = array.array("h")
    for seconds, volume in parts:
        samples.extend(int(volume * math.sin(i / 20)) for i in range(int(seconds * RATE)))
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(samples.tobytes())
    return out.getvalue()


def seconds(wav) -> float:
    with wave.open(io.BytesIO(wav) if isinstance(wav, bytes) else str(wav), "rb") as w:
        return w.getnframes() / w.getframerate()


class Trimmed(unittest.TestCase):
    def test_silence_becomes_a_short_pause(self):
        wav = supertonic.trimmed(sound((0.5, 0), (1, 8000), (0.7, 0)), 0.35)
        self.assertAlmostEqual(seconds(wav), 1 + 0.35, delta=0.1)

    def test_pauses_inside_and_a_quiet_end_stay(self):
        wav = supertonic.trimmed(sound((0.5, 0), (0.5, 8000), (0.4, 0), (0.5, 8000), (0.2, 60), (0.7, 0)), 0)
        self.assertAlmostEqual(seconds(wav), 1.6, delta=0.1)

    def test_nothing_but_silence(self):
        self.assertAlmostEqual(seconds(supertonic.trimmed(sound((1, 0)), 0.35)), 0.35, delta=0.01)
        self.assertEqual(seconds(supertonic.trimmed(sound(), 0)), 0)


class Speakable(unittest.TestCase):
    """An einem Zeichen, das es nicht kennt, scheitert das Modell am ganzen Satz."""

    def test_unknown_signs_fall_out(self):
        for text, expected in {"Copyright © 2026 ▪ 5 ≤ 6 ★ ™": "Copyright 2026 5 6 TM", "Café, Łódź, naïve Ärzte": None,
                               "5 €, 3 %, (ja) – nein!": "5 €, 3 %, (ja) nein!", "a\u2061b [c] #d @e": "a b c d e",
                               "Привет, Ελλάδα": None, "你好": "", "©…": "", "": ""}.items():
            with self.subTest(text=text):
                self.assertEqual(supertonic.speakable(text), text if expected is None else expected)


class Plan(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        for name, value in (("SERVER_DIR", self.dir / "server"), ("MODEL_DIR", self.dir / "modell")):
            patch = mock.patch.object(supertonic, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def test_program_per_platform(self):
        ending = supertonic.asset_ending
        self.assertEqual(ending(windows=True), "windows-x64-cpu-portable.zip")
        self.assertEqual(ending(False, "x86_64", mac=False), "ubuntu-x64-cpu-portable.tar.gz")
        self.assertEqual(ending(False, "aarch64", mac=False), "ubuntu-arm64-cpu-portable.tar.gz")
        self.assertEqual(ending(False, "arm64", mac=True), "macos-arm64-metal.tar.gz")
        self.assertEqual(ending(False, "x86_64", mac=True), "macos-x64-cpu.tar.gz")
        self.assertIsNone(ending(False, "riscv64", mac=False))

    def test_plan_lists_what_is_missing(self):
        names = [f"audio-v0.9.9-{kind}-{supertonic.asset_ending()}" for kind in ("lib", "bin")]
        release = {"assets": [{"name": n, "browser_download_url": "https://example.invalid/" + n, "size": 42}
                              for n in names]}
        with mock.patch.object(downloads, "get_json", return_value=release), \
                mock.patch.object(downloads, "head_size", return_value=193):
            p = supertonic.plan()
            self.assertEqual([f[0] for f in p["program"]], names[1:])
            self.assertEqual([(w[0], w[4]) for w in p["weights"]], [(supertonic.MODEL, supertonic.MODEL_SHA256)])
            self.assertEqual(p["size"], 235)
            self.assertFalse(supertonic.ready())
            for path in (p["target"] / supertonic.EXE, supertonic.MODEL_DIR / supertonic.MODEL):
                path.parent.mkdir(parents=True)
                path.write_bytes(b"x")
            self.assertTrue(supertonic.ready())
            self.assertEqual(supertonic.plan()["size"], 0)
            release["assets"] = []
            shutil.rmtree(supertonic.SERVER_DIR)
            with self.assertRaises(RuntimeError):
                supertonic.plan()

    def test_model_is_pinned(self):
        self.assertRegex(supertonic.MODEL_URL, r"/resolve/[0-9a-f]{40}/")
        self.assertRegex(supertonic.MODEL_SHA256, r"^[0-9a-f]{64}$")


class Speaking(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="Stimme ü "))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        (self.dir / "fake.py").write_text(FAKE, encoding="utf-8")
        spawn = supertonic.Server._spawn
        for patch in (mock.patch.object(supertonic, "find_server", return_value=self.dir / "audiocpp_server"),
                      mock.patch.object(supertonic.Server, "_spawn", lambda server, args, exe, env: spawn(
                          server, [sys.executable, str(self.dir / "fake.py"), *args[1:]], exe, env))):
            patch.start()
            self.addCleanup(patch.stop)
        self.server = supertonic.Server(self.dir)
        self.addCleanup(self.server.close)

    def requests(self):
        return [json.loads(line) for line in (self.dir / "anfragen.txt").read_text(encoding="utf-8").splitlines()]

    def test_reads_with_voice_language_and_speed(self):
        first = self.server.say("Hallo Öl.", "F3", 1.0, "de")
        second = self.server.say("ohne Punkt,", "M1", 1 / 1.2, "en")
        self.assertEqual((first.name, second.name), ("00001.wav", "00002.wav"))
        self.assertAlmostEqual(seconds(first), 0.5 + supertonic.PAUSE, delta=0.1)
        self.assertAlmostEqual(seconds(second), 0.5 + supertonic.SHORT_PAUSE, delta=0.1)
        a, b = self.requests()
        self.assertEqual((a["input"], a["voice"], a["language"]), ("Hallo Öl.", "F3", "de"))
        self.assertEqual((a["options"], a["seed"]), ({"speed": 1.05}, b["seed"]))
        self.assertEqual((b["voice"], b["language"], b["options"]), ("M1", "en", {"speed": 0.875}))
        self.assertEqual(a["pid"], b["pid"])  # geladen wird nur einmal
        self.assertEqual((a["config"]["backend"], a["config"]["host"]), ("cpu", "127.0.0.1"))

    def test_errors_name_the_reason_and_the_next_sentence_works_again(self):
        with self.assertRaisesRegex(RuntimeError, "das kann ich nicht"):
            self.server.say("Fehler.", "F3", 1.0, "de")
        with self.assertRaisesRegex(RuntimeError, "out of memory"):
            self.server.say("Absturz.", "F3", 1.0, "de")
        self.assertTrue(self.server.say("Weiter.", "F3", 1.0, "de").is_file())

    def test_a_model_that_does_not_load(self):
        with mock.patch.object(supertonic, "MODEL", "kaputt.gguf"), \
                self.assertRaisesRegex(RuntimeError, "invalid model"):
            self.server.say("Hallo.", "F3", 1.0, "de")
        self.assertFalse(self.server.is_running())

    def test_a_program_that_hangs_while_loading(self):
        with mock.patch.object(supertonic, "MODEL", "haengt.gguf"), mock.patch.object(supertonic, "START_TIMEOUT", 1), \
                mock.patch.object(supertonic.plattform, "end", side_effect=supertonic.plattform.end) as end, \
                self.assertRaises(RuntimeError):
            self.server.say("Hallo.", "F3", 1.0, "de")
        self.assertIsNotNone(end.call_args.args[0].poll())
        self.assertFalse((self.dir / "modell").exists())

    def test_close_ends_the_program_and_clears_up(self):
        self.server.say("Hallo.", "F3", 1.0, "de")
        proc, files = self.server.proc, self.dir / "modell"
        self.assertEqual([p.name for p in files.iterdir()], ["beilage.bin"])
        self.server.close()
        self.assertIsNotNone(proc.poll())
        self.assertFalse(files.exists())
        self.server.close()  # zweimal schadet nicht

    def test_killing_it_from_another_thread_ends_a_sentence(self):
        """So beendet Speaker.shutdown() eine laufende Anfrage."""
        self.server.say("Hallo.", "F3", 1.0, "de")
        threading.Timer(0.2, self.server.proc.kill).start()
        with self.assertRaises(RuntimeError):
            for _ in range(10000):
                with mock.patch.object(self.server, "_launch", side_effect=RuntimeError("zu Ende")):
                    self.server.say("Hallo.", "F3", 1.0, "de")


if __name__ == "__main__":
    unittest.main()
