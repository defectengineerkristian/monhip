"""Tests für „Netzwerk ansehen“ (app/netzwerk.py, Werkzeug netzwerk_ansehen): Auswerten der Verbindungen, der
Nachbartabelle und der UPnP-Antworten, Zählerüberlauf, Berichte – ohne Netz, mit vorgetäuschten Daten. Allgemein für
jedes Heimnetz: keine festen Adressen, keine Anmeldung. python -m unittest discover -s progress/tests -p test_netzwerk.py"""

import socket
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "app"))

import agent
import netzwerk

SS = """0      0      192.168.1.10:43210   140.82.112.4:443   users:(("firefox",pid=1234,fd=88))
0      0      [::ffff:192.168.1.10]:50000   [::ffff:151.101.1.69]:443   users:(("python3",pid=99,fd=3))
0      0      192.168.1.10:22   192.168.1.20:51515
"""
PROC_DEV = """Inter-|   Receive                                                |  Transmit
 face |bytes    packets errs drop fifo frame compressed multicast|bytes    packets errs drop fifo colls carrier compressed
    lo: 1000 10 0 0 0 0 0 0 1000 10 0 0 0 0 0 0
  eth0: 5000000 4000 0 0 0 0 0 0 700000 3000 0 0 0 0 0 0
"""
PROC_ARP = """IP address       HW type     Flags       HW address            Mask     Device
192.168.1.1      0x1         0x2         aa:bb:cc:dd:ee:01     *        eth0
192.168.1.55     0x1         0x0         00:00:00:00:00:00     *        eth0
192.168.1.60     0x1         0x2         da:11:22:33:44:55     *        eth0
"""
PROC_ROUTE = """Iface	Destination	Gateway 	Flags	RefCnt	Use	Metric	Mask		MTU	Window	IRTT
eth0	00000000	0101A8C0	0003	0	0	100	00000000	0	0	0
eth0	0001A8C0	00000000	0001	0	0	100	00FFFFFF	0	0	0
"""


class Helpers(unittest.TestCase):
    def test_sizes_rates_domains(self):
        self.assertEqual(netzwerk.size_text(512), "512 B")
        self.assertEqual(netzwerk.size_text(5 * 1024 ** 3), "5,0 GB")
        self.assertEqual(netzwerk.rate_text(2_300_000), "2,3 Mbit/s")
        self.assertEqual(netzwerk.rate_text(800), "800 bit/s")
        self.assertEqual(netzwerk.domain("lb-140-82-112-4-iad.github.com"), "github.com")
        self.assertEqual(netzwerk.domain("news.bbc.co.uk"), "bbc.co.uk")
        self.assertEqual(netzwerk.domain("localhost"), "localhost")

    def test_addresses(self):
        self.assertTrue(netzwerk.is_private("192.168.0.20"))
        self.assertTrue(netzwerk.is_private("10.0.0.5"))
        self.assertFalse(netzwerk.is_private("8.8.8.8"))
        self.assertFalse(netzwerk.is_private("127.0.0.1"))
        self.assertFalse(netzwerk.is_private("239.255.255.250"))
        self.assertTrue(netzwerk.random_mac("da:11:22:33:44:55"))
        self.assertTrue(netzwerk.random_mac("DA-11-22-33-44-55"))
        self.assertFalse(netzwerk.random_mac("aa:bb:cc:dd:ee:01".replace("aa", "a8")))

    def test_counter_overflow(self):
        self.assertEqual(netzwerk.counter_delta(100, 300), 200)
        self.assertEqual(netzwerk.counter_delta(2 ** 32 - 100, 50), 150)


class LinuxParsing(unittest.TestCase):
    def test_ss(self):
        self.assertEqual(netzwerk.parse_ss(SS), [
            {"p": "firefox", "ip": "140.82.112.4", "port": 443},
            {"p": "python3", "ip": "151.101.1.69", "port": 443},
            {"p": "", "ip": "192.168.1.20", "port": 51515}])

    def test_proc_files(self):
        self.assertEqual(netzwerk.parse_proc_net_dev(PROC_DEV), [{"name": "eth0", "rx": 5000000, "tx": 700000}])
        self.assertEqual([n["ip"] for n in netzwerk.parse_proc_net_arp(PROC_ARP)], ["192.168.1.1", "192.168.1.60"])
        self.assertEqual(netzwerk.parse_proc_net_route(PROC_ROUTE), "192.168.1.1")


class Reports(unittest.TestCase):
    def test_pc_report_groups_by_program(self):
        view = {"c": [{"p": "chrome", "ip": "140.82.112.4", "port": 443}, {"p": "chrome", "ip": "140.82.112.5", "port": 443},
                      {"p": "chrome", "ip": "192.168.1.20", "port": 8080}, {"p": "", "ip": "1.2.3.4", "port": 443},
                      {"p": "x", "ip": "127.0.0.1", "port": 1}],
                "a": [{"name": "Ethernet", "rx": 3 * 1024 ** 3, "tx": 0}, {"name": "WLAN", "rx": 0, "tx": 0}]}
        names = {"140.82.112.4": "lb-1.github.com", "140.82.112.5": "lb-2.github.com"}
        with mock.patch.object(netzwerk, "resolve_names", return_value=names):
            text = netzwerk.report_pc(view)
        self.assertIn("4 offene Verbindungen von 2 Programmen", text)
        self.assertIn("- chrome (3): github.com (2), Heimnetz 192.168.1.20", text)
        self.assertIn("- (unbekannt) (1): 1.2.3.4", text)
        self.assertIn("Ethernet ↓ 3,0 GB", text)
        self.assertNotIn("WLAN", text)
        self.assertNotIn("127.0.0.1", text)

    def test_lan_report_asks_on_public_networks(self):
        view = {"c": [], "a": [], "gw": "192.168.1.1", "cat": ["Public"],
                "n": [{"ip": "192.168.1.1", "mac": "aa-bb-cc-dd-ee-01", "state": "Reachable"},
                      {"ip": "192.168.1.60", "mac": "da-11-22-33-44-55", "state": "Stale"},
                      {"ip": "192.168.1.70", "mac": "00-00-00-00-00-00", "state": "Unreachable"},
                      {"ip": "192.168.1.255", "mac": "FF-FF-FF-FF-FF-FF", "state": "Permanent"},
                      {"ip": "10.9.9.9", "mac": "aa-bb-cc-dd-ee-02", "state": "Reachable"}]}
        asked, probed = [], []
        with mock.patch.object(netzwerk, "local_view", return_value=view), \
                mock.patch.object(netzwerk, "own_address", return_value="192.168.1.10"), \
                mock.patch.object(netzwerk, "ssdp_search", return_value={}), \
                mock.patch.object(netzwerk, "probe_subnet", side_effect=lambda own: probed.append(own) or 253), \
                mock.patch.object(netzwerk, "resolve_names", return_value={"192.168.1.1": "router.local"}):
            declined = netzwerk.report_lan(ask=lambda t, x: (asked.append(t), False)[1])
            self.assertEqual(probed, [])
            allowed = netzwerk.report_lan(ask=lambda t, x: True)
            self.assertEqual(probed, ["192.168.1.10"])
        self.assertEqual(len(asked), 1)
        self.assertIn("3 Geräte gefunden (Router/Gateway: 192.168.1.1)", declined)
        self.assertIn("- 192.168.1.1  router.local – Router", declined)
        self.assertIn("- 192.168.1.10 – dieser PC", declined)
        self.assertIn("192.168.1.60 – zufällige MAC", declined)
        for gone in ("192.168.1.70", "192.168.1.255", "10.9.9.9"):
            self.assertNotIn(gone, declined)
        self.assertIn("Anstupsen war nicht erlaubt", declined)
        self.assertIn("Anstupsen aller 253 Adressen", allowed)

    def test_no_home_network(self):
        with mock.patch.object(netzwerk, "local_view", return_value={"c": [], "a": [], "gw": "", "n": [], "cat": []}), \
                mock.patch.object(netzwerk, "own_address", return_value="100.70.1.2"):
            self.assertIn("Kein Heimnetz", netzwerk.report_lan())

    def test_area_names(self):
        with mock.patch.object(netzwerk, "report_pc", return_value="pc"), \
                mock.patch.object(netzwerk, "report_lan", return_value="lan"), \
                mock.patch.object(netzwerk, "report_internet", return_value="net"):
            self.assertEqual([netzwerk.report(a) for a in ("", "dieser_pc", "heimnetz", "Geräte", "internet", "Router")],
                             ["pc", "pc", "lan", "lan", "net", "net"])


class FakeRouter(BaseHTTPRequestHandler):
    """Ein UPnP-Router zum Testen: Gerätebeschreibung und WANCommonInterfaceConfig (ohne Anmeldung)."""
    totals = {"rx": 2 ** 32 - 1000, "tx": 5000}

    def log_message(self, *args):
        pass

    def do_GET(self):
        xml = ("<root><device><friendlyName>Testrouter</friendlyName><manufacturer>Beispiel AG</manufacturer>"
               "<modelName>Router 1</modelName><serviceList><service>"
               f"<serviceType>{netzwerk.IGD_SERVICE}</serviceType><controlURL>/ctl/wan</controlURL>"
               "</service></serviceList></device></root>").encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(xml)))
        self.end_headers()
        self.wfile.write(xml)

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        action = self.headers.get("SOAPAction", "").strip('"').split("#")[-1]
        t = FakeRouter.totals
        fields = {"GetCommonLinkProperties": {"NewPhysicalLinkStatus": "Up", "NewWANAccessType": "DSL",
                                              "NewLayer1DownstreamMaxBitRate": "100000000",
                                              "NewLayer1UpstreamMaxBitRate": "40000000"},
                  "GetTotalBytesReceived": {"NewTotalBytesReceived": str(t["rx"])},
                  "GetTotalBytesSent": {"NewTotalBytesSent": str(t["tx"])}}.get(action)
        if fields is None:
            self.send_response(500)
            self.end_headers()
            return
        if action == "GetTotalBytesSent":  # nach jeder Abfrage weiterzählen – auch über den 32-Bit-Überlauf
            t["rx"] = (t["rx"] + 250_000) % 2 ** 32
            t["tx"] += 25_000
        body = ("<s:Envelope><s:Body><u:R>" + "".join(f"<{k}>{v}</{k}>" for k, v in fields.items())
                + "</u:R></s:Body></s:Envelope>").encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class Upnp(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeRouter)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.port = self.server.server_address[1]

    def test_ssdp_answer(self):
        head = netzwerk.parse_ssdp(b"HTTP/1.1 200 OK\r\nCACHE-CONTROL: max-age=1800\r\nLOCATION: http://192.168.1.1:49000/igd.xml"
                                   b"\r\nST: upnp:rootdevice\r\n\r\n")
        self.assertEqual(head["location"], "http://192.168.1.1:49000/igd.xml")
        self.assertEqual(head["st"], "upnp:rootdevice")

    def test_description_only_from_the_device_itself(self):
        url = f"http://127.0.0.1:{self.port}/igd.xml"
        info = netzwerk.describe_device("127.0.0.1", url)
        self.assertEqual((info["name"], info["maker"], info["model"]), ("Testrouter", "Beispiel AG", "Router 1"))
        self.assertEqual(info["wan"], f"http://127.0.0.1:{self.port}/ctl/wan")
        self.assertEqual(netzwerk.describe_device("192.168.1.99", url), {})  # Adresse zeigt woandershin

    def test_internet_report(self):
        found = {"127.0.0.1": [{"location": f"http://127.0.0.1:{self.port}/igd.xml"}]}
        with mock.patch.object(netzwerk, "ssdp_search", return_value=found), \
                mock.patch.object(netzwerk, "is_private", return_value=True):
            text = netzwerk.report_internet(wait=0.5)
        self.assertIn("Router 127.0.0.1 (Beispiel AG Router 1)", text)
        self.assertIn("Leitung: Up, DSL; höchstens ↓ 100,0 Mbit/s ↑ 40,0 Mbit/s", text)
        self.assertIn("Gerade genutzt", text)
        self.assertNotIn("nicht abrufbar", text)

    def test_no_router(self):
        with mock.patch.object(netzwerk, "ssdp_search", return_value={}):
            self.assertIn("Kein Router mit UPnP gefunden", netzwerk.report_internet())


class Tool(unittest.TestCase):
    def test_only_where_enabled_and_never_in_teamwork(self):
        a = agent.Agent(lambda t, x: "yes", network=True)
        self.assertIn("netzwerk_ansehen", a._allowed)
        self.assertIn("netzwerk_ansehen", a.system_prompt())
        self.assertNotIn("netzwerk_ansehen", agent.Agent(lambda t, x: "yes", network=True,
                                                         groups={"network": False})._allowed)
        self.assertNotIn("netzwerk_ansehen", agent.Agent(lambda t, x: "yes", commands=True)._allowed)

    def test_tool_passes_the_question_for_public_networks(self):
        a = agent.Agent(lambda t, x: "no", network=True)
        seen = {}
        with mock.patch.object(netzwerk, "report", side_effect=lambda area, ask=None: seen.update(area=area, ask=ask) or "ok"):
            self.assertEqual(a.execute("netzwerk_ansehen", '{"bereich": "heimnetz"}'), "ok")
        self.assertEqual(seen["area"], "heimnetz")
        self.assertFalse(seen["ask"]("Titel", "Text"))  # die Rückfrage geht über die normale Bestätigung


if __name__ == "__main__":
    unittest.main()
