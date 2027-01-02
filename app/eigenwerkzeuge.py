"""Eigene Werkzeuge: kleine Python-Funktionen, die sich das Modell schreibt (eigenes_werkzeug) und der Nutzer freigibt. Je
Werkzeug eine Datei DIR/<name>.py mit der Funktion werkzeug(…), dazu Beschreibung und Schalter in DIR/werkzeuge.json. Welche
Argumente es hat, steht in der Funktion selbst. Ausgeführt werden sie in einem eigenen Prozess (command). Ändert sich der
Code nach der Freigabe, braucht er eine neue."""

import ast
import hashlib
import json
import re
import threading
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path

import plattform
from fehler import ToolError

DIR = plattform.DATA_DIR / "werkzeuge"
PREFIX = "eigen_"       # so heißen sie fürs Modell
NAME = re.compile(r"[a-z][a-z0-9_]{2,39}")
MAX_CODE = 30_000
MAX_DESCRIPTION = 500
MAX_ACTIVE = 20         # jedes kostet in jedem neuen Chat Kontext
TIMEOUT = 600
_TYPES = {"str": "string", "int": "integer", "float": "number", "bool": "boolean", "list": "array", "dict": "object",
          "tuple": "array"}
_TYPE_NAMES = {"string": "Text", "integer": "ganze Zahl", "number": "Zahl", "boolean": "ja/nein", "array": "Liste",
               "object": "Objekt"}
# Argumente aus einer Datei: Eine Befehlszeile wäre unter Windows bei 32.000 Zeichen zu Ende
RUNNER = """import importlib.util as _u, json as _j, sys as _s
_path, _args = _s.argv[1:3]
_s.argv = [_path]
_spec = _u.spec_from_file_location("eigenes_werkzeug", _path)
_module = _u.module_from_spec(_spec)
_spec.loader.exec_module(_module)
with open(_args, encoding="utf-8") as _f:
    _args = _j.load(_f)
_result = _module.werkzeug(**_args)
if _result is not None:
    print(_result if isinstance(_result, str) else _j.dumps(_result, ensure_ascii=False, indent=1, default=str))
"""
_lock = threading.Lock()


@dataclass(frozen=True)
class Own:
    name: str
    description: str
    code: str
    active: bool = True
    ask: bool = True         # vor jedem Ausführen fragen (wie run_python)
    changed: bool = False    # der Code ist nicht mehr der freigegebene
    made: tuple[str, str] = ("", "")    # (Zeitpunkt, Modell); leer: aus der Zeit vor v0.2.1
    edited: tuple[str, str] = ("", "")  # ebenso die letzte Änderung durch ein Modell

    @property
    def tool(self) -> str:
        return PREFIX + self.name

    @property
    def path(self) -> Path:
        return DIR / f"{self.name}.py"


# ---------------------------------------------------------------- Speichern

def _digest(code: str) -> str:
    return hashlib.sha256(code.encode("utf-8")).hexdigest()


def _index() -> dict:
    try:
        data = json.loads((DIR / "werkzeuge.json").read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_index(data: dict):
    plattform.write_file(DIR / "werkzeuge.json", json.dumps(data, ensure_ascii=False, indent=2))


def _stamp(value) -> tuple[str, str]:
    return (str(value[0]), str(value[1])) if isinstance(value, list) and len(value) == 2 else ("", "")


def items() -> list[Own]:
    """Alle gespeicherten Werkzeuge, nach Namen sortiert."""
    found = []
    for name, e in sorted(_index().items()):
        if not (NAME.fullmatch(name) and isinstance(e, dict)):
            continue
        try:
            code = (DIR / f"{name}.py").read_text(encoding="utf-8")
        except (OSError, ValueError):
            continue
        found.append(Own(name, str(e.get("beschreibung") or ""), code, bool(e.get("aktiv", True)),
                         bool(e.get("fragen", True)), e.get("freigabe") != _digest(code),
                         _stamp(e.get("erstellt")), _stamp(e.get("geaendert"))))
    return found


def active(names: list[str] | None = None) -> list[Own]:
    """Eingeschaltete Werkzeuge; names: nur diese (ein Chat behält die, mit denen er begonnen hat)."""
    out = []
    for own in items():
        if own.active and (names is None or own.name in names):
            try:
                parameters(own.code)
            except ToolError:  # von Hand kaputt geändert
                continue
            out.append(own)
    return out[:MAX_ACTIVE]


def get(name: str) -> Own:
    name = str(name or "").strip().removeprefix(PREFIX)
    own = next((o for o in items() if o.name == name), None)
    if own is None:
        raise ToolError(f"Ein eigenes Werkzeug '{name}' gibt es nicht.\n{listing()}")
    return own


def save(own: Own):
    """Speichert Code und Schalter; mit changed bleibt der Code ohne Freigabe."""
    with _lock:
        data = _index()
        approved = data.get(own.name, {}).get("freigabe") if own.changed else _digest(own.code)
        if not own.changed:
            plattform.write_file(own.path, own.code)
        data[own.name] = {"beschreibung": own.description, "aktiv": own.active, "fragen": own.ask, "freigabe": approved,
                          "erstellt": own.made, "geaendert": own.edited}
        _write_index(data)


def signed(own: Own, author: str) -> Own:
    """Mit Zeitpunkt und Modell (author): neu geschrieben oder geändert, wenn es das Werkzeug schon gibt."""
    now = (datetime.now().isoformat(timespec="minutes"), author)
    old = next((o for o in items() if o.name == own.name), None)
    return replace(own, made=old.made, edited=now) if old else replace(own, made=now)


def remove(name: str):
    with _lock:
        data = _index()
        data.pop(name, None)
        _write_index(data)
        path = DIR / f"{name}.py"
        if path.is_file():
            plattform.recycle(path)


# ---------------------------------------------------------------- Prüfen und beschreiben

def _type(node: ast.expr | None) -> dict:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):  # "list[str]" als Text
        try:
            node = ast.parse(node.value, mode="eval").body
        except SyntaxError:
            return {}
    if isinstance(node, ast.BinOp):  # str | None
        return _type(node.left) or _type(node.right)
    if isinstance(node, ast.Subscript):
        kind = _type(node.value)
        if kind.get("type") == "array":
            first = node.slice.elts[0] if isinstance(node.slice, ast.Tuple) and node.slice.elts else node.slice
            return {**kind, "items": _type(first) or {"type": "string"}}
        return kind or _type(node.slice)  # Optional[str]
    name = node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute) else ""
    kind = _TYPES.get(name.lower())
    return {"type": kind, "items": {"type": "string"}} if kind == "array" else {"type": kind} if kind else {}


def parameters(code: str) -> dict:
    """JSON-Schema der Argumente aus der Funktion werkzeug(…); ToolError, wenn der Code so nicht geht."""
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError) as e:
        where = f" in Zeile {e.lineno}" if getattr(e, "lineno", None) else ""
        raise ToolError(f"Der Code hat einen Syntaxfehler{where}: {getattr(e, 'msg', e)}") from None
    fn = next((n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "werkzeug"), None)
    if fn is None:
        raise ToolError("Im Code fehlt die Funktion def werkzeug(…) – sie bekommt die Argumente und gibt das Ergebnis als "
                        "Text zurück.")
    a = fn.args
    if a.vararg or a.kwarg or a.posonlyargs:
        raise ToolError("werkzeug(…) braucht benannte Parameter, ohne *args, **kwargs und /.")
    doc = ast.get_docstring(fn) or ""
    defaults = [None] * (len(a.args) - len(a.defaults)) + list(a.defaults) + list(a.kw_defaults)
    props, required = {}, []
    for arg, default in zip(a.args + a.kwonlyargs, defaults):
        prop = _type(arg.annotation) or {"type": "string"}
        hint = re.search(rf"^\s*(?::param\s+)?{re.escape(arg.arg)}\s*(?:\([^)]*\))?\s*[:–-]\s*(\S.*)$", doc, re.M)
        texts = [hint[1].strip()] if hint else []
        if default is None:
            required.append(arg.arg)
        else:
            texts.append(f"Standard: {ast.unparse(default)}")
        props[arg.arg] = {**prop, **({"description": "; ".join(texts)[:300]} if texts else {})}
    return {"type": "object", "properties": props, "required": required}


def schema(own: Own) -> dict:
    return {"type": "function", "function": {"name": own.tool, "description": own.description,
                                             "parameters": parameters(own.code)}}


def draft(name: str, description: str, code: str) -> Own:
    """Neues oder geändertes Werkzeug, geprüft."""
    name = str(name or "").strip().removeprefix(PREFIX)
    if not NAME.fullmatch(name):
        raise ToolError("name: 3–40 Zeichen, nur Kleinbuchstaben, Ziffern und _, z. B. rechnungen_umbenennen.")
    description = " ".join(str(description or "").split())
    code = str(code or "").replace("\r\n", "\n").strip() + "\n"
    if not 10 <= len(description) <= MAX_DESCRIPTION:
        raise ToolError(f"beschreibung: ein bis zwei Sätze (höchstens {MAX_DESCRIPTION} Zeichen) – was es tut und wann man "
                        "es nimmt.")
    if len(code) > MAX_CODE:
        raise ToolError(f"Der Code ist zu lang ({len(code)} Zeichen, höchstens {MAX_CODE}).")
    parameters(code)
    if sum(o.active for o in items() if o.name != name) >= MAX_ACTIVE:
        raise ToolError(f"Es gibt schon {MAX_ACTIVE} eingeschaltete eigene Werkzeuge – erst eines löschen oder ausschalten.")
    return Own(name, description, code)


def check_args(own: Own, args: dict) -> dict:
    wanted = parameters(own.code)
    unknown = [k for k in args if k not in wanted["properties"]]
    missing = [k for k in wanted["required"] if k not in args]
    if unknown or missing:
        raise ToolError("Falsche Argumente: " + "; ".join(
            ([f"unbekannt: {', '.join(unknown)}"] if unknown else []) + ([f"es fehlt: {', '.join(missing)}"] if missing else []))
            + f". Erwartet: {signature(own)}")
    return args


def signature(own: Own) -> str:
    wanted = parameters(own.code)
    return ", ".join(f"{k} ({_TYPE_NAMES.get(p.get('type'), 'Text')}{'' if k in wanted['required'] else ', optional'})"
                     for k, p in wanted["properties"].items()) or "keine"


def listing() -> str:
    found = items()
    if not found:
        return "Noch keine eigenen Werkzeuge."
    return "Eigene Werkzeuge:\n" + "\n".join(f"- {o.name}{'' if o.active else ' (ausgeschaltet)'}: {o.description}" for o in found)


def details(own: Own) -> str:
    return f"{own.name}{'' if own.active else ' (ausgeschaltet)'}\nBeschreibung: {own.description}\nArgumente: {signature(own)}\n\n{own.code}"


def command(python: str, script: Path, args_file: Path) -> list[str]:
    return [python, "-B", "-c", RUNNER, str(script), str(args_file)]
