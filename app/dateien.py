"""Dateien lesen, ändern, auflisten und durchsuchen – für die Datei-Werkzeuge des Agenten und den Projektordner im
Teamwork."""

import fnmatch
import json
import os
import re
import threading
import time
from collections import OrderedDict
from pathlib import Path

import documents
from fehler import ToolError
from speicher import size_text

TEXT_FILE_MAX = 100 * 1024 * 1024      # größere nicht in den Speicher laden
READ_LINES, READ_CHARS = 400, 12_000   # read_file je Aufruf
LINE_NO = re.compile(r"^ *\d+\t")       # Zeilennummer aus read_file („  12<Tab>“)
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "target", ".idea", ".vs", ".gradle"}
EXEC_SUFFIXES = {".exe", ".bat", ".cmd", ".com", ".ps1", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".wsh", ".msi",
                 ".msc", ".scr", ".lnk", ".reg", ".hta", ".cpl", ".jar", ".py", ".pyw",
                 # führt Windows beim Öffnen ebenfalls aus
                 ".pif", ".scf", ".url", ".chm", ".application", ".appref-ms", ".gadget", ".msp", ".mst", ".inf",
                 ".ps1xml", ".psc1", ".psd1", ".psm1", ".vb", ".ws", ".wsc", ".sct", ".xll", ".diagcab",
                 ".settingcontent-ms", ".library-ms", ".search-ms", ".searchconnector-ms", ".appinstaller",
                 ".sh", ".bash", ".run", ".bin", ".appimage", ".desktop", ".deb", ".rpm"}  # Linux


def read_text(p: Path) -> str:
    return read_with_encoding(p)[0]


def read_with_encoding(p: Path) -> tuple[str, str]:
    size = p.stat().st_size
    if size > TEXT_FILE_MAX:  # im Speicher würde daraus ein Vielfaches
        raise ToolError(f"{p.name} ist zu groß, um sie als Text zu lesen ({size_text(size)}, höchstens "
                        f"{size_text(TEXT_FILE_MAX)}) – Stellen darin bitte gezielt mit einem Befehl suchen "
                        "(z. B. Select-String bzw. grep) oder nur den Anfang bzw. das Ende ansehen.")
    data = p.read_bytes()
    if documents.is_binary(data):
        raise ValueError(f"Binärdatei ({size_text(len(data))}) – kann nicht als Text gelesen werden.")
    return documents.decode(data)


def newline_of(text: str) -> str | None:
    """CRLF bzw. LF, wenn der Text durchgehend diese Zeilenenden hat, sonst None."""
    crlf = text.count("\r\n")
    lf = text.count("\n") - crlf
    return "\r\n" if crlf and not lf else "\n" if lf and not crlf else None


def with_newlines(text: str, newline: str | None) -> str:
    """None: unverändert lassen."""
    if newline is None:
        return text
    text = text.replace("\r\n", "\n")
    return text.replace("\n", newline) if newline != "\n" else text


def encode_text(text: str, encoding: str) -> tuple[bytes, str]:
    """(Bytes, tatsächliche Kodierung). Kennt Windows-1252 ein Zeichen nicht, wird es UTF-8."""
    if encoding == "cp1252":
        try:
            return text.encode("cp1252"), "cp1252"
        except UnicodeEncodeError:
            return text.encode("utf-8"), "utf-8"
    return text.encode(encoding or "utf-8"), encoding or "utf-8"


def encoding_note(before: str, after: str) -> str:
    if before == "cp1252" and after != before:
        return (" Hinweis: Die Datei war in Windows-1252 kodiert; weil der neue Text Zeichen enthält, die es dort "
                "nicht gibt, ist sie jetzt UTF-8 – Programme, die Windows-1252 erwarten, zeigen Umlaute dann evtl. "
                "falsch an.")
    return ""


def unknown_encoding(name: str) -> ToolError:
    return ToolError(f"{name} hat eine unbekannte Zeichenkodierung – beim Ändern gingen Zeichen verloren. Bitte mit "
                     "einem Befehl ändern oder den Nutzer fragen.")


def numbered(text: str, start_line=1, end_line=None) -> str:
    """Ausschnitt mit Zeilennummern und Hinweis, wie es weitergeht."""
    lines = text.splitlines()
    total = len(lines)
    if not total:
        return "(leere Datei)"
    start = max(1, int(start_line or 1))
    if start > total:
        return f"Fehler: Die Datei hat nur {total} Zeilen."
    end = min(total, int(end_line) if end_line else start + READ_LINES - 1, start + 4 * READ_LINES - 1)
    width, out, used, last = len(str(end)), [], 0, start - 1
    for i in range(start, end + 1):
        line = lines[i - 1]
        if used and used + len(line) > READ_CHARS:
            break
        if len(line) > READ_CHARS:
            line = line[:READ_CHARS] + f" …(Zeile gekürzt, {len(line)} Zeichen)"
        out.append(f"{i:>{width}}\t{line}")
        used += len(line) + 1
        last = i
    if start == 1 and last == total:
        return "\n".join(out)
    more = f" – weiter mit start_line={last + 1}" if last < total else ""
    return "\n".join(out) + f"\n…(Zeilen {start}–{last} von {total}{more})"


def _has_line_numbers(text: str) -> bool:
    lines = [ln for ln in text.splitlines() if ln.strip()]
    return bool(lines) and all(LINE_NO.match(ln) for ln in lines)


def _strip_line_numbers(text: str) -> str:
    return "\n".join(LINE_NO.sub("", ln, count=1) for ln in text.split("\n"))


def edit_pairs(old_text, new_text, edits) -> list[tuple[str, str]]:
    """edit_file: old_text/new_text und/oder edits → [(alt, neu)]."""
    pairs = []
    if edits not in (None, "", []):
        if isinstance(edits, str):
            try:
                edits = json.loads(edits)
            except ValueError:
                raise ToolError("edits muss eine Liste von {old_text, new_text} sein.") from None
        if not isinstance(edits, list) or not all(isinstance(e, dict) for e in edits):
            raise ToolError("edits muss eine Liste von {old_text, new_text} sein.")
        for e in edits:
            if "old_text" not in e or "new_text" not in e:
                raise ToolError("Jeder Eintrag in edits braucht old_text und new_text.")
            pairs.append((str(e["old_text"]), str(e["new_text"])))
    if old_text is not None or new_text is not None:
        if old_text is None or new_text is None:
            raise ToolError("old_text und new_text gehören zusammen.")
        pairs.insert(0, (str(old_text), str(new_text)))
    if not pairs:
        raise ToolError("Gib old_text und new_text an – oder edits für mehrere Stellen.")
    return pairs

def is_dir(entry: os.DirEntry) -> bool:
    try:
        return entry.is_dir()
    except OSError:
        return False


def list_directory(root: Path, depth=1, title: str | None = None) -> str:
    """Höchstens 500 Zeilen. Verknüpfungen auf Ordner werden gezeigt, aber nicht betreten – sie könnten aus der Freigabe
    hinausführen."""
    depth = max(1, min(int(depth or 1), 4))
    lines = [title or str(root)]

    def walk(d, level: int):
        try:
            with os.scandir(d) as it:
                entries = [(not is_dir(e), e.name.lower(), e) for e in it]
        except PermissionError:
            lines.append("  " * level + "  (kein Zugriff)")
            return
        entries.sort(key=lambda x: x[:2])
        for is_file, _, c in entries:
            if len(lines) > 500:
                lines.append("…(gekürzt)")
                return
            if not is_file:
                lines.append("  " * level + f"[D] {c.name}/")
                if level + 1 < depth and c.name not in SKIP_DIRS and not c.is_symlink():
                    walk(c.path, level + 1)
            else:
                try:
                    size = size_text(c.stat().st_size)
                except OSError:
                    size = "?"
                lines.append("  " * level + f"    {c.name}  ({size})")

    walk(root, 0)
    return "\n".join(lines) if len(lines) > 1 else f"{lines[0]}\n(leer)"


def _walk_files(base: Path):
    """(Verzeichniseintrag, relativer Pfad mit „/“) aller Dateien, ohne SKIP_DIRS und Verknüpfungen auf Ordner."""
    stack = [(str(base), "")]
    while stack:
        folder, prefix = stack.pop()
        try:
            with os.scandir(folder) as it:
                entries = list(it)
        except OSError:
            continue
        subdirs = []
        for e in entries:
            if is_dir(e):
                if e.name not in SKIP_DIRS and not e.is_symlink():
                    subdirs.append((e.path, f"{prefix}{e.name}/"))
            else:
                yield e, prefix + e.name
        stack.extend(reversed(subdirs))


SEARCH_TEXT_MAX = 3_000_000          # search_files: größere Textdateien nicht durchsuchen
SEARCH_DOC_MAX = 50 * 1024 * 1024    # PDF und Office: Bilder machen sie groß, nicht der Text
SEARCH_TIME_LIMIT = 60               # Sekunden
DOC_CACHE_CHARS = 30_000_000         # so viel Text umgewandelter Dokumente bleibt für die nächste Suche im Speicher
_doc_texts: "OrderedDict[str, tuple[tuple[int, int], str]]" = OrderedDict()  # Pfad → ((Änderungszeit, Größe), Text)
_doc_chars = 0
_doc_lock = threading.Lock()


def document_text(full: Path, st: os.stat_result) -> str:
    """Text eines PDF- bzw. Office-Dokuments für search_files, zwischengespeichert: das Umwandeln kostet ein Vielfaches
    des Suchens."""
    global _doc_chars
    key, stamp = str(full), (st.st_mtime_ns, st.st_size)
    with _doc_lock:
        hit = _doc_texts.get(key)
        if hit and hit[0] == stamp:
            _doc_texts.move_to_end(key)
            return hit[1]
    text = documents.read(full).text
    with _doc_lock:
        old = _doc_texts.pop(key, None)
        _doc_chars += len(text) - (len(old[1]) if old else 0)
        _doc_texts[key] = (stamp, text)
        while _doc_chars > DOC_CACHE_CHARS and len(_doc_texts) > 1:
            _doc_chars -= len(_doc_texts.popitem(last=False)[1][1])
    return text


def search_files(base: Path, pattern="*", text="", title: str | None = None) -> str:
    pat = (pattern or "*").replace("\\", "/").removeprefix("**/").lower()
    match = re.compile(fnmatch.translate(pat)).match
    needle = (text or "").lower()
    head = f"Suche in {title or base}:\n"
    hits, scanned, inside = [], 0, None
    deadline = time.monotonic() + SEARCH_TIME_LIMIT
    for entry, rel in _walk_files(base):
        if not (match(entry.name.lower()) or match(rel.lower())):
            continue
        scanned += 1
        if not needle:
            hits.append(rel)
        else:
            if time.monotonic() > deadline:
                return (head + "\n".join(hits + [f"…(Suche nach {SEARCH_TIME_LIMIT} s abgebrochen – Ordner oder "
                                                 "Namensmuster eingrenzen; schon gelesene Dokumente gehen beim "
                                                 "nächsten Mal schneller)"]))
            try:
                if entry.is_symlink():  # Inhalt nur, wenn das Ziel im durchsuchten Ordner bleibt
                    inside = inside or Path(base).resolve()
                    if inside not in Path(entry.path).resolve().parents:
                        continue
                full, st = Path(entry.path), entry.stat()
                document = full.suffix.lower() in documents.CONVERTED
                if st.st_size > (SEARCH_DOC_MAX if document else SEARCH_TEXT_MAX):
                    continue
                content = document_text(full, st) if document else read_text(full)
            except Exception:
                continue
            if needle in content.lower():  # schneller Vortest
                found = []
                for i, line in enumerate(content.splitlines(), 1):
                    if needle in line.lower():
                        found.append(f"{rel}:{i}: {line.strip()[:200]}")
                        if len(found) == 5:
                            break
                hits += found
        if len(hits) >= 200 or scanned >= 20000:
            hits.append("…(weitere Treffer gekürzt)")
            return head + "\n".join(hits)
    return head + ("\n".join(hits) if hits else "(keine Treffer)")


def match_edit(text: str, old_text: str, new_text: str) -> tuple[str, str]:
    """(old, new), sodass old genau einmal vorkommt: abgeschriebene Zeilennummern weg, Zeilenenden angeglichen."""
    if not old_text:
        raise ValueError("old_text darf nicht leer sein.")
    count = text.count(old_text)
    if count == 0 and _has_line_numbers(old_text):
        old_text = _strip_line_numbers(old_text)
        new_text = _strip_line_numbers(new_text) if _has_line_numbers(new_text) else new_text
        count = text.count(old_text)
    if count == 0 and "\r\n" in text:  # das Modell schreibt \n
        old_crlf = old_text.replace("\r\n", "\n").replace("\n", "\r\n")
        if text.count(old_crlf):
            old_text, new_text = old_crlf, new_text.replace("\r\n", "\n").replace("\n", "\r\n")
            count = text.count(old_text)
    if count == 0:
        raise ToolError("old_text wurde nicht gefunden. Lies die Datei mit read_file und übernimm die Stelle "
                        "exakt (inklusive Einrückung).")
    if count > 1:
        raise ToolError(f"old_text kommt {count}-mal vor. Nimm mehr umgebenden Text dazu, damit die Stelle "
                        "eindeutig ist.")
    return old_text, new_text
