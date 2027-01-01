"""Fehlerprotokoll: Was unerwartet schiefgeht, steht mit Fundstelle in DATA_DIR/fehler.log, auch ein Absturz beim
letzten Mal. Es bleibt auf diesem PC. install() schaltet es beim Start ein, vorher schreibt es nichts."""

import atexit
import faulthandler
import platform
import re
import sys
import threading
import time
import traceback
from collections import Counter
from pathlib import Path

import plattform
from i18n import tr

FILE = plattform.DATA_DIR / "fehler.log"
CRASH = plattform.DATA_DIR / "absturz.tmp"  # schreibt Python selbst, während es abstürzt
KEEP = 200_000           # so viele Zeichen früherer Fehler bleiben
MOST, CHARS = 100, 20_000  # verschiedene Fehler je Sitzung, Zeichen je Fehler
REPEATS = (10, 100, 1000)  # kommt derselbe Fehler immer wieder, steht nur noch das im Protokoll
MISTAKES = (ArithmeticError, AssertionError, AttributeError, LookupError, NameError, TypeError)

notify = None  # ruft jeder neue Fehler auf, aus dem Thread, in dem er auftrat
_on = False
_crash = None
_seen: Counter = Counter()
_lock = threading.Lock()


def install():
    global _on
    _on = True
    try:
        plattform.DATA_DIR.mkdir(parents=True, exist_ok=True)
        if FILE.is_file() and FILE.stat().st_size > KEEP:
            FILE.write_text("…" + FILE.read_text("utf-8", "replace")[-KEEP // 2:], "utf-8")
        _watch_crash()
    except OSError:  # Platte voll, schreibgeschützt
        pass
    sys.excepthook, threading.excepthook = _ends, _in_thread


def _watch_crash():
    """Auch ein Absturz von Python selbst hinterlässt etwas. Endet Monhip normal, ist die Datei wieder weg."""
    global _crash
    left = CRASH.read_text("utf-8", "replace").strip() if CRASH.is_file() else ""
    if left:
        _write(f"Beim letzten Mal endete Monhip mit einem Absturz:\n{left[-CHARS:]}")
    _crash = open(CRASH, "w", encoding="utf-8")
    faulthandler.enable(_crash)

    def done():
        faulthandler.disable()
        _crash.close()
        try:
            CRASH.unlink(missing_ok=True)
        except OSError:  # ein Virenscanner liest sie gerade
            pass

    atexit.register(done)


def record(error: BaseException | None):
    """Einen Fehler festhalten, aus jedem Thread."""
    if not _on or error is None:
        return
    text = "".join(traceback.format_exception(error)).strip().replace(str(Path.home()), "~")
    with _lock:
        _seen[text] += 1
        count = _seen[text]
        if count == 1 and len(_seen) <= MOST:
            _write(text if len(text) <= CHARS else f"{text[:CHARS // 2]}\n…\n{text[-CHARS // 2:]}")
        elif count in REPEATS:
            _write(f"Zum {count}. Mal: {text.splitlines()[-1]}")
    if count == 1 and notify:
        notify()


def mistake(error: Exception):
    """Nur festhalten, was nach einem Fehler in Monhip aussieht: Eine fehlende Datei gehört nicht ins Protokoll."""
    if isinstance(error, MISTAKES):
        record(error)


def _write(text: str):
    try:
        with open(FILE, "a", encoding="utf-8", errors="replace") as f:
            f.write(f"== {time.strftime('%d.%m.%Y %H:%M:%S')}, {_about()}\n{text}\n\n")
    except OSError:
        pass


def _about() -> str:
    try:
        version = re.search(r'^VERSION = "(.+?)"', Path(__file__).with_name("monhip.py").read_text("utf-8"), re.M)[1]
    except (OSError, TypeError):
        version = "?"
    return f"Monhip {version}, {platform.system()} {platform.release()}, Python {platform.python_version()}"


# ---------------------------------------------------------------- Woher die Fehler kommen

def from_tk(kind, error, trace):
    """Für root.report_callback_exception"""
    record(error)
    traceback.print_exception(kind, error, trace)


def _in_thread(args):
    if args.exc_type is not SystemExit:
        record(args.exc_value)
        threading.__excepthook__(args)


def _ends(kind, error, trace):
    """Dieser Fehler beendet Monhip, meist schon beim Start. Ohne Meldung sähe der Nutzer gar nichts."""
    sys.__excepthook__(kind, error, trace)
    if issubclass(kind, Exception):
        record(error)
        message(tr('Monhip musste beendet werden:\n{0}\n\nNäheres steht in {1}', f"{kind.__name__}: {error}", FILE))


def message(text: str, ask: bool = False) -> bool:
    """Meldung bzw. Frage, solange es noch kein Fenster von Monhip gibt."""
    from tkinter import TclError, Tk, messagebox
    try:
        root = Tk()
        root.withdraw()
        answer = (messagebox.askyesno if ask else messagebox.showerror)("Monhip", text, parent=root)
        root.destroy()
        return bool(answer)
    except TclError:  # kein Bildschirm
        print(text, file=sys.stderr)
        return False
