"""Tests für manuelle Updates (app/aktualisieren.py): Versionen vergleichen, Installationsart erkennen, nur Dateien
mit Prüfsumme, Programmdateien aus einem echten .deb einspielen (alter Stand bleibt als app.vorher) – ohne Netz.
python -m unittest discover -s progress/tests -p test_aktualisieren.py"""

import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "app"))

import aktualisieren as upd


def make_deb(path: Path, files: dict[str, bytes]) -> Path:
    """Kleines Debian-Paket (ar-Archiv mit data.tar.xz) wie das von installer/linux/build_deb.py."""
    import io
    import tarfile
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:xz") as tf:
        for name, data in files.items():
            info = tarfile.TarInfo("./" + name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    out = b"!<arch>\n"
    for name, data in (("debian-binary", b"2.0\n"), ("data.tar.xz", buf.getvalue())):
        out += f"{name:<16}{0:<12}{0:<6}{0:<6}{100644:<8}{len(data):<10}`\n".encode() + data
        if len(data) % 2:
            out += b"\n"
    path.write_bytes(out)
    return path


class Versions(unittest.TestCase):
    def test_parse_and_compare(self):
        self.assertEqual(upd.parse_version("v0.0.3"), (0, 0, 3))
        self.assertEqual(upd.parse_version("Monhip 1.10.2-beta"), (1, 10, 2))
        self.assertEqual(upd.parse_version("kein"), ())
        self.assertTrue(upd.newer("v0.0.10", "0.0.9"))   # Zahlen, nicht Text
        self.assertFalse(upd.newer("v0.0.3", "0.0.3"))
        self.assertFalse(upd.newer("v0.0.2", "0.0.3"))
        self.assertFalse(upd.newer("", "0.0.3"))

    def test_ask_once_until_updated(self):
        """Einmal fragen; nach „Nein danke“ still – bis eine andere Version läuft (egal wie aktualisiert)."""
        cfg = {}
        self.assertEqual(upd.startup_state(cfg, "0.0.3"), (True, True))    # erster Start: fragen
        self.assertEqual(upd.startup_state(cfg, "0.0.3"), (True, False))
        cfg["update_prompt"] = False                                        # „Nein danke“
        self.assertEqual(upd.startup_state(cfg, "0.0.3"), (False, False))  # nächster Start: still
        self.assertEqual(upd.startup_state(cfg, "0.0.3"), (False, False))
        self.assertEqual(upd.startup_state(cfg, "0.0.4"), (True, True))     # aktualisiert: wieder fragen
        self.assertTrue(cfg["update_prompt"])
        self.assertEqual(cfg["update_seen_version"], "0.0.4")

    def test_notes_as_plain_text(self):
        text = upd.notes_text("## Neu\n- **Rechenstation**: Modelle teilen\n\n> Hinweis\n" + "- x\n" * 20)
        self.assertTrue(text.startswith("Neu\n• Rechenstation: Modelle teilen\nHinweis"))
        self.assertEqual(len(text.splitlines()), 8)

    def test_install_kind(self):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, d, True)
        self.assertEqual(upd.install_kind(d), "files")
        (d / ".git").mkdir()
        self.assertEqual(upd.install_kind(d), "git")
        (d / ".git").rmdir()
        (d / "installation.json").write_text("{}")
        self.assertEqual(upd.install_kind(d), "setup" if upd.plattform.WINDOWS else "files")


class Release(unittest.TestCase):
    API = {"tag_name": "v0.0.4", "html_url": "https://github.com/x/y/releases/tag/v0.0.4", "body": "Neu: …",
           "assets": [{"name": "Monhip-Setup.exe", "browser_download_url": "https://x/Monhip-Setup.exe", "size": 5,
                       "digest": "sha256:" + "a" * 64},
                      {"name": "monhip_0.0.4_all.deb", "browser_download_url": "https://x/monhip.deb", "size": 7}]}

    def test_latest_and_matching_file(self):
        with mock.patch.object(upd.downloads, "get_json", return_value=self.API):
            info = upd.latest()
        self.assertEqual((info["version"], info["tag"]), ("0.0.4", "v0.0.4"))
        name, asset = upd.asset_for(info, "setup")
        self.assertEqual((name, asset["sha256"]), ("Monhip-Setup.exe", "a" * 64))
        with self.assertRaises(upd.UpdateError) as cm:  # das .deb hat keine Prüfsumme → wird nicht genommen
            upd.asset_for(info, "deb")
        self.assertIn("Prüfsumme", str(cm.exception))

    def test_no_release_or_offline(self):
        with mock.patch.object(upd.downloads, "get_json", return_value={"message": "Not Found"}):
            with self.assertRaises(upd.UpdateError):
                upd.latest()
        with mock.patch.object(upd.downloads, "get_json", side_effect=OSError("offline")):
            with self.assertRaises(upd.UpdateError):
                upd.latest()


class ApplyFiles(unittest.TestCase):
    def test_program_files_from_package(self):
        code = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, code, True)
        deb = make_deb(code / "monhip_9.9.9_all.deb", {
            "opt/monhip/Monhip.pyw": b"# neu", "opt/monhip/app/monhip.py": b"VERSION = '9.9.9'",
            "opt/monhip/app/aktualisieren.py": b"# neu", "opt/monhip/app/fonts/MonhipIcons.ttf": b"ttf",
            "opt/monhip/app/../../boese.py": b"# nie", "usr/bin/monhip": b"#!/bin/sh"})
        (code / "app").mkdir()
        (code / "app" / "alt.py").write_text("# alter Stand")
        (code / "Monhip.pyw").write_text("# alt")
        (code / "chats").mkdir()
        (code / "chats" / "c.json").write_text("{}")  # Nutzerdaten bleiben unberührt
        note = upd.apply_files(deb, code)
        self.assertIn(upd.KEEP_NAME, note)
        self.assertEqual((code / "app" / "monhip.py").read_bytes(), b"VERSION = '9.9.9'")
        self.assertEqual((code / "app" / "fonts" / "MonhipIcons.ttf").read_bytes(), b"ttf")
        self.assertFalse((code / "app" / "alt.py").exists())
        self.assertTrue((code / upd.KEEP_NAME / "alt.py").is_file())
        self.assertEqual((code / "Monhip.pyw").read_bytes(), b"# neu")
        self.assertFalse((code / "boese.py").exists() or (code.parent / "boese.py").exists())  # nichts außerhalb
        self.assertFalse((code / "usr").exists())
        self.assertEqual((code / "chats" / "c.json").read_text(), "{}")
        self.assertFalse((code / "app.neu").exists())

    def test_broken_package_leaves_everything(self):
        code = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, code, True)
        (code / "app").mkdir()
        (code / "app" / "monhip.py").write_text("# bleibt")
        bad = code / "kaputt.deb"
        bad.write_bytes(b"kein Paket")
        with self.assertRaises(upd.UpdateError):
            upd.apply_files(bad, code)
        self.assertEqual((code / "app" / "monhip.py").read_text(), "# bleibt")


if __name__ == "__main__":
    unittest.main()
