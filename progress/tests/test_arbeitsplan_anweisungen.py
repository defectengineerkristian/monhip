"""Tests für app/arbeitsplan.py und app/anweisungen.py:
python -m unittest discover -s progress/tests -p test_arbeitsplan_anweisungen.py"""
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "app"))
import anweisungen as anw  # noqa: E402
import arbeitsplan as plan  # noqa: E402
from fehler import ToolError  # noqa: E402


class Arbeitsplan(unittest.TestCase):
    def test_normalize_and_render(self):
        steps = plan.normalize([{"text": "Code lesen", "status": "erledigt"},
                                {"text": "Fehler beheben", "status": "in_progress"},
                                {"text": "Tests laufen lassen", "status": "offen"}])
        assert [s["status"] for s in steps] == ["erledigt", "in_arbeit", "offen"], "englische Status werden übersetzt"
        out = plan.render(steps)
        assert out.splitlines()[0] == "Arbeitsplan (1/3 erledigt):"
        assert "☑ 1. Code lesen" in out and "▶ 2. Fehler beheben" in out and out.endswith("Jetzt: Fehler beheben")
        assert plan.render(plan.normalize(["a", "b"])).endswith("Jetzt: a"), "bloße Texte sind offene Schritte"
        assert plan.normalize('[{"text": "x", "status": "done"}]')[0]["status"] == "erledigt", "JSON als Text"
        assert plan.render(plan.normalize([{"text": "x", "status": "erledigt"}])).endswith(
            "fasse dem Nutzer das Ergebnis zusammen.")
        assert plan.current([{"text": "a", "status": "erledigt"}, {"text": "b", "status": "in_arbeit"}]) == "b"
        assert plan.current("kaputt [") == "" and plan.current(None) == "", "Kopfzeile verträgt alles"

    def test_invalid_plans(self):
        for bad, hint in (([], "mindestens"),
                          ([{"text": "a", "status": "in_arbeit"}, {"text": "b", "status": "in_arbeit"}], "Nur ein"),
                          ([{"text": "", "status": "offen"}], "Text"), ([{"text": "a", "status": "vielleicht"}], "erlaubt"),
                          (["s"] * 21, "Höchstens")):
            with self.subTest(hint=hint), self.assertRaises(ToolError) as cm:
                plan.normalize(bad)
            self.assertIn(hint, str(cm.exception))


class ProjektAnweisungen(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        for name in ("MAX_CHARS", "TOTAL_CHARS"):  # die Tests verkleinern die Grenzen
            self.addCleanup(setattr, anw, name, getattr(anw, name))

    def test_prompt_block(self):
        tmp = self.tmp
        a, b, leer = tmp / "a", tmp / "b", tmp / "leer"
        for d in (a, b, leer):
            d.mkdir()
        (a / "CLAUDE.md").write_text("Claude-Regeln", encoding="utf-8")
        (a / "MONHIP.md").write_text("Monhip-Regeln {mit Klammern}", encoding="utf-8")
        (b / "AGENTS.md").write_text("﻿Agenten-Regeln", encoding="utf-8")
        assert anw.prompt_block([leer]) == ""
        block = anw.prompt_block([a, b, leer])
        assert "Monhip-Regeln {mit Klammern}" in block and "Claude-Regeln" not in block, "MONHIP.md hat Vorrang"
        assert "Agenten-Regeln" in block and "﻿" not in block
        anw.MAX_CHARS = 20
        (b / "AGENTS.md").write_text("zeile\n" * 50, encoding="utf-8")
        assert "weiter mit read_file, start_line=4" in anw.prompt_block([b])
        anw.MAX_CHARS, anw.TOTAL_CHARS = 6000, 30
        block = anw.prompt_block([a, b])
        assert "Monhip-Regeln" in block and "Weitere Anweisungen in" in block and "zeile" not in block

    def test_list_note(self):
        """In Unterordnern weist die Ordneransicht auf die Anweisungen hin."""
        assert anw.list_note(self.tmp) == ""
        (self.tmp / "MONHIP.md").write_text("Regeln", encoding="utf-8")
        assert "MONHIP.md" in anw.list_note(self.tmp)


if __name__ == "__main__":
    unittest.main()
