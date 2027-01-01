"""Nur ein Monhip je Datenordner: Zwei überschrieben sich gegenseitig die Einstellungen. Das erste hält einen benannten
Anschluss, der mit seinem Prozess verschwindet; jedes weitere bittet es darüber, sein Fenster zu zeigen, und endet."""

import getpass
import hashlib
import os
import tempfile
import threading
import time
from multiprocessing.connection import Client, Listener

import plattform
import protokoll
from i18n import tr

WAIT = 20  # Sekunden für ein Monhip, das gerade startet oder endet
SHOWN = b"da"

_listener: Listener | None = None


def address() -> str:
    name = "monhip-" + hashlib.sha256(f"{getpass.getuser()}|{plattform.DATA_DIR}".encode()).hexdigest()[:16]
    if plattform.WINDOWS:
        return rf"\\.\pipe\{name}"
    return "\0" + name if plattform.LINUX else os.path.join(tempfile.gettempdir(), name)


def first() -> bool:
    """Darf dieses Monhip starten? Sonst ist das Fenster des anderen jetzt vorn."""
    global _listener
    name, end, missing = address(), time.monotonic() + WAIT, 0
    while time.monotonic() < end:
        try:
            _listener = Listener(name)
            return True
        except OSError:  # gibt es schon
            pass
        try:
            if _show_other(name, end - time.monotonic()):
                return False
        except (FileNotFoundError, ConnectionRefusedError):
            if plattform.MAC and os.path.exists(name):  # blieb nach einem Absturz liegen
                os.unlink(name)
            missing += 1
            if missing > 5:  # hier geht es nicht: lieber ohne diesen Schutz starten
                return True
        except (OSError, EOFError):  # endet gerade
            pass
        time.sleep(0.2)
    return protokoll.message(tr('Monhip läuft schon, antwortet aber nicht. Trotzdem noch einmal öffnen? Dann gelten danach '
                                'die Einstellungen des Fensters, das du zuletzt schließt.'), ask=True)


def _show_other(name: str, timeout: float) -> bool:
    if plattform.WINDOWS:
        import ctypes
        ctypes.windll.user32.AllowSetForegroundWindow(-1)  # sonst blinkte das andere nur in der Taskleiste
    with Client(name) as other:
        return other.poll(max(0.0, timeout)) and other.recv_bytes(16) == SHOWN


def listen(show):
    """Ab jetzt auf weitere Starts antworten. show(done) zeigt das Fenster und ruft dann done auf."""
    def answer():
        while True:
            try:
                with _listener.accept() as other:
                    done = threading.Event()
                    show(done.set)
                    if done.wait(WAIT):
                        other.send_bytes(SHOWN)
            except (OSError, EOFError):  # der andere ist schon wieder weg
                time.sleep(0.1)

    if _listener:
        threading.Thread(target=answer, daemon=True).start()
