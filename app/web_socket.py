"""WebSocket-Verbindung (RFC 6455) mit JSON-Nachrichten: für die Vermittlung der Direktverbindung (direkt.py) und den
unsichtbaren Browser (webansicht.py). Je Verbindung nur ein Thread."""

import base64
import hashlib
import json
import os
import socket
import ssl
from time import perf_counter


class WebSocket:
    def __init__(self, host: str, port: int, path: str, secure: bool = False, limit: int = 262_144):
        """limit: Byte je Nachricht der Gegenseite. ConnectionError bzw. OSError, wenn es nicht klappt."""
        self._sock = socket.create_connection((host, port), 10)
        self._buffer, self._parts, self._limit = bytearray(), bytearray(), limit
        self.heard = perf_counter()
        try:
            if secure:
                self._sock = ssl.create_default_context().wrap_socket(self._sock, server_hostname=host)
            nonce = base64.b64encode(os.urandom(16)).decode()
            name = host if port == (443 if secure else 80) else f"{host}:{port}"
            self._sock.sendall((
                f"GET {path} HTTP/1.1\r\nHost: {name}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                f"Sec-WebSocket-Key: {nonce}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
            while b"\r\n\r\n" not in self._buffer:
                if not self._fetch(10) or len(self._buffer) > 16384:
                    raise ConnectionError("keine Antwort")
            head, _, rest = bytes(self._buffer).partition(b"\r\n\r\n")
            self._buffer = bytearray(rest)
            proof = hashlib.sha1((nonce + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()
            if b" 101 " not in head.split(b"\r\n")[0] or base64.b64encode(proof) not in head:
                raise ConnectionError(head.split(b"\r\n")[0].decode("latin-1")[:80])
        except BaseException:
            self._sock.close()
            raise

    def _fetch(self, wait: float) -> bool:
        """Auf neue Daten warten; False, wenn keine kamen."""
        self._sock.settimeout(max(0.001, wait))
        try:
            data = self._sock.recv(65536)
        except TimeoutError:
            return False
        if not data:
            raise ConnectionError("Verbindung beendet")
        self._buffer += data
        self.heard = perf_counter()
        return True

    def read(self, wait: float) -> dict | None:
        """Nächste Nachricht; None, wenn in der Zeit keine kam. OSError am Ende der Verbindung."""
        end = perf_counter() + wait
        while True:
            frame = self._frame()
            if frame is None:
                left = end - perf_counter()
                if left <= 0 or not self._fetch(left):
                    return None
                continue
            kind, final, data = frame
            if kind == 8:
                raise ConnectionError("Verbindung beendet")
            if kind == 9:
                self._write(10, data)
            elif kind in (0, 1, 2):
                self._parts += data
                if len(self._parts) > self._limit:
                    raise ConnectionError("Nachricht zu groß")
                if final:
                    text, self._parts = self._parts, bytearray()
                    try:
                        message = json.loads(text)
                    except (ValueError, RecursionError):
                        continue
                    if isinstance(message, dict):
                        return message

    def _frame(self) -> tuple[int, bool, bytes] | None:
        b = self._buffer
        if len(b) < 2:
            return None
        n, i = b[1] & 127, 2
        if n > 125:
            i = 4 if n == 126 else 10
            if len(b) < i:
                return None
            n = int.from_bytes(b[2:i])
        if n > self._limit or b[1] & 128:        # nur wir maskieren
            raise ConnectionError("ungültige Nachricht")
        if len(b) < i + n:
            return None
        frame = b[0] & 15, bool(b[0] & 128), bytes(b[i:i + n])
        del b[:i + n]
        return frame

    def _write(self, kind: int, data: bytes):
        n, mask = len(data), os.urandom(4)
        head = bytes((128 | kind, 128 | n)) if n < 126 else (
            bytes((128 | kind, 254)) + n.to_bytes(2) if n < 65536 else bytes((128 | kind, 255)) + n.to_bytes(8))
        masked = int.from_bytes(data) ^ int.from_bytes((mask * (n // 4 + 1))[:n])
        self._sock.settimeout(10)
        self._sock.sendall(head + mask + masked.to_bytes(n))

    def send(self, message: dict):
        self._write(1, json.dumps(message, ensure_ascii=False).encode())

    def ping(self):
        self._write(9, b"")

    def close(self):
        try:
            self._write(8, b"")
        except OSError:
            pass
        self._sock.close()
