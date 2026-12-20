"""Quelltext: Syntax nach dem Schreiben prüfen (check) und den Aufbau zeigen (outline, Werkzeug code_gliederung).
Geprüft wird nur, was Python selbst lesen kann: Python, JSON, TOML und XML."""

import ast
import json
import os
import re
import time
import tomllib
import warnings
import xml.etree.ElementTree as ET
from pathlib import Path

MAX_CHECK = 2_000_000   # größere Dateien nicht prüfen (Zeichen)
MAX_FILE = 1_000_000    # größere Quelldateien nicht gliedern (Bytes)
MAX_OUT = 15_000        # Zeichen je Gliederung
MAX_ITEMS = 40          # Einträge je Datei in der Ordner-Übersicht
MAX_FILES = 400         # so viele Dateien höchstens ansehen
TIME_LIMIT = 10.0       # Sekunden für einen Ordner
LINE_MAX = 120          # Zeichen je gezeigter Zeile

PY = {".py", ".pyw", ".pyi"}
JSON = {".json", ".ipynb", ".geojson", ".webmanifest"}
XML = {".xml", ".svg", ".csproj", ".vbproj", ".fsproj", ".props", ".targets", ".xaml", ".resx", ".xsd", ".xsl",
       ".xslt", ".nuspec", ".plist"}
JSONC_NAMES = re.compile(r"^(tsconfig|jsconfig)[\w.-]*\.json$|^(settings|launch|tasks|extensions|devcontainer)\.json$",
                         re.I)  # JSON mit Kommentaren (VS Code, TypeScript) – kein Fehler


def _line(text: str, n: int | None) -> str:
    if not n:
        return ""
    lines = text.splitlines()
    return f"\n  {n} | {lines[n - 1].rstrip()[:LINE_MAX]}" if 0 < n <= len(lines) else ""


def check(name: str, text: str) -> str:
    """Syntaxfehler in text (Dateiname bestimmt die Sprache) → Beschreibung mit Zeile, sonst ""."""
    ext = Path(name).suffix.lower()
    if len(text) > MAX_CHECK:
        return ""
    if ext in PY:
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")  # z. B. ungültige Escape-Folgen – nur eine Warnung
                compile(text, name, "exec", dont_inherit=True)
        except SyntaxError as e:
            where = f"Zeile {e.lineno}" + (f", Spalte {e.offset}" if e.offset else "") if e.lineno else "unbekannter Stelle"
            return f"Python-Syntaxfehler in {where}: {e.msg}{_line(text, e.lineno)}"
        except ValueError as e:  # Nullbytes
            return f"Python kann die Datei nicht lesen: {e}"
        return ""
    if ext in JSON:
        if JSONC_NAMES.match(Path(name).name):
            return ""
        try:
            json.loads(text)
        except json.JSONDecodeError as e:
            if re.search(r"^\s*(//|/\*)", text, re.M):  # sieht nach JSON mit Kommentaren aus
                return ""
            return f"JSON-Fehler in Zeile {e.lineno}, Spalte {e.colno}: {e.msg}{_line(text, e.lineno)}"
        return ""
    if ext == ".toml":
        try:
            tomllib.loads(text)
        except tomllib.TOMLDecodeError as e:
            m = re.search(r"line (\d+)", str(e))
            return f"TOML-Fehler: {e}{_line(text, int(m.group(1)) if m else None)}"
        return ""
    if ext in XML and text.lstrip().startswith("<"):
        try:
            ET.fromstring(text.encode("utf-8"))
        except ET.ParseError as e:
            line = e.position[0] if getattr(e, "position", None) else None
            return f"XML-Fehler: {e}{_line(text, line)}"
    return ""


# ---------------------------------------------------------------- Gliederung

_KEYWORDS = {"if", "for", "while", "switch", "catch", "return", "else", "do", "case", "new", "throw", "await", "yield",
             "delete", "typeof", "sizeof", "elif", "with", "foreach", "using", "lock", "until", "unless", "super",
             "this"}


def _rx(*patterns, flags=0):
    return [re.compile(p, flags) for p in patterns]


JS = _rx(r"^\s*(export\s+)?(default\s+)?(async\s+)?function\b",
         r"^\s*(export\s+)?(default\s+)?(abstract\s+)?class\s+\w+",
         r"^\s*(export\s+)?(declare\s+)?(interface|enum|namespace)\s+\w+",
         r"^\s*(export\s+)?type\s+\w+[^=]*=",
         r"^\s*(export\s+)?(const|let|var)\s+\w+\s*(:[^=]+)?=\s*(async\s+)?(function\b|\([^)]*\)\s*(:[^=]+)?=>|\w+\s*=>)",
         r"^\s+((public|private|protected|static|readonly|async|get|set|override)\s+)*#?\w+\s*(<[^>]*>)?\([^)]*\)"
         r"\s*(:\s*[^{;]+)?\{\s*$")
JAVA = _rx(r"^\s*(\w+\s+)*(class|interface|enum|record|struct|object|trait)\s+\w+",
           r"^\s*(public|private|protected|internal|static|final|abstract|override|virtual|async|suspend|open|sealed|"
           r"synchronized|fun|void)\b[^;=]*\(")
C = _rx(r"^(class|struct|enum|union|namespace|template|typedef\s+struct)\b",
        r"^[A-Za-z_][\w\s*&:<>,~]*\b~?[A-Za-z_]\w*(::~?\w+)*\s*\([^;]*$")
LANGUAGES = {
    **dict.fromkeys((".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx", ".mts", ".cts", ".vue", ".svelte"), JS),
    **dict.fromkeys((".java", ".cs", ".kt", ".kts", ".scala", ".groovy", ".dart"), JAVA),
    **dict.fromkeys((".c", ".h", ".cpp", ".cc", ".cxx", ".hpp", ".hh", ".hxx", ".m", ".mm", ".ino"), C),
    ".go": _rx(r"^func\b", r"^type\s+\w+"),
    ".rs": _rx(r"^\s*(pub(\([^)]*\))?\s+)?(const\s+)?(async\s+)?(unsafe\s+)?(extern\s+\"[^\"]*\"\s+)?fn\s+\w+",
               r"^\s*(pub(\([^)]*\))?\s+)?(struct|enum|trait|union|mod|type)\s+\w+", r"^\s*impl\b"),
    ".php": _rx(r"^\s*((abstract|final|public|private|protected|static)\s+)*function\s+&?\w+",
                r"^\s*((abstract|final|readonly)\s+)?(class|interface|trait|enum)\s+\w+"),
    ".rb": _rx(r"^\s*(def|class|module)\s+"),
    ".swift": _rx(r"^\s*((public|private|internal|fileprivate|open|static|final|override|mutating|@\w+)\s+)*"
                  r"(func|class|struct|enum|protocol|extension|actor)\s+\w+"),
    ".lua": _rx(r"^\s*(local\s+)?function\s+[\w.:]+"),
    ".r": _rx(r"^\s*[\w.]+\s*(<-|=)\s*function\b"),
    **dict.fromkeys((".sh", ".bash", ".zsh"), _rx(r"^\s*(function\s+[\w-]+|[\w-]+\s*\(\)\s*\{?\s*$)")),
    **dict.fromkeys((".ps1", ".psm1"), _rx(r"^\s*(function|filter|class|enum)\s+[\w-]+", flags=re.I)),
}
MARKDOWN = {".md", ".markdown"}
SOURCE = PY | set(LANGUAGES)


def _first_word(line: str) -> str:
    m = re.match(r"\s*(?:(?:public|private|protected|static|async|export|default|inline|virtual|const|unsigned|"
                 r"signed|extern)\s+)*([A-Za-z_]\w*)", line)
    return m.group(1) if m else ""


def _py_args(node) -> str:
    args = ast.unparse(node.args)
    args = args if len(args) <= 70 else args[:69] + "…"
    ret = f" -> {ast.unparse(node.returns)}" if node.returns else ""
    return f"({args}){ret[:40]}"


def _python(text: str, top_only: bool) -> list[str]:
    out = []

    def walk(body, depth):
        for n in body:
            pad = "  " * depth
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                kind = "async def" if isinstance(n, ast.AsyncFunctionDef) else "def"
                out.append(f"{n.lineno}-{n.end_lineno}  {pad}{kind} {n.name}{_py_args(n)}")
            elif isinstance(n, ast.ClassDef):
                bases = ", ".join(ast.unparse(b) for b in n.bases)
                methods = sum(isinstance(b, (ast.FunctionDef, ast.AsyncFunctionDef)) for b in n.body)
                extra = f"  ({methods} Methoden)" if top_only and methods else ""
                out.append(f"{n.lineno}-{n.end_lineno}  {pad}class {n.name}" + (f"({bases})" if bases else "") + extra)
                if not top_only:
                    walk(n.body, depth + 1)
            elif (depth == 0 and isinstance(n, ast.If) and "__name__" in ast.unparse(n.test)
                  and "__main__" in ast.unparse(n.test)):
                out.append(f"{n.lineno}-{n.end_lineno}  if __name__ == \"__main__\"")

    walk(ast.parse(text).body, 0)
    return out


def _regex(text: str, patterns, top_only: bool) -> list[str]:
    out = []
    for i, line in enumerate(text.splitlines(), 1):
        if (top_only and line[:1].isspace()) or len(line) > 400:  # lange Zeilen (verkleinerter Code): Muster zu teuer
            continue
        if any(p.match(line) for p in patterns) and _first_word(line) not in _KEYWORDS:
            out.append(f"{i}  {line.rstrip()[:LINE_MAX]}")
    return out


def _markdown(text: str) -> list[str]:
    out, fence = [], False
    for i, line in enumerate(text.splitlines(), 1):
        if line.lstrip().startswith(("```", "~~~")):
            fence = not fence
        elif not fence and re.match(r"#{1,6}\s+\S", line):
            out.append(f"{i}  {line.rstrip()[:LINE_MAX]}")
    return out


def _read(path: Path) -> str:
    data = path.read_bytes()
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace")


def file_items(path: Path, text: str, top_only: bool = False) -> tuple[list[str], str]:
    """Einträge der Gliederung und ggf. ein Hinweis (z. B. Syntaxfehler)."""
    ext = path.suffix.lower()
    if ext in PY:
        try:
            return _python(text, top_only), ""
        except SyntaxError as e:
            rx = _rx(r"^\s*(async\s+)?def\s+\w+", r"^\s*class\s+\w+")
            return _regex(text, rx, top_only), f"Syntaxfehler in Zeile {e.lineno}: {e.msg} – Gliederung nur ungefähr"
    if ext in MARKDOWN:
        return _markdown(text), ""
    return _regex(text, LANGUAGES[ext], top_only), ""


def outline(path: Path, skip_dirs=frozenset()) -> str:
    """Aufbau einer Quelldatei (mit Unterpunkten) bzw. eines Ordners (je Datei die oberste Ebene)."""
    if path.is_file():
        ext = path.suffix.lower()
        if ext not in SOURCE | MARKDOWN:
            return (f"Für {ext or 'Dateien ohne Endung'} kenne ich keinen Aufbau – lies die Datei mit read_file. "
                    "Gliedern kann ich: " + ", ".join(sorted(SOURCE | MARKDOWN)))
        if path.stat().st_size > MAX_FILE:
            return f"{path.name} ist zu groß zum Gliedern – lies sie abschnittsweise mit read_file."
        text = _read(path)
        items, note = file_items(path, text)
        head = f"{path} ({len(text.splitlines())} Zeilen) – Zeilennummern für read_file (start_line/end_line):"
        body = "\n".join(items) if items else "(keine Klassen oder Funktionen gefunden)"
        out = "\n".join(x for x in (head, note, body) if x)
        return out if len(out) <= MAX_OUT else out[:MAX_OUT] + "\n…(gekürzt)"
    if not path.is_dir():
        raise FileNotFoundError(f"{path} gibt es nicht.")
    files, skipped, deadline = [], 0, time.monotonic() + TIME_LIMIT
    for top, dirs, names in os.walk(path):
        dirs[:] = sorted(d for d in dirs if d not in skip_dirs and not d.startswith("."))
        for n in sorted(names):
            p = Path(top, n)
            if p.suffix.lower() in SOURCE and not n.endswith((".min.js", ".d.ts")):
                if len(files) < MAX_FILES:
                    files.append(p)
                else:
                    skipped += 1
        if time.monotonic() > deadline:
            skipped += 1
            break
    if not files:
        return f"In {path} gibt es keine Quelltextdateien, die ich gliedern kann."
    parts, size, left = [f"Aufbau von {path} (je Datei die oberste Ebene, Zeilennummern für read_file):"], 0, 0
    for i, p in enumerate(files):
        if size > MAX_OUT or time.monotonic() > deadline:
            left = len(files) - i
            break
        rel = p.relative_to(path).as_posix()
        try:
            if p.stat().st_size > MAX_FILE:
                parts.append(f"\n{rel} (zu groß)")
                continue
            text = _read(p)
            items, note = file_items(p, text, top_only=True)
        except (OSError, ValueError, RecursionError):
            parts.append(f"\n{rel} (nicht lesbar)")
            continue
        more = f"\n  …(+{len(items) - MAX_ITEMS} weitere)" if len(items) > MAX_ITEMS else ""
        block = f"\n{rel} ({len(text.splitlines())} Zeilen)" + (f" – {note}" if note else "")
        block += "".join(f"\n  {x}" for x in items[:MAX_ITEMS]) + more
        parts.append(block)
        size += len(block)
    if left or skipped:
        parts.append(f"\n…({left + skipped} weitere Dateien nicht gezeigt – code_gliederung für einen Unterordner "
                     "oder eine einzelne Datei aufrufen)")
    return "\n".join(parts)
