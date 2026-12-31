"""Bauen und prüfen (bauen_pruefen): Projektart, Compiler-Meldungen, die eigene Prüfung für Python – und die Werte der
Variablen, wenn ein Python-Programm abstürzt."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "app"))

import absturz  # noqa: E402
import agent  # noqa: E402
import bauen  # noqa: E402
import plattform  # noqa: E402


class Folder(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.asked = []
        patch = mock.patch.object(plattform, "DATA_DIR", self.root / "daten")
        patch.start()
        self.addCleanup(patch.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, rel: str, text: str = "") -> Path:
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return p

    def run_tool(self, name="bauen_pruefen", answer="yes", **args):
        a = agent.Agent(lambda *x: self.asked.append(x) or answer, files=True, commands=True, workspace=str(self.root))
        return a.execute(name, json.dumps(args))


class Detect(Folder):
    def kinds(self, files: dict) -> list:
        with tempfile.TemporaryDirectory(dir=self.root) as d, mock.patch.object(bauen, "has_module", lambda *a: False):
            for name, text in files.items():
                p = Path(d) / name
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(text, encoding="utf-8")
            return [(s.kind, s.command) for s in bauen.detect(Path(d), "python")]

    def test_projects(self):
        tsc = "npx --no-install tsc --noEmit --pretty false"
        for files, expected in (
                ({"Cargo.toml": ""}, ("Cargo", "cargo check --all-targets")),
                ({"x.csproj": ""}, (".NET", "dotnet build --nologo -v q")),
                ({"go.mod": ""}, ("Go", "go vet ./...")),
                ({"pom.xml": ""}, ("Maven", "mvn -B -q test-compile")),
                ({"build.gradle.kts": ""}, ("Gradle", "gradle testClasses -q --console=plain")),
                ({"platformio.ini": ""}, ("PlatformIO", "pio run -s")),
                ({"CMakeLists.txt": "", "build/CMakeCache.txt": ""}, ("CMake", "cmake --build build")),
                ({"Makefile": ""}, ("Make", "make")),
                ({"Package.swift": ""}, ("Swift", "swift build")),
                ({"a.py": ""}, ("Python", "")),
                ({"tsconfig.json": "{// Kommentar\n}"}, ("TypeScript", tsc)),
                ({"tsconfig.json": '{"references": [], /* x */}'}, ("TypeScript", "npx --no-install tsc -b --pretty false")),
                ({"package.json": '{"scripts": {"build": "x", "type-check": "y"}}'},
                 ("npm run type-check", "npm run --silent type-check")),
                ({"package.json": '{"scripts": {"build": "x"}}', "tsconfig.json": "{}"}, ("TypeScript", tsc)),
                ({"package.json": '{"scripts": {"build": "x"}}'}, ("npm run build", "npm run --silent build")),
                ({"package.json": '{"main": "a.js"}', "a.js": ""}, ("Node.js", "node --check"))):
            with self.subTest(files):
                found = self.kinds(files)
                self.assertEqual(len(found), 1)
                self.assertEqual(found[0][0], expected[0])
                self.assertTrue(found[0][1].startswith(expected[1]), found)
        self.assertEqual(self.kinds({"notizen.txt": ""}), [])
        self.assertEqual([k for k, _ in self.kinds({"Cargo.toml": "", "package.json": '{"scripts": {"build": "x"}}', "a.py": ""})],
                         ["Cargo", "npm run build", "Python"])

    def test_python_tools_first(self):
        self.write("a.py")
        with mock.patch.object(bauen, "has_module", lambda venv, name: name == "ruff"):
            step, = bauen.detect(self.root, "python")
        self.assertIn("-m ruff check", step.command)


class Messages(unittest.TestCase):
    def test_every_compiler(self):
        for line, expected in (
                ("src/a.ts(3,7): error TS2322: Type 'a' is wrong.", ("src/a.ts", 3, 7, "TS2322", "Type 'a' is wrong.")),
                (r"C:\p\P.cs(10,13): error CS0103: Name fehlt [C:\p\p.csproj]", (r"C:\p\P.cs", 10, 13, "CS0103", "Name fehlt")),
                (r"C:\p\m.cpp(5): fatal error C1083: x.h fehlt", (r"C:\p\m.cpp", 5, 0, "C1083", "x.h fehlt")),
                ("src/m.c:5:10: error: 'x' undeclared", ("src/m.c", 5, 10, "", "'x' undeclared")),
                ("C:/p/m.cpp:7:3: error: expected ';'", ("C:/p/m.cpp", 7, 3, "", "expected ';'")),
                ("src/Main.java:5: error: ';' expected", ("src/Main.java", 5, 0, "", "';' expected")),
                ("[ERROR] /a/App.java:[7,20] cannot find symbol", ("/a/App.java", 7, 20, "", "cannot find symbol")),
                ("e: file:///a/Main.kt:5:10 Unresolved reference: x", ("/a/Main.kt", 5, 10, "", "Unresolved reference: x")),
                ("e: file:///C:/a/Main.kt:5:10 Unresolved x", ("C:/a/Main.kt", 5, 10, "", "Unresolved x")),
                ("vet: ./main.go:5:2: undefined: x", ("./main.go", 5, 2, "", "undefined: x")),
                ("app/x.py:3: error: falscher Typ  [assignment]", ("app/x.py", 3, 0, "", "falscher Typ  [assignment]")),
                ('  /a/x.py:3:5 - error: "f" is not defined', ("/a/x.py", 3, 5, "", '"f" is not defined')),
                ("x.py:1:8: F821 Undefined name `a`", ("x.py", 1, 8, "F821", "Undefined name `a`"))):
            with self.subTest(line):
                errors, warned = bauen.parse(line)
                self.assertEqual([(p.file, p.line, p.column, p.code, p.text) for p in errors], [expected])
                self.assertEqual(warned, [])
        errors, warned = bauen.parse("a.c:3:9: warning: unused variable 'a'\n" * 2 + "[INFO] Building app 1.0\n12:30:01: fertig\n"
                                     "http://localhost:5173/ ready")
        self.assertEqual((errors, len(warned)), ([], 1))  # jede Stelle einmal

    def test_summary_with_places_and_unknown_formats(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve()
            (root / "a.c").write_text("int main() {\n    return x;\n}\n", encoding="utf-8")
            step = bauen.Step("Make", "make", "make")
            out = bauen.summarize(step, 2, "\x1b[31ma.c:2:12: error: 'x' undeclared\x1b[0m\r\nmake: *** [all] Error 1\n", 1, root, [root])
            self.assertIn("Make: 1 Fehler", out)
            self.assertIn("a.c:2:12 – 'x' undeclared", out)
            self.assertIn(">    2 |     return x;", out)
            self.assertNotIn("***", out)
            out = bauen.summarize(step, 2, "ld: symbol fehlt\n", 1, root, [root])
            self.assertIn("fehlgeschlagen", out)
            self.assertIn("ld: symbol fehlt", out)
            out = bauen.summarize(step, 0, "a.c:1:1: warning: naja\n", 1, root, [root])
            self.assertIn("keine Fehler, 1 Warnung (", out)
            self.assertIn("a.c:1:1 – naja", out)

    def test_cargo_keeps_the_compilers_own_text(self):
        text = ("warning: unused variable: `b`\n --> src/a.rs:2:9\n\nerror[E0425]: cannot find value `c` in this scope\n"
                " --> src/a.rs:3:9\n  |\n3 |     a + c\n  |         ^ not found\n\n"
                "error: could not compile `kiste` (bin) due to 1 previous error; 1 warning emitted\n")
        out = bauen.summarize(bauen.Step("Cargo", "cargo check"), 101, text * 2, 1, Path("."))
        self.assertIn("Cargo: 1 Fehler, 1 Warnung (", out)
        self.assertIn("3 |     a + c", out)
        self.assertNotIn("could not compile", out)
        self.assertNotIn("unused variable", out)
        out = bauen.summarize(bauen.Step("Cargo", "cargo check"), 0, text.split("error[")[0], 1, Path("."))
        self.assertIn("keine Fehler, 1 Warnung (", out)
        self.assertIn("unused variable: `b`", out)


class PythonCheck(Folder):
    def names(self, code: str) -> list:
        p = self.write("probe.py", code)
        problems, *_ = bauen.check_python(p.parent)
        return [(x.line, x.text) for x in problems]

    def test_unknown_names(self):
        self.assertEqual(self.names("def f():\n    return json.loads(datne)\n"),
                         [(2, "unbekannter Name 'json' (import json vergessen?)"), (2, "unbekannter Name 'datne'")])
        self.assertEqual(self.names("class A:\n    x = 1\n    def f(self):\n        return x\n"), [(4, "unbekannter Name 'x'")])
        self.assertEqual(self.names("return 1\n")[0][1], "'return' outside function")

    def test_no_false_alarms(self):
        for code in ("def f():\n    global wert\n    wert = 1\nf()\nprint(wert)\n",
                     "try:\n    unicode\nexcept NameError:\n    unicode = str\n",
                     "from tkinter import *\nTk()\n",
                     "print([a for a in range(3) if a], __file__, WindowsError)\n",
                     "def top(self):\n    return self\n",
                     "class A:\n    x = 1\n    y = [x for _ in range(2)]\n    def f(self) -> 'A':\n        return __class__\n",
                     "import os.path as p, sys\nwith open(p.join('a')) as d:\n    d.read(sys.maxsize)\n",
                     "def f(a, /, b=1, *c, d, **e):\n    del a\n    return lambda z: (b, c, d, e, z)\n",
                     "match [1]:\n    case [erste, *rest]:\n        print(erste, rest)\n",
                     "for k in 'a':\n    pass\nelse:\n    print(k)\nif (n := 3):\n    print(n)\n",
                     "globals()['spaeter'] = 1\nprint(spaeter)\n"):
            with self.subTest(code):
                self.assertEqual(self.names(code), [])

    def test_only_own_files(self):
        self.write("gut.py", "print(1)\n")
        for rel in (".venv/x.py", "node_modules/x.py", "umgebung/x.py", "__pycache__/x.py"):
            self.write(rel, "kaputt(")
        self.write("umgebung/pyvenv.cfg", "home = x")
        self.assertEqual(bauen.check_python(self.root), ([], 1, True))

    def test_huge_folders_end_in_time(self):
        for i in range(3):
            self.write(f"a{i}.py", "print(1)\n")
        with mock.patch.object(bauen, "MAX_FILES", 2):
            self.assertEqual(bauen.check_python(self.root), ([], 2, False))
            self.assertIn("mit path einen Unterordner", self.run_tool())
        with mock.patch.object(bauen, "MAX_SECONDS", -1):
            self.assertEqual(bauen.check_python(self.root), ([], 0, False))


class BuildTool(Folder):
    def test_python_project_needs_no_question(self):
        self.write("main.py", "import os\n\n\ndef lade(pfad):\n    return json.load(open(pfad))\n")
        with mock.patch.object(bauen, "has_module", lambda *a: False):
            out = self.run_tool()
        self.assertIn("Python: 1 Fehler", out)
        self.assertIn("main.py:5:12 – unbekannter Name 'json' (import json vergessen?)", out)
        self.assertIn(">    5 |     return json.load(open(pfad))", out)
        self.assertEqual(self.asked, [])

    def test_commands_ask_first(self):
        self.write("Makefile")
        self.assertEqual(self.run_tool(answer="no"), "Vom Nutzer abgelehnt.")
        self.assertIn("make", self.asked[0][1])
        self.write("a.txt")
        out = self.run_tool(befehl="echo 'a.txt:1:2: error: kaputt'; exit 3")
        self.assertIn("Eigener Befehl: 1 Fehler", out)
        self.assertIn("a.txt:1:2 – kaputt", out)

    def test_clear_hints(self):
        self.assertIn("nichts zum Bauen", self.run_tool())
        self.write("web/package.json", '{"scripts": {"build": "x"}, "dependencies": {"a": "1"}}')
        self.assertIn("web (npm run build)", self.run_tool())
        with mock.patch.object(agent.shutil, "which", lambda name, **kw: None):
            self.assertIn("npm ist hier nicht installiert", self.run_tool(path="web"))
        with mock.patch.object(agent.shutil, "which", lambda name, **kw: name):
            self.assertIn("zuerst npm install", self.run_tool(path="web"))


CRASH = '''import json
STEUER = 0.19


class Kasse:
    def __init__(self):
        self.summe, self.kunden, self.api_key = 120.5, 0, "sk-geheim"

    def schnitt(self, runden=2):
        passwort = "hunter2"
        werte = list(range(500))
        daten = {"token": "abcdef", "farbe": "blau"}
        return round(self.summe / self.kunden, runden)


class Boese:
    def __repr__(self):
        raise RuntimeError("nein")


boese = Boese()
print("vorher")
Kasse().schnitt()
'''


class CrashValues(Folder):
    def python(self, *args, **env):
        r = subprocess.run([sys.executable, *args], capture_output=True, cwd=self.root,
                           env=absturz.env(dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1", **env)))
        return r.returncode, (r.stdout + r.stderr).decode("utf-8")

    def test_values_of_the_failed_line(self):
        self.write("kasse.py", CRASH)
        code, out = self.python("kasse.py")
        self.assertEqual(code, 1)
        self.assertLess(out.index("ZeroDivisionError"), out.index("Variablen beim Absturz:"))
        for text in ("schnitt(), kasse.py, Zeile 13:", "self.summe = 120.5", "self.kunden = 0", "runden = 2",
                     "(Länge 500)", "'farbe': 'blau'"):
            self.assertIn(text, out)
        for secret in ("hunter2", "abcdef", "sk-geheim"):
            self.assertNotIn(secret, out)

    def test_run_python_and_commands(self):
        out = self.run_tool("run_python", code="zahl = 0\nprint(1 / zahl)")
        self.assertIn("zahl = 0", out)
        self.write("a.py", "wort = 'x'\nint(wort)\n")
        exe = f'& "{sys.executable}"' if plattform.WINDOWS else f'"{sys.executable}"'
        self.assertIn("wort = 'x'", self.run_tool("run_command", command=f"{exe} a.py"))

    def test_disturbs_nothing(self):
        self.write("eigene/sitecustomize.py", "WERT = 'vom Rechner'")
        self.assertEqual(self.python("-c", "import sitecustomize; print(sitecustomize.WERT)",
                                     PYTHONPATH=str(self.root / "eigene")), (0, "vom Rechner\n".replace("\n", os.linesep)))
        self.assertEqual(self.python("-c", "import sys; sys.exit(3)"), (3, ""))
        code, out = self.python("-c", "import sys; print([p for p in sys.path if 'werkzeuge' in p])")
        self.assertEqual((code, out.strip()), (0, "[]"))
        code, out = self.python("-c", "class B:\n    def __repr__(self): raise RuntimeError\nb = B()\nb.fehlt")
        self.assertIn("AttributeError", out)
        self.assertIn("b = <B instance", out)

    def test_which_commands_start_python(self):
        for command in ("py main.py", "python3 -m http.server", ".venv/bin/python x", "./start.py", '& "C:\\P\\python.exe" a'):
            self.assertTrue(absturz.starts_python(command), command)
        for command in ("npm run dev", "dir", "echo copy", "git log", "happy test"):
            self.assertFalse(absturz.starts_python(command), command)


if __name__ == "__main__":
    unittest.main()
