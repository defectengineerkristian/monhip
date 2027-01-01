"""Internetzugriff: Websuche (DuckDuckGo) und Seitenabruf als Text – direkt oder über Tor. Über Tor (use_tor) geht
jede Anfrage der KI per SOCKS5 an ein laufendes Tor auf diesem Rechner; Namen löst nur Tor auf, Proxys aus der
Umgebung bleiben außen vor, und ohne Tor gibt es keine Verbindung – nie heimlich direkt."""

import http.client
import ipaddress
import os
import re
import socket
import string
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import zlib
from html.parser import HTMLParser
from pathlib import Path

from i18n import tr

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/130.0 Safari/537.36")


PAGE_MAX = 5 * 1024 * 1024       # so viel wird von einer Seite gelesen (gepackt)
UNPACKED_MAX = 10 * 1024 * 1024  # … und höchstens so viel entpackt (gegen „Gzip-Bomben“)
_NAT64 = ipaddress.ip_network("64:ff9b::/96")


def _blocked(address: str) -> bool:
    """Adresse nicht öffentlich? Eigenes Netz, Loopback, Link-Local, reserviert, 100.64.0.0/10 und in IPv6 verpacktes
    IPv4."""
    ip = ipaddress.ip_address(address)
    if ip.version == 6:
        if ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        elif ip in _NAT64:
            ip = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    return not ip.is_global or ip.is_multicast


def _guarded_connect(address, *args, **kwargs):
    """socket.create_connection nur zu öffentlichen Adressen – geprüft wird die tatsächlich verbundene Adresse, bevor
    etwas gesendet wird (gegen DNS-Rebinding)."""
    sock = socket.create_connection(address, *args, **kwargs)
    try:
        if _blocked(sock.getpeername()[0]):
            raise PermissionError(f"Zugriff auf lokale/private Adresse blockiert: {address[0]}")
    except BaseException:
        sock.close()
        raise
    return sock


def _guarded(connection_class, req):
    """Verbindungsklasse für urllib, die nur zu öffentlichen Adressen verbindet (außer über einen Proxy der
    Umgebung)."""
    def make(*args, **kwargs):
        conn = connection_class(*args, **kwargs)
        if not req.has_proxy() and not getattr(req, "_tunnel_host", None):
            conn._create_connection = _guarded_connect
        return conn
    return make


class _PublicHTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(_guarded(http.client.HTTPConnection, req), req)


class _PublicHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_guarded(http.client.HTTPSConnection, req), req, context=self._context)


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _check_public(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_opener = urllib.request.build_opener(_SafeRedirect, _PublicHTTPHandler, _PublicHTTPSHandler)


# ---------------------------------------------------------------- Über Tor

TOR_PORTS = (9150, 9050)  # Tor Browser (solange er offen ist), Tor als Dienst
TOR_TIMEOUT = 60  # Tor baut Verbindungen über drei Rechner auf – länger warten
TOR_CHECK_SECS = 30       # so lange gilt ein gefundener Tor-Port, bevor wieder gesucht wird
TOR_MISSING = (f"Tor ist nicht erreichbar. In den Einstellungen unter „{tr('Werkzeuge')}“ sucht und startet es der "
               f"Knopf „{tr('Erneut prüfen')}“; ohne Tor geht in dieser Einstellung nichts ins Internet.")
_SOCKS_ERRORS = {1: "Fehler in Tor", 2: "nicht erlaubt", 3: "Netz nicht erreichbar", 4: "Rechner nicht erreichbar",
                 5: "Verbindung abgelehnt", 6: "Zeit abgelaufen", 7: "Befehl unbekannt", 8: "Adressart unbekannt"}
# own: Port von Monhips eigenem Tor (tor.py); starting: So oft wird Tor gerade gesucht oder gestartet
_tor = {"on": False, "port": None, "checked": 0.0, "own": None, "starting": 0}
_tor_lock = threading.Lock()


def set_own_tor(port: int | None):
    """Port von Monhips eigenem Tor (tor.TorProcess) bzw. None – kommt vor den festen Ports."""
    with _tor_lock:
        _tor.update(own=port, port=None, checked=0.0)


def tor_starting(on: bool):
    """Tor wird gerade gesucht oder gestartet: So lange warten Zugriffe darauf, statt zu scheitern. Zu jedem True gehört
    ein False."""
    with _tor_lock:
        _tor["starting"] += 1 if on else -1


class TorError(OSError):
    """Über Tor ging es nicht (Tor fehlt oder erreicht das Ziel nicht)."""


def use_tor(on: bool):
    """Einstellung „Suchen über“: True = alles über Tor. Zwischengespeicherte Seiten werden vergessen."""
    with _tor_lock:
        _tor.update(on=bool(on), port=None, checked=0.0)
    with _pages_lock:
        _pages.clear()


def tor_enabled() -> bool:
    return _tor["on"]


def recv_exact(sock: socket.socket, n: int) -> bytes:
    data = b""
    while len(data) < n:
        chunk = sock.recv(n - len(data))
        if not chunk:
            raise TorError("Tor hat die Verbindung beendet.")
        data += chunk
    return data


def find_tor(timeout: float = 2.0) -> int | None:
    """Port eines laufenden Tor (SOCKS5 ohne Anmeldung) – zuerst Monhips eigenes, dann Tor Browser und Tor-Dienst;
    None, wenn keiner läuft."""
    own = _tor["own"]
    for port in ([own] if own else []) + [p for p in TOR_PORTS if p != own]:
        try:
            # Hier steht eine Verbindung sofort; bei einem Port, auf dem nichts läuft, wartet Windows sonst 2 s
            with socket.create_connection(("127.0.0.1", port), timeout=0.5) as s:
                s.settimeout(timeout)
                s.sendall(b"\x05\x01\x00")
                if recv_exact(s, 2) == b"\x05\x00":
                    return port
        except OSError:
            continue
    return None


def tor_port() -> int:
    """Port des laufenden Tor, TorError ohne eines."""
    with _tor_lock:
        if _tor["port"] and time.time() - _tor["checked"] < TOR_CHECK_SECS:
            return _tor["port"]
    while True:
        starting = _tor["starting"]
        if port := find_tor():
            break
        if not starting:
            raise TorError(TOR_MISSING)
        time.sleep(0.25)
    with _tor_lock:
        _tor.update(port=port, checked=time.time())
    return port


def tor_connect(address, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, source_address=None):
    """Statt socket.create_connection: über Tor (SOCKS5 CONNECT) zu address = (Name, Port); den Namen löst Tor auf
    (Adressart 3), nicht dieser Rechner."""
    host, port = address
    sock = socket.create_connection(("127.0.0.1", tor_port()), timeout=timeout)
    try:
        sock.sendall(b"\x05\x01\x00")  # Version 5, eine Anmeldeart: keine
        if recv_exact(sock, 2) != b"\x05\x00":
            raise TorError("Tor nimmt die Verbindung nicht an.")
        name = host.encode("idna")
        if not 0 < len(name) < 256:
            raise TorError(f"Ungültiger Rechnername: {host}")
        sock.sendall(b"\x05\x01\x00\x03" + bytes([len(name)]) + name + int(port).to_bytes(2, "big"))
        head = recv_exact(sock, 4)  # Version, Antwort, reserviert, Adressart der gebundenen Adresse
        if head[0] != 5:
            raise TorError("Tor antwortet nicht wie erwartet.")
        if head[1] != 0:
            raise TorError(f"Über Tor ist {host} nicht erreichbar ({_SOCKS_ERRORS.get(head[1], head[1])}).")
        size = {1: 4, 4: 16}.get(head[3])
        if size is None:
            size = recv_exact(sock, 1)[0]
        recv_exact(sock, size + 2)  # gebundene Adresse und Port – werden nicht gebraucht
        return sock
    except BaseException:
        sock.close()
        raise


def _via_tor(connection_class):
    def make(*args, **kwargs):
        conn = connection_class(*args, **kwargs)
        conn._create_connection = tor_connect
        return conn
    return make


class _TorHTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(_via_tor(http.client.HTTPConnection), req)


class _TorHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_via_tor(http.client.HTTPSConnection), req, context=self._context)


# ProxyHandler({}): ein Proxy der Umgebung bekäme sonst alles an Tor vorbei
_tor_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _SafeRedirect, _TorHTTPHandler,
                                          _TorHTTPSHandler)


def _open(req: urllib.request.Request, timeout: float):
    """Anfrage öffnen – über Tor, wenn eingestellt, sonst direkt."""
    if _tor["on"]:
        try:
            return _tor_opener.open(req, timeout=max(timeout, TOR_TIMEOUT))
        except urllib.error.URLError as e:  # urllib verpackt den Fehler – Tors Meldung pur zeigen
            if isinstance(e.reason, TorError):
                raise e.reason from None
            raise
    return _opener.open(req, timeout=timeout)


def _gunzip(raw: bytes, limit: int = UNPACKED_MAX) -> bytes:
    """gzip entpacken, höchstens limit Bytes – auch abgeschnittene Daten (PAGE_MAX) gehen."""
    try:
        return zlib.decompressobj(16 + zlib.MAX_WBITS).decompress(raw, limit)
    except zlib.error as e:
        raise ValueError(f"Die Seite ist fehlerhaft gepackt ({e}).") from None


def ascii_url(url: str) -> str:
    """Adresse so, wie sie über die Leitung geht: Umlaute, Leerzeichen und andere Zeichen umgeschrieben wie in jedem
    Browser (…/wiki/Köln → …/wiki/K%C3%B6ln, münchen.de → xn--mnchen-3ya.de). Schon Umgeschriebenes bleibt."""
    parts = urllib.parse.urlsplit(re.sub(r"[\t\r\n]", "", url.strip()))

    def name(label: str) -> str:
        if "ß" in label.lower():  # Python machte noch „ss“ daraus, das ist oft eine andere Website
            return "xn--" + unicodedata.normalize("NFC", label.lower()).encode("punycode").decode("ascii")
        return label.encode("idna").decode("ascii")

    def quote(text: str) -> str:
        return urllib.parse.quote(re.sub(r"%(?![0-9A-Fa-f]{2})", "%25", text), safe=string.punctuation)

    user, at, host = parts.netloc.rpartition("@")
    if not host.isascii():
        host, colon, port = host.partition(":")
        host = ".".join(name(label) if label else "" for label in re.split(r"[.\u3002\uff0e\uff61]", host)) + colon + port
    return urllib.parse.urlunsplit((parts.scheme, quote(user) + at + host, quote(parts.path), quote(parts.query),
                                    quote(parts.fragment)))


def _get(url: str, data: bytes | None = None, headers: dict | None = None, timeout=20):
    h = {"User-Agent": UA, "Accept-Language": "de-DE,de;q=0.9,en;q=0.8", "Accept-Encoding": "gzip"}
    h.update(headers or {})
    with _open(urllib.request.Request(ascii_url(url), data=data, headers=h), timeout) as r:
        raw = r.read(PAGE_MAX)
        if r.headers.get("Content-Encoding") == "gzip":
            raw = _gunzip(raw)
        charset = r.headers.get_content_charset() or "utf-8"
        return raw.decode(charset, "replace"), r.headers.get_content_type(), r.geturl()


# ---------------------------------------------------------------- Suche

class _DDGParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.results, self._field = [], None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        cls = a.get("class", "")
        if tag == "a" and "result__a" in cls:
            self.results.append({"title": "", "url": _unwrap(a.get("href", "")), "snippet": ""})
            self._field = "title"
        elif "result__snippet" in cls and self.results:
            self._field = "snippet"

    def handle_endtag(self, tag):
        if tag in ("a", "div", "td"):
            self._field = None

    def handle_data(self, data):
        if self._field and self.results:
            self.results[-1][self._field] += data


def _unwrap(href: str) -> str:
    if "uddg=" in href:
        return urllib.parse.parse_qs(urllib.parse.urlparse(href).query)["uddg"][0]  # parse_qs entschlüsselt schon
    return "https:" + href if href.startswith("//") else href


def search_duckduckgo(query: str, n: int = 8) -> list[dict]:
    html, _, _ = _get("https://html.duckduckgo.com/html/",
                      data=urllib.parse.urlencode({"q": query, "kl": "de-de"}).encode())
    p = _DDGParser()
    p.feed(html)
    out = [r for r in p.results if r["url"].startswith("http") and "duckduckgo.com/y.js" not in r["url"]]
    if not out and ("anomaly" in html.lower() or "captcha" in html.lower()):
        if _tor["on"]:  # über Tor sperrt DuckDuckGo automatische Suchen meist – ehrlich sagen, nicht umgehen
            raise RuntimeError("DuckDuckGo lässt automatische Suchen über Tor gerade nicht zu. Seiten mit bekannter "
                               "Adresse gehen trotzdem. Zum Suchen nimm browser_oeffnen, wenn du den Browser hast; "
                               "sonst kann der Nutzer in den Einstellungen „Suchen über“ auf „DuckDuckGo (direkt)“ "
                               "stellen.")
        raise RuntimeError("DuckDuckGo blockiert gerade automatische Anfragen. Später erneut versuchen "
                           "oder über den Browser in der Seitenleiste suchen.")
    return out[:n]


def search(query: str, n: int = 8) -> str:
    results = search_duckduckgo(query, n)
    if not results:
        return "Keine Treffer."
    return "\n\n".join(f"[{i}] {r['title'].strip()}\n{r['url']}\n{' '.join(r['snippet'].split())}"
                       for i, r in enumerate(results, 1))


# ---------------------------------------------------------------- Seitenabruf

class _TextExtractor(HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "nav", "footer", "header", "form", "aside", "iframe"}
    BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article", "table"}

    def __init__(self):
        super().__init__()
        self.parts, self.skip, self.title, self._in_title = [], 0, "", False

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1
        elif tag == "title":
            self._in_title = True
        elif tag in self.BLOCK:
            self.parts.append("\n")
        if tag in ("h1", "h2", "h3"):
            self.parts.append("## ")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.skip:
            self.skip -= 1
        elif tag == "title":
            self._in_title = False
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        elif not self.skip:
            self.parts.append(data)


def is_local(host: str) -> bool:
    """Gerät im eigenen Netz? Nach Adresse bzw. Name, ohne Namensauflösung – sie verriete die Seite an Tor vorbei."""
    host = host.rstrip(".").lower()
    try:
        return _blocked(host)
    except ValueError:  # ein Name, keine Adresse
        return host == "localhost" or host.endswith((".localhost", ".local", ".lan", ".home.arpa"))


def is_own(host: str) -> bool:
    """Dieser PC selbst?"""
    host = (host or "").rstrip(".").lower()
    return host in ("localhost", "127.0.0.1", "::1") or host.endswith(".localhost")


def _check_public(url: str):
    """Verhindert, dass Webseiten das Modell auf Geräte im eigenen Netz lenken."""
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("Nur http(s)-Adressen sind erlaubt.")
    if _tor["on"]:
        if is_local(parsed.hostname):
            raise PermissionError(f"Zugriff auf lokale/private Adresse blockiert: {parsed.hostname}")
        return
    for info in socket.getaddrinfo(parsed.hostname, None):
        if _blocked(info[4][0]):
            raise PermissionError(f"Zugriff auf lokale/private Adresse blockiert: {parsed.hostname}")


def html_to_text(html: str) -> tuple[str, str]:
    """(Titel, lesbarer Text) einer HTML-Seite – ohne Skripte, Menüs und Fußzeilen."""
    p = _TextExtractor()
    p.feed(html)
    return " ".join(p.title.split()), tidy("".join(p.parts))


def tidy(text: str) -> str:
    lines = [" ".join(l.split()) for l in text.splitlines()]
    lines = [l for l in lines if l != "##"]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


CACHE_SECS, CACHE_MAX = 600, 8
_pages: dict[str, tuple[float, str, str, str]] = {}  # URL → (Zeit, Quelle, Titel, Text): Weiterlesen ohne Neuladen
_pages_lock = threading.Lock()                       # Chat und eigene KI im Raum können gleichzeitig abrufen


def _page(url: str) -> tuple[str, str, str]:
    """(Quelle nach Weiterleitungen, Titel, Text) einer Seite – 10 Minuten zwischengespeichert."""
    with _pages_lock:
        hit = _pages.get(url)
    if hit and time.time() - hit[0] < CACHE_SECS:
        return hit[1:]
    _check_public(ascii_url(url))
    body, ctype, final = _get(url)
    if "html" in ctype:
        title, text = html_to_text(body)
    elif ctype.startswith("text/") or "json" in ctype or "xml" in ctype:
        text, title = tidy(body), ""
    else:
        raise ValueError(f"Inhaltstyp {ctype} kann nicht als Text gelesen werden.")
    with _pages_lock:
        _pages[url] = (time.time(), final, title, text)
        while len(_pages) > CACHE_MAX:
            _pages.pop(next(iter(_pages)))
    return final, title, text


def fetch(url: str, max_chars: int = 8000, start: int = 0) -> str:
    """Text einer Seite ab Zeichen start, höchstens max_chars, an Zeilen- bzw. Wortende geschnitten; der Hinweis am Ende
    nennt den nächsten start."""
    final, title, text = _page(url)
    total = len(text)
    start = max(0, min(int(start), total))
    end = min(total, start + max_chars)
    if end < total:
        cut = text.rfind("\n", start + max_chars // 2, end)
        if cut < 0:
            cut = text.rfind(" ", start + max_chars // 2, end)
        if cut > 0:
            end = cut + 1
    head = f"Quelle: {final}\nTitel: {title}\n\n"
    if start == 0 and end == total:
        return head + text
    more = f" – weiter mit start={end}" if end < total else " – Ende der Seite"
    return head + text[start:end].rstrip() + f"\n…(Zeichen {start}–{end} von {total}{more})"


# ---------------------------------------------------------------- Dateien herunterladen (Agent-Werkzeug download_file)

_BAD_NAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_DEVICES = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


def file_name(raw: str) -> str:
    """Dateiname aus einer URL bzw. Content-Disposition: ohne Pfad, ohne verbotene Zeichen und Gerätenamen."""
    name = _BAD_NAME.sub("_", urllib.parse.unquote(raw or "").replace("\\", "/").rsplit("/", 1)[-1]).strip(" .")
    if not name or name.split(".")[0].upper() in _DEVICES:
        name = "download" + (f"_{name}" if name else "")
    return name[:150]


def download_info(url: str) -> dict:
    """Vorab (ohne Inhalt): Dateiname und Größe. Manche Server kennen HEAD nicht – dann Name aus der URL."""
    url = ascii_url(url)
    _check_public(url)
    info = {"url": url, "name": file_name(urllib.parse.urlparse(url).path), "size": None, "type": ""}
    try:
        req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": UA})
        with _open(req, 15) as r:
            info["url"] = r.geturl()
            info["name"] = file_name(r.headers.get_filename() or urllib.parse.urlparse(r.geturl()).path)
            length = r.headers.get("Content-Length")
            info["size"] = int(length) if length and length.isdigit() else None
            info["type"] = r.headers.get_content_type()
    except (OSError, ValueError):
        pass
    return info


def download(url: str, target, max_bytes: int) -> tuple[int, str, str]:
    """Lädt url über <target>.part nach target. → (Bytes, Inhaltsart, Endadresse)"""
    url = ascii_url(url)
    _check_public(url)
    target = Path(target)
    part = target.with_name(target.name + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "de-DE,de;q=0.9,en;q=0.8"})
    try:
        with _open(req, 30) as r:
            length = r.headers.get("Content-Length")
            if length and length.isdigit() and int(length) > max_bytes:
                raise ValueError(f"Die Datei ist zu groß ({int(length) // 1048576} MB, höchstens "
                                 f"{max_bytes // 1048576} MB).")
            n = 0
            with open(part, "wb") as f:
                while chunk := r.read(1 << 16):
                    n += len(chunk)
                    if n > max_bytes:
                        raise ValueError(f"Die Datei ist größer als {max_bytes // 1048576} MB – abgebrochen.")
                    f.write(chunk)
            ctype, final = r.headers.get_content_type(), r.geturl()
        os.replace(part, target)
    finally:
        part.unlink(missing_ok=True)
    mark_from_internet(target, final)
    return n, ctype, final


def mark_from_internet(path, url: str = ""):
    """Herkunft „aus dem Internet“ vermerken: Windows Zone.Identifier (SmartScreen und Office warnen dann; nicht auf
    FAT/exFAT), Linux user.xdg.origin.url."""
    if os.name != "nt":
        try:
            if url:
                os.setxattr(path, "user.xdg.origin.url", url.encode("utf-8", "replace"))
        except (OSError, AttributeError):
            pass
        return
    try:
        with open(f"{path}:Zone.Identifier", "wb") as f:
            host = f"HostUrl={url}\r\n".encode("utf-8", "replace") if url else b""
            f.write(b"[ZoneTransfer]\r\nZoneId=3\r\n" + host)
    except OSError:
        pass
