"""Zahlen in der Sprache der Oberfläche, Dateien ganz oder gar nicht schreiben, Text aus PDFs mit Auszeichnungen."""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "app"))

import i18n  # noqa: E402
import pdftext  # noqa: E402
import plattform  # noqa: E402
import speicher  # noqa: E402


def pdf(content: bytes) -> bytes:
    """PDF mit einer Seite, diesem Seiteninhalt und der Schrift Helvetica."""
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
               b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 5 0 R >> >> "
               b"/Contents 4 0 R >>",
               b"<< /Length %d >>\nstream\n%s\nendstream" % (len(content), content),
               b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    body = b"".join(b"%d 0 obj\n%s\nendobj\n" % (i, o) for i, o in enumerate(objects, 1))
    return b"%PDF-1.4\n" + body + b"trailer << /Root 1 0 R /Size 6 >>\n%%EOF"


class PdfText(unittest.TestCase):
    def test_marked_content_inside_a_text_block(self):
        text, pages = pdftext.extract(pdf(b"BT /F1 12 Tf 72 700 Td (Erste Zeile) Tj /Span << /ActualText (x) >> BDC "
                                          b"0 -20 Td (Zweite Zeile) Tj EMC ET"))
        self.assertEqual(pages, 1)
        self.assertEqual([x for x in text.splitlines() if x and not x.startswith("---")],
                         ["Erste Zeile", "Zweite Zeile"])


class WriteFile(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)

    def test_text_and_bytes_replace_the_whole_file(self):
        target = self.dir / "neu" / "notiz.json"
        plattform.write_file(target, "größer")
        self.assertEqual(target.read_bytes(), "größer".encode("utf-8"))
        plattform.write_file(target, b"\x00\x01")
        self.assertEqual(target.read_bytes(), b"\x00\x01")
        self.assertEqual([p.name for p in target.parent.iterdir()], ["notiz.json"])

    def test_a_tmp_file_of_the_user_stays(self):
        (self.dir / "plan.tmp").write_bytes(b"vom Nutzer")
        plattform.write_file(self.dir / "plan.docx", b"neu")
        self.assertEqual((self.dir / "plan.tmp").read_bytes(), b"vom Nutzer")

    def test_a_blocked_file_keeps_its_content(self):
        target = self.dir / "brief.docx"
        target.write_bytes(b"alt")
        with mock.patch.object(Path, "replace", side_effect=PermissionError), \
                mock.patch.object(plattform.time, "sleep"), \
                self.assertRaisesRegex(PermissionError, "anderen Programm"):
            plattform.write_file(target, b"neu")
        self.assertEqual([p.name for p in self.dir.iterdir()], ["brief.docx"])
        self.assertEqual(target.read_bytes(), b"alt")


class Numbers(unittest.TestCase):
    def test_decimal_sign_follows_the_language(self):
        for language, number, size in (("de", "2,50", "1,5 KB"), ("en", "2.50", "1.5 KB")):
            with self.subTest(language=language), mock.patch.object(i18n, "_language", language):
                self.assertEqual(i18n.number(2.5, 2), number)
                self.assertEqual(speicher.size_text(1536), size)
                self.assertEqual(speicher.size_text(5), "5 B")


if __name__ == "__main__":
    unittest.main()
