"""Experimentelle Chatansicht. Die Textfelder, Nachrichten und Aktionen bleiben dieselben."""
import functools
import math
import tkinter as tk
from tkinter import ttk

import icons
from i18n import tr
from themes import FAMILY, THEMES, _mix, _pixels, _png, _rgb
from widgets import bind_wheel

COLUMN = 768
PALETTE = THEMES["ai"]


@functools.lru_cache(maxsize=24)
def _symbol(size, kind, under, focused=False):
    """Wellenform, Sendepfeil und Stopp. Auch ohne Pillow (Windows) kantengeglättet."""
    paper, white = _rgb(under), (255, 255, 255)
    left, right = _rgb("#6366f1"), _rgb("#8b5cf6")
    radius = size * (0.32 if kind in ("avatar", "brand") else 0.50)
    half = size / 2
    strokes = []
    if kind == "send":
        strokes = [(0, 0.21, 0, -0.21), (0, -0.21, -0.18, -0.03), (0, -0.21, 0.18, -0.03)]
    elif kind != "stop":
        for i, h in enumerate((0.075, 0.19, 0.27, 0.145, 0.085)):
            x = (i - 2) * 0.117
            strokes.append((x, -h, x, h))

    def pixel(x, y):
        dx, dy = x - half, y - half
        edge = radius - math.hypot(max(0, abs(dx) - half + radius), max(0, abs(dy) - half + radius))
        blend = 0 if kind == "brand" else (x + y) / (size * 2)
        color = _mix(left, right, blend)
        if focused:
            color = _mix(color, (46, 37, 152), 0.6)
        if kind == "stop":
            ink = 0.16 * size - max(abs(dx), abs(dy))
        else:
            def distance(a, b, c, d):
                px, py = dx / size - a, dy / size - b
                vx, vy = c - a, d - b
                t = min(1, max(0, (vx * px + vy * py) / (vx * vx + vy * vy)))
                return math.hypot(px - t * vx, py - t * vy)
            ink = size * ((0.031 if kind == "send" else 0.038) - min(distance(*s) for s in strokes))
        return _mix(paper, _mix(color, white, min(1, max(0, ink + 0.5))), min(1, max(0, edge + 0.5)))

    return _png(size, size, _pixels(size, size, pixel))


def symbol(master, size, kind, under="#ffffff", focused=False):
    return tk.PhotoImage(master=master, data=_symbol(size, kind, under, focused), format="png")


def name_button(button, label):
    """Sprechender ttk-Text auch bei compound=image. Hinweis bei Tastaturfokus oder Maus."""
    if button.cget("image"):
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
        tip = tk.Toplevel(button)
        tip.overrideredirect(True)
        text = button.cget("text") if button.cget("image") else label
        tk.Label(tip, text=text or label, bg="#202438", fg="white",
                 font=(FAMILY, 9), padx=8, pady=4).pack()
        tip.update_idletasks()
        x = button.winfo_rootx() + (button.winfo_width() - tip.winfo_reqwidth()) // 2
        y = button.winfo_rooty() - tip.winfo_reqheight() - 5
        if y < 0:
            y = button.winfo_rooty() + button.winfo_height() + 5
        tip.geometry(f"+{max(0, min(x, button.winfo_screenwidth() - tip.winfo_reqwidth()))}+{y}")

    def schedule(e):
        nonlocal timer
        hide(e)
        timer = button.after(500, show)

    for event in ("<Enter>", "<FocusIn>"):
        button.bind(event, schedule, add="+")
    for event in ("<Leave>", "<FocusOut>", "<ButtonPress>", "<Unmap>", "<Escape>"):
        button.bind(event, hide, add="+")


class Layout:
    """Pack-Reihenfolge und Stile umschalten, ohne Entwürfe oder laufende Aktionen neu anzulegen."""

    def __init__(self, app):
        self.app = app
        self.enabled = False
        self.compact = False
        self.send_images = {}
        self.brand = ttk.Label(app.mode_switch.master, text="Monhip", style="Brand.TLabel", compound="left")
        self.tools = [app.attach_btn, app.mic_btn, app.talk_btn]
        for btn, label in ((app.unload_btn, tr("Modell entladen")), (app.sources_btn, tr("Quellen & Recherche")),
                           (app.browser_btn, tr("Browser")), (app.attach_btn, tr("Dateien anhängen")),
                           (app.mic_btn, tr("Diktieren")), (app.talk_btn, tr("Gesprächsmodus")),
                           (app.send_btn, tr("Senden"))):
            name_button(btn, label)
        app.main_content.bind("<Configure>", lambda e: self.align(e.width), add="+")
        for event, state in (("<FocusIn>", "focus"), ("<FocusOut>", "!focus")):
            app.input.bind(event, lambda e, s=state: app._inp_frame.state([s]), add="+")

    def send_image(self, stop):
        if stop not in self.send_images:
            normal, active = [symbol(self.app.root, round(38 * self.app.ui_scale), "stop" if stop else "send",
                                     focused=f) for f in (False, True)]
            self.send_images[stop] = (normal, "active", active, "focus", active)
        return self.send_images[stop]

    def _header(self, compact):
        if self.compact == compact:
            return
        self.compact = compact
        a = self.app
        # Auf schmalen Flächen teilen sich Titel und Status die Zeile unter der Modellwahl.
        a.chat_title.grid_configure(row=1 if compact else 0, rowspan=1 if compact else 2,
                                    columnspan=3 if compact else 1, pady=(4, 0) if compact else 0)
        a.model_combo.grid_configure(column=0 if compact else 2, columnspan=3 if compact else 1,
                                     sticky="ew" if compact else "e")
        a._status_labels[0].grid_configure(column=3 if compact else 2, columnspan=4 if compact else 5)

    def align(self, width):
        if self.enabled:
            a = self.app
            self._header(width < round(760 * a.ui_scale))
            sb = a.view._sb.winfo_reqwidth()
            margin = max(round(24 * a.ui_scale), (width - sb - round(COLUMN * a.ui_scale)) // 2)
            for w in (a._inp_frame, a.attach_bar, a._meter):
                if w.winfo_manager():
                    w.pack_configure(padx=(margin, margin + sb))

    def apply(self, enabled):
        a = self.app
        if enabled:
            a.field.configure(padding=0)
            a.chat.configure(highlightthickness=1, highlightbackground=PALETTE["bg"])
        if self.enabled == enabled:
            return
        self.enabled = enabled
        if enabled:
            self.brand.image = symbol(a.root, round(30 * a.ui_scale), "brand")
            self.brand.configure(image=self.brand.image)
            self.brand.pack(before=a.mode_switch, anchor="w", padx=9, pady=(8, 18))
        else:
            self.brand.pack_forget()
        a.mode_switch.configure(height=round((37 if enabled else 30) * a.ui_scale),
                                takefocus=enabled, highlightthickness=1 if enabled else 0,
                                highlightcolor="#4945bd", highlightbackground="white")
        a.model_combo.configure(width=28 if enabled else 34)
        if not enabled:
            self._header(False)
        a.chat.configure(takefocus=True if enabled else "")
        a.new_chat_btn.configure(style="New.Sidebar.TButton" if enabled else "Sidebar.TButton")
        a.new_chat_btn.pack_configure(pady=(5, 6) if enabled else 0)
        a.top_bar.configure(padding=(24, 16, 20, 10) if enabled else (18, 10, 14, 8))
        a.load_btn.configure(style="Load.TButton" if enabled else "Accent.TButton",
                             **icons.opts("play", "accent" if enabled else "accent_fg"))
        for btn in (a.unload_btn, a.sources_btn, a.browser_btn):
            btn.configure(style="Header.TButton" if enabled else "TButton")
        for btn in self.tools:
            btn.configure(style="Tool.TButton" if enabled else "Attach.TButton")
        for item in (a.field, a.send_btn, *self.tools):
            item.pack_forget()
        a._inp_frame.configure(style="Composer.TFrame" if enabled else "TFrame",
                               padding=(12, 8, 12, 10) if enabled else (18, 6, 18, 4))
        a.field.configure(style="ComposerField.TFrame" if enabled else "Input.TFrame",
                          padding=0 if enabled else (round(5 * a.ui_scale) if a.theme.pal else 0))
        a.send_btn.configure(style="Send.Tool.TButton" if enabled else "Accent.TButton", width=0 if enabled else 8)
        a._send_label(a.busy and a.mode == "chat")
        if enabled:
            a.field.pack(side="top", fill="x", pady=(3, 5))
            a.send_btn.pack(side="right")
        else:
            a.send_btn.pack(side="right", fill="y", padx=(8, 0))
        for btn in self.tools:
            if btn != a.talk_btn or a.mode in ("chat", None):
                btn.pack(side="left", fill="y", padx=(0, 8))
        if not enabled:
            a.field.pack(side="left", fill="both", expand=True)
        for w, padding in ((a._meter, (18, 0, 18, 6)), (a.attach_bar, (18, 8, 18, 0))):
            w.configure(padding=(0, 6, 0, 6) if enabled else padding)
        if enabled:
            self.align(a.main_content.winfo_width())
        else:
            for w in (a._meter, a._inp_frame, a.attach_bar):
                if w.winfo_manager():
                    w.pack_configure(padx=0)


class AnswerCards:
    """Nur Schmuck in das bestehende Textfeld einfügen. Link-, Denk-, Auswahl- und Streaming-
    Marken bleiben gültig, auch beim Designwechsel mitten in einer Antwort."""

    def __init__(self, view):
        self.view, self.t = view, view.t
        self.enabled = False
        self.buttons = []
        self.sections = []
        self.edges = {}
        self.width = None
        self.t.tag_configure("card_edge", font=view.f_hair, wrap="none")
        self.t.tag_configure("card_author", font=view.f_small_b, foreground=PALETTE["fg"],
                             background="white", lmargincolor="white", lmargin1=view._s(20),
                             spacing3=view._s(9))
        self.t.tag_configure("card_actions", font=view.f_tiny, foreground=PALETTE["muted"],
                             spacing1=view._s(8), spacing3=view._s(9), spacing2=view._s(4))
        self.t.tag_configure("welcome", justify="center", spacing3=view._s(16))

    def _remove_buttons(self):
        for button in self.buttons:
            button.destroy()
        self.buttons.clear()

    def clear(self):
        self._remove_buttons()
        self.sections.clear()

    def apply(self, enabled):
        if enabled == self.enabled:
            return
        self.enabled = enabled
        v, t, s = self.view, self.t, self.view._s
        paper = "white" if enabled else ""
        inset = s(20) if enabled else 0
        for tag in ("p", "li", "quote", "gap", "md_h1", "md_h2", "md_h3", "th", "td"):
            margin = inset + (s(18) if tag == "quote" else 0)
            t.tag_configure(tag, background=paper, lmargincolor=paper, rmargincolor=paper,
                            lmargin1=margin, lmargin2=margin, rmargin=inset)
        for tag in v._indent_tags:
            self.indent(tag)
        t.tag_configure("placeholder", font=(FAMILY, 20, "bold") if enabled else (FAMILY, 15),
                        spacing1=0 if enabled else s(150))
        t.tag_configure("placeholder_sub", font=(FAMILY, 11 if enabled else 10))
        t.tag_configure("classic_actions", elide=enabled)
        with v._edit():
            if enabled:
                self.avatar = symbol(t, s(26), "avatar")
                self.hero = symbol(t, s(66), "avatar", PALETTE["bg"])
                self.resize()
                # Mehrere Marken können an derselben Stelle liegen. Von hinten her einsetzen.
                for section in reversed(self.sections):
                    self.draw(*section)
            else:
                self._remove_buttons()
                ranges = t.tag_ranges("decoration")
                for start, end in reversed(list(zip(ranges[::2], ranges[1::2]))):
                    t.delete(start, end)
            v._place_column()

    def indent(self, tag):
        _, first, rest = tag.split("_")
        inset = self.view._s(20) if self.enabled else 0
        self.t.tag_configure(tag, lmargin1=int(first) + inset, lmargin2=int(rest) + inset,
                             tabs=(int(rest) + inset,))

    def resize(self):
        if not self.enabled:
            return
        t, s = self.t, self.view._s
        t.tag_configure("welcome", spacing1=max(s(18), (t.winfo_height() - s(190)) // 2))
        width = self.view._area_width() + 4 - 2 * int(t.cget("highlightthickness"))
        if self.width == width:
            return
        self.width = width
        r = s(17)
        # Alle Antworten verwenden dieselben zwei schmalen Bildstreifen.
        rows = []
        for y in range(r):
            half = [bytes(_mix(_rgb(PALETTE["bg"]), (255, 255, 255),
                               min(1, max(0, r + .5 - math.hypot(r - x - .5, r - y - .5))))) for x in range(r)]
            rows.append(b"".join(half) + b"\xff" * (3 * (width - 2 * r)) + b"".join(reversed(half)))
        for kind, pixels in (("start", rows), ("end", rows[::-1])):
            if kind not in self.edges:
                self.edges[kind] = tk.PhotoImage(master=t)
            self.edges[kind].configure(data=_png(width, r, pixels), format="png")

    def add(self, kind, *args):
        mark = f"answer:{len(self.sections)}"
        self.t.mark_set(mark, self.view._at)
        self.t.mark_gravity(mark, "left")
        self.sections.append((mark, kind, args))
        if self.enabled:
            self.draw(mark, kind, args)

    def draw(self, mark, kind, args):
        t = self.t
        at = "decoration_end"
        t.mark_set(at, mark)
        t.mark_gravity(at, "right")
        md = self.view.md
        # Beim nachträglichen Einfügen einer Kopfzeile müssen offene Zeilen und Tabellen
        # dahinter bleiben. Der nächste Teil des Streams ersetzt ab diesen Marken den Text.
        move = []
        if kind == "start" and md:
            marks = [md["mark"]]
            if md["table"]:
                marks.append(f"tbl:{md['table']['n']}")
            move = [m for m in marks if t.compare(m, "==", mark)]
        if kind == "welcome":
            t.image_create(at, image=self.hero)
            t.insert(at, "\n", "welcome")
            t.tag_add("welcome", mark, at)
        elif kind == "actions":
            self.actions(at, *args)
            t.tag_add("card_actions", mark, at)
        else:
            t.image_create(at, image=self.edges[kind])
            t.insert(at, "\n", "card_edge")
            t.tag_add("card_edge", mark, at)
            if kind == "start":
                t.image_create(at, image=self.avatar)
                t.tag_add("card_author", at + "-1c")
                t.insert(at, "  Monhip\n", "card_author")
        t.tag_add("decoration", mark, at)
        for m in move:
            t.mark_set(m, at)
        t.mark_unset(at)

    def actions(self, at, raw, tps, undo, speak):
        t = self.t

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
            t.window_create(at, window=b, padx=self.view._s(3))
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
            t.insert(at, tr('      {0:.1f} Tokens/s', tps).replace(".", ","), "card_actions")
        t.insert(at, "\n", "card_actions")
