"""Leistung: Die Chatspalte behält beim Ziehen am Fensterrand ihre Größe (Tk setzte sonst bei jedem Schritt den
sichtbaren Verlauf neu), und Vorschaubilder entstehen gebündelt (images.fit_many – unter Windows eine PowerShell)."""
import os
from pathlib import Path
import struct
import sys
import tempfile
import types
import unittest
from unittest import mock
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "app"))

import images  # noqa: E402


def write_png(path: Path, w: int, h: int):
    """Einfarbiges PNG ohne Zusatzpakete."""
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xffffffff)

    rows = b"".join(b"\0" + b"\x80\x40\x20" * w for _ in range(h))
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


class FitMany(unittest.TestCase):
    def test_nothing_to_do(self):
        self.assertEqual(images.fit_many([]), [])

    @unittest.skipUnless(sys.platform == "win32" or images.pillow(), "braucht System.Drawing bzw. Pillow")
    def test_many_images_at_once_broken_ones_are_none(self):
        with tempfile.TemporaryDirectory() as folder:
            d = Path(folder)
            write_png(d / "breit 'ä'.png", 400, 200)  # Anführungszeichen und Umlaut im Pfad
            write_png(d / "hoch.png", 90, 300)
            (d / "kaputt.png").write_bytes(b"\x89PNG kaputt")
            jobs = [(d / "breit 'ä'.png", d / "aus" / "a.png", 100, 100),
                    (d / "hoch.png", d / "aus" / "b.png", 100, 100),
                    (d / "kaputt.png", d / "aus" / "c.png", 100, 100)]
            calls = []
            real = images.powershell
            with mock.patch.object(images, "powershell", side_effect=lambda s: calls.append(s) or real(s)):
                sizes = images.fit_many(jobs)
            self.assertEqual(sizes, [(100, 50), (30, 100), None])
            self.assertEqual(images.png_size(d / "aus" / "a.png"), (100, 50))
            if sys.platform == "win32":
                self.assertEqual(len(calls), 1)  # eine PowerShell für alle


@unittest.skipUnless(os.environ.get("DISPLAY") or sys.platform == "win32", "braucht einen Bildschirm")
class ColumnWhileDragging(unittest.TestCase):
    def test_size_stays_while_dragging_and_follows_afterwards(self):
        import tkinter as tk
        import chatview
        root = tk.Tk()
        self.addCleanup(root.destroy)
        root.withdraw()
        frame = tk.Frame(root)
        text = tk.Text(frame, width=1, height=1)
        view = chatview.ChatView(text, 1.0)
        view.fixed_column()
        size = lambda w, h: types.SimpleNamespace(width=w, height=h)
        view._place_column(size(1000, 600))  # ein einzelner Sprung gilt sofort
        self.assertEqual(int(text.place_info()["height"]), 600)
        for k in range(1, 6):  # schnell hintereinander wie beim Ziehen am Fensterrand
            view._place_column(size(1000 - 10 * k, 600 - 8 * k))
        info = text.place_info()
        self.assertEqual(int(info["height"]), 600)  # keine neue Größe, also kein Neusetzen des Verlaufs
        self.assertEqual(int(info["y"]), 560 - 600)  # unten bündig: das Ende des Verlaufs bleibt sichtbar
        with mock.patch.object(frame, "winfo_width", return_value=950), \
                mock.patch.object(frame, "winfo_height", return_value=560):
            view._settle_column()  # Ziehen hält inne
        info = text.place_info()
        self.assertEqual((int(info["y"]), int(info["height"])), (0, 560))


if __name__ == "__main__":
    unittest.main()
