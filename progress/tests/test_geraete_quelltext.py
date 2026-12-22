"""Werkzeuge fürs Programmieren und für Geräte: Syntaxprüfung nach dem Schreiben, code_gliederung, geraete_ansehen
und seriell."""
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "app"))

import agent  # noqa: E402
import geraete  # noqa: E402
import plattform  # noqa: E402
import quelltext  # noqa: E402
import seriell  # noqa: E402
import dateien  # noqa: E402
import werkzeugtexte  # noqa: E402
from fehler import ToolError  # noqa: E402


class Folder(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, rel: str, text: str) -> Path:
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return p

    def agent(self, **kw):
        return agent.Agent(lambda t, x: "yes", files=True, workspace=str(self.root), **kw)


class SyntaxCheck(Folder):
    def test_languages(self):
        self.assertEqual(quelltext.check("a.py", "def f():\n    return 1\n"), "")
        problem = quelltext.check("a.py", "x = 1\nif x:\nprint(x)\n")
        self.assertIn("Zeile 3", problem)
        self.assertIn("3 | print(x)", problem)
        self.assertIn("outside function", quelltext.check("a.py", "return 5\n"))
        self.assertEqual(quelltext.check("a.py", "x = '\\d'\n"), "")  # nur eine Warnung
        self.assertIn("Zeile 2", quelltext.check("p.json", '{"a": 1,\n "b": }'))
        self.assertEqual(quelltext.check("tsconfig.json", '{"a": 1, // Kommentar\n}'), "")
        self.assertEqual(quelltext.check("daten.json", '{\n  // Kommentar\n  "a": 1\n}'), "")
        self.assertIn("TOML", quelltext.check("pyproject.toml", "a = 1\nb = [\n"))
        self.assertIn("XML", quelltext.check("app.csproj", "<Project>\n<A></B>\n</Project>"))
        self.assertEqual(quelltext.check("notiz.txt", "def f(:"), "")
        self.assertEqual(quelltext.check("seite.html", "<p><b></p>"), "")

    def test_write_and_edit_report_errors(self):
        a = self.agent()
        self.assertNotIn("Achtung", a.execute("write_file", '{"path": "ok.py", "content": "x = 1\\n"}'))
        out = a.execute("write_file", '{"path": "kaputt.py", "content": "def f(:\\n    pass\\n"}')
        self.assertIn("geschrieben", out)
        self.assertIn("Achtung – Python-Syntaxfehler in Zeile 1", out)
        self.assertTrue((self.root / "kaputt.py").exists())  # geschrieben wird trotzdem
        out = a.execute("edit_file", '{"path": "ok.py", "old_text": "x = 1", "new_text": "x = (1"}')
        self.assertIn("Achtung", out)
        self.assertNotIn("schon vor", out)
        out = a.execute("edit_file", '{"path": "kaputt.py", "old_text": "pass", "new_text": "return 1"}')
        self.assertIn("Er bestand schon vor dieser Änderung.", out)
        out = a.execute("write_file", '{"path": "daten.json", "content": "{\\"a\\": }"}')
        self.assertIn("JSON-Fehler", out)


class Outline(Folder):
    def test_python_file_with_ranges(self):
        p = self.write("modul.py", "import os\n\n\nclass Fahrzeug(Basis):\n    def __init__(self, rad: int = 4):\n"
                                   "        self.rad = rad\n\n    async def fahren(self) -> None:\n        pass\n\n\n"
                                   "def start():\n    return 1\n\n\nif __name__ == \"__main__\":\n    start()\n")
        out = quelltext.outline(p)
        self.assertIn("(17 Zeilen)", out)
        self.assertIn("4-9  class Fahrzeug(Basis)", out)
        self.assertIn("5-6    def __init__(self, rad: int=4)", out)
        self.assertIn("8-9    async def fahren(self) -> None", out)
        self.assertIn("12-13  def start()", out)
        self.assertIn('16-17  if __name__ == "__main__"', out)

    def test_broken_python_still_gives_a_rough_outline(self):
        p = self.write("kaputt.py", "def a():\n    pass\n\ndef b(:\n")
        out = quelltext.outline(p)
        self.assertIn("Syntaxfehler in Zeile 4", out)
        self.assertIn("1  def a():", out)

    def test_javascript_and_keywords(self):
        p = self.write("app.ts", "export function start(a: number) {\n  if (a) {\n    run();\n  }\n}\n"
                                 "export class Spiel {\n  async laden(name: string): Promise<void> {\n"
                                 "    for (const x of y) {\n    }\n  }\n}\nconst rechne = (a, b) => a + b;\n"
                                 "export interface Punkt { x: number }\n")
        out = quelltext.outline(p)
        for expected in ("1  export function start", "6  export class Spiel", "7    async laden(name: string)",
                         "12  const rechne = (a, b) =>", "13  export interface Punkt"):
            self.assertIn(expected, out)
        self.assertNotIn("if (a)", out)
        self.assertNotIn("for (const", out)

    def test_other_languages(self):
        cases = {"main.go": ("func main() {\n}\ntype Punkt struct {\n}\n", ["1  func main()", "3  type Punkt struct"]),
                 "lib.rs": ("pub fn neu() -> Self {\n}\nimpl Punkt {\n    fn x(&self) {}\n}\n",
                            ["1  pub fn neu()", "3  impl Punkt", "4      fn x(&self)"]),
                 "sketch.ino": ("void setup() {\n}\n\nvoid loop() {\n  if (x) {}\n}\n",
                                ["1  void setup()", "4  void loop()"]),
                 "Main.java": ("public class Main {\n  public static void main(String[] args) {\n"
                               "    int x = rechne(1);\n  }\n}\n", ["1  public class Main", "2    public static void"]),
                 "README.md": ("# Titel\n```bash\n# kein Titel\n```\n## Abschnitt\n", ["1  # Titel", "5  ## Abschnitt"])}
        for name, (text, expected) in cases.items():
            out = quelltext.outline(self.write(name, text))
            for e in expected:
                self.assertIn(e, out, name)
        self.assertNotIn("kein Titel", quelltext.outline(self.root / "README.md"))
        self.assertNotIn("int x = rechne", quelltext.outline(self.root / "Main.java"))
        self.assertIn("kenne ich keinen Aufbau", quelltext.outline(self.write("daten.csv", "a;b\n")))

    def test_folder_overview(self):
        self.write("src/spiel.py", "class Spiel:\n    def a(self): pass\n    def b(self): pass\n\ndef main(): pass\n")
        self.write("src/web/app.js", "function start() {}\n")
        self.write("node_modules/paket/index.js", "function fremd() {}\n")
        self.write(".cache/x.py", "def versteckt(): pass\n")
        self.write("notizen.txt", "nichts\n")
        out = quelltext.outline(self.root, dateien.SKIP_DIRS)
        self.assertIn("src/spiel.py (5 Zeilen)", out)
        self.assertIn("1-3  class Spiel  (2 Methoden)", out)
        self.assertNotIn("def a", out)  # nur die oberste Ebene
        self.assertIn("src/web/app.js", out)
        for hidden in ("fremd", "versteckt", "notizen"):
            self.assertNotIn(hidden, out)

    def test_folder_is_cut_with_a_hint(self):
        for i in range(30):
            self.write(f"m{i:02}.py", "".join(f"def funktion_{j}(): pass\n" for j in range(20)))
        with mock.patch.object(quelltext, "MAX_OUT", 2000):
            out = quelltext.outline(self.root)
        self.assertLess(len(out), 3500)
        self.assertRegex(out, r"…\(\d+ weitere Dateien nicht gezeigt")

    def test_minified_lines_stay_fast(self):
        p = self.write("bundle.js", "var a=function(){" + "x(1),y(2)," * 20_000 + "};\n" + "function ende() {}\n")
        t = time.monotonic()
        out = quelltext.outline(p)
        self.assertLess(time.monotonic() - t, 2)
        self.assertIn("function ende", out)

    def test_tool_only_in_shared_folders(self):
        self.write("a.py", "def f(): pass\n")
        a = self.agent()
        self.assertIn("code_gliederung", a._allowed)
        self.assertIn("code_gliederung", werkzeugtexte.PARALLEL_TOOLS)
        self.assertIn("1-1  def f()", a.execute("code_gliederung", '{"path": "a.py"}'))
        outside = Path(tempfile.gettempdir()).resolve()
        self.assertIn("Kein Zugriff", a.execute("code_gliederung", json.dumps({"path": str(outside)})))
        self.assertIn(werkzeugtexte.OUTLINE_PROMPT, a.system_prompt())
        self.assertNotIn("code_gliederung", agent.Agent(lambda t, x: "yes", commands=True,
                                                         workspace=str(self.root))._allowed)


WINDOWS_DATA = {
    "d": [
        {"Class": "USB", "FriendlyName": "Generischer USB-Hub", "InstanceId": "USB\\VID_05E3&PID_0608\\6&1", "Status": "OK"},
        {"Class": "USB", "FriendlyName": "USB-Verbundgerät", "InstanceId": "USB\\VID_046A&PID_0115\\8&1", "Status": "OK"},
        {"Class": "Keyboard", "FriendlyName": "HID-Tastatur", "InstanceId": "HID\\VID_046A&PID_0115&MI_00\\A&1",
         "Status": "OK"},
        {"Class": "Mouse", "FriendlyName": "HID-konforme Maus", "InstanceId": "HID\\VID_046A&PID_0115&MI_01&COL01\\A",
         "Status": "OK"},
        {"Class": "Ports", "FriendlyName": "USB-SERIAL CH340 (COM5)", "InstanceId": "USB\\VID_1A86&PID_7523\\5&2",
         "Status": "OK"},
        {"Class": "Ports", "FriendlyName": "Kommunikationsanschluss (COM1)", "InstanceId": "ACPI\\PNP0501\\0",
         "Status": "OK"},
        {"Class": "Ports", "FriendlyName": "ECP-Druckeranschluss (LPT1)", "InstanceId": "ACPI\\PNP0401\\0", "Status": "OK"},
        {"Class": "Bluetooth", "FriendlyName": "TP-Link Bluetooth USB Adapter", "InstanceId": "USB\\VID_2357&PID_0604\\3C",
         "Status": "OK"},
        {"Class": "USB", "FriendlyName": "Unbekanntes USB-Gerät (Fehler)", "InstanceId": "USB\\VID_0000&PID_0002\\7",
         "Status": "Error"},
        {"Class": "Camera", "FriendlyName": "HD Webcam", "InstanceId": "USB\\VID_046D&PID_0825&MI_00\\1", "Status": "OK"},
        {"Class": "AudioEndpoint", "FriendlyName": "Mikrofon (HD Webcam)", "InstanceId": "SWD\\MMDEVAPI\\X", "Status": "OK"},
        {"Class": "PrintQueue", "FriendlyName": "Stammdruckwarteschlange", "InstanceId": "SWD\\PRINTENUM\\PRINTQUEUES",
         "Status": "OK"},
        {"Class": "PrintQueue", "FriendlyName": "Brother HL-L2350DW", "InstanceId": "SWD\\PRINTENUM\\{1}", "Status": "OK"},
        {"Class": "DiskDrive", "FriendlyName": "SanDisk Ultra USB Device", "InstanceId": "USBSTOR\\DISK&VEN_SANDISK\\1",
         "Status": "OK"},
    ],
    "b": [{"FriendlyName": "DualSense Wireless Controller", "InstanceId": "BTHENUM\\DEV_14\\A", "Present": False},
          {"FriendlyName": "AirPods", "InstanceId": "BTHENUM\\DEV_22\\B", "Present": True},
          {"FriendlyName": "AirPods", "InstanceId": "BTHLE\\DEV_22\\C", "Present": True}],
    "n": {"USB\\VID_046A&PID_0115\\8&1": "CHERRY Wireless Device", "USB\\VID_05E3&PID_0608\\6&1": "USB2.0 Hub"},
}


class Devices(Folder):
    def test_windows_sections(self):
        out = geraete.windows_sections(WINDOWS_DATA)
        usb = "\n".join(out["usb"])
        self.assertNotIn("Hub", usb)
        self.assertIn("CHERRY Wireless Device (046A:0115) – Tastatur, Maus", usb)
        self.assertIn("USB-SERIAL CH340 (1A86:7523) – serieller Anschluss, CH340", usb)
        self.assertIn("(0000:0002) – Problem: Error", usb)
        self.assertEqual(out["seriell"], ["COM5 – USB-SERIAL CH340", "COM1 – Kommunikationsanschluss"])
        self.assertEqual(out["bluetooth"], ["Adapter: TP-Link Bluetooth USB Adapter",
                                            "gekoppelt: DualSense Wireless Controller (nicht verbunden)",
                                            "gekoppelt: AirPods (verbunden)"])
        self.assertEqual(out["kamera_audio"], ["Kamera: HD Webcam", "Audio: Mikrofon (HD Webcam)"])
        self.assertEqual(out["drucker"], ["Brother HL-L2350DW"])
        self.assertEqual(out["laufwerke"], ["USB-Speicher: SanDisk Ultra USB Device"])

    def test_windows_single_entries_from_powershell(self):
        with mock.patch.object(geraete.plattform, "ps_json", return_value={"d": WINDOWS_DATA["d"][5], "b": None}):
            self.assertEqual(geraete.windows_sections(geraete.windows_data())["seriell"],
                             ["COM1 – Kommunikationsanschluss"])

    @unittest.skipIf(os.name == "nt", "Ordnernamen mit Doppelpunkt wie in /sys gibt es unter Windows nicht")
    def test_linux_usb_from_sysfs(self):
        base = self.root / "bus" / "usb" / "devices"

        def dev(name, **files):
            for k, v in files.items():
                p = base / name / k
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(v + "\n")

        dev("usb1", idVendor="1d6b", idProduct="0002", bDeviceClass="09", product="xHCI Host Controller")
        dev("1-2", idVendor="046d", idProduct="c52b", bDeviceClass="00", manufacturer="Logitech",
            product="USB Receiver")
        dev("1-2:1.0", bInterfaceClass="03", bInterfaceProtocol="01")
        dev("1-2:1.1", bInterfaceClass="03", bInterfaceProtocol="02")
        dev("1-3", idVendor="1a86", idProduct="7523", bDeviceClass="ff", product="USB Serial")
        dev("1-4", idVendor="2341", idProduct="0043", bDeviceClass="02", manufacturer="Arduino (www.arduino.cc)",
            product="Arduino Uno")
        dev("1-4:1.0", bInterfaceClass="02", bInterfaceProtocol="01")
        self.assertEqual(geraete.linux_usb(self.root), [
            "Logitech USB Receiver (046D:C52B) – Tastatur, Maus",
            "USB Serial (1A86:7523) – CH340",
            "Arduino (www.arduino.cc) Arduino Uno (2341:0043) – serieller Anschluss, Arduino"])

    def test_linux_bluetooth_and_cameras(self):
        self.assertEqual(geraete.parse_bluetoothctl("Device 14:3A:9A:CA:31:5F DualSense\nfoo\n"
                                                    "Device AA:BB:CC:DD:EE:FF Meine Box"),
                         [("14:3A:9A:CA:31:5F", "DualSense"), ("AA:BB:CC:DD:EE:FF", "Meine Box")])
        for i in range(2):
            p = self.root / "class" / "video4linux" / f"video{i}" / "name"
            p.parent.mkdir(parents=True)
            p.write_text("HD Webcam\n")
        cards = self.root / "asound" / "cards"
        cards.parent.mkdir()
        cards.write_text(" 0 [PCH            ]: HDA-Intel - HDA Intel PCH\n                      HDA Intel PCH at …\n")
        self.assertEqual(geraete.linux_cameras_audio(self.root, self.root), ["Kamera: HD Webcam",
                                                                             "Audio: HDA Intel PCH"])

    def test_mac_sections(self):
        data = {"SPUSBDataType": [{"_name": "USB31Bus", "_items": [
                    {"_name": "USB2.0 Hub", "product_id": "0x0610", "vendor_id": "0x05e3", "_items": [
                        {"_name": "Arduino Uno", "product_id": "0x0043", "vendor_id": "0x2341  (Arduino SA)"}]}]}],
                "SPBluetoothDataType": [{"controller_properties": {"controller_chipset": "BCM_4387",
                                                                   "controller_state": "attrib_on"},
                                         "device_connected": [{"AirPods": {}}],
                                         "device_not_connected": [{"Magic Mouse": {}}]}],
                "SPCameraDataType": [{"_name": "FaceTime HD-Kamera"}],
                "SPPrintersDataType": [{"_name": "Brother"}]}
        out = geraete.mac_sections(data)
        self.assertEqual(out["usb"], ["Arduino Uno (2341:0043) – Arduino"])
        self.assertEqual(out["bluetooth"], ["Adapter: BCM_4387", "gekoppelt: AirPods (verbunden)",
                                            "gekoppelt: Magic Mouse (nicht verbunden)"])
        self.assertEqual(out["kamera_audio"], ["Kamera: FaceTime HD-Kamera"])
        self.assertEqual(out["drucker"], ["Brother"])

    def test_report(self):
        found = {s: [] for s in geraete.SECTIONS} | {"seriell": ["COM5 – USB-SERIAL CH340"],
                                                     "usb": ["Arduino Uno (2341:0043)"]}
        with mock.patch.object(geraete, "collect", return_value=found):
            out = geraete.report("alle", serial_tool=True)
            self.assertIn("USB-Geräte (1):\n- Arduino Uno (2341:0043)", out)
            self.assertIn("Drucker: keine gefunden", out)
            self.assertIn("mit dem Werkzeug seriell", out)
            self.assertIn("Treiber installieren", out)
            only = geraete.report("seriell")
            self.assertNotIn("USB-Geräte", only)
            self.assertNotIn("Werkzeug seriell", only)  # ohne das Werkzeug kein Hinweis darauf
            self.assertIn("USB-Geräte", geraete.report("unsinn"))  # unbekannte Art: alles
        with mock.patch.object(geraete, "collect", side_effect=RuntimeError("kaputt")):
            self.assertIn("ließen sich nicht ermitteln: kaputt", geraete.report())

    def test_removable_drive_hint(self):
        line = geraete._drive_line(str(self.root), "STICK", "Wechseldatenträger", True, roots=[])
        self.assertIn("„STICK“ Wechseldatenträger", line)
        self.assertIn(geraete.NOT_SHARED, line)
        shared = geraete._drive_line(str(self.root), "", "Wechseldatenträger", True, roots=[self.root / "x"])
        self.assertIn("freigegebene Ordner darauf", shared)

    def test_tool_group(self):
        on = agent.Agent(lambda t, x: "yes", devices=True)
        self.assertIn("geraete_ansehen", on._allowed)
        self.assertNotIn("seriell", on._allowed)  # senden nur mit Befehlen
        self.assertIn(werkzeugtexte.DEVICES_PROMPT, on.system_prompt())
        both = agent.Agent(lambda t, x: "yes", commands=True, workspace=str(self.root), devices=True)
        self.assertIn("seriell", both._allowed)
        self.assertIn(werkzeugtexte.SERIAL_PROMPT, both.system_prompt())
        off = agent.Agent(lambda t, x: "yes", commands=True, workspace=str(self.root), devices=True,
                          groups={"devices": False})
        self.assertFalse({"geraete_ansehen", "seriell"} & off._allowed)
        self.assertFalse({"geraete_ansehen", "seriell"} & agent.Agent(lambda t, x: "yes", commands=True,
                                                                     workspace=str(self.root))._allowed)
        self.assertIn("devices", werkzeugtexte.TOOL_GROUPS)
        for name in ("code_gliederung", "geraete_ansehen", "seriell"):
            self.assertIn(name, werkzeugtexte.LABELS)
        with mock.patch.object(geraete, "collect", return_value={s: [] for s in geraete.SECTIONS}):
            self.assertIn("Angeschlossene Geräte", on.execute("geraete_ansehen", "{}"))


class FakePort:
    """Antwortet wie ein Board: beim Öffnen eine Startmeldung, auf „ping“ ein „pong“."""
    instances = []

    def __init__(self, path, baud, boot=b"Bereit\r\n", reply=b"pong\r\n"):
        self.path, self.baud, self.sent = path, baud, b""
        self.queue = [boot] if boot else []
        self.reply = reply
        self.closed = False
        FakePort.instances.append(self)

    def read(self):
        return self.queue.pop(0) if self.queue else b""

    def write(self, data):
        self.sent += data
        if data.strip() == b"ping":
            self.queue.append(self.reply)

    def close(self):
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


NORMALIZE = seriell.normalize  # die echte Prüfung (die Tests unten ersetzen sie)


class Serial(unittest.TestCase):
    def setUp(self):
        FakePort.instances.clear()
        patcher = mock.patch.object(seriell, "normalize", side_effect=lambda p: (p, "/dev/" + p))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_names_are_checked(self):
        with mock.patch.object(seriell.plattform, "WINDOWS", True):
            self.assertEqual(NORMALIZE("com3"), ("COM3", "\\\\.\\COM3"))
            self.assertEqual(NORMALIZE("\\\\.\\COM12"), ("COM12", "\\\\.\\COM12"))
            for bad in ("LPT1", "C:\\Windows\\win.ini", "COM", "NUL"):
                with self.assertRaises(ToolError):
                    NORMALIZE(bad)
        with mock.patch.object(seriell.plattform, "WINDOWS", False):
            for bad in ("/dev/sda", "/etc/passwd", "/dev/ttyUSB0/../sda", "COM3"):
                with self.assertRaises(ToolError):
                    NORMALIZE(bad)
            with self.assertRaisesRegex(ToolError, "gibt es nicht"):
                NORMALIZE("/dev/ttyUSB97")

    def test_wait_send_read(self):
        with mock.patch.object(seriell, "MAX_WAIT_MS", 60):
            out = seriell.talk("ttyUSB0", 115200, send="ping", read_ms=60, opener=FakePort)
        port = FakePort.instances[0]
        self.assertEqual((port.path, port.baud, port.sent), ("/dev/ttyUSB0", 115200, b"ping\n"))
        self.assertTrue(port.closed)
        self.assertIn("gesendet: 'ping' + LF", out)
        self.assertIn("Vor dem Senden (8 Bytes):\nBereit", out)
        self.assertIn("Empfangen (6 Bytes):\npong", out)

    def test_line_endings_and_read_only(self):
        seriell.talk("x", send="ping", newline="CRLF", wait_ms=0, read_ms=20, opener=FakePort)
        self.assertEqual(FakePort.instances[-1].sent, b"ping\r\n")
        seriell.talk("x", send="M105", newline="keins", wait_ms=0, read_ms=20, opener=FakePort)
        self.assertEqual(FakePort.instances[-1].sent, b"M105")
        out = seriell.talk("x", read_ms=20, opener=FakePort)
        self.assertEqual(FakePort.instances[-1].sent, b"")
        self.assertIn("nur gelesen", out)
        self.assertIn("Empfangen (8 Bytes):\nBereit", out)

    def test_nothing_received_and_binary(self):
        out = seriell.talk("x", read_ms=20, opener=lambda p, b: FakePort(p, b, boot=b""))
        self.assertIn("Nichts empfangen", out)
        out = seriell.talk("x", read_ms=20, opener=lambda p, b: FakePort(p, b, boot=bytes(range(200))))
        self.assertIn("(Binärdaten, hexadezimal)\n00 01 02", out)
        with self.assertRaisesRegex(ToolError, "keine gültige Baudrate"):
            seriell.talk("x", baud=10, opener=FakePort)

    def test_stop_ends_reading_at_once(self):
        stop = threading.Event()
        threading.Timer(0.1, stop.set).start()
        t = time.monotonic()
        out = seriell.talk("x", read_ms=10_000, stop=stop, opener=FakePort)
        self.assertLess(time.monotonic() - t, 2)
        self.assertIn("(Vom Nutzer gestoppt.)", out)
        self.assertTrue(FakePort.instances[-1].closed)

    def test_tool_asks_first(self):
        answers = []
        a = agent.Agent(lambda t, x: answers.append((t, x)) or "no", commands=True, workspace=".", devices=True)
        with mock.patch.object(seriell, "talk") as talk:
            out = a.execute("seriell", '{"port": "COM3", "senden": "ping"}')
        self.assertEqual(out, "Vom Nutzer abgelehnt.")
        talk.assert_not_called()
        self.assertIn("Senden: ping", answers[0][1])
        a = agent.Agent(lambda t, x: "yes", commands=True, workspace=".", devices=True)
        with mock.patch.object(seriell, "talk", return_value="COM3 mit 9600 Baud, nur gelesen") as talk:
            self.assertIn("nur gelesen", a.execute("seriell", '{"port": "COM3"}'))
        self.assertIs(talk.call_args.kwargs["stop"], a.stop)

    def test_errors_reach_the_model(self):
        a = agent.Agent(lambda t, x: "yes", commands=True, workspace=".", devices=True)
        with mock.patch.object(seriell, "talk", side_effect=ToolError("COM3 ist belegt")):
            self.assertEqual(a.execute("seriell", '{"port": "COM3"}'), "Fehler: COM3 ist belegt")


@unittest.skipUnless(plattform.WINDOWS, "Windows-API")
class SerialWindows(unittest.TestCase):
    def test_structures(self):
        import ctypes
        self.assertEqual(ctypes.sizeof(seriell.DCB), 28)
        self.assertEqual(ctypes.sizeof(seriell.COMMTIMEOUTS), 20)

    def test_missing_port(self):
        with self.assertRaisesRegex(ToolError, "gibt es nicht"):
            seriell.Port("\\\\.\\COM199", 9600)


@unittest.skipUnless(os.name == "posix" and hasattr(os, "openpty"), "Pseudo-Terminal")
class SerialPosix(unittest.TestCase):
    """Echter Durchlauf über termios mit einem Pseudo-Terminal statt eines Geräts."""

    def test_roundtrip(self):
        master, slave = os.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        name = os.ttyname(slave)
        import tty
        tty.setraw(slave)  # sonst schickt das Terminal alles als Echo zurück
        os.write(master, b"alt\n")  # vor dem Öffnen: wird verworfen
        time.sleep(0.1)  # der Kernel reicht es verzögert an die Gegenseite weiter
        os.set_blocking(master, False)

        def answer():
            data = b""
            deadline = time.monotonic() + 3
            while b"\n" not in data and time.monotonic() < deadline:
                try:
                    data += os.read(master, 100)
                except BlockingIOError:
                    time.sleep(0.01)
            os.write(master, b"pong " + data)

        threading.Thread(target=answer, daemon=True).start()
        with mock.patch.object(seriell, "normalize", return_value=(name, name)):
            out = seriell.talk(name, 115200, send="ping", wait_ms=0, read_ms=500)
        self.assertIn("Empfangen", out)
        self.assertIn("pong ping", out)
        self.assertNotIn("alt", out)

    def test_custom_baud_rate(self):
        if not sys.platform.startswith("linux"):
            self.skipTest("termios2 nur unter Linux")
        master, slave = os.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        try:
            seriell.Port(os.ttyname(slave), 250000).close()
        except OSError as e:  # Pseudo-Terminals kennen manche Kernel-Aufrufe nicht
            self.skipTest(f"Pseudo-Terminal: {e}")


if __name__ == "__main__":
    unittest.main()
