"""Werte der Variablen beim Absturz: Bricht ein Python-Programm ab, das die KI gestartet hat, stehen sie unter der
Fehlermeldung.

env() legt eine Kopie dieser Datei als sitecustomize.py ab und nennt ihren Ordner in PYTHONPATH – Python lädt sie beim
Start von selbst. Sie läuft also in fremden Programmen, auch mit älteren Python-Versionen, und darf dort nie stören."""

import os
import sys

FRAMES = 3        # die innersten Funktionen des eigenen Codes
VALUES = 10       # Variablen je Funktion
CHARS = 120       # je Wert


def install():
    here = os.path.dirname(os.path.abspath(__file__))
    sys.path[:] = [p for p in sys.path if not p or os.path.abspath(p) != here]
    me = sys.modules.pop("sitecustomize", None)
    try:  # die eigentliche sitecustomize.py des Rechners (z. B. Debian) nicht verdecken
        import sitecustomize  # noqa: F401
    except ImportError:
        pass
    sys.modules.setdefault("sitecustomize", me)
    before = sys.excepthook

    def hook(kind, error, trace):
        before(kind, error, trace)
        if issubclass(kind, Exception):
            try:
                sys.stderr.write(report(trace))
            except Exception:
                pass

    sys.excepthook = hook


def report(trace):
    """Abschnitt „Variablen beim Absturz“ oder ""."""
    frames = []
    while trace is not None:
        if _own(trace.tb_frame.f_code.co_filename):
            frames.append((trace.tb_frame, trace.tb_lineno))
        trace = trace.tb_next
    parts = []
    for frame, line in frames[-FRAMES:]:
        values = _values(frame, line)
        if values:
            code = frame.f_code
            name = "Hauptprogramm" if code.co_name == "<module>" else code.co_name + "()"
            parts.append("  %s, %s, Zeile %s:\n%s" % (name, os.path.basename(code.co_filename), line, "\n".join(
                "    %s = %s" % item for item in values)))
    return "\nVariablen beim Absturz:\n" + "\n".join(parts) + "\n" if parts else ""


def _own(file):
    file = os.path.abspath(file) if not file.startswith("<") else file
    library = os.path.dirname(os.path.abspath(os.__file__))
    return not (file.startswith(("<frozen", library + os.sep)) or "site-packages" in file or "dist-packages" in file)


def _values(frame, line):
    """(Name, Wert): zuerst, was in der fehlgeschlagenen Zeile steht (auch self.x), dann die übrigen Variablen."""
    import linecache
    import re
    text = re.sub(r"(['\"]).*?\1", "", linecache.getline(frame.f_code.co_filename, line))
    found = {}
    for dotted in re.findall(r"[^\W\d]\w*(?:\.[^\W\d]\w*)*", text):
        first, rest = dotted.split(".")[0], dotted.split(".")[1:]
        scope = frame.f_locals if first in frame.f_locals else frame.f_globals
        if first not in scope or first.startswith("__"):
            continue
        name, value = first, scope[first]
        for part in rest:  # nur gespeicherte Attribute: eine Property würde Code ausführen
            inner = getattr(value, "__dict__", None)
            if type(value) is type(sys) or not isinstance(inner, dict) or part not in inner:
                break
            name, value = name + "." + part, inner[part]
        if _plain(value):
            found.setdefault(name, value)
    for name, value in list(frame.f_locals.items()):
        if not name.startswith("_") and _plain(value):
            found.setdefault(name, value)
    if len(found) > 1 and "self" in found and not isinstance(found["self"], (int, float, str, list, dict, tuple)):
        del found["self"]
    return [(name, show(name, value)) for name, value in list(found.items())[:VALUES]]


def _plain(value):
    """Kein Modul, keine Funktion, keine Klasse."""
    return type(value) is not type(sys) and not isinstance(value, type) and not (
        callable(value) and hasattr(value, "__name__"))


def show(name, value, depth=0):
    import re
    import reprlib
    secret = r"pass(?:wor[dt])?|kennwort|secret|token|api_?key|credential"
    if isinstance(value, (str, bytes)) and value and re.search(secret, name, re.I):
        return "(verborgen)"
    short = reprlib.Repr()
    short.maxstring = short.maxother = CHARS
    short.maxlist = short.maxtuple = short.maxset = short.maxfrozenset = short.maxdeque = short.maxarray = 8
    short.maxdict, short.maxlevel = 6, 3
    try:
        inner = getattr(value, "__dict__", None)
        if type(value).__repr__ is object.__repr__ and isinstance(inner, dict):  # sonst nur „<Kasse object at 0x…>“
            text = "%s(%s)" % (type(value).__name__, "…" if depth else ", ".join(
                "%s=%s" % (k, show(k, v, 1)) for k, v in list(inner.items())[:6] if _plain(v)))
        else:
            text = " ".join(short.repr(value).split())
    except Exception:
        text = "<%s>" % type(value).__name__
    text = re.sub(r"(?i)((?:%s)\w*['\"]?\s*[:=]\s*)(['\"]).*?\2" % secret, r"\1(verborgen)", text)
    if len(text) > CHARS * 2:
        text = text[:CHARS] + " … " + text[-CHARS // 2:]
    try:
        if type(value).__module__.split(".")[0] in ("numpy", "pandas", "torch", "polars"):
            text += " (Form %s)" % (tuple(value.shape),)
        elif isinstance(value, (str, bytes, list, tuple, dict, set)) and "..." in text:
            text += " (Länge %d)" % len(value)
    except Exception:
        pass
    return text


# ---------------------------------------------------------------- In Monhip

def env(base=None):
    """Umgebungsvariablen für ein Programm, das Python startet."""
    import plattform
    result = dict(os.environ if base is None else base)
    target = plattform.DATA_DIR / "werkzeuge" / "start" / "sitecustomize.py"
    try:
        with open(__file__, "rb") as f:
            code = f.read()
        if not target.is_file() or target.read_bytes() != code:
            plattform.write_file(target, code)
    except OSError:
        return result
    result["PYTHONPATH"] = os.pathsep.join([str(target.parent)] + ([result["PYTHONPATH"]] if result.get("PYTHONPATH")
                                                                   else []))
    return result


def starts_python(command):
    import re
    return bool(re.search(r"(?i)(?:^|[\s;&|(\"'/\\])(?:py|python[\d.]*w?)(?:\.exe)?(?=[\s\"']|$)|\.pyw?\b", command))


if __name__ == "sitecustomize":
    install()
