"""Programme ansehen und dekompilieren (programmblick, dekompiler, die beiden Werkzeuge) mit selbst gebauten kleinen
Dateien; ILSpy und radare2 sind durch feste Ausgaben ersetzt. Auch beschädigte Dateien dürfen nur einen verständlichen
Fehler geben, und nichts aus der Datei oder vom Modell darf in einen radare2-Befehl gelangen."""

import hashlib
import io
import json
import os
import random
import re
import struct
import sys
import tarfile
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "app"))

import agent
import dekompiler
import documents
import downloads
import programmblick
import werkzeugtexte
from fehler import ToolError

SETUP = Path(__file__).resolve().parents[2] / "installer" / "Monhip-Setup.exe"  # ein .NET-Programm im Repository


def small_exe(extra: bytes = b"") -> bytes:
    """64-Bit-EXE mit Importen (auch über eine Nummer), Exporten, Texten und Manifest – ohne ausführbaren Inhalt."""
    va, raw = 0x2000, 0x600
    data = bytearray(0xA00)
    place = [0x300]

    def put(what: bytes, at: int | None = None) -> int:
        pos = place[0] if at is None else at
        data[pos:pos + len(what)] = what
        if at is None:
            place[0] = pos + len(what) + (-len(what) % 8)
        return va + pos

    def library(slot: int, name: str, functions):
        thunks = b"".join(struct.pack("<Q", (1 << 63 | f) if isinstance(f, int) else put(b"\0\0" + f.encode() + b"\0"))
                          for f in functions) + bytes(8)
        table = put(thunks)
        put(struct.pack("<5I", table, 0, 0, put(name.encode() + b"\0"), table), 20 * slot)

    library(0, "KERNEL32.dll", ["CreateFileW", "WriteProcessMemory", "IsDebuggerPresent"])
    library(1, "WS2_32.dll", [4])
    names = put(struct.pack("<2I", put(b"hallo_welt\0"), put(b"starte\0")))
    exports = put(struct.pack("<10I", 0, 0, 0, 0, 1, 2, 2, 0, names, 0))
    manifest = b'<requestedExecutionLevel level="requireAdministrator" uiAccess="false"/>'
    blob = put(manifest)
    res = place[0]  # Ressourcen: Art 24 → Nummer 1 → Sprache → Daten
    tree = (struct.pack("<3I2H2I", 0, 0, 0, 0, 1, 24, 1 << 31 | 24)
            + struct.pack("<3I2H2I", 0, 0, 0, 0, 1, 1, 1 << 31 | 48)
            + struct.pack("<3I2H2I", 0, 0, 0, 0, 1, 0, 72) + struct.pack("<4I", blob, len(manifest), 0, 0))
    resources = put(tree)
    self_check = va + res
    assert resources == self_check
    put(b"https://beispiel.de/abfrage?x=1\0http://ocsp.digicert.com\0cmd.exe /c del alles\0")
    put("Software\\Beispiel\\Einstellung".encode("utf-16-le") + b"\0\0")
    head = bytearray(0x80)
    head[:2], head[0x3C:0x40] = b"MZ", struct.pack("<I", 0x80)
    optional = bytearray(240)
    struct.pack_into("<H", optional, 0, 0x20B)
    struct.pack_into("<H", optional, 68, 3)
    struct.pack_into("<I", optional, 108, 16)
    for i, (rva, size) in {0: (exports, 40), 1: (va, 60), 2: (resources, len(tree))}.items():
        struct.pack_into("<II", optional, 112 + 8 * i, rva, size)
    coff = b"PE\0\0" + struct.pack("<HHIIIHH", 0x8664, 2, 0, 0, 0, 240, 0x22)
    section = lambda name, size, at, pos, flags: struct.pack("<8s4I12xI", name, size, at, size, pos, flags)
    out = bytes(head) + coff + bytes(optional) + section(b".text", 0x200, 0x1000, 0x400, 0x60000020) + section(
        b".rdata", len(data), va, raw, 0x40000040)
    return out.ljust(0x400, b"\0") + b"\xc3" * 0x200 + bytes(data) + extra


def small_elf() -> bytes:
    """64-Bit-ELF mit einer benötigten Bibliothek, einer fremden und einer eigenen Funktion."""
    strings = b"\0libc.so.6\0connect\0meine_funktion\0"
    names = b"\0.text\0.dynsym\0.dynstr\0.dynamic\0.shstrtab\0.interp\0"
    symbols = (bytes(24) + struct.pack("<IBBHQQ", 11, 0x12, 0, 0, 0, 0)
               + struct.pack("<IBBHQQ", 19, 0x12, 0, 1, 0x1000, 16))
    dynamic = struct.pack("<4Q", 1, 1, 0, 0)
    parts, at = [], 64
    for kind, name, body, link, entry in ((1, b".text", b"\xc3" * 32, 0, 0), (11, b".dynsym", symbols, 3, 24),
                                          (3, b".dynstr", strings, 0, 0), (6, b".dynamic", dynamic, 3, 16),
                                          (3, b".shstrtab", names, 0, 0), (1, b".interp", b"/lib/ld.so\0", 0, 0)):
        parts.append((names.index(name + b"\0"), kind, at, body, link, entry))
        at += len(body)
    headers = bytes(64) + b"".join(struct.pack("<IIQQQQIIQQ", n, kind, 0, 0, pos, len(body), link, 0, 1, entry)
                                   for n, kind, pos, body, link, entry in parts)
    head = b"\x7fELF\x02\x01\x01" + bytes(9) + struct.pack("<HHIQQQIHHHHHH", 3, 62, 1, 0, 0, at, 0, 64, 0, 0, 64, 7, 5)
    return head + b"".join(p[3] for p in parts) + headers


def small_asar(files: dict[str, bytes]) -> bytes:
    tree, body = {"files": {}}, b""
    for name, data in files.items():
        node, *rest = tree, *name.split("/")
        for part in rest[:-1]:
            node = node["files"].setdefault(part, {"files": {}})
        node["files"][rest[-1]] = {"size": len(data), "offset": str(len(body))}
        body += data
    text = json.dumps(tree).encode()
    padded = text + bytes(-len(text) % 4)
    return struct.pack("<4I", 4, len(padded) + 8, len(padded) + 4, len(text)) + padded + body


class Folder(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        for cache in (programmblick._cache, dekompiler._cache):
            cache.clear()

    def tearDown(self):
        self.tmp.cleanup()

    def file(self, name: str, data: bytes) -> Path:
        p = self.root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return p


class View(Folder):
    def test_windows_program(self):
        p = programmblick.look(self.file("klein.exe", small_exe()))
        self.assertEqual((p.title, p.arch, p.dotnet),
                         ("Windows-Programm (EXE, Konsolenprogramm)", "x64, 64 Bit", False))
        self.assertEqual(p.imports, {"KERNEL32.dll": ["CreateFileW", "WriteProcessMemory", "IsDebuggerPresent"],
                                     "WS2_32.dll": ["Nr. 4"]})
        self.assertEqual((p.exports, p.code_size, p.hints), (["hallo_welt", "starte"], 0x200, []))
        text = programmblick.report(p.path, check_signature=False)
        for part in ("Fremde Programme beeinflussen: WriteProcessMemory", "Netzwerk: Winsock", "Signatur: keine",
                     "Analyse erkennen: IsDebuggerPresent", "startet immer als Administrator", "hallo_welt, starte",
                     "https://beispiel.de/abfrage?x=1", "cmd.exe /c del alles", "Software\\Beispiel\\Einstellung"):
            self.assertIn(part, text)
        self.assertNotIn("digicert", text)  # Zertifikatsadressen sagen nichts über das Programm

    def test_search_in_texts(self):
        exe = self.file("klein.exe", small_exe())
        self.assertIn("cmd.exe /c del alles", programmblick.report(exe, "DEL ALLES"))
        self.assertIn("Kein Text", programmblick.report(exe, "gibt es nicht"))

    def test_dotnet_program(self):
        p = programmblick.look(SETUP)
        self.assertTrue(p.dotnet)
        self.assertEqual(p.built, ["C#/.NET Framework"])
        self.assertEqual(p.info["Produkt"], "Monhip")
        self.assertIn("Registrierung", dict(programmblick.areas(p)))

    def test_linux_program(self):
        p = programmblick.look(self.file("klein", small_elf()))
        self.assertEqual((p.title, p.arch), ("Linux-Programm (ELF)", "x64, 64 Bit"))
        self.assertEqual((p.imports, p.exports, p.code_size), ({"Systemfunktionen": ["connect"], "libc.so.6": []},
                                                               ["meine_funktion"], 32))
        self.assertIn("- Netzwerk: connect", programmblick.report(p.path))

    @unittest.skipIf(os.name == "nt", "Programme dieses Systems sind ELF bzw. Mach-O")
    def test_a_real_program_of_this_system(self):
        p = programmblick.look(Path(os.path.realpath(sys.executable)))
        self.assertTrue(p.title.startswith(("Linux-Programm", "macOS-Programm")), p.title)
        self.assertTrue(p.imports)

    def test_damaged_files_only_give_a_clear_error(self):
        rnd, good = random.Random(7), (small_exe(), small_elf(), SETUP.read_bytes())
        real = programmblick.mmap.mmap

        def damaged(*_file, **_access):  # nur im Speicher: Auf der Platte schlüge der Virenscanner an
            found = real(-1, len(data))
            found[:] = bytes(data)
            return found

        for i in range(150):
            data = bytearray(good[i % 3][:rnd.choice((None, rnd.randrange(64, 3000)))])
            for _ in range(rnd.randrange(1, 40)):
                at = rnd.randrange(min(len(data), 0x900 if i % 2 else len(data)))
                data[at] = rnd.choice((0, 255, rnd.randrange(256)))
            path = self.file(f"kaputt{i}.exe", bytes(len(data)))
            with mock.patch.object(programmblick.mmap, "mmap", damaged):
                try:
                    self.assertTrue(programmblick.report(path, check_signature=False))
                except ToolError as e:
                    self.assertIn(path.name, str(e))

    def test_other_files_are_refused(self):
        with self.assertRaisesRegex(ToolError, "kein Programm"):
            programmblick.look(self.file("text.exe", b"nur Text " * 20))
        with self.assertRaisesRegex(ToolError, "16-Bit"):
            programmblick.look(self.file("alt.exe", (b"MZ" + bytes(58) + struct.pack("<I", 64)).ljust(200, b"x")))

    def test_folder_overview(self):
        self.file("b.dll", small_exe())
        self.file("a.exe", small_exe())
        self.file("kaputt.dll", b"MZ" + bytes(200))
        self.file("notiz.txt", b"x")
        lines = programmblick.report(self.root).splitlines()
        self.assertEqual(lines[0], f"3 Programme und Bibliotheken in {self.root.name}:")
        self.assertTrue(lines[1].startswith("- a.exe: Windows-Programm"))
        self.assertNotIn("notiz", "\n".join(lines))

    def test_where_the_code_really_is(self):
        bundle = programmblick.BUNDLE
        host = self.file("app/Start.exe", small_exe(bytes(8) + bundle))
        dll = self.file("app/Start.dll", SETUP.read_bytes())
        self.assertEqual(dekompiler.source(host), dll)
        single = programmblick.look(self.file("eins/Start.exe", small_exe(struct.pack("<Q", 4711) + bundle)))
        self.assertTrue(single.bundle and single.dotnet)
        self.assertEqual(dekompiler.needed(single.path), "ilspy")
        game = self.file("spiel/Spiel.exe", small_exe())
        code = self.file("spiel/Spiel_Data/Managed/Assembly-CSharp.dll", SETUP.read_bytes())
        self.assertEqual(dekompiler.source(game), code)
        chat = self.file("chat/Chat.exe", small_exe())
        asar = self.file("chat/resources/app.asar", small_asar({"main.js": b"1"}))
        self.assertEqual((dekompiler.source(chat), programmblick.look(chat).built), (asar, ["Electron (Chromium)"]))
        plain = self.file("allein.exe", small_exe())
        self.assertEqual((dekompiler.source(plain), dekompiler.needed(plain)), (plain, "radare2"))

    def test_packed_python(self):
        toc = b"".join(struct.pack("!IIIIB", 18 + len(n), 0, 0, 0, 0) + k + n for k, n in (
            (b"s", b"pyi_rth_x\0"), (b"s", b"werkzeug\0"), (b"z", b"PYZ.pyz\0")))
        cookie = programmblick.PYI_COOKIE + struct.pack("!IIII", len(toc) + 88, 0, len(toc), 312) + bytes(64)
        p = programmblick.look(self.file("paket.exe", small_exe(toc + cookie)))
        self.assertIn("Python (PyInstaller)", p.built)
        self.assertIn("Python 3.12 geschrieben", p.hints[-1])
        self.assertIn("Hauptskript: werkzeug)", p.hints[-1])


class Electron(Folder):
    def setUp(self):
        super().setUp()
        self.asar = self.file("app.asar", small_asar({
            "main.js": b"const a = 1;\nfunction starte() { login('nutzer'); }\n", "bild.png": b"\x89PNG\0\0",
            "node_modules/@x/paket/index.js": b"exports.login = 2;\n", "ordner/lang.js": b"zeile\n" * 900}))

    def test_list_read_and_search(self):
        text = dekompiler.decompile(self.asar)
        self.assertIn("main.js (", text)
        self.assertIn("Benutzte Pakete: @x/paket", text)
        self.assertIn("function starte()", dekompiler.decompile(self.asar, "main.js"))
        found = dekompiler.decompile(self.asar, search="LOGIN").splitlines()
        self.assertEqual(found[1:], ["main.js:2: function starte() { login('nutzer'); }",
                                     "node_modules/@x/paket/index.js:1: exports.login = 2;"])
        with self.assertRaisesRegex(ToolError, "keine Textdatei"):
            dekompiler.decompile(self.asar, "bild.png")

    def test_pages(self):
        first = dekompiler.decompile(self.asar, "lang.js")
        self.assertTrue(first.endswith("…(Zeile 400 von 900 – weiter mit start=401)"), first[-80:])
        self.assertEqual(dekompiler.decompile(self.asar, "lang.js", start=801).count("zeile"), 100)

    def test_export_stays_in_the_folder(self):
        evil = self.file("boese.asar", small_asar({"gut.js": b"1", "../raus.js": b"2", "a/../../b.js": b"3"}))
        target = self.root / "ziel" / "innen"
        self.assertIn("1 Dateien", dekompiler.export(evil, target))
        self.assertEqual([p.name for p in (self.root / "ziel").rglob("*") if p.is_file()], ["gut.js"])

    def test_not_an_archive(self):
        for data in (b"", b"kurz", b"\x04\0\0\0" + b"\xff" * 40,
                     small_asar({"a": b"1"}).replace(b'{"files"', b'["files"')):
            with self.assertRaises(ToolError):
                programmblick.asar_files(self.file("x.asar", data))


CLASS = """using System;

namespace Laden.Kasse;

public class Bon : IDisposable
{
\tprivate class Zeile
\t{
\t\tpublic int Menge;
\t}

\tpublic const string Pfad = "a;b(c)";

\tpublic Dictionary<string, int> Posten { get; set; }

\t[DllImport("user32.dll")]
\tprivate static extern int Piep(int art);

\tpublic Bon(string name)
\t{
\t\tDrucke(name);
\t}

\tpublic T Drucke<T>(T was) where T : class
\t{
\t\tif (was == null)
\t\t{
\t\t\treturn null;
\t\t}
\t\treturn was;
\t}

\tvoid IDisposable.Dispose()
\t{
\t}
}
"""
WHOLE = """using System;
[assembly: AssemblyTitle("Laden")]
public class Global
{
\tpublic int Zahl;
}
namespace Laden.Kasse
{
\tpublic static class Regal
\t{
\t\tpublic static void Raeume()
\t\t{
\t\t\tConsole.WriteLine("Bon gedruckt");
\t\t}
\t}
\tpublic enum Art
\t{
\t\tBar
\t}
}
"""
TYPES = """Class <Module>
Class Laden.Kasse.Bon
Class Laden.Kasse.Bon+Zeile
Class Laden.Kasse.Bon+<>c__DisplayClass1_0
Class Laden.Liste`1
Class Laden.Archiv.Bon2
Struct Laden.Archiv.Punkt
Enum Laden.Kasse.Art
"""


class DotNet(Folder):
    def setUp(self):
        super().setUp()
        self.exe = self.file("laden.exe", SETUP.read_bytes())
        self.calls = []

        def ilspy(path, *args, **kw):
            self.calls.append(args)
            return TYPES if "-l" in args else CLASS if "-t" in args else WHOLE

        patch = mock.patch.object(dekompiler, "_ilspy", ilspy)
        patch.start()
        self.addCleanup(patch.stop)

    def test_list(self):
        text = dekompiler.decompile(self.exe)
        self.assertIn("6 Klassen und anderen Typen", text)
        self.assertIn("Laden.Kasse – Klassen: Bon\n", text)
        self.assertIn("Laden – Klassen: Liste\n", text)
        self.assertNotIn("DisplayClass", text)

    def test_class_and_method(self):
        self.assertIn("public class Bon", dekompiler.decompile(self.exe, "bon"))
        self.assertEqual(self.calls[-1], ("-t", "Laden.Kasse.Bon"))
        one = dekompiler.decompile(self.exe, "Bon.Drucke")
        self.assertTrue(one.startswith("// Laden.Kasse.Bon.Drucke\n\tpublic T Drucke<T>"), one)
        self.assertNotIn("Dispose", one)
        self.assertIn("DllImport", dekompiler.decompile(self.exe, "Laden.Kasse.Bon.Piep"))
        self.assertIn("public int Menge", dekompiler.decompile(self.exe, "Bon.Zeile"))
        dekompiler.decompile(self.exe, "Liste<T>")
        self.assertEqual(self.calls[-1], ("-t", "Laden.Liste`1"))

    def test_unknown_names(self):
        with self.assertRaisesRegex(ToolError, "Vorhanden: Zeile, Pfad, Posten, Piep, Bon, Drucke, Dispose"):
            dekompiler.decompile(self.exe, "Bon.Fehlt")
        with self.assertRaisesRegex(ToolError, "Ähnlich: Laden.Archiv.Punkt"):
            dekompiler.decompile(self.exe, "Punk")

    def test_search_names_the_place(self):
        text = dekompiler.decompile(self.exe, search="bon")
        self.assertIn('Laden.Kasse.Regal.Raeume: Console.WriteLine("Bon gedruckt");', text)
        self.assertIn("Klassen mit diesem Namen: Laden.Kasse.Bon", text)
        self.assertIn("Global.Zahl: public int Zahl;", dekompiler.decompile(self.exe, search="zahl"))
        self.assertEqual(sum(not a for a in self.calls), 1)  # der ganze Quelltext wird nur einmal erzeugt
        self.assertIn("kommt im Quelltext von laden.exe nicht vor", dekompiler.decompile(self.exe, search="Xyz"))

    def test_library_inside_a_single_file(self):
        bundle = ("error: single-file bundle; name an entry with --bundle-entry <name>. Managed entries:\n"
                  "  Laden.dll  (entry point)\n  Kern.dll\n  System.Text.Json.dll\n")
        seen = []

        def ilspy(path, *args, **kw):
            seen.append(args)
            return bundle if args == ("-l", "cisde") else TYPES if "-l" in args else CLASS

        with mock.patch.object(dekompiler, "_ilspy", ilspy):
            text = dekompiler.decompile(self.exe)
            self.assertIn("Laden.dll in der Einzeldatei", text)
            self.assertIn("Kern.dll", text)
            self.assertNotIn("System.Text.Json", text)
            dekompiler.decompile(self.exe, "kern.dll:Bon")
            self.assertEqual(seen[-1], ("--bundle-entry", "Kern.dll", "-t", "Laden.Kasse.Bon"))
            self.assertIn("Kern.dll in der Einzeldatei", dekompiler.decompile(self.exe, "Kern.dll"))


FUNCTIONS = """0x140001000    8    120 entry0
0x140001100    3     64 sym.klein.exe_rechne
0x140001200    1     16 fcn.140001200
"""
REFS = """0x140001010 -> 0x140001200  CALL:--x
0x140001020 -> 0x140002000  CALL:--x
0x140001204 -> 0x140003000  DATA:r--
0x14000f000 -> 0x140001200  CALL:--x
"""


class Native(Folder):
    """radare2 ist ersetzt: Es bekommt die Befehle und antwortet je Trennmarke mit festen Texten."""

    def setUp(self):
        super().setUp()
        self.exe = self.file("klein.exe", small_exe())
        self.commands = []

        def radare(path, commands, stop, **kw):
            self.commands.append(commands)
            out = ""
            for part in re.split(r"\?e ", commands)[1:]:
                mark, _, command = part.partition(";")
                command = command.rstrip(";")
                out += mark + "\n" + (
                    FUNCTIONS if command.endswith("afl") else REFS if command == "axlq" else
                    json.dumps([{"vaddr": 0x140003000, "string": 'Hallo "Welt"\nmk123'}]) if command == "izj" else
                    json.dumps([{"plt": 0x140002000, "name": "CreateFileW"}]) if command == "iij" else
                    "\nvoid fcn.140001200(int a)\n\n{\n    //WARNING: egal\n"
                    "    func_0x000140001100(0x140003000,*0x140003000);\n"
                    "    (*_sym.imp.KERNEL32.dll_CreateFileW)(1);\n    sym.klein.exe_rechne();\n}\n")
            return out

        patch = mock.patch.object(dekompiler, "_radare", radare)
        patch.start()
        self.addCleanup(patch.stop)

    def test_list_and_search(self):
        rows = dekompiler.decompile(self.exe).splitlines()
        self.assertIn("3 Funktionen", rows[0])
        self.assertEqual(rows[1], "0x140001000 entry0 120 B: CreateFileW")
        self.assertEqual(rows[2], '0x140001200 16 B: „Hallo "Welt" mk123“')
        found = dekompiler.decompile(self.exe, search="createfile")
        self.assertIn("1 von 3 Funktionen", found)
        self.assertIn("Keine Funktion", dekompiler.decompile(self.exe, search="gibtesnicht"))
        self.assertEqual(len(self.commands), 1)  # eine Analyse je Datei

    def test_code_uses_names_and_texts(self):
        code = dekompiler.decompile(self.exe, "fcn_140001200")
        self.assertEqual(code, '// 0x140001200, 16 Bytes, aufgerufen von 0x140001000\nvoid fcn_140001200(int a)\n{\n'
                         '    rechne("Hallo \\"Welt\\" mk123",*0x140003000);\n    CreateFileW(1);\n    rechne();\n}')
        self.assertIn("0x140001100", self.commands[-1] if dekompiler.decompile(self.exe, "rechne") else "")
        self.assertTrue(dekompiler.decompile(self.exe, "main").startswith("// 0x140001000"))  # Einstieg
        self.assertTrue(dekompiler.decompile(self.exe, "0x140001208").startswith("// 0x140001200"))  # mittendrin

    def test_nothing_but_numbers_reaches_the_commands(self):
        for name in ("0x1000;!calc.exe", "`!calc`", "x @ $(whoami)", "main;#!python", "rechne | !cmd"):
            try:
                dekompiler.decompile(self.exe, name)
            except ToolError:
                pass
        dekompiler.decompile(self.exe, search="';!calc")
        allowed = re.compile(r"\?e mk[0-9a-f]{16};(aa;aac;afl|axlq|izj|iij|af @ 0x[0-9a-f]+;pd[gc] @ 0x[0-9a-f]+)")
        for sent in self.commands:
            self.assertEqual(re.sub(allowed, "", sent).strip(";"), "", sent)

    def test_export_writes_one_file(self):
        steps = []
        text = dekompiler.export(self.exe, self.root / "aus", report=steps.append)
        code = (self.root / "aus" / "klein.c").read_text(encoding="utf-8")
        self.assertIn("3 Funktionen", text)
        self.assertEqual([code.count(f"// 0x{a:x}") for a in (0x140001000, 0x140001100, 0x140001200)], [1, 1, 1])
        self.assertTrue(steps)
        dekompiler.export(self.exe, self.root / "nur", "CreateFile")
        self.assertIn("1 von 3 Funktionen", (self.root / "nur" / "klein.c").read_text(encoding="utf-8"))

    def test_too_much_code_still_allows_single_functions(self):
        with mock.patch.object(dekompiler, "MAX_CODE", 100):
            with self.assertRaisesRegex(ToolError, "zu viel für eine Liste"):
                dekompiler.decompile(self.exe)
            self.assertIn("fcn_140001200", dekompiler.decompile(self.exe, "0x140001200"))


class Running(Folder):
    """Der gemeinsame Programmstart – hier mit Python statt ILSpy."""

    def run_python(self, code, stop=None, timeout=20):
        return dekompiler._run([sys.executable, "-c", code], Path(sys.executable), stop, timeout)

    def test_output_stop_and_timeout(self):
        self.assertEqual(self.run_python("print('grün'.encode('utf-8').hex())")[1].strip(), "grün".encode().hex())
        stop = threading.Event()
        threading.Timer(0.5, stop.set).start()
        with self.assertRaises(dekompiler.engines.Cancelled):
            self.run_python("import time; time.sleep(30)", stop)
        with self.assertRaisesRegex(ToolError, "Nach 1 s abgebrochen"):
            self.run_python("import time; time.sleep(30)", timeout=1)


class Tool(Folder):
    def agent(self, answer="yes", **kw):
        self.asked = []

        def confirm(title, text):
            self.asked.append((title, text))
            return answer

        return agent.Agent(confirm, files=True, workspace=str(self.root), **kw)

    def call(self, a, name, **args):
        return a.execute(name, json.dumps(args))

    def test_group_and_texts(self):
        self.assertIn("programm_dekompilieren", self.agent()._allowed)
        self.assertNotIn("programm_ansehen", self.agent(groups={"programs": False})._allowed)
        self.assertNotIn("programm_ansehen", agent.Agent(lambda t, x: "yes", web_access=True)._allowed)
        self.assertTrue(self.agent().parallel_ok("programm_ansehen"))
        self.assertIn("programm_ansehen", self.agent().system_prompt())
        self.assertEqual(werkzeugtexte.describe_call("programm_dekompilieren", '{"path": "a/b.exe", "name": "Bon"}')[2],
                         "b.exe  ·  Bon")

    def test_only_shared_folders_and_attachments(self):
        with tempfile.TemporaryDirectory() as other:
            outside = Path(other).resolve() / "fremd.exe"
            outside.write_bytes(small_exe())
            self.assertIn("Kein Zugriff", self.call(self.agent(), "programm_ansehen", path=str(outside)))
            a = self.agent(attached=lambda: {"fremd.exe": str(outside)})
            self.assertIn("Windows-Programm", self.call(a, "programm_ansehen", path="fremd.exe"))
            # angehängt ist nur diese Datei, nicht die daneben
            outside.write_bytes(small_exe(bytes(8) + programmblick.BUNDLE))
            outside.with_suffix(".dll").write_bytes(SETUP.read_bytes())
            out = self.call(a, "programm_dekompilieren", path="fremd.exe")
            self.assertIn("steckt in fremd.dll neben dem Programm", out)

    def test_download_only_after_asking(self):
        self.file("klein.exe", small_exe())
        installed = []
        with mock.patch.object(dekompiler, "find", lambda tool: None), \
                mock.patch.object(dekompiler, "_system", lambda: "windows-x64"), \
                mock.patch.object(dekompiler, "install", lambda p, progress, cancel: installed.append(p["tool"])), \
                mock.patch.object(dekompiler, "decompile", lambda *a: "Liste"):
            out = self.call(self.agent("no"), "programm_dekompilieren", path="klein.exe")
            self.assertEqual((out, installed), ("Vom Nutzer abgelehnt.", []))
            self.assertIn("radare2", self.asked[0][1])
            self.assertIn("24,4 MB von github.com", self.asked[0][1])
            # auch ohne „Aktionen bestätigen“ wird vor dem Download gefragt
            a = self.agent("yes", confirm_actions=False)
            self.assertEqual(self.call(a, "programm_dekompilieren", path="klein.exe"), "Liste")
            self.assertEqual((len(self.asked), installed), (1, ["radare2"]))

    def test_export_needs_a_new_folder_and_consent(self):
        self.file("app.asar", small_asar({"main.js": b"1"}))
        self.file("voll/x.txt", b"x")
        self.assertIn("schon belegt", self.call(self.agent(), "programm_dekompilieren", path="app.asar", ziel="voll"))
        self.assertEqual(self.call(self.agent("no"), "programm_dekompilieren", path="app.asar", ziel="neu"),
                         "Vom Nutzer abgelehnt.")
        self.assertFalse((self.root / "neu").exists())
        self.assertIn("1 Dateien", self.call(self.agent(), "programm_dekompilieren", path="app.asar", ziel="neu"))
        self.assertTrue((self.root / "neu" / "main.js").is_file())

    def test_no_package_for_this_system(self):
        with mock.patch.object(dekompiler, "_system", lambda: ""), \
                self.assertRaisesRegex(ToolError, "selbst installieren"):
            dekompiler.plan("ilspy")

    def test_attached_program_becomes_a_report(self):
        doc = documents.read(self.file("klein.exe", small_exe()))
        self.assertEqual(doc.kind, "Programm")
        self.assertIn("klein.exe – Windows-Programm", doc.text)
        with self.assertRaises(ValueError):
            documents.read(self.file("text.exe", b"kein Programm " * 9))


class Packages(Folder):
    def test_fixed_versions_with_checksums(self):
        for (tool, system), files in dekompiler.PACKAGES.items():
            for name, url, size, digest in files:
                with self.subTest(tool=tool, system=system, name=name):
                    self.assertTrue(url.startswith("https://"))
                    self.assertGreater(size, 1_000_000)
                    self.assertRegex(digest, r"^([0-9a-f]{64}|[0-9a-f]{128})$")
                    self.assertIn(name.rsplit(".")[-1], ("zip", "deb"))
            self.assertTrue(dekompiler._FOLDER_RE.fullmatch(f"{tool}-{dekompiler.VERSIONS[tool]}"))

    def deb(self) -> bytes:
        inner = io.BytesIO()
        with tarfile.open(fileobj=inner, mode="w:xz") as t:
            for name, data, mode in (("./usr/bin/radare2", b"programm", 0o755), ("./usr/lib/libr.so.6", b"bib", 0o644)):
                info = tarfile.TarInfo(name)
                info.size, info.mode = len(data), mode
                t.addfile(info, io.BytesIO(data))
        out = b"!<arch>\n"
        for name, data in ((b"debian-binary/", b"2.0"), (b"control.tar.xz/", b"abc"),
                           (b"data.tar.xz/", inner.getvalue())):
            out += name.ljust(16) + b"0".ljust(12) + b"0".ljust(6) * 2 + b"100644".ljust(8) + str(len(data)).encode(
                ).ljust(10) + b"`\n" + data + b"\n" * (len(data) % 2)
        return out

    def test_linux_package_is_unpacked_without_dpkg(self):
        downloads.extract(self.file("radare2.deb", self.deb()), self.root / "aus")
        self.assertEqual((self.root / "aus/usr/bin/radare2").read_bytes(), b"programm")
        with self.assertRaises(RuntimeError):
            downloads.extract(self.file("falsch.deb", b"PK\x03\x04"), self.root / "aus2")

    def test_install_checks_sums_and_merges(self):
        zipped = io.BytesIO()
        with zipfile.ZipFile(zipped, "w") as z:
            z.writestr("plugins/r2ghidra_sleigh/x86.sla", "s")
            z.writestr("bin/sleighc", "x")
        parts = {"radare2.deb": self.deb(), "r2ghidra.zip": zipped.getvalue()}
        files = [(n, n, len(d), hashlib.new("sha512" if n.endswith("zip") else "sha256", d).hexdigest())
                 for n, d in parts.items()]

        class Answer(io.BytesIO):
            status, headers = 200, {}

        plan = {"tool": "radare2", "target": self.root / "server/radare2-6.2.6", "files": files, "size": 1}
        (self.root / "server/radare2-6.2.5").mkdir(parents=True)
        with mock.patch.object(dekompiler, "SERVER_DIR", self.root / "server"), \
                mock.patch.dict(dekompiler._REQUIRED, {"radare2": "bin/radare2"}), \
                mock.patch.object(downloads.urllib.request, "urlopen",
                                  lambda request, timeout: Answer(parts[request.full_url.rsplit("/")[-1]])), \
                mock.patch.object(downloads.urllib.request, "Request",
                                  lambda url, headers: mock.Mock(full_url=url)):
            dekompiler.install(plan, lambda a, b: None, threading.Event())
            self.assertTrue((plan["target"] / "plugins/r2ghidra_sleigh/x86.sla").is_file())
            self.assertEqual(dekompiler.find("radare2"), plan["target"] / "bin/radare2")
            self.assertFalse((self.root / "server/radare2-6.2.5").exists())  # ältere Fassung ist weg
            plan["files"] = [(*files[0][:3], "0" * 64)]
            with self.assertRaisesRegex(RuntimeError, "Prüfsumme"):
                dekompiler.install(plan, lambda a, b: None, threading.Event())


if __name__ == "__main__":
    unittest.main()
