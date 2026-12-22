"""Bilder unter Windows mit GDI+ öffnen, drehen, verkleinern, speichern und vom Bildschirm holen – im eigenen Prozess,
ohne den Start einer PowerShell."""

import contextlib
import ctypes
import functools
import struct
from ctypes import wintypes
from pathlib import Path

_ENCODERS = {".bmp": 0, ".jpg": 1, ".jpeg": 1, ".gif": 2, ".tif": 5, ".tiff": 5, ".png": 6}
_QUALITY = struct.pack("<IHH8B", 0x1D5BE4B5, 0xFA4A, 0x452D, 0x9C, 0xDD, 0x5D, 0xB3, 0x51, 0x05, 0xE7, 0xEB)
_ORIENTATION = 0x0112
_FLIPS = {2: 4, 3: 2, 4: 6, 5: 5, 6: 1, 7: 7, 8: 3}  # EXIF-Ausrichtung → RotateFlipType
_ARGB = 0x26200A
_BROKEN = "Das Bild lässt sich nicht öffnen – Datei beschädigt?"


class _Startup(ctypes.Structure):
    _fields_ = [("version", ctypes.c_uint), ("callback", ctypes.c_void_p), ("no_thread", ctypes.c_int),
                ("no_codecs", ctypes.c_int)]


class _Property(ctypes.Structure):
    _fields_ = [("id", ctypes.c_ulong), ("length", ctypes.c_ulong), ("type", ctypes.c_ushort), ("value", ctypes.c_void_p)]


class _Parameters(ctypes.Structure):
    class Parameter(ctypes.Structure):
        _fields_ = [("guid", ctypes.c_char * 16), ("count", ctypes.c_ulong), ("type", ctypes.c_ulong),
                    ("value", ctypes.c_void_p)]
    _fields_ = [("count", ctypes.c_uint), ("first", Parameter)]


@functools.lru_cache(maxsize=1)
def _library():
    gdi = ctypes.WinDLL("gdiplus")
    text, handle, out = ctypes.c_wchar_p, ctypes.c_void_p, ctypes.c_void_p
    for name, args in {
            "GdipLoadImageFromFile": [text, out], "GdipCreateBitmapFromHBITMAP": [handle, handle, out],
            "GdipCreateBitmapFromScan0": [ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, handle, out],
            "GdipGetImageWidth": [handle, out], "GdipGetImageHeight": [handle, out],
            "GdipGetPropertyItemSize": [handle, ctypes.c_ulong, out],
            "GdipGetPropertyItem": [handle, ctypes.c_ulong, ctypes.c_uint, out],
            "GdipImageRotateFlip": [handle, ctypes.c_int], "GdipGetImageGraphicsContext": [handle, out],
            "GdipSetInterpolationMode": [handle, ctypes.c_int], "GdipSetPixelOffsetMode": [handle, ctypes.c_int],
            "GdipGraphicsClear": [handle, ctypes.c_uint],
            "GdipCreateImageAttributes": [out], "GdipDisposeImageAttributes": [handle],
            "GdipSetImageAttributesWrapMode": [handle, ctypes.c_int, ctypes.c_uint, ctypes.c_int],
            "GdipDrawImageRectRectI": [handle, handle] + [ctypes.c_int] * 9 + [handle, handle, handle],
            "GdipSaveImageToFile": [handle, text, out, out], "GdipDisposeImage": [handle],
            "GdipDeleteGraphics": [handle]}.items():
        getattr(gdi, name).argtypes = args
    token = ctypes.c_size_t()
    if gdi.GdiplusStartup(ctypes.byref(token), ctypes.byref(_Startup(1, None, 0, 0)), None):
        raise OSError("GDI+ ließ sich nicht starten.")
    return gdi


@contextlib.contextmanager
def _made(function, free, *args):
    """Objekt von GDI+ (kommt über den letzten Parameter zurück) – am Ende freigegeben."""
    obj = ctypes.c_void_p()
    if function(*args, ctypes.byref(obj)) or not obj:
        raise ValueError(_BROKEN)
    try:
        yield obj
    finally:
        free(obj)


def _size(gdi, image) -> tuple[int, int]:
    w, h = ctypes.c_uint(), ctypes.c_uint()
    gdi.GdipGetImageWidth(image, ctypes.byref(w))
    gdi.GdipGetImageHeight(image, ctypes.byref(h))
    return w.value, h.value


def _upright(gdi, image, turn: int):
    """Handyfotos nach EXIF aufrichten, dann um turn Grad im Uhrzeigersinn drehen."""
    size = ctypes.c_uint()
    if not gdi.GdipGetPropertyItemSize(image, _ORIENTATION, ctypes.byref(size)) and size.value:
        buffer = ctypes.create_string_buffer(size.value)
        if not gdi.GdipGetPropertyItem(image, _ORIENTATION, size, buffer):
            value = _Property.from_buffer(buffer).value
            flip = _FLIPS.get(ctypes.c_ushort.from_address(value).value) if value else None
            if flip:
                gdi.GdipImageRotateFlip(image, flip)
    if turn % 360:
        gdi.GdipImageRotateFlip(image, turn % 360 // 90)


def _save(gdi, image, target: Path, quality: int):
    encoder = struct.pack("<IHH8B", 0x557CF400 + _ENCODERS[target.suffix.lower()], 0x1A04, 0x11D3, 0x9A, 0x73, 0, 0, 0xF8,
                          0x1E, 0xF3, 0x2E)
    value = ctypes.c_long(quality)
    params = _Parameters(1, (_QUALITY, 1, 4, ctypes.addressof(value))) if _ENCODERS[target.suffix.lower()] == 1 else None
    if gdi.GdipSaveImageToFile(image, str(target), encoder, ctypes.byref(params) if params else None):
        raise OSError(f"{target.name} ließ sich nicht speichern.")


def convert(source: Path, target: Path, max_w: int, max_h: int, turn: int = 0,
            quality: int = 92) -> tuple[int, int]:
    """Wie images.convert. ValueError: kein lesbares Bild."""
    gdi = _library()
    with _made(gdi.GdipLoadImageFromFile, gdi.GdipDisposeImage, str(source)) as image:
        _upright(gdi, image, turn)
        full = _size(gdi, image)
        f = min(1.0, max_w / full[0], max_h / full[1])
        w, h = max(1, round(full[0] * f)), max(1, round(full[1] * f))
        with _made(gdi.GdipCreateBitmapFromScan0, gdi.GdipDisposeImage, w, h, 0, _ARGB, None) as small:
            with (_made(gdi.GdipGetImageGraphicsContext, gdi.GdipDeleteGraphics, small) as canvas,
                  _made(gdi.GdipCreateImageAttributes, gdi.GdipDisposeImageAttributes) as edges):
                gdi.GdipSetInterpolationMode(canvas, 7)  # HighQualityBicubic
                gdi.GdipSetPixelOffsetMode(canvas, 2)    # HighQuality
                if target.suffix.lower() in (".jpg", ".jpeg", ".bmp"):
                    gdi.GdipGraphicsClear(canvas, 0xFFFFFFFF)  # keine Transparenz: Weiß
                gdi.GdipSetImageAttributesWrapMode(edges, 3, 0, 0)  # TileFlipXY: sonst werden die Ränder durchsichtig
                if gdi.GdipDrawImageRectRectI(canvas, image, 0, 0, w, h, 0, 0, *full, 2, edges, None, None):
                    raise ValueError(_BROKEN)
            _save(gdi, small, target, quality)
    return w, h


def save_bitmap(bitmap: int, target: Path):
    """HBITMAP (Bildschirm, Zwischenablage) als Datei."""
    gdi = _library()
    with _made(gdi.GdipCreateBitmapFromHBITMAP, gdi.GdipDisposeImage, bitmap, None) as image:
        _save(gdi, image, target, 92)


@contextlib.contextmanager
def real_pixels():
    """Für diesen Thread echte Bildschirmpixel (sonst rechnet Windows bei Skalierung alle Koordinaten um)."""
    try:
        switch = ctypes.WinDLL("user32").SetThreadDpiAwarenessContext  # ab Windows 10 1607
        switch.argtypes, switch.restype = [ctypes.c_void_p], ctypes.c_void_p
        before = switch(ctypes.c_void_p(-4))  # PER_MONITOR_AWARE_V2
    except (AttributeError, OSError):
        before = None
    try:
        yield
    finally:
        if before:
            switch(ctypes.c_void_p(before))


def grab(target: Path, box: tuple[int, int, int, int] | None = None, max_side: int = 0) -> tuple[int, int]:
    """Bildschirmausschnitt (links, oben, Breite, Höhe; None: Hauptbildschirm) als PNG → (Breite, Höhe) des Bildes."""
    user32, gdi32 = ctypes.WinDLL("user32"), ctypes.WinDLL("gdi32")
    H, INT = wintypes.HANDLE, ctypes.c_int
    for fn, args, res in ((user32.GetDC, [H], H), (user32.ReleaseDC, [H, H], INT), (gdi32.CreateCompatibleDC, [H], H),
                          (gdi32.CreateCompatibleBitmap, [H, INT, INT], H), (gdi32.SelectObject, [H, H], H),
                          (gdi32.DeleteObject, [H], INT), (gdi32.DeleteDC, [H], INT), (gdi32.SetStretchBltMode, [H, INT], INT),
                          (gdi32.SetBrushOrgEx, [H, INT, INT, ctypes.c_void_p], INT),
                          (gdi32.StretchBlt, [H] + [INT] * 4 + [H] + [INT] * 4 + [wintypes.DWORD], INT)):
        fn.argtypes, fn.restype = args, res
    with real_pixels():
        left, top, w, h = box or (0, 0, user32.GetSystemMetrics(0), user32.GetSystemMetrics(1))
        f = min(1.0, max_side / max(w, h, 1)) if max_side else 1.0
        bw, bh = max(1, round(w * f)), max(1, round(h * f))
        screen = user32.GetDC(None)
        memory, bitmap = gdi32.CreateCompatibleDC(screen), gdi32.CreateCompatibleBitmap(screen, bw, bh)
        old = gdi32.SelectObject(memory, bitmap)
        try:
            gdi32.SetStretchBltMode(memory, 4)  # HALFTONE: sauber verkleinern
            gdi32.SetBrushOrgEx(memory, 0, 0, None)
            ok = gdi32.StretchBlt(memory, 0, 0, bw, bh, screen, left, top, w, h, 0x00CC0020 | 0x40000000)
            gdi32.SelectObject(memory, old)  # sonst darf sie niemand lesen
            if not ok:  # SRCCOPY | CAPTUREBLT
                raise OSError("Das Bildschirmfoto konnte nicht aufgenommen werden.")
            save_bitmap(bitmap, target)
        finally:
            gdi32.SelectObject(memory, old)
            gdi32.DeleteObject(bitmap)
            gdi32.DeleteDC(memory)
            user32.ReleaseDC(None, screen)
    return bw, bh
