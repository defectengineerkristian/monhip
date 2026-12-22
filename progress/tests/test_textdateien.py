"""Textdateien ändern und überschreiben, ohne sie nebenbei umzukodieren: edit_file/write_file (Agent) und
projekt_edit/projekt_write (Teamwork-Projektordner) behalten Kodierung (UTF-8, UTF-8 mit BOM, Windows-1252) und
Zeilenenden der Datei: python -m unittest discover -s progress/tests -p test_textdateien.py"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "app"))

import agent
import teamwork_projekt as projekt
import dateien
import werkzeugtexte

CSV_1252 = "Name;Größe;Straße\r\nMüller;12;Hauptstraße\r\n".encode("cp1252")
PS1_BOM = "\ufeffWrite-Host 'Grüße'\r\nWrite-Host 'Ende'\r\n".encode("utf-8")
UTF16 = "\ufeffName;Größe\r\nMüller;12\r\n".encode("utf-16-le")  # „Unicode“ in Excel, Notepad und PowerShell


class AgentFiles(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ws = Path(tmp.name)
        self.agent = agent.Agent(lambda *_: "yes", files=True, workspace=str(self.ws), confirm_actions=False)

    def run_tool(self, tool, **args):
        return self.agent.execute(tool, json.dumps(args))

    def file(self, name: str, data: bytes) -> Path:
        p = self.ws / name
        p.write_bytes(data)
        return p

    def test_edit_keeps_windows_1252(self):
        p = self.file("konto.csv", CSV_1252)
        out = self.run_tool("edit_file", path="konto.csv", old_text="12", new_text="13")
        self.assertNotIn("Hinweis", out)
        self.assertEqual(p.read_bytes(), CSV_1252.replace(b"12", b"13"))

    def test_edit_keeps_the_bom(self):
        p = self.file("gruss.ps1", PS1_BOM)
        self.run_tool("edit_file", path="gruss.ps1", old_text="Ende", new_text="Fertig")
        self.assertEqual(p.read_bytes(), PS1_BOM.replace(b"Ende", b"Fertig"))

    def test_utf16_is_read_found_and_edited(self):
        p = self.file("export.csv", UTF16)
        self.assertIn("Müller;12", self.run_tool("read_file", path="export.csv"))
        self.assertIn("export.csv", self.run_tool("search_files", path=".", pattern="*", text="müller"))
        out = self.run_tool("edit_file", path="export.csv", old_text="12", new_text="13")
        self.assertTrue(werkzeugtexte.result_ok(out), out)
        self.assertEqual(p.read_bytes(), UTF16.replace("12".encode("utf-16-le"), "13".encode("utf-16-le")))

    def test_inserted_lines_get_the_line_endings_of_the_file(self):
        crlf = self.file("crlf.txt", b"eins\r\nzwei\r\n")
        lf = self.file("lf.sh", b"#!/bin/sh\necho eins\n")
        self.run_tool("edit_file", path="crlf.txt", old_text="zwei", new_text="zwei\ndrei")
        self.run_tool("edit_file", path="lf.sh", old_text="echo eins", new_text="echo eins\r\necho zwei")
        self.assertEqual(crlf.read_bytes(), b"eins\r\nzwei\r\ndrei\r\n")
        self.assertEqual(lf.read_bytes(), b"#!/bin/sh\necho eins\necho zwei\n")

    def test_characters_unknown_to_windows_1252_make_it_utf8_with_a_note(self):
        p = self.file("emoji.txt", "Größe\r\n".encode("cp1252"))
        out = self.run_tool("edit_file", path="emoji.txt", old_text="Größe", new_text="Größe 😀")
        self.assertTrue(werkzeugtexte.result_ok(out), out)
        self.assertIn("jetzt UTF-8", out)
        self.assertEqual(p.read_bytes(), "Größe 😀\r\n".encode("utf-8"))

    def test_unknown_encoding_is_not_edited(self):
        data = b"\x81\x8d caf\xe9\n"  # weder UTF-8 noch Windows-1252: gelesen nur mit Ersatzzeichen
        p = self.file("raetsel.txt", data)
        out = self.run_tool("edit_file", path="raetsel.txt", old_text="caf", new_text="tee")
        self.assertFalse(werkzeugtexte.result_ok(out), out)
        self.assertIn("Zeichenkodierung", out)
        self.assertEqual(p.read_bytes(), data)

    def test_overwrite_keeps_encoding_and_line_endings(self):
        csv = self.file("konto.csv", CSV_1252)
        sh = self.file("start.sh", b"#!/bin/sh\necho alt\n")
        self.run_tool("write_file", path="konto.csv", content="Name;Größe\nMeier;7\n")
        self.run_tool("write_file", path="start.sh", content="#!/bin/sh\r\necho neu\r\n")
        self.assertEqual(csv.read_bytes(), "Name;Größe\r\nMeier;7\r\n".encode("cp1252"))
        self.assertEqual(sh.read_bytes(), b"#!/bin/sh\necho neu\n")

    def test_new_file_is_utf8_with_the_systems_line_endings(self):
        self.run_tool("write_file", path="neu/notiz.txt", content="Grüße\neins\r\nzwei")
        self.assertEqual((self.ws / "neu" / "notiz.txt").read_bytes(),
                         "Grüße\neins\nzwei".replace("\n", os.linesep).encode("utf-8"))

    def test_read_file_still_reads_every_encoding(self):
        self.file("konto.csv", CSV_1252)
        self.file("raetsel.txt", b"\x81\x8d caf\xe9\n")
        self.assertIn("Größe", self.run_tool("read_file", path="konto.csv"))
        self.assertIn("caf", self.run_tool("read_file", path="raetsel.txt"))


class DocumentSearch(unittest.TestCase):
    """search_files merkt sich den Text umgewandelter Dokumente (PDF, Office), solange sie sich nicht ändern."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.clear_cache()
        self.addCleanup(self.clear_cache)
        self.calls = []
        real = agent.documents.read

        def counting_read(path):
            self.calls.append(Path(path).name)
            return real(path)

        patcher = mock.patch.object(agent.documents, "read", counting_read)
        patcher.start()
        self.addCleanup(patcher.stop)
        worker = agent.Agent(lambda *_: "yes", files=True, workspace=str(self.base), confirm_actions=False)
        worker.tool_create_word_document("brief.docx", "Brief", "Das Zahlungsziel ist 14 Tage.")
        worker.tool_create_word_document("anderer.docx", "Anderer", "Nichts Besonderes.")
        self.worker = worker

    @staticmethod
    def clear_cache():
        dateien._doc_texts.clear()
        dateien._doc_chars = 0

    def test_documents_are_converted_once(self):
        first = dateien.search_files(self.base, "*", "zahlungsziel")
        self.assertEqual(sorted(self.calls), ["anderer.docx", "brief.docx"])
        self.assertEqual(dateien.search_files(self.base, "*", "zahlungsziel"), first)
        self.assertEqual(len(self.calls), 2, "beim zweiten Mal aus dem Zwischenspeicher")
        self.assertIn("brief.docx:", first)

    def test_changed_document_is_read_again(self):
        dateien.search_files(self.base, "*", "zahlungsziel")
        self.worker.tool_create_word_document("anderer.docx", "Anderer", "Auch hier: Zahlungsziel 30 Tage.")
        found = dateien.search_files(self.base, "*", "zahlungsziel")
        self.assertEqual(self.calls.count("anderer.docx"), 2)
        self.assertIn("anderer.docx:", found)

    def test_cache_stays_small(self):
        with mock.patch.object(dateien, "DOC_CACHE_CHARS", 1):
            dateien.search_files(self.base, "*", "zahlungsziel")
        self.assertEqual(len(dateien._doc_texts), 1, "ältere Dokumente fallen heraus")
        self.assertEqual(dateien._doc_chars, len(next(iter(dateien._doc_texts.values()))[1]))

    def test_large_documents_are_searched_but_not_large_text_files(self):
        big_pdf = self.base / "scan.pdf"
        big_pdf.write_bytes(b"%PDF-1.7\n" + b"0" * 4_000_000)  # groß durch Bilder, nicht durch Text
        (self.base / "riesig.log").write_bytes(b"Zahlungsziel\n" + b"x" * 4_000_000)
        fake = SimpleNamespace(text="Seite 1: Zahlungsziel sofort")
        with mock.patch.object(agent.documents, "read", lambda path: fake if Path(path).name == "scan.pdf"
                               else self.fail(f"unerwartet: {path}")):
            found = dateien.search_files(self.base, "*.pdf", "zahlungsziel") + dateien.search_files(self.base, "*.log",
                                                                                                    "zahlungsziel")
        self.assertIn("scan.pdf:1: Seite 1: Zahlungsziel sofort", found)
        self.assertNotIn("riesig.log:", found)

    def test_long_search_stops_with_a_note(self):
        with mock.patch.object(dateien, "SEARCH_TIME_LIMIT", -1):
            found = dateien.search_files(self.base, "*", "zahlungsziel")
        self.assertIn("abgebrochen", found)


class ProjectFiles(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "projekt"
        self.root.mkdir()
        self.folder = projekt.ProjectFolder(self.root, write=True, versions=None)

    def run_op(self, op, **args):
        return self.folder.run(op, args, "m1", "Helfer", False)["text"]

    def test_edit_and_write_keep_encoding_and_line_endings(self):
        (self.root / "konto.csv").write_bytes(CSV_1252)
        (self.root / "gruss.ps1").write_bytes(PS1_BOM)
        self.run_op("edit", path="konto.csv", old_text="12", new_text="12\nSchulz;3")
        self.assertEqual((self.root / "konto.csv").read_bytes(), CSV_1252.replace(b"12", b"12\r\nSchulz;3"))
        self.run_op("read", path="gruss.ps1")  # überschreiben erst nach dem Lesen
        self.run_op("write", path="gruss.ps1", content="Write-Host 'Tschüss'\n")
        self.assertEqual((self.root / "gruss.ps1").read_bytes(), "\ufeffWrite-Host 'Tschüss'\r\n".encode("utf-8"))

    def test_unknown_encoding_is_not_edited(self):
        (self.root / "raetsel.txt").write_bytes(b"\x81\x8d caf\xe9\n")
        with self.assertRaises(projekt.ProjectError):
            self.run_op("edit", path="raetsel.txt", old_text="caf", new_text="tee")
        self.assertEqual((self.root / "raetsel.txt").read_bytes(), b"\x81\x8d caf\xe9\n")


if __name__ == "__main__":
    unittest.main()
