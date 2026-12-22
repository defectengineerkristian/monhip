"""Programmier- und System-Werkzeuge: edit_file mit mehreren Stellen, Python-Umgebung je Projekt, tests_ausfuehren,
webserver_pruefen, system_ansehen und systemprotokoll."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "app"))

import agent  # noqa: E402
import lokalweb  # noqa: E402
import plattform  # noqa: E402
import prozesse  # noqa: E402
import systemblick  # noqa: E402
import testlauf  # noqa: E402
import umgebung  # noqa: E402
import werkzeugtexte  # noqa: E402
from fehler import ToolError  # noqa: E402


class Folder(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.asked = []

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, rel: str, text: str) -> Path:
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return p

    def agent(self, answer="yes", **kw):
        kw.setdefault("files", True)
        kw.setdefault("commands", True)

        def confirm(title, text):
            self.asked.append((title, text))
            return answer
        return agent.Agent(confirm, workspace=str(self.root), **kw)


class MultiEdit(Folder):
    def test_several_places_in_one_step(self):
        p = self.write("calc.py", "def add(a, b):\n    return a - b\n\n\ndef mul(a, b):\n    return a + b\n")
        out = self.agent().execute("edit_file", json.dumps({"path": "calc.py", "edits": [
            {"old_text": "return a - b", "new_text": "return a + b"},
            {"old_text": "    return a + b\n\n\ndef mul", "new_text": "    return a + b\n\n\ndef multipliziere"},
            {"old_text": "def multipliziere(a, b):\n    return a + b", "new_text": "def multipliziere(a, b):\n    return a * b"}]}))
        self.assertIn("geändert (3 Stellen)", out)
        self.assertEqual(p.read_text(encoding="utf-8"),
                         "def add(a, b):\n    return a + b\n\n\ndef multipliziere(a, b):\n    return a * b\n")
        self.assertEqual(len(self.asked), 1)  # eine Rückfrage für alle Stellen
        self.assertIn("Stelle 3", self.asked[0][1])

    def test_nothing_changes_when_one_place_is_missing(self):
        p = self.write("a.txt", "eins\nzwei\n")
        out = self.agent().execute("edit_file", json.dumps({"path": "a.txt", "edits": [
            {"old_text": "eins", "new_text": "1"}, {"old_text": "drei", "new_text": "3"}]}))
        self.assertIn("Änderung 2 von 2", out)
        self.assertIn("Es wurde nichts geändert", out)
        self.assertEqual(p.read_text(encoding="utf-8"), "eins\nzwei\n")
        self.assertEqual(self.asked, [])

    def test_single_form_and_wrong_input(self):
        p = self.write("a.txt", "eins\n")
        a = self.agent()
        self.assertIn("geändert.", a.execute("edit_file", '{"path": "a.txt", "old_text": "eins", "new_text": "1"}'))
        self.assertEqual(p.read_text(encoding="utf-8"), "1\n")
        self.assertIn("edits für mehrere", a.execute("edit_file", '{"path": "a.txt"}'))
        self.assertIn("gehören zusammen", a.execute("edit_file", '{"path": "a.txt", "old_text": "1"}'))
        self.assertIn("Liste", a.execute("edit_file", '{"path": "a.txt", "edits": "kaputt"}'))
        self.assertIn("braucht old_text", a.execute("edit_file", '{"path": "a.txt", "edits": [{"old_text": "1"}]}'))


class Environment(Folder):
    def fake_venv(self, folder: Path) -> Path:
        venv = folder / ".venv"
        exe = umgebung.python(venv)
        exe.parent.mkdir(parents=True)
        exe.write_text("")
        (venv / "pyvenv.cfg").write_text("home = x\n")
        return venv

    def test_find_and_env(self):
        venv = self.fake_venv(self.root / "projekt")
        (self.root / "projekt" / "src").mkdir()
        self.assertEqual(umgebung.find(self.root / "projekt" / "src", [self.root]), venv)
        self.assertIsNone(umgebung.find(self.root, [self.root]))
        outer = self.fake_venv(self.root)
        self.assertEqual(umgebung.find(self.root / "projekt" / "src", [self.root]), venv)  # die nächste
        inner = self.root / "freigabe"
        inner.mkdir()
        self.assertIsNone(umgebung.find(inner, [inner]))  # nicht über die Freigabe hinaus
        self.assertEqual(umgebung.find(inner, [self.root]), outer)
        env = umgebung.env(venv, {"PATH": "alt", "PYTHONHOME": "x"})
        self.assertTrue(env["PATH"].startswith(str(umgebung.python(venv).parent) + os.pathsep))
        self.assertEqual(env["VIRTUAL_ENV"], str(venv))
        self.assertNotIn("PYTHONHOME", env)

    def test_package_names(self):
        self.write("requirements.txt", "flask\n")
        self.assertEqual(umgebung.pip_args(self.root, ["flask", "requests==2.32", "uvicorn[standard]>=0.30"]),
                         ["flask", "requests==2.32", "uvicorn[standard]>=0.30"])
        self.assertEqual(umgebung.pip_args(self.root, ["requirements.txt"]),
                         ["-r", str(self.root / "requirements.txt")])
        for bad in (["--index-url http://x"], ["-e ."], ["../../etc/passwd.txt"], ["fehlt.txt"], ["&x"]):
            with self.assertRaises(ToolError):
                umgebung.pip_args(self.root, bad)

    def test_setup_with_fake_runs(self):
        calls = []

        def run(argv, cwd, timeout, env):
            calls.append(argv)
            if "venv" in argv:
                self.fake_venv(self.root)
            return subprocess.CompletedProcess(argv, 0, b"Successfully installed flask-3.0\n", b"")

        out = umgebung.setup(self.root, ["flask"], run)
        self.assertIn("Umgebung angelegt", out)
        self.assertIn("Successfully installed flask-3.0", out)
        self.assertEqual(calls[1][1:5], ["-m", "pip", "install", "--disable-pip-version-check"])
        self.assertIn("Umgebung vorhanden", umgebung.setup(self.root, [], run))

    def test_missing_venv_package_is_explained(self):
        def run(argv, cwd, timeout, env):
            return subprocess.CompletedProcess(argv, 1, b"", b"The virtual environment was not created successfully "
                                                             b"because ensurepip is not available.")
        with self.assertRaisesRegex(ToolError, "python3-venv"):
            umgebung.setup(self.root, [], run)

    def test_real_environment_is_used_by_commands(self):
        a = self.agent()
        out = a.execute("python_umgebung", "{}")
        self.assertIn("Umgebung angelegt", out)
        self.assertIn("Python-Umgebung einrichten?", self.asked[0][0])
        venv = self.root / ".venv"
        out = a.execute("run_python", json.dumps({"code": "import sys; print(sys.prefix)"}))
        self.assertIn(str(venv), out)
        out = a.execute("run_command", json.dumps({"command": 'python -c "import sys; print(sys.prefix)"'}))
        self.assertIn(str(venv), out)
        self.assertIn("lief in der Python-Umgebung", out)

    def test_background_process_gets_the_environment(self):
        p = prozesse.start([sys.executable, "-c", "import os; print(os.environ.get('VIRTUAL_ENV'))"], self.root,
                           "env", env=dict(os.environ, VIRTUAL_ENV="test-venv"))
        p.wait_end(10)
        self.assertIn("test-venv", p.read_new())


PYTEST_OUT = """\
..F                                                                      [100%]
=================================== FAILURES ===================================
__________________________________ test_add ___________________________________
tests/test_calc.py:5: in test_add
    assert add(1, 2) == 3
E   assert -1 == 3
E    +  where -1 = add(1, 2)
=========================== short test summary info ============================
FAILED tests/test_calc.py::test_add - assert -1 == 3
1 failed, 2 passed in 0.05s
"""
GO_OUT = """\
--- FAIL: TestAdd (0.00s)
    calc_test.go:9: add(1, 2) = -1, want 3
FAIL
FAIL\tbeispiel\t0.002s
"""
JEST_OUT = """\
FAIL src/calc.test.js
  ● add › adds two numbers

    expect(received).toBe(expected) // Object.is equality

    Expected: 3
    Received: -1

      at Object.<anonymous> (src/calc.test.js:4:21)

Tests:       1 failed, 1 passed, 2 total
"""


class TestRuns(Folder):
    def test_detect(self):
        py = "python"
        self.assertIsNone(testlauf.detect(self.root, py))
        self.write("package.json", '{"scripts": {"test": "echo \\"Error: no test specified\\" && exit 1"}}')
        self.assertIsNone(testlauf.detect(self.root, py))
        self.write("package.json", '{"scripts": {"test": "jest"}}')
        self.assertEqual(testlauf.detect(self.root, py), ("npm", "npm test"))
        self.assertIn("-t", testlauf.detect(self.root, py, name_filter="adds")[1])
        for name, kind in (("Cargo.toml", "cargo"), ("go.mod", "go"), ("App.csproj", ".NET"), ("pom.xml", "Maven"),
                           ("build.gradle", "Gradle")):
            other = Folder("setUp")
            other.setUp()
            try:
                other.write(name, "")
                self.assertEqual(testlauf.detect(other.root, py)[0], kind, name)
            finally:
                other.tearDown()

    def test_detect_python(self):
        self.write("tests/test_a.py", "")
        kind, command = testlauf.detect(self.root, "python")
        self.assertEqual(kind, "unittest")
        self.assertIn("unittest discover -s", command)
        self.assertIn("tests", command)
        venv = self.root / ".venv"
        (venv / ("Lib/site-packages/pytest" if plattform.WINDOWS else "lib/python3.13/site-packages/pytest")).mkdir(
            parents=True)
        kind, command = testlauf.detect(self.root, "python", str(umgebung.python(venv)), "add")
        self.assertEqual(kind, "pytest")
        self.assertIn(str(umgebung.python(venv)), command)
        self.assertIn("-k", command)

    def test_pytest_summary_with_code(self):
        self.write("tests/test_calc.py", "from calc import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n")
        out = testlauf.summarize("pytest", "pytest", 1, PYTEST_OUT, 1.2, self.root, [self.root])
        self.assertIn("fehlgeschlagen, Exit-Code 1", out)
        self.assertIn("1 failed, 2 passed in 0.05s", out)
        self.assertIn("test_add\n  tests/test_calc.py:5: in test_add", out)
        self.assertIn("E   assert -1 == 3", out)
        self.assertIn(">    5 |     assert add(1, 2) == 3", out)
        self.assertNotIn("short test summary", out)

    def test_go_and_jest(self):
        self.write("calc_test.go", "\n" * 8 + "\tt.Errorf(\"add\")\n")
        out = testlauf.summarize("go", "go test ./...", 1, GO_OUT, 0.5, self.root, [self.root])
        self.assertIn("--- FAIL: TestAdd", out)
        self.assertIn("calc_test.go:9: add(1, 2) = -1, want 3", out)
        self.assertIn(">    9 |", out)
        out = testlauf.summarize("npm", "npm test", 1, JEST_OUT, 2.0, self.root, [self.root])
        self.assertIn("● add › adds two numbers", out)
        self.assertIn("Expected: 3", out)
        self.assertIn("Tests:       1 failed, 1 passed, 2 total", out)

    def test_passing_and_unknown_output(self):
        out = testlauf.summarize("unittest", "x", 0, "....\nRan 4 tests in 0.01s\n\nOK\n", 0.1, self.root)
        self.assertIn("bestanden", out)
        self.assertIn("Ran 4 tests", out)
        self.assertNotIn("Fehlgeschlagen", out)
        out = testlauf.summarize("eigener Befehl", "x", 2, "irgendwas\nging schief\n", 0.1, self.root)
        self.assertIn("Ausgabe (Ende):\nirgendwas\nging schief", out)

    def test_library_code_is_not_shown(self):
        lib = self.write(".venv/Lib/site-packages/paket/x.py", "a\nb\nc\n")
        own = self.write("x.py", "a\nb\nc\n")
        text = f'File "{lib}", line 2\nFile "{own}", line 2\n'
        places = testlauf.code_places(text, self.root, [self.root])
        self.assertEqual(len(places), 1)
        self.assertTrue(places[0].startswith("x.py:2"))
        outside = Path(tempfile.gettempdir()).resolve() / "fremd_monhip_test.py"
        self.assertEqual(testlauf.code_places(f'File "{outside}", line 1', self.root, [self.root]), [])

    def test_tool_runs_unittest(self):
        self.write("calc.py", "def add(a, b):\n    return a - b\n")
        self.write("tests/test_calc.py", "import sys, unittest\nsys.path.insert(0, '.')\nfrom calc import add\n\n\n"
                                         "class T(unittest.TestCase):\n    def test_add(self):\n"
                                         "        self.assertEqual(add(1, 2), 3)\n\n    def test_ok(self):\n"
                                         "        self.assertTrue(True)\n")
        out = self.agent().execute("tests_ausfuehren", "{}")
        self.assertIn("Tests (unittest) – fehlgeschlagen", out)
        self.assertIn("FAILED (failures=1)", out)
        self.assertIn("AssertionError: -1 != 3", out)
        self.assertIn(">    8 |         self.assertEqual(add(1, 2), 3)", out)
        self.assertEqual(self.asked[0][0], "Tests ausführen?")

    def test_nothing_detected(self):
        self.write("notiz.txt", "")
        self.assertIn("kein Testsystem", self.agent().execute("tests_ausfuehren", "{}"))
        self.assertEqual(self.asked, [])


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json"):
        data = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/api":
            self._send(200, json.dumps({"ok": True, "host": self.headers.get("Host")}))
        elif self.path == "/":
            self._send(200, "<html><head><title>Mein Spiel</title></head><body><h1>Hallo</h1></body></html>",
                       "text/html; charset=utf-8")
        else:
            self._send(500, "Traceback: kaputt", "text/plain")

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        self._send(201, json.dumps({"bekommen": json.loads(self.rfile.read(n)),
                                    "typ": self.headers.get("Content-Type")}))


class LocalWeb(Folder):
    def setUp(self):
        super().setUp()
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f"http://localhost:{self.srv.server_address[1]}"

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        super().tearDown()

    def test_check_url(self):
        self.assertEqual(lokalweb.check_url("localhost:5173")[1], 5173)
        self.assertEqual(lokalweb.check_url("http://127.0.0.1/x")[1], 80)
        self.assertEqual(lokalweb.check_url("http://0.0.0.0:8000")[0], "http://127.0.0.1:8000")
        for bad in ("https://example.com", "http://192.168.1.1", "ftp://localhost", "http://localhost.evil.com",
                    "http://localhost:47822"):
            with self.assertRaises(ToolError, msg=bad):
                lokalweb.check_url(bad)

    def test_get_post_and_errors(self):
        a = self.agent(files=False)
        out = a.execute("webserver_pruefen", json.dumps({"url": self.base + "/"}))
        self.assertIn("→ 200 OK", out)
        self.assertIn("Titel: Mein Spiel", out)
        self.assertIn("Hallo", out)
        out = a.execute("webserver_pruefen", json.dumps({"url": self.base + "/api"}))
        self.assertIn('"ok": true', out)
        self.assertIn(f'"host": "localhost:{self.srv.server_address[1]}"', out)  # Host-Kopfzeile bleibt „localhost“
        out = a.execute("webserver_pruefen", json.dumps({"url": self.base + "/neu", "methode": "POST",
                                                         "daten": '{"name": "Kristall"}'}))
        self.assertIn("→ 201", out)
        self.assertIn('"name": "Kristall"', out)
        self.assertIn("application/json", out)
        out = a.execute("webserver_pruefen", json.dumps({"url": self.base + "/kaputt"}))
        self.assertIn("→ 500", out)
        self.assertIn("Traceback: kaputt", out)
        self.assertEqual(len(self.asked), 1)  # einmal je Port

    def test_refused_and_declined(self):
        out = self.agent(files=False).execute("webserver_pruefen", '{"url": "http://127.0.0.1:1"}')
        self.assertIn("läuft der Server?", out)
        out = self.agent("no", files=False).execute("webserver_pruefen", json.dumps({"url": self.base}))
        self.assertEqual(out, "Vom Nutzer abgelehnt.")


EVENTS = [
    {"t": "2026-12-19T10:00:00", "q": "Microsoft-Windows-Kernel-Power", "i": 41, "m": "Das System wurde neu gestartet"},
    {"t": "2026-12-19T09:00:00", "q": "Application Error", "i": 1000,
     "m": "Name der fehlerhaften Anwendung: spiel.exe, Version: 1.0"},
    {"t": "2026-12-19T08:00:00", "q": "Service Control Manager", "i": 7023, "m": "Dienst X beendet"},
    {"t": "2026-12-18T08:00:00", "q": "Service Control Manager", "i": 7023, "m": "Dienst X beendet"},
    {"t": "2026-12-18T07:00:00", "q": "Microsoft-Windows-WHEA-Logger", "i": 17, "m": "PCIe-Fehler"},
    {"t": "2026-12-18T06:00:00", "q": "disk", "i": 7, "m": "Fehlerhafter Block"},
]


class System(Folder):
    def test_events_grouped(self):
        crashes, grouped = systemblick.group_events(EVENTS)
        self.assertEqual(crashes, [
            "2026-12-19 10:00 Neustart ohne sauberes Herunterfahren (Absturz, Stromausfall oder Ausschalten)",
            "2026-12-19 09:00 Programm abgestürzt: spiel.exe",
            "2026-12-18 07:00 Hardwarefehler gemeldet (WHEA)"])
        self.assertEqual(grouped[0], "2× Service Control Manager (7023), zuletzt 2026-12-19 08:00: Dienst X beendet")
        self.assertEqual(len(grouped), 2)

    def test_desktop_entries(self):
        self.write("apps/spiel.desktop", "[Desktop Entry]\nName=Mein Spiel\nExec=spiel\n[Desktop Action x]\nName=Neu\n")
        self.write("apps/versteckt.desktop", "[Desktop Entry]\nName=Hilfsprogramm\nNoDisplay=true\n")
        self.assertEqual(list(systemblick._desktop_entries([self.root / "apps"])), ["Mein Spiel"])

    def test_process_lines(self):
        with mock.patch.object(systemblick, "_usage", return_value=[("chrome", 12, 3.2, 2 * 1024 ** 3),
                                                                    ("python", 1, 25.0, 300 * 1024 ** 2)]):
            out = systemblick.processes()
        self.assertIn("- chrome (12×): 2,0 GB, CPU 3 %", out)
        self.assertIn("CPU gerade", out)
        self.assertLess(out.index("CPU gerade"), out.rindex("python"))

    def test_reports_on_this_computer(self):
        for art in ("ueberblick", "autostart", "unsinn"):
            out = systemblick.report(art)
            self.assertNotIn("ließ sich nicht ermitteln", out, art)
        self.assertIn("Programm", systemblick.report("programme", "zzz-gibt-es-nicht-zzz"))
        self.assertIn("Abstürze und unerwartete Neustarts", systemblick.log_report(24))

    def test_tool_groups(self):
        on = agent.Agent(lambda t, x: "yes", system_info=True)
        self.assertTrue({"system_ansehen", "systemprotokoll"} <= on._allowed)
        self.assertIn(werkzeugtexte.SYSTEM_PROMPT, on.system_prompt())
        self.assertFalse({"system_ansehen", "tests_ausfuehren"} & agent.Agent(
            lambda t, x: "yes", system_info=True, groups={"system": False})._allowed)
        dev = agent.Agent(lambda t, x: "yes", commands=True, workspace=str(self.root))
        self.assertTrue({"tests_ausfuehren", "python_umgebung", "webserver_pruefen"} <= dev._allowed)
        for prompt in (werkzeugtexte.TESTS_PROMPT, werkzeugtexte.VENV_PROMPT, werkzeugtexte.LOCALWEB_PROMPT):
            self.assertIn(prompt, dev.system_prompt())
        self.assertFalse({"tests_ausfuehren"} & agent.Agent(lambda t, x: "yes", commands=True, workspace=str(self.root),
                                                            groups={"dev": False})._allowed)
        self.assertFalse({"tests_ausfuehren"} & agent.Agent(lambda t, x: "yes", files=True,
                                                            workspace=str(self.root))._allowed)
        self.assertTrue({"dev", "system"} <= set(werkzeugtexte.TOOL_GROUPS))
        for name in ("tests_ausfuehren", "python_umgebung", "webserver_pruefen", "system_ansehen", "systemprotokoll"):
            self.assertIn(name, werkzeugtexte.LABELS)
        self.assertIn("system_ansehen", werkzeugtexte.PARALLEL_TOOLS)
        self.assertNotIn("webserver_pruefen", werkzeugtexte.CONFIRMS_ITSELF)  # „Strikt“ fragt trotzdem jedes Mal


if __name__ == "__main__":
    unittest.main()
