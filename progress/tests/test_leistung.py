"""Leistung: Die Chatspalte behält beim Ziehen am Fensterrand ihre Größe (Tk setzte sonst bei jedem Schritt den
sichtbaren Verlauf neu)."""
import gc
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


@unittest.skipUnless(os.environ.get("DISPLAY") or sys.platform == "win32", "braucht einen Bildschirm")
class ColumnWhileDragging(unittest.TestCase):
    @classmethod
    def tearDownClass(cls):
        gc.collect()  # Tk-Reste hier: In einem anderen Thread wartet jede Schrift eine Sekunde auf Tk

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
