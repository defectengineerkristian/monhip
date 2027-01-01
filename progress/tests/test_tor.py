"""Tests für „Suchen über Tor“ (web.py) ohne echtes Tor: Ein kleiner SOCKS5-Server spielt Tor und reicht jede
Verbindung an einen Test-Webserver weiter. Geprüft wird, dass Suche, Seiten und Downloads über ihn laufen, die Namen
der Seiten an Tor gehen (nie eine Namensauflösung hier), ein Proxy aus der Umgebung außen vor bleibt und ohne Tor
keine Verbindung entsteht: python -m unittest discover -s progress/tests -p test_tor.py"""

import http.server
import ipaddress
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "app"))

import web

PAGE = b"<html><head><title>Testseite</title></head><body><p>Hallo aus dem Tor-Test.</p></body></html>"
DDG = (b'<html><body><a class="result__a" href="https://example.org/eins">Erster Treffer</a>'
       b'<a class="result__snippet">Kurztext eins</a></body></html>')


class FakeWeb(http.server.BaseHTTPRequestHandler):
    ddg = DDG  # Antwort auf die Suche (POST)
    seen: list[tuple[str, str]] = []  # (Rechner, Pfad) der abgerufenen Seiten

    def log_message(self, *args):
        pass

    def _send(self, body: bytes, ctype="text/html; charset=utf-8"):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.seen.append((self.headers["Host"], self.path))
        self._send(b"datei-inhalt", "application/octet-stream") if self.path.endswith(".bin") else self._send(PAGE)

    def do_HEAD(self):
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", "12")
        self.end_headers()

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self._send(self.ddg)


class QuietServer(http.server.ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        pass  # find_tor schickt dem Webserver absichtlich einen Tor-Gruß – dessen Fehler gehört nicht in die Ausgabe


class FakeTor:
    """SOCKS5 wie Tor (ohne Anmeldung, CONNECT mit Namen): merkt sich die Ziele und verbindet jedes mit target."""

    def __init__(self, target: tuple[str, int], refuse: int = 0):
        self.target, self.refuse, self.seen = target, refuse, []
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def close(self):
        self.sock.close()

    def _serve(self):
        while True:
            try:
                client, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._handle, args=(client,), daemon=True).start()

    @staticmethod
    def _exact(s, n):
        data = b""
        while len(data) < n:
            chunk = s.recv(n - len(data))
            if not chunk:
                raise OSError("zu")
            data += chunk
        return data

    def _handle(self, client):
        try:
            ver, n = self._exact(client, 2)
            self._exact(client, n)
            client.sendall(b"\x05\x00")
            try:
                head = self._exact(client, 4)
            except OSError:  # nur die Prüfung „läuft Tor?“ – danach zu
                return
            atyp = head[3]
            if atyp == 3:
                host = self._exact(client, self._exact(client, 1)[0]).decode()
            else:
                host = socket.inet_ntop(socket.AF_INET if atyp == 1 else socket.AF_INET6,
                                        self._exact(client, 4 if atyp == 1 else 16))
            port = int.from_bytes(self._exact(client, 2), "big")
            self.seen.append((atyp, host, port))
            if self.refuse:
                client.sendall(bytes([5, self.refuse, 0, 1, 0, 0, 0, 0, 0, 0]))
                return
            upstream = socket.create_connection(self.target)
            try:
                client.sendall(b"\x05\x00\x00\x01\x7f\x00\x00\x01\x00\x00")
                back = threading.Thread(target=self._pipe, args=(upstream, client), daemon=True)
                back.start()
                self._pipe(client, upstream)
                back.join(5)
            finally:
                upstream.close()
        except OSError:
            pass
        finally:
            client.close()

    @staticmethod
    def _pipe(src, dst):
        try:
            while data := src.recv(65536):
                dst.sendall(data)
        except OSError:
            pass
        finally:
            try:
                dst.shutdown(socket.SHUT_WR)
            except OSError:
                pass


_real_getaddrinfo = socket.getaddrinfo


def no_dns(host, *args, **kwargs):
    """Wächter statt socket.getaddrinfo: Zahlenadressen (127.0.0.1 zu Tor) gehen, ein Name wäre eine Namensauflösung
    am eigenen Rechner – genau die darf es über Tor nicht geben."""
    try:
        ipaddress.ip_address(host)
    except ValueError:
        raise AssertionError(f"Namensauflösung am eigenen Rechner: {host}") from None
    return _real_getaddrinfo(host, *args, **kwargs)


class Tor(unittest.TestCase):
    def setUp(self):
        self.httpd = QuietServer(("127.0.0.1", 0), FakeWeb)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        self.tor = FakeTor(self.httpd.server_address)
        self.addCleanup(self.tor.close)
        for patch in (mock.patch.object(web, "TOR_PORTS", (self.tor.port,)),
                      mock.patch.object(web, "TOR_TIMEOUT", 10)):
            patch.start()
            self.addCleanup(patch.stop)
        web.use_tor(True)
        self.addCleanup(web.use_tor, False)

    def test_page_goes_through_tor_by_name(self):
        with mock.patch.object(web.socket, "getaddrinfo", side_effect=no_dns):
            text = web.fetch("http://beispiel.test/seite")
        self.assertIn("Hallo aus dem Tor-Test.", text)
        self.assertIn("Titel: Testseite", text)
        self.assertEqual(self.tor.seen, [(3, "beispiel.test", 80)])  # Adressart 3 = Name, aufgelöst erst von Tor

    def test_umlauts_and_spaces(self):
        """…/wiki/Köln führte zu einem Fehler, bevor die Anfrage überhaupt hinausging."""
        for given, sent in (("https://de.wikipedia.org/wiki/Köln", "https://de.wikipedia.org/wiki/K%C3%B6ln"),
                            ("https://a.de/wiki/K%C3%B6ln?q=[1]|2", "https://a.de/wiki/K%C3%B6ln?q=[1]|2"),
                            (" http://münchen.de:80/a b?q=ä 100%\n", "http://xn--mnchen-3ya.de:80/a%20b?q=%C3%A4%20100%25"),
                            ("https://fußball.de/#Über uns", "https://xn--fuball-cta.de/#%C3%9Cber%20uns"),
                            ("http://[::1]:80/ä", "http://[::1]:80/%C3%A4")):
            with self.subTest(given=given):
                self.assertEqual(web.ascii_url(given), sent)
                self.assertEqual(web.ascii_url(sent), sent)
        FakeWeb.seen.clear()
        self.assertIn("Hallo", web.fetch("http://münchen.test/wiki/Bad Tölz?q=ä"))
        self.assertEqual(FakeWeb.seen, [("xn--mnchen-3ya.test", "/wiki/Bad%20T%C3%B6lz?q=%C3%A4")])
        self.assertEqual(web.download_info("http://dateien.test/Übersicht 1.bin")["name"], "Übersicht 1.bin")

    def test_search_goes_through_tor(self):
        real_get = web._get

        def plain(url, **kwargs):  # der Test-Webserver kann kein HTTPS – dieselbe Anfrage über HTTP
            return real_get(url.replace("https://", "http://"), **kwargs)

        with mock.patch.object(web, "_get", side_effect=plain), \
                mock.patch.object(web.socket, "getaddrinfo", side_effect=no_dns):
            result = web.search("monhip")
        self.assertIn("Erster Treffer", result)
        self.assertEqual(self.tor.seen, [(3, "html.duckduckgo.com", 80)])

    def test_blocked_search_over_tor_says_so(self):
        """DuckDuckGo sperrt automatische Suchen über Tor oft (echt getestet am 15.12.2026) – Monhip sagt das klar,
        statt es zu umgehen."""
        real_get = web._get
        blocked = b"<html><body>anomaly-modal: Unfortunately, bots use DuckDuckGo too.</body></html>"
        with mock.patch.object(FakeWeb, "ddg", blocked), \
                mock.patch.object(web, "_get", side_effect=lambda url, **kw: real_get(url.replace("https://", "http://"),
                                                                                       **kw)):
            with self.assertRaisesRegex(RuntimeError, "über Tor gerade nicht zu"):
                web.search("monhip")
        web.use_tor(False)  # direkt (ohne Netz nachgestellt): die bisherige Meldung
        with mock.patch.object(web, "_get", return_value=(blocked.decode(), "text/html", "https://x")):
            with self.assertRaisesRegex(RuntimeError, "blockiert gerade automatische Anfragen"):
                web.search("monhip")

    def test_download_goes_through_tor(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(web.socket, "getaddrinfo", side_effect=no_dns):
            info = web.download_info("http://dateien.test/archiv.bin")
            n, _ctype, _final = web.download(info["url"], Path(d) / "archiv.bin", 1000)
            self.assertEqual((Path(d) / "archiv.bin").read_bytes(), b"datei-inhalt")
        self.assertEqual((info["size"], n), (12, 12))
        self.assertTrue(all(host == "dateien.test" for _, host, _ in self.tor.seen))

    def test_proxy_from_the_environment_is_ignored(self):
        with mock.patch.dict(os.environ, {"HTTP_PROXY": "http://127.0.0.1:1", "http_proxy": "http://127.0.0.1:1"}):
            self.assertIn("Hallo", web.fetch("http://proxy-umgehung.test/"))
        self.assertEqual(self.tor.seen[-1][1], "proxy-umgehung.test")

    def test_without_tor_there_is_no_connection(self):
        free = socket.create_server(("127.0.0.1", 0))
        port = free.getsockname()[1]
        free.close()  # niemand hört dort
        targets = []
        real = socket.create_connection

        def watch(address, *args, **kwargs):
            targets.append(address[0])
            return real(address, *args, **kwargs)

        with mock.patch.object(web, "TOR_PORTS", (port,)), mock.patch.object(web.socket, "create_connection",
                                                                           side_effect=watch):
            web.use_tor(True)
            with self.assertRaises(web.TorError) as caught:  # Tors Meldung pur, nicht in „<urlopen error …>“
                web.fetch("http://geheim.test/")
            self.assertTrue(str(caught.exception).startswith("Tor ist nicht erreichbar"))
        self.assertEqual(set(targets), {"127.0.0.1"})  # nie direkt zum Ziel

    def test_private_targets_are_refused_without_dns(self):
        with mock.patch.object(web.socket, "getaddrinfo", side_effect=no_dns):
            for url in ("http://192.168.178.1/", "http://127.0.0.1:8080/", "http://[::1]/", "http://localhost/",
                        "http://drucker.local/", "http://nas.home.arpa/"):
                with self.subTest(url=url), self.assertRaises(PermissionError):
                    web._check_public(url)
            web._check_public("https://example.org/")  # Namen prüft erst Tor
            web._check_public("http://duckduckgogg42xjoc72x3sjasowoarfbgcmvfimaftt6twagswzczad.onion/")
        self.assertEqual(self.tor.seen, [])

    def test_tor_reports_unreachable_targets(self):
        self.tor.refuse = 4  # „Rechner nicht erreichbar“
        with self.assertRaisesRegex(OSError, "Rechner nicht erreichbar"):
            web.fetch("http://weg.test/")

    def test_find_tor_and_direct_mode(self):
        self.assertEqual(web.find_tor(), self.tor.port)
        with mock.patch.object(web, "TOR_PORTS", (self.httpd.server_address[1],)):  # ein Webserver ist kein Tor
            self.assertIsNone(web.find_tor())
        web.use_tor(False)
        self.assertFalse(web.tor_enabled())
        with mock.patch.object(web._opener, "open", side_effect=OSError("direkt")) as direct:
            with self.assertRaisesRegex(OSError, "direkt"):
                web._open(web.urllib.request.Request("http://example.org/"), 5)
        direct.assert_called_once()
        self.assertEqual(self.tor.seen, [])


class Proxy(unittest.TestCase):
    """tor.Proxy: der Proxy, über den der Browser der Seitenleiste geht."""

    def setUp(self):
        import tor
        self.httpd = QuietServer(("127.0.0.1", 0), FakeWeb)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        self.tor = FakeTor(self.httpd.server_address)
        self.addCleanup(self.tor.close)
        patch = mock.patch.object(web, "TOR_PORTS", (self.tor.port,))
        patch.start()
        self.addCleanup(patch.stop)
        web.use_tor(True)
        self.addCleanup(web.use_tor, False)
        self.proxy = tor.Proxy()
        self.addCleanup(self.proxy.close)

    def get(self, url: str, timeout: float = 10) -> bytes:
        """Holt url wie der Browser: über den Proxy, der auch den Namen auflöst."""
        parts = web.urllib.parse.urlsplit(url)
        host = parts.hostname.encode()
        with socket.create_connection(("127.0.0.1", self.proxy.port), timeout=timeout) as s:
            s.sendall(b"\x05\x01\x00")
            self.assertEqual(web.recv_exact(s, 2), b"\x05\x00")
            s.sendall(b"\x05\x01\x00\x03" + bytes([len(host)]) + host + (parts.port or 80).to_bytes(2, "big"))
            answer = web.recv_exact(s, 10)
            if answer[1]:
                raise ConnectionError(answer[1])
            s.sendall(b"GET %s HTTP/1.0\r\n\r\n" % (parts.path or "/").encode())
            data = b""
            while chunk := s.recv(65536):
                data += chunk
            return data

    def test_passes_names_on_to_tor(self):
        with mock.patch.object(web.socket, "getaddrinfo", side_effect=no_dns):
            self.assertIn(b"Hallo aus dem Tor-Test.", self.get("http://beispiel.test/seite"))
        self.assertEqual(self.tor.seen, [(3, "beispiel.test", 80)])

    def test_never_into_the_own_network(self):
        for url in (f"http://127.0.0.1:{self.httpd.server_address[1]}/", "http://localhost/", "http://192.168.178.1/",
                    "http://drucker.local/"):
            with self.subTest(url=url), self.assertRaisesRegex(ConnectionError, "2"):
                self.get(url)
        self.assertEqual(self.tor.seen, [])
        self.assertEqual(self.proxy.missed, {80, self.httpd.server_address[1]})  # davon erfährt das Modell

    def test_only_opened_ports_of_this_computer(self):
        port = self.httpd.server_address[1]
        self.proxy.own.add(port)
        for host in ("127.0.0.1", "localhost", "app.localhost"):
            self.assertIn(b"Hallo aus dem Tor-Test.", self.get(f"http://{host}:{port}/seite"))
        with self.assertRaisesRegex(ConnectionError, "2"):
            self.get(f"http://192.168.178.1:{port}/")  # derselbe Port auf einem anderen Gerät
        with self.assertRaisesRegex(ConnectionError, "2"):
            self.get(f"http://localhost:{port + 1}/")
        with socket.create_server(("127.0.0.1", 0)) as free:
            closed = free.getsockname()[1]
        self.proxy.own.add(closed)
        with self.assertRaisesRegex(ConnectionError, "4"):
            self.get(f"http://localhost:{closed}/")
        self.assertEqual(self.tor.seen, [])  # nichts davon geht an Tor

    def test_follows_tor_to_another_port(self):
        self.get("http://eins.test/")
        other = FakeTor(self.httpd.server_address)
        self.addCleanup(other.close)
        self.addCleanup(web.set_own_tor, None)
        web.set_own_tor(other.port)
        self.get("http://zwei.test/")
        self.assertEqual([host for _kind, host, _port in self.tor.seen + other.seen], ["eins.test", "zwei.test"])

    def test_without_tor(self):
        self.assertIn(b"200 OK", self.get(self.proxy.check))
        self.assertIn(b"200 OK", self.get(self.proxy.check + "tor"))
        with mock.patch.object(web, "find_tor", return_value=None):
            web.use_tor(True)
            self.assertIn(b"200 OK", self.get(self.proxy.check))  # der Browser kommt hier an …
            self.assertIn(b"503 ", self.get(self.proxy.check + "tor"))  # … aber nicht weiter
            with self.assertRaisesRegex(ConnectionError, "4"):
                self.get("http://beispiel.test/")
        self.assertEqual(self.tor.seen, [])

    def test_waits_while_tor_starts(self):
        ports = [None, None, self.tor.port]
        self.addCleanup(web.tor_starting, False)
        web.tor_starting(True)
        with mock.patch.object(web, "find_tor", side_effect=lambda: ports.pop(0)):
            self.assertIn(b"Hallo", self.get("http://beispiel.test/"))
        self.assertEqual(ports, [])


class OwnTor(unittest.TestCase):
    """tor.py: Monhip bringt Tor auf Wunsch selbst mit – Paket finden, einrichten, starten, beenden."""

    LISTING = ('<a href="15.0.9/">15.0.9/</a> <a href="16.0.4/">16.0.4/</a> <a href="17.0a1/">17.0a1/</a> '
               '<a href="16.0.3/">16.0.3/</a>')

    def setUp(self):
        import tor
        self.tor = tor
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.dir, ignore_errors=True))
        for patch in (mock.patch.object(tor, "SERVER_DIR", self.dir / "server"),
                      mock.patch.object(tor, "DATA_DIR", self.dir / "tor")):
            patch.start()
            self.addCleanup(patch.stop)
        self.addCleanup(web.set_own_tor, None)

    def test_package_per_system(self):
        bp = self.tor.bundle_platform
        self.assertEqual(bp("AMD64", windows=True, mac=False), "windows-x86_64")
        self.assertEqual(bp("ARM64", windows=True, mac=False), "windows-x86_64")  # x64-Emulation
        self.assertEqual(bp("x86", windows=True, mac=False), "windows-i686")
        self.assertEqual(bp("x86_64", windows=False, mac=False), "linux-x86_64")
        self.assertEqual(bp("aarch64", windows=False, mac=False), "linux-aarch64")
        self.assertEqual(bp("arm64", windows=False, mac=True), "macos-aarch64")
        self.assertEqual(bp("x86_64", windows=False, mac=True), "macos-x86_64")
        self.assertIsNone(bp("riscv64", windows=False, mac=False))

    def test_plan_takes_the_newest_stable_release_with_its_checksum(self):
        sha = "a" * 64
        name = "tor-expert-bundle-windows-x86_64-16.0.4.tar.gz"
        sums = f"{'b' * 64}  tor-expert-bundle-linux-x86_64-16.0.4.tar.gz\n{sha}  {name}\n"
        pages = {self.tor.DIST_URL: self.LISTING, f"{self.tor.DIST_URL}16.0.4/sha256sums-signed-build.txt": sums}
        with mock.patch.object(self.tor, "bundle_platform", return_value="windows-x86_64"), \
                mock.patch.object(self.tor.downloads, "get_text", side_effect=lambda url: pages[url]), \
                mock.patch.object(self.tor.downloads, "head_size", return_value=23887396):
            p = self.tor.plan()
        self.assertEqual(p["tag"], "16.0.4")  # nicht die Alpha 17.0a1
        self.assertEqual(p["program"], [(name, f"{self.tor.DIST_URL}16.0.4/{name}", 23887396, sha)])
        self.assertEqual(p["target"].name, "tor-b160004-expert")

    def _install(self, exe: str) -> Path:
        """Ein nachgestelltes Paket wie das echte (tor/ mit Programm und Bibliotheken, data/ mit geoip) einrichten."""
        import tarfile
        archive = self.dir / "bundle.tar.gz"
        with tarfile.open(archive, "w:gz") as tar:
            for member, data in ((f"tor/{exe}", b"tor-programm"), ("tor/libevent.so", b"lib"),
                                 ("data/geoip", b"geo"), ("data/geoip6", b"geo6")):
                info = tarfile.TarInfo(member)
                info.size = len(data)
                info.mode = 0o644  # Ausführrechte setzt install()
                tar.addfile(info, __import__("io").BytesIO(data))
        p = {"program": [("bundle.tar.gz", archive.as_uri(), archive.stat().st_size, None)],
             "target": self.dir / "server" / "tor-b160004-expert", "size": archive.stat().st_size}

        def fake_download(url, dest, progress, cancel, done=0, total=0, **kw):
            Path(dest).write_bytes(archive.read_bytes())
            return done + archive.stat().st_size

        with mock.patch.object(self.tor.downloads, "download", side_effect=fake_download):
            return self.tor.install(p, lambda *a: None, threading.Event())

    def test_install_keeps_the_package_layout(self):
        # Unter Linux und macOS heißen Programm und Ordner beide „tor“ (tor/tor) – genau das ging früher schief
        for exe in sorted({self.tor.TOR_EXE, "tor"}):
            with self.subTest(exe=exe), mock.patch.object(self.tor, "TOR_EXE", exe):
                target = self.dir / "server" / "tor-b160004-expert"
                path = self._install(exe)
                self.assertEqual(path, target / "tor" / exe)
                self.assertEqual(path.read_bytes(), b"tor-programm")
                self.assertTrue((target / "tor" / "libevent.so").is_file())  # Bibliotheken neben dem Programm
                self.assertTrue((target / "data" / "geoip").is_file())
                if os.name != "nt":
                    self.assertTrue(os.access(path, os.X_OK))
                with mock.patch.object(self.tor.plattform, "which", return_value=None):
                    self.assertEqual(self.tor.find_exe(), path)
                self.assertEqual(self.tor.describe(), "Tor 16.0.4")
                __import__("shutil").rmtree(self.dir / "server")

    def _own_exe(self) -> Path:
        """Programmdatei eines eingerichteten Tors: server/tor-b160004-expert/tor/tor(.exe)."""
        exe = self.dir / "server" / "tor-b160004-expert" / "tor" / self.tor.TOR_EXE
        exe.parent.mkdir(parents=True)
        exe.write_bytes(b"")
        return exe

    def _fake_tor(self, lines, exit_code=None):
        proc = mock.Mock()
        proc.stdout = iter(lines)
        proc.poll.return_value = exit_code
        proc.returncode = exit_code
        return proc

    def test_start_waits_for_the_tor_network_and_registers_the_port(self):
        exe = self._own_exe()
        data = exe.parent.parent / "data"  # neben tor/, wie im Paket
        data.mkdir()
        (data / "geoip").write_bytes(b"")
        proc = self._fake_tor([b"[notice] Bootstrapped 50% (loading_descriptors)\n",
                               b"[notice] Bootstrapped 100% (done): Done\n"])
        logs = []
        running = self.tor.TorProcess(logs.append)
        with mock.patch.object(self.tor.plattform, "popen", return_value=proc) as popen:
            port = running.start(timeout=5)
        args = popen.call_args.args[0]
        self.assertEqual(args[args.index("--SocksPort") + 1], f"127.0.0.1:{port}")  # nur von diesem Rechner aus
        self.assertEqual(args[args.index("--__OwningControllerProcess") + 1], str(os.getpid()))  # endet mit Monhip
        self.assertEqual(args[args.index("--GeoIPFile") + 1], str(data / "geoip"))
        self.assertEqual(popen.call_args.kwargs["cwd"], str(exe.parent))  # Bibliotheken liegen neben dem Programm
        self.assertEqual(web._tor["own"], port)
        self.assertTrue(any("Bootstrapped 100%" in line for line in logs))
        proc.poll.return_value = None
        running.stop()
        proc.terminate.assert_called_once()
        self.assertIsNone(web._tor["own"])

    def test_start_reports_when_tor_quits(self):
        self._own_exe()
        proc = self._fake_tor([b"[err] Could not bind to 127.0.0.1\n"], exit_code=1)
        with mock.patch.object(self.tor.plattform, "popen", return_value=proc):
            with self.assertRaisesRegex(RuntimeError, "Could not bind"):
                self.tor.TorProcess().start(timeout=5)
        self.assertIsNone(web._tor["own"])

    def test_accesses_wait_while_tor_is_found_or_started(self):
        import einstellungen
        fake = FakeTor(("127.0.0.1", 9))
        self.addCleanup(fake.close)
        self.addCleanup(web.set_own_tor, None)
        self._own_exe()

        def start(_cancel):
            time.sleep(0.4)
            web.set_own_tor(fake.port)
            return fake.port

        def background(work, done):
            threading.Thread(target=lambda: done(work(), None), daemon=True).start()

        app = mock.Mock(_tor_job=None, background=background, ui=lambda fn, *args: fn(*args))
        app._route.return_value, app.tor_proc.start.side_effect = "tor", start
        with mock.patch.object(web, "TOR_PORTS", ()):
            web.use_tor(True)
            self.addCleanup(web.use_tor, False)
            einstellungen.EinstellungenMixin._ensure_tor(app, ask=False)
            einstellungen.EinstellungenMixin._ensure_tor(app, ask=False)  # startet es nicht ein zweites Mal
            self.assertEqual(web.tor_port(), fake.port)
            self.assertTrue(app._tor_job.wait(5))
            app._show_tor.assert_called_once_with(fake.port)
            app.tor_proc.start.assert_called_once()
            web.set_own_tor(None)
            with self.assertRaises(web.TorError):  # jetzt sucht und startet niemand mehr
                web.tor_port()

    def test_own_tor_comes_first(self):
        fake = FakeTor(("127.0.0.1", 9))
        self.addCleanup(fake.close)
        free = socket.create_server(("127.0.0.1", 0))
        unused = free.getsockname()[1]
        free.close()
        with mock.patch.object(web, "TOR_PORTS", (unused,)):
            self.assertIsNone(web.find_tor())
            web.set_own_tor(fake.port)
            self.assertEqual(web.find_tor(), fake.port)


if __name__ == "__main__":
    unittest.main()
