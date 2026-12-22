"""app/ffmpeg.py: passendes Paket finden, Liste zum Zusammenfügen, Ausführen mit Fehlermeldung und „Stopp“ (ffmpeg wird
durch Python nachgestellt)."""

import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "app"))

import engines  # noqa: E402
import ffmpeg  # noqa: E402


def asset(name: str) -> dict:
    return {"name": name, "browser_download_url": f"https://example.org/{name}", "size": 7, "digest": "sha256:" + "a" * 64}


class Offer(unittest.TestCase):
    def offer(self, windows: bool, machine: str, *names: str):
        with mock.patch.object(ffmpeg.plattform, "WINDOWS", windows), mock.patch.object(ffmpeg.plattform, "MAC", False), \
                mock.patch.object(ffmpeg.platform, "machine", return_value=machine), \
                mock.patch.object(ffmpeg.downloads, "get_json", return_value={"assets": [asset(n) for n in names]}):
            return ffmpeg.offer()

    def test_newest_version_for_the_system(self):
        names = [f"ffmpeg-n{v}-latest-{system}-{kind}-{v}.{ending}" for v in ("9.1", "10.0")
                 for system, ending in (("win64", "zip"), ("linux64", "tar.xz"), ("linuxarm64", "tar.xz"))
                 for kind in ("gpl", "lgpl")]
        for windows, machine, wanted in ((True, "AMD64", "win64-lgpl-10.0.zip"),
                                         (False, "x86_64", "linux64-lgpl-10.0.tar.xz"),
                                         (False, "aarch64", "linuxarm64-lgpl-10.0.tar.xz")):
            with self.subTest(wanted=wanted):
                (name, url, size, digest), target = self.offer(windows, machine, *names)
                self.assertTrue(name.endswith(wanted), name)
                self.assertEqual((url, size, digest), (f"https://example.org/{name}", 7, "a" * 64))
                self.assertEqual(target.name, "ffmpeg-b1000-lgpl")
        self.assertRaises(RuntimeError, self.offer, True, "AMD64", "ffmpeg-master-latest-win64-gpl.zip")


class Run(unittest.TestCase):
    """Statt ffmpeg läuft Python mit einem kleinen Skript."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)

    def run_script(self, code: str, timeout: float = 20, stop=None) -> bytes:
        script = self.dir / "ffmpeg.py"
        script.write_text(code, encoding="utf-8")
        popen = ffmpeg.plattform.popen
        with mock.patch.object(ffmpeg, "find", return_value=script), \
                mock.patch.object(ffmpeg.plattform, "popen", lambda args, **kw: popen([sys.executable, *args], **kw)):
            return ffmpeg.run(["-i", "ä b.wav"], timeout, stop)

    def test_output_and_error_line(self):
        self.assertEqual(self.run_script("import sys; print(sys.argv[-1] == 'ä b.wav', end='')"), b"True")
        with self.assertRaisesRegex(RuntimeError, "kein Ton darin$"):
            self.run_script("import sys; sys.stderr.write('erste Zeile\\nkein Ton darin\\n'); sys.exit(1)")

    def test_timeout_and_stop(self):
        started = time.monotonic()
        with self.assertRaises(RuntimeError):
            self.run_script("import time; time.sleep(30)", timeout=1)
        stop = threading.Event()
        threading.Timer(0.5, stop.set).start()
        with self.assertRaises(engines.Cancelled):
            self.run_script("import time; time.sleep(30)", stop=stop)
        self.assertLess(time.monotonic() - started, 15)

    def test_concat_list_with_apostrophe(self):
        listing = self.dir / "liste.txt"
        args = ffmpeg.concat([self.dir / "Anna's Lied.wav", self.dir / "b.wav"], listing)
        self.assertEqual(args[-2:], ["-i", str(listing)])
        lines = listing.read_text(encoding="utf-8").splitlines()
        self.assertTrue(lines[0].startswith("file '") and lines[0].endswith("/Anna'\\''s Lied.wav'"), lines[0])
        self.assertEqual(len(lines), 2)


if __name__ == "__main__":
    unittest.main()
