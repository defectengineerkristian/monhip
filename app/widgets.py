"""Eigene Bedienelemente: Felder mit Scrollbalken, abgerundete Rechtecke, ModeSwitch, LevelSlider, PopupMenu,
EditMenu."""

import ctypes
import math
import os
import sys
import time
import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk

from themes import FAMILY, mix_hex

WATCH_MS = 150  # so oft prüft ein offenes Menü, ob das Programm noch vorn ist

_precise = 0    # so viele Animationen brauchen gerade den genauen Zeitgeber


def precise_timer(on: bool):
    """Genauer Zeitgeber für Animationen: Windows weckt after() sonst nur alle 15,6 ms."""
    global _precise
    if sys.platform != "win32":
        return
    before = _precise
    _precise = max(0, _precise + (1 if on else -1))
    try:
        if before == 0 and _precise == 1:
            ctypes.windll.winmm.timeBeginPeriod(1)
        elif before == 1 and _precise == 0:
            ctypes.windll.winmm.timeEndPeriod(1)
    except (AttributeError, OSError):
        pass


# X11 meldet das Mausrad unter Tk 8.6 als Taste 4 bzw. 5
WHEEL_EVENTS = ("<MouseWheel>",) if sys.platform in ("win32", "darwin") else ("<MouseWheel>", "<Button-4>", "<Button-5>")
# macOS: Taste 2 und Ctrl+Klick
RIGHT_CLICK = ("<Button-2>", "<Button-3>", "<Control-Button-1>") if sys.platform == "darwin" else ("<Button-3>",)


def bind_right_click(widget, callback, add: str | None = None):
    """Kontextmenü an widget binden."""
    for event in RIGHT_CLICK:
        widget.bind(event, callback, add)


def wheel_delta(e) -> int:
    """Mausrad-Ereignis → ±120 je Raste."""
    num = getattr(e, "num", None)
    if num == 4:
        return 120
    if num == 5:
        return -120
    return e.delta or 0


def bind_wheel(widget: tk.Misc, handler, cls: str | None = None):
    """handler an widget bzw. an die Bindeklasse cls binden."""
    for seq in WHEEL_EVENTS:
        if cls:
            widget.bind_class(cls, seq, handler)
        else:
            widget.bind(seq, handler)


def scrolled(parent, widget=tk.Text, **kw):
    """Text- oder Listenfeld mit einfärbbarem Scrollbalken → (Rahmen, Feld)."""
    frame = ttk.Frame(parent)
    w = widget(frame, **kw)
    sb = ttk.Scrollbar(frame, orient=tk.VERTICAL, command=w.yview)
    w.configure(yscrollcommand=sb.set)
    sb.pack(side=tk.RIGHT, fill=tk.Y)
    w.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
    return frame, w


def _pixel(under: str, fill: str, outline: str | None, width: int, r: int, d: float) -> str:
    """Farbe eines Eck-Pixels im Abstand d vom Mittelpunkt, ggf. mit Rand."""
    if not outline:
        return mix_hex(under, fill, r - d + 0.5)
    outer = max(0.0, min(1.0, r - d + 0.5))
    inner = max(0.0, min(1.0, r - width - d + 0.5))
    return mix_hex(under, mix_hex(outline, fill, inner / outer), outer) if outer else under


def _corners(master, cache: dict, r: int, fill: str, under: str, outline: str | None = None, width: int = 0) -> list:
    """Kantengeglättete Viertelkreise: oben links, oben rechts, unten links, unten rechts."""
    key = (r, fill, under, outline, width)
    if key not in cache:
        imgs = []
        for cx, cy in ((r, r), (0, r), (r, 0), (0, 0)):
            img = tk.PhotoImage(master=master, width=r, height=r)
            rows = []
            for y in range(r):
                row = [_pixel(under, fill, outline, width, r, math.hypot(x + 0.5 - cx, y + 0.5 - cy)) for x in range(r)]
                rows.append("{" + " ".join(row) + "}")
            img.put(" ".join(rows))
            imgs.append(img)
        cache[key] = imgs
    return cache[key]


def rounded(canvas: tk.Canvas, cache: dict, x: float, y: float, w: float, h: float, r: int, fill: str, under: str,
            tags=(), outline: str | None = None, width: int = 1):
    """Abgerundetes Rechteck mit glatten Ecken; der Rand in einem Stück – sonst übermalen die inneren Ecken die Glättung
    der äußeren."""
    x, y, w, h = round(x), round(y), round(w), round(h)
    r = max(1, min(r, w // 2, h // 2))
    if outline:
        width = max(1, min(width, r - 1)) if r > 1 else 0
        canvas.create_rectangle(x + r, y, x + w - r, y + h, fill=outline, outline="", tags=tags)
        canvas.create_rectangle(x, y + r, x + w, y + h - r, fill=outline, outline="", tags=tags)
        canvas.create_rectangle(x + r, y + width, x + w - r, y + h - width, fill=fill, outline="", tags=tags)
        canvas.create_rectangle(x + width, y + r, x + w - width, y + h - r, fill=fill, outline="", tags=tags)
    else:
        canvas.create_rectangle(x + r, y, x + w - r, y + h, fill=fill, outline="", tags=tags)
        canvas.create_rectangle(x, y + r, x + w, y + h - r, fill=fill, outline="", tags=tags)
    nw, ne, sw, se = _corners(canvas, cache, r, fill, under, outline, width if outline else 0)
    canvas.create_image(x, y, image=nw, anchor="nw", tags=tags)
    canvas.create_image(x + w - r, y, image=ne, anchor="nw", tags=tags)
    canvas.create_image(x, y + h - r, image=sw, anchor="nw", tags=tags)
    canvas.create_image(x + w - r, y + h - r, image=se, anchor="nw", tags=tags)


class Glide:
    """Lässt einen ttk.Progressbar weich zum neuen Stand gleiten, so lange wie zwischen den letzten beiden Meldungen."""

    def __init__(self, bar: ttk.Progressbar):
        self.bar = bar
        self.value = 0.0
        self._from = self._to = 0.0
        self._t0 = self._last = 0.0
        self._duration = 0.3
        self._job = None

    def set(self, value: float, maximum: float | None = None, animate: bool = True):
        if maximum is not None and maximum != float(self.bar.cget("maximum")):
            self.bar.configure(maximum=maximum)
            animate = False  # anderer Maßstab
        now = time.monotonic()
        if not animate or value < self.value:  # neuer Auftrag
            self.stop()
            self.value = self._to = value
            self._last = now
            self.bar.configure(value=value)
            return
        self._duration = min(1.0, max(0.12, now - self._last)) if self._last else 0.3
        self._from, self._to, self._t0, self._last = self.value, value, now, now
        if self._job is None:
            self._step()

    def stop(self):
        if self._job is not None:
            try:
                self.bar.after_cancel(self._job)
            except tk.TclError:
                pass
            self._job = None

    def _step(self):
        self._job = None
        t = min(1.0, (time.monotonic() - self._t0) / self._duration)
        k = 1 - (1 - t) ** 2  # sanft abbremsen
        self.value = self._from + (self._to - self._from) * k
        try:
            self.bar.configure(value=self.value)
            if t < 1:
                self._job = self.bar.after(16, self._step)
        except tk.TclError:  # Fenster zu
            pass


class ModeSwitch(tk.Canvas):
    """Umschalter: Segmente nebeneinander, die Markierung gleitet beim Wechsel weich zur Auswahl."""

    DURATION = 0.18  # Sekunden

    def __init__(self, master, items: list[tuple[str, str]], command, scale: float = 1.0):
        self.s = scale
        super().__init__(master, height=round(37 * scale), highlightthickness=1, borderwidth=0, cursor="hand2",
                         takefocus=True)
        self.items, self.command = items, command
        self.value: str | None = None
        self.hover: str | None = None
        self.col = {"bg": "#1f1e1d", "track": "#2b2a28", "pill": "#383733", "border": "#d97757",
                    "fg": "#ece9e1", "muted": "#9d998e"}
        # eine Schrift für beide Zustände, sonst spränge der Text
        self.font = tkfont.Font(root=self, family=f"{FAMILY} Semibold", size=10)
        self._pill: tuple[float, float] | None = None   # (x, Breite) der Markierung
        self._natural: list[float] | None = None       # Breite je Beschriftung
        self._anim = None
        self._cache: dict = {}
        self.bind("<Configure>", lambda e: self._redraw(snap=True))
        self.bind("<Button-1>", self._on_click)
        self.bind("<Motion>", self._on_motion)
        self.bind("<Leave>", lambda e: self._set_hover(None))
        self.bind("<Left>", lambda e: self._move(-1))
        self.bind("<Right>", lambda e: self._move(1))

    def _move(self, step):
        keys = [key for key, _ in self.items]
        if self.value in keys:
            self.command(keys[(keys.index(self.value) + step) % len(keys)])
        return "break"

    # ------------------------------------------------------------ Außen

    def set_colors(self, **colors):
        self.col.update(colors)
        self._cache.clear()
        self.configure(background=self.col["bg"])
        self._redraw()

    def select(self, value: str, animate: bool = True):
        if value == self.value and self._pill:
            return
        self.value = value
        target = self._target()
        if not animate or not self._pill or not target or not self.winfo_ismapped():
            self._pill = target
            self._redraw()
            return
        start, clock = self._pill, {"t": 0.0, "last": time.monotonic()}
        if self._anim:
            self.after_cancel(self._anim)

        def step():
            now = time.monotonic()
            # höchstens 20 ms je Schritt: nach einem Hänger gleitet sie weiter statt zu springen
            clock["t"] += min(now - clock["last"], 0.02)
            clock["last"] = now
            t = min(1.0, clock["t"] / self.DURATION)
            k = 1 - (1 - t) ** 3  # sanft abbremsen
            goal = self._target() or start
            self._pill = (start[0] + (goal[0] - start[0]) * k, start[1] + (goal[1] - start[1]) * k)
            self._redraw()
            self._anim = self.after(12, step) if t < 1 else None

        step()

    # ------------------------------------------------------------ Aufteilung & Zeichnen

    def _segments(self) -> list[tuple[str, float, float]]:
        """[(Schlüssel, x, Breite)], Breite nach Textlänge."""
        w = self.winfo_width()
        if w <= 1:
            return []
        pad = 3 * self.s
        if self._natural is None:
            self._natural = [self.font.measure(label) + 20 * self.s for _, label in self.items]
        natural = self._natural
        factor = (w - 2 * pad) / sum(natural)
        out, x = [], pad
        for (key, _), n in zip(self.items, natural):
            out.append((key, x, n * factor))
            x += n * factor
        return out

    def _target(self) -> tuple[float, float] | None:
        for key, x, w in self._segments():
            if key == self.value:
                return x, w
        return None

    def _redraw(self, snap: bool = False):
        if snap and not self._anim:
            self._pill = self._target() or self._pill
        self.delete("all")
        w, h, c, s = self.winfo_width(), self.winfo_height(), self.col, self.s
        if w <= 1:
            return
        rounded(self, self._cache, 0, 0, w, h, round(9 * s), c["track"], c["bg"])
        if self._pill:
            x, pw = self._pill
            inset = 3 * s
            rounded(self, self._cache, x, inset, pw, h - 2 * inset, round(7 * s), c["pill"], c["track"],
                    outline=c["border"])
        y = self._text_y(h)
        for key, x, sw in self._segments():
            label = dict(self.items)[key]
            on = key == self.value
            color = c["fg"] if on or key == self.hover else mix_hex(c["muted"], c["fg"], 0.15)
            self.create_text(x + sw / 2, y, text=label, fill=color, font=self.font)

    def _text_y(self, h: float) -> float:
        """Senkrechte Mitte nach der Höhe der Großbuchstaben (~0,7 der Schriftgröße), nicht nach der Zeilenhöhe."""
        m = self.font.metrics()
        size = self.font.actual("size")
        em = -size if size < 0 else self.winfo_fpixels(f"{size}p")  # negativ = Pixel
        return h / 2 - (m["ascent"] - m["descent"] - 0.7 * em) / 2

    # ------------------------------------------------------------ Maus

    def _key_at(self, x: float) -> str | None:
        for key, sx, sw in self._segments():
            if sx <= x < sx + sw:
                return key
        return None

    def _on_click(self, e):
        key = self._key_at(e.x)
        if key and key != self.value:
            self.command(key)

    def _on_motion(self, e):
        self._set_hover(self._key_at(e.x))

    def _set_hover(self, key):
        if key != self.hover:
            self.hover = key
            self._redraw()


class LevelSlider(tk.Canvas):
    """Regler mit festen Stufen: Beschriftung, Bahn mit einem Punkt je Stufe und der Name der Stufe – unter der Maus der
    Name jener, auf die sie zeigt. command(Stufe) meldet eine andere Wahl."""

    def __init__(self, master, caption: str, command, scale: float = 1.0, quiet: tuple[str, ...] = ()):
        super().__init__(master, width=1, height=round(30 * scale), highlightthickness=0, borderwidth=0, takefocus=True)
        self.s, self.caption, self.command = scale, caption, command
        self.quiet = quiet  # Stufen mit grauem Griff („aus“)
        self.items: list[tuple[str, str]] = []  # (Stufe, Name)
        self.value: str | None = None
        self.hover: str | None = None
        self.col = {"bg": "#30302e", "track": "#57544d", "accent": "#d97757", "fg": "#ece9e1", "muted": "#9d998e"}
        self.font = tkfont.Font(root=self, family=FAMILY, size=9)
        self._show = (True, True)  # Beschriftung, Name
        self._pos = 0.0            # Griff, gemessen in Stufen
        self._anim = None
        self._drag = False
        self._cache: dict = {}
        self.bind("<Button-1>", self._press)
        self.bind("<B1-Motion>", lambda e: self._drag and self._choose(self._nearest(e.x)))
        self.bind("<Motion>", lambda e: self._set_hover(self._at(e.x)))
        self.bind("<Leave>", lambda e: self._set_hover(None))
        for keys, step in ((("<Left>", "<Down>"), -1), (("<Right>", "<Up>"), 1)):
            for key in keys:
                self.bind(key, lambda e, step=step: self._choose(self._index() + step))
        for event in ("<FocusIn>", "<FocusOut>"):
            self.bind(event, lambda e: self._redraw())

    # ------------------------------------------------------------ Außen

    def set_colors(self, **colors):
        self.col.update(colors)
        self._cache.clear()
        self.configure(background=self.col["bg"])
        self._redraw()

    def set_levels(self, items: list[tuple[str, str]], value: str | None, animate: bool = True):
        """Stufen und die gewählte; ohne Stufen bleibt der Regler leer."""
        if items != self.items:
            self.items, self.hover, animate = items, None, False
        elif value == self.value:
            return
        self.value = value
        if not animate or not self.winfo_ismapped():
            self._pos = self._index()
            self._redraw()
        elif self._anim is None:
            self._glide()

    def fit(self, space: float) -> bool:
        """Dem Platz anpassen: Erst fällt die Beschriftung weg, dann der Name. False: auch das ist noch zu breit."""
        for show in ((True, True), (False, True), (False, False)) if self.items else ():
            width = round(self._measure(show)[2])
            if width <= space:
                if (show, width) != (self._show, int(self.cget("width"))):
                    self._show = show
                    self.configure(width=width)
                    self._redraw()
                return True
        return False

    # ------------------------------------------------------------ Aufteilung & Zeichnen

    def _index(self) -> int:
        return next((i for i, (key, _) in enumerate(self.items) if key == self.value), 0)

    def _measure(self, show: tuple[bool, bool]) -> tuple[float, float, float]:
        """(Mitte des ersten Punkts, Abstand der Punkte, Breite des Ganzen)."""
        s, (caption, name) = self.s, show
        first = 10 * s + (self.font.measure(self.caption) + 6 * s if caption else 0)
        width = first + 26 * s * (len(self.items) - 1) + 10 * s
        if name:
            width += 6 * s + max(self.font.measure(text) for _, text in self.items)
        return first, 26 * s, width

    def _glide(self):
        """Der Griff gleitet zur gewählten Stufe und bremst dabei ab."""
        goal = self._index()
        self._pos += (goal - self._pos) * 0.35
        if abs(goal - self._pos) < 0.02:
            self._pos, self._anim = goal, None
        else:
            self._anim = self.after(14, self._glide)
        self._redraw()

    def _redraw(self):
        self.delete("all")
        if not self.items:
            return
        s, c, y = self.s, self.col, int(self.cget("height")) / 2
        first, step, width = self._measure(self._show)
        knob, end = first + self._pos * step, first + step * (len(self.items) - 1)
        shown = self.hover or self.value
        accent = c["muted"] if self.value in self.quiet else c["accent"]

        def circle(x, r, color):
            rounded(self, self._cache, x - r, y - r, 2 * r, 2 * r, round(r), color, c["bg"])

        clear = 10 * s  # so weit um den Griff bleibt die Bahn frei
        for a, b, color in ((first, knob - clear, accent), (knob + clear, end, c["track"])):
            if b > a:
                self.create_rectangle(round(a), round(y - s), round(b), round(y + s), fill=color, outline="")
        for i, (key, _) in enumerate(self.items):
            x = first + i * step
            if abs(x - knob) > clear:
                circle(x, 3 * s, c["fg"] if key == self.hover else accent if x < knob else c["track"])
        if str(self.tk.call("focus")) == str(self):  # focus_get() scheitert, solange eine Auswahlliste offen ist
            circle(knob, 10 * s, mix_hex(c["bg"], accent, 0.35))
        circle(knob, 7 * s, accent)
        if self._show[0]:
            self.create_text(0, y, text=self.caption, anchor="w", fill=c["muted"], font=self.font)
        if self._show[1]:
            self.create_text(end + 16 * s, y, text=dict(self.items)[shown], anchor="w", font=self.font,
                             fill=c["fg"] if shown == self.value else c["muted"])

    # ------------------------------------------------------------ Maus & Tasten

    def _nearest(self, x: float) -> int:
        first, step, _width = self._measure(self._show)
        return round((x - first) / step)

    def _at(self, x: float) -> int | None:
        """Punkt bei x oder None neben der Bahn."""
        if not self.items:
            return None
        first, step, _width = self._measure(self._show)
        reach = 13 * self.s
        return self._nearest(x) if first - reach <= x <= first + step * (len(self.items) - 1) + reach else None

    def _press(self, e):
        at = self._at(e.x)
        self._drag = at is not None
        if self._drag:
            self._choose(at)

    def _choose(self, index: int):
        if self.items:
            key = self.items[max(0, min(len(self.items) - 1, index))][0]
            if key != self.value:
                self.hover = None
                self.command(key)
        return "break"

    def _set_hover(self, index: int | None):
        key = None if index is None else self.items[max(0, min(len(self.items) - 1, index))][0]
        if key != self.hover:
            self.hover = key
            self.configure(cursor="hand2" if key else "")
            self._redraw()
            self.event_generate("<<Hover>>")


def _work_area(x: int, y: int, widget: tk.Misc) -> tuple[int, int, int, int]:
    """Bildschirm am Punkt ohne Taskleiste: links, oben, rechts, unten."""
    if sys.platform == "win32":
        try:
            from ctypes import wintypes

            class MonitorInfo(ctypes.Structure):
                _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                            ("dwFlags", wintypes.DWORD)]
            user32 = ctypes.windll.user32
            user32.MonitorFromPoint.restype = ctypes.c_void_p
            user32.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
            user32.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.POINTER(MonitorInfo)]
            info = MonitorInfo()
            info.cbSize = ctypes.sizeof(info)
            if user32.GetMonitorInfoW(user32.MonitorFromPoint(wintypes.POINT(x, y), 2), ctypes.byref(info)):
                r = info.rcWork
                return r.left, r.top, r.right, r.bottom
        except Exception:
            pass
    return 0, 0, widget.winfo_screenwidth(), widget.winfo_screenheight()


def _app_active() -> bool:
    """Ist dieses Programm im Vordergrund?"""
    if sys.platform != "win32":
        return True
    try:
        user32 = ctypes.windll.user32
        user32.GetForegroundWindow.restype = ctypes.c_void_p
        user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return True
        pid = ctypes.c_ulong()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return pid.value == os.getpid()
    except Exception:
        return True


def _round_window(win: tk.Misc, border: str):
    """Windows 11: kleine runde Ecken, Rahmenlinie in der Designfarbe."""
    if sys.platform != "win32":
        return
    try:
        hwnd = int(win.wm_frame(), 16)
        dwm = ctypes.windll.dwmapi
        corner = ctypes.c_int(3)  # DWMWCP_ROUNDSMALL
        dwm.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(corner), ctypes.sizeof(corner))
        r, g, b = (int(border[i:i + 2], 16) for i in (1, 3, 5))
        color = ctypes.c_uint(r | g << 8 | b << 16)
        dwm.DwmSetWindowAttribute(hwnd, 34, ctypes.byref(color), ctypes.sizeof(color))
    except Exception:
        pass


class PopupMenu:
    """Kontextmenü im Design, Aufrufe wie tk.Menu (dessen Rahmen ist unter Windows immer hell). tk_popup wartet, bis es
    zu ist; der Befehl läuft danach."""

    def __init__(self, master: tk.Misc, scale: float = 1.0):
        self.master, self.s = master, scale
        self.items: list[list] = []        # [Text, Befehl, Zustand]
        self.pal: dict | None = None
        self.win: tk.Toplevel | None = None
        self._labels: list[tk.Label] = []
        self._active: int | None = None
        self._pressed = False              # nur dann löst Loslassen etwas aus
        self._grabbed = False
        self._chosen = None

    def add_command(self, label: str, command):
        self.items.append([label, command, tk.NORMAL])

    def entryconfigure(self, index: int, state: str):
        self.items[index][2] = state

    def winfo_exists(self) -> bool:
        return bool(self.master.winfo_exists())

    def set_palette(self, pal: dict):
        self.pal = pal

    def tk_popup(self, x: int, y: int):
        self.close()
        win = self._build()
        self._place(win, x, y)
        try:
            win.grab_set()
            self._grabbed = True
        except tk.TclError:
            self._grabbed = False
        win.focus_force()
        win.after(WATCH_MS, self._watch)
        win.wait_window()
        command, self._chosen = self._chosen, None
        if command:
            self.master.after_idle(command)

    def close(self):
        win, self.win = self.win, None
        if win is not None:
            try:
                win.destroy()
            except tk.TclError:
                pass

    # ------------------------------------------------------------ Fenster

    def _build(self) -> tk.Toplevel:
        p, s = self.pal, self.s
        win = self.win = tk.Toplevel(self.master)
        win.withdraw()
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        box = tk.Frame(win, background=p["surface"], highlightthickness=1, highlightbackground=p["border"],
                       highlightcolor=p["border"], padx=round(4 * s), pady=round(4 * s))
        box.pack(fill=tk.BOTH, expand=True)
        font = tkfont.nametofont("TkMenuFont")
        self._labels, self._active, self._pressed = [], None, False
        for i, (label, _command, _state) in enumerate(self.items):
            lab = tk.Label(box, text=label, anchor="w", font=font, borderwidth=0, padx=round(12 * s),
                           pady=round(4 * s))
            lab.pack(fill=tk.X)
            lab.bind("<Enter>", lambda e, i=i: self._activate(i))
            lab.bind("<Leave>", lambda e: self._activate(None))
            lab.bind("<ButtonRelease-1>", lambda e, i=i: self._release(e, i))
            self._labels.append(lab)
        self._paint()
        win.bind("<ButtonPress>", self._press)
        win.bind("<Escape>", lambda e: self.close())
        win.bind("<Up>", lambda e: self._step(-1))
        win.bind("<Down>", lambda e: self._step(1))
        for key in ("<Return>", "<KP_Enter>", "<space>"):
            win.bind(key, lambda e: self._invoke(self._active))
        win.bind("<FocusOut>", lambda e: win.after(10, self._check_focus))
        return win

    def _place(self, win: tk.Toplevel, x: int, y: int):
        """An (x, y) zeigen, am Bildschirmrand geklappt."""
        win.update_idletasks()
        w, h = max(win.winfo_reqwidth(), round(120 * self.s)), win.winfo_reqheight()
        left, top, right, bottom = _work_area(x, y, win)
        if x + w > right:
            x = max(left, x - w)
        if y + h > bottom:
            y = max(top, y - h)
        win.geometry(f"{w}x{h}+{x}+{y}")
        win.attributes("-alpha", 0.0)  # erst nach dem Runden der Ecken zeigen
        win.deiconify()
        win.update_idletasks()
        _round_window(win, self.pal["border"])
        win.attributes("-alpha", 1.0)

    def _paint(self):
        p = self.pal
        for i, lab in enumerate(self._labels):
            if self.items[i][2] == tk.DISABLED:
                lab.configure(background=p["surface"], foreground=mix_hex(p["muted"], p["surface"], 0.3))
            elif i == self._active:
                lab.configure(background=p["select_bg"], foreground=p["select_fg"])
            else:
                lab.configure(background=p["surface"], foreground=p["fg"])

    def _enabled(self) -> list[int]:
        return [i for i, item in enumerate(self.items) if item[2] != tk.DISABLED]

    def _activate(self, index: int | None):
        if index is not None and index not in self._enabled():
            index = None
        if index != self._active:
            self._active = index
            self._paint()

    def _step(self, delta: int):
        enabled = self._enabled()
        if not enabled:
            return
        if self._active not in enabled:
            self._activate(enabled[0] if delta > 0 else enabled[-1])
        else:
            self._activate(enabled[(enabled.index(self._active) + delta) % len(enabled)])

    def _invoke(self, index: int | None):
        if index is not None and index in self._enabled():
            self._chosen = self.items[index][1]
            self.close()

    # ------------------------------------------------------------ Maus und Fokus

    def _inside(self, x: int, y: int) -> bool:
        win = self.win
        return bool(win) and win.winfo_rootx() <= x < win.winfo_rootx() + win.winfo_width() \
            and win.winfo_rooty() <= y < win.winfo_rooty() + win.winfo_height()

    def _press(self, e):
        """Mit dem Griff kommt jeder Klick hier an, auch außerhalb."""
        self._pressed = self._inside(e.x_root, e.y_root)
        if not self._pressed:
            self.close()
        return "break"

    def _release(self, e, index: int):
        if self._pressed and str(e.widget.winfo_containing(e.x_root, e.y_root)) == str(e.widget):
            self._invoke(index)

    def _watch(self):
        """Schließen, wenn ein anderes Programm nach vorn kommt oder ein Dialog den Griff übernimmt (<FocusOut> reicht
        unter Windows nicht)."""
        win = self.win
        if win is None:
            return
        try:
            lost = self._grabbed and str(win.grab_current()) != str(win)
        except (KeyError, tk.TclError):
            lost = True
        if lost or not _app_active():
            self.close()
        else:
            win.after(WATCH_MS, self._watch)

    def _check_focus(self):
        win = self.win
        if win is None:
            return
        try:
            focus = win.focus_get()
        except (KeyError, tk.TclError):
            focus = None
        if focus is None or not str(focus).startswith(str(win)):
            self.close()


class EditMenu:
    """Rechtsklick-Menü für Eingabefelder. Eingefügt wird über <<Paste>>, damit eigene Behandlungen greifen."""

    def __init__(self, root: tk.Misc, scale: float, labels: tuple[str, str, str, str], register_menu=None):
        self.widget: tk.Widget | None = None
        self.menu = PopupMenu(root, scale)
        for label, command in zip(labels, (self._cut, self._copy, self._paste, self._select_all)):
            self.menu.add_command(label=label, command=command)
        if register_menu:
            register_menu(self.menu)
        for cls in ("Text", "TEntry", "Entry"):
            for event in RIGHT_CLICK:
                root.bind_class(cls, event, self._popup, add="+")

    def _popup(self, e):
        w = e.widget
        if "ChatReadOnly" in w.bindtags():
            return None
        text = isinstance(w, tk.Text)
        try:
            if text:
                editable = str(w.cget("state")) != tk.DISABLED
                selected = bool(w.tag_ranges("sel"))
                hidden = False
            else:
                editable = not (w.instate(["disabled"]) or w.instate(["readonly"])) if hasattr(w, "instate") \
                    else str(w.cget("state")) == tk.NORMAL
                selected = bool(w.selection_present())
                hidden = bool(w.cget("show"))  # Passwort/Schlüssel
        except tk.TclError:
            return None
        self.widget = w
        if editable:
            w.focus_set()
        states = (editable and selected and not hidden, selected and not hidden, editable, True)
        for i, ok in enumerate(states):
            self.menu.entryconfigure(i, state=tk.NORMAL if ok else tk.DISABLED)
        self.menu.tk_popup(e.x_root, e.y_root)
        return "break"

    def _target(self) -> tk.Widget | None:
        w = self.widget
        try:
            return w if w is not None and w.winfo_exists() else None
        except tk.TclError:
            return None

    def _event(self, name: str):
        w = self._target()
        if w is not None:
            w.focus_set()
            w.event_generate(name)
            if isinstance(w, tk.Text):
                w.see(tk.INSERT)

    def _cut(self):
        self._event("<<Cut>>")

    def _copy(self):
        self._event("<<Copy>>")

    def _paste(self):
        self._event("<<Paste>>")

    def _select_all(self):
        w = self._target()
        if w is None:
            return
        w.focus_set()
        if isinstance(w, tk.Text):
            w.tag_add("sel", "1.0", "end-1c")
            w.mark_set(tk.INSERT, "end-1c")
        else:
            w.selection_range(0, tk.END)
            w.icursor(tk.END)
