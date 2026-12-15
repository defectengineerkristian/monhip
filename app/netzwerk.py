"""Netzwerk ansehen – nur lesend (Werkzeug netzwerk_ansehen, Werkzeuggruppe „network“). Für jedes Heimnetz und jeden
Router gleich: Monhip nutzt nur offene Standards und das, was das eigene Benutzerkonto ohne Adminrechte sieht – keine
Anmeldung am Router, keine festen Adressen.

- dieser_pc: offene Verbindungen je Programm mit den Namen der Gegenstellen (Reverse-DNS) und die Datenmenge je
  Netzwerkkarte seit dem Start. Windows: Get-NetTCPConnection, Get-Process, Get-NetAdapterStatistics; Linux: ss und
  /proc/net/dev (Programmnamen dort nur für eigene Prozesse); macOS: lsof, netstat -ib, arp -an, route (ebenso).
- heimnetz: Geräte im eigenen Netz (das /24-Netz um die eigene Adresse): ein leeres UDP-Paket an jede Adresse bringt
  den Rechner dazu, per ARP nachzufragen – wer antwortet, steht danach in seiner Nachbartabelle (Windows: Get-NetNeighbor,
  Linux: /proc/net/arp). Namen über Reverse-DNS (die meisten Router kennen die Namen ihrer Geräte) und UPnP (Fernseher,
  Drucker, Lautsprecher, Router melden sich auf eine SSDP-Suche mit Hersteller und Modell). In einem Netz, das Windows
  als „öffentlich“ führt (Café, Hotel), wird nicht angestupst – dann nur die Geräte, die schon in der Tabelle stehen.
- internet: den Router per SSDP finden (Internet Gateway Device) und über den UPnP-Standarddienst
  WANCommonInterfaceConfig fragen: Leitung, Höchstgeschwindigkeit, Datenmenge und – aus zwei Messungen im Abstand von
  zwei Sekunden – die gerade genutzte Geschwindigkeit. Geht nur, wenn UPnP im Router an ist.

Inhalte des Datenverkehrs sieht das Werkzeug nie (dafür bräuchte es Adminrechte, und HTTPS bliebe verschlüsselt). Im
Teamwork gibt es das Werkzeug nicht – sonst könnten andere im Raum über ihre Nachrichten erfragen, womit dein Rechner
spricht."""

from i18n import tr

import ipaddress
import json
import re
import socket
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from pathlib import Path

import plattform

SSDP_ADDR = ("239.255.255.250", 1900)
SSDP_WAIT = 2.0             # so lange sammelt die UPnP-Suche Antworten
PROBE_WAIT = 1.5            # so lange nach dem Anstupsen warten, bis die ARP-Antworten da sind
DNS_WAIT = 2.5              # höchstens so lange auf Namen (Reverse-DNS) warten
RATE_WAIT = 2.0             # Abstand der zwei Messungen für die aktuelle Geschwindigkeit
MAX_DESCRIPTIONS = 24       # so viele UPnP-Gerätebeschreibungen höchstens laden
IGD_SERVICE = "urn:schemas-upnp-org:service:WANCommonInterfaceConfig:1"
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # Heimnetz: nie über einen Proxy
_names: dict[str, tuple[float, str]] = {}  # Reverse-DNS-Zwischenspeicher: IP → (Zeit, Name)

_PS_SCRIPT = r"""
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$ErrorActionPreference = 'SilentlyContinue'
$names = @{}; foreach ($p in Get-Process) { $names[$p.Id] = $p.ProcessName }
$c = @(Get-NetTCPConnection -State Established | ForEach-Object {
  @{p = $names[[int]$_.OwningProcess]; ip = [string]$_.RemoteAddress; port = [int]$_.RemotePort} })
$a = @(Get-NetAdapterStatistics | ForEach-Object { @{name = [string]$_.Name; rx = [int64]$_.ReceivedBytes; tx = [int64]$_.SentBytes} })
$r = Get-NetRoute -DestinationPrefix '0.0.0.0/0' | Sort-Object RouteMetric | Select-Object -First 1
$n = @(Get-NetNeighbor -AddressFamily IPv4 | ForEach-Object { @{ip = [string]$_.IPAddress; mac = [string]$_.LinkLayerAddress; state = [string]$_.State} })
$k = @(Get-NetConnectionProfile | ForEach-Object { [string]$_.NetworkCategory })
@{c = $c; a = $a; gw = [string]$r.NextHop; n = $n; cat = $k} | ConvertTo-Json -Depth 4 -Compress
"""


# ---------------------------------------------------------------- Hilfen

def size_text(n: float) -> str:
    """Bytes lesbar: „12,3 GB“."""
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024 or unit == "TB":
            return (f"{n:.0f} {unit}" if unit in ("B", "KB") else f"{n:.1f} {unit}").replace(".", ",")
        n /= 1024
    return ""


def rate_text(bits_per_second: float) -> str:
    """Bit/s lesbar: „2,3 Mbit/s“."""
    for unit, div in (("Gbit/s", 1e9), ("Mbit/s", 1e6), ("kbit/s", 1e3)):
        if bits_per_second >= div:
            return f"{bits_per_second / div:.1f} {unit}".replace(".", ",")
    return f"{bits_per_second:.0f} bit/s"


def domain(name: str) -> str:
    """„lb-140-82-112-4-iad.github.com“ → „github.com“; „x.y.bbc.co.uk“ → „bbc.co.uk“."""
    parts = name.rstrip(".").lower().split(".")
    if len(parts) >= 3 and len(parts[-1]) == 2 and parts[-2] in ("co", "com", "org", "net", "gov", "ac", "or", "ne"):
        return ".".join(parts[-3:])
    return ".".join(parts[-2:]) if len(parts) >= 2 else name


def is_private(ip: str) -> bool:
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return a.is_private and not a.is_loopback and not a.is_link_local and not a.is_multicast


def random_mac(mac: str) -> bool:
    """Lokal verwaltete MAC-Adresse (zweites Bit des ersten Bytes) – meist eine zufällige „private WLAN-Adresse“ eines
    Handys oder Laptops."""
    m = re.match(r"([0-9a-fA-F]{2})[-:]", mac or "")
    return bool(m) and bool(int(m.group(1), 16) & 0x02)


def resolve_names(ips, wait: float = DNS_WAIT) -> dict[str, str]:
    """Reverse-DNS für viele Adressen gleichzeitig, höchstens wait Sekunden (was dann fehlt, bleibt ohne Namen)."""
    now, out, todo = time.time(), {}, []
    for ip in dict.fromkeys(ips):
        cached = _names.get(ip)
        if cached and now - cached[0] < 600:
            out[ip] = cached[1]
        else:
            todo.append(ip)

    def look(ip):
        try:
            name = socket.gethostbyaddr(ip)[0]
        except (OSError, UnicodeError):
            name = ""
        _names[ip] = (time.time(), name)

    threads = [threading.Thread(target=look, args=(ip,), daemon=True) for ip in todo[:200]]
    for t in threads:
        t.start()
    deadline = time.time() + wait
    for t in threads:
        t.join(max(0.0, deadline - time.time()))
    for ip in todo:
        if ip in _names:
            out[ip] = _names[ip][1]
    return {ip: n for ip, n in out.items() if n}


# ---------------------------------------------------------------- Was dieser Rechner sieht

def _powershell_json() -> dict:
    r = subprocess.run(["powershell", "-NoProfile", "-Command", _PS_SCRIPT], capture_output=True, timeout=60,
                       creationflags=_NO_WINDOW)
    text = r.stdout.decode("utf-8", "replace").strip()
    data = json.loads(text) if text.startswith("{") else {}
    for key in ("c", "a", "n", "cat"):  # PowerShell 5 macht aus einer Liste mit einem Eintrag gern ein Objekt
        if isinstance(data.get(key), dict) or isinstance(data.get(key), str):
            data[key] = [data[key]]
        data.setdefault(key, [])
    return data


def parse_ss(text: str) -> list[dict]:
    """Ausgabe von „ss -tnpH state established“ → [{"p", "ip", "port"}]."""
    out = []
    for line in text.splitlines():
        cols = line.split()
        if len(cols) < 4:
            continue
        peer = cols[3]
        m = re.match(r"^\[?(.+?)\]?:(\d+)$", peer)
        if not m:
            continue
        ip = m.group(1).removeprefix("::ffff:")
        prog = re.search(r'users:\(\("([^"]+)"', line)
        out.append({"p": prog.group(1) if prog else "", "ip": ip, "port": int(m.group(2))})
    return out


def parse_proc_net_dev(text: str) -> list[dict]:
    out = []
    for line in text.splitlines()[2:]:
        if ":" not in line:
            continue
        name, rest = line.split(":", 1)
        nums = rest.split()
        if len(nums) >= 9 and name.strip() != "lo":
            out.append({"name": name.strip(), "rx": int(nums[0]), "tx": int(nums[8])})
    return out


def parse_proc_net_arp(text: str) -> list[dict]:
    out = []
    for line in text.splitlines()[1:]:
        cols = line.split()
        if len(cols) >= 4 and cols[2] == "0x2":  # 0x2 = vollständig (Antwort bekommen)
            out.append({"ip": cols[0], "mac": cols[3], "state": "Reachable"})
    return out


def parse_proc_net_route(text: str) -> str:
    """Standard-Gateway aus /proc/net/route (Adressen als Hex, niederwertiges Byte zuerst)."""
    for line in text.splitlines()[1:]:
        cols = line.split()
        if len(cols) >= 3 and cols[1] == "00000000" and cols[2] != "00000000":
            return socket.inet_ntoa(int(cols[2], 16).to_bytes(4, "little"))
    return ""


def parse_lsof(text: str) -> list[dict]:
    """macOS: „lsof -nP -iTCP -sTCP:ESTABLISHED“ → [{"p", "ip", "port"}] (Programmnamen nur für eigene Prozesse)."""
    out = []
    for line in text.splitlines()[1:]:
        cols = line.split()
        peer = next((c.split("->", 1)[1] for c in cols if "->" in c), "")
        m = re.match(r"^\[?(.+?)\]?:(\d+)$", peer)
        if cols and m:
            out.append({"p": cols[0].replace("\\x20", " "), "ip": m.group(1).removeprefix("::ffff:"),
                        "port": int(m.group(2))})
    return out


def parse_netstat_ib(text: str) -> list[dict]:
    """macOS: „netstat -ibn“ → Datenmenge je Netzwerkkarte (eine Zeile „<Link#…>“ je Karte; die Spalten werden von
    rechts gezählt, weil „Address“ bei manchen Karten fehlt). Karten ohne Verkehr (viele virtuelle) fallen weg."""
    out, seen = [], set()
    for line in text.splitlines()[1:]:
        cols = line.split()
        if len(cols) < 9 or not cols[2].startswith("<Link#") or cols[0] in seen or cols[0].startswith("lo"):
            continue
        try:
            rx, tx = int(cols[-5]), int(cols[-2])
        except ValueError:
            continue
        seen.add(cols[0])
        if rx or tx:
            out.append({"name": cols[0], "rx": rx, "tx": tx})
    return out


def parse_arp_an(text: str) -> list[dict]:
    """macOS (und BSD): „arp -an“ → Nachbarn mit Antwort – ohne „(incomplete)“, Rundruf und Multicast."""
    out = []
    for m in re.finditer(r"\((\d+\.\d+\.\d+\.\d+)\) at ([0-9a-fA-F:]+) on", text):
        ip, mac = m.group(1), ":".join(part.zfill(2) for part in m.group(2).lower().split(":"))
        if mac != "ff:ff:ff:ff:ff:ff" and not 224 <= int(ip.split(".")[0]) <= 239:
            out.append({"ip": ip, "mac": mac, "state": "Reachable"})
    return out


def parse_route_get(text: str) -> str:
    """macOS: Standard-Gateway aus „route -n get default“."""
    m = re.search(r"gateway:\s*(\d+\.\d+\.\d+\.\d+)", text)
    return m.group(1) if m else ""


def _mac_view() -> dict:
    data = {"c": [], "a": [], "gw": "", "n": [], "cat": []}
    for key, args, parse in (("c", ["lsof", "-nP", "-iTCP", "-sTCP:ESTABLISHED"], parse_lsof),
                             ("a", ["netstat", "-ibn"], parse_netstat_ib), ("n", ["arp", "-an"], parse_arp_an),
                             ("gw", ["route", "-n", "get", "default"], parse_route_get)):
        try:
            r = subprocess.run(args, capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL)
            data[key] = parse(r.stdout)
        except (OSError, subprocess.SubprocessError):
            pass
    return data


def local_view() -> dict:
    """Was dieses Benutzerkonto sieht: {"c": Verbindungen, "a": Netzwerkkarten, "gw": Gateway, "n": Nachbarn,
    "cat": Netzwerk-Kategorien (nur Windows)}."""
    if plattform.MAC:
        return _mac_view()
    if plattform.WINDOWS:
        try:
            return _powershell_json()
        except (OSError, ValueError, subprocess.SubprocessError):
            return {"c": [], "a": [], "gw": "", "n": [], "cat": []}
    data = {"c": [], "a": [], "gw": "", "n": [], "cat": []}
    try:
        r = subprocess.run(["ss", "-tnpH", "state", "established"], capture_output=True, text=True, timeout=20)
        data["c"] = parse_ss(r.stdout)
    except (OSError, subprocess.SubprocessError):
        pass
    for key, path, parse in (("a", "/proc/net/dev", parse_proc_net_dev), ("n", "/proc/net/arp", parse_proc_net_arp),
                             ("gw", "/proc/net/route", parse_proc_net_route)):
        try:
            data[key] = parse(Path(path).read_text(encoding="utf-8", errors="replace"))
        except OSError:
            pass
    return data


def own_address(gateway: str) -> str:
    """Eigene Adresse in Richtung Gateway (UDP-connect schickt nichts, wählt nur die Netzwerkkarte)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((gateway or "192.0.2.1", 9))
        return s.getsockname()[0]
    except OSError:
        return ""
    finally:
        s.close()


# ---------------------------------------------------------------- UPnP (SSDP) – Router und Geräte

def parse_ssdp(data: bytes) -> dict:
    """Antwort auf M-SEARCH → Kopfzeilen (klein geschrieben)."""
    out = {}
    for line in data.decode("utf-8", "replace").split("\r\n")[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            out[k.strip().lower()] = v.strip()
    return out


def ssdp_search(st: str = "ssdp:all", wait: float = SSDP_WAIT, iface: str = "") -> dict[str, list[dict]]:
    """UPnP-Geräte im Netz: Absender-IP → [Antworten (location, server, st, usn)]. iface: eigene Adresse, über die
    gesucht wird – sonst nimmt Windows bei mehreren (auch virtuellen) Netzwerkkarten gern die falsche."""
    msg = (f'M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\nMAN: "ssdp:discover"\r\nMX: 1\r\n'
           f"ST: {st}\r\n\r\n").encode()
    found: dict[str, list[dict]] = defaultdict(list)
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    try:
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
        iface = iface or own_address("")
        if iface:
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(iface))
        sock.settimeout(0.2)
        for _ in range(2):  # UDP kann verloren gehen
            try:
                sock.sendto(msg, SSDP_ADDR)
            except OSError:
                return {}
        end = time.time() + wait
        while time.time() < end:
            try:
                data, addr = sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            if is_private(addr[0]):
                found[addr[0]].append(parse_ssdp(data))
    finally:
        sock.close()
    return dict(found)


def _get(url: str, timeout: float = 3) -> str:
    with _direct.open(url, timeout=timeout) as r:
        return r.read(512 * 1024).decode("utf-8", "replace")


def describe_device(ip: str, location: str) -> dict:
    """UPnP-Gerätebeschreibung laden – nur vom Gerät selbst (Adresse in location = Absender, im Heimnetz)."""
    url = urllib.parse.urlsplit(location)
    if url.scheme != "http" or url.hostname != ip:
        return {}
    try:
        xml = _get(location)
    except (OSError, ValueError):
        return {}
    pick = lambda tag: (re.search(rf"<{tag}>([^<]*)</{tag}>", xml) or [None, ""])[1].strip()  # noqa: E731
    info = {"name": pick("friendlyName"), "maker": pick("manufacturer"), "model": pick("modelName")}
    for block in re.findall(r"<service>(.*?)</service>", xml, re.S):
        if IGD_SERVICE in block:
            control = (re.search(r"<controlURL>([^<]+)</controlURL>", block) or [None, ""])[1].strip()
            if control:
                info["wan"] = urllib.parse.urljoin(location, control)
    return info


def devices_upnp(found: dict[str, list[dict]]) -> dict[str, dict]:
    """Je Absender die erste Beschreibung (gleichzeitig, höchstens MAX_DESCRIPTIONS Geräte)."""
    out: dict[str, dict] = {}
    jobs = [(ip, next((a["location"] for a in answers if a.get("location")), "")) for ip, answers in found.items()]
    jobs = [(ip, loc) for ip, loc in jobs if loc][:MAX_DESCRIPTIONS]

    def load(ip, loc):
        info = describe_device(ip, loc)
        if info:
            out[ip] = info

    threads = [threading.Thread(target=load, args=job, daemon=True) for job in jobs]
    for t in threads:
        t.start()
    for t in threads:
        t.join(4)
    return out


def soap(control_url: str, action: str, service: str = IGD_SERVICE) -> dict[str, str]:
    """UPnP-Aufruf ohne Anmeldung → {Feld: Wert} (New…)."""
    body = ('<?xml version="1.0"?><s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
            's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body>'
            f'<u:{action} xmlns:u="{service}"/></s:Body></s:Envelope>')
    req = urllib.request.Request(control_url, data=body.encode(), method="POST",
                                 headers={"Content-Type": 'text/xml; charset="utf-8"',
                                          "SOAPAction": f'"{service}#{action}"'})
    with _direct.open(req, timeout=4) as r:
        xml = r.read(256 * 1024).decode("utf-8", "replace")
    return dict(re.findall(r"<(New[\w-]+)>([^<]*)</", xml))


def counter_delta(first: int, second: int, bits: int = 32) -> int:
    """Differenz eines Zählers, der überlaufen kann (UPnP-Zähler sind 32 Bit, also nach 4 GB wieder bei 0)."""
    return second - first if second >= first else second + (1 << bits) - first


# ---------------------------------------------------------------- Berichte (Text fürs Sprachmodell)

def report_pc(view: dict | None = None) -> str:
    view = view or local_view()
    conns = [c for c in view["c"] if c.get("ip") and not str(c["ip"]).startswith(("127.", "::1", "0.0.0.0"))
             and str(c["ip"]) != "::"]
    names = resolve_names(c["ip"] for c in conns)
    by_prog: dict[str, list[dict]] = defaultdict(list)
    for c in conns:
        by_prog[c.get("p") or "(unbekannt)"].append(c)
    lines = [f"Dieser PC – {len(conns)} offene Verbindungen von {len(by_prog)} Programmen:"]
    for prog, items in sorted(by_prog.items(), key=lambda kv: -len(kv[1]))[:25]:
        targets = Counter()
        for c in items:
            ip = str(c["ip"])
            label = "Heimnetz " + ip if is_private(ip) else domain(names[ip]) if ip in names else ip
            targets[label] += 1
        shown = ", ".join(f"{t} ({n})" if n > 1 else t for t, n in targets.most_common(8))
        more = f" … und {len(targets) - 8} weitere" if len(targets) > 8 else ""
        lines.append(f"- {prog} ({len(items)}): {shown}{more}")
    if not conns:
        lines.append("- keine (oder die Liste ließ sich nicht lesen)")
    adapters = [a for a in view["a"] if (a.get("rx") or 0) + (a.get("tx") or 0) > 0]
    if adapters:
        lines.append("Datenmenge seit dem Start je Netzwerkkarte: " + "; ".join(
            f"{a['name']} ↓ {size_text(a['rx'])} ↑ {size_text(a['tx'])}" for a in adapters))
    lines.append("Nur wer mit wem verbunden ist – keine Inhalte. Namen über Reverse-DNS (zeigt oft den Betreiber, "
                 "z. B. Cloud-Anbieter, statt der aufgerufenen Seite).")
    return "\n".join(lines)


def probe_subnet(own: str, wait: float = PROBE_WAIT) -> int:
    """Jede Adresse des /24-Netzes um own einmal anstupsen (leeres UDP-Paket an Port 9) – der Rechner fragt dafür per
    ARP nach, wer antwortet, steht danach in der Nachbartabelle. → Anzahl angestupster Adressen."""
    net = ipaddress.ip_network(f"{own}/24", strict=False)
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setblocking(False)
    count = 0
    try:
        for host in net.hosts():
            if str(host) == own:
                continue
            try:
                sock.sendto(b"", (str(host), 9))
                count += 1
            except OSError:
                pass
    finally:
        sock.close()
    time.sleep(wait)
    return count


def report_lan(probe: bool = True, ask=None) -> str:
    """ask(titel, text) -> bool: in einem Netz, das Windows als „öffentlich“ führt, vor dem Anstupsen fragen (ohne
    ask: dort nicht anstupsen)."""
    view = local_view()
    gateway = str(view.get("gw") or "")
    own = own_address(gateway)
    if not own or not is_private(own):
        return "Kein Heimnetz gefunden (keine private Adresse – z. B. nur Mobilfunk oder VPN)."
    public = any(c.lower() == "public" for c in view.get("cat") or [])
    upnp: dict[str, list[dict]] = {}
    search = threading.Thread(target=lambda: upnp.update(ssdp_search(iface=own)), daemon=True)
    search.start()
    probed = 0
    if probe and public and ask:
        probe = ask(tr('Geräte im Netzwerk suchen?'), tr(
            'Windows führt dieses Netzwerk als „öffentlich“. Um alle Geräte zu finden, würde Monhip jede Adresse von '
            '{0} kurz anstupsen (ein leeres Datenpaket). Das ist nur in deinem eigenen Netz sinnvoll – in einem Café '
            'oder Hotel besser ablehnen.\n\nJetzt anstupsen?', ipaddress.ip_network(f"{own}/24", strict=False)))
        public = not probe
    if probe and not public:
        probed = probe_subnet(own)
        view = local_view()  # Nachbartabelle nach dem Anstupsen
    search.join(SSDP_WAIT + 1)
    net = ipaddress.ip_network(f"{own}/24", strict=False)
    devices: dict[str, dict] = {}
    for n in view.get("n") or []:
        ip, mac = str(n.get("ip", "")), str(n.get("mac", ""))
        state = str(n.get("state", ""))
        if (ip in devices or not is_private(ip) or ipaddress.ip_address(ip) not in net or ip == str(net.broadcast_address)
                or state in ("Unreachable", "Incomplete") or not mac or set(mac) <= set("0-:") or mac.upper().startswith("FF")):
            continue
        devices[ip] = {"mac": mac}
    devices.setdefault(own, {"mac": ""})
    for ip in upnp:
        if ipaddress.ip_address(ip) in net:
            devices.setdefault(ip, {"mac": ""})
    names = resolve_names(devices)
    info = devices_upnp(upnp)
    lines = [f"Heimnetz {net} – {len(devices)} Geräte gefunden" + (f" (Router/Gateway: {gateway})" if gateway else "")
             + ":"]
    for ip in sorted(devices, key=lambda a: ipaddress.ip_address(a)):
        d, notes = devices[ip], []
        if ip == own:
            notes.append("dieser PC")
        if ip == gateway:
            notes.append("Router")
        u = info.get(ip)
        if u and (u.get("name") or u.get("model")):
            parts = []
            for x in (u.get("name"), u.get("maker"), u.get("model")):  # ohne Doppelungen („Box · Box“)
                if x and not any(x.lower() in p.lower() for p in parts):
                    parts.append(x)
            notes.append("UPnP: " + " · ".join(parts))
        if random_mac(d["mac"]):
            notes.append("zufällige MAC (private WLAN-Adresse, meist Handy/Laptop)")
        name = names.get(ip, "")
        lines.append(f"- {ip}" + (f"  {name}" if name else "") + (" – " + "; ".join(notes) if notes else ""))
    if public:
        lines.append("Windows führt dieses Netz als „öffentlich“ und Anstupsen war nicht erlaubt – deshalb nur "
                     "Geräte, mit denen dieser PC schon gesprochen hat.")
    elif probed:
        lines.append(f"Gefunden durch kurzes Anstupsen aller {probed} Adressen dieses Netzes; Geräte im Ruhezustand "
                     "fehlen evtl. Ein Gerät kann im Heimnetz mehrere Adressen haben.")
    return "\n".join(lines)


def report_internet(wait: float = RATE_WAIT) -> str:
    found = ssdp_search("urn:schemas-upnp-org:device:InternetGatewayDevice:1", iface=own_address(""))
    info = devices_upnp(found)
    router = next(((ip, i) for ip, i in info.items() if i.get("wan")), None)
    if not router:
        return ("Kein Router mit UPnP gefunden. Dafür muss im Router UPnP bzw. „Statusinformationen über UPnP“ "
                "eingeschaltet sein (Heimnetz-/Netzwerkeinstellungen des Routers).")
    ip, r = router
    url = r["wan"]
    lines = [f"Internet über den Router {ip}" + (f" ({' '.join(x for x in (r.get('maker'), r.get('model')) if x)})"
                                                 if r.get("model") or r.get("maker") else "") + ":"]
    try:
        link = soap(url, "GetCommonLinkProperties")
        status, kind = link.get("NewPhysicalLinkStatus", "?"), link.get("NewWANAccessType", "")
        down, up = int(link.get("NewLayer1DownstreamMaxBitRate") or 0), int(link.get("NewLayer1UpstreamMaxBitRate") or 0)
        lines.append(f"- Leitung: {status}" + (f", {kind}" if kind else "")
                     + (f"; höchstens ↓ {rate_text(down)} ↑ {rate_text(up)}" if down or up else ""))
    except (OSError, ValueError):
        lines.append("- Leitung: nicht abrufbar")
    try:
        t0 = time.time()
        first = (int(soap(url, "GetTotalBytesReceived").get("NewTotalBytesReceived") or 0),
                 int(soap(url, "GetTotalBytesSent").get("NewTotalBytesSent") or 0))
        time.sleep(wait)
        second = (int(soap(url, "GetTotalBytesReceived").get("NewTotalBytesReceived") or 0),
                  int(soap(url, "GetTotalBytesSent").get("NewTotalBytesSent") or 0))
        dt = max(0.5, time.time() - t0)
        rx, tx = counter_delta(first[0], second[0]) * 8 / dt, counter_delta(first[1], second[1]) * 8 / dt
        lines.append(f"- Gerade genutzt (gemessen über {dt:.0f} s): ↓ {rate_text(rx)} ↑ {rate_text(tx)}")
        totals = second
        try:  # manche Router (z. B. AVM) kennen 64-Bit-Zähler, die nicht nach 4 GB überlaufen
            extra = soap(url, "GetAddonInfos")
            totals = (int(extra.get("NewX_AVM_DE_TotalBytesReceived64") or totals[0]),
                      int(extra.get("NewX_AVM_DE_TotalBytesSent64") or totals[1]))
        except (OSError, ValueError):
            pass
        lines.append(f"- Seit dem Verbindungsaufbau: ↓ {size_text(totals[0])} ↑ {size_text(totals[1])}"
                     + ("" if totals != second else " (Zähler laufen nach 4 GB wieder bei 0 los)"))
    except (OSError, ValueError):
        lines.append("- Datenmenge: nicht abrufbar")
    return "\n".join(lines)


def report(area: str, ask=None) -> str:
    area = (area or "dieser_pc").strip().lower().replace(" ", "_").replace("-", "_")
    if area in ("heimnetz", "lan", "geraete", "geräte"):
        return report_lan(ask=ask)
    if area in ("internet", "router", "wan"):
        return report_internet()
    return report_pc()
