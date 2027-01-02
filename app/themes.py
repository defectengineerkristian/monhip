"""Farbschemata (Designs) für Monhip – ein neues Design ist ein weiterer Eintrag in THEMES mit denselben Schlüsseln."""

import functools
import math
import sys
import tkinter as tk
from tkinter import ttk

import icons
import plattform
from icons import png

# Schrift der Oberfläche für alle Teile (FAMILY); unter Linux die des Desktops
FAMILY = plattform.UI_FONT
FONT = (FAMILY, 9)

THEMES = {
    "dark": {
        "label": "Night",
        "dark": True,
        "bg": "#262624",          # Hauptfläche / Chat
        "sidebar": "#1f1e1d",     # Chatliste links
        "side_sel": "#383733",    # ausgewählter Chat
        "side_hover": "#2b2a28",
        "surface": "#30302e",     # Eingabefelder, Listen
        "raised": "#3b3a36",      # Knöpfe, Reiter, Scrollbalken
        "hover": "#4a4843",
        "border": "#45433e",
        "fg": "#ece9e1",
        "muted": "#9d998e",
        "accent": "#d97757",
        "accent_hover": "#e3896a",
        "accent_fg": "#1f1e1d",
        "select_bg": "#5e3b2d",
        "select_fg": "#ffffff",
        # Chatverlauf (chatview.py)
        "chat": {
            "fg": "#ece9e1", "muted": "#9d998e", "accent": "#e3896a",
            "bubble": "#b65f3f", "bubble_fg": "#fff8f3",
            "code_bg": "#1e1d1b", "code_hdr": "#2d2c29", "code_fg": "#e6e2d8",
            "think_bg": "#2c2b28", "think_fg": "#aaa69b", "link": "#ec9f80", "rule": "#45433e",
            "error": "#ff7b72", "ok": "#7ec699", "warn": "#e8a75a",
            "kw": "#cc99cd", "str": "#9fd28a", "com": "#7d7a72", "num": "#f0a45d",
            # Namensfarben der Teilnehmer im Gruppenchat (Teamwork)
            "people": ["#e3896a", "#7ec699", "#8fb4f0", "#d7a0e8", "#e8c46a", "#6fd1d1"],
        },
        # Eingabe, Kopfzeile und Knöpfe im Chat (_style_look, chatlayout.py); Paare: Fläche und Rand bzw. Verlauf
        "look": {
            "send": ("#d0704a", "#b3573a"), "send_focus": "#8a3f25", "glyph": "#fff8f3",
            "focus": "#d97757", "label": "#e3896a",
            "composer": "#57544d", "hover": ("#363531", "#57544d"), "pressed": "#45433e",
            "selected": ("#45403a", "#ece9e1"), "dots": "#d97757",
            "tip": ("#3b3a36", "#ece9e1"),
        },
    },
    "day": {  # wie „Night“, nur hell: warmes Hellgrau statt Weiß, damit es nicht blendet
        "label": "Day",
        "dark": False,
        "bg": "#dddad4", "sidebar": "#d2cec7", "side_sel": "#c3beb5", "side_hover": "#cac5bd",
        "surface": "#eae8e3", "raised": "#cfcbc3", "hover": "#c3beb5", "border": "#b8b2a8",
        "fg": "#2a2826", "muted": "#4d4944", "accent": "#994411", "accent_hover": "#83390d",
        "accent_fg": "#fff8f3", "select_bg": "#e4bfa0", "select_fg": "#2a2826",
        "chat": {
            "fg": "#2a2826", "muted": "#4d4944", "accent": "#8a3c0e",
            "bubble": "#ae5829", "bubble_fg": "#fff8f3",
            "code_bg": "#e8e5e0", "code_hdr": "#cecac2", "code_fg": "#2c2a27",
            "think_bg": "#d4d0c9", "think_fg": "#494540", "link": "#8a3c0e", "rule": "#b8b2a8",
            "error": "#9c1f27", "ok": "#235d38", "warn": "#704308",
            "kw": "#74327f", "str": "#25592b", "com": "#58534c", "num": "#80390b",
            "people": ["#8a3c0e", "#235d38", "#2b5797", "#74327f", "#704308", "#155e63"],
        },
        "look": {
            "send": ("#cb6b39", "#ae5829"), "send_focus": "#7a3410", "glyph": "#fff8f3",
            "focus": "#994411", "label": "#83390d",
            "composer": "#a19b91", "hover": ("#dcd9d2", "#b0aaa0"), "pressed": "#cfcbc3",
            "selected": ("#bbb5ab", "#2a2826"), "dots": "#b5602f",
            "tip": ("#3b3a36", "#ece9e1"),
        },
    },
    "mint": {  # fast schwarzes Blaugrau mit Mintgrün
        "label": "Mint",
        "dark": True,
        "bg": "#0d1016", "sidebar": "#090c11", "side_sel": "#222a33", "side_hover": "#141a22",
        "surface": "#181d26", "raised": "#222a35", "hover": "#2f3946", "border": "#2a313c",
        "fg": "#f5f7fb", "muted": "#a3aebe", "accent": "#6aefd0", "accent_hover": "#83ffdb",
        "accent_fg": "#08261f", "select_bg": "#1d4a41", "select_fg": "#ffffff",
        "chat": {
            "fg": "#f5f7fb", "muted": "#a3aebe", "accent": "#71f3c9",
            "bubble": "#1b5a4d", "bubble_fg": "#effffa",
            "code_bg": "#161b23", "code_hdr": "#212833", "code_fg": "#e1e7f0",
            "think_bg": "#131821", "think_fg": "#aeb8c7", "link": "#8ff5dc", "rule": "#2a313c",
            "error": "#ff949d", "ok": "#6aefd0", "warn": "#ffcb78",
            "kw": "#c8a8f5", "str": "#9be8a8", "com": "#7f8b9e", "num": "#ffb27d",
            "people": ["#71f3c9", "#ffcb78", "#8fb8ff", "#dda6f2", "#ff949d", "#7fd6f5"],
        },
        "look": {
            "send": ("#83ffdb", "#59ebc2"), "send_focus": "#2c9c80", "glyph": "#08261f",
            "focus": "#6aefd0", "label": "#71f3c9",
            "composer": "#3a4553", "hover": ("#212833", "#3a4553"), "pressed": "#2a313c",
            "selected": ("#2b3542", "#f5f7fb"), "dots": "#6aefd0",
            "tip": ("#222a35", "#f5f7fb"),
        },
    },
}

# Frühere Designs (config.json) → heutiges
OLD_KEYS = {"system": "day", "light": "day", "ai": "day"}


def start_key(chosen: str) -> str:
    """Design beim Start: das selbst gewählte (config.json); ohne eigene Wahl hell oder dunkel wie das System."""
    return chosen or ("day" if plattform.system_dark() is False else "dark")


def label_to_key(label: str) -> str:
    return next((k for k, t in THEMES.items() if t["label"] == label), "dark")


def rgb(hex_color: str) -> tuple[int, int, int]:
    return tuple(int(hex_color[i:i + 2], 16) for i in (1, 3, 5))


def mix(a: tuple, b: tuple, t: float) -> tuple:
    return tuple(round(x + (y - x) * t) for x, y in zip(a, b))


def mix_hex(a: str, b: str, t: float) -> str:
    """Mischt zwei Farben #RRGGBB (t=0 → a, t=1 → b)."""
    return "#%02x%02x%02x" % mix(rgb(a), rgb(b), max(0.0, min(1.0, t)))


def _draw_checkbox(img: tk.PhotoImage, size: int, bg: str, border: str, fill: str, mark: str | None):
    """Kästchen mit runden Ecken, ggf. mit Haken."""
    bg_c, border_c, fill_c = rgb(bg), rgb(border), rgb(fill)
    mark_c = rgb(mark) if mark else None
    c, half, r, bw = size / 2, size / 2 - 0.5, size * 0.2, max(1.0, size / 14)
    pts = [(0.26 * size, 0.52 * size), (0.43 * size, 0.69 * size), (0.75 * size, 0.33 * size)]
    stroke = max(1.6, size * 0.13)

    def seg_dist(px, py, a, b):
        ax, ay = a
        bx, by = b
        dx, dy = bx - ax, by - ay
        t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
        return ((px - ax - t * dx) ** 2 + (py - ay - t * dy) ** 2) ** 0.5

    rows = []
    for y in range(size):
        row = []
        for x in range(size):
            px, py = x + 0.5, y + 0.5
            qx, qy = abs(px - c) - (half - r), abs(py - c) - (half - r)
            d = (max(qx, 0) ** 2 + max(qy, 0) ** 2) ** 0.5 + min(max(qx, qy), 0) - r
            col = mix(bg_c, border_c, max(0.0, min(1.0, 0.5 - d)))
            col = mix(col, fill_c, max(0.0, min(1.0, 0.5 - (d + bw))))
            if mark_c:
                dist = min(seg_dist(px, py, pts[0], pts[1]), seg_dist(px, py, pts[1], pts[2]))
                col = mix(col, mark_c, max(0.0, min(1.0, stroke / 2 + 0.5 - dist)))
            row.append("#%02x%02x%02x" % col)
        rows.append("{" + " ".join(row) + "}")
    img.put(" ".join(rows), to=(0, 0))


def _draw_radio(img: tk.PhotoImage, size: int, bg: str, border: str, fill: str, dot: str | None):
    """Runder Auswahlknopf, ggf. mit Punkt."""
    bg_c, border_c, fill_c = rgb(bg), rgb(border), rgb(fill)
    dot_c = rgb(dot) if dot else None
    c, r, bw, rd = size / 2, size / 2 - 0.5, max(1.0, size / 14), size * 0.2
    rows = []
    for y in range(size):
        row = []
        for x in range(size):
            d = ((x + 0.5 - c) ** 2 + (y + 0.5 - c) ** 2) ** 0.5
            col = mix(bg_c, border_c, max(0.0, min(1.0, r - d + 0.5)))
            col = mix(col, fill_c, max(0.0, min(1.0, r - bw - d + 0.5)))
            if dot_c:
                col = mix(col, dot_c, max(0.0, min(1.0, rd - d + 0.5)))
            row.append("#%02x%02x%02x" % col)
        rows.append("{" + " ".join(row) + "}")
    img.put(" ".join(rows), to=(0, 0))


def pixels(w: int, h: int, color) -> list[bytes]:
    """Bildzeilen aus color(x, y) -> (r, g, b), abgefragt in den Pixelmitten."""
    return [bytes(c for x in range(w) for c in color(x + 0.5, y + 0.5)) for y in range(h)]


@functools.lru_cache(maxsize=None)
def _round_cover(r: int, bw: float) -> tuple:
    """Abdeckung je Pixel des kleinen Bildes (2r + 3 im Quadrat) als (außen, innen)."""
    k = r + 1
    half = k + 0.5  # kleines Bild: 2k + 1 Pixel, Spalte/Zeile k ist die gerade Mitte

    def cover(x, y):
        qx, qy = abs(x - half) - (half - r), abs(y - half) - (half - r)
        d = math.hypot(max(qx, 0), max(qy, 0)) + min(max(qx, qy), 0) - r
        outer = max(0.0, min(1.0, 0.5 - d))
        return outer, (max(0.0, min(1.0, 0.5 - (d + bw))) if outer else 0.0)

    return tuple(tuple(cover(x + 0.5, y + 0.5) for x in range(2 * k + 1)) for y in range(2 * k + 1))


@functools.lru_cache(maxsize=256)
def _rounded_png(r: int, mid: int, fill: str, border: str, under: str, bw: float, wide: int | None = None) -> str:
    """Rechteck mit runden, geglätteten Ecken auf der Farbe under – Vorlage für ein 9-Teile-Bildelement (Rand r + 1).
    Undurchsichtig, weil Tk halbtransparente Bilder unter Windows bei jedem Zeichnen neu mischt; breite Mitte (mid ×
    wide), weil ttk sie kachelt statt dehnt. Zwischengespeichert."""
    wide = wide or mid
    fill_c, border_c, under_c = rgb(fill), rgb(border), rgb(under)
    k = r + 1
    shades: dict = {}

    def shade(cover) -> bytes:
        outer, inner = cover
        if not outer:
            return bytes(under_c)
        return bytes(mix(under_c, mix(border_c, fill_c, inner / outer), outer))

    small = [b"".join(shades.get(c) or shades.setdefault(c, shade(c)) for c in row) for row in _round_cover(r, bw)]
    rows = [row[:3 * k] + row[3 * k:3 * k + 3] * wide + row[3 * k + 3:] for row in small]
    rows = rows[:k] + rows[k:k + 1] * mid + rows[k + 1:]
    return png(2 * k + wide, 2 * k + mid, rows)


@functools.lru_cache(maxsize=32)
def _corner_png(r: int, cx: int, cy: int, under: str) -> str:
    """Was außerhalb einer runden Ecke liegt (Mittelpunkt cx, cy), in der Farbe under, sonst durchsichtig."""
    color = rgb(under)
    return png(r, r, pixels(r, r, lambda x, y: color + (
        round(255 * max(0.0, min(1.0, math.hypot(x - cx, y - cy) - r + 0.5))),)), alpha=True)


@functools.lru_cache(maxsize=64)
def _chevron_png(w: int, h: int, x0: float, y0: float, aw: float, ah: float, color: str, under: str,
                 stroke: float) -> str:
    """Pfeil „⌄“ (Aufklappen) auf der Farbe under."""
    col, under_c = rgb(color), rgb(under)
    pts = ((x0, y0), (x0 + aw / 2, y0 + ah), (x0 + aw, y0))

    def dist(px, py, a, b):
        dx, dy = b[0] - a[0], b[1] - a[1]
        t = max(0.0, min(1.0, ((px - a[0]) * dx + (py - a[1]) * dy) / (dx * dx + dy * dy)))
        return math.hypot(px - a[0] - t * dx, py - a[1] - t * dy)

    def color(x, y):
        d = min(dist(x, y, pts[0], pts[1]), dist(x, y, pts[1], pts[2]))
        return mix(under_c, col, max(0.0, min(1.0, stroke / 2 + 0.5 - d)))

    return png(w, h, pixels(w, h, color))


def _colorref(hex_color: str) -> int:
    """#RRGGBB -> Windows COLORREF (0x00BBGGRR)."""
    r, g, b = (int(hex_color[i:i + 2], 16) for i in (1, 3, 5))
    return r | (g << 8) | (b << 16)


def _frame_hwnd(win: tk.Misc) -> int:
    """Fenstergriff des äußeren Windows-Rahmens (mit Titelleiste) – gibt es erst, wenn das Fenster einmal angezeigt
    wurde."""
    try:
        return int(win.wm_frame(), 16)
    except (tk.TclError, ValueError):
        import ctypes
        return ctypes.windll.user32.GetParent(win.winfo_id())


def set_titlebar(win: tk.Misc, pal: dict):
    """Färbt die Windows-Titelleiste passend (Windows 11; Windows 10 nur hell/dunkel); wirkt nur bei angezeigten
    Fenstern, daher auch bei <Map>."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        hwnd = _frame_hwnd(win)
        if not hwnd:
            return
        dwm = ctypes.windll.dwmapi
        dark = ctypes.c_int(1 if pal["dark"] else 0)
        if dwm.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(dark), ctypes.sizeof(dark)) != 0:
            dwm.DwmSetWindowAttribute(hwnd, 19, ctypes.byref(dark), ctypes.sizeof(dark))
        caption = ctypes.c_uint(_colorref(pal["bg"]))
        text = ctypes.c_uint(_colorref(pal["fg"]))
        dwm.DwmSetWindowAttribute(hwnd, 35, ctypes.byref(caption), ctypes.sizeof(caption))
        dwm.DwmSetWindowAttribute(hwnd, 36, ctypes.byref(text), ctypes.sizeof(text))
        # Rahmen neu zeichnen lassen (SWP_NOSIZE|NOMOVE|NOZORDER|FRAMECHANGED)
        ctypes.windll.user32.SetWindowPos(hwnd, 0, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0004 | 0x0020)
    except Exception:
        pass


_resize_redraw_off = False


def no_resize_redraw(win: tk.Misc):
    """Windows zeichnet Tk-Fenster bei jeder Größenänderung komplett neu (Klassen „TkTopLevel“ und „TkChild“ mit
    CS_HREDRAW|CS_VREDRAW), obwohl Tk Geändertes selbst neu zeichnet – ohne die Stile ist Ziehen am Fensterrand
    3–4-mal so schnell. Gilt für die Klasse, einmal genügt."""
    global _resize_redraw_off
    if _resize_redraw_off or sys.platform != "win32":
        return
    try:
        import ctypes
        user32 = ctypes.windll.user32
        user32.GetClassLongPtrW.restype = ctypes.c_size_t
        user32.GetClassLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int]
        user32.SetClassLongPtrW.restype = ctypes.c_size_t
        user32.SetClassLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_size_t]
        user32.GetClassNameW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
        name = ctypes.create_unicode_buffer(32)
        for hwnd in (_frame_hwnd(win), win.winfo_id()):
            user32.GetClassNameW(hwnd, name, 32)
            if name.value in ("TkTopLevel", "TkChild"):  # nur Tks eigene Klassen (GCL_STYLE = -26, ~CS_H/VREDRAW)
                user32.SetClassLongPtrW(hwnd, -26, user32.GetClassLongPtrW(hwnd, -26) & ~0x3)
        _resize_redraw_off = True
    except Exception:
        pass


def hover_row(tree: ttk.Treeview, item: str, on: bool):
    """Listenzeile unter der Maus hervorheben: die Farbe über das Tag „hover“, die runden Ecken über einen zugeklappten
    Untereintrag – einen Zustand „unter der Maus“ kennt ttk für Zeilen nicht, aber „hat Untereinträge“."""
    tags = [t for t in tree.item(item, "tags") if t != "hover"]
    tree.item(item, tags=tags + ["hover"] if on else tags, open=False)
    tree.delete(*tree.get_children(item))
    if on:
        tree.insert(item, tk.END)


def fade(win: tk.Misc, start: float, end: float, ms: int = 140, done=None):
    """Fenster weich ein- bzw. ausblenden."""
    steps = max(1, ms // 16)

    def step(i: int):
        try:
            if not win.winfo_exists():
                return
            t = i / steps
            t = 1 - (1 - t) ** 3
            win.attributes("-alpha", start + (end - start) * t)
        except tk.TclError:
            return
        if i < steps:
            win.after(16, step, i + 1)
        elif done:
            done()

    step(1)


class ThemeManager:
    """Wendet ein Design auf alle ttk-Widgets und die registrierten klassischen tk-Widgets an."""

    def __init__(self, root: tk.Tk):
        self.root = root
        self.style = ttk.Style(root)
        self.key = "dark"
        self.reduce_motion = False
        self.pal: dict = THEMES[self.key]
        self._texts: list[tk.Text] = []
        self._lists: list[tk.Listbox] = []
        self._combos: list[ttk.Combobox] = []
        self._menus: list = []  # widgets.PopupMenu
        self._windows: list[tk.Misc] = [root]
        self._fields: list[ttk.Frame] = []
        self._frames: list[tk.Frame] = []
        self._roles: dict[str, str] = {}
        # Häkchen-Bilder, mitwachsend mit der Windows-Skalierung
        self._check_size = max(13, round(10.5 * float(root.tk.call("tk", "scaling"))))
        self._img_off = tk.PhotoImage(master=root, width=self._check_size, height=self._check_size)
        self._img_on = tk.PhotoImage(master=root, width=self._check_size, height=self._check_size)
        self._radio_off = tk.PhotoImage(master=root, width=self._check_size, height=self._check_size)
        self._radio_on = tk.PhotoImage(master=root, width=self._check_size, height=self._check_size)
        self._check_element = False
        # Abgerundete Bildelemente – beim Designwechsel neu gemalt
        self.scale = max(1.0, float(root.tk.call("tk", "scaling")) / 1.333)
        self._images: dict[str, tk.PhotoImage] = {}
        self._image_data: dict[str, str] = {}  # zuletzt gemalte Daten je Bild (gleiche: nicht neu einlesen)
        self._elements: set[str] = set()
        icons.setup(root, self.scale)

    # ------------------------------------------------------------ Registrierung

    def register_text(self, w: tk.Text, role: str = "field"):
        """role "field": Eingabefeld mit Rahmen, "plain": randlos (Chatverlauf), "inner": randlos in einem runden
        Rahmen."""
        self._roles[str(w)] = role
        self._texts.append(w)
        self._style_text(w)
        return w

    def register_menu(self, m):
        """widgets.PopupMenu: bekommt die Palette über set_palette."""
        self._menus.append(m)
        m.set_palette(self.pal)
        return m

    def register_list(self, w: tk.Listbox):
        self._lists.append(w)
        self._style_list(w)
        return w

    def register_combo(self, cb: ttk.Combobox):
        self._combos.append(cb)
        self._style_combo(cb)
        return cb

    def register_field(self, frame: ttk.Frame, w: tk.Text):
        """Textfeld mit runden Ecken: frame („Input.TFrame“) zeichnet Fläche und Rand, w liegt randlos darin."""
        frame.bind("<Button-1>", lambda e: w.focus_set())
        self._fields.append(frame)
        self.register_text(w, role="inner")
        self._style_field(frame)
        return w

    def register_frame(self, f: tk.Frame):
        """Schlichter tk.Frame in Hintergrundfarbe für große, verdeckte Behälter (ein ttk.Frame malt bei jeder
        Größenänderung seine ganze Fläche neu)."""
        self._frames.append(f)
        f.configure(background=self.pal["bg"])
        return f

    def register_window(self, win: tk.Toplevel):
        self._windows.append(win)
        self._style_window(win)
        return win

    def present(self, win: tk.Misc, geometry: str | None = None, fade_ms: int = 140):
        """Fenster sauber zeigen: unsichtbar platzieren, Titelleiste einfärben, weich einblenden."""
        try:
            win.attributes("-alpha", 0.0)
        except tk.TclError:
            pass
        if geometry:
            win.geometry(geometry)
        win.deiconify()
        win.lift()  # nötig: versteckt angelegte Fenster erscheinen unter Windows sonst nicht
        win.update_idletasks()      # jetzt existiert der Windows-Rahmen …
        set_titlebar(win, self.pal)  # … und die Farbe greift
        no_resize_redraw(win)
        fade(win, 0.0, 1.0, 0 if self.reduce_motion else fade_ms)

    # ------------------------------------------------------------ Anwenden

    def apply(self, key: str) -> dict:
        """Design anwenden. Frühere Schlüssel (OLD_KEYS) und unbekannte (→ „dark“) sind erlaubt."""
        key = OLD_KEYS.get(key, key)
        self.key = key if key in THEMES else "dark"
        p = self.pal = THEMES[self.key]
        c = p["chat"]
        self._style_ttk(p)
        self._style_look(p["look"])
        # Icons: Abstand zum Text und Farben des Designs (die Icon-Bilder werden neu gemalt)
        self.style.configure(".", space=round(7 * self.scale))
        icons.retint({**{k: p[k] for k in ("fg", "muted", "accent", "accent_fg")},
                      **{k: c[k] for k in ("ok", "error", "warn")}})
        for lst, fn in ((self._texts, self._style_text), (self._lists, self._style_list),
                        (self._combos, self._style_combo), (self._menus, lambda m: m.set_palette(p)),
                        (self._windows, self._style_window), (self._fields, self._style_field),
                        (self._frames, lambda f: f.configure(background=p["bg"]))):
            lst[:] = [w for w in lst if self._alive(w)]
            for w in lst:
                fn(w)
        return p

    @staticmethod
    def _alive(w) -> bool:
        try:
            return bool(w.winfo_exists())
        except tk.TclError:
            return False

    def _style_window(self, win):
        win.configure(background=self.pal["bg"])
        if not getattr(win, "_titlebar_hook", False):
            # bei jedem Erscheinen die Titelleiste färben – vorher gibt es sie nicht
            win.bind("<Map>", lambda e, w=win: set_titlebar(w, self.pal) if e.widget is w else None, add="+")
            win._titlebar_hook = True
        if win.winfo_ismapped():
            set_titlebar(win, self.pal)

    def _style_text(self, w: tk.Text):
        p = self.pal
        role = self._roles.get(str(w))
        w.configure(background=p["bg"] if role == "plain" else p["surface"], foreground=p["fg"],
                    insertbackground=p["fg"], selectbackground=p["select_bg"], selectforeground=p["select_fg"],
                    highlightthickness=1 if role == "field" else 0, highlightbackground=p["border"],
                    highlightcolor=p["accent"], borderwidth=0, relief=tk.FLAT)

    def _style_field(self, frame: ttk.Frame):
        # Abstand zum runden Rand, damit das eckige Textfeld nicht über die Ecken ragt
        frame.configure(padding=round(5 * self.scale))

    def _style_list(self, w: tk.Listbox):
        p = self.pal
        w.configure(background=p["surface"], foreground=p["fg"], selectbackground=p["select_bg"],
                    selectforeground=p["select_fg"], highlightthickness=1, highlightbackground=p["border"],
                    highlightcolor=p["accent"], borderwidth=0, relief=tk.FLAT)

    def _style_combo(self, cb: ttk.Combobox):
        """Die Aufklappliste einer Combobox ist ein klassisches tk-Widget und braucht eigene Farben."""
        try:
            popdown = cb.tk.eval(f"ttk::combobox::PopdownWindow {cb}")
            lb = f"{popdown}.f.l"
            p = self.pal
            cb.tk.call(lb, "configure", "-background", p["surface"], "-foreground", p["fg"],
                       "-selectbackground", p["select_bg"], "-selectforeground", p["select_fg"], "-font", FONT)
        except tk.TclError:
            pass

    def _image(self, name: str, data: str) -> tk.PhotoImage:
        """Bild anlegen bzw. neu malen – die Elemente behalten so dasselbe Bild über Designwechsel hinweg."""
        img = self._images.get(name)
        if img is None:
            img = self._images[name] = tk.PhotoImage(master=self.root, data=data, format="png")
        elif self._image_data.get(name) != data:
            img.configure(data=data, format="png")
        self._image_data[name] = data
        return img

    def _round(self, element: str, r: float, under: str, looks: list, padding=1, mid: int = 64, wide: int = 512):
        """Abgerundetes, mitwachsendes Bildelement. under = Farbe hinter den Ecken; looks = [(zustand, füllung, rand),
        …], der erste passende Zustand gewinnt, der letzte (None) ist normal. Breite Mitte (wide): weniger Kacheln."""
        r = max(2, round(r * self.scale))
        bw = max(1, round(self.scale))
        imgs = [(state, self._image(f"{element}:{i}", _rounded_png(r, mid, fill, border, under, bw, wide=wide)))
                for i, (state, fill, border) in enumerate(looks)]
        if element not in self._elements:
            # width/height: Mindestgröße (sonst wäre jeder Knopf so groß wie das Bild)
            self.style.element_create(element, "image", imgs[-1][1], *imgs[:-1], border=r + 1, padding=padding,
                                      sticky="nsew", width=2 * r + 3, height=2 * r + 3)
            self._elements.add(element)

    def _round_button(self, style: str, element: str, r: float, under: str, looks: list, mid: int = 64,
                      wide: int = 512):
        """Knopf-Stil mit runden Ecken (die Fläche malt das Bild, Hintergrund-Optionen spielen keine Rolle)."""
        self._round(element, r, under, looks, mid=mid, wide=wide)
        self.style.layout(style, [(element, {"sticky": "nswe", "children": [
            ("Button.padding", {"sticky": "nswe", "children": [
                ("Button.label", {"sticky": "nswe"})]})]})])

    def _round_rows(self, style: str, r: float, under: str):
        """Listenzeilen mit runden Ecken: Tk malt jede Zeile eckig in ihrer Farbe, darüber liegen vier Ecken in der
        Farbe dahinter – nur bei gewählten Zeilen und der unter der Maus (hover_row; „user2“: ohne Untereinträge)."""
        r = max(2, round(r * self.scale))
        corners = {"nw": (r, r), "ne": (0, r), "sw": (r, 0), "se": (0, 0)}
        for side, center in corners.items():
            element = f"MS.Row.{side}"
            img = self._image(element, _corner_png(r, *center, under))
            if element not in self._elements:
                # Gelöscht behält das Grundbild seine Größe, und Tk zeichnet an seiner Stelle nichts: Bilder in jeder
                # Zeile machten die Liste beim Darüberfahren dreimal so langsam.
                blank = tk.PhotoImage(master=self.root, width=r, height=r)
                self.style.element_create(element, "image", blank, ("selected", img), ("!user2", img), sticky=side,
                                          width=r, height=r)
                self.root.tk.call("image", "delete", blank.name)
                self._elements.add(element)
        self.style.configure(f"{style}.Row", padding=(0, max(1, round(self.scale))))  # Luft zwischen den Zeilen
        self.style.layout(f"{style}.Row", [("Treeitem.padding", {"sticky": "nswe", "children": [
            ("Treeitem.row", {"sticky": "nswe"}), *((f"MS.Row.{side}", {"sticky": side}) for side in corners)]})])

    def _style_look(self, look: dict):
        """Stile für Kopfzeile, Eingabe und die Knöpfe unter den Antworten."""
        s, p = self.style, self.pal
        paper, ink, focus = p["surface"], p["fg"], look["focus"]
        hover, hover_line = look["hover"]
        self._round("MS.Composer.field", 20, p["bg"], [(None, paper, look["composer"])])
        s.layout("Composer.TFrame", [("MS.Composer.field", {"sticky": "nswe"})])
        s.configure("Composer.TFrame", background=paper)
        self._round("MS.Composer.thumb", 4, paper, [
            ("pressed", look["composer"], look["composer"]), ("active", look["composer"], look["composer"]),
            (None, p["hover"], p["hover"])], padding=0, mid=32, wide=4)
        s.layout("Composer.Vertical.TScrollbar", [("Vertical.Scrollbar.trough", {"sticky": "ns", "children": [
            ("MS.Composer.thumb", {"expand": "1", "sticky": "nswe"})]})])
        s.layout("Send.TButton", [("Button.padding", {"sticky": "nswe", "children": [  # nur der Kreis, ohne Kasten
            ("Button.label", {"sticky": "nswe"})]})])
        s.configure("Send.TButton", background=paper, foreground=ink, padding=3, font=FONT)
        for name, under, fill, border, radius, pad in [
                ("Tool", paper, paper, paper, 12, (7, 6)),
                ("Header", p["bg"], p["bg"], p["bg"], 9, (7, 6)),
                ("Load", p["bg"], paper, p["border"], 10, (12, 6)),
                ("Answer", paper, paper, p["border"], 10, (12, 7)),
                ("Reply", p["bg"], paper, p["border"], 13, (10, 4))]:
            self._round_button(name + ".TButton", f"MS.{name}.border", radius, under, [
                ("focus", hover, focus), ("pressed", look["pressed"], focus),
                ("active", hover, hover_line), (None, fill, border)], mid=32, wide=128)
            s.configure(name + ".TButton", padding=pad, foreground=ink, font=FONT)
        self._round_button("Level.TButton", "MS.Level.border", 13, paper, [
            ("pressed", look["pressed"], hover_line), ("selected", hover, hover_line), ("focus", hover, focus),
            ("active", hover, hover_line), (None, paper, p["border"])], mid=32, wide=128)
        s.configure("Level.TButton", padding=(9, 3), foreground=p["muted"], font=FONT)
        s.map("Level.TButton", foreground=[("selected", ink), ("active", ink)])
        self._round_button("Meter.TButton", "MS.Meter.border", 10, p["bg"], [  # Kontextanzeige: in Ruhe nur Text
            ("pressed", look["pressed"], hover_line), ("selected", hover, hover_line), ("focus", hover, focus),
            ("active", hover, hover_line), (None, p["bg"], p["bg"])], mid=32, wide=128)
        s.configure("Meter.TButton", padding=(8, 1), foreground=p["muted"], font=(FAMILY, 8))
        s.map("Meter.TButton", foreground=[("selected", ink), ("active", ink)])
        s.configure("Load.TButton", foreground=look["label"], font=(FAMILY, 9, "bold"))
        s.configure("Reply.TButton", foreground=p["muted"])
        s.configure("Answer.TButton", anchor="w", font=(FAMILY, 10))
        s.configure("Question.TLabel", background=paper, foreground=ink, font=(FAMILY, 11))
        s.configure("QuestionHint.TLabel", background=paper, foreground=p["muted"], font=(FAMILY, 9))

    def _style_ttk(self, p: dict):
        s = self.style
        if "monhip" not in s.theme_names():
            s.theme_create("monhip", parent="clam")
        s.theme_use("monhip")
        flat = dict(lightcolor=p["bg"], darkcolor=p["bg"], bordercolor=p["border"])

        s.configure(".", background=p["bg"], foreground=p["fg"], fieldbackground=p["surface"],
                    troughcolor=p["surface"], focuscolor=p["accent"], selectbackground=p["select_bg"],
                    selectforeground=p["select_fg"], insertcolor=p["fg"], arrowcolor=p["muted"],
                    font=FONT, **flat)
        s.map(".", background=[("disabled", p["bg"])], foreground=[("disabled", p["muted"])],
              selectbackground=[], selectforeground=[])

        s.configure("TFrame", background=p["bg"])
        s.configure("TLabel", background=p["bg"], foreground=p["fg"])
        s.configure("Muted.TLabel", foreground=p["muted"])

        # Knöpfe mit runden Ecken (Bildelemente, Ecken in der Farbe dahinter)
        s.configure("TButton", foreground=p["fg"], padding=(10, 3), anchor="center")
        s.map("TButton", foreground=[("disabled", p["muted"])])
        self._round_button("TButton", "MS.Button.border", 7, p["bg"], [
            ("disabled", p["bg"], p["border"]), ("pressed", p["border"], p["border"]),
            ("active", p["hover"], p["hover"]), ("focus", p["raised"], p["accent"]),
            (None, p["raised"], p["border"])])
        s.configure("Accent.TButton", foreground=p["accent_fg"], font=(FONT[0], 9, "bold"))
        s.map("Accent.TButton", foreground=[("disabled", p["muted"])])
        self._round_button("Accent.TButton", "MS.Accent.border", 7, p["bg"], [
            ("disabled", p["raised"], p["raised"]), ("pressed", p["accent_hover"], p["accent_hover"]),
            ("active", p["accent_hover"], p["accent_hover"]), (None, p["accent"], p["accent"])])

        # Eingabefelder und Auswahllisten: gemeinsamer runder Rahmen, Rand beim Darüberfahren heller
        self._round("MS.Field.field", 7, p["bg"], [
            ("disabled", p["bg"], p["border"]), ("focus", p["surface"], p["accent"]),
            ("hover", p["surface"], mix_hex(p["border"], p["muted"], 0.45)), (None, p["surface"], p["border"])])
        s.configure("TEntry", foreground=p["fg"], insertcolor=p["fg"], padding=(5, 2))
        s.layout("TEntry", [("MS.Field.field", {"sticky": "nswe", "children": [
            ("Entry.padding", {"sticky": "nswe", "children": [
                ("Entry.textarea", {"sticky": "nswe"})]})]})])
        # Pfeil „⌄“ statt des eckigen Pfeilknopfs
        k = self.scale
        aw, ah, left, right = 9 * k, 4.5 * k, 4 * k, 9 * k
        w, h = round(aw + left + right), round(ah + 6 * k)
        arrows = [self._image(f"MS.Combobox.downarrow:{i}",
                              _chevron_png(w, h, left, 3 * k, aw, ah, color, under, 1.4 * k))
                  for i, (color, under) in enumerate(((mix_hex(p["muted"], p["bg"], 0.4), p["bg"]),
                                                      (p["muted"], p["surface"])))]
        if "MS.Combobox.downarrow" not in self._elements:
            s.element_create("MS.Combobox.downarrow", "image", arrows[1], ("disabled", arrows[0]), sticky="")
            self._elements.add("MS.Combobox.downarrow")
        s.configure("TCombobox", foreground=p["fg"], padding=(8, 6))
        s.layout("TCombobox", [("MS.Field.field", {"sticky": "nswe", "children": [
            ("MS.Combobox.downarrow", {"side": "right", "sticky": ""}),
            ("Combobox.padding", {"expand": "1", "sticky": "nswe", "children": [
                ("Combobox.textarea", {"sticky": "nswe"})]})]})])
        s.map("TCombobox", fieldbackground=[("readonly", p["surface"])], foreground=[("readonly", p["fg"])],
              selectbackground=[("readonly", p["surface"])], selectforeground=[("readonly", p["fg"])])
        s.configure("ComboboxPopdownFrame", background=p["surface"], bordercolor=p["border"],
                    relief="solid", borderwidth=1)
        # Großes Eingabefeld in „Medien“ (Rahmen um ein tk.Text, siehe register_field)
        self._round("MS.Input.field", 12, p["bg"], [(None, p["surface"], p["border"])])
        s.layout("Input.TFrame", [("MS.Input.field", {"sticky": "nswe"})])

        # Häkchen (eigene Grafik statt des Kreuzes von "clam")
        n = self._check_size
        off_border = "#%02x%02x%02x" % mix(rgb(p["bg"]), rgb(p["muted"]), 0.6)
        _draw_checkbox(self._img_off, n, p["bg"], off_border, p["surface"], None)
        _draw_checkbox(self._img_on, n, p["bg"], p["accent"], p["accent"], p["accent_fg"])
        _draw_radio(self._radio_off, n, p["bg"], off_border, p["surface"], None)
        _draw_radio(self._radio_on, n, p["bg"], p["accent"], p["accent"], p["accent_fg"])
        if not self._check_element:
            s.element_create("MS.Checkbutton.indicator", "image", self._img_off,
                             ("selected", self._img_on), width=n + 7, sticky="w")
            s.element_create("MS.Radiobutton.indicator", "image", self._radio_off,
                             ("selected", self._radio_on), width=n + 7, sticky="w")
            self._check_element = True
        for kind in ("Checkbutton", "Radiobutton"):
            s.layout(f"T{kind}", [(f"{kind}.padding", {"sticky": "nswe", "children": [
                (f"MS.{kind}.indicator", {"side": "left", "sticky": ""}),
                (f"{kind}.focus", {"side": "left", "sticky": "w", "children": [
                    (f"{kind}.label", {"sticky": "nswe"})]})]})])
            s.configure(f"T{kind}", background=p["bg"], foreground=p["fg"], focuscolor=p["look"]["focus"], padding=2)
            s.map(f"T{kind}", background=[("active", p["bg"])], foreground=[("disabled", p["muted"])])
        s.configure("Strong.TCheckbutton", font=(FONT[0], 9, "bold"))  # Name eines eigenen Werkzeugs

        # Reiter und Trenner
        s.configure("TNotebook", background=p["bg"], bordercolor=p["border"], lightcolor=p["bg"],
                    darkcolor=p["bg"], tabmargins=(0, 2, 0, 0))
        s.configure("TNotebook.Tab", background=p["bg"], foreground=p["muted"], bordercolor=p["border"],
                    lightcolor=p["bg"], darkcolor=p["bg"], padding=(14, 5), focuscolor=p["bg"])
        s.map("TNotebook.Tab", foreground=[("selected", p["accent"]), ("active", p["fg"])],
              padding=[("selected", (14, 5))], expand=[("selected", (0, 2, 0, 0))])
        # Reiter mit runden Ecken: gewählter als Feld, beim Darüberfahren angedeutet
        self._round("MS.Tab.tab", 7, p["bg"], [("selected", p["surface"], p["border"]),
                                                ("active", p["raised"], p["raised"]), (None, p["bg"], p["bg"])],
                    padding=0, mid=16, wide=64)
        s.layout("TNotebook.Tab", [("MS.Tab.tab", {"sticky": "nswe", "children": [
            ("Notebook.padding", {"side": "top", "sticky": "nswe", "children": [
                ("Notebook.label", {"side": "top", "sticky": ""})]})]})])
        # Trennlinien in der Randfarbe (die eingebauten zeichnen eine helle Kante)
        dots = [bytes(rgb(p["border"])) * 32] * 32
        line = self._image("MS.Separator", png(32, 32, dots))
        if "MS.Separator" not in self._elements:
            thick = max(1, round(self.scale))
            s.element_create("MS.Separator", "image", line, sticky="nswe", width=thick, height=thick)
            self._elements.add("MS.Separator")
        for orient in ("Horizontal", "Vertical"):
            s.layout(f"{orient}.TSeparator", [("MS.Separator", {"sticky": "nswe"})])

        # Scrollbalken ohne Pfeile, mit rundem Griff
        thumb = [("pressed", p["hover"], p["hover"]), ("active", p["hover"], p["hover"]),
                 (None, p["raised"], p["raised"])]
        self._round("MS.Vertical.thumb", 4, p["surface"], thumb, padding=0, mid=32, wide=4)
        self._round("MS.Horizontal.thumb", 4, p["surface"], thumb, padding=0, mid=4, wide=64)
        for orient, sticky in (("Vertical", "ns"), ("Horizontal", "we")):
            s.layout(f"{orient}.TScrollbar", [(f"{orient}.Scrollbar.trough", {"sticky": sticky, "children": [
                (f"MS.{orient}.thumb", {"expand": "1", "sticky": "nswe"})]})])
        s.configure("TScrollbar", background=p["raised"], troughcolor=p["surface"], bordercolor=p["surface"],
                    lightcolor=p["raised"], darkcolor=p["raised"], arrowcolor=p["muted"], gripcount=0,
                    arrowsize=11)
        s.map("TScrollbar", background=[("pressed", p["hover"]), ("active", p["hover"])],
              lightcolor=[("pressed", p["hover"]), ("active", p["hover"])],
              darkcolor=[("pressed", p["hover"]), ("active", p["hover"])])

        s.configure("Horizontal.TProgressbar", background=p["accent"], troughcolor=p["surface"],
                    bordercolor=p["border"], lightcolor=p["accent"], darkcolor=p["accent"])
        self._round("MS.Progress.trough", 5, p["bg"], [(None, p["surface"], p["border"])], padding=1, mid=8, wide=128)
        self._round("MS.Progress.pbar", 4, p["surface"], [(None, p["accent"], p["accent"])], padding=0, mid=8,
                    wide=128)
        s.layout("Horizontal.TProgressbar", [("MS.Progress.trough", {"sticky": "nswe", "children": [
            ("MS.Progress.pbar", {"side": "left", "sticky": "ns"})]})])

        # Seitenleiste mit Chatliste
        sb = p["sidebar"]
        s.configure("Sidebar.TFrame", background=sb)
        s.configure("Sidebar.TLabel", padding=(9, 4), background=sb, foreground=p["muted"], font=(FONT[0], 8, "bold"))
        s.configure("Sidebar.TButton", foreground=p["fg"], anchor="w", padding=(10, 8), font=(FONT[0], 10))
        # „selected“: gewählter Unterbereich bleibt markiert
        self._round_button("Sidebar.TButton", "MS.Sidebar.border", 8, sb, [
            ("pressed", p["side_sel"], p["side_sel"]), ("selected", p["side_sel"], p["side_sel"]),
            ("active", p["side_hover"], p["side_hover"]), (None, sb, sb)])
        s.configure("Sidebar.Treeview", background=sb, fieldbackground=sb, foreground=p["fg"], bordercolor=sb,
                    lightcolor=sb, darkcolor=sb, rowheight=round(37 * self.scale), font=(FONT[0], 10),
                    borderwidth=0)
        selected, selected_fg = p["look"]["selected"]
        s.map("Sidebar.Treeview", background=[("selected", "focus", selected), ("selected", p["side_sel"])],
              foreground=[("selected", selected_fg)])
        s.layout("Sidebar.Treeview", [("Sidebar.Treeview.treearea", {"sticky": "nswe"})])
        s.layout("Sidebar.Treeview.Item", [("Treeitem.padding", {"sticky": "nswe", "children": [
            ("Treeitem.image", {"side": "left", "sticky": ""}),  # Icons der Teilnehmerliste (Teamwork)
            ("Treeitem.text", {"side": "left", "sticky": ""})]})])
        self._round_rows("Sidebar.Treeview", 8, sb)
        s.configure("Sidebar.Vertical.TScrollbar", background=sb, troughcolor=sb, bordercolor=sb,
                    lightcolor=sb, darkcolor=sb)
        s.configure("SidebarText.TLabel", background=sb, foreground=p["fg"], font=(FONT[0], 9))
        s.configure("SidebarMuted.TLabel", background=sb, foreground=p["muted"], font=(FONT[0], 8))
        s.configure("SidebarTitle.TLabel", background=sb, foreground=p["fg"], font=(FONT[0], 11, "bold"))
        s.configure("SidebarOk.TLabel", background=sb, foreground=p["chat"]["ok"], font=(FONT[0], 8))
        s.configure("SidebarWarn.TLabel", background=sb, foreground=p["chat"]["error"], font=(FONT[0], 8))
        s.map("Sidebar.Vertical.TScrollbar", background=[("active", p["raised"])],
              lightcolor=[("active", p["raised"])], darkcolor=[("active", p["raised"])])
        side = [("pressed", p["raised"], p["raised"]), ("active", p["raised"], p["raised"]), (None, sb, sb)]
        self._round("MS.Side.thumb", 4, sb, side, padding=0, mid=32, wide=4)
        s.layout("Sidebar.Vertical.TScrollbar", [("Vertical.Scrollbar.trough", {"sticky": "ns", "children": [
            ("MS.Side.thumb", {"expand": "1", "sticky": "nswe"})]})])

        # Kopfzeile über dem Chat
        s.configure("Top.TFrame", background=p["bg"])
        s.configure("Title.TLabel", background=p["bg"], foreground=p["fg"], font=(FONT[0], 13, "bold"))

        # Anhänge über dem Eingabefeld („Kärtchen“)
        chip = p["raised"]
        self._round("MS.Chip.field", 8, p["bg"], [(None, chip, chip)], padding=0)
        s.configure("Chip.TFrame", relief="flat", borderwidth=0)
        s.layout("Chip.TFrame", [("MS.Chip.field", {"sticky": "nswe"})])
        s.configure("Chip.TLabel", background=chip, foreground=p["fg"], font=(FONT[0], 9))
        s.configure("ChipInfo.TLabel", background=chip, foreground=p["muted"], font=(FONT[0], 8))
        s.configure("ChipError.TLabel", background=chip, foreground=p["chat"]["error"], font=(FONT[0], 8))
        s.configure("Chip.TButton", foreground=p["muted"], padding=(2, 0), width=2)
        s.map("Chip.TButton", foreground=[("active", p["fg"])])
        self._round_button("Chip.TButton", "MS.Chip.border", 5, chip, [
            ("pressed", p["border"], p["border"]), ("active", p["hover"], p["hover"]), (None, chip, chip)])
