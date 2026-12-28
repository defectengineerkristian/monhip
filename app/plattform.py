"""Was je Betriebssystem anders ist, an einer Stelle: Prozesse, Dateien öffnen und löschen, Papierkorb, Autostart …"""

import ctypes
import functools
import json
import os
import queue
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
from datetime import datetime
from pathlib import Path

WINDOWS = sys.platform == "win32"
LINUX = sys.platform.startswith("linux")
MAC = sys.platform == "darwin"
NAME = "Windows" if WINDOWS else "macOS" if MAC else "Linux"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
NEW_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
EXE = ".exe" if WINDOWS else ""
CONSOLE_ENCODING = "oem" if WINDOWS else "utf-8"  # „oem“ gibt es nur unter Windows
# Linux: Schrift des Desktops über fontconfig
UI_FONT = "Segoe UI" if WINDOWS else "Helvetica Neue" if MAC else "sans-serif"
MONO_FONT = "Consolas" if WINDOWS else "Menlo" if MAC else "monospace"
LIBRARY_VAR = "DYLD_LIBRARY_PATH" if MAC else "LD_LIBRARY_PATH"
# Homebrew fehlt im PATH, wenn Monhip aus Finder oder Dock startet
MAC_EXTRA_PATH = ("/opt/homebrew/bin", "/usr/local/bin")
SHELL_LABEL = "PowerShell" if WINDOWS else "Bash"
CAN_CONTROL = WINDOWS  # steuerung.py nutzt die Windows-API
WAYLAND = bool(os.environ.get("WAYLAND_DISPLAY")) or os.environ.get("XDG_SESSION_TYPE") == "wayland"
DEVNULL = subprocess.DEVNULL
CODE_DIR = Path(__file__).resolve().parent.parent  # Monhip.pyw und app/


@functools.lru_cache(maxsize=1)
def system_reduces_motion():
    """Bewegungen im System abgestellt?"""
    try:
        if WINDOWS:
            enabled = ctypes.c_int()
            return bool(ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(enabled), 0)
                        and not enabled.value)
        if MAC:
            cmd = ["defaults", "read", "com.apple.universalaccess", "reduceMotion"]
            expected = "1"
        elif os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
            cmd = ["gsettings", "get", "org.gnome.desktop.interface", "enable-animations"]
            expected = "false"
        else:
            return False
        return subprocess.run(cmd, capture_output=True, timeout=1, text=True).stdout.strip() == expected
    except (OSError, subprocess.TimeoutExpired, AttributeError):
        return False


def system_dark() -> bool | None:
    """Ist das System auf dunkel gestellt? None: unbekannt."""
    try:
        if WINDOWS:
            import winreg
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                    r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as key:
                    return not winreg.QueryValueEx(key, "AppsUseLightTheme")[0]
            except FileNotFoundError:  # nie umgestellt
                return False
        if MAC:  # der Wert fehlt, solange macOS hell ist
            r = subprocess.run(["defaults", "read", "-g", "AppleInterfaceStyle"], capture_output=True, timeout=1,
                               text=True)
            return r.stdout.strip() == "Dark"
        if not os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
            return None
        # Portal: 1 = dunkel, 2 = hell, 0 = keine Vorgabe; sonst die Einstellung von GNOME
        r = subprocess.run(["gdbus", "call", "--session", "--timeout", "1", "--dest", "org.freedesktop.portal.Desktop",
                            "--object-path", "/org/freedesktop/portal/desktop", "--method",
                            "org.freedesktop.portal.Settings.Read", "org.freedesktop.appearance", "color-scheme"],
                           capture_output=True, timeout=2, text=True)
        found = re.search(r"uint32 (\d)", r.stdout)
        if found:
            return found.group(1) == "1"
        r = subprocess.run(["gsettings", "get", "org.gnome.desktop.interface", "color-scheme"], capture_output=True,
                           timeout=1, text=True)
        return "dark" in r.stdout if r.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def data_home() -> Path:
    """Ordner für Programmdaten nach XDG."""
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")


def config_home() -> Path:
    """Ordner für Einstellungen nach XDG."""
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")


def _data_dir() -> Path:
    """Datenordner (config.json, modelle/, chats/ …): MONHIP_DATA, sonst neben dem Programm; ist es dort
    schreibgeschützt (Linux-Paket), ~/.local/share/monhip."""
    env = os.environ.get("MONHIP_DATA", "").strip()
    if env:
        return Path(env).expanduser().resolve()
    if not WINDOWS and not os.access(CODE_DIR, os.W_OK):
        return data_home() / "monhip"
    return CODE_DIR


DATA_DIR = _data_dir()


def exe(name: str) -> str:
    """Programmname mit der Endung des Systems."""
    return name + EXE


def which(*names: str) -> str | None:
    """Das erste der Programme, das es gibt."""
    for name in names:
        found = shutil.which(name)
        if not found and MAC:
            found = shutil.which(name, path=os.pathsep.join(MAC_EXTRA_PATH))
        if found:
            return found
    return None


def add_library_dirs(env: dict, dirs: list[str]) -> dict:
    """Bibliotheksordner vor die Suchpfade in env setzen (Windows sucht DLLs selbst neben dem Programm)."""
    if not WINDOWS:
        env[LIBRARY_VAR] = os.pathsep.join(list(dirs) + [p for p in [env.get(LIBRARY_VAR)] if p])
    return env


def library_dirs(exe_dir: Path) -> list[str]:
    """Ordner des Programms und seine Unterordner mit Bibliotheken."""
    dirs = [exe_dir]
    try:
        dirs += sorted(d for d in exe_dir.iterdir() if d.is_dir() and (any(d.glob("*.so*")) or any(d.glob("*.dylib"))))
    except OSError:
        pass
    return [str(d) for d in dirs]


def program_env(exe) -> dict:
    """Umgebung für ein Programm, dessen Bibliotheken neben ihm liegen."""
    folder = Path(exe).parent
    env = os.environ.copy()
    env["PATH"] = os.pathsep.join([str(folder), env.get("PATH", "")])
    return add_library_dirs(env, library_dirs(folder))


def need(*names: str, package: str) -> str:
    """Wie which, mit verständlichem Fehler, wenn keines da ist."""
    found = which(*names)
    if not found:
        raise OSError(f"{' oder '.join(names)} fehlt – bitte installieren (Paket {package}).")
    return found


def own_address(target: str = "") -> str:
    """Eigene IPv4-Adresse in Richtung target (UDP-connect schickt nichts, wählt nur die Netzwerkkarte)."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect((target or "192.0.2.1", 9))
            return s.getsockname()[0]
        except OSError:
            return ""


def memory() -> tuple[int, int]:
    """(Arbeitsspeicher gesamt, davon frei) in Bytes; (0, 0): unbekannt."""
    try:
        if WINDOWS:
            class Status(ctypes.Structure):
                _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
                    (name, ctypes.c_ulonglong) for name in ("total", "free", "page_total", "page_free", "virtual_total",
                                                            "virtual_free", "extended_free")]
            status = Status(length=ctypes.sizeof(Status))
            return (status.total, status.free) if ctypes.windll.kernel32.GlobalMemoryStatusEx(
                ctypes.byref(status)) else (0, 0)
        if MAC:
            total = int(subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, timeout=5).stdout)
            pages = os.sysconf("SC_PAGE_SIZE")
            out = subprocess.run(["vm_stat"], capture_output=True, timeout=5, text=True).stdout
            free = sum(int(n) for n in re.findall(r"Pages (?:free|inactive|speculative):\s+(\d+)", out)) * pages
            return total, free
        found = dict(re.findall(r"^(\w+):\s+(\d+) kB", Path("/proc/meminfo").read_text(), re.M))
        return int(found["MemTotal"]) * 1024, int(found["MemAvailable"]) * 1024
    except (OSError, ValueError, KeyError, AttributeError, subprocess.SubprocessError):
        return 0, 0


def release_memory(proc: subprocess.Popen):
    """Windows: Arbeitsspeicher freigeben, den ein Programm gerade nicht nutzt – bei llama-server die Teile des Modells,
    die inzwischen auf der Grafikkarte liegen. Was es wieder braucht, bekommt es von selbst zurück."""
    if WINDOWS:
        ctypes.windll.psapi.EmptyWorkingSet(ctypes.c_void_p(int(proc._handle)))


# ---------------------------------------------------------------- Prozesse

# PowerShell beendet einfache Anführungszeichen auch an ‘ ’ ‚ ‛
_PS_QUOTES = {ord(c): c * 2 for c in "'\u2018\u2019\u201a\u201b"}


def ps_quote(value) -> str:
    """Wert als PowerShell-Zeichenkette – sonst könnte ein Dateiname wie „x’; Start-Process calc; ’.png“ Code
    ausführen."""
    return "'" + str(value).translate(_PS_QUOTES) + "'"


PS_PREFIX = ("[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
             "$OutputEncoding = [System.Text.Encoding]::UTF8; $ProgressPreference = 'SilentlyContinue'; ")


def output(args, timeout: float = 30) -> str:
    """Ausgabe eines Hilfsprogramms (ohne Fenster, englische Meldungen); leer, wenn es fehlt oder zu lange braucht."""
    try:
        r = subprocess.run(args, capture_output=True, stdin=DEVNULL, timeout=timeout, creationflags=NO_WINDOW,
                           env={**os.environ, "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"})
    except (OSError, subprocess.SubprocessError):
        return ""
    return r.stdout.decode("utf-8", "replace")


def powershell(script: str, timeout: float = 60) -> str:
    """Ausgabe eines PowerShell-Skripts, leer bei Fehlern."""
    return output(["powershell", "-NoProfile", "-NonInteractive", "-Command", PS_PREFIX + script], timeout).strip()


def ps_json(script: str, timeout: float = 60):
    """Ergebnis eines PowerShell-Skripts, das mit ConvertTo-Json endet; None bei Fehlern."""
    try:
        return json.loads(powershell(script, timeout))
    except ValueError:
        return None


def as_list(value) -> list:
    """PowerShell 5 macht aus einer Liste mit einem Eintrag gern ein Objekt."""
    return [] if value is None else value if isinstance(value, list) else [value]


def shell_argv(command: str) -> list[str]:
    """Aufruf für einen Befehl der KI."""
    if WINDOWS:
        return ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command",
                PS_PREFIX + command]
    return [which("bash") or "/bin/sh", "-c", command]


@functools.cache
def _prctl():
    try:
        f = ctypes.CDLL(None, use_errno=True).prctl
        f.argtypes = [ctypes.c_int, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong]
        return f
    except (OSError, AttributeError):
        return None


def _die_with_parent(prctl, parent: int):
    """Im neuen Prozess vor dem Programmstart: endet, sobald Monhip endet (PR_SET_PDEATHSIG = 1)."""
    prctl(1, signal.SIGKILL, 0, 0, 0)
    if os.getppid() != parent:  # Monhip war schon weg
        os._exit(1)


_spawn_jobs: queue.Queue = queue.Queue()
_spawn_thread: threading.Thread | None = None
_spawn_lock = threading.Lock()


def _spawn_loop():
    while True:
        make, box, done = _spawn_jobs.get()
        try:
            box["proc"] = make()
        except BaseException as e:
            box["error"] = e
        finally:
            done.set()


def _spawn(make):
    """make() im dauerhaften Start-Thread ausführen: PR_SET_PDEATHSIG hängt am startenden Thread – aus einem
    Arbeits-Thread endete das Programm mit diesem."""
    global _spawn_thread
    with _spawn_lock:
        if _spawn_thread is None:
            _spawn_thread = threading.Thread(target=_spawn_loop, name="monhip-start", daemon=True)
            _spawn_thread.start()
    if threading.current_thread() is _spawn_thread:
        return make()
    done, box = threading.Event(), {}
    _spawn_jobs.put((make, box, done))
    done.wait()
    if "error" in box:
        raise box["error"]
    return box["proc"]


_job = None  # Windows-Job-Objekt


def _join_job(proc: subprocess.Popen) -> bool:
    """Windows: proc endet mit Monhip, auch bei einem Absturz."""
    global _job
    from ctypes import wintypes

    class BasicLimits(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD)]

    class ExtendedLimits(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", BasicLimits), ("IoInfo", ctypes.c_uint64 * 6),
                    ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateJobObjectW.restype = wintypes.HANDLE
    k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    if _job is None:
        job = k32.CreateJobObjectW(None, None)
        if not job:
            return False
        info = ExtendedLimits()
        info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):  # Extended…Information
            k32.CloseHandle(job)
            return False
        _job = job
    handle = k32.OpenProcess(0x0100 | 0x0001, False, proc.pid)  # PROCESS_SET_QUOTA | PROCESS_TERMINATE
    if not handle:
        return False
    try:
        return bool(k32.AssignProcessToJobObject(_job, handle))
    finally:
        k32.CloseHandle(handle)


def popen(args, *, bound: bool = False, group: bool = False, **kw) -> subprocess.Popen:
    """subprocess.Popen ohne Konsolenfenster. group: eigene Prozessgruppe für kill_tree; bound: endet mit Monhip, auch
    nach einem Absturz (ob das klappt, sagt monhip_bound – unter macOS nicht)."""
    if WINDOWS:
        flags = kw.pop("creationflags", 0) | NO_WINDOW | (NEW_GROUP if group else 0)
        proc = subprocess.Popen(args, creationflags=flags, **kw)
        try:
            proc.monhip_bound = bound and _join_job(proc)
        except (OSError, AttributeError):
            proc.monhip_bound = False
        return proc
    if group:
        kw["start_new_session"] = True
    prctl = _prctl() if bound and LINUX else None
    if prctl:
        kw["preexec_fn"] = functools.partial(_die_with_parent, prctl, os.getpid())
        proc = _spawn(lambda: subprocess.Popen(args, **kw))
    else:
        proc = subprocess.Popen(args, **kw)
    proc.monhip_bound = bool(prctl)
    proc.monhip_group = group
    return proc


def command_line(args) -> str:
    """Aufruf als Zeile fürs Protokoll."""
    return subprocess.list2cmdline(args) if WINDOWS else shlex.join(args)


def end(proc: subprocess.Popen | None, timeout: float = 5):
    """Prozess beenden: erst bitten, nach timeout Sekunden hart."""
    if proc is not None and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout)
        except subprocess.TimeoutExpired:
            proc.kill()


def kill_tree(proc: subprocess.Popen):
    """Prozess samt Unterprozessen beenden."""
    if WINDOWS:
        try:
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True,
                           stdin=DEVNULL, creationflags=NO_WINDOW, timeout=15)
        except (OSError, subprocess.TimeoutExpired):
            pass
    elif getattr(proc, "monhip_group", False):
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
    if proc.poll() is None:
        proc.kill()


def start_detached(cmd: list[str], cwd):
    """Programm starten, das weiterläuft, wenn Monhip endet (Neustart)."""
    if WINDOWS:
        flags = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
        try:  # das Job-Objekt des Startprogramms verlassen, sonst endete es mit
            subprocess.Popen(cmd, cwd=cwd, creationflags=flags | 0x01000000, close_fds=True)  # BREAKAWAY_FROM_JOB
        except OSError:
            subprocess.Popen(cmd, cwd=cwd, creationflags=flags, close_fds=True)
    else:
        subprocess.Popen(cmd, cwd=cwd, close_fds=True, start_new_session=True, stdin=DEVNULL)


# ---------------------------------------------------------------- Dateien öffnen, zeigen, löschen

def open_path(path):
    """Datei oder Ordner öffnen wie mit einem Doppelklick."""
    if WINDOWS:
        os.startfile(path)
        return
    tool = "open" if MAC else need("xdg-open", package="xdg-utils")
    subprocess.Popen([tool, str(path)], stdin=DEVNULL, stdout=DEVNULL, stderr=DEVNULL, start_new_session=True)


def show_in_folder(path):
    """Ordner öffnen und die Datei darin markieren, wo das geht."""
    if WINDOWS:
        subprocess.Popen(f'explorer /select,"{path}"')
        return
    if MAC:
        subprocess.Popen(["open", "-R", str(path)], stdin=DEVNULL, stdout=DEVNULL, stderr=DEVNULL)
        return
    if LINUX and which("dbus-send"):  # Nautilus, Dolphin, Nemo, Caja, Thunar …
        try:
            r = subprocess.run(["dbus-send", "--session", "--print-reply", "--dest=org.freedesktop.FileManager1",
                                "--type=method_call", "/org/freedesktop/FileManager1",
                                "org.freedesktop.FileManager1.ShowItems", f"array:string:{Path(path).resolve().as_uri()}",
                                "string:"], capture_output=True, stdin=DEVNULL, timeout=5)
            if r.returncode == 0:
                return
        except (OSError, subprocess.SubprocessError):
            pass
    open_path(Path(path).parent)


def recycle(p: Path):
    """In den Papierkorb verschieben."""
    if WINDOWS:
        _recycle_windows(p)
        return
    if MAC:
        _recycle_mac(p)
        return
    gio = which("gio")
    if gio:
        try:
            r = subprocess.run([gio, "trash", "--", str(p)], capture_output=True, stdin=DEVNULL, timeout=300)
            if r.returncode == 0 and not os.path.lexists(p):
                return
        except (OSError, subprocess.SubprocessError):
            pass
    trash_home(p)


def _recycle_windows(p: Path):
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", wintypes.LPCWSTR),
                    ("pTo", wintypes.LPCWSTR), ("fFlags", ctypes.c_ushort), ("fAnyOperationsAborted", wintypes.BOOL),
                    ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", wintypes.LPCWSTR)]

    # FO_DELETE; FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI
    op = SHFILEOPSTRUCTW(None, 3, str(p) + "\0", None, 0x40 | 0x10 | 0x4 | 0x400, False, None, None)
    rc = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    if rc or op.fAnyOperationsAborted:
        raise OSError(f"Konnte {p} nicht in den Papierkorb verschieben (Code {rc}).")


# der Pfad kommt als Argument, nie in den Skripttext
_FINDER_TRASH = ("on run argv", 'tell application "Finder" to delete (POSIX file (item 1 of argv) as alias)', "end run")


def _recycle_mac(p: Path):
    """Erst trash (ab macOS 15), dann der Finder, zuletzt selbst nach ~/.Trash."""
    p = Path(os.path.abspath(p))
    if not os.path.lexists(p):
        raise FileNotFoundError(f"{p} gibt es nicht.")
    attempts = []
    tool = which("trash")
    if tool:
        attempts.append([tool, str(p)])
    attempts.append(["osascript", *(arg for line in _FINDER_TRASH for arg in ("-e", line)), str(p)])
    for args in attempts:
        try:
            subprocess.run(args, capture_output=True, stdin=DEVNULL, timeout=60)
        except (OSError, subprocess.SubprocessError):
            continue
        if not os.path.lexists(p):
            return
    trash = Path.home() / ".Trash"
    trash.mkdir(exist_ok=True)
    name, n = p.name, 1
    while os.path.lexists(trash / name):
        n += 1
        name = f"{p.stem} {n}{p.suffix}"
    shutil.move(str(p), str(trash / name))


def trash_home(p: Path, base: Path | None = None):
    """Papierkorb nach freedesktop.org ohne gio."""
    p = Path(os.path.abspath(p))
    if not os.path.lexists(p):
        raise FileNotFoundError(f"{p} gibt es nicht.")
    base = base or data_home() / "Trash"
    files, info = base / "files", base / "info"
    files.mkdir(parents=True, exist_ok=True)
    info.mkdir(parents=True, exist_ok=True)
    name, n = p.name, 1
    while True:  # die exklusiv angelegte Infodatei reserviert den Namen
        try:
            fd = os.open(info / f"{name}.trashinfo", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            if os.path.lexists(files / name):
                os.close(fd)
                (info / f"{name}.trashinfo").unlink()
                raise FileExistsError
            break
        except FileExistsError:
            n += 1
            name = f"{p.stem}.{n}{p.suffix}"
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(f"[Trash Info]\nPath={urllib.parse.quote(str(p))}\n"
                f"DeletionDate={datetime.now():%Y-%m-%dT%H:%M:%S}\n")
    try:
        shutil.move(str(p), str(files / name))
    except BaseException:
        (info / f"{name}.trashinfo").unlink(missing_ok=True)
        raise


def desktop_dir() -> Path:
    """Der Desktop-Ordner (unter Linux aus user-dirs.dirs)."""
    home = Path.home()
    if not WINDOWS:
        try:
            for line in (config_home() / "user-dirs.dirs").read_text(encoding="utf-8").splitlines():
                key, _, value = line.partition("=")
                if key.strip() == "XDG_DESKTOP_DIR":
                    value = value.strip().strip('"').replace("$HOME", str(home))
                    if value and Path(value) != home:
                        return Path(value)
        except OSError:
            pass
    return home / "Desktop"


def write_file(path: Path, data: str | bytes):
    """Datei ganz oder gar nicht ersetzen: nach einem Absturz oder Stromausfall gilt noch die alte Fassung."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    try:
        with open(tmp, "wb") as f:
            f.write(data.encode("utf-8") if isinstance(data, str) else data)
            f.flush()
            os.fsync(f.fileno())
        for wait in (0.05, 0.1, 0.3, None):
            try:
                return tmp.replace(path)
            except PermissionError:  # Windows: ein Virenscanner oder Datenabgleich liest die Datei gerade
                if wait is None:
                    raise PermissionError(f"{path.name} ist vermutlich gerade in einem anderen Programm geöffnet – "
                                          "bitte dort schließen und erneut versuchen.") from None
                time.sleep(wait)
    except OSError:
        tmp.unlink(missing_ok=True)
        raise


# ---------------------------------------------------------------- Schriften

def font_dirs() -> list[Path]:
    """Ordner mit installierten Schriften."""
    if WINDOWS:
        return [Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"]
    home = Path.home()
    dirs = [data_home() / "fonts", home / ".fonts", Path("/usr/local/share/fonts"), Path("/usr/share/fonts")]
    if MAC:
        dirs = [home / "Library" / "Fonts", Path("/Library/Fonts"), Path("/System/Library/Fonts")] + dirs
    return dirs


@functools.cache
def _font_index() -> dict[str, Path]:
    index: dict[str, Path] = {}
    for d in font_dirs():
        for root, _dirs, names in os.walk(d) if d.is_dir() else []:
            for name in names:
                index.setdefault(name.lower(), Path(root) / name)
    return index


def font_file(name: str) -> Path | None:
    """Installierte Schriftdatei nach Dateiname."""
    if WINDOWS:
        p = font_dirs()[0] / name
        return p if p.is_file() else None
    return _font_index().get(name.lower())


# ---------------------------------------------------------------- Wach bleiben, Autostart, Downloads

_awake: subprocess.Popen | bool | None = None


def keep_awake(on: bool):
    """Ruhezustand verhindern, solange on (der Bildschirm darf ausgehen). Nur aus dem Tk-Thread: unter Windows gilt es
    für den setzenden Thread."""
    global _awake
    if bool(on) == bool(_awake):
        return
    if WINDOWS:
        es_continuous, es_system_required = 0x80000000, 0x00000001
        try:
            ctypes.windll.kernel32.SetThreadExecutionState(es_continuous | (es_system_required if on else 0))
            _awake = bool(on)
        except (AttributeError, OSError):
            _awake = None
        return
    if on:
        # caffeinate -w endet spätestens mit Monhip
        args = None
        if MAC and which("caffeinate"):
            args = [which("caffeinate"), "-i", "-w", str(os.getpid())]
        elif which("systemd-inhibit"):
            args = [which("systemd-inhibit"), "--what=sleep", "--who=Monhip", "--why=Monhip arbeitet", "--mode=block",
                    "sleep", "infinity"]
        if args:
            try:
                _awake = popen(args, bound=True, stdin=DEVNULL, stdout=DEVNULL, stderr=DEVNULL)
            except OSError:
                _awake = None
        return
    if isinstance(_awake, subprocess.Popen):
        kill_tree(_awake)
    _awake = None


_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def _autostart_command() -> list[str]:
    """So startet Monhip beim Anmelden."""
    installed = None if WINDOWS else shutil.which("monhip")
    if installed:
        return [installed]
    python = Path(sys.executable)
    if WINDOWS and python.name.lower() == "python.exe" and python.with_name("pythonw.exe").is_file():
        python = python.with_name("pythonw.exe")
    return [str(python), str(CODE_DIR / "Monhip.pyw")]


MAC_AGENT = "de.monhip.autostart"  # LaunchAgent


def _autostart_file() -> Path:
    if MAC:
        return Path.home() / "Library" / "LaunchAgents" / f"{MAC_AGENT}.plist"
    return config_home() / "autostart" / "monhip.desktop"


def autostart_enabled() -> bool:
    if WINDOWS:
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY) as key:
                winreg.QueryValueEx(key, "Monhip")
            return True
        except OSError:
            return False
    return _autostart_file().is_file()


def set_autostart(on: bool):
    """Monhip beim Anmelden dieses Benutzers starten – oder nicht mehr."""
    if WINDOWS:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            if on:
                winreg.SetValueEx(key, "Monhip", 0, winreg.REG_SZ, subprocess.list2cmdline(_autostart_command()))
            else:
                try:
                    winreg.DeleteValue(key, "Monhip")
                except OSError:
                    pass
        return
    f = _autostart_file()
    if on and MAC:
        import plistlib
        f.parent.mkdir(parents=True, exist_ok=True)
        with open(f, "wb") as out:
            plistlib.dump({"Label": MAC_AGENT, "ProgramArguments": _autostart_command(), "RunAtLoad": True,
                           "WorkingDirectory": str(CODE_DIR)}, out)
    elif on:
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("[Desktop Entry]\nType=Application\nName=Monhip\nExec=" + shlex.join(_autostart_command())
                     + "\nX-GNOME-Autostart-enabled=true\n", encoding="utf-8")
    else:
        f.unlink(missing_ok=True)


def downloads_dir() -> Path:
    """Downloads-Ordner des Benutzers."""
    if WINDOWS:
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                r"Software\Microsoft\Windows\CurrentVersion\Explorer\Shell Folders") as key:
                return Path(winreg.QueryValueEx(key, "{374DE290-123F-4565-9164-39C4925E467B}")[0])
        except OSError:
            pass
    else:
        try:
            out = subprocess.run(["xdg-user-dir", "DOWNLOAD"], capture_output=True, text=True, timeout=5).stdout.strip()
            if out and Path(out).is_dir() and Path(out) != Path.home():
                return Path(out)
        except (OSError, subprocess.SubprocessError):
            pass
    return Path.home() / "Downloads"
