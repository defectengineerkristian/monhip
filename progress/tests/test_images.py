"""app/images.py: Größe und Drehung aus dem Dateikopf, Umwandeln, Fassung fürs Modell, Zwischenablage, bilder_bearbeiten."""
import os
from pathlib import Path
import shutil
import struct
import sys
import tempfile
import threading
import unittest
from unittest import mock
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "app"))

import bildwerk  # noqa: E402
import filedrop  # noqa: E402
import images  # noqa: E402

RED, BLUE = (200, 30, 30), (30, 60, 220)
CAN_CONVERT = sys.platform == "win32" or images.pillow() or shutil.which("magick") or shutil.which("convert")


def write_png(path: Path, w: int, h: int) -> Path:
    """Links rot, rechts blau."""
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    row = b"\0" + bytes(RED) * (w // 2) + bytes(BLUE) * (w - w // 2)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(row * h)) + chunk(b"IEND", b""))
    return path


def exif(turn: int, order: str = ">") -> bytes:
    """APP1-Abschnitt eines Handyfotos mit Drehung (vor ihr ein Texteintrag, dahinter die Kamera)."""
    mark = b"MM\0*" if order == ">" else b"II*\0"
    entries = (struct.pack(order + "HHII", 0x010F, 2, 9, 60) + struct.pack(order + "HHIHH", 0x0112, 3, 1, turn, 0)
               + struct.pack(order + "HHII", 0x8769, 4, 1, 80))
    tiff = mark + struct.pack(order + "IH", 8, 3) + entries + b"\0" * 40
    return b"\xff\xe1" + struct.pack(">H", len(tiff) + 8) + b"Exif\0\0" + tiff


def turned(path: Path, turn: int, order: str = ">") -> Path:
    data = path.read_bytes()
    path.write_bytes(data[:2] + exif(turn, order) + data[2:])
    return path


class Head(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)

    def head(self, data: bytes):
        (self.dir / "x").write_bytes(data)
        return images._head(self.dir / "x")

    def test_formats(self):
        self.assertEqual(images._head(write_png(self.dir / "a.png", 40, 20)), (40, 20, 1))
        self.assertEqual(self.head(b"GIF89a" + struct.pack("<HH", 320, 200) + bytes(20)), (320, 200, 1))
        self.assertEqual(self.head(b"BM" + bytes(16) + struct.pack("<ii", 64, -48) + bytes(20)), (64, 48, 1))
        tiff = b"II*\0" + struct.pack("<IH", 8, 2) + struct.pack("<HHII", 0x100, 4, 1, 900) + struct.pack(
            "<HHIHH", 0x101, 3, 1, 600, 0)
        self.assertEqual(self.head(tiff), (900, 600, 1))

    def test_jpeg_with_filler_and_exif(self):
        frame = b"\xff\xff\xc2" + struct.pack(">HBHH", 11, 8, 3000, 4000) + bytes(4)
        for order in "<>":
            self.assertEqual(self.head(b"\xff\xd8" + exif(6, order) + b"\xff\xdb\0\x04ab" + frame), (4000, 3000, 6))
            self.assertEqual(images.size(self.dir / "x"), (3000, 4000))
        self.assertEqual(self.head(b"\xff\xd8\xff\xe1\0\x0aExif\0\0MM" + frame), (4000, 3000, 1))  # EXIF abgeschnitten

    def test_broken(self):
        for data in (b"", b"\x89PNG kaputt", b"\xff\xd8", b"\xff\xd8\xff\xe0\0", b"BM", b"Text", b"II*\0\x08\0\0\0"):
            with self.subTest(data=data), self.assertRaises(ValueError):
                self.head(data)


@unittest.skipUnless(CAN_CONVERT, "braucht Windows, Pillow oder ImageMagick")
class Convert(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        patch = mock.patch.object(images, "TEMP_DIR", self.dir / "temp")
        patch.start()
        self.addCleanup(patch.stop)
        self.src = write_png(self.dir / "breit 'ä' & Co.png", 400, 200)

    def pixel(self, path: Path, x: int, y: int) -> tuple:
        """Farbe eines Punkts (über eine BMP-Datei gelesen, die unten beginnt)."""
        bmp = self.dir / "punkt.bmp"
        w, h = images.convert(path, bmp)
        data = bmp.read_bytes()
        start, bits = struct.unpack("<I", data[10:14])[0], struct.unpack("<H", data[28:30])[0]
        at = start + (h - 1 - y) * ((w * bits // 8 + 3) & ~3) + x * bits // 8
        return tuple(reversed(data[at:at + 3]))

    def near(self, color, wanted):
        self.assertLess(max(abs(a - b) for a, b in zip(color, wanted)), 12, (color, wanted))

    def test_every_format_and_never_enlarged(self):
        for suffix in (".png", ".jpg", ".bmp", ".gif", ".tif"):
            with self.subTest(suffix=suffix):
                out = self.dir / "neu" / f"a{suffix}"
                self.assertEqual(images.convert(self.src, out, 100, 100), (100, 50))
                self.assertEqual(images.size(out), (100, 50))
                self.assertEqual(images.convert(self.src, out, 4000, 4000), (400, 200))

    def test_edges_keep_their_color(self):
        out = self.dir / "klein.png"
        images.convert(self.src, out, 60, 60)
        for x, wanted in ((0, RED), (59, BLUE)):
            for y in (0, 29):
                self.near(self.pixel(out, x, y), wanted)

    def test_turn_clockwise(self):
        out = self.dir / "gedreht.png"
        self.assertEqual(images.convert(self.src, out, 100, 100, turn=90), (50, 100))
        self.near(self.pixel(out, 25, 5), RED)  # links → oben
        self.near(self.pixel(out, 25, 95), BLUE)

    def test_phone_photo_is_shown_upright(self):
        photo = self.dir / "handy.jpg"
        images.convert(self.src, photo)
        turned(photo, 6)  # gespeichert 400×200, gemeint 200×400: um 90° im Uhrzeigersinn
        self.assertEqual(images.size(photo), (200, 400))
        doc = images.read(photo, self.dir / "vorschau.png", 100)
        self.assertEqual((doc.kind, doc.image, images.size(doc.thumb)), ("Bild (JPG)", (200, 400), (50, 100)))
        self.assertNotEqual(doc.shown, photo)
        self.assertEqual(images._head(doc.shown), (200, 400, 1))
        self.near(self.pixel(doc.shown, 100, 10), RED)
        self.near(self.pixel(doc.shown, 100, 390), BLUE)
        self.assertEqual(images.for_model(photo), doc.shown)  # beim zweiten Mal fertig
        self.assertEqual([p.name for p in (self.dir / "temp").iterdir()], [doc.shown.name])

    def test_model_gets_small_pictures_unchanged(self):
        self.assertEqual(images.for_model(self.src), self.src)
        with mock.patch.object(images, "MODEL_PIXELS", 200 * 100):
            small = images.for_model(self.src)
        self.assertEqual(images.size(small), (200, 100))
        bmp = self.dir / "a.bmp"
        images.convert(self.src, bmp)
        self.assertEqual(images.for_model(bmp).suffix, ".png")  # sonst ginge es unverdichtet an llama-server

    def test_broken_picture(self):
        bad = self.dir / "kaputt.png"
        bad.write_bytes(b"\x89PNG\r\n\x1a\nkaputt")
        with self.assertRaises(ValueError):
            images.convert(bad, self.dir / "x.png", 100, 100)

    def test_batch_with_errors_and_stop(self):
        bad = self.dir / "kaputt.png"
        bad.write_bytes(b"\x89PNG kaputt")
        opts = bildwerk.options(max_kante=100, format="jpg", drehen=90)
        jobs = bildwerk.plan([self.src, bad], self.dir / "bearbeitet", opts)
        done, errors = bildwerk.run(jobs, opts)
        self.assertEqual([(d.name, size) for _, d, size in done], [("breit 'ä' & Co.jpg", "50×100")])
        self.assertEqual(len(errors), 1)
        self.assertTrue(errors[0].startswith("kaputt.png: "), errors)
        self.assertFalse(jobs[1][1].exists())
        stop = threading.Event()
        stop.set()
        self.assertEqual(bildwerk.run(jobs, opts, stop), ([], ["Vom Nutzer gestoppt."]))

    @unittest.skipUnless(sys.platform == "win32", "nur Windows")
    def test_clipboard_and_screen(self):
        before = filedrop.clipboard_text()
        try:
            images.copy_image(self.src)
            self.assertTrue(filedrop.clipboard_has_image())
            pasted = images.save_clipboard()
            self.assertEqual(images.size(pasted), (400, 200))
            self.near(self.pixel(pasted, 10, 10), RED)
            self.near(self.pixel(pasted, 390, 190), BLUE)
            filedrop.set_clipboard_text("Grüße\n🙂")
            self.assertEqual(filedrop.clipboard_text(), "Grüße\n🙂")
            self.assertFalse(filedrop.clipboard_has_image())
            self.assertIsNone(images.save_clipboard())
        finally:
            filedrop.set_clipboard_text(before or "")
        shot, w, h = images.screenshot()
        self.assertEqual(images.size(shot), (w, h))
        self.assertGreater(w * h, 300_000)


if __name__ == "__main__":
    unittest.main()
