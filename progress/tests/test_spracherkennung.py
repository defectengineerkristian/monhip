"""Tests für app/spracherkennung.py: Aufnahmen lesen und zerlegen, der Austausch mit llama-server (nachgestellt),
Diktieren, Suchen und Herunterladen – ohne Modell, Mikrofon und Netz: python -m unittest discover -s progress/tests -p
test_spracherkennung.py"""

import array
import ctypes
import json
import os
import struct
import sys
import tempfile
import threading
import time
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
        note({"system": system["content"], "seconds": seconds, "kind": kind, "pid": os.getpid(),
              "tokens": body["max_tokens"]})
        text = os.environ.get("FAKE_STUCK") or f" {seconds:.1f} "
        self.answer(200, {"choices": [{"message": {"content": text if seconds > 1 else None}}]})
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

    def test_endless_repetitions_are_dropped(self):
        for stuck, text in (("Das wäre es" + " wäre es" * 200 + " wä", "Das wäre es wä"),
                            ("Er geht nach Hause, " * 30 + "Er geht", "Er geht nach Hause, Er geht"),
                            ("Ja." + " Ja." * 50, "Ja.")):
            self.assertEqual(speech._once(stuck), text)
        for normal in ("", "Nein, nein, nein, nein!", "Die Nummer ist 0 0 0 0 1.", "Und so weiter und so weiter."):
            self.assertEqual(speech._once(normal), normal)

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
        for e in asked:  # schnelles Deutsch sind rund neun Tokens je Sekunde
            self.assertTrue(12 * e["seconds"] < e["tokens"] < 25 * e["seconds"], e)
        self.assertEqual(start["marks"], "1")  # sonst läse das Modell „<|clean|>“ als Text
        args = start["args"]
        self.assertEqual(args[args.index("-m") + 1], str(speech.MODEL_DIR / speech.MODEL))
        self.assertEqual(args[args.index("--mmproj") + 1], str(speech.MODEL_DIR / speech.PROJECTOR))
        self.assertEqual(args[args.index("--device") + 1], "none")  # der Grafikspeicher gehört dem Chat
        self.assertIn("--no-mmproj-offload", args)
        self.assertNotIn("--no-warmup", args)  # damit stürzt llama.cpp ab
        self.assertNotIn("--threads", args)
        self.assertNotIn(self.engine._key, " ".join(args))
        self.assertFalse(self.engine.is_running())

    def test_when_it_gets_stuck(self):
        self.env["FAKE_STUCK"] = "Da ist es schon wieder." + " Schon wieder." * 90
        self.assertEqual(speech.transcribe(self.record(loud(2))), "Da ist es schon wieder. Schon wieder.")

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
        for engine in (self.engine, speech._dictating):
            with engine:
                proc = engine.proc
                speech.shutdown()
                self.assertIsNotNone(proc.poll())
                with self.assertRaises(RuntimeError):
                    engine.write(loud(2), "de")

    def test_dictating_leaves_processor_time_for_the_rest(self):
        recorder, shown = mock.Mock(active=False, sound=lambda start: loud(2)[start:]), []
        self.assertTrue(speech.dictate(recorder, "en", lambda *words: shown.append(words) or True))
        self.assertEqual(shown, [("2.0", "")])
        start, asked = self.entries()
        self.assertEqual(asked["system"], "<|clean|><|en|>")
        self.assertEqual(start["args"][start["args"].index("--threads") + 1], str(speech.THREADS))
        self.assertFalse(speech._dictating.is_running())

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


class Talk:
    """Mikrofon, Modell und Uhr fürs Diktieren: Jedes Wort klingt anders und dauert 0,4 s, jedes „_“ ist eine halbe
    Sekunde Pause, jedes „#“ eine halbe Lärm. Die Zeit vergeht nur beim Warten und beim Abschreiben (cost je Sekunde
    Ton).

    Wie das echte Modell schreibt es am Anfang groß, hinter dem letzten Wort steht ein Punkt, und ob ein Satz vor einer
    Pause zu Ende war, weiß es erst drei Wörter später. Nach „~“ spricht jemand viel leiser weiter."""

    forgetful = 0  # so viele Wörter nach einem Satz und einer Pause übergeht es, wenn danach nichts mehr kommt
    deaf = ()      # nach diesen Wörtern hört es gar nicht mehr zu, solange sie dabei sind

    def __init__(self, text: str, cost: float = 0.05, hiss: int = 0):
        self.truth, self.sound_, self.paused, self.levels, loud = [], array.array("h"), set(), {}, 5000
        for word in text.split():
            if word == "~":
                loud = 300
            elif word[0] in "_#":
                noise = hiss if word[0] == "_" else 900
                self.sound_ += array.array("h", [noise, -noise] * (len(word) * RATE // 4))
                self.paused.add(len(self.truth) - 1)
            else:
                self.levels[loud + 2 * len(self.truth)] = len(self.truth)
                self.sound_ += array.array("h", [loud + 2 * len(self.truth)] * (RATE * 2 // 5))
                self.truth.append(word)
        self.cost, self.now, self.end = cost, 0.0, len(self.sound_) / RATE
        self.asked, self.shown, self.fixed = [], [], []  # (Zeitpunkt, Länge), (Zeitpunkt, Text), fertige Teile

    monotonic = lambda self: self.now  # noqa: E731
    active = property(lambda self: self.now < self.end)

    def sleep(self, seconds):
        self.now += seconds

    def sound(self, start):
        return self.sound_[start:round(min(self.now, self.end) * RATE)]

    def words(self, samples, _language):
        self.asked.append((self.now, len(samples) / RATE))
        self.now += self.cost * len(samples) / RATE
        counted = {}
        for v in samples[::RATE // 100]:
            if v in self.levels:
                counted[self.levels[v]] = counted.get(self.levels[v], 0) + 1
        heard = [nr for nr, n in counted.items() if n > 20]
        for few in range(1, self.forgetful + 1):
            if len(heard) > few + 2 and heard[-few - 1] in self.paused and self.truth[heard[-few - 1]][-1] in ".?!":
                del heard[-few:]
        for nr in heard:
            if self.truth[nr] in self.deaf:
                del heard[heard.index(nr) + 1:]
                break
        out = []
        for i, nr in enumerate(heard):
            word = self.truth[nr]
            if i == len(heard) - 1:
                word = word.rstrip(".,") + "." if counted[nr] > 35 else word[:2]
            elif nr in self.paused and len(heard) - 1 - i < 3:
                word = word.rstrip(".,") + "."
            if i == 0 or out[-1][-1] in ".?!":
                word = word[0].upper() + word[1:]
            out.append(word)
        return out

    def show(self, done, words):
        self.fixed += [done] if done else []
        self.shown.append((self.now, " ".join([*self.fixed, words]).strip()))
        return True

    def run(self, show=None) -> bool:
        engine = mock.MagicMock(words=self.words)
        with mock.patch.object(speech, "_dictating", engine), mock.patch.object(speech, "time", self):
            self.found = speech.dictate(self, "de", show or self.show)
        engine.__exit__.assert_called_once()
        return self.found


SENTENCES = ("Das ist der erste Satz mit ein paar Wörtern. _ Danach kommt schon der zweite, der ist etwas länger als "
             "der erste. _ Und der dritte fragt, ob das alles so klappt? _ Ja, es klappt ganz gut, wie man hier sieht. "
             "_ Damit ist auch der letzte Satz fertig.")


class Dictate(unittest.TestCase):
    def check(self, talk: Talk, text: str):
        self.assertTrue(talk.run())
        self.assertEqual(" ".join(talk.fixed), " ".join(w for w in text.split() if w[0] not in "_~#"))
        self.assertEqual(talk.shown[-1][1], " ".join(talk.fixed))

    def test_text_appears_while_speaking(self):
        text = "Dieser Satz steht schon da, während ich ihn noch spreche."
        talk = Talk(text)
        self.check(talk, text)
        self.assertLess(talk.shown[0][0], 1.2)
        before = [words for at, words in talk.shown if at < talk.end]
        self.assertGreaterEqual(len(before), 5)
        self.assertEqual(before, sorted(before, key=len))
        for words in before:  # mitten im Satz steht noch kein Punkt
            self.assertFalse(words.endswith("."), words)

    def test_the_full_stop_does_not_flicker(self):
        """Wer weiterspricht, sieht den Punkt nicht verschwinden und mit dem nächsten Wort wiederkommen."""
        for shift in range(10):  # mal ist erst ein halbes Wort zu hören, mal schon ein ganzes
            talk = Talk("Das war es schon. __ Und jetzt geht es weiter. ___ Dann ist Schluss.")
            talk.sound_ = array.array("h", bytes(shift * RATE // 10)) + talk.sound_
            talk.end = len(talk.sound_) / RATE
            self.assertTrue(talk.run())
            for (_, before), (_, now) in zip(talk.shown, talk.shown[1:]):
                self.assertFalse(before != now and before.rstrip(".") == now, (shift, before, now))

    def test_finished_sentences_settle(self):
        talk = Talk(SENTENCES)
        self.check(talk, SENTENCES)
        self.assertGreater(len(talk.fixed), 2)
        for sentence in talk.fixed:
            self.assertRegex(sentence, r"[.?]$")
        self.assertLess(max(seconds for _, seconds in talk.asked), 13)  # sonst hinkt der Text hinterher
        self.assertLess(len(talk.asked), 50)  # wer normal spricht, macht nicht misstrauisch

    def test_a_pause_for_thought_does_not_end_the_sentence(self):
        text = ("Ich möchte ___ am Montag nach Berlin fahren, __ weil dort __ meine Tante wohnt. _ Danach __ geht es "
                "weiter nach Hamburg __ und dann ___ ganz langsam _ wieder nach Hause.")
        self.check(Talk(text), text)

    def test_what_the_model_skips_is_not_lost(self):
        """Vor einer Pause übergeht das echte Modell manchmal den Anfang des nächsten Satzes."""
        text = ("Das ist der erste Satz und er ist lang genug. _ Der Bus __ fährt dann immer weiter bis zum Hafen. _ "
                "Dort __ steigen wir alle aus und gehen zu Fuß weiter. _ Später geht es dann mit dem Schiff zurück.")
        talk = Talk(text)
        talk.forgetful = 2
        self.check(talk, text)
        self.assertGreater(len(talk.fixed), 1)

    def test_when_the_model_stops_listening(self):
        """Spricht jemand anders weiter, hört das echte Modell manchmal nach dem Satz davor auf."""
        text = ("Hier _ spricht erst die eine laut. _ Und nun der andere, _ der hat auch noch viel zu sagen. _ "
                "Zuletzt ist sie wieder dran, und das war es dann.")
        for cost in (0.05, 0.4, 0.9):
            talk = Talk(text, cost)
            talk.deaf = ("laut.", "sagen.")
            self.check(talk, text)
            if cost < 0.1:
                spoken = text.split().index("andere,") * 0.4 + 1
                self.assertLess(min(at for at, words in talk.shown if "andere" in words), spoken + 3)

    def test_nor_at_the_end(self):
        text = "Hier _ spricht erst die eine laut. _ Vielen Dank dafür."
        for pause in ("", " _", " ___"):
            talk = Talk(text + pause)
            talk.deaf = ("laut.",)
            self.check(talk, text)

    def test_noise_around_a_sentence(self):
        for text in ("Das ist ein Satz. " + "#" * 30, "#" * 30 + " Das ist ein Satz.",
                     "### _ Das ist _ ##### wohl auch noch einer. _ #"):
            talk = Talk(text)
            self.check(talk, text)
            self.assertLess(len(talk.asked), 50)  # nichts davon macht misstrauisch, also keine Durchgänge extra

    def test_noise_at_the_end_does_not_delay_the_text(self):
        for noise in range(1, 6):
            talk = Talk("Erst mal _ kommt " + "ein langer Satz ohne Pause " * 5 + "und Schluss. " + "#" * noise)
            self.assertTrue(talk.run())
            again = sum(seconds for at, seconds in talk.asked if at >= talk.end)
            self.assertLess(again, talk.end + 3)  # danach hört das Modell nur das Geräusch noch einmal ab

    def test_every_piece_is_looked_at_anew(self):
        """Die Pause liegt im zweiten Stück an derselben Stelle wie im ersten, es kommen aber weniger Wörter davor."""
        first = "Eins zwei drei vier fünf sechs sieben acht neun zehn elf zwölf."
        second = "Das ist der zweite Satz _ und er hat zehn Wörter."
        talk = Talk(f"{first} _ {second} _ Danach kommt noch ein ganzes Stück, und das ist etwas länger als die zwei.")
        talk.run()
        self.assertEqual(talk.fixed[:2], [first, second.replace("_ ", "")])

    def test_long_sentences_go_on_in_small_letters(self):
        text = "Erst " + "kommt noch ein Stück und dann _ " * 12 + "ist endlich auch mal wieder Schluss."
        talk = Talk(text)
        self.check(talk, text)
        self.assertGreater(len(talk.fixed), 1)
        self.assertLess(max(seconds for _, seconds in talk.asked), 24)

    def test_without_any_pause(self):
        text = "Ohne " + "jede Pause immer weiter " * 30 + "reden."
        talk = Talk(text)
        talk.run()
        words, wanted = " ".join(talk.fixed).split(), text.split()
        self.assertLess(abs(len(words) - len(wanted)), 4)  # geschnitten wird dann mitten im Wort
        self.assertLess(max(seconds for _, seconds in talk.asked), 24)

    def test_if_no_pause_fits_it_cuts_where_it_is_quietest(self):
        """Dann zählt, was das Modell in den beiden Teilen für sich hört."""
        heard = iter([["Anfang"], ["Ende", "davon"]])
        with mock.patch.object(speech, "_dictating", mock.Mock(words=lambda *_: next(heard))):
            end, done, rest = speech._settle(loud(12) + quiet(0.6) + loud(10), "x" * 226, ["Ganz", "anders"], {}, "de")
        self.assertEqual((done, rest), (["Anfang"], ["Ende", "davon"]))
        self.assertAlmostEqual(end / RATE, 12.3, delta=0.1)

    def test_slow_computers_lose_nothing(self):
        for cost in (0.4, 0.9):
            self.check(Talk(SENTENCES, cost), SENTENCES)

    def test_silence_costs_nothing(self):
        talk = Talk("Erst etwas sagen ____________________ und nach zehn Sekunden weiter reden.")
        talk.run()
        busy = [at for at, _ in talk.asked if 2.5 < at < 11]
        self.assertEqual(busy, [])
        self.assertEqual(talk.shown[-1][1], "Erst etwas sagen und nach zehn Sekunden weiter reden.")
        silent = Talk("______")
        self.assertFalse(silent.run())
        self.assertEqual((silent.asked, silent.shown), ([], []))

    def test_a_quieter_voice_is_not_silence(self):
        for hiss in (0, 40):
            text = "Das ist der erste Satz, und der ist ganz laut. _ ~ Jetzt geht es leise weiter, und nichts fehlt."
            talk = Talk(text, hiss=hiss)
            self.check(talk, text)
            self.assertTrue([at for at, words in talk.shown if "leise" in words and at < talk.end - 1])

    def test_noise_without_words(self):
        talk = Talk("_" * 60, hiss=200)
        self.assertFalse(talk.run())
        self.assertEqual(talk.shown, [])
        self.assertLess(max(seconds for _, seconds in talk.asked), 4)  # sonst würde jeder Durchgang länger dauern

    def test_nothing_is_missing_at_the_end(self):
        """Auch nicht, wenn die Aufnahme genau zwischen Lesen und Nachsehen aufhört."""
        text = "Eins zwei drei vier fünf sechs sieben acht neun."
        for pause in (0.1, 0.3, 0.45):
            talk = Talk(text)
            read = talk.sound

            def sound(start):
                part = read(start)
                talk.now += pause
                return part

            talk.sound = sound
            self.check(talk, text)

    def test_after_a_pause_the_text_is_ready_at_once(self):
        talk = Talk("Das war es schon. __")
        talk.run()
        self.assertLess(talk.asked[-1][0], talk.end - 0.1)
        self.assertEqual(talk.fixed, ["Das war es schon."])

    def test_words_the_user_touched_stay(self):
        """show() sagt False: Was dasteht, gehört jetzt dem Nutzer. Danach geht es mit dem Nächsten weiter."""
        talk, mine, refuse = Talk("Hier ändert jemand etwas, während er weiter spricht und spricht."), [], [4]

        def show(done, words):
            refuse[0] -= 1
            if refuse[0]:
                talk.last = words
                return talk.show(done, words)
            mine.append(talk.last)
            return False

        self.assertTrue(talk.run(show))
        text = [w.strip(".,").lower() for w in f"{mine[0]} {' '.join(talk.fixed)}".split()]
        wanted = [w.strip(".,").lower() for w in talk.truth]
        self.assertEqual((len(mine), text[0], text[-3:]), (1, wanted[0], wanted[-3:]))
        self.assertLess(abs(len(text) - len(wanted)), 2)  # höchstens ein Wort ist dabei zerschnitten

    def test_touched_right_before_the_end(self):
        talk, refused = Talk("Eins zwei drei vier fünf sechs."), []

        def show(done, words):
            if done and not refused:
                refused.append(done)
                return False
            return talk.show(done, words)

        self.assertTrue(talk.run(show))
        self.assertEqual(refused, ["Eins zwei drei vier fünf sechs."])
        self.assertEqual(talk.fixed[-1][-6:].lower(), "sechs.")  # was seit dem letzten Mal dazukam, geht nicht verloren

    def test_errors_end_it(self):
        talk = Talk("Gleich geht etwas schief.")
        talk.words = mock.Mock(side_effect=RuntimeError("kaputt"))
        with self.assertRaisesRegex(RuntimeError, "kaputt"):
            talk.run()


class WaveIn:
    """Die Aufnahme-Funktionen von Windows: hear() „nimmt auf“ und füllt die angehängten Puffer der Reihe nach."""

    def __init__(self, **errors):
        self.errors, self.queue, self.ready, self.open, self.half = errors, [], [], False, b""
        self.lock = threading.Lock()

    def _result(self, name):
        return self.errors.get(name, 0)

    def waveInOpen(self, device, number, format, *_):
        self.format, self.number = format, number.value
        self.open = not self._result("Open")
        device._obj.value = 4711
        return self._result("Open")

    def waveInPrepareHeader(self, device, buffer, size):
        self.ready.append(buffer._obj)
        return self._result("PrepareHeader")

    def waveInAddBuffer(self, device, buffer, size):
        with self.lock:
            assert device.value == 4711 and size == ctypes.sizeof(buffer._obj) and buffer._obj in self.ready
            assert not buffer._obj.flags & 1  # noch nicht abgeholt
            self.queue.append(buffer._obj)
        return 0

    def waveInStart(self, device):
        return self._result("Start")

    def _fill(self, sound):
        buffer = self.queue.pop(0)
        ctypes.memmove(buffer.data, sound, len(sound))
        buffer.filled = len(sound)
        buffer.flags |= 1

    def hear(self, sound: bytes) -> int:
        """Gibt zurück, wie viel nicht mehr in die Puffer passte."""
        with self.lock:
            self.half += sound
            while self.queue and len(self.half) >= self.queue[0].size:
                size = self.queue[0].size
                self._fill(self.half[:size])
                self.half = self.half[size:]
            return len(self.half)

    def waveInReset(self, device):
        with self.lock:
            while self.queue:
                self._fill(self.half)
                self.half = b""
        return 0

    def waveInUnprepareHeader(self, device, buffer, size):
        if buffer._obj in self.ready:  # Windows stört es nicht, wenn er nie angemeldet war
            self.ready.remove(buffer._obj)
        return 0

    def waveInClose(self, device):
        assert not self.ready and not self.queue, "Puffer hängen noch an der Aufnahme"
        self.open = False
        return 0

    def waveInGetErrorTextW(self, error, text, size):
        text.value = f"Fehler Nummer {error}"
        return 0


class WindowsRecorder(unittest.TestCase):
    """Läuft auch unter Linux: Windows selbst ist nachgestellt."""

    def recorder(self, **errors):
        rec = next(c for c in speech.LinuxRecorder.__mro__ if c.__name__ == "Recorder")()
        rec._winmm = WaveIn(**errors)
        self.addCleanup(rec.cancel)
        return rec, rec._winmm

    def test_sound_can_be_read_while_recording(self):
        rec, mic = self.recorder()
        rec.start()
        self.assertTrue(rec.active)
        self.assertEqual(mic.number, 0xFFFFFFFF)  # das Standard-Mikrofon
        self.assertEqual(mic.format.hex(), "01000100803e0000007d0000020010000000")  # PCM, mono, 16 kHz, 16 Bit
        sound = array.array("h", [i % 30000 for i in range(3 * RATE + 777)])
        raw, sent = sound.tobytes(), 0
        for _ in range(2):  # mehr, als auf einmal in die Puffer passt
            mic.hear(raw[sent:sent + 2 * RATE])
            sent += 2 * RATE
            deadline = time.monotonic() + 5
            while len(rec.sound()) < sent // 2 and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertEqual(rec.sound(), sound[:sent // 2])
        self.assertEqual(rec.sound(RATE), sound[RATE:2 * RATE])
        mic.hear(raw[sent:])
        rec.stop()
        self.assertEqual((rec.active, mic.open), (False, False))
        self.assertEqual(rec.sound(), sound)  # auch der angefangene Puffer, nichts doppelt, alles der Reihe nach
        self.assertEqual(rec.sound(len(sound) + 5), array.array("h"))
        rec.cancel()
        self.assertEqual(len(rec.sound()), 0)

    def test_five_seconds_of_trouble_cost_nothing(self):
        rec, mic = self.recorder()
        with mock.patch.object(rec, "_keep_collecting", lambda: None):  # der Rechner hängt
            rec.start()
            sound = array.array("h", range(5 * RATE % 30000)) * 2
            self.assertEqual(mic.hear(sound.tobytes()) // (2 * speech.BLOCK), 0)
            rec.stop()
        self.assertEqual(rec.sound(), sound)

    def test_again_and_again(self):
        rec, mic = self.recorder()
        for nr in range(3):
            rec.start()
            mic.hear(array.array("h", [nr] * 100).tobytes())
            rec.stop()
            self.assertEqual(rec.sound(), array.array("h", [nr] * 100))

    def test_reason_when_it_does_not_start(self):
        for step in ("Open", "PrepareHeader", "Start"):
            rec, mic = self.recorder(**{step: 6})
            with self.assertRaisesRegex(RuntimeError, "Fehler Nummer 6"):
                rec.start()
            self.assertEqual((rec.active, mic.open, rec._device), (False, False, None), step)

    @unittest.skipUnless(os.name == "nt", "nur unter Windows")
    def test_header_is_what_windows_expects(self):
        """Dieselbe Struktur nimmt auch die Wiedergabe: Ein Zehntel Sekunde Stille muss als fertig zurückkommen."""
        out, winmm = ctypes.c_void_p(), ctypes.WinDLL("winmm")
        sound = struct.pack("<HHIIHHH", 1, 1, RATE, 2 * RATE, 2, 16, 0)
        if winmm.waveOutOpen(ctypes.byref(out), ctypes.c_uint(-1), sound, None, None, 0):
            self.skipTest("keine Wiedergabe")
        buffer = speech._Buffer()
        size = ctypes.sizeof(buffer)
        self.assertEqual(winmm.waveOutPrepareHeader(out, ctypes.byref(buffer), size), 0)
        self.assertEqual(winmm.waveOutWrite(out, ctypes.byref(buffer), size), 0)
        deadline = time.monotonic() + 10
        while not buffer.flags & buffer.DONE and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertTrue(buffer.flags & buffer.DONE)
        self.assertEqual(winmm.waveOutUnprepareHeader(out, ctypes.byref(buffer), size), 0)
        self.assertEqual(winmm.waveOutClose(out), 0)


class GrowingFile(WithFolder):
    """Linux und macOS: Ein Programm schreibt die WAV-Datei, mitgelesen wird, solange sie wächst."""

    def test_reads_along(self):
        rec = speech.LinuxRecorder()
        self.assertEqual(rec.sound(), array.array("h"))  # noch keine Aufnahme
        rec._file = self.dir / "aufnahme.wav"
        self.assertEqual(rec.sound(), array.array("h"))  # noch keine Datei
        sound = array.array("h", range(20000))
        for notes in (b"", b"LIST\x1a\0\0\0INFOISFT\x0d\0\0\0Lavf62.3.100\0\0",  # so schreibt es ffmpeg
                      b"note\x03\0\0\0abc\0"):  # ungerade Länge: dahinter kommt ein Füllbyte
            head = (b"RIFF\xff\xff\xff\xffWAVEfmt \x10\0\0\0"
                    + struct.pack("<HHIIHH", 1, 1, RATE, 2 * RATE, 2, 16) + notes + b"data\xff\xff\xff\xff")
            with open(rec._file, "wb", buffering=0) as f:
                for part in (b"", head[:20], head[20:]):
                    f.write(part)
                    self.assertEqual(len(rec.sound()), 0)
                f.write(sound[:5000].tobytes() + b"\1")  # mitten in einem Wert
                self.assertEqual(rec.sound(), sound[:5000])
                f.seek(-1, 1)
                f.write(sound[5000:].tobytes())
                self.assertEqual(rec.sound(), sound)
                self.assertEqual(rec.sound(19990), sound[19990:])
                self.assertEqual(rec.sound(20001), array.array("h"))
        rec.cancel()
        self.assertEqual((rec.sound(), rec._file), (array.array("h"), None))
        self.assertEqual(list(self.dir.iterdir()), [])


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
