"""Programme in Quelltext zurückübersetzen, ohne sie zu starten (Werkzeug programm_dekompilieren): .NET mit ILSpy (C#),
alles andere mit radare2 und dem Decompiler aus Ghidra (C-ähnlich), Electron-Archive (.asar) direkt. ILSpy und radare2
lädt Monhip auf Wunsch in fester Fassung mit Prüfsumme nach server/ – nur aus dem Programm, nie im Installer.
Namen aus der Datei oder vom Modell gehen nie in radare2-Befehle, nur Adressen als Zahl."""

import bisect
import collections
import json
import os
import platform
import re
import secrets
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import downloads
import engines
import llamacpp
import plattform
import programmblick
from fehler import ToolError
from i18n import tr
from speicher import size_text

SERVER_DIR = llamacpp.SERVER_DIR
VERSIONS = {"ilspy": "11.3.0", "radare2": "6.2.6"}
_NUGET = "https://api.nuget.org/v3-flatcontainer/ilspycmd.{0}/11.3.0.10298/ilspycmd.{0}.11.3.0.10298.nupkg"
_RADARE = "https://github.com/radareorg/radare2/releases/download/6.2.6/"
_GHIDRA = "https://github.com/radareorg/r2ghidra/releases/download/6.2.6/r2ghidra-6.2.6-"
PACKAGES = {  # (Programm, System) → [(Name beim Entpacken, Adresse, Größe, Prüfsumme)]
    ("ilspy", "windows-x64"): [
        ("ilspy.zip", _NUGET.format("win-x64"), 9_185_987,
         "c4ba6a51bbf3cea9d5411622b845a5506267e91e8da6ec2620ee3f60fbacb8c9")],
    ("ilspy", "linux-x64"): [
        ("ilspy.zip", _NUGET.format("linux-x64"), 10_113_086,  # SHA-512 laut NuGet
         "1cb4b6d9dc7a1f1073e1bfe51e2e296a972aa1e020326d4b20478f5dd98d4775"
         "c0dfba437298e71f3eba594ed4d61e89f783981b65c109fede24cf516a35bf3b")],
    ("radare2", "windows-x64"): [
        ("radare2.zip", _RADARE + "radare2-6.2.6-w64.zip", 13_966_774,
         "c648e354dd584b14ba31d0244feb338c7506eb5b55b8cb4f09b06ee0507de54f"),
        ("r2ghidra.zip", _GHIDRA + "windows-x86-64.zip", 11_606_269,
         "80fb4fb2c5112974945f4872f9f5e683041c45b943853350a43d5d92f874f5fa")],
    ("radare2", "linux-x64"): [
        ("radare2.deb", _RADARE + "radare2_6.2.6_amd64.deb", 8_886_404,
         "0dddf90e217e38a6a658881b9ec7e217198487c75b7f82a332b3cbd30834636f"),
        ("r2ghidra.zip", _GHIDRA + "linux-x86-64.zip", 17_552_235,
         "eba7384221594308a434eedda958e16f07c95fdf3938474e16b3978c0d3d053b")],
    ("radare2", "linux-arm64"): [
        ("radare2.deb", _RADARE + "radare2_6.2.6_arm64.deb", 8_361_124,
         "527a8c8a970d5d5013d46ba20d50ef884e33650285c9b3ced64f225b87b7573d"),
        ("r2ghidra.zip", _GHIDRA + "linux-arm-64.zip", 17_578_733,
         "91053ea6d56900ee422d0854907d430fa689fed8059d880073ba9569d04d747d")],
}
NAMES = {"ilspy": tr('ILSpy – für .NET-Programme (C#), MIT-Lizenz'),
         "radare2": tr('radare2 mit dem Decompiler aus Ghidra – für alle anderen Programme, LGPL/GPL-Lizenz')}
_REQUIRED = {"ilspy": plattform.exe("ilspycmd"), "radare2": f"bin/{plattform.exe('radare2')}"}
_FOLDER_RE = re.compile(r"(ilspy|radare2)-(\d[\d.]*)$")  # server/radare2-6.2.6

PAGE_LINES, PAGE_CHARS = 400, 17_000  # Quelltext je Aufruf
LIST_CHARS = 11_000                   # Liste der Klassen bzw. Funktionen je Aufruf
MAX_CODE = 40 << 20                   # mehr nativer Code: keine Liste, nur einzelne Funktionen
MAX_AT_ONCE = 8                       # Funktionen bzw. Klassen in einem Aufruf
MAX_EXPORT = 3000                     # Funktionen in einer Datei
TIMEOUT = 240                         # Sekunden je Programmlauf
EXPORT_TIMEOUT = 900


# ---------------------------------------------------------------- Die Programme finden und laden

def _system() -> str:
    machine = platform.machine().lower()
    arm = machine in ("arm64", "aarch64")
    x64 = machine in ("amd64", "x86_64", "x64")
    if plattform.WINDOWS:  # Windows auf ARM führt die x64-Fassung aus
        return "windows-x64" if x64 or arm else ""
    return ("linux-x64" if x64 else "linux-arm64" if arm else "") if plattform.LINUX else ""


def _own(tool: str) -> Path:
    return SERVER_DIR / f"{tool}-{VERSIONS[tool]}" / _REQUIRED[tool]


def find(tool: str) -> Path | None:
    """Monhips eigene Fassung, sonst eine aus dem System (Linux, macOS)."""
    own = _own(tool)
    if own.is_file():
        return own
    system = None if plattform.WINDOWS else plattform.which("ilspycmd" if tool == "ilspy" else "radare2")
    return Path(system) if system else None


def plan(tool: str) -> dict:
    files = PACKAGES.get((tool, _system()))
    if not files:
        way = ("dotnet tool install -g ilspycmd" if tool == "ilspy" else
               "brew install radare2 && r2pm -U && r2pm -ci r2ghidra" if plattform.MAC else
               "radare2 und r2ghidra aus der Paketverwaltung")
        raise ToolError("Für dieses System gibt es keinen fertigen Decompiler zum Herunterladen. Der Nutzer kann ihn "
                        f"selbst installieren: {way}")
    return {"tool": tool, "target": SERVER_DIR / f"{tool}-{VERSIONS[tool]}", "files": files,
            "size": sum(f[2] for f in files)}


def question(p: dict) -> str:
    """Rückfrage vor dem Download."""
    hosts = sorted({f[1].split("/")[2] for f in p["files"]})
    return tr('Dafür fehlt noch ein Zusatzprogramm:\n{0}, Version {1}\n\n{2} von {3} – jetzt herunterladen?\n\n'
              'Es liest Programme nur und startet sie nicht. Fremde Programme darfst du nur in engen Grenzen '
              'dekompilieren (§ 69e UrhG) – eigene immer.', NAMES[p["tool"]], VERSIONS[p["tool"]],
              size_text(p["size"]), ", ".join(hosts))


def install(p: dict, progress, cancel):
    SERVER_DIR.mkdir(parents=True, exist_ok=True)
    downloads.clean_leftovers(SERVER_DIR)
    downloads.install_zips(p["files"], p["target"], _REQUIRED[p["tool"]], progress, cancel, total=p["size"])
    downloads.remove_older(p["target"], _FOLDER_RE, family=lambda m: m.group(1))


# ---------------------------------------------------------------- Ausführen

def _run(args: list, exe: Path, stop, timeout: float, env: dict | None = None, progress=None) -> tuple[int, str]:
    """(Rückgabewert, Ausgabe). „Stopp“ und das Zeitlimit beenden das Programm sofort."""
    proc = plattform.popen([str(a) for a in args], bound=True, env=env or plattform.program_env(exe),
                           cwd=str(exe.parent), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT)
    out: list[bytes] = []
    reader = threading.Thread(target=lambda: out.append(proc.stdout.read()), daemon=True)
    reader.start()
    started, told = time.monotonic(), 0
    try:
        while reader.is_alive():
            reader.join(0.1)
            if stop is not None and stop.is_set():
                raise engines.Cancelled(tr('Abgebrochen.'))
            seconds = time.monotonic() - started
            if seconds > timeout:
                raise ToolError(f"Nach {timeout:.0f} s abgebrochen – das Programm ist zu groß oder zu verschachtelt.")
            if progress and seconds - told >= 2:
                told = seconds
                progress(int(seconds))
        proc.wait(10)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(10)
        reader.join(5)
        if not reader.is_alive():
            proc.stdout.close()
    return proc.returncode, b"".join(out).decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n")


_cache: collections.OrderedDict = collections.OrderedDict()
_cache_lock = threading.Lock()


def _remembered(path: Path, make, part: str = ""):
    """Die letzten Ergebnisse merken: Analyse je Datei, dazu Quelltext, den das Modell seitenweise liest."""
    key = (*programmblick.stamp(path), part)
    with _cache_lock:
        if key in _cache:
            _cache.move_to_end(key)
            return _cache[key]
    value = make()
    with _cache_lock:
        _cache[key] = value
        while len(_cache) > 8:
            _cache.popitem(last=False)
    return value


def _page(text: str, start: int) -> tuple[str, int, int]:
    """(Ausschnitt ab Zeile start, letzte Zeile, alle Zeilen)."""
    lines = text.strip("\n").split("\n")
    start = max(1, min(start, len(lines)))
    end, used = start - 1, 0
    while end < len(lines) and end - start + 1 < PAGE_LINES and used + min(len(lines[end]), 2000) < PAGE_CHARS:
        used += min(len(lines[end]), 2000) + 1
        end += 1
    end = max(end, start)
    return "\n".join(ln if len(ln) <= 2000 else ln[:2000] + " …" for ln in lines[start - 1:end]), end, len(lines)


def _more(end: int, total: int) -> str:
    return f"\n…(Zeile {end} von {total} – weiter mit start={end + 1})" if end < total else ""


# ---------------------------------------------------------------- .NET (ILSpy)

KINDS = {"Class": "Klassen", "Interface": "Schnittstellen", "Struct": "Strukturen", "Delegate": "Delegaten",
         "Enum": "Aufzählungen"}
_TYPE = re.compile(r"(?:\[[^\]]*\] ?)*(?:(?:public|internal|private|protected|static|sealed|abstract|partial|readonly|"
                   r"ref|unsafe|new|file) )*(?:class|struct|interface|enum|record(?: struct)?|delegate [^(]+?) ?"
                   r"(?<=\s)([\w@]+)")


@dataclass
class _Net:
    entry: str = ""                                    # .NET-Einzeldatei: diese DLL darin
    others: list = field(default_factory=list)         # weitere eigene DLLs in der Einzeldatei
    types: list = field(default_factory=list)          # (Art, Name)
    text: str = ""                                     # ganzer Quelltext (erst bei der ersten Suche)


def _ilspy(path: Path, *args, stop=None, timeout=TIMEOUT, progress=None) -> str:
    exe = find("ilspy")
    if not exe:
        raise ToolError("ILSpy fehlt.")
    env = {**plattform.program_env(exe), "DOTNET_SYSTEM_GLOBALIZATION_INVARIANT": "1", "DOTNET_NOLOGO": "1"}
    own = ["--disable-updatecheck"] if exe == _own("ilspy") else []
    _code, out = _run([exe, *own, *args, path], exe, stop, timeout, env, progress)
    if "MetadataFileNotSupportedException" in out[:400] or "BadImageFormatException" in out[:400]:
        raise ToolError(f"{path.name} enthält keinen lesbaren .NET-Code (evtl. verschlüsselt oder beschädigt).")
    return out


def _net(path: Path, stop, entry: str = "") -> _Net:
    def make():
        net, out = _Net(), _ilspy(path, "-l", "cisde", stop=stop)
        if entry:
            net.entry, out = entry, _ilspy(path, "--bundle-entry", entry, "-l", "cisde", stop=stop)
        elif "single-file bundle" in out[:200]:
            names = re.findall(r"^\s+(\S+\.(?:dll|exe))(\s+\(entry point\))?", out, re.M | re.I)
            net.entry = next((n for n, main in names if main), names[0][0] if names else "")
            net.others = [n for n, main in names if not main and not n.startswith(("System.", "Microsoft.", "mscorlib",
                                                                                   "netstandard", "WindowsBase"))]
            out = _ilspy(path, "--bundle-entry", net.entry, "-l", "cisde", stop=stop)
        for line in out.splitlines():
            kind, _, name = line.partition(" ")
            if kind in KINDS and "<" not in name and ".!" not in name:  # „<>c“ und „!Xaml“ macht der Compiler
                net.types.append((kind, name.strip()))
        return net
    return _remembered(path, make, entry)


def _entry(net: _Net) -> list[str]:
    return ["--bundle-entry", net.entry] if net.entry else []


def _plain(name: str) -> str:
    """„System.List`1+Enumerator“ → „System.List.Enumerator“"""
    return re.sub(r"`\d+|<[^<>]*>", "", name).replace("+", ".").strip(" .()")


def _find_type(net: _Net, wanted: str) -> tuple[str, str]:
    """(Name für ILSpy, Methode oder Unterklasse) – auch für Namen ohne Namensraum."""
    table: dict[str, str] = {}
    for _kind, name in net.types:
        table.setdefault(_plain(name), name)
    want, member = _plain(wanted), ""
    while want:
        hits = [want] if want in table else [n for n in table if n.lower().endswith("." + want.lower())
                                             or n.lower() == want.lower()]
        top = [n for n in hits if "+" not in table[n]] or hits
        if len(top) == 1:
            outer, _, inner = table[top[0]].partition("+")  # ILSpy zeigt Unterklassen in ihrer äußeren Klasse
            return outer, member or _plain(inner).rpartition(".")[2]
        if top:
            raise ToolError(f"„{want}“ ist nicht eindeutig: {', '.join(top[:12])}")
        want, _, tail = want.rpartition(".")
        member = member or tail
    last = _plain(wanted).rpartition(".")[2].lower()
    near = [n for n in table if last in n.lower()][:12]
    raise ToolError(f"„{wanted}“ gibt es nicht." + (f" Ähnlich: {', '.join(near)}" if near else
                                                    " Ohne name kommt die Liste, mit suche wird der Code durchsucht."))


def _declared(line: str) -> str:
    """Name, den eine Zeile auf Klassen-Ebene vereinbart („public int Zahl { get; }“ → „Zahl“)."""
    head = re.split(r"\(|=|;|\{|\bwhere\b", line.strip(), maxsplit=1)[0]
    m = re.search(r"([\w@~]+)(?:<[^<>]*>)?\s*$", head)
    return m.group(1) if m else ""


def _members(code: str) -> list[tuple[str, int, int]]:
    """[(Name, erste, letzte Zeile)] der Methoden, Felder und Unterklassen – ILSpy rückt sie um genau einen Tab ein."""
    lines, out, first = code.split("\n"), [], None
    for i, line in enumerate(lines):
        if not re.match(r"\t[^\s{}/]", line):
            continue
        if line.startswith("\t["):  # Attribut über der Vereinbarung
            first = i if first is None else first
            continue
        end = i
        if not line.rstrip().endswith(";"):
            while end + 1 < len(lines) and not lines[end].startswith("\t}"):
                end += 1
        out.append((_declared(_TYPE.match(line.strip()).group(1) if _TYPE.match(line.strip()) else line),
                    first if first is not None else i, end))
        first = None
    return out


def _net_code(path: Path, net: _Net, wanted: str, start: int, stop) -> str:
    type_, member = _find_type(net, wanted)
    code = _ilspy(path, *_entry(net), "-t", type_, stop=stop)
    shown, title = code, _plain(type_)
    members = _members(code)
    if member:
        lines = code.split("\n")
        hits = [(a, b) for name, a, b in members if name.lower() == member.lower()]
        if not hits:
            raise ToolError(f"{title} hat kein „{member}“. Vorhanden: "
                            + ", ".join(dict.fromkeys(n for n, *_ in members if n))[:3000])
        shown, title = "\n\n".join("\n".join(lines[a:b + 1]) for a, b in hits), f"{title}.{member}"
    page, end, total = _page(shown, start)
    note = _more(end, total)
    if note and not member and start == 1:
        note += "\nEinzeln abrufbar (name=\"Klasse.Methode\"): " + ", ".join(
            dict.fromkeys(n for n, *_ in members if n))[:2500]
    return f"// {title}\n{page}{note}"


def _outline(text: str) -> tuple[list[int], list[str]]:
    """Zeilen, ab denen etwas beginnt, und wie es heißt („Namensraum.Klasse.Methode“)."""
    space, depth, kind, starts, names = "", 0, "", [], []
    for no, line in enumerate(text.split("\n")):
        if line.startswith("namespace "):
            space, depth, kind = line[10:].rstrip("; {"), 0 if line.endswith(";") else 1, ""
        elif line == "}" and depth:
            space, depth, kind = "", 0, ""
        else:
            indent = len(line) - len(line.lstrip("\t"))
            body = line[indent:]
            if indent > depth + 1 or not body or body[0] in "{}[/ ":
                continue
            m = _TYPE.match(body) if indent == depth else None
            if m:
                kind = f"{space}.{m.group(1)}".lstrip(".")
                starts.append(no)
                names.append(kind)
            elif kind and indent == depth + 1 and (name := _declared(body)):
                starts.append(no)
                names.append(f"{kind}.{name}")
    return starts, names


def _net_search(path: Path, net: _Net, wanted: str, start: int, stop, progress) -> str:
    text = net.text or _ilspy(path, *_entry(net), stop=stop, progress=progress)
    if len(text) < 64 << 20:
        net.text = text
    starts, names = _outline(text)
    low, hits = wanted.lower(), []
    types = [_plain(n) for _k, n in net.types if low in n.lower()]
    for no, line in enumerate(text.split("\n")):
        if low in line.lower() and not line.startswith(("using ", "namespace ")):
            i, at = bisect.bisect_right(starts, no) - 1, line.lower().find(low)
            shown = line if len(line) < 220 else line[max(0, at - 90):at + 130]
            hits.append(f"{names[i] if i >= 0 else '(Kopf)'}: {shown.strip()}")
    if not hits and not types:
        return f"„{wanted}“ kommt im Quelltext von {net.entry or path.name} nicht vor."
    head = [f"„{wanted}“ in {net.entry or path.name}: {len(hits)} Stellen im Quelltext (Klasse.Methode: Zeile)"]
    if types:
        head.append("Klassen mit diesem Namen: " + programmblick.short(types, 1200))
    return "\n".join(head) + "\n" + _slice(hits, start)


def _slice(rows: list[str], start: int, limit: int = LIST_CHARS) -> str:
    """Einträge ab Nummer start, bis limit Zeichen voll sind."""
    start = max(1, min(start, max(1, len(rows))))
    end, used = start - 1, 0
    while end < len(rows) and used + len(rows[end]) < limit:
        used += len(rows[end]) + 1
        end += 1
    end = max(end, min(start, len(rows)))
    more = f"\n…(Eintrag {end} von {len(rows)} – weiter mit start={end + 1}, oder mit suche eingrenzen)"
    return "\n".join(rows[start - 1:end]) + (more if end < len(rows) else "")


def _net_list(path: Path, net: _Net, start: int) -> str:
    spaces: dict[str, dict[str, list]] = {}
    for kind, name in net.types:
        if "+" not in name:
            space, _, short = _plain(name).rpartition(".")
            spaces.setdefault(space, {}).setdefault(kind, []).append(short)
    rows = []
    for space, kinds in sorted(spaces.items()):
        for kind in KINDS:
            names = sorted(kinds.get(kind, ()))
            for i in range(0, len(names), 60):  # lange Aufzählungen teilen
                rows.append(f"{space or '(ohne Namensraum)'} – {KINDS[kind]}: {', '.join(names[i:i + 60])}")
    where = f" ({net.entry} in der Einzeldatei)" if net.entry else ""
    other = (f"\nWeitere Bibliotheken darin (Liste mit name=\"X.dll\", Quelltext mit name=\"X.dll:Klasse\"): "
             + programmblick.short(net.others, 800)) if net.others else ""
    return (f"{path.name}{where}: .NET-Programm mit {len(net.types)} Klassen und anderen Typen. Quelltext (C#): "
            f"name=\"Klasse\" oder \"Klasse.Methode\"; suche durchsucht den ganzen Code.{other}\n"
            + _slice(rows, start))


# ---------------------------------------------------------------- Alles andere (radare2 + Ghidra)

@dataclass
class _Native:
    functions: list = field(default_factory=list)  # (Adresse, Größe, Name), nach Adresse
    starts: list = field(default_factory=list)
    texts: dict = field(default_factory=dict)      # Adresse → Text
    calls: dict = field(default_factory=dict)      # Funktion → benutzte Systemfunktionen
    uses: dict = field(default_factory=dict)       # Funktion → benutzte Texte
    callers: dict = field(default_factory=dict)    # Funktion → aufrufende Funktionen

    def inside(self, address: int) -> int | None:
        """Anfang der Funktion, in der address liegt."""
        i = bisect.bisect_right(self.starts, address) - 1
        if i >= 0 and address < self.starts[i] + max(self.functions[i][1], 1):
            return self.starts[i]
        return None


def _radare(path: Path, commands: str, stop, timeout=TIMEOUT, progress=None) -> str:
    exe = find("radare2")
    if not exe:
        raise ToolError("radare2 fehlt.")
    env, own = plattform.program_env(exe), exe == _own("radare2")
    for name in ("TERM", "SHELL", "MSYSTEM"):
        env.pop(name, None)
    if own:
        root = exe.parent.parent  # der Zusatz liegt je nach Paket in plugins/ oder daneben
        plugins = root / "plugins" if (root / "plugins/r2ghidra_sleigh").is_dir() else root
        env |= {"R2_LIBR_PLUGINS": str(plugins), "SLEIGHHOME": str(plugins / "r2ghidra_sleigh")}
        if not plattform.WINDOWS:
            env["R2_PREFIX"] = str(root)
            plattform.add_library_dirs(env, [str(root / "lib")])
    # Sandbox erst nach dem Laden: ab da kann die Datei weder Programme starten noch etwas schreiben
    _code, out = _run([exe, *(["-N"] if own else []), "-q", "-2", "-e", "scr.color=0", "-e", "bin.relocs.apply=true",
                       "-c", "e cfg.sandbox=true;" + commands, path], exe, stop, timeout, env, progress)
    return out


def _parts(path: Path, commands: list[str], stop, **kw) -> list[str]:
    """Ausgabe je Befehl. Die Trennmarke ist zufällig – ein Text aus der Datei kann sie nicht nachmachen."""
    mark = f"mk{secrets.token_hex(8)}"
    out = _radare(path, ";".join(f"?e {mark};{c}" for c in commands), stop, **kw)
    parts = [p.lstrip("\n") for p in out.split(mark)[1:]]
    return parts + [""] * (len(commands) - len(parts))


def _json(text: str) -> list:
    try:
        value = json.loads(text.strip() or "[]", strict=False)
    except ValueError:
        return []
    return value if isinstance(value, list) else []


_LIBRARY = r"(?:sym|sub)\.(?:imp\.)?(?:[\w\-]+\.(?:dll|exe|drv|ocx|cpl|sys)_)?"  # Vorsatz von radare2


def _nice(name: str) -> str:
    """„sym.mtmd.dll_mtmd_free“ → „mtmd_free“, „fcn.140001000“ → „fcn_140001000“."""
    name = re.sub("^" + _LIBRARY, "", name, flags=re.I)
    return re.sub(r"^(fcn|loc|int|method|entry)\.", r"\1_", name)


def _native(path: Path, stop, progress=None) -> _Native:
    def make():
        size = programmblick.look(path).code_size
        if size > MAX_CODE:
            raise ToolError(f"{path.name} enthält {size_text(size)} Maschinencode – zu viel für eine Liste. Einzelne "
                            "Funktionen gehen trotzdem: name=\"0x…\" (Adresse).")
        functions, refs, texts, imports = _parts(path, ["aa;aac;afl", "axlq", "izj", "iij"], stop, progress=progress)
        n = _Native()
        for line in functions.splitlines():
            f = line.split()
            if len(f) >= 4 and f[0].startswith("0x"):
                n.functions.append((int(f[0], 16), int(f[2]), _nice(f[3])))
        if not n.functions:
            raise ToolError(f"In {path.name} hat radare2 keine Funktionen gefunden (gepackt, verschlüsselt oder nur "
                            "Daten).")
        n.functions.sort()
        n.starts = [a for a, *_ in n.functions]
        n.texts = {t["vaddr"]: " ".join(str(t.get("string", "")).split()) for t in _json(texts) if t.get("vaddr")}
        system = {i["plt"]: _nice(str(i.get("name", "")))[:60] for i in _json(imports) if i.get("plt")}
        for line in refs.splitlines():  # „0x140012e2f -> 0x1400355a0  CALL:--x“
            r = line.split()
            if len(r) < 4 or r[1] != "->":
                continue
            source, target = n.inside(int(r[0], 16)), int(r[2], 16)
            if source is None:
                continue
            if target in system:
                n.calls.setdefault(source, {})[system[target]] = None
            elif target in n.texts:
                n.uses.setdefault(source, {})[n.texts[target]] = None
            elif r[3].startswith("CALL") and (to := n.inside(target)) is not None and to != source:
                n.callers.setdefault(to, {})[source] = None
        return n
    return _remembered(path, make)


def _row(n: _Native, i: int, limit: int = 230) -> str:
    """Eine Funktion in der Liste: Adresse, Name, Größe, was sie benutzt."""
    address, size, name = n.functions[i]
    texts = [f"„{t[:50]}“" for t in n.uses.get(address, ())]
    calls = list(n.calls.get(address, ()))
    own = "" if name.startswith("fcn_") else f" {name[:80]}"
    detail = " · ".join(x for x in (programmblick.short(calls, limit // 2) if calls else "",
                                    programmblick.short(texts, limit // 2) if texts else "") if x)
    return f"0x{address:x}{own} {size} B" + (f": {detail}" if detail else "")


def _by_interest(n: _Native) -> list[int]:
    """Einstieg und benannte Funktionen zuerst, dann die mit den meisten Texten und Systemaufrufen."""
    def rank(i):
        address, size, name = n.functions[i]
        start = name in ("main", "entry0", "WinMain", "wWinMain", "wmain")
        return -start, -(2 * min(len(n.uses.get(address, ())), 20) + min(len(n.calls.get(address, ())), 20)), -size
    return sorted(range(len(n.functions)), key=rank)


def _native_list(path: Path, n: _Native, wanted: str, start: int) -> str:
    order, low = _by_interest(n), wanted.lower()
    if low:
        order = [i for i in order if low in n.functions[i][2].lower()
                 or any(low in x.lower() for x in (*n.calls.get(n.starts[i], ()), *n.uses.get(n.starts[i], ())))]
        if not order:
            return (f"Keine Funktion in {path.name} benutzt „{wanted}“ (gesucht in Funktionsnamen, Systemfunktionen "
                    "und Texten).")
        head = f"{len(order)} von {len(n.functions)} Funktionen in {path.name} passen zu „{wanted}“:"
    else:
        head = (f"{path.name}: {len(n.functions)} Funktionen. Quelltext (C-ähnlich, die meisten Namen gehen beim Bauen "
                "verloren): name=\"0x…\", mehrere mit Komma; suche filtert nach Systemfunktion oder Text. Die "
                "wichtigsten zuerst:")
    return head + "\n" + _slice([_row(n, i) for i in order], start)


def _address(path: Path, n: _Native | None, wanted: str) -> int:
    w = wanted.strip().strip("()")
    m = re.fullmatch(r"(?:(?:fcn|func|sub|loc|FUN)[._])?(?:0x)?0*([0-9a-f]{3,16})(?:h|\(\))?", w, re.I)
    if m:
        address = int(m.group(1), 16)
        return (n.inside(address) if n else None) or address
    if n:
        low = w.lower().lstrip("_")
        names = [(a, name) for a, _s, name in n.functions]
        if low in ("main", "wmain", "winmain", "wwinmain", "start", "entry") and not any(
                name.lower().lstrip("_") == low for _a, name in names):  # unbekannt: beim Einstieg beginnen
            low = "entry0"
        for test in (lambda x: x == low, lambda x: x.lstrip("_") == low, lambda x: x.endswith(("_" + low, "." + low)),
                     lambda x: low in x):
            hits = [(a, name) for a, name in names if test(name.lower())]
            if len(hits) == 1:
                return hits[0][0]
            if hits:
                raise ToolError(f"„{wanted}“ passt zu mehreren Funktionen: " + ", ".join(
                    f"0x{a:x} {name[:60]}" for a, name in hits[:12]))
    raise ToolError(f"Funktion „{wanted}“ gibt es nicht – die Liste kommt ohne name, mit suche lässt sie sich "
                    "eingrenzen.")


_NAMED = re.compile(rf"\(\*_?{_LIBRARY}([\w@?$]+)\)|\b_?{_LIBRARY}([\w@?$]+)", re.I)
_FUNCTION = re.compile(r"\b(?:func_0x0*|fcn\.0*)([0-9a-f]{3,16})\b")


def _tidy(code: str, n: _Native | None) -> str:
    """Namen aus der Analyse einsetzen, Adressen von Texten durch den Text ersetzen, Leerzeilen weg."""
    names = {a: name for a, _s, name in n.functions} if n else {}
    code = "\n".join(ln for ln in code.split("\n") if not ln.lstrip().startswith("//WARNING"))
    code = _NAMED.sub(lambda m: m.group(1) or m.group(2), code)
    code = _FUNCTION.sub(lambda m: names.get(int(m.group(1), 16)) or f"fcn_{m.group(1)}", code)
    if n:
        def text(m):
            found = n.texts.get(int(m.group(1), 16))
            return m.group() if found is None else json.dumps(found[:160], ensure_ascii=False)

        code = re.sub(r"(?<![\w*])0x([0-9a-f]{5,16})\b(?!\s*:)", text, code)
    return re.sub(r"\n\s*\n+", "\n", code).strip("\n")


def _native_code(path: Path, n: _Native | None, addresses: list[int], stop, timeout=TIMEOUT,
                 progress=None) -> list[str]:
    parts = _parts(path, [f"af @ {a:#x};pdg @ {a:#x}" for a in addresses], stop, timeout=timeout, progress=progress)
    missing = [i for i, p in enumerate(parts) if "{" not in p]
    if missing and len(missing) == len(parts):  # ohne Ghidra-Zusatz (radare2 aus dem System): das eingebaute Verfahren
        for i, text in zip(missing, _parts(path, [f"af @ {addresses[i]:#x};pdc @ {addresses[i]:#x}" for i in missing],
                                           stop, timeout=timeout)):
            parts[i] = text
    out = []
    for address, part in zip(addresses, parts):
        info = ""
        if n and (i := bisect.bisect_left(n.starts, address)) < len(n.starts) and n.starts[i] == address:
            info = f", {n.functions[i][1]} Bytes"
            if address in n.callers:
                info += f", aufgerufen von {programmblick.short([f'0x{c:x}' for c in n.callers[address]], 200)}"
        code = _tidy(part, n)
        out.append(f"// 0x{address:x}{info}\n" + (code if code.strip() else "// kein Quelltext – hier beginnt keine "
                                                                             "Funktion"))
    return out


def _export_native(path: Path, n: _Native, target: Path, wanted: str, stop, progress) -> str:
    low = wanted.lower()
    chosen = [i for i in range(len(n.functions)) if not low or low in n.functions[i][2].lower() or any(
        low in x.lower() for x in (*n.calls.get(n.starts[i], ()), *n.uses.get(n.starts[i], ())))]
    if not chosen:
        raise ToolError(f"Keine Funktion passt zu „{wanted}“.")
    cut = len(chosen) > MAX_EXPORT
    if cut:  # die wichtigsten, in der Reihenfolge der Datei
        keep = set(chosen)
        chosen = sorted([i for i in _by_interest(n) if i in keep][:MAX_EXPORT])
    groups, size = [], 0
    for i in chosen:  # große Funktionen brauchen lange – jede bekommt einen eigenen Lauf
        size += n.functions[i][1]
        if not groups or len(groups[-1]) >= 25 or size > 15_000:
            groups.append([])
            size = n.functions[i][1]
        groups[-1].append(n.starts[i])
    done, lock, failed = [0], threading.Lock(), []

    def work(group):
        try:
            text = _native_code(path, n, group, stop, timeout=180)
        except ToolError:  # eine Gruppe hängt: überspringen statt alles zu verlieren
            failed.extend(group)
            text = [f"// 0x{a:x} – übersprungen, hat zu lange gedauert" for a in group]
        with lock:
            done[0] += len(group)
            if progress:
                progress(done[0], len(chosen))
        return "\n\n".join(text)

    with ThreadPoolExecutor(max(1, min(6, (os.cpu_count() or 2) // 2))) as pool:
        code = list(pool.map(work, groups))
    target.mkdir(parents=True, exist_ok=True)
    out = target / f"{path.stem}.c"
    out.write_text(f"// {path.name}: {len(chosen)} von {len(n.functions)} Funktionen, aus dem Maschinencode "
                   "zurückübersetzt (C-ähnlich, nicht zum Übersetzen gedacht)\n\n" + "\n\n".join(code) + "\n",
                   encoding="utf-8")
    note = f" Nur die {MAX_EXPORT} wichtigsten – mit suche eingrenzen." if cut else ""
    note += f" {len(failed)} Funktionen übersprungen (Zeitlimit)." if failed else ""
    return f"{len(chosen)} Funktionen nach {out} geschrieben ({size_text(out.stat().st_size)}).{note}"


# ---------------------------------------------------------------- Electron (.asar)

_TEXT_FILES = {".js", ".cjs", ".mjs", ".ts", ".jsx", ".tsx", ".json", ".html", ".htm", ".css", ".vue", ".svelte", ".md",
               ".txt", ".xml", ".yml", ".yaml", ".svg", ".map"}


def _asar_read(path: Path, start: int, place: tuple[int, int], limit: int = 64 << 20) -> bytes:
    with open(path, "rb") as f:
        f.seek(start + place[0])
        return f.read(min(place[1], limit))


def _asar(path: Path, wanted: str, search: str, start: int, stop) -> str:
    files, base = programmblick.asar_files(path)
    if wanted:
        w = wanted.replace("\\", "/").strip("/ ")
        hits = [f for f in files if f == w] or [f for f in files if f.lower().endswith("/" + w.lower())]
        if not hits:
            raise ToolError(f"„{wanted}“ gibt es im Archiv nicht.")
        if len(hits) > 1:
            raise ToolError(f"„{wanted}“ gibt es mehrfach: {', '.join(hits[:12])}")
        data = _asar_read(path, base, files[hits[0]])
        if b"\0" in data[:8192]:
            raise ToolError(f"{hits[0]} ist keine Textdatei.")
        page, end, total = _page(data.decode("utf-8", "replace").replace("\r\n", "\n"), start)
        return f"// {hits[0]}\n{page}{_more(end, total)}"
    if search:
        low, rows = search.lower(), []
        for name, place in files.items():
            if stop is not None and stop.is_set():
                raise engines.Cancelled(tr('Abgebrochen.'))
            if Path(name).suffix.lower() not in _TEXT_FILES or name.endswith(".map") or len(rows) > 2000:
                continue
            text = _asar_read(path, base, place).decode("utf-8", "replace")
            for no, line in enumerate(text.split("\n"), 1) if low in text.lower() else ():
                at = line.lower().find(low)
                if at >= 0:
                    rows.append(f"{name}:{no}: {line[max(0, at - 90):at + 130].strip()}")
        rows.sort(key=lambda r: r.startswith("node_modules/"))
        if not rows:
            return f"„{search}“ kommt in {path.name} nicht vor."
        return f"„{search}“ in {path.name}: {len(rows)} Stellen (Datei:Zeile)\n{_slice(rows, start)}"
    rows = [f"{name} ({size_text(size)})" for name, (_o, size) in files.items() if "node_modules/" not in name]
    packages = sorted({m.group(1) for f in files if (m := re.match(r"node_modules/((?:@[^/]+/)?[^/]+)/", f))})
    extra = f"\nBenutzte Pakete: {programmblick.short(packages, 900)}" if packages else ""
    return (f"{path.name}: Electron-Archiv, {len(files)} Dateien. Inhalt: name=\"Datei\"; suche durchsucht alle "
            f"Textdateien.{extra}\n{_slice(rows, start)}")


def _export_asar(path: Path, target: Path, stop, progress) -> str:
    files, base = programmblick.asar_files(path)
    written = 0
    for i, (name, place) in enumerate(files.items()):
        if stop is not None and stop.is_set():
            raise engines.Cancelled(tr('Abgebrochen.'))
        parts = name.split("/")
        if any(p in ("", ".", "..") or re.search(r'[<>:"\\|?*\x00-\x1f]', p) for p in parts):
            continue  # bliebe nicht im Zielordner
        out = target.joinpath(*parts)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(_asar_read(path, base, place, place[1]))
        written += 1
        if progress and i % 200 == 0:
            progress(i, len(files))
    return f"{written} Dateien nach {target} geschrieben."


# ---------------------------------------------------------------- Für das Werkzeug

def source(path: Path) -> Path:
    """Datei mit dem eigentlichen Code: Hinter einem Startprogramm steckt er oft in einer Datei daneben."""
    if path.suffix.lower() == ".asar":
        return path
    p = programmblick.look(path)
    return p.code if p.code and p.code.is_file() else path


def needed(path: Path) -> str:
    """Welches Zusatzprogramm die Datei braucht („“ für Electron-Archive)."""
    if path.suffix.lower() == ".asar":
        return ""
    return "ilspy" if programmblick.look(path).dotnet else "radare2"


def decompile(path: Path, name: str = "", search: str = "", start: int = 1, stop=None, report=None) -> str:
    """Liste, Suche oder Quelltext. report(text) zeigt bei großen Programmen den Fortschritt."""
    def waiting(seconds):
        if report:
            report(tr('{0} wird untersucht … ({1} s)', path.name, seconds))

    tool = needed(path)
    if not tool:
        return _asar(path, name, search, start, stop)
    wanted = [w.strip() for w in re.split(r"[,;\n]", name) if w.strip()]
    if len(wanted) > MAX_AT_ONCE:
        raise ToolError(f"Höchstens {MAX_AT_ONCE} auf einmal.")
    if tool == "ilspy":
        net, inner = _net(path, stop), ""
        for i, w in enumerate(wanted):  # „X.dll:Klasse“ bzw. „X.dll“ in einer Einzeldatei
            library, _, rest = w.partition(":")
            found = next((n for n in (net.entry, *net.others) if n and n.lower() == library.lower()), "")
            if found:
                inner, wanted[i] = found, rest.strip()
        wanted = [w for w in wanted if w]
        if inner and inner != net.entry:
            net = _net(path, stop, inner)
        if wanted:
            return "\n\n".join(_net_code(path, net, w, start, stop) for w in wanted)
        return _net_search(path, net, search, start, stop, waiting) if search else _net_list(path, net, start)
    try:
        native = _native(path, stop, waiting)
    except ToolError:
        if not wanted:
            raise
        native = None
    if not wanted:
        return _native_list(path, native, search, start)
    addresses = list(dict.fromkeys(_address(path, native, w) for w in wanted))
    code = _remembered(path, lambda: "\n\n".join(_native_code(path, native, addresses, stop, progress=waiting)),
                       ",".join(map(str, addresses)))
    page, end, total = _page(code, start)
    return page + _more(end, total)


def export(path: Path, target: Path, search: str = "", stop=None, report=None) -> str:
    """Alles in den Ordner target schreiben: .NET als Projekt, sonst eine C-Datei; Electron-Archive entpackt."""
    def step(done, total):
        if report:
            report(tr('{0} wird übersetzt: {1} von {2}', path.name, done, total))

    def waiting(seconds):
        if report:
            report(tr('{0} wird untersucht … ({1} s)', path.name, seconds))

    tool = needed(path)
    if not tool:
        return _export_asar(path, target, stop, step)
    if tool == "radare2":
        return _export_native(path, _native(path, stop, waiting), target, search, stop, step)
    net = _net(path, stop)
    target.mkdir(parents=True, exist_ok=True)
    out = _ilspy(path, *_entry(net), "-p", "--nested-directories", "-o", str(target), stop=stop,
                 timeout=EXPORT_TIMEOUT, progress=waiting)
    files = [f for f in target.rglob("*") if f.is_file()]
    if not files:
        raise ToolError(f"ILSpy hat nichts geschrieben: {out.strip()[:500]}")
    project = next((f", Projektdatei {f.name}" for f in files if f.suffix == ".csproj"), "")
    return (f"C#-Projekt nach {target} geschrieben: {len(files)} Dateien, {sum(f.suffix == '.cs' for f in files)} "
            f"davon Quelltext{project}. Vor dem Bauen sind oft kleine Korrekturen nötig.")
