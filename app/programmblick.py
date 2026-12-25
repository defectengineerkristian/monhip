"""Programme ansehen, ohne sie zu starten (Werkzeug programm_ansehen, Anhänge im Chat): EXE und DLL (PE), ELF, Mach-O
und Electron-Archive (.asar). Liest nur die Datei: womit gebaut, Angaben, Rechte, Systemfunktionen, auffällige Texte."""

import collections
import json
import math
import mmap
import re
import struct
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import plattform
from fehler import ToolError
from speicher import size_text

SUFFIXES = {".exe", ".dll", ".sys", ".scr", ".ocx", ".cpl", ".so", ".dylib", ".node", ".asar"}
HEAD, TAIL = 32 << 20, 8 << 20  # bei großen Dateien nur Anfang und Ende durchsuchen (Bytes)
FOLDER_MAX = 60                  # Programme je Ordner-Übersicht
LINE = 220                       # Zeichen je gezeigtem Text
FOUND_MAX = 80                   # Treffer bei suche
TEXT_SECONDS = 8                 # so lange höchstens nach auffälligen Texten suchen

MACHINES = {0x14C: "x86, 32 Bit", 0x8664: "x64, 64 Bit", 0xAA64: "ARM64", 0xA641: "ARM64EC", 0x1C0: "ARM", 0x1C4: "ARM"}
ELF_MACHINES = {3: "x86, 32 Bit", 62: "x64, 64 Bit", 183: "ARM64", 40: "ARM", 243: "RISC-V", 8: "MIPS", 21: "PowerPC"}
MACHO_MACHINES = {7: "x86, 32 Bit", 0x01000007: "x64, 64 Bit", 0x0100000C: "ARM64", 12: "ARM"}
SUBSYSTEMS = {1: "Treiber", 2: "mit Fenster", 3: "Konsolenprogramm", 10: "UEFI", 11: "UEFI", 12: "UEFI"}
ADMIN = {"requireadministrator": "startet immer als Administrator",
         "highestavailable": "nimmt Administratorrechte, wenn der Nutzer sie hat"}
VERSION_KEYS = (("ProductName", "Produkt"), ("FileDescription", "Beschreibung"), ("CompanyName", "Firma"),
                ("FileVersion", "Version"), ("LegalCopyright", "Copyright"),
                ("OriginalFilename", "Ursprünglicher Name"))
BUNDLE = bytes.fromhex("8b1202b96a612038727b930214d7a03213f5b9e6efae3318ee3b2dce24b36aae")  # .NET-Startprogramm
PYI_COOKIE = b"MEI\x0c\x0b\x0a\x0b\x0e"

# Spur in der Datei → womit gebaut bzw. verpackt
TRACES = ((b"\xff Go buildinf:", "Go"), (b"/rustc/", "Rust"), (PYI_COOKIE, "Python (PyInstaller)"),
          (b"NUITKA_ONEFILE", "Python (Nuitka)"), (b"Embarcadero Delphi", "Delphi"), (b"Borland\\Delphi", "Delphi"),
          (b"AU3!EA", "AutoIt-Skript"), (b">AUTOHOTKEY SCRIPT<", "AutoHotkey-Skript"), (b"launch4j", "Java (launch4j)"),
          (b"Inno Setup Setup Data", "Inno Setup (Installer)"), (b"NullsoftInst", "NSIS (Installer)"),
          (b"GCC: (", "C/C++ (GCC)"), (b"clang version", "C/C++ (Clang)"))
SECTIONS = {"upx0": "gepackt mit UPX", "upx1": "gepackt mit UPX", ".aspack": "gepackt mit ASPack",
            "mpress1": "gepackt mit MPRESS", ".petite": "gepackt mit Petite", ".themida": "geschützt mit Themida",
            ".winlice": "geschützt mit WinLicense", ".vmp0": "geschützt mit VMProtect",
            ".enigma1": "geschützt mit Enigma", ".wixburn": "WiX (Installer)",
            "hydrated": "C# (NativeAOT, fertig übersetzt)", ".managed": "C# (NativeAOT, fertig übersetzt)"}
LIBRARIES = {"msvbvm60.dll": "Visual Basic 6", "unityplayer.dll": "Unity", "qt5core.dll": "Qt 5", "qt6core.dll": "Qt 6",
             "libcef.dll": "Chromium (CEF)", "electron_elf.dll": "Electron", "chrome_elf.dll": "Chromium"}
OBFUSCATORS = {"ConfusedByAttribute": "ConfuserEx", "DotfuscatorAttribute": "Dotfuscator", "PoweredByAttribute":
               "SmartAssembly", "BabelObfuscatorAttribute": "Babel", "ObfuscatedByAgileDotNetAttribute": "Agile.NET",
               "ObfuscatedByCliSecureAttribute": "CliSecure", "ObfuscatedByGoliath": "Goliath"}

# Bereich → Systemfunktionen (Anfang des Namens) bzw. Klassen aus .NET
AREAS = (
    ("Fremde Programme beeinflussen", r"(Write|Read)ProcessMemory|VirtualAllocEx|CreateRemoteThread|OpenProcess$|"
     r"QueueUserAPC|NtUnmapViewOfSection|SetThreadContext|RtlCreateUserThread|ptrace$|process_vm_"),
    ("Tastatur, Maus, Bildschirm mitlesen", r"SetWindowsHook|GetAsyncKeyState|GetKeyboardState|RegisterRawInputDevices|"
     r"BitBlt$|PrintWindow|GetClipboardData|AddClipboardFormatListener|CopyFromScreen"),
    ("Eingaben erzeugen", r"SendInput|keybd_event|mouse_event|SetCursorPos"),
    ("Netzwerk", r"WinHttp|Internet(Open|Connect|Read)|HttpSend|URLDownload|WSA(Startup|Connect|Send|Recv)|connect$|"
     r"send(to)?$|recv(from)?$|socket$|getaddrinfo|gethostbyname|Dns(Query|Get)|Ftp|SSL_|curl_|HttpClient$|WebClient$|"
     r"HttpWebRequest|TcpClient$|TcpListener$|UdpClient$|Socket$|WebSocket|SmtpClient$"),
    ("Programme starten", r"CreateProcess|ShellExecute|WinExec$|_?w?system$|execv?p?e?$|fork$|posix_spawnp?$|popen$|"
     r"Process(StartInfo)?$"),
    ("Registrierung", r"Reg(Create|Set|Delete|Open|Query|Enum)|SHRegSet|Registry(Key|Hive)?$"),
    ("Dienste und Aufgaben", r"(Create|Start|Open|Delete|Control)Service|OpenSCManager|ServiceController|ServiceBase$|"
     r"TaskScheduler"),
    ("Rechte und Konten", r"AdjustTokenPrivileges|LookupPrivilege|ImpersonateLoggedOn|LogonUser|Cred(Read|Write|Enum)|"
     r"NetUser|setuid$|WindowsPrincipal$|ProtectedData$|CryptUnprotectData"),
    ("Verschlüsselung", r"Crypt|BCrypt|NCrypt|EVP_|AES_|RijndaelManaged|Aes(Managed|CryptoServiceProvider|Gcm)?$|"
     r"RSACryptoServiceProvider|TripleDES"),
    ("Analyse erkennen", r"IsDebuggerPresent|CheckRemoteDebuggerPresent|NtQueryInformationProcess|"
     r"NtSetInformationThread"),
    ("Code nachladen", r"LoadLibrary|GetProcAddress|LdrLoadDll|dlopen$|dlsym$|VirtualProtect$|mprotect$|Assembly$|"
     r"AssemblyLoadContext|DllImportAttribute$"),
    ("Dateien", r"(Create|Write|Delete|Move|Copy|Replace)File|FindFirst(File|Change)|RemoveDirectory|SHFileOperation|"
     r"unlink$|rename$|fopen|open(64)?$|FileStream$|FileSystemWatcher$|File$|Directory$|ZipArchive"),
    ("Fenster und Grafik", r"CreateWindow|DialogBox|MessageBox|Direct3D|D3D1|DXGI|gl(Clear|Begin)|vkCreate|Form$|"
     r"Window$|Application$"),
)
AREAS = tuple((name, re.compile(rx)) for name, rx in AREAS)
SOCKET_LIBS = {"ws2_32.dll", "wsock32.dll"}  # holen ihre Funktionen meist über Nummern

TEXTS = (  # auffällige Texte: Name, was dafür (klein geschrieben) vorkommen muss, Muster
    ("Internet-Adressen", ("://",), re.compile(r"(?:https?|ftp|wss?)://(?:(?:[\w\-]+\.)+[a-zA-Z]{2,}|localhost)"
                                       r"(?::\d+)?(?:/[^\s\"'<>\\^`{|})\]]{0,160})?(?![\w.])")),
    ("IP-Adressen", (":",), re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}:\d{2,5}\b")),
    ("Befehle", ("cmd", "powershell", "schtasks", "reg", "taskkill", "netsh", "vssadmin", "bcdedit", "wmic", "rundll32",
                 "mshta", "/bin/"), re.compile(
        r"(?:\b(?:cmd(?:\.exe)? /[ck]|powershell|schtasks|reg(?:\.exe)? (?:add|delete)|taskkill|netsh|vssadmin|bcdedit|"
        r"wmic|rundll32|regsvr32|mshta)|(?<![\w/])/bin/(?:ba)?sh)\b.{0,120}", re.I)),
    ("Registrierung", ("hk", "software\\", "system\\"), re.compile(
        r"\b(?:HKEY_\w+|HKLM|HKCU|SOFTWARE|SYSTEM\\CurrentControlSet)\\[^\"\r\n]{3,120}", re.I)),
    ("Pfade", (":\\", "%", "/"), re.compile(
        r"(?:\b[A-Z]:\\|%(?:(?:LOCAL)?APPDATA|TE?MP|USERPROFILE|PROGRAM\w+|ALLUSERSPROFILE|SYSTEM\w+|WINDIR|PUBLIC|"
        r"HOMEPATH)%\\?|(?<![\w/])/(?:etc|usr|home|var|tmp)/)[\w .\\/()\-]{3,120}", re.I)),
    ("E-Mail-Adressen", ("@",), re.compile(r"\b[\w.+\-]{2,}@[\w\-]{2,}(?:\.[a-z]{2,})+\b", re.I)),
)
BORING = re.compile(  # Zertifikate, Formate, Quelltextpfade der Compiler
    r"(?:ocsp|crl|cacerts|certs?|www\.digicert|sectigo|verisign|symantec|globalsign|thawte|entrust|w3\.org|"
    r"schemas\.|purl\.org|xmlsoap|openxmlformats|go\.microsoft\.com/fwlink|microsoft\.com/pki|aka\.ms|"
    r"example\.(?:com|org)|golang\.org|rustc|\.cargo|/usr/local/go|D:\\a\\_work)", re.I)
_ASCII = re.compile(rb"[\x20-\x7e]{5,600}")
_WIDE = re.compile(rb"(?:[\x20-\x7e\xa1-\xff]\x00){5,600}")


@dataclass
class Program:
    path: Path
    size: int
    title: str = ""
    arch: str = ""
    dotnet: bool = False             # der Code steckt als .NET-Code in dieser Datei
    bundle: bool = False             # .NET-Einzeldatei: Programm und Laufzeit zusammen
    built: list = field(default_factory=list)       # womit gebaut bzw. verpackt
    info: dict = field(default_factory=dict)        # Angaben des Herstellers
    imports: dict = field(default_factory=dict)     # Bibliothek → Funktionen
    exports: list = field(default_factory=list)
    sections: list = field(default_factory=list)    # (Name, Größe, Entropie)
    names: set = field(default_factory=set)         # .NET: Namen aus den Metadaten
    signed: bool = False
    admin: str = ""
    pdb: str = ""
    overlay: int = 0                 # Bytes hinter dem eigentlichen Programm
    code_size: int = 0               # Bytes Maschinencode
    hints: list = field(default_factory=list)
    code: Path | None = None         # hier steckt der eigentliche Code, wenn nicht in dieser Datei

    def functions(self):
        return [f for names in self.imports.values() for f in names]


class _Data:
    """Datei im Speicher (mmap); Zugriffe außerhalb sind ein ValueError statt falscher Werte."""

    def __init__(self, m):
        self.m, self.n = m, len(m)

    def num(self, pos: int, size: int = 4, order: str = "little") -> int:
        if pos is None or pos < 0 or pos + size > self.n:
            raise ValueError("zeigt hinter das Ende der Datei")
        return int.from_bytes(self.m[pos:pos + size], order)

    def text(self, pos: int, limit: int = 512) -> str:
        if pos is None or not 0 <= pos < self.n:
            raise ValueError("zeigt hinter das Ende der Datei")
        end = self.m.find(b"\0", pos, pos + limit)
        return self.m[pos:end if end >= 0 else pos + limit].decode("utf-8", "replace")

    def find(self, what: bytes) -> int:
        at = self.m.find(what, 0, HEAD)
        return at if at >= 0 or self.n <= HEAD else self.m.find(what, max(HEAD, self.n - TAIL))


def _entropy(data: bytes) -> float:
    """Bit je Byte: Code und Text liegen unter 7, gepackte oder verschlüsselte Daten knapp unter 8."""
    n = len(data)
    return -sum(c / n * math.log2(c / n) for c in collections.Counter(data).values()) if n else 0.0


# ---------------------------------------------------------------- Windows (PE)

class _PE:
    def __init__(self, d: _Data, p: Program):
        self.d, self.p = d, p
        pe = d.num(0x3C)
        if d.m[pe:pe + 4] != b"PE\0\0":
            raise ToolError(f"{p.path.name} ist ein altes DOS- oder 16-Bit-Programm – das geht hier nicht.")
        opt = pe + 24
        flags, self.plus = d.num(pe + 22, 2), d.num(opt, 2) == 0x20B
        at = opt + (112 if self.plus else 96)
        count = min(16, d.num(at - 4))
        self.dirs = [(d.num(at + 8 * i), d.num(at + 8 * i + 4)) if i < count else (0, 0) for i in range(16)]
        first = opt + d.num(pe + 20, 2)
        self.sections = []
        for i in range(min(d.num(pe + 6, 2), 96)):
            s = first + 40 * i
            name = d.m[s:s + 8].rstrip(b"\0").decode("latin-1")
            self.sections.append((name, *(d.num(s + 8 + 4 * k) for k in range(4))))  # vsize, va, rsize, raw
            if d.num(s + 36) & 0x20000000:  # ausführbar
                p.code_size += d.num(s + 16)
        machine, sub = d.num(pe + 4, 2), d.num(opt + 68, 2)
        p.arch = MACHINES.get(machine, f"unbekannter Prozessor 0x{machine:x}")
        kind = "DLL" if flags & 0x2000 else "Treiber" if sub == 1 else "EXE"
        extra = SUBSYSTEMS.get(sub, "") if kind == "EXE" else ""
        p.title = f"Windows-Programm ({kind}{', ' + extra if extra else ''})"
        self.stub, self.left = d.m[0x40:pe], 30_000  # so viele Importe höchstens lesen
        for step in (self._imports, self._exports, self._resources, self._dotnet, self._debug, self._layout):
            try:  # manche Teile sind bei gepackten oder absichtlich beschädigten Programmen unlesbar
                step()
            except (ValueError, struct.error, IndexError):
                note = "Teile der Datei sind ungewöhnlich aufgebaut (gepackt, geschützt oder beschädigt)."
                if note not in p.hints:
                    p.hints.append(note)

    def at(self, rva: int) -> int:
        for _name, vsize, va, rsize, raw in self.sections:
            if va <= rva < va + max(vsize, rsize):
                return rva - va + raw
        raise ValueError("Adresse in keinem Abschnitt")

    def _thunks(self, rva: int) -> list[str]:
        d, width, out = self.d, 8 if self.plus else 4, []
        pos, top = self.at(rva), 1 << (width * 8 - 1)
        while self.left > 0 and (value := d.num(pos, width)):
            out.append(f"Nr. {value & 0xFFFF}" if value & top else d.text(self.at(value & 0x7FFFFFFF) + 2, 300))
            pos, self.left = pos + width, self.left - 1
        return out

    def _imports(self):
        d = self.d
        for index, step, name_at, table_at in ((1, 20, 12, 0), (13, 32, 4, 16)):  # normale, verzögert geladene
            if not self.dirs[index][0]:
                continue
            pos = self.at(self.dirs[index][0])
            for _ in range(400):
                name, table = d.num(pos + name_at), d.num(pos + table_at) or (d.num(pos + 16) if index == 1 else 0)
                if not name:
                    break
                self.p.imports.setdefault(d.text(self.at(name)), []).extend(self._thunks(table) if table else [])
                pos += step

    def _exports(self):
        if not self.dirs[0][0]:
            return
        d, pos = self.d, self.at(self.dirs[0][0])
        table = self.at(d.num(pos + 32)) if d.num(pos + 24) else 0
        self.p.exports = [d.text(self.at(d.num(table + 4 * i)), 300) for i in range(min(d.num(pos + 24), 20_000))]

    def _resource(self, kind: int) -> bytes:
        """Erste Ressource dieser Art (16 = Version, 24 = Manifest)."""
        d, base = self.d, self.at(self.dirs[2][0]) if self.dirs[2][0] else 0
        pos, wanted = base, kind
        for _level in range(4):
            if not base:
                break
            for i in range(min(d.num(pos + 12, 2) + d.num(pos + 14, 2), 4096)):
                key, target = d.num(pos + 16 + 8 * i), d.num(pos + 20 + 8 * i)
                if wanted in (None, key):
                    break
            else:
                break
            wanted = None
            if not target >> 31:
                at, size = self.at(d.num(base + target)), d.num(base + target + 4)
                return bytes(d.m[at:at + min(size, 1 << 20)])
            pos = base + (target & 0x7FFFFFFF)
        return b""

    def _resources(self):
        blob = self._resource(16)
        for key, label in VERSION_KEYS:
            mark = blob.find(key.encode("utf-16-le") + b"\0\0")
            if mark < 0:
                continue
            start = mark + 2 * len(key) + 2
            while start + 1 < len(blob) and blob[start:start + 2] == b"\0\0" and start - mark < 2 * len(key) + 6:
                start += 2  # auf 4 Bytes ausgerichtet
            end = start
            while end + 1 < len(blob) and blob[end:end + 2] != b"\0\0":
                end += 2
            value = " ".join(blob[start:end].decode("utf-16-le", "replace").split())
            if value and value.isprintable():
                self.p.info[label] = value[:200]
        level = re.search(rb'requestedExecutionLevel[^>]{0,300}?level\s*=\s*["\'](\w+)', self._resource(24))
        if level:
            self.p.admin = ADMIN.get(level.group(1).decode().lower(), "")

    def _dotnet(self):
        if not self.dirs[14][0]:
            return
        d, head = self.d, self.at(self.dirs[14][0])
        root = self.at(d.num(head + 8))
        if d.m[root:root + 4] != b"BSJB":
            raise ValueError("keine .NET-Metadaten")
        self.p.dotnet = True
        if not d.num(head + 16) & 1:
            self.p.hints.append("Enthält neben .NET-Code auch nativen Code (C++/CLI).")
        pos = root + 16 + d.num(root + 12)
        streams = d.num(pos + 2, 2)
        pos += 4
        for _ in range(min(streams, 16)):
            offset, size, name = d.num(pos), d.num(pos + 4), d.text(pos + 8, 32)
            if name == "#Strings":
                heap = bytes(d.m[root + offset:root + offset + min(size, 16 << 20)])
                self.p.names = {n.decode("utf-8", "replace") for n in heap.split(b"\0") if n}
            pos += 8 + (len(name) // 4 + 1) * 4

    def _debug(self):
        d = self.d
        for i in range(min(self.dirs[6][1] // 28, 32) if self.dirs[6][0] else 0):
            entry = self.at(self.dirs[6][0]) + 28 * i
            raw = d.num(entry + 24)
            if d.num(entry + 12) == 2 and d.m[raw:raw + 4] == b"RSDS":
                self.p.pdb = d.text(raw + 24, 400)

    def _layout(self):
        d, end = self.d, 0
        for name, _vsize, _va, rsize, raw in self.sections:
            sample = d.m[raw:raw + min(rsize, 1 << 19)]
            self.p.sections.append((name or "(ohne Namen)", rsize, _entropy(sample)))
            end = max(end, raw + rsize if rsize else 0)
        where, size = self.dirs[4]  # Signatur: Dateiposition statt Adresse
        self.p.signed = bool(size)
        self.p.overlay = max(0, d.n - end - (size if where >= end else 0))
        self.end = end


# ---------------------------------------------------------------- Linux (ELF) und macOS (Mach-O)

def _elf(d: _Data, p: Program):
    wide, order = d.num(4, 1) == 2, "little" if d.num(5, 1) == 1 else "big"
    num = lambda pos, size=4: d.num(pos, size, order)
    word = 8 if wide else 4
    machine, kind = num(18, 2), num(16, 2)
    p.arch = ELF_MACHINES.get(machine, f"unbekannter Prozessor {machine}")
    table = num(40, 8) if wide else num(32)
    step, count, names_at = (num(58, 2), num(60, 2), num(62, 2)) if wide else (num(46, 2), num(48, 2), num(50, 2))
    sections = []
    for i in range(min(count, 200)):
        s = table + step * i
        if wide:
            sections.append((num(s), num(s + 4), num(s + 24, 8), num(s + 32, 8), num(s + 40), num(s + 56, 8)))
        else:
            sections.append((num(s), num(s + 4), num(s + 16), num(s + 20), num(s + 24), num(s + 36)))
    strings = sections[names_at][2] if names_at < len(sections) else 0
    named = [(d.text(strings + n, 80), t, o, z, link, e) for n, t, o, z, link, e in sections]
    libs, interpreter = [], False
    for name, type_, offset, size, link, entry in named:
        if type_ == 1 and name.startswith((".text", ".plt", ".init", ".fini")):
            p.code_size += size
        if type_ != 8 and size and name:
            p.sections.append((name, size, _entropy(d.m[offset:offset + min(size, 1 << 19)])))
        interpreter = interpreter or name == ".interp"
        text = sections[link][2] if link < len(sections) else 0
        if type_ == 6:  # .dynamic
            for i in range(min(size // (2 * word), 1000)):
                if num(offset + 2 * word * i, word) == 1:  # DT_NEEDED
                    libs.append(d.text(text + num(offset + 2 * word * i + word, word)))
        if type_ == 11 and entry:  # .dynsym
            for i in range(1, min(size // entry, 60_000)):
                s = offset + entry * i
                info, index = (num(s + 4, 1), num(s + 6, 2)) if wide else (num(s + 12, 1), num(s + 14, 2))
                symbol = d.text(text + num(s), 300)
                if symbol and info & 15 in (0, 2, 10):
                    (p.exports if index else p.imports.setdefault("Systemfunktionen", [])).append(symbol)
    for lib in libs:
        p.imports.setdefault(lib, [])
    p.title = f"Linux-{'Programm' if kind == 2 or interpreter else 'Bibliothek' if kind == 3 else 'Datei'} (ELF)"
    if not any(t == 2 for _n, t, *_ in named):
        p.hints.append("Ohne Symboltabelle: Die meisten Funktionen haben keinen Namen.")


def _macho(d: _Data, p: Program):
    magic, base = d.m[:4], 0
    if magic in (b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf"):  # für mehrere Prozessoren
        parts = min(d.num(4, 4, "big"), 8)
        kinds = [d.num(8 + 20 * i, 4, "big") for i in range(parts)]
        p.arch = " + ".join(MACHO_MACHINES.get(k, hex(k)) for k in kinds)
        base = d.num(16, 4, "big")
        magic = d.m[base:base + 4]
    if magic not in (b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe"):
        raise ToolError(f"{p.path.name} ist kein lesbares Programm (evtl. eine Java-Klasse).")
    wide = magic[0] == 0xCF
    cpu, kind = d.num(base + 4), d.num(base + 12)
    p.arch = p.arch or MACHO_MACHINES.get(cpu, hex(cpu))
    p.title = f"macOS-{ {2: 'Programm', 6: 'Bibliothek', 8: 'Erweiterung'}.get(kind, 'Datei')} (Mach-O)"
    pos = base + (32 if wide else 28)
    for _ in range(min(d.num(base + 16), 500)):
        command, size = d.num(pos) & 0x7FFFFFFF, d.num(pos + 4)
        if command in (0xC, 0x18, 0x1F):  # LC_LOAD_DYLIB (auch schwach, weitergereicht)
            p.imports.setdefault(d.text(pos + d.num(pos + 8), 300), [])
        if command == 0x1D:
            p.signed = True
        if command in (1, 0x19) and d.m[pos + 8:pos + 15] == b"__TEXT\0":
            p.code_size = d.num(pos + 48, 8) if command == 0x19 else d.num(pos + 36)
        if command == 2:  # LC_SYMTAB
            symbols, count, strings = (d.num(pos + k) for k in (8, 12, 16))
            entry = 16 if wide else 12
            for i in range(min(count, 60_000)):
                s = base + symbols + entry * i
                type_ = d.num(s + 4, 1)
                if type_ & 0xE0 or not type_ & 1:  # nur Verknüpfungen nach außen, keine Fehlersuch-Einträge
                    continue
                name = d.text(base + strings + d.num(s), 300).removeprefix("_")
                (p.exports if type_ & 0x0E else p.imports.setdefault("Systemfunktionen", [])).append(name)
        if size < 8:
            break
        pos += size


# ---------------------------------------------------------------- Womit gebaut, wo steckt der Code?

def _pyinstaller(d: _Data, p: Program):
    """Hauptskript und Python-Fassung aus dem angehängten PyInstaller-Archiv."""
    at = d.m.rfind(PYI_COOKIE)
    length, toc, toc_size, version = struct.unpack("!IIII", d.m[at + 8:at + 24])
    start = at + 88 - length
    pos, end, scripts, files = start + toc, start + toc + toc_size, [], 0
    while pos < end and files < 20_000:
        size = struct.unpack("!I", d.m[pos:pos + 4])[0]
        if size < 19:
            break
        name, kind = d.m[pos + 18:pos + size].split(b"\0")[0].decode("utf-8", "replace"), d.m[pos + 17:pos + 18]
        if kind == b"s" and not name.startswith("pyi"):
            scripts.append(name)
        pos, files = pos + size, files + 1
    python = f"{version // 100}.{version % 100}" if version >= 100 else f"{version // 10}.{version % 10}"
    p.hints.append(f"In Python {python} geschrieben und mit PyInstaller verpackt (Hauptskript: "
                   f"{', '.join(scripts[:5]) or 'unbekannt'}). Der Python-Code liegt übersetzt in der Datei; "
                   "programm_dekompilieren zeigt hier nur das Startprogramm.")


def _where_is_the_code(d: _Data, p: Program):
    folder, stem = p.path.parent, p.path.stem
    if not p.dotnet and d.find(BUNDLE) >= 8:
        beside = folder / f"{stem}.dll"
        if beside.is_file():
            p.code = beside
            p.hints.append(f"Nur ein Startprogramm – der eigentliche .NET-Code steckt in {beside.name} daneben.")
    for data in (folder / f"{stem}_Data" / "Managed" / "Assembly-CSharp.dll", folder / "GameAssembly.dll"):
        if data.is_file():
            p.code = data
            p.hints.append("Ein Unity-Spiel: " + (
                f"Der Spielcode (C#) steckt in {data.relative_to(folder)}." if data.name.startswith("Assembly") else
                "Der Spielcode wurde in nativen Code übersetzt (IL2CPP) und steckt in GameAssembly.dll."))
            break
    for resources in (folder / "resources", folder.parent / "Resources"):
        for app in (resources / "app.asar", resources / "app"):
            if app.is_file() or (app / "package.json").is_file():
                p.code = app
                p.built = ["Electron (Chromium)"]
                p.hints.append(f"Der eigentliche Code (JavaScript) steckt in {app.relative_to(resources.parent)}"
                               + (" – mit programm_dekompilieren lesbar." if app.is_file() else " – normale Dateien."))
                return


def _built_with(d: _Data, p: Program, pe: _PE | None):
    built = []
    mark = d.find(BUNDLE) if not p.dotnet else -1
    if mark >= 8 and d.num(mark - 8, 8):
        p.dotnet = p.bundle = True
        built.append("C#/.NET (alles in einer Datei)")
        p.hints.append("Der eigentliche .NET-Code steckt zusammen mit der Laufzeit in dieser Datei – mit "
                       "programm_dekompilieren lesbar.")
    elif p.dotnet:
        frame = re.search(rb"\.NET(Framework|CoreApp|Standard),Version=v([\d.]+)", d.m[:HEAD])
        version = frame.group(2).decode() if frame else ""
        old = frame.group(1) == b"Framework" if frame else "mscorlib" in p.names and "System.Runtime" not in p.names
        built.append("C#/.NET" + (" Framework" if old else "") + (f" {version}" if version else ""))
        built += [f"verschleiert mit {tool}" for mark, tool in OBFUSCATORS.items() if mark in p.names]
    built += [SECTIONS[n.lower()] for n, *_ in p.sections if n.lower() in SECTIONS]
    libs = {lib.lower() for lib in p.imports}
    built += [label for lib, label in LIBRARIES.items() if lib in libs]
    for trace, label in TRACES:
        if d.find(trace) >= 0:
            built.append(label)
    if pe and pe.stub.find(b"Rich") >= 0 and not any("C" in b[:2] or b in ("Go", "Rust") for b in built):
        built.append("C/C++ (Visual Studio)")
    p.built = list(dict.fromkeys(built))
    for name, size, entropy in p.sections:
        if entropy > 7.2 and size > 20_000 and name in (".text", "CODE", "UPX1", "") and not p.dotnet:
            p.hints.append(f"Der Code-Abschnitt {name} ist gepackt oder verschlüsselt – lesbar wird er erst nach dem "
                           "Entpacken.")
    if p.overlay > 200_000 and not p.bundle:
        head = d.m[d.n - p.overlay:d.n - p.overlay + 8] if not p.signed else d.m[pe.end:pe.end + 8] if pe else b""
        what = {b"PK": "ein ZIP-Archiv", b"7z": "ein 7-Zip-Archiv", b"MS": "ein CAB-Archiv"}.get(head[:2], "Daten")
        p.hints.append(f"Hinter dem Programm hängen {size_text(p.overlay)} – {what} (typisch für Installer und "
                       "Selbstentpacker).")
    if d.find(PYI_COOKIE) >= 0:
        try:
            _pyinstaller(d, p)
        except (struct.error, ValueError, IndexError):
            pass


# ---------------------------------------------------------------- Texte

def _strings(d: _Data):
    """Lesbare Texte (8 und 16 Bit je Zeichen) der Reihe nach."""
    for start, end in ((0, min(d.n, HEAD)), (max(HEAD, d.n - TAIL), d.n)):
        if start < end:
            for m in _ASCII.finditer(d.m, start, end):
                yield m.group().decode("latin-1")
            for m in _WIDE.finditer(d.m, start, end):
                yield m.group().decode("utf-16-le", "replace")


def _remarkable(d: _Data) -> dict[str, list[str]]:
    found, end = {name: {} for name, *_ in TEXTS}, time.monotonic() + TEXT_SECONDS
    for text in _strings(d):
        if time.monotonic() > end:
            break
        low = text.lower()
        for name, needs, rx in TEXTS:
            for m in rx.finditer(text) if any(n in low for n in needs) else ():
                hit = m.group().strip().rstrip(".,;")
                if re.match(r"\w+://www\.[\w\-]+(?![\w.\-])", hit):  # „http://www.style“ aus dem Brotli-Wörterbuch
                    continue
                if not BORING.search(hit) and len(found[name]) < 400:
                    found[name].setdefault(hit[:LINE])
    return {name: list(hits) for name, hits in found.items() if hits}


def _search(d: _Data, wanted: str) -> str:
    low, hits, count = wanted.lower(), {}, 0
    for text in _strings(d):
        at = text.lower().find(low)
        if at >= 0:
            count += 1
            if len(hits) < FOUND_MAX:
                hits.setdefault(text[max(0, at - 100):at + 160].strip())
    if not hits:
        return f"Kein Text mit „{wanted}“ in der Datei."
    more = f" (die ersten {len(hits)})" if count > len(hits) else ""
    return f"{count} Texte mit „{wanted}“{more}:\n" + "\n".join(f"- {h}" for h in hits)


# ---------------------------------------------------------------- Electron-Archiv (.asar)

def asar_files(path: Path) -> tuple[dict[str, tuple[int, int]], int]:
    """({Name: (Position, Größe)}, Anfang der Daten) – Dateien außerhalb des Archivs fehlen."""
    with open(path, "rb") as f:
        sizes = f.read(16)
        if len(sizes) < 16:
            raise ToolError(f"{path.name} ist kein Electron-Archiv.")
        four, header, _obj, length = struct.unpack("<4I", sizes)
        if four != 4 or length > header or header > 256 << 20:
            raise ToolError(f"{path.name} ist kein Electron-Archiv.")
        try:
            tree = json.loads(f.read(length))
        except ValueError:
            raise ToolError(f"Das Verzeichnis von {path.name} ist nicht lesbar.") from None
    out, stack = {}, [("", tree)]
    while stack:
        prefix, node = stack.pop()
        for name, item in (node.get("files") or {}).items() if isinstance(node, dict) else ():
            if isinstance(item, dict) and "files" in item:
                stack.append((f"{prefix}{name}/", item))
            elif isinstance(item, dict) and str(item.get("offset", "")).isdigit():
                out[prefix + name] = (int(item["offset"]), int(item.get("size") or 0))
    return dict(sorted(out.items())), 8 + header


# ---------------------------------------------------------------- Zusammen

_cache: collections.OrderedDict = collections.OrderedDict()
_cache_lock = threading.Lock()


def stamp(path: Path) -> tuple:
    """Schlüssel für gemerkte Ergebnisse: ändert sich mit der Datei."""
    s = path.stat()
    return str(path), s.st_size, s.st_mtime_ns


def is_program(path: Path) -> bool:
    """Am Anfang der Datei erkannt (Linux- und Mac-Programme haben keine Endung)."""
    try:
        with open(path, "rb") as f:
            head = f.read(4)
    except OSError:
        return False
    return head[:2] == b"MZ" or head == b"\x7fELF" or head in (b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe") or (
        head in (b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf") and path.suffix.lower() != ".class")


def look(path: Path) -> Program:
    """Aufbau eines Programms (das Ergebnis wird gemerkt)."""
    key = stamp(path)
    with _cache_lock:
        if key in _cache:
            return _cache[key]
    p = Program(path, key[1])
    if p.size < 64:
        raise ToolError(f"{path.name} ist kein Programm.")
    with open(path, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as m:
        d, pe = _Data(m), None
        try:
            if m[:2] == b"MZ":
                pe = _PE(d, p)
            elif m[:4] == b"\x7fELF":
                _elf(d, p)
            elif m[:4] in (b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe", b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf"):
                _macho(d, p)
            else:
                raise ToolError(f"{path.name} ist kein Programm (weder EXE/DLL noch ELF, Mach-O oder .asar).")
        except (ValueError, struct.error, IndexError) as e:
            raise ToolError(f"{path.name} ist beschädigt oder ungewöhnlich aufgebaut: {e}.") from None
        _built_with(d, p, pe)
        _where_is_the_code(d, p)
    with _cache_lock:
        _cache[key] = p
        while len(_cache) > 40:
            _cache.popitem(last=False)
    return p


def short(items, limit: int, sep: str = ", ") -> str:
    """Aneinandergereiht bis limit Zeichen, dann „… und 12 weitere“."""
    items, used, n = list(items), 0, 0
    while n < len(items) and used + len(items[n]) + len(sep) <= limit:
        used += len(items[n]) + len(sep)
        n += 1
    n = max(n, 1)
    return sep.join(items[:n]) + (f" … und {len(items) - n} weitere" if n < len(items) else "")


def areas(p: Program) -> list[tuple[str, list[str]]]:
    """Was das Programm benutzt, nach Bereichen."""
    names = sorted({f.strip("_") for f in p.functions() if not f.startswith("Nr. ")} | p.names)
    out = []
    for area, rx in AREAS:
        hits = [n for n in names if rx.match(n)]
        if area == "Netzwerk" and SOCKET_LIBS & {lib.lower() for lib in p.imports}:
            hits.append("Winsock")
        if hits:
            out.append((area, hits))
    return out


def signature(path: Path) -> str:
    """Windows prüft die Signatur; ohne Windows "" (nur vorhanden oder nicht)."""
    if not plattform.WINDOWS:
        return ""
    r = plattform.ps_json("$s = Get-AuthenticodeSignature -LiteralPath " + plattform.ps_quote(path)
                          + "; [pscustomobject]@{s = [string]$s.Status; n = [string]$s.SignerCertificate.Subject} "
                          "| ConvertTo-Json -Compress", 20)
    if not isinstance(r, dict):
        return ""
    who = re.search(r'\b(?:O|CN)=("[^"]+"|[^,]+)', r.get("n") or "")
    who = f" von {who.group(1).strip(chr(34))}" if who else ""
    return {"Valid": f"gültig{who}", "NotSigned": "keine", "HashMismatch": f"UNGÜLTIG – die Datei wurde nach dem "
            f"Signieren verändert{who}", "NotTrusted": f"nicht vertrauenswürdig{who}"}.get(
        r.get("s"), f"vorhanden, aber nicht bestätigt{who}")


def headline(p: Program) -> str:
    return f"{p.title}, {p.arch}, {size_text(p.size)}" + (f", gebaut mit {', '.join(p.built)}" if p.built else "")


def report(path: Path, search: str = "", check_signature: bool = True) -> str:
    """Bericht für das Modell; mit search nur die Texte, in denen der Begriff vorkommt."""
    if path.is_dir():
        return _folder(path)
    if path.suffix.lower() == ".asar":
        files, _start = asar_files(path)
        own = [f for f in files if not f.startswith("node_modules/")]
        return (f"{path.name}: Electron-Archiv mit {len(files)} Dateien, {len(own)} davon eigener Code (JavaScript). "
                f"Lesen mit programm_dekompilieren.\n{short(own, 3000)}")
    p = look(path)
    with open(path, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as m:
        if search.strip():
            return f"{path.name} – {_search(_Data(m), search.strip())}"
        texts = _remarkable(_Data(m))
    windows = p.title.startswith("Windows")
    signed = signature(path) if check_signature and windows else ""
    lines = [f"{path.name} – {headline(p)}"]
    if p.info:
        lines.append("Angaben des Herstellers: " + "; ".join(f"{k}: {v}" for k, v in p.info.items()))
    if windows or p.signed:
        lines.append(f"Signatur: {signed or ('vorhanden, nicht geprüft' if p.signed else 'keine')}"
                     + (f" · Rechte: {p.admin}" if p.admin else ""))
    lines += [f"Hinweis: {hint}" for hint in p.hints]
    if p.pdb:
        lines.append(f"Projekt beim Hersteller: {p.pdb}")
    used = areas(p) if not p.bundle else []  # dort nur die der .NET-Laufzeit
    if used:
        lines.append("Was es benutzt:")
        lines += [f"- {area}: {short(hits, 260)}" for area, hits in used]
    if p.imports and not p.bundle:
        libs = {}
        for lib, names in p.imports.items():  # Windows teilt seine eigenen in viele kleine auf
            lib = "Windows (api-ms-win-…)" if lib.lower().startswith(("api-ms-win-", "ext-ms-")) else lib
            libs[lib] = libs.get(lib, 0) + len(names)
        lines.append("Bibliotheken und Zahl der Funktionen: "
                     + short((f"{lib} {n}" if n else lib for lib, n in libs.items()), 600))
    if p.exports:
        lines.append(f"Stellt {len(p.exports)} Funktionen bereit: {short(p.exports, 450)}")
    if "Go" in p.built:  # dort hängen alle Texte ohne Trennung aneinander
        texts = {k: v for k, v in texts.items() if k == "Internet-Adressen"}
    lines += [f"{name}: {short(hits, 600, ' | ')}" for name, hits in texts.items()]
    if p.sections:
        lines.append("Aufbau: " + short([f"{n} {size_text(s)}" for n, s, _e in p.sections if s], 300))
    return "\n".join(lines)


def _folder(folder: Path) -> str:
    """Ein Ordner: je Programm eine Zeile."""
    files = [f for f in folder.iterdir() if f.is_file() and (f.suffix.lower() in SUFFIXES or (
        not f.suffix and is_program(f)))]
    if not files:
        return f"In {folder.name} liegen keine Programme (Unterordner wurden nicht durchsucht)."
    files.sort(key=lambda f: (f.suffix.lower() not in (".exe", ""), -f.stat().st_size))
    lines = [f"{len(files)} Programme und Bibliotheken in {folder.name}:"]
    for f in files[:FOLDER_MAX]:
        try:
            if f.suffix.lower() == ".asar":
                lines.append(f"- {f.name}: Electron-Archiv")
                continue
            p = look(f)
            what = ", ".join(filter(None, (p.info.get("Beschreibung") or p.info.get("Produkt"), p.info.get("Version"))))
            lines.append(f"- {f.name}: {headline(p)}{' – ' + what if what else ''}")
        except (ToolError, OSError) as e:
            lines.append(f"- {f.name}: {e}")
    if len(files) > FOLDER_MAX:
        lines.append(f"… und {len(files) - FOLDER_MAX} weitere")
    return "\n".join(lines)
