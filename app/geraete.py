"""Angeschlossene Geräte ansehen (Werkzeug geraete_ansehen) – nur lesend: USB, serielle Anschlüsse, Bluetooth,
Laufwerke, Kamera und Audio, Drucker. Windows über Get-PnpDevice, Linux über /sys, /proc und bluetoothctl, macOS über
system_profiler."""

import json
import os
import re
import shutil
import string
import subprocess
from pathlib import Path

import plattform
from speicher import size_text

SECTIONS = ("usb", "seriell", "bluetooth", "laufwerke", "kamera_audio", "drucker")
TITLES = {"usb": "USB-Geräte", "seriell": "Serielle Anschlüsse", "bluetooth": "Bluetooth", "laufwerke": "Laufwerke",
          "kamera_audio": "Kamera & Audio", "drucker": "Drucker"}
NOT_SHARED = "nicht freigegeben – die Datei-Werkzeuge erreichen es erst, wenn der Nutzer es in den Einstellungen freigibt"

# Bekannte USB-Seriell-Chips und Boards (Hersteller-ID, Produkt-ID oder nur Hersteller)
CHIPS = {("1A86", "7523"): "CH340", ("1A86", "55D4"): "CH9102", ("10C4", "EA60"): "CP210x", ("0403", "6001"): "FTDI",
         ("0403", "6015"): "FTDI", ("067B", "2303"): "PL2303", ("2341", None): "Arduino", ("2A03", None): "Arduino",
         ("303A", None): "Espressif (ESP32)", ("2E8A", None): "Raspberry Pi Pico", ("1B4F", None): "SparkFun",
         ("239A", None): "Adafruit", ("16C0", "0483"): "Teensy"}


def chip(vid: str, pid: str) -> str:
    vid, pid = vid.upper(), pid.upper()
    return CHIPS.get((vid, pid)) or CHIPS.get((vid, None)) or ""


def _run(args, timeout=30) -> str:
    try:
        r = subprocess.run(args, capture_output=True, timeout=timeout, creationflags=plattform.NO_WINDOW,
                           env=dict(os.environ, LANG="C", LC_ALL="C"))
    except (OSError, subprocess.SubprocessError):
        return ""
    return r.stdout.decode("utf-8", "replace")


# ---------------------------------------------------------------- Windows

_PS_SCRIPT = plattform.PS_PREFIX + r"""
$d = @(Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue | Select-Object Class, FriendlyName, InstanceId, Status)
$b = @(Get-PnpDevice -Class Bluetooth -ErrorAction SilentlyContinue |
       Where-Object { $_.InstanceId -match '^BTH(ENUM|LE)\\DEV_' } | Select-Object FriendlyName, InstanceId, Present)
$u = @(Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue |
       Where-Object { $_.InstanceId -match '^USB\\VID_[0-9A-F]{4}&PID_[0-9A-F]{4}\\' })
$n = @{}
if ($u.Count) {
  $u | Get-PnpDeviceProperty -KeyName DEVPKEY_Device_BusReportedDeviceDesc -ErrorAction SilentlyContinue |
    ForEach-Object { if ($_.Data) { $n[$_.InstanceId] = [string]$_.Data } }
}
[pscustomobject]@{ d = $d; b = $b; n = $n } | ConvertTo-Json -Depth 3 -Compress
"""

_USB_ID = re.compile(r"^USB\\VID_([0-9A-F]{4})&PID_([0-9A-F]{4})\\", re.I)
_VIDPID = re.compile(r"VID_([0-9A-F]{4})&PID_([0-9A-F]{4})", re.I)
_GENERIC = re.compile(r"^(USB[- ]|HID[- ]|Generi|Unbekannt|Unknown)", re.I)
FUNCTIONS = {"Keyboard": "Tastatur", "Mouse": "Maus", "Bluetooth": "Bluetooth-Adapter", "Ports": "serieller Anschluss",
             "Camera": "Kamera", "Image": "Kamera/Scanner", "MEDIA": "Audio", "AudioEndpoint": "Audio",
             "DiskDrive": "Speicher", "WPD": "Handy/Mediengerät", "Net": "Netzwerk", "Printer": "Drucker",
             "PrintQueue": "Drucker", "SmartCardReader": "Kartenleser", "Biometric": "Fingerabdruck"}


def _list(value) -> list:
    """PowerShell 5 macht aus einer Liste mit einem Eintrag gern ein Objekt."""
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def windows_data() -> dict:
    text = _run(["powershell", "-NoProfile", "-NonInteractive", "-Command", _PS_SCRIPT], timeout=60).strip()
    data = json.loads(text) if text.startswith("{") else {}
    return {"d": _list(data.get("d")), "b": _list(data.get("b")), "n": data.get("n") or {}}


def windows_sections(data: dict) -> dict[str, list[str]]:
    """Get-PnpDevice-Daten (windows_data) → Abschnitt → Zeilen (ohne Laufwerke)."""
    devices = [d for d in data["d"] if isinstance(d, dict)]
    names = {k.upper(): v for k, v in (data.get("n") or {}).items()}
    out = {s: [] for s in SECTIONS}
    for d in devices:
        iid, cls = str(d.get("InstanceId") or ""), str(d.get("Class") or "")
        name, status = str(d.get("FriendlyName") or "").strip(), str(d.get("Status") or "OK")
        m = _USB_ID.match(iid)
        if m:
            vid, pid = m.group(1).upper(), m.group(2).upper()
            bus = names.get(iid.upper(), "").strip()
            if cls == "USB" and ("hub" in name.lower() or "hub" in bus.lower()):
                continue
            label = bus if bus and (not name or _GENERIC.match(name)) else name or bus or "Unbekanntes USB-Gerät"
            label = re.sub(r"\s*\(COM\d+\)$", "", label)  # der Anschluss steht unter „Serielle Anschlüsse“
            key = f"VID_{vid}&PID_{pid}"
            kinds = []
            for other in devices:
                if key in str(other.get("InstanceId") or "").upper():
                    kind = FUNCTIONS.get(str(other.get("Class") or ""))
                    if kind and kind not in kinds:
                        kinds.append(kind)
            if not kinds and any(key in str(o.get("InstanceId") or "").upper() and o.get("Class") == "HIDClass"
                                 for o in devices):
                kinds.append("Eingabegerät")
            if chip(vid, pid):
                kinds.append(chip(vid, pid))
            line = f"{label} ({vid}:{pid})" + (f" – {', '.join(kinds)}" if kinds else "")
            out["usb"].append(line + (f" – Problem: {status}" if status != "OK" else ""))
        if cls == "Ports":
            com = re.search(r"\((COM\d+)\)", name)
            if com:
                ids = _VIDPID.search(iid)
                extra = chip(*ids.groups()) if ids else ""
                label = name.replace(f"({com.group(1)})", "").strip()
                out["seriell"].append(f"{com.group(1)} – {label}" + (f" ({extra})" if extra and extra not in label
                                                                     else ""))
        elif cls == "Bluetooth" and re.match(r"^(USB|PCI|ACPI)\\", iid, re.I):
            out["bluetooth"].append(f"Adapter: {name}" + ("" if status == "OK" else f" – Status: {status}"))
        elif cls in ("Camera", "Image"):
            out["kamera_audio"].append(f"Kamera: {name}")
        elif cls == "AudioEndpoint":
            out["kamera_audio"].append(f"Audio: {name}")
        elif cls == "PrintQueue" and not iid.upper().endswith("\\PRINTQUEUES"):
            out["drucker"].append(name)
        elif cls == "DiskDrive" and iid.upper().startswith("USBSTOR"):
            out["laufwerke"].append(f"USB-Speicher: {name}")
    seen = set()
    for b in data["b"]:
        name = str(b.get("FriendlyName") or "").strip()
        if not name or name in seen:
            continue
        seen.add(name)
        out["bluetooth"].append(f"gekoppelt: {name} ({'verbunden' if b.get('Present') else 'nicht verbunden'})")
    return out


def _windows_drives(roots) -> list[str]:
    import ctypes
    kinds = {2: "Wechseldatenträger", 3: "Festplatte", 4: "Netzlaufwerk", 5: "CD/DVD", 6: "RAM-Disk"}
    k32 = ctypes.windll.kernel32
    out = []
    for c in string.ascii_uppercase:
        root = f"{c}:\\"
        if not os.path.exists(root):
            continue
        kind = k32.GetDriveTypeW(root)
        label = ctypes.create_unicode_buffer(261)
        k32.GetVolumeInformationW(root, label, 261, None, None, None, None, 0)
        out.append(_drive_line(root, label.value, kinds.get(kind, "Laufwerk"), kind == 2, roots))
    return out


def _drive_line(point: str, label: str, kind: str, removable: bool, roots) -> str:
    try:
        u = shutil.disk_usage(point)
        size = f", {size_text(u.total)}, frei {size_text(u.free)}"
    except OSError:
        size = ", kein Medium"
    shared = any(_on(Path(r), Path(point)) for r in roots)
    note = f" – {NOT_SHARED}" if removable and not shared else " – freigegebene Ordner darauf" if shared else ""
    return f"{point}" + (f" „{label}“" if label else "") + f" {kind}{size}{note}"


def _on(root: Path, point: Path) -> bool:
    try:
        root.resolve().relative_to(point.resolve())
        return True
    except (ValueError, OSError):
        return False


# ---------------------------------------------------------------- Linux

USB_CLASSES = {"01": "Audio", "02": "serieller Anschluss", "06": "Kamera/Handy", "07": "Drucker", "08": "Speicher",
               "0a": "serieller Anschluss", "0b": "Kartenleser", "0e": "Kamera", "e0": "Bluetooth-Adapter"}
SERIAL_DRIVERS = {"ch341", "cp210x", "ftdi_sio", "pl2303", "cdc_acm"}


def _read(p: Path) -> str:
    try:
        return p.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


def linux_usb(sys_root: Path = Path("/sys")) -> list[str]:
    out = []
    base = sys_root / "bus" / "usb" / "devices"
    try:
        entries = sorted(base.iterdir(), key=lambda p: p.name)
    except OSError:
        return out
    for d in entries:
        if ":" in d.name or not (d / "idVendor").exists() or _read(d / "bDeviceClass") == "09":
            continue  # Schnittstellen und Hubs
        vid, pid = _read(d / "idVendor").upper(), _read(d / "idProduct").upper()
        maker, product = _read(d / "manufacturer"), _read(d / "product")
        name = product if maker and product.startswith(maker) else " ".join(x for x in (maker, product) if x)
        kinds = []
        for intf in sorted(base.glob(f"{d.name}:*")):  # Schnittstellen stehen in /sys/bus/usb/devices daneben
            cls, proto = _read(intf / "bInterfaceClass").lower(), _read(intf / "bInterfaceProtocol")
            kind = ({"01": "Tastatur", "02": "Maus"}.get(proto, "Eingabegerät") if cls == "03"
                    else USB_CLASSES.get(cls, ""))
            driver = (intf / "driver").resolve().name if (intf / "driver").exists() else ""
            if not kind and driver in SERIAL_DRIVERS:
                kind = "serieller Anschluss"
            if kind and kind not in kinds:
                kinds.append(kind)
        if chip(vid, pid):
            kinds.append(chip(vid, pid))
        out.append(f"{name or 'Unbekanntes USB-Gerät'} ({vid}:{pid})" + (f" – {', '.join(kinds)}" if kinds else ""))
    return out


SERIAL_GLOBS = ("ttyUSB*", "ttyACM*", "ttyAMA*", "rfcomm*")


def linux_serial(dev: Path = Path("/dev")) -> list[str]:
    names = {}
    try:
        for link in (dev / "serial" / "by-id").iterdir():
            names[str(link.resolve())] = link.name
    except OSError:
        pass
    out = []
    for pattern in SERIAL_GLOBS:
        for p in sorted(dev.glob(pattern)):
            line = str(p) + (f" – {names[str(p)]}" if str(p) in names else "")
            if not os.access(p, os.R_OK | os.W_OK):
                line += " – kein Zugriff" + _group_hint(p)
            out.append(line)
    return out


def _group_hint(p: Path) -> str:
    try:
        import grp
        group = grp.getgrgid(p.stat().st_gid).gr_name
    except (ImportError, KeyError, OSError):
        return ""
    return (f": Der Nutzer muss in die Gruppe {group} (sudo usermod -aG {group} $USER, danach ab- und wieder "
            "anmelden)")


def parse_bluetoothctl(text: str) -> list[tuple[str, str]]:
    """„Device AA:BB:… Name“-Zeilen → [(Adresse, Name)]."""
    return [(m.group(1), m.group(2).strip()) for m in re.finditer(r"^Device ((?:[0-9A-F]{2}:){5}[0-9A-F]{2}) (.*)$",
                                                                     text, re.M | re.I)]


def linux_bluetooth(sys_root: Path = Path("/sys")) -> list[str]:
    out = []
    adapters = sorted(p.name for p in (sys_root / "class" / "bluetooth").glob("hci*"))
    blocked = any(_read(r / "type") == "bluetooth" and _read(r / "soft") == "1"
                  for r in (sys_root / "class" / "rfkill").glob("rfkill*"))
    if adapters:
        out.append("Adapter: " + ", ".join(adapters) + (" – ausgeschaltet (rfkill)" if blocked else ""))
    if not shutil.which("bluetoothctl"):
        if adapters:
            out.append("gekoppelte Geräte: unbekannt (bluetoothctl fehlt, Paket bluez)")
        return out
    paired = parse_bluetoothctl(_run(["bluetoothctl", "devices", "Paired"], timeout=5))
    if not paired:
        paired = parse_bluetoothctl(_run(["bluetoothctl", "paired-devices"], timeout=5))  # ältere BlueZ
    connected = {a for a, _ in parse_bluetoothctl(_run(["bluetoothctl", "devices", "Connected"], timeout=5))}
    for addr, name in paired:
        out.append(f"gekoppelt: {name} ({'verbunden' if addr in connected else 'nicht verbunden'})")
    return out


def _linux_drives(roots) -> list[str]:
    out, seen = [], set()
    for line in _read(Path("/proc/mounts")).splitlines():
        parts = line.split()
        if len(parts) < 3 or not parts[0].startswith("/dev/") or parts[2] in ("squashfs",) or parts[0] in seen:
            continue
        point = parts[1].replace("\\040", " ")
        if point.startswith(("/snap/", "/boot")):
            continue
        seen.add(parts[0])
        disk = re.sub(r"p?\d+$", "", Path(parts[0]).name)
        removable = _read(Path("/sys/block") / disk / "removable") == "1" or point.startswith(("/media/", "/run/media/"))
        out.append(_drive_line(point, "", "Wechseldatenträger" if removable else "Festplatte", removable, roots))
    return out


def linux_cameras_audio(sys_root: Path = Path("/sys"), proc: Path = Path("/proc")) -> list[str]:
    out = []
    for p in sorted((sys_root / "class" / "video4linux").glob("video*")):
        line = f"Kamera: {_read(p / 'name')}"
        if line not in out:  # jede Kamera hat meist zwei Knoten
            out.append(line)
    for m in re.finditer(r"^\s*\d+\s+\[.*?\]:\s*.+? - (.+)$", _read(proc / "asound" / "cards"), re.M):
        out.append(f"Audio: {m.group(1).strip()}")
    return out


def _cups_printers() -> list[str]:
    if not shutil.which("lpstat"):
        return []
    names = _run(["lpstat", "-e"], timeout=5).split()
    return names or [line.split()[0] for line in _run(["lpstat", "-a"], timeout=5).splitlines() if line.strip()]


# ---------------------------------------------------------------- macOS

def mac_sections(data: dict) -> dict[str, list[str]]:
    """system_profiler -json SPUSBDataType SPBluetoothDataType SPCameraDataType SPPrintersDataType → Abschnitte."""
    out = {s: [] for s in SECTIONS}

    def usb(items):
        for it in items or []:
            name, pid = it.get("_name", ""), str(it.get("product_id", ""))
            if pid and "hub" not in name.lower():
                vid = re.sub(r"\s.*", "", str(it.get("vendor_id", ""))).replace("0x", "").upper()
                p = pid.replace("0x", "").upper()
                out["usb"].append(f"{name} ({vid}:{p})" + (f" – {chip(vid, p)}" if chip(vid, p) else ""))
            usb(it.get("_items"))

    for bus in data.get("SPUSBDataType") or []:
        usb(bus.get("_items"))
    for bt in data.get("SPBluetoothDataType") or []:
        ctrl = bt.get("controller_properties") or {}
        if ctrl:
            out["bluetooth"].append("Adapter: " + str(ctrl.get("controller_chipset") or "eingebaut")
                                    + ("" if ctrl.get("controller_state", "attrib_on") == "attrib_on"
                                       else " – ausgeschaltet"))
        for key, state in (("device_connected", "verbunden"), ("device_not_connected", "nicht verbunden")):
            for entry in bt.get(key) or []:
                for name in entry:
                    out["bluetooth"].append(f"gekoppelt: {name} ({state})")
    out["kamera_audio"] += [f"Kamera: {c.get('_name')}" for c in data.get("SPCameraDataType") or [] if c.get("_name")]
    out["drucker"] += [p.get("_name") for p in data.get("SPPrintersDataType") or [] if p.get("_name")]
    return out


def _mac_data() -> dict:
    text = _run(["system_profiler", "-json", "SPUSBDataType", "SPBluetoothDataType", "SPCameraDataType",
                 "SPPrintersDataType"], timeout=40)
    try:
        return json.loads(text)
    except ValueError:
        return {}


# ---------------------------------------------------------------- Bericht

def collect(roots=()) -> dict[str, list[str]]:
    if plattform.WINDOWS:
        out = windows_sections(windows_data())
        out["laufwerke"] = _windows_drives(roots) + out["laufwerke"]
        return out
    if plattform.MAC:
        out = mac_sections(_mac_data())
        out["seriell"] = [str(p) for p in sorted(Path("/dev").glob("cu.*"))
                          if not p.name.endswith(("Bluetooth-Incoming-Port", "debug-console"))]
        volumes = sorted(Path("/Volumes").iterdir()) if Path("/Volumes").is_dir() else []
        # das Systemlaufwerk ist in /Volumes nur ein Verweis auf /, externe Laufwerke sind eigene Einhängepunkte
        out["laufwerke"] = [_drive_line(str(v), "", "Laufwerk" if v.is_symlink() else "externes Laufwerk",
                                        not v.is_symlink(), roots) for v in volumes]
        return out
    return {"usb": linux_usb(), "seriell": linux_serial(), "bluetooth": linux_bluetooth(),
            "laufwerke": _linux_drives(roots), "kamera_audio": linux_cameras_audio(), "drucker": _cups_printers()}


def report(art: str = "alle", roots=(), serial_tool: bool = False) -> str:
    art = art if art in SECTIONS else "alle"
    try:
        found = collect(roots)
    except Exception as e:  # nie am Werkzeug scheitern – lieber sagen, was fehlt
        return f"Die Geräte ließen sich nicht ermitteln: {e}"
    parts = ["Angeschlossene Geräte (nur lesend):"]
    for s in SECTIONS if art == "alle" else (art,):
        lines = found.get(s) or []
        parts.append(f"\n{TITLES[s]} ({len(lines)}):" + "".join(f"\n- {x}" for x in lines) if lines
                     else f"\n{TITLES[s]}: keine gefunden")
    if serial_tool and (art in ("alle", "seriell")) and found.get("seriell"):
        parts.append("\nSerielle Anschlüsse sprichst du mit dem Werkzeug seriell an.")
    parts.append("\nTreiber installieren und Bluetooth-Geräte koppeln kann Monhip nicht – das macht der Nutzer in den "
                 "Systemeinstellungen.")
    return "\n".join(parts)
