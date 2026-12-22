"""Drag & Drop und Zwischenablage (Dateien, Text, Bilder) – unter Windows über ctypes (läuft auch im Werkzeug-Thread), unter
Linux mit tkdnd (falls installiert) bzw. Tk, wl-paste/wl-copy oder xclip."""

import ctypes
import os
import subprocess
import sys
import time
import tkinter as tk
import urllib.parse
from pathlib import Path

import gdiplus
import plattform

WM_DROPFILES = 0x0233
CF_BITMAP = 2
CF_DIB = 8
CF_UNICODETEXT = 13
CF_HDROP = 15
GWLP_WNDPROC = -4

if sys.platform == "win32":
    from ctypes import wintypes

    HWND, UINT, INT, PTR, LRESULT = wintypes.HWND, wintypes.UINT, ctypes.c_int, ctypes.c_void_p, ctypes.c_ssize_t
    MESSAGE = [HWND, UINT, wintypes.WPARAM, wintypes.LPARAM]
    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, *MESSAGE)
    user32, shell32, kernel32 = (ctypes.WinDLL(name) for name in ("user32", "shell32", "kernel32"))
    for _fn, _args, _res in (  # Typen festlegen – sonst schneidet ctypes 64-Bit-Zeiger auf int ab
            (user32.SetWindowLongPtrW, [HWND, INT, PTR], PTR), (user32.CallWindowProcW, [PTR, *MESSAGE], LRESULT),
            (user32.OpenClipboard, [HWND], INT), (user32.IsClipboardFormatAvailable, [UINT], INT),
            (user32.GetClipboardData, [UINT], PTR), (user32.SetClipboardData, [UINT, PTR], PTR),
            (user32.RegisterClipboardFormatW, [wintypes.LPCWSTR], UINT), (user32.DestroyWindow, [HWND], INT),
            (user32.CreateWindowExW, [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, INT, INT, INT,
                                      INT, HWND, PTR, PTR, PTR], HWND),
            (shell32.DragQueryFileW, [PTR, UINT, ctypes.c_wchar_p, UINT], UINT), (shell32.DragFinish, [PTR], None),
            (shell32.DragAcceptFiles, [HWND, INT], None), (kernel32.GlobalAlloc, [UINT, ctypes.c_size_t], PTR),
            (kernel32.GlobalLock, [PTR], PTR), (kernel32.GlobalUnlock, [PTR], INT), (kernel32.GlobalFree, [PTR], PTR)):
        _fn.argtypes, _fn.restype = _args, _res


def _query_files(hdrop) -> list[str]:
    files = []
    for i in range(shell32.DragQueryFileW(hdrop, 0xFFFFFFFF, None, 0)):
        n = shell32.DragQueryFileW(hdrop, i, None, 0)
        buf = ctypes.create_unicode_buffer(n + 1)
        shell32.DragQueryFileW(hdrop, i, buf, n + 1)
        files.append(buf.value)
    return files


def enable_drop(window: tk.Misc, callback) -> bool:
    """Erlaubt das Ablegen von Dateien auf window. callback(liste_von_pfaden) läuft im Tk-Thread."""
    if sys.platform != "win32":
        return _enable_drop_tkdnd(window, callback)
    try:
        window.update_idletasks()
        hwnd = window.winfo_id()
        old = None
        dropped: list[list[str]] = []

        def proc(h, msg, wparam, lparam):
            if msg == WM_DROPFILES:
                # Hier KEIN Tkinter aufrufen (PyEval_RestoreThread) – poll() übernimmt.
                try:
                    dropped.append(_query_files(ctypes.c_void_p(wparam)))
                except Exception:
                    pass
                finally:
                    shell32.DragFinish(ctypes.c_void_p(wparam))
                return 0
            return user32.CallWindowProcW(old, h, msg, wparam, lparam)

        def poll():
            while dropped:
                callback(dropped.pop(0))
            window.after(100, poll)

        new_proc = WNDPROC(proc)
        old = user32.SetWindowLongPtrW(hwnd, GWLP_WNDPROC, ctypes.cast(new_proc, ctypes.c_void_p))
        if not old:
            return False
        window._filedrop_proc = new_proc  # Verweis halten, sonst räumt Python die Rückruffunktion weg
        shell32.DragAcceptFiles(hwnd, True)
        poll()
        return True
    except Exception:
        return False


def clipboard_files(widget: tk.Misc | None = None) -> list[str]:
    """Im Dateimanager kopierte Dateien aus der Zwischenablage (leer, wenn keine). widget: nur unter Linux im
    Tk-Thread."""
    if sys.platform != "win32":
        return _linux_files(widget)
    if not user32.IsClipboardFormatAvailable(CF_HDROP):
        return []
    if not user32.OpenClipboard(None):
        return []
    try:
        handle = user32.GetClipboardData(CF_HDROP)
        return _query_files(ctypes.c_void_p(handle)) if handle else []
    finally:
        user32.CloseClipboard()


def clipboard_has_image(widget: tk.Misc | None = None) -> bool:
    """Liegt ein Bild ohne Text in der Zwischenablage (z. B. Screenshot)? Mit Text (Excel, Word) wird normal
    eingefügt."""
    if sys.platform != "win32":
        targets = _targets(widget)
        return any(t.startswith("image/") for t in targets) and not any(t in TEXT_TARGETS for t in targets)
    return bool(user32.IsClipboardFormatAvailable(CF_DIB)) and not user32.IsClipboardFormatAvailable(CF_UNICODETEXT)


def _open_clipboard(hwnd=None) -> bool:
    """Ein anderes Programm kann die Zwischenablage gerade offen haben – dann kurz warten."""
    for _ in range(20):
        if user32.OpenClipboard(hwnd):
            return True
        time.sleep(0.05)
    return False


def clipboard_text() -> str | None:
    """Text aus der Zwischenablage (None: kein Text oder nicht lesbar)."""
    if sys.platform != "win32":
        data = _read("text/plain;charset=utf-8") or _read("UTF8_STRING") or _read(None)
        return data.decode("utf-8", "replace") if data else None
    if not user32.IsClipboardFormatAvailable(CF_UNICODETEXT) or not _open_clipboard():
        return None
    try:
        handle = user32.GetClipboardData(CF_UNICODETEXT)
        ptr = kernel32.GlobalLock(handle) if handle else None
        if not ptr:
            return None
        try:
            return ctypes.wstring_at(ptr).replace("\r\n", "\n")
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()


def clipboard_image(target: Path) -> bool:
    """Bild aus der Zwischenablage als PNG nach target. Nicht im Tk-Thread aufrufen."""
    if sys.platform != "win32":
        data = _read("image/png")
        if not data or not data.startswith(b"\x89PNG"):
            return False
        target.write_bytes(data)
        return True
    if not _open_clipboard():
        return False
    try:
        bitmap = user32.GetClipboardData(CF_BITMAP)
        if bitmap:
            gdiplus.save_bitmap(bitmap, target)
        return bool(bitmap)
    finally:
        user32.CloseClipboard()


def _set_clipboard(formats: dict[int, bytes]):
    """Windows: Inhalt in mehreren Formaten ablegen – ein unsichtbares Fenster ist der Besitzer (ohne scheitert
    SetClipboardData)."""
    hwnd = user32.CreateWindowExW(0, "STATIC", None, 0, 0, 0, 0, 0, None, None, None, None)
    try:
        if not _open_clipboard(hwnd):
            raise OSError("Die Zwischenablage ist gerade von einem anderen Programm belegt.")
        try:
            user32.EmptyClipboard()
            for kind, data in formats.items():
                mem = kernel32.GlobalAlloc(0x0002, len(data))  # GMEM_MOVEABLE
                ctypes.memmove(kernel32.GlobalLock(mem), data, len(data))
                kernel32.GlobalUnlock(mem)
                if not user32.SetClipboardData(kind, mem):  # danach gehört der Speicher Windows
                    kernel32.GlobalFree(mem)
                    raise OSError("Der Inhalt konnte nicht in die Zwischenablage gelegt werden.")
        finally:
            user32.CloseClipboard()
    finally:
        user32.DestroyWindow(hwnd)


def set_clipboard_text(text: str):
    if sys.platform != "win32":
        _write(text.encode("utf-8"))
        return
    lines = text.replace("\r\n", "\n").replace("\n", "\r\n")  # Windows-Zeilenenden
    _set_clipboard({CF_UNICODETEXT: (lines + "\0").encode("utf-16-le", "surrogatepass")})


def set_clipboard_image(png: Path, bmp: Path):
    """bmp: dasselbe Bild für Windows, wo viele Programme nur dieses Format lesen."""
    if sys.platform == "win32":
        _set_clipboard({CF_DIB: bmp.read_bytes()[14:],  # ohne Dateikopf
                        user32.RegisterClipboardFormatW("PNG"): png.read_bytes()})
    elif plattform.MAC:  # der Pfad als Argument, nie im Skripttext
        script = ("on run argv", "set the clipboard to (read (POSIX file (item 1 of argv)) as «class PNGf»)", "end run")
        r = subprocess.run(["osascript", *(a for line in script for a in ("-e", line)), str(png)],
                           capture_output=True, stdin=subprocess.DEVNULL, timeout=30)
        if r.returncode:
            raise OSError("Das Bild konnte nicht in die Zwischenablage gelegt werden.")
    else:
        _write(png.read_bytes(), "image/png")


# ---------------------------------------------------------------- Linux

TEXT_TARGETS = {"UTF8_STRING", "STRING", "TEXT", "text/plain", "text/plain;charset=utf-8"}
FILE_TARGETS = ("text/uri-list", "x-special/gnome-copied-files")


def _enable_drop_tkdnd(window: tk.Misc, callback) -> bool:
    """Drag & Drop über tkdnd: abgelegte Dateien kommen als Tcl-Liste von Pfaden (%D)."""
    try:
        window.tk.call("package", "require", "tkdnd")

        def dropped(data):
            files = [f for f in window.tk.splitlist(data) if f]
            if files:
                window.after_idle(callback, files)
            return "copy"

        command = window.register(dropped)
        window.tk.call("tkdnd::drop_target", "register", window._w, "DND_Files")
        window.tk.call("bind", window._w, "<<Drop:DND_Files>>", f"{command} %D")
        return True
    except tk.TclError:
        return False


def _tool(write: bool = False) -> list[str] | None:
    """Programm für die Zwischenablage: Wayland wl-paste/wl-copy, sonst xclip; macOS pbcopy/pbpaste (nur Text)."""
    if plattform.MAC:
        return ["pbcopy"] if write else ["pbpaste"]
    if plattform.WAYLAND and plattform.which("wl-copy" if write else "wl-paste"):
        return ["wl-copy"] if write else ["wl-paste", "--no-newline"]
    if plattform.which("xclip"):
        return ["xclip", "-selection", "clipboard", "-i" if write else "-o"]
    return None


def _read(target: str | None) -> bytes | None:
    """Inhalt der Zwischenablage in einem Format (None: Text) – nie im Tk-Thread aufrufen."""
    tool = _tool()
    if not tool:
        return None
    if tool[0] == "pbpaste":  # macOS: pbpaste kennt nur Text
        if target and not target.startswith("text/plain") and target != "UTF8_STRING":
            return None
    elif target:
        tool += ["--type", target] if tool[0] == "wl-paste" else ["-t", target]
    try:
        r = subprocess.run(tool, capture_output=True, stdin=subprocess.DEVNULL, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout if r.returncode == 0 and r.stdout else None


def _write(data: bytes, kind: str = ""):
    """Linux, macOS: Text oder (mit kind) ein anderes Format in die Zwischenablage legen."""
    tool = _tool(write=True)
    if not tool:
        raise OSError("wl-copy oder xclip fehlt – bitte installieren (Paket wl-clipboard bzw. xclip).")
    if kind:
        tool += ["--type" if tool[0] == "wl-copy" else "-t", kind]
    try:  # beide bleiben im Hintergrund, bis jemand anderes kopiert – nicht auf sie warten
        subprocess.run(tool, input=data, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
    except subprocess.SubprocessError as e:
        raise OSError("Der Inhalt konnte nicht in die Zwischenablage gelegt werden.") from e


def _targets(widget: tk.Misc | None) -> list[str]:
    """Formate, die gerade in der Zwischenablage liegen."""
    if widget is not None:
        try:
            return list(widget.tk.splitlist(widget.clipboard_get(type="TARGETS")))
        except tk.TclError:
            return []
    tool = _tool()
    if not tool or tool[0] == "pbpaste":  # pbpaste kann die Formate nicht auflisten
        return []
    args = ["wl-paste", "--list-types"] if tool[0] == "wl-paste" else tool + ["-t", "TARGETS"]
    try:
        r = subprocess.run(args, capture_output=True, stdin=subprocess.DEVNULL, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return []
    return r.stdout.decode("utf-8", "replace").split() if r.returncode == 0 else []


def _tk_text(value: str) -> str:
    """Tk gibt Formate, die es nicht als Text kennt (text/uri-list …), als Bytes in Hex aus: „0x66 0x69 …“."""
    parts = value.split()
    if parts and all(p.startswith("0x") for p in parts):
        try:
            return bytes(int(p, 16) for p in parts).decode("utf-8", "replace")
        except ValueError:
            pass
    return value


def parse_uri_list(text: str) -> list[str]:
    """file://-Adressen (text/uri-list, GNOME mit „copy“/„cut“ davor) → vorhandene Pfade."""
    files = []
    for line in text.replace("\r", "\n").split("\n"):
        line = line.strip()
        if line.startswith("file://"):
            path = urllib.parse.unquote(urllib.parse.urlparse(line).path)
            if path and os.path.exists(path):
                files.append(path)
    return files


def _linux_files(widget: tk.Misc | None) -> list[str]:
    targets = _targets(widget)
    for target in FILE_TARGETS:
        if target not in targets:
            continue
        if widget is not None:
            try:
                text = _tk_text(widget.clipboard_get(type=target))
            except tk.TclError:
                continue
        else:
            data = _read(target)
            text = data.decode("utf-8", "replace") if data else ""
        files = parse_uri_list(text)
        if files:
            return files
    return []

