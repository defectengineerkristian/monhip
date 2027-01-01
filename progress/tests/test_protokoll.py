"""Fehlerprotokoll (app/protokoll.py) und Schutz vor einem zweiten Monhip (app/zweitstart.py), in eigenen Prozessen:
python -m unittest discover -s progress/tests -p test_protokoll.py"""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

APP = Path(__file__).resolve().parents[2] / "app"
sys.path.insert(0, str(APP))

import zweitstart  # noqa: E402

START = f"import sys, threading, time; sys.path.insert(0, {str(APP)!r})\n"


class Separate(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="monhip-mint-", ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.data = Path(folder.name)

    def start(self, code: str, data: Path | None = None) -> subprocess.Popen:
        env = {**os.environ, "MONHIP_DATA": str(data or self.data), "PYTHONUTF8": "1"}
        proc = subprocess.Popen([sys.executable, "-B", "-c", START + code], env=env, text=True, encoding="utf-8",
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        for pipe in (proc.stdin, proc.stdout, proc.stderr):
            self.addCleanup(pipe.close)
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        return proc


class ErrorLog(Separate):
    def run_code(self, code: str) -> tuple[str, str]:
        """→ (Ausgabe, Protokoll)"""
        proc = self.start("import protokoll\nprotokoll.message = lambda text: print('Meldung:', text)\n"
                          "protokoll.notify = lambda: print('neu')\nprotokoll.install()\n" + code)
        out = proc.communicate(timeout=60)[0]
        log = self.data / "fehler.log"
        self.assertFalse((self.data / "absturz.tmp").exists() and proc.returncode in (0, 1))
        return out, log.read_text(encoding="utf-8") if log.exists() else ""

    def test_threads_and_windows(self):
        home = Path.home()
        out, log = self.run_code(f"""
import tkinter
threading.Thread(target=lambda: {{}}["fehlt"]).start()
root = tkinter.Tk()
root.withdraw()
root.report_callback_exception = protokoll.from_tk
root.after(1, lambda: open({str(home / 'gibt-es-nicht')!r}))
root.after(50, root.quit)
root.mainloop()
""")
        self.assertEqual(out.split(), ["neu", "neu"])
        for part in ("KeyError: 'fehlt'", "FileNotFoundError", "gibt-es-nicht", "== ", "Monhip 0.", "Python 3."):
            self.assertIn(part, log)
        self.assertNotIn(str(home), log)  # wer das Protokoll weitergibt, nennt nicht seinen Namen

    def test_repeated_error_appears_once(self):
        out, log = self.run_code("""
for _ in range(250):
    try:
        1 / 0
    except ZeroDivisionError as error:
        protokoll.record(error)
""")
        self.assertEqual(out.split(), ["neu"])
        self.assertEqual((log.count("Traceback"), log.count("Zum 10. Mal: Zero"), log.count(". Mal:")), (1, 1, 2))

    def test_only_mistakes_of_the_program(self):
        _out, log = self.run_code("""
for error in (FileNotFoundError("weg"), ValueError("falsche Adresse"), AttributeError("nanu")):
    protokoll.mistake(error)
""")
        self.assertIn("nanu", log)
        self.assertNotIn("weg", log)
        self.assertNotIn("falsche Adresse", log)

    def test_failed_start_is_reported(self):
        out, log = self.run_code("raise RuntimeError('so geht das nicht')")
        self.assertIn("so geht das nicht", log)
        self.assertIn("RuntimeError: so geht das nicht", out)
        self.assertIn(str((self.data / "fehler.log").resolve()), out)

    def test_crash_is_noted_next_time(self):
        _out, log = self.run_code("import faulthandler; faulthandler._sigsegv()")
        self.assertEqual(log, "")
        _out, log = self.run_code("")
        self.assertIn("endete Monhip mit einem Absturz", log)
        self.assertIn("<module>", log)
        self.assertEqual(self.run_code("")[1], log)  # nur einmal

    def test_log_stays_small(self):
        (self.data / "fehler.log").write_text("alt " * 100_000 + "neu", encoding="utf-8")
        log = self.run_code("")[1]
        self.assertLessEqual(len(log), 100_001)
        self.assertTrue(log.endswith("neu"))


class SecondStart(Separate):
    FIRST = """
import zweitstart
print(zweitstart.first(), flush=True)
zweitstart.listen(lambda done: (print("zeigen", flush=True), {answer}))
sys.stdin.readline()
"""
    SECOND = """
import zweitstart, protokoll
protokoll.message = lambda text, ask: print("Frage") or True
zweitstart.WAIT = {wait}
print(zweitstart.first(), flush=True)
"""

    def first(self, answer="done()") -> subprocess.Popen:
        proc = self.start(self.FIRST.format(answer=answer))
        self.assertEqual(proc.stdout.readline().strip(), "True")
        return proc

    def second(self, wait=30, data=None) -> list[str]:
        return self.start(self.SECOND.format(wait=wait), data).communicate(timeout=60)[0].split()

    def test_open_window_comes_to_the_front(self):
        first = self.first()
        for _ in range(2):
            self.assertEqual(self.second(), ["False"])
            self.assertEqual(first.stdout.readline().strip(), "zeigen")
        with tempfile.TemporaryDirectory(prefix="monhip-mint-", ignore_cleanup_errors=True) as other:
            self.assertEqual(self.second(data=Path(other)), ["True"])  # eigener Datenordner

    def test_waits_while_the_first_closes(self):
        first = self.first("None")
        later = self.start(self.SECOND.format(wait=30))
        self.assertEqual(first.stdout.readline().strip(), "zeigen")
        first.kill()
        self.assertEqual(later.communicate(timeout=60)[0].split(), ["True"])

    def test_asks_when_the_first_hangs(self):
        self.first("None")
        self.assertEqual(self.second(wait=0.5), ["Frage", "True"])

    def test_starts_where_it_cannot_tell(self):
        with mock.patch.object(zweitstart, "Listener", side_effect=PermissionError), \
                mock.patch.object(zweitstart, "Client", side_effect=FileNotFoundError), \
                mock.patch.object(zweitstart.time, "sleep"):
            self.assertTrue(zweitstart.first())


if __name__ == "__main__":
    unittest.main()
