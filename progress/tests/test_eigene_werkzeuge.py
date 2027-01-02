"""Eigene Werkzeuge des Modells: Beschreibung aus dem Code, Freigabe, Ausführen, Speichern und was ein Chat davon sieht."""
import dataclasses
from datetime import datetime
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "app"))

import agent  # noqa: E402
import eigenwerkzeuge as own  # noqa: E402
import plattform  # noqa: E402
import werkzeugtexte  # noqa: E402
from fehler import ToolError  # noqa: E402
from werkzeuge_fenster import written  # noqa: E402

COUNT = '''from pathlib import Path


def werkzeug(ordner: str, muster: str = "*.txt", tiefe: int | None = None, namen: list[str] = [], *, laut: bool = False):
    """Zählt Dateien.

    ordner: wo gezählt wird
    muster (str): welche Dateien
    """
    zahl = len(list(Path(ordner).glob(muster)))
    return f"{zahl} Dateien, {namen}, {laut}"
'''


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        (self.root / "arbeit").mkdir()
        for patch in (mock.patch.object(own, "DIR", self.root / "werkzeuge"),
                      mock.patch.object(plattform, "DATA_DIR", self.root),
                      mock.patch.object(plattform, "recycle", lambda p, *a: p.unlink())):
            patch.start()
            self.addCleanup(patch.stop)
        self.approved, self.asked, self.answer = [], [], "yes"

    def tearDown(self):
        self.tmp.cleanup()

    def agent(self, tools=None, stop=None, **kw):
        a = agent.Agent(lambda title, text: self.asked.append((title, text)) or "yes", files=True, commands=True,
                        workspace=str(self.root / "arbeit"), own=own.active() if tools is None else tools,
                        approve=lambda title, text: self.approved.append((title, text)) or self.answer, **kw)
        a.stop = stop
        return a

    def save(self, a=None, **kw):
        args = {"aktion": "speichern", "name": "dateien_zaehlen", "beschreibung": "Zählt Dateien in einem Ordner.",
                "code": COUNT, **kw}
        return (a or self.agent()).execute("eigenes_werkzeug", json.dumps(args))


class Describe(Case):
    def test_schema_from_the_function(self):
        schema = own.parameters(COUNT)
        self.assertEqual(schema["required"], ["ordner"])
        self.assertEqual(schema["properties"], {
            "ordner": {"type": "string", "description": "wo gezählt wird"},
            "muster": {"type": "string", "description": "welche Dateien; Standard: '*.txt'"},
            "tiefe": {"type": "integer", "description": "Standard: None"},
            "namen": {"type": "array", "items": {"type": "string"}, "description": "Standard: []"},
            "laut": {"type": "boolean", "description": "Standard: False"}})
        types = own.parameters('def werkzeug(a, b: "list[int]", c: Optional[float], d: dict, e: typing.List[str]): pass')
        self.assertEqual([p.get("type") for p in types["properties"].values()], ["string", "array", "number", "object", "array"])
        self.assertEqual(types["properties"]["b"]["items"], {"type": "integer"})

    def test_code_that_cannot_work(self):
        for code, reason in (("def werkzeug(:", "Syntaxfehler in Zeile 1"), ("def anders(): pass", "def werkzeug"),
                             ("def werkzeug(*args): pass", "benannte Parameter")):
            with self.assertRaisesRegex(ToolError, reason):
                own.parameters(code)
        for name, text in (("a", "lang genug hier"), ("Größe", "lang genug hier"), ("../weg", "lang genug hier"),
                           ("gut_so", "kurz")):
            with self.assertRaises(ToolError):
                own.draft(name, text, COUNT)
        with self.assertRaisesRegex(ToolError, "zu lang"):
            own.draft("gut_so", "lang genug hier", COUNT + "#" * own.MAX_CODE)


class Save(Case):
    def test_user_sees_the_whole_code_and_new_chats_have_the_tool(self):
        running = self.agent()
        out = self.save(running)
        self.assertIn("eigen_dateien_zaehlen", out)
        title, text = self.approved[0]
        self.assertIn(COUNT.strip(), text)
        self.assertIn("ordner (Text), muster (Text, optional)", text)
        self.assertEqual(self.asked, [])
        self.assertIn("nicht verfügbar", running.execute("eigen_dateien_zaehlen", "{}"))  # erst in neuen Chats
        (self.root / "arbeit" / "a.txt").write_text("x")
        new = self.agent()
        self.assertEqual(new.tools[-1]["function"]["name"], "eigen_dateien_zaehlen")  # ganz hinten
        out = new.execute("eigen_dateien_zaehlen", json.dumps({"ordner": str(self.root / "arbeit"), "laut": True, "namen": ["ä"]}))
        self.assertEqual(out, "1 Dateien, ['ä'], True")
        self.assertEqual(len(self.asked), 1)  # vor dem Ausführen gefragt

    def test_refused_and_without_asking(self):
        self.answer = "no"
        self.assertEqual(self.save(), "Vom Nutzer abgelehnt.")
        self.assertEqual(own.items(), [])
        self.answer = "free"
        self.save()
        self.assertFalse(own.get("dateien_zaehlen").ask)
        self.agent().execute("eigen_dateien_zaehlen", json.dumps({"ordner": "."}))
        self.assertEqual(self.asked, [])
        self.answer = "yes"  # neuer Code braucht eine neue Freigabe – auch die zum Ausführen
        self.save(code=COUNT + "# neu\n")
        self.assertEqual(self.approved[-1][0], "Eigenes Werkzeug ersetzen?")
        self.assertTrue(own.get("dateien_zaehlen").ask)

    def test_who_wrote_it_and_when(self):
        get = lambda: own.get("dateien_zaehlen")  # noqa: E731
        self.save(self.agent(author="Modell A"))
        made = get().made
        self.assertEqual((made[1], get().edited), ("Modell A", ("", "")))
        self.assertLess(abs((datetime.now() - datetime.fromisoformat(made[0])).total_seconds()), 120)
        own.save(dataclasses.replace(get(), active=False))  # Schalter im Fenster
        self.save(self.agent(author="Modell B"), code=COUNT + "# neu\n")
        self.assertEqual((get().made, get().edited[1]), (made, "Modell B"))
        text = written(dataclasses.replace(get(), made=("2026-12-31T14:05", "Modell A")))
        self.assertEqual(len(text.splitlines()), 2)
        for part in ("31.12.2026", "14:05", "Modell A", "Modell B"):
            self.assertIn(part, text)
        index = own.DIR / "werkzeuge.json"  # aus der Zeit, als das noch nicht dabeistand
        entry = json.loads(index.read_text(encoding="utf-8"))["dateien_zaehlen"]
        del entry["erstellt"], entry["geaendert"]
        index.write_text(json.dumps({"dateien_zaehlen": entry}), encoding="utf-8")
        self.assertEqual((get().made, get().edited, len(written(get()).splitlines())), (("", ""), ("", ""), 1))

    def test_changed_code_needs_a_new_approval(self):
        self.answer = "free"
        self.save()
        path = own.get("dateien_zaehlen").path
        path.write_text(COUNT.replace("Dateien, ", "Stück, "), encoding="utf-8")  # z. B. mit edit_file
        self.assertTrue(own.get("dateien_zaehlen").changed)
        own.save(own.get("dateien_zaehlen"))  # Schalter im Fenster umgelegt: keine Freigabe
        self.assertTrue(own.get("dateien_zaehlen").changed)
        self.approved.clear()
        call = lambda: self.agent().execute("eigen_dateien_zaehlen", '{"ordner": "."}')  # noqa: E731
        self.answer = "no"
        self.assertEqual(call(), "Vom Nutzer abgelehnt.")
        self.answer = "free"
        self.assertIn("0 Stück", call())
        self.assertIn("0 Stück", call())
        self.assertEqual(len(self.approved), 2)
        self.assertIn("Stück", self.approved[-1][1])

    def test_switched_off_or_deleted_during_the_answer(self):
        self.save()
        a = self.agent()
        call = lambda: a.execute("eigen_dateien_zaehlen", '{"ordner": "."}')  # noqa: E731
        own.save(dataclasses.replace(own.get("dateien_zaehlen"), active=False))
        self.assertIn("ausgeschaltet", call())
        own.remove("dateien_zaehlen")
        self.assertIn("gibt es nicht", call())
        self.assertEqual(self.asked, [])

    def test_always_asks_for_approval(self):
        self.save(self.agent(confirm_actions=False))
        self.assertEqual(len(self.approved), 1)

    def test_trial_run_decides(self):
        out = self.save(code="def werkzeug(zahl: int):\n    return 10 // zahl\n", beispiel={"zahl": 0})
        self.assertIn("nichts gespeichert", out)
        self.assertIn("ZeroDivisionError", out)
        self.assertIn("zahl = 0", out)  # Variablen beim Absturz
        self.assertEqual(own.items(), [])
        out = self.save(code="def werkzeug(zahl: int):\n    return {'wert': 10 // zahl}\n", beispiel={"zahl": 5})
        self.assertIn('"wert": 2', out)
        self.assertEqual([o.name for o in own.items()], ["dateien_zaehlen"])
        self.approved.clear()
        self.assertIn("unbekannt: x", self.save(beispiel={"x": 1}))  # vor der Freigabe geprüft
        self.assertEqual(self.approved, [])

    def test_stop_ends_a_running_tool(self):
        self.save(code="import time\n\n\ndef werkzeug():\n    time.sleep(60)\n")
        stop = threading.Event()
        a = self.agent(stop=stop)
        threading.Timer(1.0, stop.set).start()
        start = time.monotonic()
        a.execute("eigen_dateien_zaehlen", "{}")
        self.assertLess(time.monotonic() - start, 20)

    def test_show_and_delete(self):
        a = self.agent()
        do = lambda **kw: a.execute("eigenes_werkzeug", json.dumps(kw))  # noqa: E731
        self.assertIn("Noch keine", do(aktion="ansehen"))
        self.save(a)
        self.assertIn("- dateien_zaehlen: Zählt", do(aktion="ansehen"))
        self.assertIn(COUNT.strip(), do(aktion="ansehen", name="eigen_dateien_zaehlen"))
        self.assertIn("gibt es nicht", do(aktion="loeschen", name="fehlt"))
        self.assertIn("Gelöscht", do(aktion="loeschen", name="dateien_zaehlen"))
        self.assertEqual(own.items(), [])


class Offer(Case):
    def test_a_chat_keeps_the_tools_it_started_with(self):
        for name in ("eins", "zwei", "drei"):
            own.save(own.draft(name, f"Das Werkzeug {name}.", COUNT))
        own.save(own.Own("zwei", "Das zweite Werkzeug.", COUNT, active=False))
        self.assertEqual([o.name for o in own.active()], ["drei", "eins"])
        self.assertEqual([o.name for o in own.active(["eins", "zwei"])], ["eins"])
        self.assertEqual(own.active([]), [])

    def test_broken_files_do_no_harm(self):
        own.save(own.draft("eins", "Das Werkzeug eins.", COUNT))
        (own.DIR / "eins.py").write_text("def werkzeug(:", encoding="utf-8")
        self.assertEqual(own.active(), [])
        (own.DIR / "werkzeuge.json").write_text("{kaputt", encoding="utf-8")
        self.assertEqual(own.items(), [])

    def test_limit(self):
        with mock.patch.object(own, "MAX_ACTIVE", 1):
            own.save(own.draft("eins", "Das Werkzeug eins.", COUNT))
            own.draft("eins", "Das Werkzeug eins, neu.", COUNT)
            with self.assertRaisesRegex(ToolError, "löschen oder ausschalten"):
                own.draft("zwei", "Das Werkzeug zwei.", COUNT)

    def test_only_with_commands_and_the_group(self):
        own.save(own.draft("eins", "Das Werkzeug eins.", COUNT))
        names = lambda **kw: {s["function"]["name"] for s in self.agent(**kw).tools}  # noqa: E731
        self.assertLessEqual({"eigen_eins", "eigenes_werkzeug"}, names())
        self.assertFalse({"eigen_eins", "eigenes_werkzeug"} & names(groups={"own": False}))
        a = agent.Agent(lambda *x: "yes", files=True, workspace=str(self.root), own=own.active(), approve=lambda *x: "yes")
        self.assertFalse([s for s in a.tools if "eigen" in s["function"]["name"]])

    def test_header_in_the_chat(self):
        self.assertEqual(werkzeugtexte.describe_call("eigen_dateien_zaehlen", '{"ordner": "C:/Fotos"}'),
                         ("★", "Dateien zaehlen", "C:/Fotos"))


if __name__ == "__main__":
    unittest.main()
