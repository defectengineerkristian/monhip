"""Tests für die macOS-Zweige (Monhip aus dem Quellcode auf einem Mac) – ohne Mac: macOS wird hier nachgestellt
(plattform.MAC, Prozessor, Programme), geprüft werden die gewählten Downloads und die Befehle, die Monhip startet.
Dazu, dass sich Windows und Linux dabei nicht ändern: python -m unittest discover -s progress/tests -p test_mac.py"""

import os
import plistlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "app"))

import plattform


def done(code=0, out=b""):
    return subprocess.CompletedProcess([], code, out, b"")


class Downloads(unittest.TestCase):
    """Auf einem Mac die Mac-Fassungen – vorher hätte Monhip dort die Linux-Programme geladen."""

    def test_llama_cpp(self):
        import llamacpp
        tag = "b13341"
        release = {"tag_name": tag, "assets": [
            {"name": n, "size": 1, "browser_download_url": n}
            for n in (f"llama-{tag}-bin-macos-arm64.tar.gz", f"llama-{tag}-bin-ubuntu-x64.tar.gz",
                      f"llama-{tag}-bin-ubuntu-vulkan-x64.tar.gz", f"llama-{tag}-xcframework.zip")]}
        with mock.patch.object(llamacpp.platform, "machine", return_value="arm64"):
            kind, assets = llamacpp._pick_assets(release, "apple", None, linux=True, mac=True)
        self.assertEqual((kind, [a["name"] for a in assets]), ("Metal", [f"llama-{tag}-bin-macos-arm64.tar.gz"]))
        old = {"tag_name": "b5000", "assets": [{"name": "llama-b5000-bin-macos-x64.zip", "size": 1,
                                                "browser_download_url": "x"}]}
        with mock.patch.object(llamacpp.platform, "machine", return_value="x86_64"):  # Intel-Mac, älteres Release
            self.assertEqual(llamacpp._pick_assets(old, "intel", None, linux=True, mac=True)[0], "CPU")
            self.assertEqual(llamacpp._pick_assets(release, "intel", None, linux=True, mac=True), ("", []))
        for asset, kind in ((f"llama-{tag}-bin-macos-arm64.tar.gz", "metal"), ("llama-b5000-bin-macos-x64.zip", "cpu")):
            m = llamacpp._FOLDER_RE.match(llamacpp._folder(asset))
            self.assertEqual((m.group(1), m.group(2)), (asset.split("-")[1][1:], kind))
        import engines
        self.assertEqual(engines.kind_label("metal"), "Metal")

    def test_mac_gpu_name(self):
        import llamacpp
        profiler = "Graphics/Displays:\n\n    Apple M2 Pro:\n\n      Chipset Model: Apple M2 Pro\n      Type: GPU\n"
        with mock.patch.object(llamacpp.plattform, "MAC", True), \
                mock.patch.object(llamacpp, "_run", side_effect=lambda args: profiler if args[0] == "system_profiler"
                                  else ""):
            self.assertEqual(llamacpp.detect_gpu(), ("apple", "Apple M2 Pro", None))

    def test_stable_diffusion_cpp(self):
        import sdcpp
        names = ["sd-master-c48ce01-bin-Darwin-macOS-26.7.3-arm64.zip", "sd-master-c48ce01-bin-win-cpu-x64.zip",
                 "sd-master-c48ce01-bin-Linux-Ubuntu-24.04-x86_64-vulkan.zip"]
        release = {"tag_name": "master-1248-c48ce01", "assets": [{"name": n, "size": 1} for n in names]}
        with mock.patch.object(sdcpp.platform, "machine", return_value="arm64"):
            kind, assets = sdcpp._pick(release, "apple", None, linux=True, mac=True)
        self.assertEqual((kind, [a["name"] for a in assets]), ("metal", [names[0]]))
        with mock.patch.object(sdcpp.platform, "machine", return_value="x86_64"):  # Intel-Mac: gibt es nicht
            self.assertEqual(sdcpp._pick(release, "intel", None, linux=True, mac=True), ("", []))
            # Linux bleibt, wie es war
            self.assertEqual(sdcpp._pick(release, "amd", None, linux=True, mac=False)[1][0]["name"], names[2])

    def test_audiobook_engine_and_ffmpeg(self):
        import hoerbuch
        names = ["audio-v0.9.8-bin-macos-arm64-metal.tar.gz", "audio-v0.9.8-bin-macos-x64-cpu.tar.gz",
                 "audio-v0.9.8-bin-ubuntu-x64-vulkan.tar.gz", "audio-v0.9.8-bin-ubuntu-x64-cpu.tar.gz"]
        assets = {n: {"name": n} for n in names}
        with mock.patch.object(hoerbuch.plattform, "MAC", True), mock.patch.object(hoerbuch.plattform, "WINDOWS",
                                                                                     False):
            with mock.patch.object(hoerbuch.platform, "machine", return_value="arm64"):
                self.assertEqual(hoerbuch._pick(assets, "apple", None), ("metal", assets[names[0]]))
            with mock.patch.object(hoerbuch.platform, "machine", return_value="x86_64"):
                self.assertEqual(hoerbuch._pick(assets, "intel", None), ("cpu", assets[names[1]]))
            with self.assertRaisesRegex(RuntimeError, "brew install ffmpeg"):
                hoerbuch.ffmpeg_download()
        self.assertEqual(hoerbuch.backend_of(Path("server/audiocpp-b908-metal/audiocpp_cli")), "metal")
        self.assertEqual(hoerbuch.backend_of(Path("server/audiocpp-b905-cuda13.3/audiocpp_cli")), "cuda")
        with mock.patch.object(hoerbuch.plattform, "MAC", False), mock.patch.object(hoerbuch.plattform, "WINDOWS",
                                                                                      False), \
                mock.patch.object(hoerbuch.platform, "machine", return_value="aarch64"):
            self.assertEqual(hoerbuch._pick(assets, "amd", None), ("", None))  # ARM-Linux: kein x64-Programm

    def test_3d_engine_and_piper(self):
        import sprachausgabe
        import trellis
        release = {"assets": [{"name": "trellis-vulkan-linux-x64.tar.gz"}]}
        with mock.patch.object(trellis.platform, "machine", return_value="x86_64"):
            self.assertEqual(trellis._pick(release, "amd", None, None, linux=True, mac=True), ("", None))
            self.assertEqual(trellis._pick(release, "amd", None, None, linux=True, mac=False)[0], "vulkan")
        self.assertEqual(sprachausgabe.asset_name(windows=False, machine="arm64", mac=True),
                         "piper_macos_aarch64.tar.gz")
        self.assertEqual(sprachausgabe.asset_name(windows=False, machine="x86_64", mac=True), "piper_macos_x64.tar.gz")
        self.assertEqual(sprachausgabe.asset_name(windows=False, machine="x86_64", mac=False),
                         "piper_linux_x86_64.tar.gz")
        self.assertIn(("afplay", ()), sprachausgabe.PLAYERS)  # eingebaut in macOS
        self.assertEqual(sprachausgabe.PLAYERS[0][0], "pw-play")  # Linux wie bisher zuerst


class Platform(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.home, ignore_errors=True))
        for patch in (mock.patch.object(plattform, "MAC", True), mock.patch.object(plattform, "LINUX", False),
                      mock.patch.object(plattform, "WINDOWS", False),
                      mock.patch.object(plattform.Path, "home", return_value=self.home)):
            patch.start()
            self.addCleanup(patch.stop)

    def test_homebrew_programs_are_found_without_path(self):
        def which(name, path=None):
            return f"/opt/homebrew/bin/{name}" if path and "/opt/homebrew/bin" in path else None

        with mock.patch.object(plattform.shutil, "which", side_effect=which):
            self.assertEqual(plattform.which("ffmpeg"), "/opt/homebrew/bin/ffmpeg")

    def test_library_path_variable(self):
        with mock.patch.object(plattform, "LIBRARY_VAR", "DYLD_LIBRARY_PATH"):
            env = plattform.add_library_dirs({"DYLD_LIBRARY_PATH": "/alt"}, ["/neu"])
        self.assertEqual(env["DYLD_LIBRARY_PATH"], os.pathsep.join(["/neu", "/alt"]))
        with mock.patch.object(plattform, "WINDOWS", True):
            self.assertEqual(plattform.add_library_dirs({}, ["/neu"]), {})

    def test_autostart_launch_agent(self):
        with mock.patch.object(plattform.shutil, "which", return_value=None):  # kein installiertes „monhip“-Paket
            plattform.set_autostart(True)
        f = self.home / "Library" / "LaunchAgents" / f"{plattform.MAC_AGENT}.plist"
        with open(f, "rb") as data:
            plist = plistlib.load(data)
        self.assertEqual((plist["Label"], plist["RunAtLoad"]), (plattform.MAC_AGENT, True))
        self.assertTrue(plist["ProgramArguments"][-1].endswith("Monhip.pyw"))
        self.assertTrue(plattform.autostart_enabled())
        plattform.set_autostart(False)
        self.assertFalse(f.exists())

    def test_keep_awake_with_caffeinate(self):
        proc = mock.Mock(spec=subprocess.Popen)
        self.addCleanup(setattr, plattform, "_awake", None)
        with mock.patch.object(plattform, "which", side_effect=lambda n: "/usr/bin/caffeinate" if n == "caffeinate"
                               else None), mock.patch.object(plattform, "popen", return_value=proc) as popen:
            plattform.keep_awake(True)
        self.assertEqual(popen.call_args.args[0], ["/usr/bin/caffeinate", "-i", "-w", str(os.getpid())])
        with mock.patch.object(plattform, "kill_tree") as kill:
            plattform.keep_awake(False)
        kill.assert_called_once_with(proc)

    def test_trash_falls_back_to_the_users_trash(self):
        doomed = self.home / "alt.txt"
        doomed.write_text("x", encoding="utf-8")
        with mock.patch.object(plattform, "which", return_value=None), \
                mock.patch.object(plattform.subprocess, "run", return_value=done(1)) as run:
            plattform.recycle(doomed)  # Finder lehnt ab (keine Erlaubnis): selbst in den Papierkorb
        args = run.call_args.args[0]
        self.assertEqual((args[0], args[-1]), ("osascript", str(doomed)))  # Pfad als Argument, nicht im Skript
        self.assertFalse(doomed.exists())
        self.assertEqual((self.home / ".Trash" / "alt.txt").read_text(encoding="utf-8"), "x")

    def test_show_in_finder(self):
        with mock.patch.object(plattform.subprocess, "Popen") as popen:
            plattform.show_in_folder(self.home / "bild.png")
        self.assertEqual(popen.call_args.args[0], ["open", "-R", str(self.home / "bild.png")])


class Desktop(unittest.TestCase):
    """Mitteilungen, Zwischenablage, Bildschirmfoto, Aufnahme, Netzwerk und Rechtsklick auf dem Mac."""

    def test_notification_keeps_text_out_of_the_script(self):
        import reminders
        with mock.patch.object(reminders.plattform, "MAC", True), \
                mock.patch.object(reminders.subprocess, "run", return_value=done()) as run:
            self.assertTrue(reminders.notify('Erinnerung', 'Tee " & do shell script "x'))
        args = run.call_args.args[0]
        self.assertEqual(args[0], "osascript")
        self.assertEqual(args[-2:], ["Erinnerung", 'Tee " & do shell script "x'])
        self.assertNotIn("do shell script", " ".join(args[:-2]))

    def test_clipboard_text_with_pbcopy(self):
        import filedrop
        with mock.patch.object(filedrop.plattform, "MAC", True):
            self.assertEqual(filedrop._tool(write=True), ["pbcopy"])
            with mock.patch.object(filedrop.subprocess, "run", return_value=done(0, b"Hallo")) as run:
                self.assertIsNone(filedrop._read("image/png"))  # Bilder gibt pbpaste nicht her
                run.assert_not_called()
                self.assertEqual(filedrop._read("text/plain;charset=utf-8"), b"Hallo")
                self.assertEqual(run.call_args.args[0], ["pbpaste"])
            self.assertEqual(filedrop._targets(None), [])

    def test_screenshot_with_screencapture(self):
        import images
        png = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + (1440).to_bytes(4, "big") + (900).to_bytes(4, "big")
               + b"\x08\x02\x00\x00\x00")

        def run(args, **_kw):
            Path(args[-1]).write_bytes(png)
            return done()

        with tempfile.TemporaryDirectory() as d, mock.patch.object(images.plattform, "MAC", True), \
                mock.patch.object(images.plattform, "WAYLAND", False), mock.patch.object(images, "pillow",
                                                                                         return_value=None), \
                mock.patch.object(images.plattform, "which", side_effect=lambda n: f"/usr/sbin/{n}"), \
                mock.patch.object(images.subprocess, "run", side_effect=run) as called:
            path, w, h = images._screenshot_linux(Path(d) / "shot.png")
        self.assertEqual((w, h), (1440, 900))
        self.assertEqual(called.call_args.args[0][:2], ["/usr/sbin/screencapture", "-x"])

    def test_recorder_uses_ffmpeg_on_a_mac(self):
        import spracherkennung as speech
        proc = mock.Mock()
        proc.poll.return_value = None
        with tempfile.TemporaryDirectory() as d, mock.patch.object(speech, "TEMP_DIR", Path(d)), \
                mock.patch.object(speech.plattform, "MAC", True), \
                mock.patch.object(speech.plattform, "which", side_effect=lambda n: "/opt/homebrew/bin/ffmpeg"
                                  if n == "ffmpeg" else None), \
                mock.patch.object(speech.plattform, "popen", return_value=proc) as popen, \
                mock.patch.object(speech.time, "sleep"):
            rec = speech.LinuxRecorder()
            rec.start()
            args = popen.call_args.args[0]
            self.assertEqual(args[0], "/opt/homebrew/bin/ffmpeg")
            self.assertEqual(args[args.index("-f") + 1:args.index("-i") + 2], ["avfoundation", "-i", ":0"])
            self.assertTrue(args[-1].endswith(".wav"))
            rec._proc = None
        with mock.patch.object(speech.plattform, "MAC", True), mock.patch.object(speech.plattform, "which",
                                                                                   return_value=None):
            with self.assertRaisesRegex(RuntimeError, "brew install ffmpeg"):
                speech.LinuxRecorder().start()

    def test_network_view_parsers(self):
        import netzwerk
        lsof = ("COMMAND   PID USER   FD   TYPE DEVICE SIZE/OFF NODE NAME\n"
                "Google\\x20 412 alex   23u  IPv4 0x1      0t0  TCP 192.168.1.5:51234->140.82.112.3:443 (ESTABLISHED)\n"
                "Safari    500 alex   30u  IPv6 0x2      0t0  TCP [2a02::1]:50000->[2606:4700::6810]:443 (ESTABLISHED)\n")
        self.assertEqual(netzwerk.parse_lsof(lsof), [{"p": "Google ", "ip": "140.82.112.3", "port": 443},
                                                     {"p": "Safari", "ip": "2606:4700::6810", "port": 443}])
        netstat = ("Name  Mtu   Network       Address            Ipkts Ierrs     Ibytes    Opkts Oerrs     Obytes  Coll\n"
                   "lo0   16384 <Link#1>                          100     0       5000      100     0       5000     0\n"
                   "en0   1500  <Link#6>      a4:83:e7:00:00:01  5000     0 6000000000     3000     0  400000000     0\n"
                   "en0   1500  192.168.1     192.168.1.5        5000     -  600000000     3000     -   40000000     -\n"
                   "utun0 1380  <Link#14>                           0     0          0        0     0          0     0\n")
        self.assertEqual(netzwerk.parse_netstat_ib(netstat), [{"name": "en0", "rx": 6000000000, "tx": 400000000}])
        arp = ("? (192.168.1.1) at 3c:a6:2f:1:2:3 on en0 ifscope [ethernet]\n"
               "? (192.168.1.40) at (incomplete) on en0 ifscope [ethernet]\n"
               "? (192.168.1.255) at ff:ff:ff:ff:ff:ff on en0 ifscope [ethernet]\n"
               "? (224.0.0.251) at 1:0:5e:0:0:fb on en0 ifscope permanent [ethernet]\n")
        self.assertEqual(netzwerk.parse_arp_an(arp), [{"ip": "192.168.1.1", "mac": "3c:a6:2f:01:02:03",
                                                       "state": "Reachable"}])
        self.assertEqual(netzwerk.parse_route_get("   route to: default\n    gateway: 192.168.1.1\n"), "192.168.1.1")
        with mock.patch.object(netzwerk.plattform, "MAC", True), \
                mock.patch.object(netzwerk.subprocess, "run", side_effect=lambda args, **kw: subprocess.CompletedProcess(
                    args, 0, {"lsof": lsof, "netstat": netstat, "arp": arp}.get(args[0], "gateway: 10.0.0.1"), "")):
            view = netzwerk.local_view()
        self.assertEqual((len(view["c"]), view["gw"], view["n"][0]["ip"]), (2, "10.0.0.1", "192.168.1.1"))

    def test_right_click_and_fonts(self):
        import widgets
        calls = []
        fake = mock.Mock(bind=lambda event, callback, add=None: calls.append(event))
        with mock.patch.object(widgets, "RIGHT_CLICK", ("<Button-2>", "<Button-3>", "<Control-Button-1>")):
            widgets.bind_right_click(fake, print)
        self.assertEqual(calls, ["<Button-2>", "<Button-3>", "<Control-Button-1>"])
        if sys.platform != "darwin":
            self.assertEqual(widgets.RIGHT_CLICK, ("<Button-3>",))  # Windows und Linux wie bisher
        self.assertNotEqual(plattform.UI_FONT, "sans-serif" if sys.platform == "darwin" else "")


if __name__ == "__main__":
    unittest.main()
