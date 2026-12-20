"""Serielle Anschlüsse ansprechen (Werkzeug seriell): Port öffnen, optional Text senden, lesen, wieder schließen.
Windows über die Win32-API (ctypes), Linux und macOS über termios – ohne Zusatzpaket. Der Port bleibt nie offen,
Hochladen (arduino-cli, esptool) geht also jederzeit."""

import os
import re
import stat
import time
from pathlib import Path

import plattform

MAX_READ_MS = 30_000
MAX_WAIT_MS = 10_000
MAX_BYTES = 100_000
POLL = 0.02  # Sekunden zwischen zwei Leseversuchen
NEWLINES = {"LF": b"\n", "CRLF": b"\r\n", "CR": b"\r", "keins": b""}
POSIX_PORT = re.compile(r"^/dev/(tty(USB|ACM|AMA|S|THS|XRUSB|SiLabs)\d+|tty\.[\w.-]+|cu\.[\w.-]+|rfcomm\d+|"
                        r"serial/by-(id|path)/[\w.:+@-]+)$")


class SerialError(Exception):
    pass


def normalize(port: str) -> tuple[str, str]:
    """Eingabe der KI → (Anzeigename, Pfad zum Öffnen). Nur echte serielle Anschlüsse, keine anderen Geräte."""
    port = str(port or "").strip()
    if plattform.WINDOWS:
        m = re.fullmatch(r"(?:\\\\\.\\)?(COM\d{1,3})", port, re.I)
        if not m:
            raise SerialError(f"„{port}“ ist kein serieller Anschluss – erwartet wird z. B. COM3 (siehe geraete_ansehen).")
        name = m.group(1).upper()
        return name, "\\\\.\\" + name
    if not POSIX_PORT.match(port):
        raise SerialError(f"„{port}“ ist kein serieller Anschluss – erwartet wird z. B. /dev/ttyUSB0 oder "
                          "/dev/ttyACM0 (siehe geraete_ansehen).")
    try:
        if not stat.S_ISCHR(os.stat(port).st_mode):
            raise SerialError(f"{port} ist kein Geräteanschluss.")
    except FileNotFoundError:
        raise SerialError(f"{port} gibt es nicht – ist das Gerät angeschlossen? geraete_ansehen zeigt die "
                          "Anschlüsse.") from None
    return port, port


# ---------------------------------------------------------------- Windows

if plattform.WINDOWS:
    import ctypes
    from ctypes import wintypes as wt

    class DCB(ctypes.Structure):
        _fields_ = [("DCBlength", wt.DWORD), ("BaudRate", wt.DWORD),
                    ("fBinary", wt.DWORD, 1), ("fParity", wt.DWORD, 1), ("fOutxCtsFlow", wt.DWORD, 1),
                    ("fOutxDsrFlow", wt.DWORD, 1), ("fDtrControl", wt.DWORD, 2), ("fDsrSensitivity", wt.DWORD, 1),
                    ("fTXContinueOnXoff", wt.DWORD, 1), ("fOutX", wt.DWORD, 1), ("fInX", wt.DWORD, 1),
                    ("fErrorChar", wt.DWORD, 1), ("fNull", wt.DWORD, 1), ("fRtsControl", wt.DWORD, 2),
                    ("fAbortOnError", wt.DWORD, 1), ("fDummy2", wt.DWORD, 17),
                    ("wReserved", wt.WORD), ("XonLim", wt.WORD), ("XoffLim", wt.WORD), ("ByteSize", wt.BYTE),
                    ("Parity", wt.BYTE), ("StopBits", wt.BYTE), ("XonChar", ctypes.c_char),
                    ("XoffChar", ctypes.c_char), ("ErrorChar", ctypes.c_char), ("EofChar", ctypes.c_char),
                    ("EvtChar", ctypes.c_char), ("wReserved1", wt.WORD)]

    class COMMTIMEOUTS(ctypes.Structure):
        _fields_ = [(n, wt.DWORD) for n in ("ReadIntervalTimeout", "ReadTotalTimeoutMultiplier",
                                             "ReadTotalTimeoutConstant", "WriteTotalTimeoutMultiplier",
                                             "WriteTotalTimeoutConstant")]

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.CreateFileW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, wt.LPVOID, wt.DWORD, wt.DWORD, wt.HANDLE]
    _k32.CreateFileW.restype = wt.HANDLE
    for _f, _a in (("GetCommState", [wt.HANDLE, ctypes.POINTER(DCB)]),
                   ("SetCommState", [wt.HANDLE, ctypes.POINTER(DCB)]),
                   ("SetCommTimeouts", [wt.HANDLE, ctypes.POINTER(COMMTIMEOUTS)]),
                   ("ReadFile", [wt.HANDLE, wt.LPVOID, wt.DWORD, ctypes.POINTER(wt.DWORD), wt.LPVOID]),
                   ("WriteFile", [wt.HANDLE, wt.LPCVOID, wt.DWORD, ctypes.POINTER(wt.DWORD), wt.LPVOID]),
                   ("PurgeComm", [wt.HANDLE, wt.DWORD]), ("CloseHandle", [wt.HANDLE])):
        getattr(_k32, _f).argtypes = _a
        getattr(_k32, _f).restype = wt.BOOL
    _INVALID = wt.HANDLE(-1).value


class Port:
    """Geöffneter Anschluss: 8 Datenbits, keine Parität, 1 Stoppbit, ohne Flusskontrolle; DTR/RTS an (wie
    Arduino-IDE und pyserial)."""

    def __init__(self, path: str, baud: int):
        self.path, self.baud = path, baud
        if plattform.WINDOWS:
            self._open_windows()
        else:
            self._open_posix()

    # ---- Windows

    def _open_windows(self):
        h = _k32.CreateFileW(self.path, 0xC0000000, 0, None, 3, 0, None)  # lesen + schreiben, exklusiv, vorhanden
        if h in (None, _INVALID):
            err = ctypes.get_last_error()
            name = self.path.rsplit("\\", 1)[-1]
            if err == 2:
                raise SerialError(f"{name} gibt es nicht – ist das Gerät angeschlossen? geraete_ansehen zeigt die "
                                  "Anschlüsse.")
            if err == 5:
                raise SerialError(f"{name} ist belegt – ein anderes Programm (z. B. der serielle Monitor der "
                                  "Arduino-IDE) hat ihn offen.")
            raise SerialError(f"{name} lässt sich nicht öffnen (Windows-Fehler {err}).")
        self.h = h
        try:
            dcb = DCB()
            dcb.DCBlength = ctypes.sizeof(DCB)
            if not _k32.GetCommState(h, ctypes.byref(dcb)):
                raise SerialError(f"Der Anschluss antwortet nicht (Windows-Fehler {ctypes.get_last_error()}).")
            dcb.BaudRate, dcb.ByteSize, dcb.Parity, dcb.StopBits = self.baud, 8, 0, 0
            dcb.fBinary, dcb.fParity, dcb.fOutxCtsFlow, dcb.fOutxDsrFlow = 1, 0, 0, 0
            dcb.fDtrControl, dcb.fRtsControl, dcb.fOutX, dcb.fInX, dcb.fAbortOnError = 1, 1, 0, 0, 0
            if not _k32.SetCommState(h, ctypes.byref(dcb)):
                raise SerialError(f"{self.baud} Baud gehen an diesem Anschluss nicht.")
            t = COMMTIMEOUTS(0xFFFFFFFF, 0, 0, 0, 2000)  # lesen kehrt sofort zurück, schreiben höchstens 2 s
            _k32.SetCommTimeouts(h, ctypes.byref(t))
            _k32.PurgeComm(h, 0x0008)  # alte Eingabe verwerfen (PURGE_RXCLEAR)
        except BaseException:
            _k32.CloseHandle(h)
            raise

    # ---- Linux, macOS

    def _open_posix(self):
        import termios
        try:
            fd = os.open(self.path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        except PermissionError:
            from geraete import _group_hint
            raise SerialError(f"Kein Zugriff auf {self.path}" + (_group_hint(Path(self.path)) or ".")) from None
        except OSError as e:
            raise SerialError(f"{self.path} lässt sich nicht öffnen: {e.strerror}") from None
        self.fd = fd
        try:
            a = termios.tcgetattr(fd)
            a[0] &= ~(termios.IGNBRK | termios.BRKINT | termios.PARMRK | termios.ISTRIP | termios.INLCR |
                      termios.IGNCR | termios.ICRNL | termios.IXON | termios.IXOFF | getattr(termios, "IXANY", 0))
            a[1] &= ~termios.OPOST
            a[2] &= ~(termios.CSIZE | termios.PARENB | termios.CSTOPB | getattr(termios, "CRTSCTS", 0))
            a[2] |= termios.CS8 | termios.CLOCAL | termios.CREAD
            a[3] &= ~(termios.ECHO | termios.ECHONL | termios.ICANON | termios.ISIG | termios.IEXTEN)
            a[6][termios.VMIN], a[6][termios.VTIME] = 0, 0
            speed = getattr(termios, f"B{self.baud}", None)
            if speed is not None:
                a[4] = a[5] = speed
            termios.tcsetattr(fd, termios.TCSANOW, a)
            if speed is None:
                _custom_baud(fd, self.baud)
            termios.tcflush(fd, termios.TCIFLUSH)
        except BaseException:
            os.close(fd)
            raise

    # ---- gemeinsam

    def read(self) -> bytes:
        if plattform.WINDOWS:
            buf, n = ctypes.create_string_buffer(4096), wt.DWORD()
            if not _k32.ReadFile(self.h, buf, 4096, ctypes.byref(n), None):
                raise SerialError(f"Lesen fehlgeschlagen (Windows-Fehler {ctypes.get_last_error()}) – Gerät getrennt?")
            return buf.raw[:n.value]
        try:
            return os.read(self.fd, 4096)
        except BlockingIOError:
            return b""
        except OSError as e:
            raise SerialError(f"Lesen fehlgeschlagen: {e.strerror} – Gerät getrennt?") from None

    def write(self, data: bytes):
        if plattform.WINDOWS:
            n = wt.DWORD()
            if not _k32.WriteFile(self.h, data, len(data), ctypes.byref(n), None) or n.value != len(data):
                raise SerialError("Senden fehlgeschlagen – das Gerät nimmt nichts an.")
            return
        import select
        view, deadline = memoryview(data), time.monotonic() + 2
        while view:
            if not select.select([], [self.fd], [], 0.1)[1]:
                if time.monotonic() > deadline:
                    raise SerialError("Senden fehlgeschlagen – das Gerät nimmt nichts an.")
                continue
            view = view[os.write(self.fd, view):]

    def close(self):
        if plattform.WINDOWS:
            _k32.CloseHandle(self.h)
        else:
            os.close(self.fd)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def _custom_baud(fd: int, baud: int):
    """Baudrate ohne eigene termios-Konstante (z. B. 250000 bei 3D-Druckern) – wie pyserial."""
    import array
    import fcntl
    if plattform.MAC:
        fcntl.ioctl(fd, 0x80045402, array.array("i", [baud]))  # IOSSIOSPEED
        return
    buf = array.array("i", [0] * 64)
    fcntl.ioctl(fd, 0x802C542A, buf)  # TCGETS2
    buf[2] = (buf[2] & ~0o010017) | 0o010000  # CBAUD weg, BOTHER
    buf[9] = buf[10] = baud  # c_ispeed, c_ospeed
    fcntl.ioctl(fd, 0x402C542B, buf)  # TCSETS2


def show(data: bytes) -> str:
    """Empfangenes als Text – bei Binärdaten als Hex."""
    if not data:
        return ""
    text = data.decode("utf-8", "replace")
    odd = sum(1 for c in text if c == "�" or (ord(c) < 32 and c not in "\r\n\t"))
    if odd > max(2, len(text) // 10):
        return "(Binärdaten, hexadezimal)\n" + data[:4000].hex(" ") + (" …" if len(data) > 4000 else "")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def talk(port: str, baud: int = 9600, send: str | None = None, newline: str = "LF", read_ms: int = 2000,
         wait_ms: int | None = None, stop=None, opener=Port) -> str:
    """Port öffnen, ggf. warten (Neustart beim Öffnen), senden, lesen, schließen → Bericht für die KI."""
    name, path = normalize(port)
    baud = int(baud or 9600)
    if not 50 <= baud <= 4_000_000:
        raise SerialError(f"{baud} Baud ist keine gültige Baudrate (üblich: 9600 oder 115200).")
    read_ms = max(0, min(int(read_ms if read_ms is not None else 2000), MAX_READ_MS))
    wait_ms = max(0, min(int(wait_ms if wait_ms is not None else (1500 if send else 0)), MAX_WAIT_MS))
    if newline not in NEWLINES:
        newline = "LF"
    got, before = bytearray(), b""

    def collect(ms):
        end = time.monotonic() + ms / 1000
        while time.monotonic() < end and len(got) < MAX_BYTES:
            if stop is not None and stop.is_set():
                return False
            chunk = p.read()
            if chunk:
                got.extend(chunk)
            else:
                time.sleep(POLL)
        return True

    stopped = False
    with opener(path, baud) as p:
        if wait_ms:
            stopped = not collect(wait_ms)
            before, got[:] = bytes(got), b""
        if send and not stopped:
            p.write(send.encode("utf-8") + NEWLINES[newline])
        if not stopped:
            stopped = not collect(read_ms)
    head = f"{name} mit {baud} Baud" + (f", gesendet: {send!r} + {newline}" if send else ", nur gelesen")
    parts = [head]
    if before:
        parts.append(f"Vor dem Senden ({len(before)} Bytes):\n{show(before)}")
    if got:
        parts.append(f"Empfangen ({len(got)} Bytes):\n{show(bytes(got))}"
                     + ("\n…(abgeschnitten)" if len(got) >= MAX_BYTES else ""))
    elif not before:
        parts.append(f"Nichts empfangen ({read_ms} ms gelesen). Stimmt die Baudrate? Manche Geräte antworten erst "
                     "auf ein Zeilenende oder schicken nur nach einem Neustart etwas.")
    if stopped:
        parts.append("(Vom Nutzer gestoppt.)")
    return "\n".join(parts)
