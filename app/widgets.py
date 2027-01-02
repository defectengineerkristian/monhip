"""Eigene Bedienelemente: Felder mit Scrollbalken, GrowingText, abgerundete Rechtecke, ModeSwitch, ActionBox,
LevelSlider, PopupMenu, EditMenu."""

import ctypes
import functools
import math
import os
import sys
import time
import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk

from icons import png
from themes import FAMILY, mix, mix_hex, rgb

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


def short(text: str, font, width: int) -> str:
    """Erste Zeile von text, mit „…“ auf width Pixel gekürzt (halbierend gesucht, sonst tausende Messungen)."""
    line = " ".join((text or "").split())
    # jedes Zeichen ist mindestens ein Pixel breit
    if len(line) <= width and font.measure(line) <= width:
        return line
    lo, hi = 0, min(len(line), width)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if font.measure(line[:mid] + "…") <= width:
            lo = mid
        else:
            hi = mid - 1
    return line[:lo].rstrip() + "…"


def scrolled(parent, widget=tk.Text, **kw):
    """Text- oder Listenfeld mit einfärbbarem Scrollbalken → (Rahmen, Feld)."""
    frame = ttk.Frame(parent)
    w = widget(frame, **kw)
    sb = ttk.Scrollbar(frame, orient=tk.VERTICAL, command=w.yview)
    w.configure(yscrollcommand=sb.set)
    sb.pack(side=tk.RIGHT, fill=tk.Y)
    w.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
    return frame, w


class ScrollPane:
    """Rahmen inner für beliebig viele Zeilen, Scrollbalken nur bei Bedarf. Nach neuem Inhalt catch_wheel()."""

    def __init__(self, parent, style: str = "TFrame", padding=0):
        self.canvas = tk.Canvas(parent, highlightthickness=0, borderwidth=0, yscrollincrement=20)
        self.canvas.pane = self
        self.bar = ttk.Scrollbar(parent, orient=tk.VERTICAL, command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.bar.set)
        self.canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.inner = ttk.Frame(self.canvas, style=style, padding=padding)
        self._item = self.canvas.create_window(0, 0, window=self.inner, anchor="nw")
        self._size = None
        for w in (self.canvas, self.inner):
            w.bind("<Configure>", lambda e: self._layout())
        if not parent.bind_class("ScrollPane"):  # einmal für alle
            bind_wheel(parent, self._on_wheel, cls="ScrollPane")

    def _layout(self):
        """Inhalt an die Breite anpassen. Die Höhe bleibt natürlich – nur so meldet der Inhalt jede Größenänderung."""
        c = self.canvas
        need, have = self.inner.winfo_reqheight(), c.winfo_height()
        scroll = need > have > 1
        if scroll != bool(self.bar.winfo_ismapped()):
            if scroll:
                self.bar.pack(side=tk.RIGHT, fill=tk.Y, before=c)
            else:
                self.bar.pack_forget()
                c.yview_moveto(0)
        size = (c.winfo_width(), max(need, have))
        if size != self._size:  # beim Zeigen meldet sich der Rahmen mehrfach
            self._size = size
            c.itemconfigure(self._item, width=size[0])
            c.configure(scrollregion=(0, 0, *size))

    @staticmethod
    def _on_wheel(e):
        w = e.widget
        while w is not None and not hasattr(w, "pane"):
            w = w.master
        if w is not None and w.pane.bar.winfo_ismapped() and wheel_delta(e):
            w.yview_scroll(-1 if wheel_delta(e) > 0 else 1, "units")

    def catch_wheel(self):
        """Mausrad auch über allem, was im Rahmen liegt."""
        stack = [self.canvas]
        while stack:
            w = stack.pop()
            stack.extend(w.winfo_children())
            if "ScrollPane" not in w.bindtags():
                w.bindtags(w.bindtags() + ("ScrollPane",))


class GrowingText(tk.Text):
    """Eingabefeld, das mit dem Text wächst: anfangs eine Zeile hoch, höchstens most Zeilen und ein Drittel des Fensters.
    Ist der Text länger, steht rechts daneben ein Scrollbalken (dafür Platz lassen)."""

    def __init__(self, parent, most: int = 10, **kw):
        super().__init__(parent, height=1, **kw)
        self.most = most
        self.bar = ttk.Scrollbar(parent, orient=tk.VERTICAL, command=self.yview, style="Composer.Vertical.TScrollbar")
        self.configure(yscrollcommand=self.bar.set)
        self._line = tkfont.Font(root=self, font=self.cget("font")).metrics("linespace")
        self._wide = 0
        self.bind("<<Modified>>", self._changed)
        self.bind("<Configure>", self._resized)

    def _changed(self, _e):
        if self.edit_modified():
            self.edit_modified(False)  # sonst meldet Tk die nächste Änderung nicht
            self.fit()

    def _resized(self, e):
        if e.width != self._wide:  # andere Breite, andere Umbrüche
            self._wide = e.width
            self.fit()

    def _lines(self, most: int) -> int:
        """Zeilen samt Umbrüchen, höchstens most + 1. Gezählt wird nur, wenn nicht alles zu sehen ist (das kostet)."""
        first, last = self.dlineinfo("1.0"), self.dlineinfo("end-1c")
        if first and last:
            return round((last[1] - first[1]) / self._line) + 1
        if self.compare(f"1.0 + {most} display lines", "<=", "end-1c"):
            return most + 1
        wraps = self.tk.call(self._w, "count", "-displaylines", "1.0", "end-1c")
        return 1 + int((wraps[0] if isinstance(wraps, tuple) else wraps) or 0)

    def fit(self):
        """Höhe an den Text anpassen."""
        if self.winfo_width() <= 1:  # noch nicht angezeigt
            return
        most = max(2, min(self.most, self.winfo_toplevel().winfo_height() // (3 * self._line)))
        lines = self._lines(most)
        if int(self.cget("height")) != min(lines, most):
            self.configure(height=min(lines, most))
        if lines > most:
            self.bar.place(in_=self, relx=1, relheight=1, bordermode="outside")
        else:
            self.bar.place_forget()
            self.yview_moveto(0)


def _pixel(under: str | None, fill: str, outline: str | None, width: int, r: int, d: float) -> str | bytes:
    """Farbe eines Eck-Pixels im Abstand d vom Mittelpunkt, ggf. mit Rand; ohne under als RGBA."""
    if under is None:
        cover = max(0.0, min(1.0, r - d + 0.5))
        color = _pixel(outline, fill, None, 0, r - width, d) if outline else fill
        return bytes((*rgb(color), round(255 * cover)))
    if not outline:
        return mix_hex(under, fill, r - d + 0.5)
    outer = max(0.0, min(1.0, r - d + 0.5))
    inner = max(0.0, min(1.0, r - width - d + 0.5))
    return mix_hex(under, mix_hex(outline, fill, inner / outer), outer) if outer else under


def _corners(master, cache: dict, r: int, fill: str, under: str | None, outline: str | None = None,
             width: int = 0) -> list:
    """Kantengeglättete Viertelkreise: oben links, oben rechts, unten links, unten rechts."""
    key = (r, fill, under, outline, width)
    if key not in cache:
        imgs = []
        for cx, cy in ((r, r), (0, r), (r, 0), (0, 0)):
            rows = [[_pixel(under, fill, outline, width, r, math.hypot(x + 0.5 - cx, y + 0.5 - cy)) for x in range(r)]
                    for y in range(r)]
            if under is None:
                data = png(r, r, [b"".join(row) for row in rows], alpha=True)
                img = tk.PhotoImage(master=master, format="png", data=data)
            else:
                img = tk.PhotoImage(master=master, width=r, height=r)
                img.put(" ".join("{" + " ".join(row) + "}" for row in rows))
            imgs.append(img)
        cache[key] = imgs
    return cache[key]


def rounded(canvas: tk.Canvas, cache: dict, x: float, y: float, w: float, h: float, r: int, fill: str,
            under: str | tuple[str, str] | None, tags=(), outline: str | None = None, width: int = 1):
    """Abgerundetes Rechteck mit glatten Ecken; der Rand in einem Stück – sonst übermalen die inneren Ecken die Glättung
    der äußeren. under: Farbe dahinter, auch (oben, unten); None: durchsichtig."""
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
    top, bottom = under if isinstance(under, tuple) else (under, under)
    nw, ne, *_ = _corners(canvas, cache, r, fill, top, outline, width if outline else 0)
    *_, sw, se = _corners(canvas, cache, r, fill, bottom, outline, width if outline else 0)
    canvas.create_image(x, y, image=nw, anchor="nw", tags=tags)
    canvas.create_image(x + w - r, y, image=ne, anchor="nw", tags=tags)
    canvas.create_image(x, y + h - r, image=sw, anchor="nw", tags=tags)
    canvas.create_image(x + w - r, y + h - r, image=se, anchor="nw", tags=tags)


@functools.lru_cache(maxsize=64)
def bar_png(w: int, h: int, full: int, fill: str, track: str, gap: int = 0) -> str:
    """Runder Füllstandsbalken, full Pixel davon gefüllt; außen und im Abstand gap davor durchsichtig."""
    r, rows = h / 2, []

    def cover(x, y, right):  # so viel des Bildpunkts liegt in einem runden Balken von 0 bis right
        return max(0.0, min(1.0, r + 0.5 - math.hypot(x - min(max(x, r), right - r), y - r))) if right else 0.0

    for y in range(h):
        at = [(x + 0.5, y + 0.5) for x in range(w)]
        rows.append(bytes(4 * gap) + b"".join(bytes((*mix(rgb(track), rgb(fill), cover(*p, full)),
                                                     round(255 * cover(*p, w)))) for p in at))
    return png(gap + w, h, rows, alpha=True)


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


class Flyout(tk.Canvas):
    """Kleine Fläche, die ein Klick auf den Knopf button darüber aufklappt. Ein Klick daneben, Esc oder ein anderes
    Fenster schließt sie; back ist die Eingabe, in der es danach weitergeht, field ihr Rahmen, auf dem die Fläche liegt.
    Unterklassen zeichnen: _size, _redraw."""

    def __init__(self, master, button: ttk.Button, back: tk.Text, field: tk.Misc, scale: float = 1.0):
        super().__init__(master, highlightthickness=0, borderwidth=0, takefocus=True)
        self.button, self.back, self.field, self.s = button, back, field, scale
        self._spot = (0, 0)  # Lage in master
        self.hover: str | None = None
        self.col = {"bg": "#262624", "paper": "#30302e", "line": "#57544d", "fg": "#ece9e1", "muted": "#9d998e"}
        self.font = tkfont.Font(root=self, family=FAMILY, size=9)
        self._cache: dict = {}
        button.configure(command=self.toggle)
        button.bind("<Return>", lambda e: self.toggle() or "break")
        self.bind("<Escape>", lambda e: self.close(True) or "break")
        self.bind("<Key>", self._typed)
        self.bind("<FocusOut>", lambda e: self.after(10, self._check_focus))
        self.winfo_toplevel().bind("<Button>", self._elsewhere, add="+")
        master.bind("<Configure>", lambda e: self.close(), add="+")
        field.bind("<Configure>", lambda e: self._redraw(), add="+")  # eben noch mehrere Zeilen hoch
        button.bind("<Unmap>", lambda e: self.close(), add="+")

    @property
    def open(self) -> bool:
        return bool(self.winfo_manager())

    def set_colors(self, **colors):
        self.col.update(colors)
        self._cache.clear()
        self._redraw()

    def toggle(self):
        if self.open:
            self.close(True)
            return
        width, height = self._size()
        self.configure(width=width, height=height)
        btn, box, (left, top) = self.button, self.button.master, (self.master.winfo_rootx(), self.master.winfo_rooty())
        x = max(box.winfo_rootx(), btn.winfo_rootx() + btn.winfo_width() - width) - left
        y = max(0, btn.winfo_rooty() - round(6 * self.s) - height - top)
        self._spot = x, y
        self.place(x=x, y=y, width=width, height=height)
        tk.Misc.tkraise(self)
        self.button.state(["selected"])
        self.focus_set()
        self._redraw()

    def close(self, back: bool = False):
        """back: weiter in der Eingabe."""
        if self.open:
            self.hover = None
            self.place_forget()
            self.button.state(["!selected"])
        if back:
            self.back.focus_set()

    def _paper(self, fill: str):
        """Die runde Fläche; an ihren Ecken ist das Eingabefeld zu sehen, soweit sie darauf liegt."""
        c, field, main, line = self.col, self.field, self.master, max(1, round(self.s))
        self.configure(background=c["bg"])
        rounded(self, self._cache, field.winfo_rootx() - main.winfo_rootx() - self._spot[0],
                field.winfo_rooty() - main.winfo_rooty() - self._spot[1], field.winfo_width(), field.winfo_height(),
                round(20 * self.s), c["paper"], c["bg"], outline=c["line"], width=line)
        rounded(self, self._cache, 0, 0, int(self.cget("width")), int(self.cget("height")), round(14 * self.s), fill,
                None, outline=c["line"], width=line)

    def _typed(self, e):
        """Wer danach weiterschreibt, landet in der Eingabe."""
        if e.char and e.char.isprintable():
            self.close(True)
            self.back.insert(tk.INSERT, e.char)
            self.back.see(tk.INSERT)

    def _elsewhere(self, e):
        if self.open and str(e.widget) not in (str(self), str(self.button)):
            self.close()

    def _check_focus(self):
        if self.open and str(self.tk.call("focus")) not in (str(self), str(self.button)):
            self.close()


class ActionBox(Flyout):
    """Ein einzelner Befehl, der hinter einem Knopf wartet. offer() → (Text, ausführbar?) beim Aufklappen."""

    def __init__(self, master, button: ttk.Button, offer, command, back: tk.Text, field: tk.Misc, scale: float = 1.0):
        super().__init__(master, button, back, field, scale)
        self.offer, self.command, self.label, self.ready = offer, command, "", False
        self.bind("<Motion>", lambda e: self._set_hover(True))
        self.bind("<Leave>", lambda e: self._set_hover(False))
        for key in ("<Button-1>", "<Return>", "<KP_Enter>", "<space>"):
            self.bind(key, self._run)

    def _size(self) -> tuple[int, int]:
        self.label, self.ready = self.offer()
        return self.font.measure(self.label) + round(32 * self.s), self.font.metrics("linespace") + round(18 * self.s)

    def _set_hover(self, on: bool):
        if self.ready and on != bool(self.hover):
            self.hover = self.label if on else None
            self.configure(cursor="hand2" if on else "")
            self._redraw()

    def _run(self, _event):
        if self.ready:
            self.close(True)
            self.command()
        return "break"

    def _redraw(self):
        self.delete("all")
        if self.open:
            c = self.col
            self._paper(mix_hex(c["paper"], c["fg"], 0.06) if self.hover else c["paper"])
            self.create_text(int(self.cget("width")) // 2, int(self.cget("height")) // 2, text=self.label,
                             font=self.font, fill=c["fg"] if self.hover else c["muted"])


class LevelSlider(Flyout):
    """Regler mit festen Stufen. Zu sehen ist nur der Knopf button mit der gewählten Stufe; ein Klick darauf öffnet
    darüber die Bahn mit einem Punkt und dem Namen je Stufe. command(Stufe) meldet eine andere Wahl."""

    def __init__(self, master, button: ttk.Button, command, back: tk.Text, field: tk.Misc, scale: float = 1.0):
        super().__init__(master, button, back, field, scale)
        self.command = command
        self.items: list[tuple[str, str]] = []  # (Stufe, Name)
        self.value: str | None = None
        self.col |= {"rim": "#8e8c87", "fill": "#d0704a", "dot": "#fff8f3"}
        self.bold = tkfont.Font(root=self, family=FAMILY, size=9, weight="bold")
        self._pos = 0.0            # Griff, gemessen in Stufen
        self._anim, self._animate = None, True
        self._grip: tuple[int, int] | None = None  # (x beim Drücken, Abstand zur Mitte des Griffs)
        self._drag = False         # der Griff folgt der Maus
        self.bind("<Button-1>", self._press)
        self.bind("<B1-Motion>", self._move)
        self.bind("<ButtonRelease-1>", self._release)
        self.bind("<Motion>", lambda e: self._set_hover(self._at(e.x, e.y)))
        self.bind("<Leave>", lambda e: self._set_hover(None))
        for keys, step in ((("<Left>", "<Down>"), -1), (("<Right>", "<Up>"), 1), (("<Home>",), -99), (("<End>",), 99)):
            for key in keys:
                self.bind(key, lambda e, step=step: self._choose(self._index() + step))
        for key in ("<Return>", "<KP_Enter>"):
            self.bind(key, lambda e: self.close(True) or "break")

    # ------------------------------------------------------------ Außen

    def set_levels(self, items: list[tuple[str, str]], value: str | None, animate: bool = True):
        """Stufen und die gewählte."""
        self._animate = animate
        if items != self.items:
            self.items, self.hover = items, None
            self.close()
        elif value == self.value:
            return
        self.value = value
        self.button.configure(text=dict(items).get(value, ""))
        if not self._drag:
            self._settle()

    def close(self, back: bool = False):
        self._grip, self._drag = None, False
        super().close(back)

    # ------------------------------------------------------------ Aufteilung & Zeichnen

    def _size(self) -> tuple[int, int]:
        self._pos = self._index()
        return self._layout()[2], round(57 * self.s) + self.font.metrics("linespace")

    def _index(self) -> int:
        return next((i for i, (key, _) in enumerate(self.items) if key == self.value), 0)

    def _layout(self) -> tuple[int, float, int, bool]:
        """(Mitte der ersten Stufe, Abstand der Stufen, Breite des Ganzen, Platz für alle Namen?)"""
        s, names, gaps = self.s, [self.bold.measure(text) for _, text in self.items], max(1, len(self.items) - 1)
        first = round(14 * s + max(names[0], names[-1], 22 * s) / 2)
        step = min(max(54 * s, max(names) + 16 * s), (self.button.master.winfo_width() - 2 * first) / gaps)
        return first, step, round(2 * first + step * (len(self.items) - 1)), step > max(names)

    def _halt(self):
        if self._anim:
            self.after_cancel(self._anim)
            self._anim = None

    def _settle(self):
        """Der Griff gleitet zur gewählten Stufe und bremst dabei ab."""
        self._halt()
        goal = self._index()
        self._pos += (goal - self._pos) * 0.35
        if not self._animate or not self.open or abs(goal - self._pos) < 0.02:
            self._pos = goal
        else:
            self._anim = self.after(14, self._settle)
        self._redraw()

    def _redraw(self):
        self.delete("all")
        if not self.open or not self.items:
            return
        s, c = self.s, self.col
        first, step, width, named = self._layout()
        y, r, rim, knob = round(26 * s), round(7 * s), max(1, round(1.5 * s)), round(11 * s)
        self._paper(c["paper"])
        x, last = round(first + self._pos * step), round(first + step * (len(self.items) - 1))
        for end, fill in ((last + r, c["bg"]), (x, c["fill"])):  # leere Bahn, darauf der gefüllte Teil bis unter den Griff
            rounded(self, self._cache, first - r, y - r, end - first + r, 2 * r, r, fill, c["paper"], outline=c["rim"],
                    width=rim)
        for i, (key, text) in enumerate(self.items):
            at, chosen, hover = round(first + i * step), key == self.value, key == self.hover
            if abs(at - x) > knob:
                paper, ink = (c["fill"], c["dot"]) if at < x else (c["bg"], c["fg"])
                dot = round((3 if hover else 2) * s)
                rounded(self, self._cache, at - dot, y - dot, 2 * dot, 2 * dot, dot, mix_hex(paper, ink, 0.75), paper)
            if named or hover or chosen and not self.hover:
                font = self.bold if chosen else self.font
                half = font.measure(text) / 2
                self.create_text(min(max(at, half + 10 * s), width - half - 10 * s), y + round(17 * s), text=text,
                                 anchor="n", font=font, fill=c["fg"] if chosen or hover else c["muted"])
        self.create_image(x, y, image=self._knob(knob, max(2, round(3.5 * s))))

    def _knob(self, r: int, ring: int) -> tk.PhotoImage:
        """Griff: Kreis mit kräftigem Rand, außen durchsichtig – er liegt auf der Bahn."""
        if "knob" not in self._cache:
            edge, fill, rows = rgb(self.col["fg"]), rgb(self.col["paper"]), []
            for y in range(2 * r):
                away = [math.hypot(x + 0.5 - r, y + 0.5 - r) for x in range(2 * r)]
                rows.append(b"".join(bytes((*mix(edge, fill, max(0.0, min(1.0, r - ring - d + 0.5))),
                                            round(255 * max(0.0, min(1.0, r - d + 0.5))))) for d in away))
            self._cache["knob"] = tk.PhotoImage(master=self, data=png(2 * r, 2 * r, rows, alpha=True), format="png")
        return self._cache["knob"]

    # ------------------------------------------------------------ Maus & Tasten

    def _at(self, x: float, y: float) -> int | None:
        """Stufe an dieser Stelle; None über der Bahn."""
        first, step, _width, _named = self._layout()
        return max(0, min(len(self.items) - 1, round((x - first) / step))) if y > 11 * self.s else None

    def _press(self, e):
        first, step, _width, _named = self._layout()
        at, off = self._at(e.x, e.y), first + self._pos * step - e.x
        self._drag, self._grip = False, None
        self.focus_set()
        if at is not None:
            on_knob = abs(off) <= 11 * self.s
            self._grip = e.x, off if on_knob else 0
            if not on_knob:
                self._choose(at)

    def _move(self, e):
        if self._grip and (self._drag or abs(e.x - self._grip[0]) > 3 * self.s):
            first, step, _width, _named = self._layout()
            self._drag, self.hover = True, None
            self._halt()
            self._pos = max(0.0, min(len(self.items) - 1, (e.x + self._grip[1] - first) / step))
            self._choose(round(self._pos))
            self._redraw()

    def _release(self, _event):
        self._grip = None
        if self._drag:
            self._drag = False
            self._settle()

    def _choose(self, index: int):
        key = self.items[max(0, min(len(self.items) - 1, index))][0]
        if key != self.value:
            self.command(key)
        return "break"

    def _set_hover(self, index: int | None):
        key = None if index is None else self.items[index][0]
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
