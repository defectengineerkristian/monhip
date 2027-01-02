"""Tests für Bilder im Teamwork ohne echte Modelle: Werkzeuge bild_erzeugen/bild_bearbeiten der KI, Antwortschleife mit
wechselnder Server-Adresse, Zusammenfassen vor dem Entladen, Neuladen des Sprachmodells mit denselben Einstellungen,
der Ablauf in ImageMode.ai_image (zusammenfassen, Sprachmodell entladen, Bild, Bildmodell entladen, Sprachmodell wieder
laden – auch nach Abbruch) und das Finden geteilter Bilder im Raum:
python -m unittest discover -s progress/tests -p test_bild_teamwork.py"""

import json
import shutil
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "app"))

import agent
import backend
import medien
import context
import galerie
import modelle
import rechenstand
import teamwork as roomui
import sdcpp
import werkzeugtexte


def make_agent(images="FLUX.2 [klein] 4B", answer="yes", always_ask=False):
    asked = []

    def confirm(title, text):
        asked.append(title)
        return answer

    a = agent.Agent(confirm, always_ask=always_ask, images=images)
    calls = []
    a.image_fn = lambda *args: calls.append(args) or "fertig"
    return a, calls, asked


class ImageTools(unittest.TestCase):
    def test_tools_only_with_an_image_model(self):
        names = {t["function"]["name"] for t in agent.Agent(lambda *a: "yes").tools}
        self.assertFalse({"bild_erzeugen", "bild_bearbeiten"} & names)
        a, _, _ = make_agent()
        self.assertTrue({"bild_erzeugen", "bild_bearbeiten"} <= a._allowed)
        self.assertIn("bild_erzeugen", a.system_prompt())
        self.assertIn("FLUX.2 [klein] 4B", a.system_prompt())

    def test_create_maps_format_and_limits_count(self):
        a, calls, asked = make_agent()
        out = a.execute("bild_erzeugen", json.dumps({"beschreibung": " a red fox ", "format": "Hochformat",
                                                     "anzahl": 9}))
        self.assertEqual(out, "fertig")
        self.assertEqual(calls, [("create", "a red fox", 4, "portrait", None)])
        self.assertEqual(asked, [])  # „Alles erlauben“: keine Rückfrage

    def test_edit_and_permission(self):
        a, calls, asked = make_agent(answer="no", always_ask=True)  # „Eingeschränkt“: Besitzer lehnt ab
        out = a.execute("bild_bearbeiten", json.dumps({"anweisung": "make it snow", "bild": "haus.jpg"}))
        self.assertEqual(out, "Vom Nutzer abgelehnt.")
        self.assertEqual((calls, len(asked)), ([], 1))
        a, calls, asked = make_agent(answer="yes", always_ask=True)
        a.execute("bild_bearbeiten", json.dumps({"anweisung": "make it snow"}))
        self.assertEqual(calls, [("edit", "make it snow", 1, None, "")])

    def test_errors_and_description(self):
        a, _, _ = make_agent()
        self.assertIn("leer", a.execute("bild_erzeugen", json.dumps({"beschreibung": "  "})))
        a.image_fn = None
        self.assertIn("keine laufende Antwort", a.execute("bild_erzeugen", json.dumps({"beschreibung": "x"})))
        icon, label, detail = werkzeugtexte.describe_call("bild_bearbeiten", json.dumps({"anweisung": "blue roof",
                                                                                         "bild": "haus.jpg"}))
        self.assertEqual((label, detail), ("Bild bearbeiten", "haus.jpg: blue roof"))


class VideoTools(unittest.TestCase):
    def make(self, answer="yes", always_ask=False):
        asked, calls = [], []
        a = agent.Agent(lambda title, text: asked.append(title) or answer, always_ask=always_ask,
                        videos="Wan2.2 TI2V-5B")
        a.video_fn = lambda *args: calls.append(args) or "Video geteilt"
        return a, calls, asked

    def test_tool_only_with_a_video_model(self):
        names = {t["function"]["name"] for t in agent.Agent(lambda *a: "yes", images="FLUX.2").tools}
        self.assertNotIn("video_erzeugen", names)
        a, _, _ = self.make()
        self.assertIn("video_erzeugen", a._allowed)
        self.assertIn("Wan2.2 TI2V-5B", a.system_prompt())

    def test_arguments_are_mapped_and_limited(self):
        a, calls, asked = self.make()
        out = a.execute("video_erzeugen", json.dumps({"beschreibung": " a fox runs ", "format": "Hochformat",
                                                      "laenge": 9, "bild": "fuchs.png"}))
        self.assertEqual(out, "Video geteilt")
        self.assertEqual(calls, [("a fox runs", 5, "portrait", "fuchs.png")])
        a.execute("video_erzeugen", json.dumps({"beschreibung": "x", "laenge": "nix"}))
        self.assertEqual(calls[-1], ("x", 3, None, ""))  # Standard: 3 s, Format nach Startbild bzw. quer
        self.assertEqual(asked, [])  # „Alles erlauben“: keine Rückfrage

    def test_permission_errors_and_description(self):
        a, calls, asked = self.make(answer="no", always_ask=True)
        self.assertEqual(a.execute("video_erzeugen", json.dumps({"beschreibung": "x"})), "Vom Nutzer abgelehnt.")
        self.assertEqual((calls, len(asked)), ([], 1))
        self.assertIn("leer", a.execute("video_erzeugen", json.dumps({"beschreibung": " "})))
        a.video_fn = None
        self.assertIn("keine laufende Antwort", a.execute("video_erzeugen", json.dumps({"beschreibung": "x"})))
        _icon, label, detail = werkzeugtexte.describe_call("video_erzeugen", json.dumps({"beschreibung": "a fox",
                                                                                         "bild": "fuchs.png"}))
        self.assertEqual((label, detail), ("Video erzeugen", "fuchs.png: a fox"))


class ConversationUrl(unittest.TestCase):
    def test_base_url_is_asked_at_every_step(self):
        """Nach bild_erzeugen ist das Sprachmodell neu geladen (anderer Port) – der nächste Schritt geht dorthin."""
        url = {"base": "http://alt"}
        seen = []
        a, _, _ = make_agent()

        def image_fn(*_args):
            url["base"] = "http://neu"
            return "Bild geteilt"

        a.image_fn = image_fn

        def fake_turn(base, send, params, tools, stop, on_event):
            seen.append(base)
            if len(seen) == 1:
                return "", [{"id": "1", "function": {"name": "bild_erzeugen",
                                                     "arguments": json.dumps({"beschreibung": "a fox"})}}], ""
            return "Hier ist der Fuchs.", [], ""

        messages = [{"role": "user", "content": "Mal mir einen Fuchs"}]
        with mock.patch.object(agent, "chat_turn", side_effect=fake_turn):
            agent.run_conversation(lambda: url["base"], messages, {}, a, threading.Event(), lambda *e: None)
        self.assertEqual(seen, ["http://alt", "http://neu"])
        self.assertEqual(messages[-1]["content"], "Hier ist der Fuchs.")
        self.assertEqual(messages[-2], {"role": "tool", "tool_call_id": "1", "content": "Bild geteilt"})


class CompressNow(unittest.TestCase):
    def test_everything_before_the_current_message_is_summarized(self):
        history = [{"role": "user", "content": "[Anna]: Hallo"}, {"role": "assistant", "content": "Hallo Anna"},
                   {"role": "user", "content": "[Ben]: Wir planen ein Logo"},
                   {"role": "user", "content": "[Anna]: Mach ein Bild davon"}]
        events = []
        w = context.Window("http://x", "SYSTEM", history, history, None, 8192, 512, 0, threading.Event(),
                           lambda kind, data: events.append(kind))
        start = w.begin()
        with mock.patch.object(context, "summarize", return_value="- Anna und Ben planen ein Logo") as summ:
            self.assertTrue(w.compress_now())
        self.assertEqual(summ.call_args[0][2], history[:3])  # alles vor der aktuellen Nachricht
        self.assertEqual((w.start, events), (3, ["compress", "compressed"]))
        send = w.prepare(start + [{"role": "assistant", "content": "", "tool_calls": []}])
        self.assertIn("Anna und Ben planen ein Logo", send[0]["content"])
        self.assertEqual([m["content"] for m in send[1:]], ["[Anna]: Mach ein Bild davon", ""])
        self.assertFalse(w.compress_now())  # nichts mehr übrig

    def test_short_history_is_left_alone(self):
        history = [{"role": "user", "content": "[Anna]: Mach ein Bild"}]
        w = context.Window("http://x", "S", history, history, None, 8192, 512, 0, threading.Event(), lambda *a: None)
        with mock.patch.object(context, "summarize") as summ:
            self.assertFalse(w.compress_now())
        summ.assert_not_called()


class Restart(unittest.TestCase):
    def test_restart_uses_the_last_settings(self):
        srv = backend.LlamaServer(lambda t: None)
        with self.assertRaises(RuntimeError):
            srv.restart(threading.Event())
        srv.last = {"server": {"exe": "llama-server"}, "model": Path("m.gguf"), "ctx": 32768, "ngl": "auto",
                    "extra": "", "mmproj": Path("mmproj.gguf"), "image_tokens": 1024}
        with mock.patch.object(srv, "start") as start:
            srv.restart(threading.Event())
        args, kw = start.call_args
        self.assertEqual(args[:5], ({"exe": "llama-server"}, Path("m.gguf"), 32768, "auto", ""))
        self.assertEqual(kw, {"mmproj": Path("mmproj.gguf"), "image_tokens": 1024})


class FakeLlm:
    def __init__(self, log):
        self.log, self.model, self.running, self.remote = log, Path("Qwen.gguf"), True, False
        self.last = {"model": self.model}

    def is_running(self):
        return self.running

    def uses_gpu(self):
        return self.running and not self.remote

    def stop(self):
        self.log.append("llm.stop")
        self.running = False

    def restart(self, cancel, last):
        self.log.append(("llm.restart", last["model"].name))
        self.running = True


class FakeApp(modelle.ModelleMixin):
    """Was ImageMode und model_away von der App brauchen; die Oberfläche fehlt."""

    def __init__(self, log):
        self.log, self.server, self.cfg = log, FakeLlm(log), {"image_model": "flux2-klein-4b-q8"}
        self.load_cancel, self._kv_lock, self._kv_chat = threading.Event(), threading.Lock(), "c1"
        self._ctx, self.texts = (9000, True), []

    def ui(self, fn, *args):
        if fn == self._set_status:
            self.texts.append(args[0])

    def ui_wait(self, fn, *args):
        return fn(*args)

    def _set_status(self, text, ok=False):
        pass

    def _loaded(self, model, _cancel, err):
        self.log.append(("geladen", model.name, err, self._kv_chat))

    def _wait_restored(self):
        pass


class FakeImageServer:
    def __init__(self, log, fail=None):
        self.log, self.model, self.fail = log, None, fail
        self.refs = None

    def ready_for(self, key):
        return self.model == key

    def start(self, key, stop):
        self.log.append("bild.start")
        self.model = key

    def stop(self):
        self.log.append("bild.stop")
        self.model = None

    def generate(self, prompt, width, height, count, seed, stop, on_progress=None, refs=None):
        self.log.append(("bild.generate", width, height, count))
        self.refs = refs
        if self.fail:
            raise self.fail
        return [b"\x89PNG bild%d" % i for i in range(count)]

    def generate_video(self, prompt, width, height, frames, seed, stop, on_progress=None, start_image=None):
        self.log.append(("video.generate", width, height, frames))
        self.refs = start_image
        if self.fail:
            raise self.fail
        return b"webm-daten", {"fps": 24, "frames": frames}


class AiImage(unittest.TestCase):
    BACK = [("llm.restart", "Qwen.gguf"), ("geladen", "Qwen.gguf", None, None)]  # None: kein Chat liegt auf dem Server

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.log = []
        mode = object.__new__(medien.ImageMode)  # ohne Oberfläche: nur der Ablauf
        mode.app = FakeApp(self.log)
        mode.server = FakeImageServer(self.log)
        mode.gallery = galerie.Gallery(self.dir / "bilder")
        mode.busy = mode._checking = False
        mode.stop_event = None
        self.mode = mode
        for patch in (mock.patch.object(sdcpp, "ready", return_value=True),
                      mock.patch.object(sdcpp, "need_vram_mib", return_value=12000)):
            patch.start()
            self.addCleanup(patch.stop)

    def compress(self):
        self.log.append("compress")
        return True

    def run_image(self, free, **kw):
        with mock.patch.object(sdcpp, "free_vram_mib", return_value=free):
            return self.mode.ai_image("a fox", (832, 1216), 2, threading.Event(), compress=self.compress,
                                      phase=lambda p: self.log.append("phase " + p), **kw)

    def test_swap_order(self):
        res = self.run_image(4000)  # zu wenig frei: tauschen
        self.assertEqual(self.log, ["compress", "phase unload", "llm.stop", "phase load", "bild.start", "phase run",
                                    ("bild.generate", 832, 1216, 2), "bild.stop", "phase reload", *self.BACK])
        self.assertEqual((res["swapped"], res["compressed"], res["reload_error"]), (True, True, None))
        self.assertEqual(len(res["items"]), 2)
        self.assertEqual(self.mode.gallery.path(res["items"][0]).read_bytes(), b"\x89PNG bild0")

    def test_no_swap_when_both_fit(self):
        res = self.run_image(15000)
        self.assertNotIn("llm.stop", self.log)
        self.assertNotIn("compress", self.log)
        self.assertEqual(self.mode.server.model, "flux2-klein-4b-q8")  # bleibt geladen
        self.assertFalse(res["swapped"])

    def test_language_model_comes_back_after_a_cancel(self):
        self.mode.server.fail = sdcpp.Cancelled("Abgebrochen.")
        with self.assertRaises(sdcpp.Cancelled):
            self.run_image(4000)
        self.assertEqual(self.log[-4:], ["bild.stop", "phase reload", *self.BACK])

    def test_model_of_another_computer_stays(self):
        """Ein Modell auf einer Rechenstation belegt hier keinen Grafikspeicher."""
        self.mode.app.server.remote = True
        self.assertFalse(self.run_image(4000)["swapped"])
        self.assertNotIn("llm.stop", self.log)

    def test_no_reload_after_unloading_by_hand(self):
        self.mode.server.fail = sdcpp.Cancelled("Abgebrochen.")
        self.mode.app.load_cancel.set()  # „Modell entladen“ oder Monhip beendet, während das Bild entsteht
        with self.assertRaises(sdcpp.Cancelled):
            self.run_image(4000)
        self.assertEqual(self.log[-1], "bild.stop")

    def test_failed_reload_is_reported(self):
        self.mode.app.server.restart = mock.Mock(side_effect=RuntimeError("kein Speicher"))
        self.assertEqual(self.run_image(4000)["reload_error"], "kein Speicher")
        self.assertIn("Laden fehlgeschlagen", self.mode.app.texts[-1])

    def test_running_chat_is_kept(self):
        """Antwortet gerade ein Chat, kommt sein Rechenstand vorher auf die Platte."""
        with mock.patch.object(rechenstand, "save", side_effect=lambda *a: self.log.append(("save", *a[1:]))), \
                self.mode.app.model_away("weg", lambda p: self.log.append("phase " + p), keep="c1") as state:
            self.log.append("arbeit")
        self.assertEqual(self.log, ["phase save", ("save", "c1", 9000), "phase unload", "llm.stop", "arbeit",
                                    "phase reload", *self.BACK])
        self.assertIsNone(state["error"])

    def test_edit_uses_the_reference_and_its_aspect(self):
        def fit(src, target, w, h):
            Path(target).write_bytes(b"\x89PNG vorlage")
            return 1600, 900

        with mock.patch.object(medien.images, "convert", side_effect=fit), \
                mock.patch.object(medien.images, "TEMP_DIR", self.dir):
            res = self.mode.ai_image("blue roof", None, 1, threading.Event(), ref=self.dir / "haus.jpg",
                                     source="haus.jpg")
        self.assertEqual(self.mode.server.refs, [b"\x89PNG vorlage"])
        self.assertIn(("bild.generate", 1360, 768, 1), self.log)
        self.assertEqual(res["items"][0]["source"], "haus.jpg")

    def test_not_set_up_or_busy(self):
        with mock.patch.object(sdcpp, "ready", return_value=False), self.assertRaises(RuntimeError):
            self.run_image(4000)
        self.mode.busy = True
        with self.assertRaisesRegex(RuntimeError, "gerade schon"):
            self.run_image(4000)
        self.assertEqual(self.log, [])


class AiVideo(AiImage):
    """ImageMode.ai_video: derselbe Ablauf wie beim Bild, mit dem Videomodell und optionalem Startbild."""

    def setUp(self):
        super().setUp()
        self.mode.app.cfg["video_model"] = "wan2.2-ti2v-5b"
        for patch in (mock.patch.object(medien.videos, "poster", return_value=b"\x89PNG erstes"),
                      mock.patch.object(medien.images, "TEMP_DIR", self.dir)):
            patch.start()
            self.addCleanup(patch.stop)

    def run_video(self, free, **kw):
        with mock.patch.object(sdcpp, "free_vram_mib", return_value=free):
            return self.mode.ai_video("a fox runs", 3, kw.pop("fmt", None), threading.Event(),
                                      compress=self.compress, phase=lambda p: self.log.append("phase " + p), **kw)

    def test_video_swap_order_and_gallery(self):
        res = self.run_video(4000)
        frames = sdcpp.video_frames(3, "wan2.2-ti2v-5b")
        self.assertEqual(self.log, ["compress", "phase unload", "llm.stop", "phase load", "bild.start", "phase run",
                                    ("video.generate", 1280, 704, frames), "bild.stop", "phase reload", *self.BACK])
        item = res["items"][0]
        self.assertEqual(self.mode.gallery.video_path(item).read_bytes(), b"webm-daten")
        self.assertEqual(self.mode.gallery.path(item).read_bytes(), b"\x89PNG erstes")
        self.assertEqual((item["frames"], item["fps"], item["model"]), (frames, 24, "wan2.2-ti2v-5b"))
        self.assertIsNone(self.mode.server.refs)  # ohne Startbild

    def test_start_image_sets_the_format(self):
        def fit(src, target, w, h):
            Path(target).write_bytes(b"\x89PNG start")
            return 900, 1600  # hochkant

        with mock.patch.object(medien.images, "convert", side_effect=fit):
            res = self.run_video(15000, start=self.dir / "fuchs.png", source="fuchs.png")
        self.assertIn(("video.generate", 704, 1280, sdcpp.video_frames(3)), self.log)
        self.assertEqual(self.mode.server.refs, b"\x89PNG start")
        self.assertEqual(res["items"][0]["source"], "fuchs.png")
        self.assertEqual(list(self.dir.glob("vorlage-ki-*")), [])  # aufgeräumt

    def test_language_model_comes_back_after_a_failed_video(self):
        self.mode.server.fail = RuntimeError("kaputt")
        with self.assertRaisesRegex(RuntimeError, "kaputt"):
            self.run_video(4000, fmt="portrait")
        self.assertEqual(self.log[-4:], ["bild.stop", "phase reload", *self.BACK])

    # die geerbten Bild-Tests laufen in AiImage – hier nicht doppelt
    test_swap_order = test_no_swap_when_both_fit = test_language_model_comes_back_after_a_cancel = None
    test_edit_uses_the_reference_and_its_aspect = test_not_set_up_or_busy = None


class RoomImages(unittest.TestCase):
    def test_find_shared_images(self):
        one, two, three = "1" * 24, "2" * 24, "3" * 24  # Datei-IDs, wie sie der Gastgeber vergibt
        mode = object.__new__(roomui.RoomMode)
        mode.order = ["a", "b", "c", "d"]
        mode.messages = {
            "a": {"files": [{"name": "Haus.JPG", "id": one, "image": True}]},
            "b": {"files": [{"name": "plan.pdf", "id": two, "image": False}]},
            "c": {"files": [{"name": "logo-entwurf.png", "id": three, "image": True}]},
            # von einem fremden Gastgeber: die ID würde zu einem Pfad außerhalb des Zwischenspeichers
            "d": {"files": [{"name": "falle.png", "id": "../../Startup/x", "image": True}]},
        }
        self.assertEqual([f["id"] for f in mode._room_images()], [three, one])
        self.assertEqual(mode._room_image("")["id"], three)      # ohne Namen: das zuletzt (gültig) geteilte
        self.assertEqual(mode._room_image("haus.jpg")["id"], one)
        self.assertEqual(mode._room_image("logo")["id"], three)  # Teil des Namens
        self.assertIsNone(mode._room_image("plan.pdf"))
        self.assertIsNone(mode._room_image("falle.png"))


if __name__ == "__main__":
    unittest.main()
