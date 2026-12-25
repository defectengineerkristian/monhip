"""Tests für app/prozesse.py mit kleinen Python-Programmen statt PowerShell:
python -m unittest discover -s progress/tests -p test_prozesse.py"""
import io
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "app"))
import backend as pz_backend  # noqa: E402
import plattform  # noqa: E402
import prozesse as pz  # noqa: E402
from fehler import ToolError  # noqa: E402
cwd = tempfile.gettempdir()


def py(code):
    return [sys.executable, "-c", code]


class Prozesse(unittest.TestCase):
    def setUp(self):
        self.addCleanup(pz.stop_all)  # nichts läuft nach einem Test weiter
        for name in ("READ_CHARS", "MAX_RUNNING"):  # einzelne Tests verkleinern die Grenzen
            self.addCleanup(setattr, pz, name, getattr(pz, name))

    def test_short_process_output_and_exit_code(self):
        p = pz.start(py("print('hallo'); import sys; sys.exit(3)"), cwd, "kurz")
        p.wait_end(10)
        assert not p.running() and "Exit-Code 3" in p.status(), p.status()
        assert p.read_new() == "hallo"
        assert p.read_new() == "", "schon Gelesenes kommt nicht noch einmal"

    def test_pipe_closes_when_the_process_ends(self):
        """Beendete Prozesse bleiben bis zum Ende der Sitzung in der Liste (Fenster „Hintergrund-Prozesse“) – ihre
        Pipe nicht; die Ausgabe bleibt zum Ansehen."""
        p = pz.start(py("print('fertig')"), cwd, "kurz")
        p.wait_end(10)
        assert p.proc.stdout.closed
        assert p.tail() == "fertig", p.tail()

    def test_server_log_pipe_closes_at_the_end(self):
        """llama-server und sd-server: nach dem Ende des Programms wird auch die Pipe des Server-Logs geschlossen."""
        lines, out = [], io.BytesIO(b"Modell geladen\n")
        pz_backend.ManagedServer(lines.append)._pump_log(SimpleNamespace(stdout=out))
        assert lines == ["Modell geladen\n"] and out.closed

    @unittest.skipUnless(plattform.WINDOWS, "nur Windows zählt Gelesenes zum belegten Arbeitsspeicher")
    def test_release_memory(self):
        """Der Speicher des Programms wird frei, seine Daten bleiben."""
        import ctypes
        import subprocess

        class Counters(ctypes.Structure):
            _fields_ = [("size", ctypes.c_ulong), ("faults", ctypes.c_ulong)] + [
                (name, ctypes.c_size_t) for name in ("peak", "used", "a", "b", "c", "d", "paged", "paged_peak")]

        def used():
            info = Counters(size=ctypes.sizeof(Counters))
            ctypes.windll.psapi.GetProcessMemoryInfo(ctypes.c_void_p(int(proc._handle)), ctypes.byref(info), info.size)
            return info.used >> 20

        code = "data = b'x' * (80 << 20); print('da', flush=True); input(); print(data.count(b'x') >> 20)"
        proc = plattform.popen(py(code), stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.addCleanup(proc.kill)
        self.assertEqual(proc.stdout.readline().strip(), "da")
        before = used()
        plattform.release_memory(proc)
        self.assertGreater(before, 80)
        self.assertLess(used(), 40)
        self.assertEqual(proc.communicate("\n", timeout=20)[0].strip(), "80")
        plattform.release_memory(proc)  # schon beendet: kein Fehler

    def test_long_process_keeps_running_and_stops(self):
        """Wie ein Webserver: läuft weiter, neue Ausgabe nach und nach, Stoppen; Nummern auch als „#2“ oder „[2]“."""
        code = ("import time\nprint('Server auf http://localhost:8000', flush=True)\nfor i in range(100):\n"
                " time.sleep(0.2); print('anfrage', i, flush=True)")
        s = pz.start(py(code), cwd, "Webserver")
        s.wait_end(1)
        assert s.running() and "läuft seit" in s.status()
        first = s.read_new()
        assert first.startswith("Server auf http://localhost:8000"), first
        t = time.time()
        more = s.read_new(wait=5)
        assert "anfrage" in more and time.time() - t < 4, "wartet nur, bis Neues da ist"
        assert f"[{s.nr}] Webserver" in pz.listing() and "Laufende" in pz.prompt_block()
        assert pz.get(f"#{s.nr}") is s and pz.get(f"[{s.nr}]") is s and pz.get(s.nr) is s
        s.stop()
        assert not s.running()
        assert f"[{s.nr}]" not in pz.prompt_block()

    def test_much_output_only_the_newest(self):
        pz.READ_CHARS = 100
        b = pz.start(py("print('x' * 5000)"), cwd, "viel")
        b.wait_end(10)
        out = b.read_new()
        assert out.startswith("…(ältere Ausgabe ausgelassen)") and len(out) < 200, out[:80]

    def test_at_most_max_running(self):
        pz.MAX_RUNNING = 1
        w = pz.start(py("import time; time.sleep(30)"), cwd, "wartet")
        with self.assertRaises(ToolError) as cm:
            pz.start(py("pass"), cwd, "zu viel")
        assert "prozess_stoppen" in str(cm.exception)
        w.stop()

    def test_unknown_number_lists_processes(self):
        with self.assertRaises(ToolError) as cm:
            pz.get(99)
        assert "Hintergrund-Prozesse" in str(cm.exception)

    def test_window_lists_processes_and_shows_output_without_consuming_it(self):
        """Fenster „Hintergrund-Prozesse“: laufende zählen, beendete stehen weiter in der Liste; das Ansehen der
        Ausgabe (tail) ändert nicht, was das Modell als neu liest."""
        a = pz.start(py("print('eins', flush=True); import time; time.sleep(30)"), cwd, "läuft")
        b = pz.start(py("print('zwei')"), cwd, "kurz")
        b.wait_end(10)
        for _ in range(100):  # bis die erste Zeile da ist
            if a.tail():
                break
            time.sleep(0.05)
        assert a.tail() == "eins"
        assert a in pz.running() and b not in pz.running() and {a, b} <= set(pz.items())
        assert b.tail() == "zwei"
        assert b.read_new() == "zwei", "tail hat nichts als gelesen markiert"
        a.stop()
        assert a not in pz.running()

    def test_stop_all_when_the_app_closes(self):
        x = pz.start(py("import time; time.sleep(30)"), cwd, "läuft noch")
        pz.stop_all()
        assert not x.running()


if __name__ == "__main__":
    unittest.main()
