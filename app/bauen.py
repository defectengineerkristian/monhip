"""Bauen und prüfen (Werkzeug bauen_pruefen): Projektart erkennen, den Code übersetzen bzw. prüfen lassen und aus der
Ausgabe nur die Compiler- und Typfehler mit ihren Codestellen zeigen. Python-Projekte ohne mypy, pyright, ruff oder
pyflakes prüft check_python: Syntax und unbekannte Namen."""

import ast
import builtins
import json
import os
import re
import sys
import symtable
import time
import warnings
from pathlib import Path
from typing import NamedTuple

import plattform
from testlauf import SKIP_DIRS, excerpt, has_module, own_file, plain, quote, run_exe, short_path

MAX_STEPS = 3         # Projektarten in einem Ordner
MAX_ERRORS = 20
MAX_PLACES = 6        # Fehler mit Codestelle
MAX_WARNINGS = 5
CONTEXT = 1
MAX_FILES = 3000      # check_python …
MAX_SECONDS = 40      # … jeweils das zuerst Erreichte
MAX_SOURCE = 1_000_000
TYPE_SCRIPTS = ("typecheck", "type-check", "check-types", "types", "tsc", "check")


class Step(NamedTuple):
    kind: str
    command: str   # leer: check_python
    program: str = ""  # muss installiert sein


class Problem(NamedTuple):
    file: str
    line: int
    column: int
    level: str     # error | warning
    code: str
    text: str


# ---------------------------------------------------------------- Projekt erkennen

def _json(path: Path) -> dict:
    try:
        text = re.sub(r"^\s*//.*$|/\*.*?\*/", "", path.read_text(encoding="utf-8-sig"), flags=re.M | re.S)
        data = json.loads(re.sub(r",(\s*[}\]])", r"\1", text))  # tsconfig.json: Kommentare und Kommas am Ende erlaubt
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _node(root: Path) -> Step | None:
    package = _json(root / "package.json")
    scripts = package.get("scripts") if isinstance(package.get("scripts"), dict) else {}
    script = next((s for s in TYPE_SCRIPTS if s in scripts), None)
    config = root / "tsconfig.json"
    if script:
        return Step(f"npm run {script}", f"npm run --silent {script}", "npm")
    if config.is_file() and "references" not in _json(config):
        return Step("TypeScript", "npx --no-install tsc --noEmit --pretty false", "npx")
    if "build" in scripts:
        return Step("npm run build", "npm run --silent build", "npm")
    if config.is_file():
        return Step("TypeScript", "npx --no-install tsc -b --pretty false", "npx")
    main = str(package.get("main") or "index.js")
    if package and (root / main).is_file():
        return Step("Node.js", f"node --check {quote(main)}", "node")
    return None


def _python(root: Path, python: str, venv_python: str | None) -> Step:
    exe = run_exe(venv_python or python)
    for name, args in (("mypy", ". --no-color-output --no-error-summary --show-column-numbers"), ("pyright", ""),
                       ("ruff", "check --select E9,F --output-format concise ."), ("pyflakes", ".")):
        if has_module(venv_python, name):
            return Step(f"Python ({name})", f"{exe} -m {name} {args}".strip())
    return Step("Python", "")


def detect(root: Path, python: str, venv_python: str | None = None) -> list[Step]:
    has = lambda *names: any((root / n).is_file() for n in names)  # noqa: E731
    then = "; if ($?) {{ {0} }}" if plattform.WINDOWS else " && {0}"
    steps = []
    if has("Cargo.toml"):
        steps.append(Step("Cargo", "cargo check --all-targets", "cargo"))
    if any(root.glob("*.sln")) or any(root.glob("*.slnx")) or any(root.glob("*.csproj")):
        steps.append(Step(".NET", "dotnet build --nologo -v q", "dotnet"))
    if has("package.json", "tsconfig.json") and (node := _node(root)):
        steps.append(node)
    if has("go.mod"):
        steps.append(Step("Go", "go vet ./...", "go"))
    if has("pom.xml"):
        steps.append(Step("Maven", "mvn -B -q test-compile", "mvn"))
    elif has("build.gradle", "build.gradle.kts"):
        wrapper = root / ("gradlew.bat" if plattform.WINDOWS else "gradlew")
        exe = run_exe(str(wrapper)) if wrapper.exists() else "gradle"
        steps.append(Step("Gradle", f"{exe} testClasses -q --console=plain", "" if wrapper.exists() else "gradle"))
    if has("platformio.ini"):
        steps.append(Step("PlatformIO", "pio run -s", "pio"))
    elif has("CMakeLists.txt"):
        configured = (root / "build" / "CMakeCache.txt").is_file()
        steps.append(Step("CMake", "cmake --build build" if configured else
                          "cmake -S . -B build" + then.format("cmake --build build"), "cmake"))
    elif has("Makefile", "makefile") and not steps:
        steps.append(Step("Make", "make", "make"))
    if has("Package.swift"):
        steps.append(Step("Swift", "swift build", "swift"))
    if has("pyproject.toml", "setup.py", "setup.cfg", "requirements.txt") or any(root.glob("*.py")):
        steps.append(_python(root, python, venv_python))
    return steps[:MAX_STEPS]


def nested(root: Path, python: str) -> list[str]:
    """Unterordner (bis zwei Ebenen) mit einem erkannten Projekt – für den Hinweis, wenn der Ordner selbst keines ist."""
    found = []
    for top, dirs, _files in os.walk(root):
        here = Path(top)
        depth = len(here.relative_to(root).parts)
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")) if depth < 2 else []
        if depth and len(found) < 8 and (steps := detect(here, python)):
            found.append(f"{here.relative_to(root).as_posix()} ({', '.join(s.kind for s in steps)})")
            dirs[:] = []
    return found


def missing_packages(root: Path, step: Step) -> bool:
    """npm-Projekt, dessen Pakete noch nicht installiert sind."""
    if step.program not in ("npm", "npx"):
        return False
    package = _json(root / "package.json")
    wanted = package.get("dependencies") or package.get("devDependencies")
    return bool(wanted) and not any((d / n).exists() for d in (root, *root.parents) for n in ("node_modules", ".pnp.cjs"))


def environment(base: dict) -> dict:
    """Englische Meldungen ohne Farben – die Muster unten kennen nur diese."""
    env = dict(base, NO_COLOR="1", FORCE_COLOR="0", CARGO_TERM_COLOR="never", DOTNET_CLI_UI_LANGUAGE="en",
               DOTNET_NOLOGO="1", PYTHONIOENCODING="utf-8")
    env["JAVA_TOOL_OPTIONS"] = (env.get("JAVA_TOOL_OPTIONS", "") + " -Duser.language=en").strip()
    if not plattform.WINDOWS:
        env["LC_ALL"] = "C.UTF-8"
    return env


# ---------------------------------------------------------------- Ausgabe lesen

_LEVEL = r"(?P<level>fatal error|error|warning)"
_PATTERNS = [
    # C#, MSVC, TypeScript: datei(3,5): error TS2322: Text [projekt]
    re.compile(r"^\s*(?P<file>\S.*?)\((?P<line>\d+)(?:,(?P<column>\d+))?(?:,\d+,\d+)?\)\s*:\s*" + _LEVEL
               + r"\s+(?P<code>\w+)\s*:\s*(?P<text>.+?)(?:\s+\[[^\]]*proj\])?$", re.I),
    # Maven: [ERROR] datei:[3,5] Text
    re.compile(r"^\[(?P<level>ERROR|WARNING)\]\s+(?P<file>\S.*?):\[(?P<line>\d+),(?P<column>\d+)\]\s*(?P<text>.+)$"),
    # Kotlin: e: file:///datei:3:5 Text
    re.compile(r"^(?P<level>[ew]):\s+(?:file://(?=/))?(?P<file>\S.*?):(?P<line>\d+):(?P<column>\d+):?\s+(?P<text>.+)$"),
    # GCC, Clang, Java, Swift, mypy, pyright, esbuild: datei:3:5: error: Text
    re.compile(r"^\s*(?P<file>(?:[A-Za-z]:)?[^:\s][^:]*?):(?P<line>\d+)(?::(?P<column>\d+))?(?::| -)\s*" + _LEVEL
               + r"(?:\s+(?P<code>[A-Z]+\d+))?\s*:\s*(?P<text>.+)$", re.I),
    # Go, ruff, pyflakes: datei:3:5: Text
    re.compile(r"^(?:vet:\s+)?(?P<file>(?:[A-Za-z]:)?[^:\s][^:]*?\.(?:go|py)):(?P<line>\d+)(?::(?P<column>\d+))?:\s*"
               r"(?:(?P<code>[A-Z]+\d+)\s+)?(?P<text>.+)$"),
]


def parse(text: str) -> tuple[list[Problem], list[Problem]]:
    """(Fehler, Warnungen), jede Stelle einmal."""
    found: dict[Problem, None] = {}
    for line in text.splitlines():
        m = next((m for p in _PATTERNS if (m := p.match(line))), None)
        if m:
            g = m.groupdict()
            level = "warning" if (g.get("level") or "error").lower() in ("warning", "w") else "error"
            file = re.sub(r"^/(?=[A-Za-z]:)", "", g["file"].strip())  # Kotlin unter Windows
            found[Problem(file, int(g["line"]), int(g.get("column") or 0), level, g.get("code") or "",
                          g["text"].strip())] = None
    return [p for p in found if p.level == "error"], [p for p in found if p.level == "warning"]


def cargo_blocks(text: str) -> tuple[list[str], list[str]]:
    """(Fehler, Warnungen) von rustc samt Codestelle und Hilfe – mehrere Ziele melden dieselbe Stelle."""
    found = {"error": {}, "warning": {}}
    for part in re.split(r"^(?=(?:error|warning)(?:\[\w+\])?: )", text, flags=re.M):
        block = re.split(r"\n\s*\n", part)[0].strip()
        if re.match(r"error|warning", block) and re.search(r"^\s*--> ", block, re.M):  # sonst „could not compile …“
            found["error" if block.startswith("error") else "warning"]["\n".join(block.splitlines()[:22]) + "\n"] = None
    return list(found["error"]), list(found["warning"])


def _entry(p: Problem, root: Path, roots, places: list) -> str:
    own = own_file(p.file, root, roots)
    name = short_path(own, root) if own else Path(p.file)
    where = f"{name if name.is_absolute() else name.as_posix()}:{p.line}" + (f":{p.column}" if p.column else "")
    text = f"{where} – {p.code + ': ' if p.code else ''}{p.text[:400]}"
    if own and len(places) < MAX_PLACES and (own, p.line) not in places:
        places.append((own, p.line))
        snippet = excerpt(own, p.line, CONTEXT)
        text += "\n" + snippet if snippet else ""
    return text


def _listing(problems: list, limit: int) -> str:
    return "\n".join(problems[:limit]) + (f"\n…(+{len(problems) - limit} weitere)" if len(problems) > limit else "")


def _head(kind: str, errors: int, warned: int, failed: bool, seconds: float) -> str:
    state = f"{errors} Fehler" if errors else "fehlgeschlagen" if failed else "keine Fehler"
    return f"{kind}: {state}" + (f", {warned} Warnung{'' if warned == 1 else 'en'}" if warned else "") + f" ({seconds:.1f} s)"


def summarize(step: Step, code: int, output: str, seconds: float, root: Path, roots=()) -> str:
    text, places = plain(output), []
    if step.kind == "Cargo":
        errors, warned = cargo_blocks(text)
        entry = str
    else:
        errors, warned = parse(text)
        entry = lambda p: _entry(p, root, roots, places)  # noqa: E731
    errors = errors if code else []  # „error“ in der Ausgabe eines gelungenen Laufs ist keiner
    parts = [_head(step.kind, len(errors), len(warned), bool(code), seconds) + f"\nBefehl: {step.command}"]
    if errors:
        parts.append(_listing([entry(p) for p in errors], MAX_PLACES if step.kind == "Cargo" else MAX_ERRORS))
    elif code:  # unbekanntes Format, Linker, fehlende Pakete: das Ende der Ausgabe
        parts.append(f"Exit-Code {code}, Ausgabe (Ende):\n" + "\n".join(text.strip().splitlines()[-40:])[-5000:])
    elif warned:
        parts.append("Warnungen:\n" + _listing([entry(p) for p in warned], MAX_WARNINGS))
    return "\n".join(parts)


# ---------------------------------------------------------------- Python selbst prüfen

_KNOWN = frozenset(dir(builtins)) | {
    "__file__", "__name__", "__doc__", "__spec__", "__loader__", "__package__", "__path__", "__builtins__", "__module__",
    "__qualname__", "__annotations__", "__class__", "__dict__", "WindowsError", "_", "reveal_type", "__conditional_annotations__"}


def unknown_names(source: bytes, name: str, tree: ast.Module) -> list[tuple[int, int, str]]:
    """(Zeile, Spalte, Name) der ersten Verwendung jedes Namens, den es nirgends gibt – meist ein vergessener Import."""
    nodes = list(ast.walk(tree))
    if any(isinstance(n, ast.ImportFrom) and any(a.name == "*" for a in n.names)  # Namen entstehen erst beim Laufen
           or isinstance(n, ast.Name) and n.id in ("globals", "exec")
           or isinstance(n, ast.Attribute) and n.attr.startswith("_convert") for n in nodes):
        return []
    top = symtable.symtable(source, name, "exec")
    tables, queue = [], [top]
    while queue:
        tables.append(queue.pop())
        queue += tables[-1].get_children()
    known = set(_KNOWN) | {s.get_name() for s in top.get_symbols()
                           if s.is_assigned() or s.is_imported() or s.is_namespace()}
    known |= {s.get_name() for t in tables for s in t.get_symbols() if s.is_declared_global() and s.is_assigned()}
    for n in nodes:  # try: unicode … except NameError: ist Absicht
        if isinstance(n, ast.Try) and any(h.type is None or "NameError" in ast.dump(h.type) for h in n.handlers):
            known |= {x.id for part in n.body for x in ast.walk(part) if isinstance(x, ast.Name)}
    missing = {s.get_name() for t in tables for s in t.get_symbols()
               # is_local: Python hält jede Funktion namens „top“ für das Modul
               if s.is_referenced() and (t is top or s.is_global() and not s.is_local()) and s.get_name() not in known}
    first = {}
    for n in nodes:
        if isinstance(n, ast.Name) and n.id in missing and isinstance(n.ctx, ast.Load):
            first[n.id] = min(first.get(n.id, (n.lineno, n.col_offset + 1)), (n.lineno, n.col_offset + 1))
    return sorted((line, column, name) for name, (line, column) in first.items())


def check_python(root: Path, stop=None) -> tuple[list[Problem], int, bool]:
    """(Fehler, geprüfte Dateien, alle?) – Syntax und unbekannte Namen aller .py-Dateien unter root."""
    problems, count, end = [], 0, time.monotonic() + MAX_SECONDS
    over = lambda: count >= MAX_FILES or time.monotonic() > end or (stop is not None and stop.is_set())  # noqa: E731
    for top, dirs, files in os.walk(root):
        if over():
            return problems, count, False
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")
                         and not (Path(top) / d / "pyvenv.cfg").exists())
        for name in sorted(files):
            path = Path(top) / name
            if not name.endswith((".py", ".pyw")):
                continue
            if over():
                return problems, count, False
            try:
                source = path.read_bytes()
                if len(source) > MAX_SOURCE:
                    continue
            except OSError:
                continue
            count += 1
            rel = path.relative_to(root).as_posix()
            try:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore")
                    tree = compile(source, rel, "exec", ast.PyCF_ONLY_AST, dont_inherit=True)
                    compile(source, rel, "exec", dont_inherit=True)  # findet z. B. „return“ außerhalb einer Funktion
                    unknown = unknown_names(source, rel, tree)
            except SyntaxError as e:
                problems.append(Problem(rel, e.lineno or 1, e.offset or 0, "error", "Syntaxfehler", str(e.msg)))
                continue
            except (ValueError, RecursionError, MemoryError):
                continue
            for line, column, word in unknown:
                hint = f" (import {word} vergessen?)" if word in sys.stdlib_module_names else ""
                problems.append(Problem(rel, line, column, "error", "", f"unbekannter Name '{word}'{hint}"))
    return problems, count, True


def python_report(root: Path, problems: list[Problem], count: int, complete: bool, seconds: float, roots=()) -> str:
    places = []
    head = _head("Python", len(problems), 0, False, seconds) + (
        f"\n{count} Datei{'' if count == 1 else 'en'} auf Syntax und unbekannte Namen geprüft"
        + ("" if complete else " – nicht alle, der Ordner ist zu groß; mit path einen Unterordner angeben")
        + "; Typen nur mit mypy (python_umgebung, pakete: mypy).")
    return head + ("\n" + _listing([_entry(p, root, roots, places) for p in problems], MAX_ERRORS) if problems else "")
