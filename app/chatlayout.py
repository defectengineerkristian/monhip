"""Chatansicht: Knöpfe unter den Antworten, die runden Knöpfe der Eingabe, Hinweise und die Breite von Kopfzeile und
Eingabe. Farben: themes.THEMES[…]["look"]."""
import functools
import math
import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk

import icons
from chatview import MAX_COLUMN
from i18n import number, tr
from icons import png
from themes import FAMILY, mix, mix_hex, pixels, rgb
from widgets import bind_wheel, short


@functools.lru_cache(maxsize=24)
def _round_png(size, kind, under, colors, ink):
    """Runder Knopf, kantengeglättet: Kreis im Verlauf colors auf der Farbe under, darin das Zeichen kind."""
    paper, ink, (left, right) = rgb(under), rgb(ink), map(rgb, colors)
    half, mark = size / 2, _mark(kind, size)
    reach = 0.33 * size  # weiter außen liegt kein Teil des Zeichens

    def pixel(x, y):
        dx, dy = x - half, y - half
        edge = half - math.hypot(dx, dy) + 0.5
        if edge <= 0:
            return paper
        color = mix(left, right, (x + y) / (size * 2))
        if abs(dx) < reach and abs(dy) < reach and (cover := mark(dx, dy) + 0.5) > 0:
            color = mix(color, ink, min(1, cover))
        return color if edge >= 1 else mix(paper, color, edge)

    return png(size, size, pixels(size, size, pixel))


def _mark(kind, size):
    """Zeichen eines runden Knopfs: Funktion (x, y ab der Mitte) → Pixel, die der Punkt innerhalb liegt."""
    def line(x, y, ax, ay, bx, by):  # Abstand zur Strecke a–b
        vx, vy = bx - ax, by - ay
        t = min(1, max(0, (vx * (x - ax) + vy * (y - ay)) / (vx * vx + vy * vy)))
        return math.hypot(x - ax - t * vx, y - ay - t * vy)

    if kind == "stop":
        return lambda x, y: 0.16 * size - max(abs(x), abs(y))
    if kind == "wait":  # drei Punkte
        gap = 0.13 * size
        return lambda x, y: 0.04 * size - math.hypot(min(abs(x), abs(abs(x) - gap)), y)
    if kind == "mic":
        u = 0.022 * size

        def mic(x, y):
            bow = abs(math.hypot(x, y) - 7 * u) if y > 0 else math.hypot(abs(x) - 7 * u, max(0, -y - 2 * u))
            return 1.1 * u - min(abs(line(x, y, 0, -7 * u, 0, 0) - 3 * u), bow, line(x, y, 0, 7 * u, 0, 10 * u))
        return mic
    top, wing = 0.21 * size, 0.18 * size  # Pfeil nach oben, spiegelgleich
    return lambda x, y: 0.031 * size - min(line(x, y, 0, top, 0, -top), line(abs(x), y, 0, -top, wing, wing - top))


def name_button(button, label, colors, span=None):
    """Sprechender ttk-Text auch bei compound=image. Hinweis bei Fokus oder Maus; colors() → (Fläche, Schrift). label
    darf eine Funktion sein, die den Hinweis liefert; span() → (x, Breite) der Stelle, über der er stehen soll."""
    if not callable(label) and button.cget("image"):
        button.configure(text=label)
    tip = timer = None

    def hide(_event):
        nonlocal tip, timer
        if timer:
            button.after_cancel(timer)
            timer = None
        if tip:
            tip.destroy()
            tip = None

    def show():
        nonlocal tip, timer
        timer = None
        if not button.winfo_viewable():
            return
        text = label() if callable(label) else button.cget("image") and button.cget("text") or label
        if not text:
            return
        tip = tk.Toplevel(button)
        tip.overrideredirect(True)
        paper, ink = colors()
        tk.Label(tip, text=text, bg=paper, fg=ink, font=(FAMILY, 9), padx=8, pady=4, justify=tk.LEFT).pack()
        tip.update_idletasks()
        left, width = span() if span else (0, button.winfo_width())
        x = button.winfo_rootx() + round(left + (width - tip.winfo_reqwidth()) / 2)
        y = button.winfo_rooty() - tip.winfo_reqheight() - 5
        if y < 0:
            y = button.winfo_rooty() + button.winfo_height() + 5
        tip.geometry(f"+{max(0, min(x, button.winfo_screenwidth() - tip.winfo_reqwidth()))}+{y}")

    def schedule(e):
        nonlocal timer
        hide(e)
        timer = button.after(500, show)

    for event in ("<Enter>", "<FocusIn>", "<<Hover>>"):
        button.bind(event, schedule, add="+")
    for event in ("<Leave>", "<FocusOut>", "<ButtonPress>", "<Unmap>", "<Destroy>", "<Escape>", "<<Unhover>>"):
        button.bind(event, hide, add="+")


def _fitted(text, font, room):
    """text, wenn er auf room Pixel passt, sonst mit „…“ gekürzt; für ein, zwei Buchstaben gar nichts."""
    if font.measure(text) <= room:
        return text
    cut = short(text, font, room)
    return cut if len(cut) > 3 else ""


class Layout:
    """Hält Kopfzeile und Eingabe in der Breite des Chats."""

    def __init__(self, app):
        self.app = app
        self.pal = None
        self.compact = False
        self.images = {}  # Bilder der runden Knöpfe
        for btn, label in ((app.unload_btn, tr("Modell entladen")), (app.sources_btn, tr("Quellen & Recherche")),
                           (app.browser_btn, tr("Browser")), (app.attach_btn, tr("Dateien anhängen")),
                           (app.mic_btn, app.mic_hint), (app.send_btn, tr("Senden"))):
            name_button(btn, label, lambda: self.pal["look"]["tip"])
        for label, var in ((app.chat_title, app.title_var), (app._status_labels[0], app.status_var)):
            var.trace_add("write", lambda *_: self.fit_header())
            name_button(label, lambda lb=label, v=var: v.get() if v.get() != lb.cget("text") else "",
                        lambda: self.pal["look"]["tip"])
        app.chat_title.bind("<Configure>", lambda e: self.fit_header(), add="+")
        name_button(app.think_bar, app.think_hint, lambda: self.pal["look"]["tip"])
        name_button(app.think_btn, lambda: "" if app.think_bar.open else app.think_hint(), lambda: self.pal["look"]["tip"])
        name_button(app.ctx_box, app.compress_hint, lambda: self.pal["look"]["tip"])
        name_button(app.ctx_btn, lambda: "" if app.ctx_box.open else tr("Unterhaltung komprimieren"),
                    lambda: self.pal["look"]["tip"])
        app.main_content.bind("<Configure>", lambda e: self.align(e.width), add="+")

    def round_image(self, kind):
        """Bilder eines runden Knopfs: send und stop in der Farbe des Designs, mic, record und wait (Diktieren) ruhig."""
        if kind not in self.images:
            p, look, size = self.pal, self.pal["look"], round(38 * self.app.ui_scale)
            if kind in ("send", "stop"):
                fills, ink = (look["send"], tuple(mix_hex(c, look["send_focus"], 0.6) for c in look["send"])), look["glyph"]
            else:
                fills, ink = ((p["raised"],) * 2, (p["hover"],) * 2), look["label"] if kind == "record" else p["fg"]
            normal, active = [tk.PhotoImage(master=self.app.root, format="png", data=_round_png(
                size, "stop" if kind == "record" else kind, p["surface"], fill, ink)) for fill in fills]
            self.images[kind] = (normal, "active", active, "focus", active)
        return self.images[kind]

    def _header(self, compact):
        if self.compact == compact:
            return
        self.compact = compact
        a = self.app
        # Auf schmalen Flächen teilen sich Titel und Status die Zeile unter der Modellwahl. Beide gehen über alle
        # Spalten, sonst schiebt ein langer Status die Knöpfe auseinander.
        a.chat_title.grid_configure(row=1 if compact else 0, rowspan=1 if compact else 2,
                                    columnspan=7 if compact else 1, pady=(4, 0) if compact else 0)
        a.model_combo.grid_configure(column=0 if compact else 2, columnspan=3 if compact else 1,
                                     sticky="ew" if compact else "e")
        a._status_labels[0].grid_configure(column=0 if compact else 2, columnspan=7 if compact else 5)
        self.fit_header()

    def fit_header(self):
        """Titel und Status des Modells enden mit „…“, wo der Platz nicht reicht. In einer gemeinsamen Zeile behält der
        Titel ein Stück, nur einer kurzen Meldung macht er ganz Platz."""
        if not self.pal:  # noch kein Design, also auch keine Schrift
            return
        a, (big, small) = self.app, self.fonts
        title, status, name, text = a.chat_title, a._status_labels[0], a.title_var.get(), a.status_var.get()
        room = title.winfo_width()
        if self.compact:
            keep = min(big.measure(name), round(140 * a.ui_scale)) if text.startswith(a._status_base[0]) else 0
            icon = status.winfo_reqwidth() - small.measure(status.cget("text"))
            text = _fitted(text, small, room - keep - icon)
        status.configure(text=text)
        title.configure(text=_fitted(name, big, room - status.winfo_reqwidth() if self.compact else room))

    def align(self, width):
        if width <= 1:  # noch nicht angezeigt
            return
        a = self.app
        self._header(width < round(760 * a.ui_scale))
        sb = a.view._sb.winfo_reqwidth()
        margin = max(round(24 * a.ui_scale), (width - sb - round(MAX_COLUMN * a.ui_scale)) // 2)
        for w in (a._inp_frame, a.attach_bar, a.question.bar, a._meter):
            if w.winfo_manager():
                w.pack_configure(padx=(margin, margin + sb))
        a.input.fit()  # die Fensterhöhe begrenzt sie

    def apply(self, pal):
        a = self.app
        a.mode_switch.configure(highlightcolor=pal["look"]["focus"], highlightbackground=pal["sidebar"])
        look = pal["look"]
        for box in (a.think_bar, a.ctx_box):
            box.set_colors(bg=pal["bg"], paper=pal["surface"], line=look["composer"], fg=pal["fg"], muted=pal["muted"])
        a.think_bar.set_colors(fill=look["send"][0], dot=look["glyph"], rim=mix_hex(pal["surface"], pal["fg"], 0.5))
        if self.pal is not pal:
            self.pal = pal
            self.fonts = [tkfont.Font(font=ttk.Style(a.root).lookup(style, "font"))
                          for style in ("Title.TLabel", "Muted.TLabel")]
            self.fit_header()
            _keep, self.images = self.images, {}  # leben, bis die Knöpfe neue Bilder haben (sonst Tk-Fehler)
            a.refresh_send()
            a.show_mic()
            a.input.tag_configure("spoken", foreground=pal["muted"])


class SingleChat:
    """Das Eigene am Einzelchat gegenüber dem Gruppenchat: Knöpfe unter den Antworten und die große Begrüßung."""

    def __init__(self, view):
        self.view, self.t = view, view.t
        self.buttons = []
        s, T = view._s, self.t.tag_configure
        T("actions", font=view.f_tiny, spacing1=s(8), spacing3=s(9), spacing2=s(4))
        T("placeholder", font=(FAMILY, 20, "bold"))
        T("placeholder_sub", font=(FAMILY, 11))

    def clear(self):
        for button in self.buttons:
            button.destroy()
        self.buttons.clear()

    def apply(self, pal):
        self.t.tag_configure("actions", foreground=pal["muted"], background=pal["bg"])  # verdeckt hier die Markierung
        self.resize()

    def resize(self):
        """Die Begrüßung im leeren Chat steht mittig."""
        t, s = self.t, self.view._s
        t.tag_configure("placeholder", spacing1=max(s(18), (t.winfo_height() - s(110)) // 2))

    def actions(self, raw, tps, undo, speak):
        t, at = self.t, self.view._at
        begin = t.index(at)

        def button(label, icon, command):
            b = ttk.Button(t, text=label, style="Reply.TButton", takefocus=True, command=command,
                           **icons.opts(icon, "muted", 14))
            self.buttons.append(b)
            bind_wheel(b, self.view._on_wheel)
            b.bind("<FocusIn>", lambda e: t.see(str(b)))

            def invoke(_event):
                b.invoke()
                return "break"

            b.bind("<Return>", invoke)
            if t.compare(at, "!=", begin):  # Abstand zum vorigen Knopf; der erste steht bündig mit dem Text
                t.insert(at, "  ", "actions")
            t.window_create(at, window=b)
            return b

        def copy():
            self.view._copy(raw)
            copy_btn.configure(text=tr("Kopiert"), **icons.opts("check", "ok", 14))

            def reset():
                if copy_btn.winfo_exists():
                    copy_btn.configure(text=tr("Kopieren"), **icons.opts("copy", "muted", 14))

            t.after(1500, reset)

        copy_btn = button(tr("Kopieren"), "copy", copy)
        if speak:
            button(tr("Vorlesen"), "speaker", lambda: speak(raw))
        if undo:
            button(tr("Rückgängig"), "undo", undo)
        if tps:
            t.insert(at, tr('      {0} Tokens/s', number(tps)), "actions")
        t.insert(at, "\n", "actions")
        t.tag_add("actions", begin, at)
