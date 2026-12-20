"""Diesen PC ansehen – nur lesend: Überblick, installierte Programme, Autostart und was gerade bremst (Werkzeug
system_ansehen), dazu Fehler und Abstürze aus dem Systemprotokoll (Werkzeug systemprotokoll)."""

import json
import os
import platform
import re
import shutil
import subprocess
import time
from datetime import datetime, timedelta
from pathlib import Path

import plattform
import speicher
from speicher import size_text

MAX_PROGRAMS = 250
ARTEN = ("ueberblick", "programme", "autostart", "prozesse")


def _run(args, timeout=30) -> str:
    try:
        r = subprocess.run(args, capture_output=True, timeout=timeout, creationflags=plattform.NO_WINDOW,
                           env=dict(os.environ, LANG="C", LC_ALL="C"))
    except (OSError, subprocess.SubprocessError):
        return ""
    return r.stdout.decode("utf-8", "replace")


def _ps_json(script: str, timeout=60):
    text = _run(["powershell", "-NoProfile", "-NonInteractive", "-Command", plattform.PS_PREFIX + script],
                timeout).strip()
    try:
        return json.loads(text) if text else None
    except ValueError:
        return None


def _list(value) -> list:
    return [] if value is None else value if isinstance(value, list) else [value]


def _read(p) -> str:
    try:
        return Path(p).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


# ---------------------------------------------------------------- Überblick

def _uptime(seconds: float) -> str:
    d, rest = divmod(int(seconds), 86400)
    h, m = divmod(rest // 60, 60)
    return (f"{d} Tage, " if d else "") + f"{h} Std. {m} Min."


def _gpus() -> list[str]:
    if shutil.which("nvidia-smi"):
        out = _run(["nvidia-smi", "--query-gpu=name,memory.used,memory.total,utilization.gpu",
                    "--format=csv,noheader,nounits"], 10)
        rows = []
        for line in out.strip().splitlines():
            parts = [x.strip() for x in line.split(",")]
            if len(parts) == 4:
                rows.append(f"{parts[0]} – Grafikspeicher {parts[1]} von {parts[2]} MiB belegt, Auslastung {parts[3]} %")
        if rows:
            return rows
    return []


def overview() -> str:
    lines = []
    if plattform.WINDOWS:
        d = _ps_json("$o = Get-CimInstance Win32_OperatingSystem; $c = @(Get-CimInstance Win32_Processor)[0]; "
                     "[pscustomobject]@{os=$o.Caption; ver=$o.Version; up=((Get-Date) - $o.LastBootUpTime)."
                     "TotalSeconds; ram=$o.TotalVisibleMemorySize; free=$o.FreePhysicalMemory; cpu=$c.Name; "
                     "cores=$c.NumberOfCores; threads=$c.NumberOfLogicalProcessors; "
                     "gpu=@(Get-CimInstance Win32_VideoController | ForEach-Object Name)} | ConvertTo-Json -Compress")
        if isinstance(d, dict):
            lines.append(f"System: {d.get('os')} (Version {d.get('ver')})")
            lines.append(f"Läuft seit: {_uptime(float(d.get('up') or 0))}")
            lines.append(f"Prozessor: {str(d.get('cpu') or '').strip()} – {d.get('cores')} Kerne, "
                         f"{d.get('threads')} Threads")
            total, free = int(d.get("ram") or 0) * 1024, int(d.get("free") or 0) * 1024
            lines.append(f"Arbeitsspeicher: {size_text(total - free)} von {size_text(total)} belegt")
            gpus = _gpus() or [str(g) for g in _list(d.get("gpu"))]
            lines += [f"Grafik: {g}" for g in gpus]
    else:
        if plattform.MAC:
            name = f"macOS {_run(['sw_vers', '-productVersion']).strip()}"
            cpu = _run(["sysctl", "-n", "machdep.cpu.brand_string"]).strip()
            total = int(_run(["sysctl", "-n", "hw.memsize"]).strip() or 0)
            free = None
            boot = re.search(r"sec = (\d+)", _run(["sysctl", "-n", "kern.boottime"]))
            up = time.time() - int(boot.group(1)) if boot else None
        else:
            rel = dict(re.findall(r'^(\w+)="?(.*?)"?$', _read("/etc/os-release"), re.M))
            name = f"{rel.get('PRETTY_NAME', 'Linux')} (Kernel {platform.release()})"
            cpu = next(iter(re.findall(r"^model name\s*:\s*(.+)$", _read("/proc/cpuinfo"), re.M)), "")
            mem = dict(re.findall(r"^(\w+):\s+(\d+) kB", _read("/proc/meminfo"), re.M))
            total, free = int(mem.get("MemTotal", 0)) * 1024, int(mem.get("MemAvailable", 0)) * 1024
            up = float((_read("/proc/uptime").split() or ["0"])[0])
        lines.append(f"System: {name}")
        if up:
            lines.append(f"Läuft seit: {_uptime(up)}")
        lines.append(f"Prozessor: {cpu or platform.processor() or platform.machine()} – {os.cpu_count()} Threads")
        if total:
            lines.append(f"Arbeitsspeicher: {size_text(total)}" + (f", davon {size_text(total - free)} belegt"
                                                                   if free is not None else ""))
        lines += [f"Grafik: {g}" for g in _gpus()]
    lines += [f"Laufwerk: {x}" for x in speicher.drives()]
    top = processes(limit=5, cpu=False)
    return "\n".join(lines) + ("\n\nGrößte Prozesse (Arbeitsspeicher):\n" + top if top else "")


# ---------------------------------------------------------------- Programme

def _windows_programs() -> list[tuple[str, str, str]]:
    import winreg
    keys = [(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
            (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall")]
    found = {}
    for hive, path in keys:
        try:
            root = winreg.OpenKey(hive, path)
        except OSError:
            continue
        with root:
            for i in range(winreg.QueryInfoKey(root)[0]):
                try:
                    with winreg.OpenKey(root, winreg.EnumKey(root, i)) as k:
                        values = {}
                        for j in range(winreg.QueryInfoKey(k)[1]):
                            n, v, _ = winreg.EnumValue(k, j)
                            values[n] = v
                except OSError:
                    continue
                name = str(values.get("DisplayName") or "").strip()
                if (not name or values.get("SystemComponent") == 1 or values.get("ParentKeyName")
                        or str(values.get("ReleaseType", "")) in ("Update", "Hotfix", "Security Update")):
                    continue
                found.setdefault(name.lower(), (name, str(values.get("DisplayVersion") or ""),
                                                str(values.get("Publisher") or "")))
    return sorted(found.values(), key=lambda x: x[0].lower())


def _desktop_entries(dirs) -> dict[str, Path]:
    """Linux: sichtbare Anwendungen aus .desktop-Dateien → Name: Datei."""
    found = {}
    for d in dirs:
        for f in sorted(Path(d).expanduser().glob("*.desktop")):
            text = _read(f)
            entry = text.split("[Desktop Entry]", 1)[-1].split("\n[", 1)[0]
            name = re.search(r"^Name=(.+)$", entry, re.M)
            if not name or re.search(r"^(NoDisplay|Hidden)=true", entry, re.M | re.I):
                continue
            found.setdefault(name.group(1).strip(), f)
    return found


def programs(search: str = "") -> str:
    q = search.strip().lower()
    if plattform.WINDOWS:
        rows = [(f"{n} {v}" if v and v not in n else n) + (f" ({p})" if p else "") for n, v, p in _windows_programs()]
        note = "Installierte Programme (ohne Store-Apps)"
    elif plattform.MAC:
        rows = []
        for d in (Path("/Applications"), Path.home() / "Applications"):
            for app in sorted(d.glob("*.app")) if d.is_dir() else []:
                version = ""
                try:
                    import plistlib
                    with open(app / "Contents" / "Info.plist", "rb") as f:
                        version = str(plistlib.load(f).get("CFBundleShortVersionString", ""))
                except (OSError, ValueError):
                    pass
                rows.append(f"{app.stem} {version}".strip())
        note = "Programme in /Applications"
    else:
        apps = _desktop_entries(["/usr/share/applications", "/usr/local/share/applications",
                                 "~/.local/share/applications", "/var/lib/flatpak/exports/share/applications",
                                 "~/.local/share/flatpak/exports/share/applications"])
        rows = sorted(apps, key=str.lower)
        note = "Anwendungen (aus dem Startmenü)"
        if q:
            pkgs = []
            if shutil.which("dpkg-query"):
                pkgs = _run(["dpkg-query", "-W", "-f", "${binary:Package} ${Version}\n"]).splitlines()
            elif shutil.which("rpm"):
                pkgs = _run(["rpm", "-qa", "--qf", "%{NAME} %{VERSION}\n"]).splitlines()
            rows += [f"Paket: {p}" for p in pkgs if q in p.lower()]
    if q:
        rows = [r for r in rows if q in r.lower()]
        if not rows:
            return f"Kein installiertes Programm passt zu „{search}“."
    shown = rows[:MAX_PROGRAMS]
    more = f"\n…(+{len(rows) - len(shown)} weitere – mit suche eingrenzen)" if len(rows) > len(shown) else ""
    return f"{note}{f' mit „{search}“' if q else ''} ({len(rows)}):\n" + "\n".join(f"- {r}" for r in shown) + more


# ---------------------------------------------------------------- Autostart

def autostart() -> str:
    rows = []
    if plattform.WINDOWS:
        import winreg
        approved = {}
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            for sub in ("Run", "Run32", "StartupFolder"):
                try:
                    with winreg.OpenKey(hive, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\\"
                                        + sub) as k:
                        for j in range(winreg.QueryInfoKey(k)[1]):
                            n, v, _ = winreg.EnumValue(k, j)
                            approved[n.lower()] = bool(v) and bool(v[0] & 1)  # ungerades erstes Byte: aus
                except OSError:
                    pass
        for hive, label in ((winreg.HKEY_CURRENT_USER, "Benutzer"), (winreg.HKEY_LOCAL_MACHINE, "alle Benutzer")):
            for path in (r"SOFTWARE\Microsoft\Windows\CurrentVersion\Run",
                         r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Run"):
                try:
                    with winreg.OpenKey(hive, path) as k:
                        for j in range(winreg.QueryInfoKey(k)[1]):
                            n, v, _ = winreg.EnumValue(k, j)
                            off = " – deaktiviert" if approved.get(n.lower()) else ""
                            rows.append(f"{n} ({label}){off}: {str(v)[:140]}")
                except OSError:
                    pass
        for folder, label in ((Path(os.environ.get("APPDATA", "")) / r"Microsoft\Windows\Start Menu\Programs\Startup",
                               "Autostart-Ordner"),
                              (Path(os.environ.get("PROGRAMDATA", "")) / r"Microsoft\Windows\Start Menu\Programs\StartUp",
                               "Autostart-Ordner, alle Benutzer")):
            for f in sorted(folder.glob("*")) if folder.is_dir() else []:
                if f.name.lower() != "desktop.ini":
                    off = " – deaktiviert" if approved.get(f.name.lower()) else ""
                    rows.append(f"{f.stem} ({label}){off}")
    elif plattform.MAC:
        for d in (Path.home() / "Library/LaunchAgents", Path("/Library/LaunchAgents")):
            rows += [f"{f.stem} ({d})" for f in sorted(d.glob("*.plist"))] if d.is_dir() else []
    else:
        user = Path("~/.config/autostart").expanduser()
        seen = set()
        for d in (user, Path("/etc/xdg/autostart")):
            for f in sorted(d.glob("*.desktop")) if d.is_dir() else []:
                if f.name in seen:
                    continue
                seen.add(f.name)
                text = _read(f)
                name = re.search(r"^Name=(.+)$", text, re.M)
                off = re.search(r"^(Hidden=true|X-GNOME-Autostart-enabled=false)", text, re.M | re.I)
                rows.append(f"{name.group(1).strip() if name else f.stem}" + (" – deaktiviert" if off else ""))
        if shutil.which("systemctl"):
            units = _run(["systemctl", "--user", "list-unit-files", "--state=enabled", "--no-legend"], 10)
            rows += [f"Dienst: {line.split()[0]}" for line in units.splitlines() if line.strip()]
    if not rows:
        return "Im Autostart steht nichts."
    return f"Autostart ({len(rows)}):\n" + "\n".join(f"- {r}" for r in rows)


# ---------------------------------------------------------------- Prozesse

def _snapshot_linux() -> dict[int, tuple[str, int, int]]:
    """pid → (Name, CPU-Ticks, RSS in Bytes)."""
    page = os.sysconf("SC_PAGE_SIZE")
    out = {}
    for d in Path("/proc").iterdir():
        if not d.name.isdigit():
            continue
        try:
            stat = (d / "stat").read_text()
            name = stat[stat.index("(") + 1:stat.rindex(")")]
            fields = stat[stat.rindex(")") + 2:].split()
            rss = int((d / "statm").read_text().split()[1]) * page
        except (OSError, ValueError, IndexError):
            continue
        out[int(d.name)] = (name, int(fields[11]) + int(fields[12]), rss)
    return out


def _usage() -> list[tuple[str, int, float, int]]:
    """[(Name, Anzahl, CPU %, Arbeitsspeicher)] je Programmname, über eine Sekunde gemessen."""
    groups: dict[str, list] = {}
    cores = os.cpu_count() or 1
    if plattform.WINDOWS:
        d = _ps_json("$a = @{}; Get-Process | ForEach-Object { $a[$_.Id] = $_.CPU }; Start-Sleep -Milliseconds 1000; "
                     "@(Get-Process | ForEach-Object { [pscustomobject]@{n=$_.ProcessName; c=$_.CPU; "
                     "p=$a[$_.Id]; m=$_.WorkingSet64} }) | ConvertTo-Json -Compress")
        for p in _list(d):
            g = groups.setdefault(str(p.get("n")), [0, 0.0, 0])
            g[0] += 1
            if p.get("c") is not None and p.get("p") is not None:
                g[1] += max(0.0, float(p["c"]) - float(p["p"])) * 100 / cores
            g[2] += int(p.get("m") or 0)
    elif plattform.MAC:
        for line in _run(["ps", "-Ao", "pcpu=,rss=,comm="]).splitlines():
            parts = line.split(None, 2)
            if len(parts) == 3:
                g = groups.setdefault(Path(parts[2]).name, [0, 0.0, 0])
                g[0] += 1
                g[1] += float(parts[0]) / cores
                g[2] += int(parts[1]) * 1024
    else:
        a = _snapshot_linux()
        time.sleep(1)
        b = _snapshot_linux()
        tick = os.sysconf("SC_CLK_TCK")
        for pid, (name, ticks, rss) in b.items():
            g = groups.setdefault(name, [0, 0.0, 0])
            g[0] += 1
            g[1] += max(0, ticks - a.get(pid, (name, ticks, 0))[1]) / tick * 100 / cores
            g[2] += rss
    return [(n, c, cpu, mem) for n, (c, cpu, mem) in groups.items()]


def processes(limit: int = 12, cpu: bool = True) -> str:
    rows = _usage()
    if not rows:
        return ""

    def line(r):
        name, count, load, mem = r
        return f"- {name}" + (f" ({count}×)" if count > 1 else "") + f": {size_text(mem)}, CPU {load:.0f} %"

    by_mem = sorted(rows, key=lambda r: -r[3])[:limit]
    out = "\n".join(line(r) for r in by_mem)
    if cpu:
        by_cpu = [r for r in sorted(rows, key=lambda r: -r[2]) if r[2] >= 1][:8]
        out = ("Arbeitsspeicher (größte zuerst):\n" + out + "\n\nCPU gerade (über 1 s gemessen, Anteil am ganzen "
               "Prozessor):\n" + ("\n".join(line(r) for r in by_cpu) or "- nichts über 1 %"))
    return out


def report(art: str = "ueberblick", search: str = "") -> str:
    art = art if art in ARTEN else "ueberblick"
    try:
        if art == "programme":
            return programs(search)
        if art == "autostart":
            return autostart()
        if art == "prozesse":
            return processes() or "Die Prozesse ließen sich nicht ermitteln."
        return overview()
    except Exception as e:  # nie am Werkzeug scheitern
        return f"Das ließ sich nicht ermitteln: {e}"


# ---------------------------------------------------------------- Systemprotokoll

CRASHES = {  # (Quelle enthält, Ereignisnummer) → Bedeutung
    ("kernel-power", 41): "Neustart ohne sauberes Herunterfahren (Absturz, Stromausfall oder Ausschalten)",
    ("eventlog", 6008): "Unerwartetes Herunterfahren",
    ("bugcheck", 1001): "Bluescreen",
    ("wer-systemerrorreporting", 1001): "Bluescreen",
    ("application error", 1000): "Programm abgestürzt",
    ("application hang", 1002): "Programm reagierte nicht mehr",
    (".net runtime", 1026): ".NET-Programm abgestürzt",
    ("whea-logger", None): "Hardwarefehler gemeldet (WHEA)",
}
_PS_LOG = ("$s = (Get-Date).AddHours(-{h}); "
           "@(Get-WinEvent -FilterHashtable @{{LogName='System','Application'; Level=1,2; StartTime=$s}} -MaxEvents 600 "
           "-ErrorAction SilentlyContinue | ForEach-Object {{ [pscustomobject]@{{t=$_.TimeCreated.ToString('s'); "
           "q=$_.ProviderName; i=$_.Id; m=(([string]$_.Message) -split \"`n\")[0]}} }}) | ConvertTo-Json -Compress")


def crash_kind(source: str, event_id: int) -> str:
    s = source.lower()
    for (part, number), meaning in CRASHES.items():
        if part in s and (number is None or number == event_id):
            return meaning
    return ""


def group_events(events: list[dict]) -> tuple[list[str], list[str]]:
    """Ereignisse ({t, q, i, m}) → (Abstürze einzeln, übrige Fehler gruppiert mit Anzahl)."""
    crashes, groups = [], {}
    for e in sorted(events, key=lambda e: str(e.get("t")), reverse=True):
        src, eid, msg = str(e.get("q") or ""), int(e.get("i") or 0), " ".join(str(e.get("m") or "").split())
        when = str(e.get("t") or "").replace("T", " ")[:16]
        kind = crash_kind(src, eid)
        if kind:
            app = re.search(r"([\w.-]+\.exe)", msg, re.I)
            crashes.append(f"{when} {kind}" + (f": {app.group(1)}" if app and "Programm" in kind else ""))
            continue
        key = (src, eid)
        g = groups.setdefault(key, {"n": 0, "last": when, "msg": msg})
        g["n"] += 1
    rows = sorted(groups.items(), key=lambda kv: -kv[1]["n"])  # bei gleicher Anzahl bleibt das Neueste vorn
    out = [f"{g['n']}× {src} ({eid}), zuletzt {g['last']}: {g['msg'][:200]}" for (src, eid), g in rows[:20]]
    return crashes[:25], out


def _linux_log(hours: int) -> tuple[list[dict], str]:
    if not shutil.which("journalctl"):
        return [], "journalctl fehlt – kein systemd-Journal."
    raw = subprocess.run(["journalctl", "-p", "3", "--since", f"-{hours}h", "-o", "json", "-n", "2000", "--no-pager"],
                         capture_output=True, timeout=30, env=dict(os.environ, LANG="C"))
    note = ""
    err = raw.stderr.decode("utf-8", "replace")
    if "insufficient permissions" in err or "not seeing messages" in err:
        note = ("Nur eigene Meldungen sichtbar – für das ganze Systemprotokoll muss der Nutzer in die Gruppe "
                "systemd-journal oder adm.")
    events = []
    for line in raw.stdout.decode("utf-8", "replace").splitlines():
        try:
            j = json.loads(line)
        except ValueError:
            continue
        msg = j.get("MESSAGE")
        msg = msg if isinstance(msg, str) else ""
        ts = datetime.fromtimestamp(int(j.get("__REALTIME_TIMESTAMP", 0)) / 1e6).isoformat(timespec="seconds")
        src = j.get("SYSLOG_IDENTIFIER") or j.get("_COMM") or "kernel"
        lower = msg.lower()
        kind = ("Speicher voll – Prozess beendet (OOM)" if "out of memory" in lower else
                "Programm abgestürzt (Speicherzugriffsfehler)" if "segfault" in lower else
                "Programm abgestürzt (Core-Dump)" if "dumped core" in lower or "core dumped" in lower else
                "Kernel-Fehler" if "kernel panic" in lower or "oops" in lower.split() else "")
        events.append({"t": ts, "q": src, "i": 0, "m": re.sub(r"\d{3,}", "#", msg), "k": kind})
    boots = _run(["journalctl", "--list-boots", "--no-pager", "-q"], 15).strip().splitlines()
    if boots:
        note += ("\n" if note else "") + f"Systemstarts im Journal insgesamt: {len(boots)}"
    return events, note


def log_report(hours: int = 48) -> str:
    hours = max(1, min(int(hours or 48), 720))
    note = ""
    try:
        if plattform.WINDOWS:
            events = [e for e in _list(_ps_json(_PS_LOG.format(h=hours), 90)) if isinstance(e, dict)]
        elif plattform.MAC:
            cutoff = time.time() - hours * 3600
            events = []
            for d in (Path.home() / "Library/Logs/DiagnosticReports", Path("/Library/Logs/DiagnosticReports")):
                for f in sorted(d.glob("*")) if d.is_dir() else []:
                    if f.suffix in (".ips", ".crash", ".panic") and f.stat().st_mtime >= cutoff:
                        kind = "Kernel-Panik" if f.suffix == ".panic" else "Programm abgestürzt"
                        events.append({"t": datetime.fromtimestamp(f.stat().st_mtime).isoformat(timespec="seconds"),
                                       "q": "mac-crash", "m": f"{kind}: {f.stem.split('-')[0]}"})
            note = "macOS: nur Absturzberichte, keine allgemeinen Fehlermeldungen."
        else:
            events, note = _linux_log(hours)
            for e in events:
                if e.pop("k", ""):
                    e["q"], e["i"] = "linux-crash", -1
    except (OSError, subprocess.SubprocessError) as e:
        return f"Das Systemprotokoll ließ sich nicht lesen: {e}"
    if not plattform.WINDOWS:  # Linux und macOS: Abstürze sind oben schon erkannt
        crashes = [f"{e['t'].replace('T', ' ')[:16]} {e['m'][:160]}" for e in events
                   if e.get("q") in ("linux-crash", "mac-crash")]
        _, grouped = group_events([e for e in events if e.get("q") not in ("linux-crash", "mac-crash")])
    else:
        crashes, grouped = group_events(events)
    since = (datetime.now() - timedelta(hours=hours)).strftime("%d.%m. %H:%M")
    parts = [f"Systemprotokoll seit {since} ({hours} Std.) – nur Fehler und kritische Meldungen, nur lesend:"]
    parts.append("Abstürze und unerwartete Neustarts:\n" + ("\n".join(f"- {c}" for c in crashes) if crashes
                                                            else "- keine"))
    parts.append("Häufigste Fehler:\n" + ("\n".join(f"- {g}" for g in grouped) if grouped else "- keine"))
    if note:
        parts.append(note)
    parts.append("Viele Einträge sind harmlos (Treiber beim Start, Dienste ohne Netz) – entscheidend ist, was sich "
                 "zeitlich mit dem Problem deckt.")
    return "\n\n".join(parts)
