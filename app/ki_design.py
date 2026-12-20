"""Chatansicht: Antwortkarten, runder Senden-Knopf, Hinweise an den Knöpfen und die Breite von Kopfzeile und Eingabe.
Farben: themes.THEMES[…]["look"]."""
import functools
import math
import tkinter as tk
from tkinter import ttk

import icons
from chatview import MAX_COLUMN
from i18n import tr
from themes import FAMILY, _mix, _pixels, _png, _rgb
from widgets import bind_wheel

TEXT_TAGS = ("p", "li", "quote", "gap", "md_h1", "md_h2", "md_h3", "th", "td")  # auf der Karte
RULE_TAGS = ("hr", "trule", "trule_soft")
TIP = ("#3b3a36", "#ece9e1")  # Hinweise an den Knöpfen: Fläche und Schrift


@functools.lru_cache(maxsize=8)
def _send_png(size, stop, under, colors, glyph, shade=None):
    """Runder Senden-Knopf mit Pfeil bzw. Stopp. Auch ohne Pillow (Windows) kantengeglättet. shade: dunkler bei
    Fokus."""
    paper, white = _rgb(under), _rgb(glyph)
    left, right = ((_mix(_rgb(c), _rgb(shade), 0.6) if shade else _rgb(c)) for c in colors)
    half, pen = size / 2, 0.031 * size
    lines = [(x * size, y * size, vx * size, vy * size, (vx * vx + vy * vy) * size * size)
             for x, y, vx, vy in ((0, 0.21, 0, -0.42), (0, -0.21, -0.18, 0.18), (0, -0.21, 0.18, 0.18))]
    reach = 0.33 * size  # weiter außen liegt kein Teil des Zeichens

    def pixel(x, y):
        dx, dy = x - half, y - half
        ax, ay = abs(dx), abs(dy)
        edge = half - math.hypot(ax, ay) + 0.5
        if edge <= 0:
            return paper
        color = _mix(left, right, (x + y) / (size * 2))
        if ax < reach and ay < reach:
            if stop:
                ink = 0.16 * size - max(ax, ay) + 0.5
            else:
                near = reach
                for lx, ly, vx, vy, square in lines:
                    px, py = dx - lx, dy - ly
                    t = min(1, max(0, (vx * px + vy * py) / square))
                    near = min(near, math.hypot(px - t * vx, py - t * vy))
                ink = pen - near + 0.5
            if ink > 0:
                color = _mix(color, white, min(1, ink))
        return color if edge >= 1 else _mix(paper, color, edge)

    return _png(size, size, _pixels(size, size, pixel))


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
        tk.Label(tip, text=text or label, bg=TIP[0], fg=TIP[1], font=(FAMILY, 9), padx=8, pady=4).pack()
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
    """Kopfzeile und Eingabe an die Breite des Chats anpassen, beim Designwechsel umfärben."""

    def __init__(self, app):
        self.app = app
        self.pal = None
        self.compact = False
        self.send_images = {}
        for btn, label in ((app.unload_btn, tr("Modell entladen")), (app.sources_btn, tr("Quellen & Recherche")),
                           (app.browser_btn, tr("Browser")), (app.attach_btn, tr("Dateien anhängen")),
                           (app.mic_btn, tr("Diktieren")), (app.talk_btn, tr("Gesprächsmodus")),
                           (app.send_btn, tr("Senden"))):
            name_button(btn, label)
        app.main_content.bind("<Configure>", lambda e: self.align(e.width), add="+")

    def send_image(self, stop):
        if stop not in self.send_images:
            look, size = self.pal["look"], round(38 * self.app.ui_scale)
            normal, active = [tk.PhotoImage(master=self.app.root, format="png", data=_send_png(
                size, stop, self.pal["surface"], look["send"], look["glyph"], shade))
                for shade in (None, look["send_focus"])]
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
        if width <= 1:  # noch nicht angezeigt
            return
        a = self.app
        self._header(width < round(760 * a.ui_scale))
        sb = a.view._sb.winfo_reqwidth()
        margin = max(round(24 * a.ui_scale), (width - sb - round(MAX_COLUMN * a.ui_scale)) // 2)
        for w in (a._inp_frame, a.attach_bar, a._meter):
            if w.winfo_manager():
                w.pack_configure(padx=(margin, margin + sb))

    def apply(self, pal):
        a = self.app
        a.chat.configure(highlightthickness=1, highlightbackground=pal["bg"])
        a.mode_switch.configure(highlightcolor=pal["look"]["focus"], highlightbackground=pal["sidebar"])
        if self.pal is not pal:
            self.pal = pal
            _keep, self.send_images = self.send_images, {}  # leben, bis der Knopf ein neues Bild hat (sonst Tk-Fehler)
            a._send_label(a.busy and a.mode == "chat")


class AnswerCards:
    """Karten um die Antworten im Einzelchat: runder Rand, Name und Knöpfe direkt im Textfeld des Verlaufs."""

    def __init__(self, view):
        self.view, self.t = view, view.t
        self.pal = None
        self.buttons = []
        self.edges = {}
        self.width = None
        s, T = view._s, self.t.tag_configure
        inset = view.inset = s(20)
        T("card_edge", font=view.f_hair, wrap="none")
        T("card_author", font=view.f_small_b, lmargin1=inset, spacing3=s(9))
        T("card_actions", font=view.f_tiny, spacing1=s(8), spacing3=s(9), spacing2=s(4))
        for tag in TEXT_TAGS:
            margin = inset + (s(18) if tag == "quote" else 0)
            T(tag, lmargin1=margin, lmargin2=margin, rmargin=inset)
        for tag in RULE_TAGS:  # Linien enden wie der Text vor dem Kartenrand
            T(tag, lmargin1=inset, rmargin=inset)
        T("placeholder", font=(FAMILY, 20, "bold"))
        T("placeholder_sub", font=(FAMILY, 11))

    def clear(self):
        for button in self.buttons:
            button.destroy()
        self.buttons.clear()

    def apply(self, pal):
        if pal is self.pal:
            return
        self.pal, self.width = pal, None
        T, paper = self.t.tag_configure, pal["surface"]
        T("card_author", foreground=pal["fg"], background=paper, lmargincolor=paper)
        T("card_actions", foreground=pal["muted"])
        for tag in TEXT_TAGS:
            T(tag, background=paper, lmargincolor=paper, rmargincolor=paper)
        for tag in RULE_TAGS:
            T(tag, lmargincolor=paper, rmargincolor=paper)
        self.resize()

    def resize(self):
        if not self.pal:
            return
        t, s = self.t, self.view._s
        t.tag_configure("placeholder", spacing1=max(s(18), (t.winfo_height() - s(110)) // 2))  # leerer Chat: mittig
        width = self.view._area_width() + 4 - 2 * int(t.cget("highlightthickness"))
        if self.width == width:
            return
        self.width = width
        r = s(17)
        # Alle Antworten verwenden dieselben zwei schmalen Bildstreifen.
        rows, bg, paper = [], _rgb(self.pal["bg"]), _rgb(self.pal["surface"])
        for y in range(r):
            half = [bytes(_mix(bg, paper, min(1, max(0, r + .5 - math.hypot(r - x - .5, r - y - .5)))))
                    for x in range(r)]
            rows.append(b"".join(half) + bytes(paper) * (width - 2 * r) + b"".join(reversed(half)))
        for kind, pixels in (("start", rows), ("end", rows[::-1])):
            if kind not in self.edges:
                self.edges[kind] = tk.PhotoImage(master=t)
            self.edges[kind].configure(data=_png(width, r, pixels), format="png")

    def edge(self, kind):
        """Oberer Rand mit Namen („start“) bzw. unterer Rand („end“) einer Karte an der Schreibstelle."""
        t, at = self.t, self.view._at
        begin = t.index(at)
        t.image_create(at, image=self.edges[kind])
        t.insert(at, "\n", "card_edge")
        t.tag_add("card_edge", begin, at)
        if kind == "start":
            t.insert(at, "Monhip\n", "card_author")

    def actions(self, raw, tps, undo, speak):
        """Knöpfe unter einer fertigen Antwort."""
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
        t.tag_add("card_actions", begin, at)
