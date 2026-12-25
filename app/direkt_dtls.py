"""Direktverbindung: Verschlüsselung über das OpenSSL, das zu Python gehört – DTLS 1.2 zwischen den beiden Rechnern und
AES-GCM für die Adressen, die über den Vermittlungsdienst gehen. Kein Zusatzpaket nötig."""

import ctypes
import ctypes.util
import hmac
import os
import secrets
import ssl
from ctypes import CFUNCTYPE, byref, c_char_p, c_int, c_long, c_uint64, c_void_p
from pathlib import Path

import _ssl

MTU = 1200                        # Byte je Paket: passt durch jede Leitung
OVERHEAD = 13 + 8 + 16            # Kopf, Startwert und Echtheitsmarke eines verschlüsselten Datensatzes
TAG = 16


class DtlsError(ConnectionError):
    pass


def _libraries() -> list:
    """Das OpenSSL, das Python selbst benutzt. PyDLL: Die Aufrufe sind kurz, ein Threadwechsel je Paket wäre teurer."""
    file = getattr(_ssl, "__file__", None)
    if os.name == "nt":
        folder = Path(file).parent if file else Path()
        names = [next(iter(sorted(folder.glob(f"{n}-3*.dll"))), None) for n in ("libcrypto", "libssl")]
    else:  # die Suche nach einer Funktion schließt ein, womit _ssl selbst gebunden ist
        names = [file] if file else [ctypes.util.find_library(n) for n in ("crypto", "ssl")]
    if ssl.OPENSSL_VERSION_INFO[0] < 3 or not all(names):
        raise ImportError("OpenSSL 3")
    return [ctypes.PyDLL(str(n)) for n in names]


try:
    _libs = _libraries()
except (ImportError, OSError):
    raise ImportError("Mit diesem Python geht keine Direktverbindung (OpenSSL 3 fehlt).") from None


def _f(name: str, result, *types):
    for lib in _libs:
        function = getattr(lib, name, None)
        if function is not None:
            function.restype, function.argtypes = result, types
            return function
    raise ImportError("Mit diesem Python geht keine Direktverbindung (OpenSSL 3 fehlt).")


P, I, S = c_void_p, c_int, c_char_p

# ---------------------------------------------------------------- AES-GCM

_ctx_new = _f("EVP_CIPHER_CTX_new", P)
_ctx_free = _f("EVP_CIPHER_CTX_free", None, P)
_ctx_ctrl = _f("EVP_CIPHER_CTX_ctrl", I, P, I, I, P)
_init = _f("EVP_CipherInit_ex", I, P, P, P, S, S, I)
_update = _f("EVP_CipherUpdate", I, P, P, P, S, I)
_final = _f("EVP_CipherFinal_ex", I, P, P, P)
_gcm = _f("EVP_aes_128_gcm", P)()


def _aes(key: bytes, iv: bytes, bound: bytes, data: bytes, tag: bytes | None) -> bytes | None:
    """tag None: verschlüsseln (Ergebnis mit Marke), sonst prüfen und entschlüsseln."""
    ctx, n = _ctx_new(), c_int()
    out, mark = ctypes.create_string_buffer(len(data) + 16), ctypes.create_string_buffer(TAG)
    try:
        _init(ctx, _gcm, None, key, iv, int(tag is None))
        _update(ctx, None, byref(n), bound, len(bound))
        _update(ctx, out, byref(n), data, len(data))
        if tag is not None:
            _ctx_ctrl(ctx, 0x11, TAG, ctypes.cast(tag, P))
        if _final(ctx, mark, byref(n)) <= 0:
            return None
        if tag is not None:
            return out.raw[:len(data)]
        _ctx_ctrl(ctx, 0x10, TAG, mark)
        return out.raw[:len(data)] + mark.raw
    finally:
        _ctx_free(ctx)


def seal(key: bytes, bound: bytes, data: bytes) -> bytes:
    """key: 16 Byte; bound ist nur mitgeschützt, nicht enthalten."""
    iv = os.urandom(12)
    return iv + _aes(key, iv, bound, data, None)


def unseal(key: bytes, bound: bytes, box: bytes) -> bytes | None:
    """None, wenn Schlüssel, Inhalt oder bound nicht stimmen."""
    return _aes(key, box[:12], bound, box[12:-TAG], box[-TAG:]) if len(box) >= 12 + TAG else None


# ---------------------------------------------------------------- Zertifikat

_sha256 = _f("EVP_sha256", P)()
_keygen = _f("EVP_PKEY_Q_keygen", P, P, P, S)   # danach folgt der Name der Kurve
_key_free = _f("EVP_PKEY_free", None, P)
_x509_new = _f("X509_new", P)
_x509_free = _f("X509_free", None, P)
_x509_version = _f("X509_set_version", I, P, c_long)
_x509_serial = _f("X509_get_serialNumber", P, P)
_integer = _f("ASN1_INTEGER_set", I, P, c_long)
_time = _f("X509_gmtime_adj", P, P, c_long)
_not_before = _f("X509_getm_notBefore", P, P)
_not_after = _f("X509_getm_notAfter", P, P)
_subject = _f("X509_get_subject_name", P, P)
_add_name = _f("X509_NAME_add_entry_by_txt", I, P, S, I, S, I, I, I)
_issuer = _f("X509_set_issuer_name", I, P, P)
_set_key = _f("X509_set_pubkey", I, P, P)
_sign = _f("X509_sign", I, P, P, P)
_digest = _f("X509_digest", I, P, P, P, P)


def _fingerprint(x509) -> str:
    buffer, n = ctypes.create_string_buffer(64), ctypes.c_uint()
    _digest(x509, _sha256, buffer, byref(n))
    return buffer.raw[:n.value].hex(":").upper()


class Certificate:
    """Selbst ausgestellt, nur für eine Verbindung; echt ist es über den Fingerabdruck in der Beschreibung."""

    def __init__(self):
        self.key, x = _keygen(None, None, b"EC", b"P-256"), _x509_new()
        self.x509 = x
        _x509_version(x, 2)
        _integer(_x509_serial(x), secrets.randbits(24) + 1)
        _time(_not_before(x), -86400)
        _time(_not_after(x), 30 * 86400)
        _set_key(x, self.key)
        _add_name(_subject(x), b"CN", 0x1001, b"WebRTC", -1, -1, 0)
        _issuer(x, _subject(x))
        if not self.key or not _sign(x, self.key, _sha256):
            raise DtlsError("Das Zertifikat für die Verbindung ließ sich nicht erzeugen.")
        self.fingerprint = _fingerprint(x)

    def __del__(self):
        if _x509_free and getattr(self, "x509", None):
            _x509_free(self.x509)
            _key_free(self.key)


# ---------------------------------------------------------------- DTLS

_Verify = CFUNCTYPE(c_int, c_int, c_void_p)
_accept_any = _Verify(lambda _ok, _store: 1)   # geprüft wird gleich danach der Fingerabdruck

_sctx_new = _f("SSL_CTX_new", P, P)
_sctx_free = _f("SSL_CTX_free", None, P)
_sctx_ctrl = _f("SSL_CTX_ctrl", c_long, P, I, c_long, P)
_sctx_options = _f("SSL_CTX_set_options", c_uint64, P, c_uint64)
_sctx_cert = _f("SSL_CTX_use_certificate", I, P, P)
_sctx_key = _f("SSL_CTX_use_PrivateKey", I, P, P)
_sctx_verify = _f("SSL_CTX_set_verify", None, P, I, _Verify)
_sctx_ciphers = _f("SSL_CTX_set_cipher_list", I, P, S)
_method = _f("DTLS_method", P)
_ssl_new = _f("SSL_new", P, P)
_ssl_free = _f("SSL_free", None, P)
_ssl_bio = _f("SSL_set_bio", None, P, P, P)
_ssl_ctrl = _f("SSL_ctrl", c_long, P, I, c_long, P)
_ssl_server = _f("SSL_set_accept_state", None, P)
_ssl_client = _f("SSL_set_connect_state", None, P)
_ssl_handshake = _f("SSL_do_handshake", I, P)
_ssl_error = _f("SSL_get_error", I, P, I)
_ssl_read = _f("SSL_read", I, P, P, I)
_ssl_write = _f("SSL_write", I, P, S, I)
_ssl_shutdown = _f("SSL_shutdown", I, P)
_ssl_peer = _f("SSL_get1_peer_certificate", P, P)
_bio_new = _f("BIO_new", P, P)
_bio_mem = _f("BIO_s_mem", P)
_bio_ctrl = _f("BIO_ctrl", c_long, P, I, c_long, P)
_bio_read = _f("BIO_read", I, P, P, I)
_bio_write = _f("BIO_write", I, P, S, I)
_clear_errors = _f("ERR_clear_error", None)


def _records(data: bytes):
    """Anfang und Ende jedes DTLS-Datensatzes; auf 13 Byte Kopf folgt der Inhalt."""
    i = 0
    while i + 13 <= len(data):
        end = i + 13 + int.from_bytes(data[i + 11:i + 13])
        yield i, end
        i = end


class Dtls:
    """Ein DTLS-Kanal. receive() und send() liefern die Pakete, die dadurch hinausgehen sollen; Aufrufe nur aus einem
    Thread zugleich."""

    def __init__(self, certificate: Certificate, server: bool, fingerprint: str):
        self.expected = fingerprint.upper()
        self.done = self.closed = False
        self.received: list[bytes] = []
        self.ctx = _sctx_new(_method())
        _sctx_ctrl(self.ctx, 123, 0xFEFD, None)      # mindestens DTLS 1.2
        _sctx_options(self.ctx, 0x1000)              # Paketgröße nicht beim System erfragen
        _sctx_ciphers(self.ctx, b"ECDHE-ECDSA-AES128-GCM-SHA256")
        _sctx_cert(self.ctx, certificate.x509)
        _sctx_key(self.ctx, certificate.key)
        _sctx_verify(self.ctx, 3, _accept_any)       # die Gegenstelle muss ein Zertifikat zeigen
        self.ssl = _ssl_new(self.ctx)
        self._in, self._out = _bio_new(_bio_mem()), _bio_new(_bio_mem())
        for bio in (self._in, self._out):
            _bio_ctrl(bio, 130, -1, None)            # leer heißt „später noch mal“, nicht Ende
        _ssl_bio(self.ssl, self._in, self._out)
        _ssl_ctrl(self.ssl, 17, MTU, None)
        (_ssl_server if server else _ssl_client)(self.ssl)
        self._buffer = ctypes.create_string_buffer(66000)

    def __del__(self):
        if _ssl_free and getattr(self, "ssl", None):
            _ssl_free(self.ssl)
            _sctx_free(self.ctx)

    def begin(self) -> list[bytes]:
        """Als Client den Handschlag anstoßen."""
        return self._advance()

    def receive(self, packet: bytes) -> list[bytes]:
        # Zu kurze verschlüsselte Sätze (Epoche nicht 0) sind Müll; OpenSSL gäbe daran die Verbindung auf
        good = b"".join(packet[a:e] for a, e in _records(packet)
                        if packet[a + 3:a + 5] == b"\0\0" or e - a >= OVERHEAD)
        if not good:
            return []
        _bio_write(self._in, good, len(good))
        return self._advance()

    def tick(self) -> list[bytes]:
        """Regelmäßig aufrufen: wiederholt Pakete, die beim Handschlag verloren gingen."""
        if self.done or self.closed:
            return []
        _ssl_ctrl(self.ssl, 74, 0, None)
        return self._packets()

    def send(self, data: bytes) -> list[bytes]:
        if self.closed or not self.done:
            return []
        _clear_errors()
        _ssl_write(self.ssl, data, len(data))
        return self._packets()

    def close(self) -> list[bytes]:
        if self.closed or not self.done:
            return []
        self.closed = True
        _clear_errors()
        _ssl_shutdown(self.ssl)
        return self._packets()

    def _advance(self) -> list[bytes]:
        _clear_errors()
        if not self.done:
            n = _ssl_handshake(self.ssl)
            if n == 1:
                self._check_peer()
                self.done = True
            elif _ssl_error(self.ssl, n) not in (2, 3):  # 2, 3 = wartet auf mehr
                self.closed = True
                raise DtlsError("Der verschlüsselte Handschlag ist gescheitert.")
        while self.done and not self.closed:
            n = _ssl_read(self.ssl, self._buffer, len(self._buffer))
            if n <= 0:
                self.closed = _ssl_error(self.ssl, n) not in (2, 3)
                break
            self.received.append(ctypes.string_at(self._buffer, n))
        return self._packets()

    def _check_peer(self):
        peer = _ssl_peer(self.ssl)
        same = bool(peer) and hmac.compare_digest(_fingerprint(peer), self.expected)
        if peer:
            _x509_free(peer)
        if not same:
            self.closed = True
            raise DtlsError("Die Gegenstelle hat ein anderes Zertifikat als angekündigt – Verbindung abgelehnt.")

    def _packets(self) -> list[bytes]:
        """Ausgang in Pakete bis MTU teilen, aber nur zwischen Datensätzen."""
        n = _bio_read(self._out, self._buffer, len(self._buffer))
        if n <= 0:
            return []
        data = ctypes.string_at(self._buffer, n)
        if n <= MTU:
            return [data]
        while (n := _bio_read(self._out, self._buffer, len(self._buffer))) > 0:
            data += ctypes.string_at(self._buffer, n)
        packets, start = [], 0
        for i, end in _records(data):
            if end - start > MTU and i > start:
                packets.append(data[start:i])
                start = i
        return packets + [data[start:]]
