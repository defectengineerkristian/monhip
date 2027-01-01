"""Eigene Webserver prüfen (Werkzeug webserver_pruefen): eine Adresse auf diesem PC (localhost) abrufen und Status,
Dauer und Inhalt zeigen. fetch_url sperrt localhost absichtlich – hier geht es nur um selbst gestartete Server."""

import json
import socket
import ssl
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

import web
from fehler import ToolError

LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "0.0.0.0"}
BLOCKED_PORTS = {47821, 47822}   # Teamwork und Rechenstation von Monhip selbst
MAX_BODY = 2_000_000
MAX_SHOW = 6000
METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD")


def check_url(url: str) -> tuple[str, int]:
    """(normalisierte Adresse, Port) – nur http(s) auf diesem PC."""
    url = str(url or "").strip()
    if "://" not in url:
        url = "http://" + url
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https") or not (host in LOCAL_HOSTS or host.endswith(".localhost")):
        raise ToolError("Nur Adressen auf diesem PC (localhost, 127.0.0.1) – für das Internet gibt es fetch_url.")
    try:
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError:
        raise ToolError("Ungültiger Port in der Adresse.") from None
    if port in BLOCKED_PORTS:
        raise ToolError(f"Port {port} gehört zu dieser App selbst.")
    if host == "0.0.0.0":
        url = url.replace("0.0.0.0", "127.0.0.1", 1)
    return url, port


def _reachable(url: str) -> tuple[str, str | None]:
    """„localhost“ direkt über die Adresse ansprechen, auf der der Server wirklich lauscht – sonst wartet Windows
    erst vergeblich auf IPv6. → (Adresse, Host-Kopfzeile oder None)."""
    parts = urlsplit(url)
    if (parts.hostname or "").lower() != "localhost":
        return url, None
    port = parts.port or (443 if parts.scheme == "https" else 80)
    for ip, shown in (("127.0.0.1", "127.0.0.1"), ("::1", "[::1]")):
        try:
            with socket.create_connection((ip, port), timeout=0.5):
                return url.replace(parts.netloc, f"{shown}:{port}", 1), parts.netloc
        except OSError:
            continue
    return url, None


def fetch(url: str, method: str = "GET", data: str | None = None, timeout: float = 15) -> str:
    method = (method or "GET").upper()
    if method not in METHODS:
        raise ToolError(f"Methode {method} gibt es hier nicht ({', '.join(METHODS)}).")
    body, headers = None, {"User-Agent": "Monhip-Test", "Accept": "*/*"}
    if data not in (None, ""):
        body = str(data).encode("utf-8")
        try:
            json.loads(data)
            headers["Content-Type"] = "application/json"
        except (ValueError, TypeError):
            headers["Content-Type"] = "application/x-www-form-urlencoded" if "=" in str(data) else "text/plain"
    ctx = ssl.create_default_context()
    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE  # Entwicklungsserver haben selbst signierte Zertifikate
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=ctx))
    target, host = _reachable(web.ascii_url(url))
    if host:
        headers["Host"] = host  # manche Entwicklungsserver nehmen nur „localhost“ an
    req = urllib.request.Request(target, data=body, headers=headers, method=method)
    t = time.monotonic()
    try:
        resp = opener.open(req, timeout=timeout)
    except urllib.error.HTTPError as e:
        resp = e  # Fehlerseiten zeigen – gerade dort steht, was schiefgeht
    except urllib.error.URLError as e:
        reason = getattr(e, "reason", e)
        raise ToolError(f"Keine Antwort von {url} ({reason}) – läuft der Server? prozess_ausgabe zeigt seine "
                        "Ausgabe.") from None
    except (TimeoutError, OSError) as e:
        raise ToolError(f"Keine Antwort von {url} innerhalb von {timeout:.0f} s ({e}).") from None
    with resp:
        raw = resp.read(MAX_BODY + 1) if method != "HEAD" else b""
        ms = (time.monotonic() - t) * 1000
        status, reason = resp.status, getattr(resp, "reason", "")
        ctype = resp.headers.get("Content-Type", "")
        final = resp.geturl() if hasattr(resp, "geturl") else target
        final = url if final == target else final
    head = f"{method} {url} → {status} {reason} in {ms:.0f} ms" + (f", {ctype}" if ctype else "")
    head += f", {len(raw)} Bytes" + (" (gekürzt)" if len(raw) > MAX_BODY else "")
    if final and final != url:
        head += f"\nWeitergeleitet nach: {final}"
    charset = "utf-8"
    if "charset=" in ctype:
        charset = ctype.split("charset=")[-1].split(";")[0].strip() or charset
    text = raw[:MAX_BODY].decode(charset, "replace") if raw else ""
    if not text:
        return head + "\n(kein Inhalt)"
    if "html" in ctype or text.lstrip()[:15].lower().startswith(("<!doctype html", "<html")):
        title, plain = web.html_to_text(text)
        scripts = text.lower().count("<script")
        empty = f"(leer – die Seite baut sich wohl erst per JavaScript auf; {scripts} Skripte)"
        body = f"Titel: {title or '(ohne)'}\nSichtbarer Text:\n{plain[:MAX_SHOW] or empty}"
    elif "json" in ctype:
        try:
            body = json.dumps(json.loads(text), ensure_ascii=False, indent=2)[:MAX_SHOW]
        except ValueError:
            body = text[:MAX_SHOW]
    else:
        body = text[:MAX_SHOW]
    return f"{head}\n\n{body}" + ("\n…(gekürzt)" if len(body) >= MAX_SHOW else "")
