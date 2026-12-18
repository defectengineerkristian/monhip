"""Tests für app/chats.py: Speichern im Hintergrund (save_soon) – der Chat wird sofort kopiert, geschrieben wird in
einem eigenen Thread; Laden, Liste, Löschen und Beenden passen zum noch wartenden Stand:
python -m unittest discover -s progress/tests -p test_chats.py"""

import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "app"))

import chats


def chat_with(n: int, title: str = "Test") -> dict:
    c = chats.new_chat()
    c["title"] = title
    c["messages"] = [{"role": "user", "content": f"Frage {i}", "_files": [{"name": f"{i}.pdf"}]} for i in range(n)]
    return c


class SaveSoon(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        for name, value in (("CHAT_DIR", self.dir / "chats"), ("IMAGE_DIR", self.dir / "chats" / "bilder")):
            patcher = mock.patch.object(chats, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(chats.flush)  # läuft vor dem Zurücksetzen der Ordner

    def on_disk(self, chat_id: str) -> dict | None:
        f = chats._file(chat_id)
        return json.loads(f.read_text(encoding="utf-8")) if f.is_file() else None

    def test_file_format_unchanged(self):
        """Wie bisher json.dumps(indent=1), Nachrichten zuletzt – die Chatliste liest nur den Dateianfang."""
        c = chat_with(2, "Ä „Titel“")
        c["experte"] = {"quelle": "x"}
        chats.save(c)
        expected = {k: v for k, v in c.items() if k != "messages"}
        expected["messages"] = c["messages"]
        text = chats._file(c["id"]).read_text(encoding="utf-8")
        self.assertEqual(text, json.dumps(expected, indent=1, ensure_ascii=False))
        self.assertEqual(chats._meta(chats._file(c["id"])),
                         {"id": c["id"], "title": "Ä „Titel“", "updated": c["updated"], "expert": True})

    def test_written_in_the_background(self):
        c = chat_with(3)
        chats.save_soon(c)
        deadline = time.monotonic() + 10
        while self.on_disk(c["id"]) is None and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(self.on_disk(c["id"])["messages"], c["messages"])

    def test_caller_does_not_wait_for_the_write(self):
        entered, release = threading.Event(), threading.Event()
        write = chats._write

        def slow_write(data):
            entered.set()
            release.wait(10)
            write(data)

        with mock.patch.object(chats, "_write", slow_write):
            c = chat_with(2)
            chats.save_soon(c)  # kehrt zurück, obwohl das Schreiben hängt
            self.assertTrue(entered.wait(10))
            self.assertIsNone(self.on_disk(c["id"]))
            release.set()
            chats.flush(c["id"])
        self.assertEqual(self.on_disk(c["id"])["title"], "Test")

    def test_list_shows_the_state_that_is_being_written(self):
        """Zwischen „nicht mehr wartend“ und „in der Datei“: die Liste zeigt trotzdem den neuen Stand."""
        old = chat_with(1, "alt")
        old["experte"] = {"quelle": "x"}
        chats.save(old)
        entered, release = threading.Event(), threading.Event()
        write = chats._write

        def slow_write(data):
            entered.set()
            release.wait(10)
            write(data)

        with mock.patch.object(chats, "_write", slow_write):
            old["title"] = "neu"
            old.pop("experte")
            new = chat_with(1, "frisch")
            chats.save_soon(old)
            self.assertTrue(entered.wait(10))  # der Schreib-Thread steckt mitten im Schreiben von „old“
            chats.save_soon(new)
            listed = {e["id"]: e for e in chats.list_all()}
            self.assertEqual((listed[old["id"]]["title"], listed[old["id"]]["expert"]), ("neu", False))
            self.assertIn(new["id"], listed)
            self.assertTrue(chats.exists(new["id"]))
            release.set()
            chats.flush()
        self.assertEqual(self.on_disk(old["id"])["title"], "neu")

    def test_later_changes_do_not_reach_the_written_copy(self):
        c = chat_with(1)
        with chats._write_lock:  # Schreib-Thread wartet
            chats.save_soon(c)
            c["title"] = "später"
            c["messages"][0]["content"] = "geändert"
            c["messages"][0]["_files"].append({"name": "neu.pdf"})
            c["messages"].append({"role": "assistant", "content": "Antwort"})
        chats.flush()
        saved = self.on_disk(c["id"])
        self.assertEqual(saved["title"], "Test")
        self.assertEqual(saved["messages"], [{"role": "user", "content": "Frage 0", "_files": [{"name": "0.pdf"}]}])

    def test_newest_state_wins_and_is_visible_before_it_is_written(self):
        c = chat_with(1, "erst")
        with chats._write_lock:
            chats.save_soon(c)
            c["title"] = "dann"
            c["experte"] = {"quelle": "x"}
            chats.save_soon(c)
            self.assertIsNone(self.on_disk(c["id"]))
            self.assertTrue(chats.exists(c["id"]))
            listed = [e for e in chats.list_all() if e["id"] == c["id"]]
            self.assertEqual(listed, [{"id": c["id"], "title": "dann", "updated": c["updated"], "expert": True}])
        self.assertEqual(chats.load(c["id"])["title"], "dann")

    def test_load_sees_what_was_just_saved(self):
        c = chat_with(5)
        chats.save(c)
        c["messages"].append({"role": "assistant", "content": "neu"})
        chats.save_soon(c)
        self.assertEqual(chats.load(c["id"])["messages"][-1]["content"], "neu")

    def test_sync_save_replaces_an_older_waiting_state(self):
        c = chat_with(1, "alt")
        with chats._write_lock:
            chats.save_soon(c)
        c["title"] = "neu"
        chats.save(c)
        chats.flush()
        self.assertEqual(self.on_disk(c["id"])["title"], "neu")

    def test_deleted_chat_does_not_come_back(self):
        c = chat_with(1)
        with chats._write_lock:
            chats.save_soon(c)
        chats.delete(c["id"])
        chats.flush()
        self.assertFalse(chats.exists(c["id"]))
        self.assertIsNone(self.on_disk(c["id"]))
        self.assertNotIn(c["id"], [e["id"] for e in chats.list_all()])

    def test_write_error_goes_to_on_error_and_the_writer_keeps_going(self):
        blocker = self.dir / "keine-ordner"
        blocker.write_text("")
        errors = []
        with mock.patch.object(chats, "CHAT_DIR", blocker / "chats"):
            chats.save_soon(chat_with(1), on_error=errors.append)
            chats.flush()
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], OSError)
        c = chat_with(1)
        chats.save_soon(c, on_error=errors.append)
        self.assertEqual(chats.load(c["id"])["id"], c["id"])
        self.assertEqual(len(errors), 1)

    def test_many_saves_while_the_chat_keeps_changing(self):
        """Wie während einer langen Antwort: der Chat ändert sich weiter, während im Hintergrund geschrieben wird."""
        c, errors = chat_with(50), []
        for i in range(300):
            c["messages"].append({"role": "tool", "content": "x" * 2000, "_n": [i]})
            c["messages"][i % 50]["_files"].append({"name": f"{i}"})
            chats.save_soon(c, touch=False, on_error=errors.append)
        chats.flush()
        self.assertEqual(errors, [])
        self.assertEqual(self.on_disk(c["id"])["messages"], c["messages"])


if __name__ == "__main__":
    unittest.main()
