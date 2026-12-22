"""Tests für app/engines.py (gemeinsam für llama.cpp, stable-diffusion.cpp, trellis.cpp, whisper.cpp): Arten benennen
und ordnen, beste installierte Fassung finden, Release und fehlende Modelle suchen, Programme ausführen; dazu die
Rückfrage vor einem Download (downloads.py)."""

import re
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "app"))

import downloads
import engines


class Kinds(unittest.TestCase):
    def test_labels(self):
        self.assertEqual([engines.kind_label(k) for k in ("cuda12", "cuda-13.4", "cuda", "vulkan", "cpu", "rocm-10.1.0")],
                         ["CUDA 12", "CUDA 13.4", "CUDA", "Vulkan", "CPU", "ROCm 10.1.0"])

    def test_order(self):
        kinds = ["cpu", "vulkan", "sycl", "rocm", "cuda12"]
        self.assertEqual(sorted(kinds, key=engines.kind_rank), ["cuda12", "rocm", "vulkan", "sycl", "cpu"])


class FindProgram(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)

    def make(self, folder, exe="sd-server.exe"):
        (self.dir / folder).mkdir()
        (self.dir / folder / exe).write_bytes(b"")

    def test_best_kind_then_newest_and_no_unfinished(self):
        folder_re = re.compile(r"sd-b(\d+)-(.+)$")
        for folder in ("sd-b1060-vulkan", "sd-b1066-vulkan", "sd-b1050-cuda12", "sd-b1070-cuda12.part"):
            self.make(folder)
        found = engines.find_program(self.dir, folder_re, "sd-server.exe")
        self.assertEqual(found, self.dir / "sd-b1050-cuda12" / "sd-server.exe")  # CUDA vor Vulkan, .part zählt nicht
        shutil.rmtree(self.dir / "sd-b1050-cuda12")
        self.assertEqual(engines.find_program(self.dir, folder_re, "sd-server.exe").parent.name, "sd-b1066-vulkan")

    def test_version_order_and_system_fallback(self):
        folder_re = re.compile(r"trellis-([\d.]+)-(cuda12|cuda|vulkan)$")
        for folder in ("trellis-0.8.1-vulkan", "trellis-0.10.0-vulkan", "trellis-0.9.2-vulkan"):
            self.make(folder, "trellis-cli")
        found = engines.find_program(self.dir, folder_re, "trellis-cli",
                                     order=lambda m: tuple(-int(x) for x in m.group(1).split(".")))
        self.assertEqual(found.parent.name, "trellis-0.10.0-vulkan")  # 0.10 ist neuer als 0.9 (nicht nach Text)
        with mock.patch.object(engines.plattform, "WINDOWS", False), \
                mock.patch.object(engines.plattform, "which", return_value="/usr/bin/trellis-cli"):
            self.assertEqual(engines.find_program(self.dir / "fehlt", folder_re, "trellis-cli"),
                             Path("/usr/bin/trellis-cli"))

    def test_describe(self):
        folder_re, exe = re.compile(r"sd-b(\d+)-(.+)$"), Path("server/sd-b1060-cuda12/sd-server.exe")
        self.assertEqual(engines.describe(exe, folder_re, "stable-diffusion.cpp", "fehlt"),
                         "stable-diffusion.cpp b1060 (CUDA 12)")
        self.assertEqual(engines.describe(None, folder_re, "x", "fehlt"), "fehlt")
        self.assertTrue(engines.describe(Path("bin/sd-server"), folder_re, "x", "fehlt").startswith("sd-server ("))


class Release(unittest.TestCase):
    def find(self, releases, installed=False):
        with mock.patch.object(downloads, "get_json", **releases):
            return engines.find_release("https://example.org", "Probe", lambda r: r.get("treffer"), installed)

    def test_first_fitting_release_no_draft(self):
        found = {"return_value": [{"draft": True, "treffer": 1}, {"tag_name": "ohne"}, {"treffer": 2}, {"treffer": 3}]}
        self.assertEqual(self.find(found), 2)

    def test_none_or_offline(self):
        for releases in ({"return_value": []}, {"side_effect": OSError("offline")}):
            self.assertRaises((RuntimeError, OSError), self.find, releases)
            self.assertIsNone(self.find(releases, installed=True))

    def test_only_missing_weights_in_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            there, a, b = (Path(tmp) / n for n in ("da.gguf", "a.gguf", "b.gguf"))
            there.write_bytes(b"x")
            with mock.patch.object(downloads, "head_size", side_effect=lambda url: len(url)):
                self.assertEqual(engines.weights([(there, "u"), (a, "uu", "ab" * 32), (b, "uuu")]),
                                 [("a.gguf", "uu", 2, a, "ab" * 32), ("b.gguf", "uuu", 3, b)])
                self.assertEqual(engines.weights([(there, "u")]), [])


class Run(unittest.TestCase):
    def run_code(self, code: str, stop=None) -> tuple[int, list]:
        lines = []
        exe = Path(sys.executable)
        code = engines.run([str(exe), "-c", code], exe, stop or threading.Event(),
                           lambda proc: lines.extend(proc.stdout.read().decode().split()))
        return code, lines

    def test_code_and_output(self):
        self.assertEqual(self.run_code("import sys; print('a b'); print('c', file=sys.stderr); sys.exit(3)")[0], 3)
        self.assertEqual(sorted(self.run_code("import sys; print('a b'); print('c', file=sys.stderr)")[1]), ["a", "b", "c"])

    def test_stop_ends_the_program(self):
        stop, started = threading.Event(), time.monotonic()
        threading.Timer(0.5, stop.set).start()
        with self.assertRaises(engines.Cancelled):
            self.run_code("import time; time.sleep(30)", stop)
        self.assertLess(time.monotonic() - started, 10)

    def test_reason(self):
        self.assertEqual(engines.reason(["lade", "error: kein Platz", "beendet"]), "error: kein Platz")
        self.assertEqual(engines.reason(["lade", "beendet"]), "beendet")
        self.assertTrue(engines.reason([]))


class Question(unittest.TestCase):
    PLAN = {"tag": "b7", "kind": "CUDA 12", "gpu": "Probe-Karte", "size": 3 * 2 ** 30,
            "program": [("p.zip", "u", 2 ** 30, None)], "weights": [("m.gguf", "u", 2 ** 31, Path("m.gguf"))]}

    def test_lists_what_is_missing(self):
        lines = downloads.plan_lines(self.PLAN, "Engine")
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[0].startswith("Engine b7 (CUDA 12): 1") and "m.gguf" in lines[1], lines)
        text = downloads.question(self.PLAN, lines, note="Lizenz: frei", name="Probe")
        for part in ("Probe-Karte", *lines, "Lizenz: frei"):
            self.assertIn(part, text)

    def test_many_weights_in_one_line_and_nothing_missing(self):
        many = {**self.PLAN, "program": [], "weights": [(f"{i}.gguf", "u", 5, Path("x")) for i in range(6)]}
        self.assertEqual(len(downloads.plan_lines(many, "Engine")), 1)
        self.assertEqual(downloads.plan_lines({**self.PLAN, "program": [], "weights": []}, "Engine"), [])

    def test_asset_file(self):
        asset = {"name": "a.zip", "browser_download_url": "u", "size": 5, "digest": "sha256:" + "AB" * 32}
        self.assertEqual(downloads.asset_file(asset), ("a.zip", "u", 5, "ab" * 32))
        self.assertEqual(downloads.asset_file({**asset, "digest": None})[3], None)


if __name__ == "__main__":
    unittest.main()
