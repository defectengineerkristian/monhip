"""Tests für die Sprachausgabe (app/sprachausgabe.py: Markdown → vorlesbare Sätze, Download-Plan, Vorlesen mit Stopp)
und das Hochskalieren (app/hochskalieren.py: Plan, Fortschritt, 2× über 4×, Rückweg über den Prozessor) – ohne Netz,
ohne piper und ohne Grafikkarte: python -m unittest discover -s progress/tests -p test_sprachausgabe_hochskalieren.py"""

import json
import shutil
import struct
import sys
import tempfile
import threading
import time
import unittest
import wave
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "app"))

import downloads
import engines
import hochskalieren
import konfig
import sprachausgabe as sa
import sprache


def write_wav(path: Path, seconds: float = 0.05):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\x00\x00" * int(16000 * seconds))


def write_png_head(path: Path, width: int, height: int):
    """Nur der Kopf einer PNG-Datei – genug für images.size."""
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", width, height)
                     + b"\x08\x02\x00\x00\x00")


def speakable(markdown: str) -> list[str]:
    """Ganzer Text → Sätze zum Vorlesen."""
    stream = sa.SpeechStream()
    return stream.feed(markdown) + stream.flush()


class Speakable(unittest.TestCase):
    MD = ("## Ergebnis\nHallo! Das ist **wichtig**: z. B. am 1. Mai um 14:30 Uhr. Siehe [die Doku](https://www.example.com/a).\n"
          "- Erster Punkt\n- Zweiter Punkt 🎉\n\n```python\nprint('x')\n```\n| A | B |\n|---|---|\n| 1 | 2 |\n"
          "Mehr unter https://github.com/x/y. Ende.")

    def test_markdown_becomes_clean_sentences(self):
        self.assertEqual(speakable(self.MD), [
            "Ergebnis.", "Hallo!", "Das ist wichtig: z. B. am 1. Mai um 14:30 Uhr.", "Siehe die Doku.",
            "Erster Punkt.", "Zweiter Punkt.", "Codeblock ausgelassen.", "A, B.", "1, 2.",
            "Mehr unter github.com.", "Ende."])

    def test_signs_that_mean_something_stay(self):
        self.assertEqual(speakable("Das sind ~5 GB in C# und ~~alt~~."), ["Das sind ≈5 GB in C-Sharp und alt."])
        self.assertEqual(speakable("Rechne 3 * 4 und *nicht* 2*5."), ["Rechne 3 × 4 und nicht 2 × 5."])

    def test_html_footnotes_and_arrows(self):
        self.assertEqual(speakable("Mit <b>Brot</b> &amp; 5 m<sup>2</sup> H<sub>2</sub>O.[^1]\nDas ![Bild](a.png) zeigt `<div>` "
                                   "und <Name>.\nA -> B => C, x > 5, (<3)."),
                         ["Mit Brot & 5 m^2 H2O.", "Das Bild zeigt div und Name .", "A , B , C, x > 5, (<3)."])
        self.assertEqual([s.replace("\u2061", "") for s in speakable("Es gilt $n! = 6$ und $a^2 = 4$. Gut.")],
                         ["Es gilt n! = 6 und a² = 4.", "Gut."])

    def test_list_numbers_are_not_read(self):
        self.assertEqual(speakable("### 1. Schlaf\n### **2. Essen**\n**3. Ruhe**\n1. Öffne es.\n**3 Dinge** helfen.\n"
                                   "2027 wird gut."),
                         ["Schlaf.", "Essen.", "Ruhe.", "Öffne es.", "3 Dinge helfen.", "2027 wird gut."])

    def test_counted_things_keep_their_number(self):
        self.assertEqual(speakable("- **3. Oktober**: Feiertag\n### 19. Jahrhundert\n1. Mai: frei\n2. Woche: Ausruhen\n"
                                   "1. **Schritt:** Öffnen\n1. Maismehl sieben"),
                         ["3. Oktober: Feiertag.", "19. Jahrhundert.", "1. Mai: frei.", "2. Woche: Ausruhen.",
                          "1. Schritt: Öffnen.", "Maismehl sieben."])

    def test_a_bold_date_stays_in_one_sentence(self):
        self.assertEqual(speakable("Bis zum **31. Juli 2027**. Oder (meist *28. Februar*) später."),
                         ["Bis zum 31. Juli 2027.", "Oder (meist 28. Februar) später."])

    def test_abbreviations_do_not_end_a_sentence_but_years_do(self):
        self.assertEqual(speakable("Siehe Abb. 4 und Tab. 2. Mai. Das war 2022. Danach mind. 8 GB. Am 3. Januar."),
                         ["Siehe Abb. 4 und Tab. 2. Mai.", "Das war 2022.", "Danach mind. 8 GB.", "Am 3. Januar."])

    def test_streaming_in_small_pieces_gives_the_same_sentences(self):
        for size in (1, 3, 7, 50):
            with self.subTest(size=size):
                stream = sa.SpeechStream()
                out = []
                for i in range(0, len(self.MD), size):
                    out += stream.feed(self.MD[i:i + size])
                out += stream.flush()
                self.assertEqual(out, speakable(self.MD))

    def test_list_item_with_two_sentences_streams_like_the_whole(self):
        text = "- Erster Satz. Zweiter Teil\n## Titel. Mehr dazu\nEnde"
        stream = sa.SpeechStream()
        out = [s for ch in text for s in stream.feed(ch)] + stream.flush()
        self.assertEqual(out, speakable(text))
        self.assertEqual(out, ["Erster Satz.", "Zweiter Teil.", "Titel.", "Mehr dazu.", "Ende"])

    def test_sentences_come_before_the_line_ends(self):
        stream = sa.SpeechStream()
        self.assertEqual(stream.feed("Erster Satz. Zweiter"), ["Erster Satz."])
        self.assertEqual(stream.feed(" Satz ist da."), [])  # Satzende erst sicher, wenn danach etwas folgt
        self.assertEqual(stream.feed("\n"), ["Zweiter Satz ist da."])

    def test_lowercase_after_a_dot_is_no_new_sentence(self):
        self.assertEqual(speakable("Version 2. danach weiter. Gut."), ["Version 2. danach weiter.", "Gut."])

    def test_long_sentences_are_split_at_commas(self):
        long = ", ".join(["ein recht langer Teilsatz"] * 30) + "."
        parts = speakable(long)
        self.assertGreater(len(parts), 1)
        self.assertTrue(all(len(p) <= sa.MAX_CHUNK + 1 for p in parts))
        self.assertEqual(" ".join(parts).replace(" ,", ","), long)

    def test_nothing_to_say(self):
        self.assertEqual(speakable("---\n\n🎉🎉\n"), [])


AMY, THORSTEN, NEW = "en_US-amy-medium", "de_DE-thorsten-medium", "supertonic-F3"


def installed(*voices):
    """Nur diese Stimmen sind da."""
    return mock.patch.multiple(sa, ready=voices.__contains__, voice_ready=voices.__contains__)


class VoicesAndPlan(unittest.TestCase):
    def test_speeds(self):
        self.assertEqual(sa.speed_value("fast"), 0.85)
        self.assertEqual(sa.speed_value("unbekannt"), 1.0)
        self.assertEqual(set(sa.speed_labels()), set(sa.SPEEDS))

    def test_the_stored_voice_or_one_that_is_there(self):
        self.assertEqual(sa.DEFAULT_VOICE, NEW)
        with mock.patch.object(sa, "get_language", lambda: "de"):
            for there, stored, expected in (((), "", NEW), ((), AMY, NEW), ((AMY,), AMY, AMY), ((AMY,), "", NEW),
                                            ((THORSTEN,), "", THORSTEN), ((THORSTEN, NEW), "", NEW),
                                            ((THORSTEN, NEW), THORSTEN, THORSTEN), ((NEW,), "gibt-es-nicht", NEW)):
                with self.subTest(there=there, stored=stored), installed(*there):
                    self.assertEqual(sa.voice_key(stored), expected)

    def test_another_voice_helps_out_in_a_language_the_chosen_one_does_not_speak(self):
        with installed(AMY, THORSTEN, NEW):
            self.assertEqual(sa.voice_for(AMY, "de"), NEW)
            self.assertEqual(sa.voice_for(AMY, "en"), AMY)
            self.assertEqual(sa.voice_for(NEW, "en"), NEW)
        with installed(AMY):
            self.assertEqual(sa.voice_for(AMY, "de"), AMY)  # besser als nichts

    def test_a_default_stored_by_an_older_version_does_not_count(self):
        """Bis v0.2.0 stand die Vorgabe in config.json, als hätte sie jemand gewählt – auch die englische."""
        with tempfile.TemporaryDirectory() as d, mock.patch.object(konfig, "CONFIG_FILE", Path(d) / "config.json"):
            for stored, expected in (({"tts_voice": AMY}, ""), ({"tts_voice": THORSTEN}, ""), ({}, ""),
                                     ({"tts_voice": "de_DE-kerstin-low"}, "de_DE-kerstin-low"),
                                     ({"tts_speaker": AMY}, AMY), ({"tts_speaker": AMY, "tts_voice": "x"}, AMY)):
                with self.subTest(stored=stored):
                    konfig.CONFIG_FILE.write_text(json.dumps(stored), encoding="utf-8")
                    cfg = konfig.load_config()
                    self.assertEqual(cfg["tts_speaker"], expected)
                    self.assertNotIn("tts_voice", cfg)

    def test_sample_and_hint_in_the_language_of_the_voice(self):
        with mock.patch.object(sa, "get_language", lambda: "de"), installed(AMY, NEW), \
                mock.patch.object(sa, "find_piper", return_value=Path("piper-b202311142-cpu/piper")):
            self.assertEqual(sa.sample(NEW), sa.SAMPLES["de"])
            self.assertEqual(sa.sample(AMY), sa.SAMPLES["en"])
            self.assertIn("Piper 2023.11.14", sa.describe(AMY))
            self.assertNotEqual(sa.describe(AMY).split(" · ")[2:], [])      # „nur für Englisch“
            self.assertEqual(sa.describe(THORSTEN).split(" · ")[2:], [])

    def test_voices_are_pinned_to_v1_with_checksums(self):
        for key in (k for k, v in sa.VOICES.items() if "supertonic" not in v):
            for dest, url, sha in sa.voice_files(key):
                self.assertIn("/resolve/v1.0.0/", url)
                self.assertTrue(url.endswith(dest.name))
                self.assertRegex(sha, r"^[0-9a-f]{64}$")

    def test_program_per_platform(self):
        self.assertEqual(sa.asset_name(windows=True), "piper_windows_amd64.zip")
        self.assertEqual(sa.asset_name(windows=False, machine="x86_64"), "piper_linux_x86_64.tar.gz")
        self.assertEqual(sa.asset_name(windows=False, machine="aarch64"), "piper_linux_aarch64.tar.gz")
        self.assertIsNone(sa.asset_name(windows=False, machine="riscv64"))

    def test_plan_without_network(self):
        release = {"tag_name": "2023.11.14-2", "assets": [
            {"name": sa.asset_name(), "browser_download_url": "https://example.invalid/p.zip", "size": 100}]}
        with tempfile.TemporaryDirectory() as d, mock.patch.object(sa, "VOICE_DIR", Path(d)), \
                mock.patch.object(sa, "find_piper", return_value=None), \
                mock.patch.object(downloads, "get_json", return_value=release), \
                mock.patch.object(downloads, "head_size", return_value=50):
            p = sa.plan("de_DE-eva_k-x_low")
            self.assertEqual(p["target"].name, "piper-b202311142-cpu")
            self.assertEqual([w[0] for w in p["weights"]], ["de_DE-eva_k-x_low.onnx", "de_DE-eva_k-x_low.onnx.json"])
            self.assertEqual([w[4] for w in p["weights"]], list(sa.VOICES["de_DE-eva_k-x_low"]["sha256"]))
            self.assertEqual(p["size"], 200)
            for dest, _, _ in sa.voice_files("de_DE-eva_k-x_low"):
                dest.write_bytes(b"x")
            with mock.patch.object(sa, "find_piper", return_value=Path(d) / "piper"):
                self.assertEqual(sa.plan("de_DE-eva_k-x_low")["size"], 0)

    def test_weights_pass_their_checksum_to_the_download(self):
        calls = []
        with mock.patch.object(downloads, "fetch_one", side_effect=lambda *a, **k: calls.append(k) or 0):
            engines.install({"size": 0, "weights": [("a", "u", 1, Path("a"), "f" * 64), ("b", "u", 1, Path("b"))]},
                            Path("."), "x", None, None, threading.Event())
        self.assertEqual([c.get("sha256") for c in calls], ["f" * 64, None])


class FakePiper:
    """Statt piper: schreibt für jeden Satz eine kurze WAV-Datei."""

    def __init__(self, folder: Path, delay: float = 0.0):
        self.folder, self.delay, self.said = folder, delay, []

    def say(self, sentence):
        time.sleep(self.delay)
        self.said.append(sentence)
        path = self.folder / f"{len(self.said)}.wav"
        write_wav(path)
        return path


class FakeSound:
    SND_FILENAME = SND_ASYNC = SND_NODEFAULT = 0

    def __init__(self):
        self.played = []

    def PlaySound(self, path, _flags):
        self.played.append((Path(path).name if Path(path).is_file() else "fehlt") if path else None)


class SpeakerTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.sound = FakeSound()
        patcher = mock.patch.object(sa, "winsound", self.sound)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.states, self.errors = [], []
        self.speaker = sa.Speaker(on_state=self.states.append, on_error=self.errors.append)
        self.addCleanup(self.speaker.shutdown)

    def wait_inactive(self, timeout=10):
        end = time.monotonic() + timeout
        while self.speaker.active and time.monotonic() < end:
            time.sleep(0.02)

    def speaking(self, say):
        return mock.patch.object(sa.Speaker, "_speak", lambda _self, sentence, *_how: say(sentence))

    def test_reads_everything_in_order_and_reports_the_end(self):
        piper = FakePiper(self.dir)
        with self.speaking(piper.say):
            self.speaker.say("Eins. Zwei. Drei.", "de_DE-thorsten-medium", tag="t")
            self.assertTrue(self.speaker.active)
            self.wait_inactive()
        self.assertEqual(piper.said, ["Eins.", "Zwei.", "Drei."])
        self.assertEqual([p for p in self.sound.played if p], ["1.wav", "2.wav", "3.wav"])
        self.assertEqual(self.states, [True, False])
        self.assertIsNone(self.speaker.tag)
        self.assertEqual(list(self.dir.glob("*.wav")), [])  # abgespielte Dateien sind weg
        self.assertEqual(self.errors, [])

    def test_stop_discards_the_rest(self):
        piper = FakePiper(self.dir, delay=0.2)
        with self.speaking(piper.say):
            self.speaker.say("Eins. Zwei. Drei. Vier. Fünf.", "de_DE-thorsten-medium")
            time.sleep(0.3)
            self.speaker.stop()
            self.assertFalse(self.speaker.active)
            time.sleep(0.6)
        self.assertLess(len([p for p in self.sound.played if p]), 3)
        self.assertEqual(self.states, [True, False])

    def test_streaming_feed_flush_finish(self):
        piper = FakePiper(self.dir)
        with self.speaking(piper.say):
            self.speaker.start("de_DE-thorsten-medium")
            for piece in ("Ich schau", " nach. ", "Moment"):
                self.speaker.feed(piece)
            self.speaker.flush()  # Antwortteil endet (Werkzeugaufruf)
            self.speaker.feed("Fertig: alles gut.")
            self.speaker.finish()
            self.wait_inactive()
        self.assertEqual(piper.said, ["Ich schau nach.", "Moment", "Fertig: alles gut."])

    def test_errors_end_reading_and_are_reported(self):
        def broken(_sentence):
            raise RuntimeError("piper fehlt")
        with self.speaking(broken):
            self.speaker.say("Hallo.", "de_DE-thorsten-medium")
            self.wait_inactive()
        self.assertEqual(self.errors, ["piper fehlt"])
        self.assertFalse(self.speaker.active)

    def heard(self, text, voice, there, language="de", pieces=False):
        """[(Satz, Stimme, Sprache)], wie sie beim Vorlesen gesprochen würden."""
        out = []

        def speak(_self, sentence, voice, _speed, language):
            out.append((sentence, voice, language))
            write_wav(self.dir / f"{len(out)}.wav")
            return self.dir / f"{len(out)}.wav"
        with mock.patch.object(sa.Speaker, "_speak", speak), installed(*there), \
                mock.patch.object(sa, "get_language", lambda: language):
            if pieces:
                self.speaker.start(voice)
                for word in text.split(" "):
                    self.speaker.feed(word + " ")
                self.speaker.finish()
            else:
                self.speaker.say(text, voice)
            self.wait_inactive()
        return out

    def test_german_is_read_by_a_voice_that_speaks_german(self):
        text = "Klar! Das ist ganz einfach. This is the English sentence. Alles klar."
        self.assertEqual(self.heard(text, AMY, (AMY, NEW)), [
            ("Klar!", NEW, "de"), ("Das ist ganz einfach.", NEW, "de"), ("This is the English sentence.", NEW, "en"),
            ("Alles klar.", NEW, "de")])
        self.assertEqual({v for _, v, _ in self.heard(text, THORSTEN, (THORSTEN, NEW))}, {THORSTEN})
        self.assertEqual({l for _, _, l in self.heard(text, THORSTEN, (THORSTEN, NEW))}, {"de"})
        self.assertEqual(self.heard("Here is the answer. Sure.", AMY, (AMY, NEW)),
                         [("Here is the answer.", AMY, "en"), ("Sure.", AMY, "en")])

    def test_voice_changes_while_the_answer_grows(self):
        text = "That is the question. Das ist die Antwort auf die Frage. Und sie ist lang. That is the end of it."
        out = self.heard(text, AMY, (AMY, NEW), pieces=True)
        self.assertEqual([v for _, v, _ in out], [AMY, AMY, NEW, NEW])  # danach bleibt es bei der neuen

    def test_code_note_in_the_language_of_the_answer(self):
        code = "\n```\nx = 1\n```\n"
        self.assertEqual(self.heard("Das ist der Code:" + code, NEW, (NEW,), "en")[-1][0], "Codeblock ausgelassen.")
        self.assertEqual(self.heard("This is the code:" + code, NEW, (NEW,), "de")[-1][0], "Code block skipped.")

    def test_does_not_compute_far_ahead(self):
        piper, most = FakePiper(self.dir), 0
        with self.speaking(piper.say), mock.patch.object(sa, "AHEAD", 0.12):  # ein Satz dauert 0,05 s
            self.speaker.say("Ein Satz. " * 12, THORSTEN)
            while self.speaker.active:
                most = max(most, len(piper.said) - len([p for p in self.sound.played if p]))
                time.sleep(0.005)
        self.assertEqual(len([p for p in self.sound.played if p]), 12)
        self.assertLessEqual(most, 5)
        self.assertEqual(self.errors, [])

    def test_changing_the_voice_keeps_what_is_waiting_to_be_played(self):
        readers = []

        class Reader(FakePiper):
            proc = None

            def __init__(self, key, folder):
                super().__init__(folder)
                self.key, self.closed = key, False
                readers.append(self)

            def say(self, sentence, *_how):
                return super().say(sentence)

            def close(self):
                self.closed = True
        running = mock.Mock(poll=lambda: None)
        with installed(AMY, NEW), mock.patch.object(sa, "TEMP_DIR", self.dir), \
                mock.patch.object(sa, "find_piper"), \
                mock.patch.object(sa.supertonic, "Server", lambda folder: Reader(sa.supertonic.NAME, folder)), \
                mock.patch.object(sa, "_Piper", lambda exe, voice, speed, folder, log: Reader((voice, speed), folder)), \
                mock.patch.object(Reader, "proc", running):
            self.speaker.start(AMY)
            self.speaker.feed("This is the first one. That is the second one. ")
            self.speaker.feed("Das ist der dritte Satz. Hier ist noch einer für dich. Und der letzte. ")
            self.speaker.finish()
            self.wait_inactive()
            self.assertEqual([r.key for r in readers], [(AMY, 1.0), sa.supertonic.NAME])
            self.assertEqual([p for p in self.sound.played if p], ["1.wav", "2.wav", "1.wav", "2.wav", "3.wav"])
            self.assertEqual([r.closed for r in readers], [True, False])
            self.assertEqual(self.errors, [])
            self.speaker.shutdown()
            running.kill.assert_called()
        self.assertEqual(list(self.dir.iterdir()), [])


class ReadAloud(unittest.TestCase):
    """„Vorlesen“ unter einer Antwort und „Anhören“ in den Einstellungen, ohne Fenster."""

    def setUp(self):
        self.app = app = mock.Mock(speaker=mock.Mock(active=False, tag=None))
        app.tts_voice_var, app.tts_speed_var = SimpleNamespace(get=lambda: self.label), SimpleNamespace(get=lambda: "")
        for name in ("_tts_voice", "_tts_speed_key", "read_aloud", "try_voice"):
            setattr(app, name, partial(getattr(sprache.SpracheMixin, name), app))
        self.label = sa.VOICES[AMY]["label"]

    def test_listening_and_a_second_click(self):
        with installed(AMY):
            self.app.try_voice()
            self.app.speaker.say.assert_called_once_with(sa.SAMPLES["en"], AMY, 1.0, tag=sa.SAMPLES["en"])
            self.app.speaker.active, self.app.speaker.tag = True, sa.SAMPLES["en"]
            self.app.try_voice()
        self.app.speaker.stop.assert_called_once_with()
        self.assertEqual(self.app.speaker.say.call_count, 1)

    def test_asks_before_the_first_download(self):
        self.label = sa.VOICES[NEW]["label"]
        for answer in (False, True):
            with installed(), mock.patch.object(sprache.dialogs, "askyesno", return_value=answer) as ask:
                self.app.read_aloud("Hallo.")
            self.assertIn("280 MB", ask.call_args.args[1])
            self.assertEqual(self.app.download_tts.called, answer)
        self.app.speaker.say.assert_not_called()


class Upscale(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)

    def test_keys_sizes_and_sources(self):
        self.assertEqual(hochskalieren.key("art"), "art")
        self.assertEqual(hochskalieren.key("unbekannt"), hochskalieren.DEFAULT)
        self.assertEqual(hochskalieren.result_size(384, 256, 4), (1536, 1024))
        for up in hochskalieren.UPSCALERS.values():
            self.assertTrue(up["url"].startswith("https://github.com/xinntao/Real-ESRGAN/releases/download/"))
            self.assertRegex(up["sha256"], r"^[0-9a-f]{64}$")

    def test_plan_only_the_model_when_the_engine_is_there(self):
        with mock.patch.object(hochskalieren, "MODEL_DIR", self.dir), \
                mock.patch.object(hochskalieren, "find_cli", return_value=self.dir / "sd-cli"), \
                mock.patch.object(downloads, "head_size", return_value=0):
            p = hochskalieren.plan("art")
        self.assertEqual(p["program"], [])
        self.assertEqual(p["weights"][0][0], "RealESRGAN_x4plus_anime_6B.pth")
        self.assertEqual(p["weights"][0][4], hochskalieren.UPSCALERS["art"]["sha256"])
        self.assertEqual(p["size"], 17 * 2 ** 20)  # ohne Größe vom Server: die aus dem Katalog

    def test_plan_with_engine_download_drops_the_image_model(self):
        engine = {"tag": "master-1", "kind": "CUDA 12", "gpu": "", "target": self.dir / "sd-b1-cuda12",
                  "program": [("sd.zip", "u", 300, None)], "weights": [("riesig.gguf", "u", 9 * 10 ** 9, None)],
                  "runtime": None}
        with mock.patch.object(hochskalieren, "MODEL_DIR", self.dir), \
                mock.patch.object(hochskalieren, "find_cli", return_value=None), \
                mock.patch.object(hochskalieren.sdcpp, "plan", return_value=engine), \
                mock.patch.object(downloads, "head_size", return_value=1000):
            p = hochskalieren.plan("photo")
        self.assertEqual([w[0] for w in p["weights"]], ["RealESRGAN_x4plus.pth"])
        self.assertEqual(p["size"], 1300)

    def test_progress_counts_tiles_not_model_parts(self):
        script = ("import sys; o = sys.stdout.buffer; o.write(b'|=====| 702/702 - 9.0it/s\\r'); "
                  "o.write(b'[I] loading tensors completed\\n'); o.write(b'|==| 1/4 - 5it/s\\r|====| 4/4 - 5it/s\\r\\n')")
        seen = []
        code, _tail = hochskalieren._run([sys.executable, "-c", script], Path(sys.executable), threading.Event(),
                                         lambda d, n: seen.append((d, n)), None)
        self.assertEqual(code, 0)
        self.assertTrue(seen)
        self.assertTrue(all(total == 4 for _, total in seen))
        self.assertEqual(seen[-1], (4, 4))

    def test_stop_ends_the_program(self):
        stop = threading.Event()
        threading.Timer(0.3, stop.set).start()
        t0 = time.monotonic()
        with self.assertRaises(hochskalieren.Cancelled):
            hochskalieren._run([sys.executable, "-c", "import time; time.sleep(30)"], Path(sys.executable), stop,
                               None, None)
        self.assertLess(time.monotonic() - t0, 10)

    def fake_engine(self):
        (self.dir / "RealESRGAN_x4plus.pth").write_bytes(b"x")
        return (mock.patch.object(hochskalieren, "MODEL_DIR", self.dir),
                mock.patch.object(hochskalieren, "find_cli", return_value=self.dir / "sd-cli"))

    def test_two_times_is_four_times_then_shrunk(self):
        def run(args, *_a):
            write_png_head(Path(args[args.index("-o") + 1]), 1600, 1200)
            return 0, []

        fitted = []

        def fit(src, dst, w, h):
            fitted.append((w, h))
            write_png_head(dst, w, h)
            return w, h

        a, b = self.fake_engine()
        with a, b, mock.patch.object(hochskalieren, "_run", side_effect=run), \
                mock.patch.object(hochskalieren.images, "convert", side_effect=fit):
            out = self.dir / "out.png"
            self.assertEqual(hochskalieren.upscale("photo", self.dir / "in.png", out, 2, threading.Event()), (800, 600))
        self.assertEqual(fitted, [(800, 600)])
        self.assertEqual(sorted(p.name for p in self.dir.glob("*.png")), ["out.png"])  # kein 4×-Zwischenbild übrig

    def test_falls_back_to_the_processor(self):
        calls, cpu = [], []

        def run(args, *_a):
            calls.append(args)
            if "--backend" not in args:
                return 1, ["ggml_cuda: out of memory"]
            write_png_head(Path(args[args.index("-o") + 1]), 400, 400)
            return 0, []

        a, b = self.fake_engine()
        with a, b, mock.patch.object(hochskalieren, "_run", side_effect=run):
            size = hochskalieren.upscale("photo", self.dir / "in.png", self.dir / "out.png", 4, threading.Event(),
                                         on_cpu=lambda: cpu.append(True))
        self.assertEqual(size, (400, 400))
        self.assertEqual(cpu, [True])
        self.assertEqual(calls[1][-2:], ["--backend", "cpu"])

    def test_error_names_the_reason(self):
        a, b = self.fake_engine()
        with a, b, mock.patch.object(hochskalieren, "_run", return_value=(1, ["x", "error: model not supported"])):
            with self.assertRaisesRegex(RuntimeError, "model not supported"):
                hochskalieren.upscale("photo", self.dir / "in.png", self.dir / "out.png", 4, threading.Event())


if __name__ == "__main__":
    unittest.main()
