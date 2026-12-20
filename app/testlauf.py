"""Tests ausführen (Werkzeug tests_ausfuehren): Testsystem erkennen, Befehl bauen und die Ausgabe auf das Wesentliche
kürzen – Zusammenfassung, fehlgeschlagene Tests und die betroffenen Codestellen."""

import importlib.util
import json
import os
import re
import shlex
from pathlib import Path

import plattform

MAX_FAILURES = 10
BLOCK_LINES = 14
MAX_PLACES = 4
CONTEXT = 3       # Zeilen vor und nach einer Codestelle
SKIP_PARTS = {"site-packages", "node_modules", ".venv", "venv", "dist-packages"}  # Bibliotheken im Projekt
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "target", "build", "dist", ".idea", ".vs"}


def quote(value: str) -> str:
    return plattform.ps_quote(value) if plattform.WINDOWS else shlex.quote(value)


def _run_exe(path: str) -> str:
    """Programm mit Pfad als Befehl (PowerShell braucht dafür „&“)."""
    return ("& " if plattform.WINDOWS else "") + quote(path)


def _test_dirs(root: Path) -> list[Path]:
    """Ordner mit test*.py (bis drei Ebenen tief) – für unittest discover."""
    found = []
    for top, dirs, files in os.walk(root):
        depth = len(Path(top).relative_to(root).parts)
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")] if depth < 3 else []
        if any(f.startswith("test") and f.endswith(".py") for f in files):
            found.append(Path(top))
    return found


def _has_pytest(python: str | None) -> bool:
    if python:  # Projekt-Umgebung: liegt pytest darin?
        venv = Path(python).parent.parent
        return any(venv.glob("Lib/site-packages/pytest")) or any(venv.glob("lib/python*/site-packages/pytest"))
    return importlib.util.find_spec("pytest") is not None


def detect(root: Path, python: str, venv_python: str | None = None, name_filter: str = "") -> tuple[str, str] | None:
    """(Testsystem, Befehl) für den Projektordner – oder None."""
    has = lambda *names: any((root / n).exists() for n in names)  # noqa: E731
    f = name_filter.strip()
    if has("package.json"):
        try:
            test = json.loads((root / "package.json").read_text(encoding="utf-8")).get("scripts", {}).get("test", "")
        except (OSError, ValueError, AttributeError):
            test = ""
        if test and "no test specified" not in test:
            extra = f" -- -t {quote(f)}" if f and "jest" in test else f" -- {quote(f)}" if f else ""
            return "npm", "npm test" + extra
    if has("Cargo.toml"):
        return "cargo", "cargo test" + (f" {quote(f)}" if f else "")
    if has("go.mod"):
        return "go", "go test ./..." + (f" -run {quote(f)}" if f else "")
    if any(root.glob("*.sln")) or any(root.glob("*.csproj")):
        return ".NET", "dotnet test" + (f" --filter {quote(f)}" if f else "")
    if has("pom.xml"):
        return "Maven", "mvn -B -q test" + (f" -Dtest={quote(f)}" if f else "")
    if has("build.gradle", "build.gradle.kts"):
        wrapper = root / ("gradlew.bat" if plattform.WINDOWS else "gradlew")
        exe = _run_exe(str(wrapper)) if wrapper.exists() else "gradle"
        return "Gradle", f"{exe} test" + (f" --tests {quote(f)}" if f else "")
    dirs = _test_dirs(root)
    if dirs or has("pyproject.toml", "setup.py", "setup.cfg", "pytest.ini", "tox.ini", "conftest.py"):
        py = _run_exe(venv_python or python)
        if _has_pytest(venv_python):
            return "pytest", f"{py} -m pytest -q -rfE --tb=short -p no:cacheprovider" + (f" -k {quote(f)}" if f else "")
        start = dirs[0] if len(dirs) == 1 else root
        rel = start.relative_to(root).as_posix() if start != root else "."
        return "unittest", f"{py} -m unittest discover -s {quote(rel)}" + (f" -k {quote(f)}" if f else "")
    return None


# ---------------------------------------------------------------- Ausgabe kürzen

SUMMARY = re.compile(
    r"^\s*(=+ .*\b(passed|failed|errors?|no tests ran)\b.* =+|Ran \d+ tests? in .*|(OK|FAILED)( \(.*\))?|"
    r"test result: .*|Tests?:\s+.*\b(passed|failed|total)\b.*|Test (Suites|Files):.*|(Passed|Failed)!\s+-.*|"
    r"Tests run: \d+.*|BUILD (SUCCESS|FAILURE|SUCCESSFUL|FAILED).*|(ok|FAIL)\s+\S+\s+[\d.]+s.*|"
    r"\d+ (passing|failing|pending)\b.*|\d+ tests? completed, \d+ failed.*|"
    r"\d+ (passed|failed|errors?|skipped)\b.*\bin [\d.]+s.*)\s*$", re.I)
STARTS = re.compile(
    r"^(_{3,} .+ _{3,}|(FAIL|ERROR): \S.*|--- FAIL: \S+.*|---- \S+ stdout ----|\s*● .+|\s*Failed \S+ \[.*|"
    r"\[ERROR\]\s+\S+[.:]\S+.*|.+ > .+ FAILED|\s*FAIL\s+\S+.*>.*)$")
SEPARATOR = re.compile(r"^([=_-])\1{9,}\s*$")
PLACES = [re.compile(r'File "([^"]+)", line (\d+)'),
          re.compile(r"(?:^|[\s(\[])((?:[A-Za-z]:)?[\w./\\-]+\.(?:py|js|jsx|ts|tsx|mjs|cjs|go|rs|java|kt|cs|c|cc|cpp|"
                     r"h|hpp|rb|php|swift)):(\d+)"),
          re.compile(r" in (.+?\.\w+):line (\d+)")]


def summary_lines(lines: list[str]) -> list[str]:
    out = []
    for line in lines[-60:]:
        if SUMMARY.match(line) and line.strip() not in out:
            out.append(line.strip())
    return out[-8:]


def failure_blocks(lines: list[str]) -> tuple[list[str], int]:
    """Je fehlgeschlagenem Test der Kopf und die wichtigsten Zeilen; dazu, wie viele nicht mehr gezeigt werden."""
    blocks, cur = [], None
    for line in lines:
        if STARTS.match(line) and "short test summary" not in line:
            cur = [line.strip(" _")]
            blocks.append(cur)
            continue
        if cur is None:
            continue
        if re.match(r"^={3,} .* ={3,}$", line):  # pytest: nächster Abschnitt („short test summary info“)
            cur = None
            continue
        if SEPARATOR.match(line):
            if len(cur) > 1:  # unittest: Trennlinie direkt unter dem Kopf gehört noch dazu
                cur = None
            continue
        if line.strip() and len(cur) < BLOCK_LINES * 3:
            cur.append(line.rstrip())
    return [_shorten(b) for b in blocks[:MAX_FAILURES]], max(0, len(blocks) - MAX_FAILURES)


def _shorten(block: list[str]) -> str:
    """Kopf, Fehlerzeilen („E …“, AssertionError …) und der letzte Ort – lange Tracebacks gekürzt."""
    head, body = block[0], block[1:]
    keep = [x for x in body if x.lstrip().startswith(("E ", "assert", "Error", "Expected", "Received", "expected",
                                                       "actual", "thread '", "panicked"))
            or re.search(r"(Error|Exception|assert\w*)\b.*:", x)]
    places = [x for x in body if any(p.search(x) for p in PLACES)]
    picked = (places[-2:] + keep[:8]) if keep or places else body[:BLOCK_LINES]
    seen, out = set(), []
    for x in body:  # Reihenfolge beibehalten
        if x in picked and x not in seen:
            seen.add(x)
            out.append(x)
    return "\n".join([head] + [("  " + x.strip())[:240] for x in out[:BLOCK_LINES]])


def code_places(text: str, root: Path, roots) -> list[str]:
    """Bis zu MAX_PLACES Stellen im eigenen Code (nicht in Bibliotheken) mit ein paar Zeilen drumherum."""
    allowed = [Path(r).resolve() for r in roots] or [root.resolve()]
    found, out = [], []
    for pattern in PLACES:
        for m in pattern.finditer(text):
            found.append((m.start(), m.group(1), int(m.group(2))))
    for _, name, line in sorted(found):
        p = Path(name.strip())
        p = (p if p.is_absolute() else root / p)
        try:
            p = p.resolve()
        except OSError:
            continue
        if (not p.is_file() or not any(p == a or a in p.parents for a in allowed)
                or SKIP_PARTS & set(p.relative_to(root.resolve()).parts if root.resolve() in p.parents else p.parts)):
            continue
        key = f"{p}:{line}"
        if any(o.startswith(key + "\n") for o in out):
            continue
        try:
            lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        if not 0 < line <= len(lines):
            continue
        lo, hi = max(1, line - CONTEXT), min(len(lines), line + CONTEXT)
        rel = p.relative_to(root.resolve()).as_posix() if root.resolve() in p.parents else str(p)
        snippet = "\n".join(f"{'>' if i == line else ' '} {i:>4} | {lines[i - 1].rstrip()[:160]}"
                            for i in range(lo, hi + 1))
        out.append(f"{key}\n{rel}:{line}\n{snippet}")
        if len(out) >= MAX_PLACES:
            break
    return [o.split("\n", 1)[1] for o in out]


def summarize(kind: str, command: str, code: int, output: str, seconds: float, root: Path, roots=()) -> str:
    text = output.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", text)  # Farbcodes
    lines = text.splitlines()
    ok = code == 0
    parts = [f"Tests ({kind}) – {'bestanden' if ok else 'fehlgeschlagen'}, Exit-Code {code}, {seconds:.1f} s",
             f"Befehl: {command}"]
    summary = summary_lines(lines)
    if summary:
        parts.append("Ergebnis:\n" + "\n".join(f"  {x}" for x in summary))
    if not ok:
        blocks, more = failure_blocks(lines)
        if blocks:
            parts.append(f"Fehlgeschlagen ({len(blocks) + more}):\n" + "\n\n".join(blocks)
                         + (f"\n…(+{more} weitere)" if more else ""))
        places = code_places(text, root, roots)
        if places:
            parts.append("Codestellen:\n" + "\n\n".join(places))
        if not blocks:  # unbekanntes Format: das Ende der Ausgabe zeigen
            tail = "\n".join(lines[-60:])
            parts.append("Ausgabe (Ende):\n" + tail[-5000:])
    elif not summary:
        parts.append("Ausgabe (Ende):\n" + "\n".join(lines[-15:]))
    return "\n\n".join(parts)
