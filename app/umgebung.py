"""Python-Umgebung je Projekt (.venv): anlegen, Pakete hinein, Befehle darin ausführen – damit Pakete nicht im Python
des Nutzers landen. Liegt eine Umgebung im Ordner (oder darüber), laufen Befehle, run_python, Tests und
Hintergrund-Prozesse dort automatisch darin („aktiviert“ wie in einer Konsole)."""

import os
import re
import sys
from pathlib import Path

import plattform

NAMES = (".venv", "venv")
PACKAGE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-\[\],<>=!~ ;\"']*$")  # Name mit Version, kein „-…“-Schalter


class UmgebungError(Exception):
    pass


def python(venv: Path) -> Path:
    return venv / ("Scripts/python.exe" if plattform.WINDOWS else "bin/python")


def find(start: Path, roots=()) -> Path | None:
    """Nächste Umgebung in start oder darüber – höchstens bis zum freigegebenen Ordner, in dem start liegt."""
    stops = {Path(r).resolve() for r in roots}
    for d in [start, *start.parents]:
        for name in NAMES:
            v = d / name
            if (v / "pyvenv.cfg").is_file() and python(v).exists():
                return v
        if d in stops:
            break
    return None


def env(venv: Path, base: dict | None = None) -> dict:
    """Umgebungsvariablen wie nach „activate“: Python und pip der Umgebung stehen vorn im PATH."""
    e = dict(os.environ if base is None else base)
    e["PATH"] = str(python(venv).parent) + os.pathsep + e.get("PATH", "")
    e["VIRTUAL_ENV"] = str(venv)
    e.pop("PYTHONHOME", None)
    return e


def base_python() -> str:
    """Python, mit dem die Umgebung angelegt wird (dasselbe wie für run_python)."""
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe" and exe.with_name("python.exe").exists():
        exe = exe.with_name("python.exe")
    return str(exe)


def pip_args(folder: Path, packages) -> list[str]:
    """Paketnamen prüfen; „requirements.txt“ (eine Datei im Ordner) wird zu -r."""
    args = []
    for p in packages or []:
        p = str(p).strip()
        if not p:
            continue
        if p.endswith(".txt"):
            f = (folder / p).resolve()
            if folder.resolve() not in f.parents or not f.is_file():
                raise UmgebungError(f"{p} gibt es im Projektordner nicht.")
            args += ["-r", str(f)]
        elif PACKAGE.match(p):
            args.append(p)
        else:
            raise UmgebungError(f"„{p}“ ist kein gültiger Paketname (z. B. requests oder flask==3.0).")
    return args


def _tail(r, n=25) -> str:
    lines = (r.stdout + r.stderr).decode("utf-8", "replace").replace("\r\n", "\n").strip().splitlines()
    return "\n".join(lines[-n:])


def setup(folder: Path, packages, run) -> str:
    """Umgebung anlegen (falls nötig) und Pakete installieren. run(argv, cwd, timeout, env) wie Agent._run."""
    args = pip_args(folder, packages)
    venv = find(folder, [folder]) or folder / ".venv"
    lines = []
    if not (venv / "pyvenv.cfg").is_file():
        r = run([base_python(), "-m", "venv", str(venv)], folder, 300, None)
        if r.returncode or not python(venv).exists():
            out = _tail(r)
            if "ensurepip" in out or "python3-venv" in out:
                raise UmgebungError("Python kann hier keine Umgebungen anlegen – der Nutzer muss das Paket "
                                    "python3-venv installieren (z. B. sudo apt install python3-venv).")
            raise UmgebungError(f"Die Umgebung ließ sich nicht anlegen:\n{out}")
        lines.append(f"Umgebung angelegt: {venv}")
    else:
        lines.append(f"Umgebung vorhanden: {venv}")
    if args:
        r = run([str(python(venv)), "-m", "pip", "install", "--disable-pip-version-check", *args], folder, 1800,
                env(venv))
        done = [x for x in _tail(r, 60).splitlines() if x.startswith(("Successfully", "Requirement already"))]
        if r.returncode:
            lines.append(f"pip ist fehlgeschlagen (Exit-Code {r.returncode}):\n{_tail(r)}")
        else:
            lines.append("\n".join(done[-5:]) if done else "Pakete installiert.")
    lines.append(f"Python der Umgebung: {python(venv)}. Befehle, run_python, tests_ausfuehren und prozess_starten in "
                 "diesem Ordner nutzen sie von selbst – auch pip install landet dort.")
    return "\n".join(lines)
