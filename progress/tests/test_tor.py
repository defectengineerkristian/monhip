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

    def log_message(self, *args):
        pass

    def _send(self, body: bytes, ctype="text/html; charset=utf-8"):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._send(b"datei-inhalt", "application/octet-stream") if self.path.endswith(".bin") else self._send(PAGE)

    def do_HEAD(self):
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", "12")
        self.end_headers()

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self._send(self.ddg)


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
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeWeb)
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


if __name__ == "__main__":
    unittest.main()
