"""Seitenleiste „Browser“ rechts im Chat: Tabs, Zeile mit Zurück/Vor/Neu laden/Adresse, darunter die Seite. Ihre Breite
zieht der Nutzer an der Kante zum Chat (Sash). Wartet das Modell auf ihn (Anmeldung, Captcha), steht oben „Fertig –
weiter“. BrowserTools: die Seite des Modells."""

import _tkinter
import re
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
import webbrowser
from dataclasses import dataclass
from pathlib import Path
from tkinter import ttk
from urllib.parse import urlsplit

import browser
import dialogs
import icons
import images
import lokalweb
import plattform
import protokoll
import steuerung
import tor
import web
import webansicht
from chatlayout import name_button
from fehler import ToolError
from i18n import tr
from speicher import size_text
from themes import FAMILY
from widgets import rounded

WIDTH_SHARE = 0.5  # von selbst höchstens dieser Anteil am Fenster; der Chat behält seine Kopfzeile ganz (main_need)
MIN_WIDTH, MAX_WIDTH = 420, 980  # … und mindestens bzw. höchstens so breit (Pixel bei 100 %)
NARROWEST, CHAT_WIDTH = 320, 400  # schmaler lässt sich die Leiste nicht ziehen, und so viel behält immer der Chat
PRESS = 0.05  # Sekunden, die eine Taste unten bleibt
REDRAW = 0.2  # … und die ein nach vorn geholter Tab hat, um sich zu zeichnen
RECHECK = 3000  # so oft (ms) nachsehen, ob Firefox inzwischen installiert ist
MAX_FILES = 3  # so viele Downloads stehen höchstens unten in der Leiste, außer es laufen mehr


@dataclass
class Tab:
    number: int             # bleibt, solange der Tab offen ist
    opener: int | None = None
    url: str = ""
    title: str = ""

    def name(self) -> str:
        blank = self.url in ("", "about:blank")
        return tr('Neuer Tab') if blank else self.title or self.url.split("//")[-1].removeprefix("www.")


class TabStrip(tk.Canvas):
    """Tabs über der Adresse: Ein Klick wechselt, ✕ oder die mittlere Maustaste schließt, + öffnet einen neuen."""

    def __init__(self, app, master, select, close, new):
        s = self.s = app.ui_scale
        super().__init__(master, height=round(32 * s), highlightthickness=1, borderwidth=0, takefocus=True)
        self.app, self.select, self.close, self.new = app, select, close, new
        self.tabs: list[Tab] = []
        self.shown: int | None = None
        self.hover: tuple = (None, False)  # (Nummer des Tabs oder "new", über seinem ✕)
        self.font = tkfont.Font(root=self, family=FAMILY, size=9)
        self._cells: list[tuple[int, float, float]] = []  # (Nummer, x, Breite)
        self._cache: dict = {}
        self.bind("<Configure>", lambda e: self.draw())
        self.bind("<Motion>", lambda e: self._set_hover(self._at(e.x)))
        self.bind("<Leave>", lambda e: self._set_hover((None, False)))
        self.bind("<Button-1>", self._click)
        self.bind("<Button-2>", self._middle)
        for key, step in (("<Left>", -1), ("<Right>", 1), ("<Home>", -99), ("<End>", 99)):
            self.bind(key, lambda e, step=step: self.step(step))
        self.bind("<Delete>", lambda e: self.shown and self.close(self.shown))
        name_button(self, self._hint, lambda: app.theme.pal["look"]["tip"], self._span)

    def update_tabs(self, tabs: list[Tab], shown: int | None):
        self.tabs, self.shown = list(tabs), shown
        self.draw()

    def step(self, step: int):
        """Mit den Pfeiltasten zum Tab daneben."""
        numbers = [tab.number for tab in self.tabs]
        if self.shown in numbers:
            self.select(numbers[max(0, min(len(numbers) - 1, numbers.index(self.shown) + step))])

    # ------------------------------------------------------------ Zeichnen

    def draw(self):
        self.delete("all")
        p, s, w, h = self.app.theme.pal, self.s, self.winfo_width(), self.winfo_height()
        self.configure(background=p["sidebar"], highlightbackground=p["sidebar"], highlightcolor=p["look"]["focus"])
        self._cells = []
        if w <= 1 or not self.tabs:
            return
        gap, size = round(3 * s), h - 2  # size: Höhe eines Tabs und Breite von +
        width = min(round(190 * s), (w - 2 - size) // len(self.tabs) - gap)
        x = 1
        for tab in self.tabs:
            self._cells.append((tab.number, x, width))
            on, (at, cross) = tab.number == self.shown, self.hover
            over = at == tab.number
            fill = p["side_sel"] if on else p["side_hover"] if over else p["sidebar"]
            if on or over:
                rounded(self, self._cache, x, 1, width, size, round(8 * s), fill, p["sidebar"])
            closing = (on or over) and width > 40 * s
            if closing:
                left = x + width - self._cross()
                if cross and over:
                    d = round(20 * s)
                    rounded(self, self._cache, left + (self._cross() - d) / 2 - 2 * s, (h - d) / 2, d, d, round(6 * s),
                            p["side_hover"] if on else p["side_sel"], fill)
                self._icon("close", left + self._cross() / 2 - 2 * s, h / 2, "fg" if cross and over else "muted", 9)
            room = width - 20 * s - (self._cross() - 8 * s if closing else 0)
            self.create_text(x + 10 * s, h / 2, anchor="w", text=self._short(tab.name(), room), font=self.font,
                             fill=p["fg"] if on or over else p["muted"])
            x += width + gap
        if len(self.tabs) < browser.MAX_TABS:
            self._cells.append(("new", x, size))
            if self.hover[0] == "new":
                rounded(self, self._cache, x, 1, size, size, round(8 * s), p["side_hover"], p["sidebar"])
            self._icon("add", x + size / 2, h / 2, "fg" if self.hover[0] == "new" else "muted", 13)

    def _cross(self) -> float:
        return 26 * self.s

    def _icon(self, name: str, x: float, y: float, role: str, size: int):
        if img := icons.image(name, role, size):
            self.create_image(x, y, image=img)
        else:
            self.create_text(x, y, text=icons.GLYPHS[name][1], font=self.font, fill=self.app.theme.pal[role])

    def _short(self, text: str, room: float) -> str:
        if self.font.measure(text) <= room:
            return text
        while text and self.font.measure(text + "…") > room:
            text = text[:-1]
        return text.rstrip() + "…" if text else ""

    # ------------------------------------------------------------ Maus

    def _at(self, x: float) -> tuple:
        for number, left, width in self._cells:
            if left <= x < left + width:
                return number, number != "new" and width > 40 * self.s and x >= left + width - self._cross()
        return None, False

    def _set_hover(self, hover: tuple):
        if hover != self.hover:
            self.hover = hover
            self.configure(cursor="hand2" if hover[0] else "")
            self.draw()
            self.event_generate("<<Hover>>" if hover[0] else "<<Unhover>>")  # Hinweis zeigen bzw. weg

    def _click(self, e):
        number, cross = self._at(e.x)
        if number == "new":
            self.new()
        elif number and cross:
            self.close(number)
        elif number and number != self.shown:
            self.select(number)

    def _middle(self, e):
        number, _cross = self._at(e.x)
        if number and number != "new":
            self.close(number)

    def _hint(self) -> str:
        number, cross = self.hover
        if number == "new":
            return tr('Neuer Tab')
        if cross:
            return tr('Tab schließen')
        return next((tab.name() for tab in self.tabs if tab.number == number), "")

    def _span(self) -> tuple[float, float]:
        """(x, Breite) dessen, worauf die Maus zeigt – dort steht der Hinweis."""
        return next(((x, width) for number, x, width in self._cells if number == self.hover[0]), (0, self.winfo_width()))


class Sash(tk.Canvas):
    """Kante zwischen Chat und Leiste: Ziehen ändert die Breite der Leiste, ein Doppelklick stellt die übliche her."""

    def __init__(self, panel):
        self.app, self.panel = panel.app, panel
        super().__init__(self.app.root, width=round(6 * self.app.ui_scale), height=1, highlightthickness=0,
                         borderwidth=0, cursor="sb_h_double_arrow")
        self._over = False
        self._held: tuple | None = None  # (x der Maus, Breite der Leiste) beim Anfassen
        self.bind("<Configure>", lambda e: self.draw())
        self.bind("<Enter>", lambda e: self.draw(over=True))
        self.bind("<Leave>", lambda e: self.draw(over=False))
        self.bind("<Button-1>", self._hold)
        self.bind("<Double-Button-1>", lambda e: (panel.usual_width(), self._hold(e)))
        self.bind("<B1-Motion>", self._drag)
        self.bind("<ButtonRelease-1>", self._release)

    def draw(self, over: bool | None = None):
        """Eine dünne Linie; unter der Maus und beim Ziehen füllt sie die ganze Kante."""
        self._over = self._over if over is None else over
        p = self.app.theme.pal
        width = self.winfo_width() if self._over or self._held else max(1, round(self.app.ui_scale))
        self.delete("all")
        self.configure(background=p["sidebar"])
        self.create_rectangle(0, 0, width, self.winfo_height(), fill=p["border"], outline="")

    def _hold(self, e):
        self._held = e.x_root, self.panel.width
        self.draw()

    def _drag(self, e):
        if self._held:
            x, width = self._held
            self.panel.set_width(width + x - e.x_root)

    def _release(self, _e):
        held, self._held = self._held, None
        self.draw()
        if held and self.panel.width != held[1]:
            self.panel.keep_width()


class FileRow(ttk.Frame):
    """Eine Datei, die der Nutzer im Browser herunterlädt: Name und Stand, danach „Öffnen“ und „Im Ordner zeigen“."""

    def __init__(self, app, master, path: str, close):
        super().__init__(master, style="Sidebar.TFrame")
        self.path, self.state, self.started = Path(path), "running", time.monotonic()
        self.text = tk.StringVar()

        def button(what, **look) -> ttk.Button:
            return ttk.Button(self, style="Sidebar.TButton", command=what, **look)

        button(close, width=3, **icons.only("close")).pack(side=tk.RIGHT)
        self.buttons = [button(lambda: self._try(plattform.show_in_folder), width=3, **icons.only("folder")),
                        button(lambda: self._try(plattform.open_path), text=tr('Öffnen'))]
        name_button(self.buttons[0], tr('Im Ordner zeigen'), lambda: app.theme.pal["look"]["tip"])
        self.words = ttk.Frame(self, style="Sidebar.TFrame")
        self.words.pack(side=tk.LEFT, fill=tk.X, expand=True)
        ttk.Label(self.words, text=self.path.name, style="SidebarText.TLabel").pack(anchor="w")
        ttk.Label(self.words, textvariable=self.text, style="SidebarMuted.TLabel").pack(anchor="w")

    def update_state(self, state: str, got: int = 0, total: int = 0, problem: str = ""):
        self.state = state
        if state == "running":
            self.text.set(tr('{0} von {1}', size_text(got), size_text(total)) if total else size_text(got))
        elif state == "done":
            self.text.set(size_text(total or got))
            for each in self.buttons:
                each.pack(side=tk.RIGHT, before=self.words)
        else:
            self.text.set({"disk": tr('Nicht gespeichert: Im Ordner „Downloads“ ist kein Platz oder er ist gesperrt.'),
                           "blocked": tr('Nicht gespeichert: Firefox hält die Datei für gefährlich.')}.get(
                problem, tr('Nicht gespeichert: Die Verbindung brach ab.')))

    def _try(self, action):
        try:
            action(str(self.path))
        except (OSError, RuntimeError) as e:
            dialogs.showerror(tr('Browser'), str(e))


class BrowserPanel:
    def __init__(self, app, before, main_need=lambda: 0):
        """before: Hauptbereich (die Leiste liegt rechts daneben); main_need() → so breit muss er mindestens bleiben."""
        self.app = app
        self._main_need = main_need
        self._closing = False
        s = self.s = app.ui_scale
        self.proxy: tor.Proxy | None = None
        self.host = self._new_host()
        self.tabs: list[Tab] = []
        self.shown: int | None = None                 # Nummer des sichtbaren Tabs
        self.visible = False
        self.url_var = tk.StringVar()
        self._address = ""                            # steht so im Feld, bis der Nutzer dort etwas tippt
        self.window: int | None = None                # Fenster von Firefox mit allen Tabs (Windows)
        self._waiting = None                          # wartet darauf, dass jemand Firefox installiert
        self._answer: threading.Event | None = None   # wartet das Modell gerade auf den Nutzer?
        self._result = ""
        self._before = before

        self.outer = ttk.Frame(app.root, style="Sidebar.TFrame")
        self.outer.pack_propagate(False)
        self.width = self._wanted = 0                 # Breite jetzt und die, die sie bei genug Platz hätte (set_width)
        self.sash = Sash(self)
        for each in (before, self.outer):  # auch die Leiste: Bleibt daneben nichts übrig, blendet Tk den Chat nur aus
            each.bind("<Configure>", lambda e: self.visible and self.set_width(), add="+")
        self.strip = TabStrip(app, self.outer, self.show_tab, self.close_tab, self.new_tab)
        head = self.head = ttk.Frame(self.outer, style="Sidebar.TFrame", padding=(8, 8, 8, 6))
        head.pack(side=tk.TOP, fill=tk.X)
        for name, where in (("chev_left", "back"), ("chev_right", "forward"), ("refresh", "reload")):
            ttk.Button(head, style="Sidebar.TButton", width=3, command=lambda where=where: self.host.tell(
                "go", tab=self.shown, where=where), **icons.only(name)).pack(side=tk.LEFT)
        ttk.Button(head, style="Sidebar.TButton", width=3, command=self.hide, **icons.only("close")).pack(
            side=tk.RIGHT)
        ttk.Button(head, style="Sidebar.TButton", width=3, command=self._external, **icons.only("globe")).pack(
            side=tk.RIGHT, padx=(4, 0))
        self.url_entry = ttk.Entry(head, textvariable=self.url_var)
        self.url_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(6, 0))
        self.url_entry.bind("<Return>", lambda e: self.navigate(self.url_var.get()))
        for widget in (self.strip, self.url_entry):  # auf der Seite selbst nimmt sie der Browser
            widget.bind("<Control-t>", lambda e: self.new_tab() or "break")
            widget.bind("<Control-w>", lambda e: self.close_tab(self.shown) or "break")
            widget.bind("<Control-f>", lambda e: self.host.tell("find", tab=self.shown) or "break")
            widget.bind("<F5>", lambda e: self.host.tell("go", tab=self.shown, where="reload") or "break")

        # Hinweis, wenn das Modell auf den Nutzer wartet (Anmeldung, Captcha)
        self.banner = ttk.Frame(self.outer, style="Sidebar.TFrame", padding=(12, 4, 8, 8))
        self.banner_var = tk.StringVar()
        self.banner_text = ttk.Label(self.banner, textvariable=self.banner_var, style="SidebarText.TLabel")
        self.banner_text.pack(side=tk.TOP, anchor="w")
        bb = ttk.Frame(self.banner, style="Sidebar.TFrame")
        bb.pack(side=tk.TOP, anchor="w", pady=(6, 0))
        ttk.Button(bb, text=tr('Fertig – weiter'), style="Accent.TButton", command=lambda: self._finish(True),
                   **icons.opts("check", "accent_fg")).pack(side=tk.LEFT)
        ttk.Button(bb, text=tr('Abbrechen'), command=lambda: self._finish(False)).pack(side=tk.LEFT, padx=(6, 0))

        # Downloads des Nutzers, unten
        self.files = ttk.Frame(self.outer, style="Sidebar.TFrame", padding=(12, 2, 8, 2))
        self.rows: dict[tuple, FileRow] = {}  # (Host, Nummer)

        # Fläche für den Browser; solange er (noch) nicht da ist, ein Hinweis darin
        self.view = app.theme.register_frame(tk.Frame(self.outer, borderwidth=0, highlightthickness=0))
        self.view.pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        self.view.bind("<Configure>", lambda e: self._fit())
        self.stage = app.theme.register_frame(tk.Frame(self.view, borderwidth=0, highlightthickness=0))  # für Firefox
        self.note = ttk.Frame(self.view, padding=20)
        self.note_var = tk.StringVar()
        self.note_text = ttk.Label(self.note, textvariable=self.note_var, style="Muted.TLabel", justify=tk.CENTER)
        self.note_text.pack()
        self.install_btn = ttk.Button(self.note, text=tr('Firefox herunterladen'), style="Accent.TButton",
                                      command=lambda: webbrowser.open(browser.FIREFOX_PAGE),
                                      **icons.opts("download", "accent_fg"))
        self._show_note()

    # ------------------------------------------------------------ Sichtbarkeit

    def show(self):
        if not self.visible:
            self.set_width(round(self.app.cfg["browser_width"] * self.s) or self._usual())
            self.visible = True
            self.outer.pack(side=tk.RIGHT, fill=tk.Y, before=self._before)
            self.sash.pack(side=tk.RIGHT, fill=tk.Y, before=self._before)
            if browser.EMBED and self.shown:
                self.host.tell("show", tab=self.shown)
        self._start()

    def hide(self):
        """Nur zuklappen – der Browser läuft weiter (Anmeldungen, offene Seite bleiben)."""
        if self.visible:
            self.visible = False
            self.outer.pack_forget()
            self.sash.pack_forget()
            if browser.EMBED:
                self.host.tell("hide")
        if self._answer is not None:
            self._finish(False)

    def toggle(self):
        self.hide() if self.visible else self.show()

    # ------------------------------------------------------------ Breite

    def _room(self) -> int:
        """Platz für Chat und Leiste zusammen: was alles andere im Fenster übrig lässt."""
        root = self.app.root
        others = {*root.pack_slaves(), self.sash} - {self._before, self.outer}
        return root.winfo_width() - sum(part.winfo_reqwidth() for part in others)

    def _usual(self) -> int:
        """So breit ist die Leiste, solange der Nutzer nichts anderes gezogen hat."""
        root = self.app.root
        left = self._before.winfo_rootx() - root.winfo_rootx()  # Seitenleiste links
        room = root.winfo_width() - left - self.sash.winfo_reqwidth() - self._main_need()
        width = min(room, round(root.winfo_width() * WIDTH_SHARE), round(MAX_WIDTH * self.s))
        return max(round(MIN_WIDTH * self.s), width)

    def set_width(self, wanted: int | None = None):
        """Leiste auf diese Breite bringen (sonst auf die zuletzt gewünschte), soweit neben dem Chat Platz ist. Nur der
        Chat wird dabei schmaler oder breiter."""
        if wanted is not None:
            self._wanted = wanted
        width = max(round(NARROWEST * self.s), min(self._wanted, self._room() - round(CHAT_WIDTH * self.s)))
        if width != self.width:
            self.width = width
            self.outer.configure(width=width)

    def keep_width(self):
        """Losgelassen: Diese Breite gilt auch beim nächsten Öffnen."""
        self._wanted = self.width
        self.app.cfg["browser_width"] = round(self.width / self.s)
        self.app.save_config()

    def usual_width(self):
        self.app.cfg["browser_width"] = 0
        self.set_width(self._usual())
        self.app.save_config()

    def shutdown(self):
        self._closing = True
        if self._answer is not None:
            self._finish(False)
        # Die Fenster des Browsers liegen in unserem und schließen erst, wenn Tk ihre Nachrichten annimmt – nur diese,
        # denn ein after könnte jetzt noch ein Fenster öffnen
        stopping = threading.Thread(target=self.host.stop, daemon=True)
        stopping.start()
        while stopping.is_alive():
            if not self.app.root.tk.dooneevent(_tkinter.WINDOW_EVENTS | _tkinter.DONT_WAIT):
                stopping.join(0.01)
        if self.proxy:
            self.proxy.close()

    # ------------------------------------------------------------ Browser starten, Ereignisse

    def _new_host(self) -> browser.Host:
        """Ein Browser-Prozess geht bis zu seinem Ende denselben Weg: direkt oder über Tor."""
        if browser.over_tor() and not self.proxy:
            self.proxy = tor.Proxy()

        def on_event(msg: dict):
            self.app.ui(lambda: self._on_event(msg) if self.host is host else None)

        host = browser.Host(on_event, self.proxy if browser.over_tor() else None)
        return host

    def reroute(self):
        """„Suchen über“ ist umgestellt: Der offene Browser ginge noch den alten Weg. Ein neuer fängt leer an, damit
        keine Seite und kein Cookie von einem Weg auf den anderen gerät."""
        old, self.host = self.host, self._new_host()
        self.host.write_start_page(self.app.theme.pal)
        if old.running():
            threading.Thread(target=old.stop, daemon=True).start()
            self._on_event({"event": "exit"})
            if self.visible:
                self._start()

    def _show_note(self, closed: bool = False):
        available = browser.available()
        if available or not plattform.WINDOWS:
            self.install_btn.pack_forget()
        else:
            self.install_btn.pack(pady=(12, 0))
        if not available:
            self.note_var.set(tr('Für den Browser braucht Monhip Firefox von Mozilla, ab Version {0}. Ist er installiert, '
                                 'geht es hier von selbst weiter.', browser.MIN_FIREFOX) if plattform.WINDOWS else
                              tr('Für den Browser braucht Monhip pywebview: {0}', browser.WEBVIEW))
            if self.visible and not self._waiting:
                self._waiting = self.app.root.after(RECHECK, self._recheck)
        elif closed:
            self.note_var.set({
                "direct": tr('Der Browser lässt sich hier nicht über Tor leiten und bleibt deshalb zu.'),
                "failed": tr('Firefox startet nicht. Näheres steht im Fehlerprotokoll in den Einstellungen unter '
                             '„Erweitert“.')}.get(self.host.problem)
                or tr('Der Browser ist zu. Gib oben eine Adresse ein, um ihn wieder zu öffnen.'))
        elif browser.EMBED:
            self.note_var.set(tr('Browser startet …'))
        else:
            self.note_var.set(tr('Der Browser öffnet sich unter Linux als eigenes Fenster.'))
        self.note.place(relx=0.5, rely=0.3, anchor="center")

    def _recheck(self):
        """Inzwischen installiert?"""
        self._waiting = None
        if self.visible and not self._closing:
            self._start()

    def _start(self):
        if self.host.running() or not browser.available():
            if not (browser.EMBED and self.shown):  # sonst läge der Hinweis über der Seite
                self._show_note()
            return
        root = self.app.root
        size = (round(MAX_WIDTH * self.s * 0.8), root.winfo_height())
        pos = (root.winfo_rootx() + root.winfo_width(), root.winfo_rooty())  # Linux: rechts neben Monhip
        try:
            self.host.start(self.app.theme.pal, size, pos, self.app.cfg["web_decline_cookies"], self.stage.winfo_id())
        except OSError as e:
            self.note_var.set(tr('Der Browser ließ sich nicht starten: {0}', e))
            return
        self._show_note()

    def _on_event(self, msg: dict):
        """Ereignisse des Browsers (im Tk-Thread)."""
        if self._closing:
            return
        event, tab = msg.get("event"), self.tab(msg.get("tab"))
        if event == "window":
            self.window = msg["hwnd"]
            self._fit()
        elif event == "tab":
            self._add_tab(msg)
        elif event == "selected" and tab:
            self._mark(tab.number)
        elif event in ("loaded", "title") and tab:
            tab.url, tab.title = msg.get("url") or "", msg.get("title") or ""
            if tab.number == self.shown:
                self._show_address()
            self.strip.update_tabs(self.tabs, self.shown)
        elif event == "closed" and tab:
            self._remove_tab(tab)
        elif event == "file":
            self._show_file(msg)
        elif event == "address":  # Strg+L oder Strg+T auf der Seite
            self.url_entry.focus_force()
            self.url_entry.select_range(0, tk.END)
        elif event == "failed":
            protokoll.record(RuntimeError(f"Firefox startet nicht: {msg.get('text')}"))
        elif event == "exit":
            for row in self.rows.values():
                if row.state == "running":
                    row.update_state("failed")
            self.tabs, self.shown, self.window = [], None, None
            self.stage.place_forget()
            self.strip.pack_forget()
            self._set_address("")
            self._show_note(closed=True)

    # ------------------------------------------------------------ Downloads

    def _show_file(self, msg: dict):
        key = self.host, msg["file"]
        if msg["state"] == "canceled":
            self._drop_file(key)
            return
        if key not in self.rows:
            done = [key for key, row in self.rows.items() if row.state != "running"]
            for old in done[:max(0, len(self.rows) + 1 - MAX_FILES)]:
                self._drop_file(old)
            self.rows[key] = FileRow(self.app, self.files, msg["path"], lambda: self._close_file(key))
            self.rows[key].pack(side=tk.TOP, fill=tk.X, pady=2)
            self.files.pack(side=tk.BOTTOM, fill=tk.X, before=self.view)
        row = self.rows[key]
        row.update_state(msg["state"], msg["got"], msg["total"], msg.get("problem", ""))
        if msg["state"] == "done":
            self.app.notify_done(tr('Heruntergeladen'), row.path.name, row.started)

    def _close_file(self, key: tuple):
        """✕: bricht einen laufenden Download ab, sonst verschwindet nur die Zeile."""
        if self.rows[key].state == "running":
            key[0].tell("cancel", file=key[1])
        else:
            self._drop_file(key)

    def _drop_file(self, key: tuple):
        if row := self.rows.pop(key, None):
            row.destroy()
        if not self.rows:
            self.files.pack_forget()

    # ------------------------------------------------------------ Tabs

    def tab(self, number: int | None) -> Tab | None:
        return next((tab for tab in self.tabs if tab.number == number), None)

    def _add_tab(self, msg: dict):
        tab = Tab(msg["tab"], msg.get("opener"))
        at = next((i + 1 for i, other in enumerate(self.tabs) if other.number == tab.opener), len(self.tabs))
        while tab.opener and at < len(self.tabs) and self.tabs[at].opener == tab.opener:
            at += 1  # neben die Seite, die ihn geöffnet hat, hinter deren übrige
        self.tabs.insert(at, tab)
        if not self.strip.winfo_manager():
            self.strip.pack(side=tk.TOP, fill=tk.X, before=self.head, padx=round(8 * self.s), pady=(round(6 * self.s), 0))
        if msg.get("front", True) or self.shown is None:
            self.show_tab(tab.number)
        self.strip.update_tabs(self.tabs, self.shown)

    def _remove_tab(self, tab: Tab):
        at = self.tabs.index(tab)
        self.tabs.remove(tab)
        if tab.number == self.shown and self.tabs:  # zurück zur Seite, die ihn geöffnet hat, sonst zum Nachbarn
            self.show_tab(tab.opener if self.tab(tab.opener) else self.tabs[min(at, len(self.tabs) - 1)].number)
        self.strip.update_tabs(self.tabs, self.shown)

    def show_tab(self, number: int):
        if self.tab(number):
            self._mark(number)
            self.host.tell("show", tab=number)

    def _mark(self, number: int):
        """Dieser Tab ist jetzt zu sehen."""
        if browser.EMBED and self.shown is None:  # der erste: Erst jetzt ist Firefox fertig, ohne seine Leisten
            self._fit()
            self.note.place_forget()
            self.stage.place(relwidth=1, relheight=1)
        self.shown = number
        self._show_address(switched=True)
        self.strip.update_tabs(self.tabs, number)

    def new_tab(self):
        self.show()
        if len(self.tabs) < browser.MAX_TABS:
            self.host.tell("new")
            self.url_entry.focus_set()

    def close_tab(self, number: int | None):
        """Der letzte Tab bleibt offen und zeigt wieder die Startseite."""
        if number:
            self.host.tell("close", tab=number)

    def _fit(self):
        """Die Seite füllt ihre Fläche, und die Hinweise brechen mit der Breite um."""
        width = self.view.winfo_width()
        browser.fit(self.window, width, self.view.winfo_height())
        self.banner_text.configure(wraplength=max(1, width - 20))  # ohne die Ränder darum
        self.note_text.configure(wraplength=max(1, min(round(420 * self.s), width - 40)))

    def _show_address(self, switched: bool = False):
        """Adresse des sichtbaren Tabs – außer der Nutzer tippt dort gerade und ist noch im selben Tab."""
        tab = self.tab(self.shown)
        typing = self.url_var.get() != self._address and str(self.app.root.tk.call("focus")) == str(self.url_entry)
        if tab and (switched or not typing):
            self._set_address("" if tab.url == "about:blank" else tab.url)

    def _set_address(self, url: str):
        self._address = url
        self.url_var.set(url)

    def refresh_theme(self):
        self.strip.draw()
        self.sash.draw()
        self.host.write_start_page(self.app.theme.pal)

    # ------------------------------------------------------------ Bedienen (Nutzer)

    def navigate(self, url: str):
        try:
            url = browser.normalize_url(url)
        except ToolError as e:
            dialogs.showerror(tr('Browser'), str(e))
            return
        self._set_address(url)
        self.show()
        self.app.root.focus_set()
        self.host.allow(url)
        self.host.tell("go", tab=self.shown, where=url)
        self.host.tell("focus", tab=self.shown)

    def open_link(self, url: str):
        """Link aus einer Antwort oder den Quellen: im eigenen Browser, damit er denselben Weg nimmt wie die Suche. Im
        Standardbrowser nur, wenn es hier nicht geht."""
        local = web.is_local(urlsplit(url).hostname or "") and not browser.own_site(url)
        if (not re.match(r"(?i)https?://", url) or not browser.available()
                or web.tor_enabled() and (local or not browser.over_tor())):
            self._outside(url)
        elif (tab := self.tab(self.shown)) and tab.url not in ("", "about:blank") and len(self.tabs) < browser.MAX_TABS:
            self.show()
            self.host.allow(url)
            self.host.tell("new", url=url)
        else:
            self.navigate(url)

    def _external(self):
        url = self.url_var.get().strip()
        if url.startswith(("http://", "https://")):
            self._outside(url)

    @staticmethod
    def _outside(url: str):
        host = urlsplit(url).hostname  # fehlt bei mailto:
        if not web.tor_enabled() or not host or web.is_local(host) or dialogs.askyesno(tr('Browser'), tr(
                'Dein Standardbrowser geht nicht über Tor: Die Website sieht dort deine IP-Adresse. Trotzdem '
                'öffnen?')):
            webbrowser.open(url)

    # ------------------------------------------------------------ Auf den Nutzer warten

    def ask(self, message: str, answer: threading.Event):
        """Hinweis oben im Browser zeigen (im Tk-Thread); answer wird gesetzt, sobald der Nutzer fertig ist."""
        self._answer, self._result = answer, ""
        self.banner_var.set(message)
        self.banner.pack(side=tk.TOP, fill=tk.X, after=self.head)
        self.show()
        self.app.notify_done(tr('Monhip braucht dich im Browser'), message)

    def _finish(self, done: bool):
        self._result = "done" if done else "cancel"
        self.banner.pack_forget()
        answer, self._answer = self._answer, None
        if answer is not None:
            answer.set()


class BrowserTools:
    """Der Browser für das Modell (Hintergrund-Thread): öffnen, lesen, klicken, eingeben, Bilder der Seite, Maus und
    Tastatur, den Nutzer etwas erledigen lassen."""
    can_see = browser.CAN_SEE

    def __init__(self, panel: BrowserPanel):
        self.panel = panel
        self.app = panel.app
        self.pages: dict[int, dict] = {}   # zuletzt gelesene Seite je Tab (für die Bestätigung: was wird geklickt?)
        self.tab: int | None = None        # Tab, den das Modell zuletzt gelesen hat
        self.working = False               # hat es in dieser Antwort schon einen Tab benutzt?
        self.stop: threading.Event | None = None
        self.news: dict[str, list[str]] = {"messages": [], "errors": [], "files": []}  # fürs Modell noch neu
        self.servers: dict[Path, webansicht.Files] = {}  # für HTML-Dateien, je freigegebenem Ordner

    def begin(self, stop: threading.Event | None):
        """Neue Antwort: Das Modell beginnt in dem Tab, den der Nutzer gerade sieht. stop bricht das Warten ab."""
        self.stop, self.working = stop, False

    def is_open(self) -> bool:
        """Ist die Seitenleiste gerade offen? Dann soll das Modell den Browser auch für Suchen nehmen."""
        return self.panel.visible

    def _ensure(self, url: str | None = None):
        """url: gleich geöffnete Seite, sonst gilt die des Modells."""
        if not browser.available():
            self.app.ui(self.panel.show)
            raise ToolError("Der Browser ist noch nicht eingerichtet. Bitte den Nutzer darum – in der Seitenleiste „Browser“ "
                            "steht, was fehlt –, oder lies die Seite mit fetch_url.")
        tab = self.panel.tab(self.tab) or self.panel.tab(self.panel.shown)
        if browser.over_tor() and not browser.own_site(url or tab and tab.url):
            try:
                web.tor_port()
            except web.TorError as e:  # sonst zeigte der Browser nur, dass die Seite nicht erreichbar ist
                raise ToolError(str(e)) from None
        if not self.panel.host.running() or not self.panel.visible:
            started = threading.Event()
            self.app.ui(lambda: (self.panel.show(), started.set()))
            started.wait(10)

    def _request(self, op: str, **args) -> dict:
        out = self.panel.host.request(op, stop=self.stop, **args) or {}
        for kind, known in self.news.items():
            known += [line for line in out.pop(kind, []) if line not in known]
        return out

    def _news(self) -> str:
        """Meldungsfenster, Fehler und über Tor gesperrte Ports eigener Seiten seit dem letzten Werkzeug."""
        text, self.news = browser.news_text(**self.news), {kind: [] for kind in self.news}
        tab, proxy = self.panel.tab(self.tab), self.panel.host.proxy
        if proxy and proxy.missed:
            ports = sorted(proxy.missed)
            proxy.missed.clear()
            if tab and browser.own_site(tab.url):
                text += (f"\n\nHinweis: Die Seite wollte auch Port {', '.join(map(str, ports))} auf diesem PC erreichen. Über "
                         f"Tor geht das erst, wenn du http://localhost:{ports[0]} einmal mit browser_oeffnen geöffnet hast.")
        return text

    def _number(self, tab) -> int | None:
        """Nummer eines offenen Tabs; ohne Angabe der, in dem das Modell gerade arbeitet, sonst der sichtbare (None)."""
        numbers = [t.number for t in self.panel.tabs]
        if tab in (None, ""):
            return self.tab if self.working and self.tab in numbers else None
        try:
            number = int(tab)
        except (TypeError, ValueError):
            raise ToolError(f"tab ist die Nummer eines Tabs, nicht {tab!r}.") from None
        if number not in numbers:
            raise ToolError(f"Tab {number} gibt es nicht (mehr). {self._open_tabs()}")
        return number

    def _open_tabs(self) -> str:
        return browser.tab_list(self._request("tabs").get("tabs") or [], self.panel.shown)

    def _front(self, tab: int | None):
        """Der Nutzer sieht den Tab, in dem das Modell arbeitet."""
        if tab and tab != self.panel.shown:
            shown = threading.Event()
            self.app.ui(lambda: (self.panel.show_tab(tab), shown.set()))
            shown.wait(5)
            time.sleep(REDRAW)

    def page(self, tab=None) -> dict:
        """Titel und Adresse der Seite, an der das Modell gerade arbeitet."""
        number = self._number(tab) or (self.tab if self.panel.tab(self.tab) else self.panel.shown)
        return next((t for t in self._request("tabs").get("tabs") or [] if t["tab"] == number), {})

    def serve(self, file: Path, root: Path) -> str:
        """Adresse für eine HTML-Datei: Ein kleiner Server liefert sie und was in root liegt aus, bis Monhip endet."""
        if root not in self.servers:
            self.servers[root] = webansicht.Files(root)
        return self.servers[root].url(file)

    def open(self, url: str, new_tab: bool = False) -> str:
        url = browser.normalize_url(url)
        if browser.own_site(url):
            lokalweb.check_url(url)  # nicht die Ports von Monhip selbst
        self._ensure(url)
        tab = self._number(None)
        if new_tab:
            tabs = self._request("tabs").get("tabs") or []
            if len(tabs) > 1 or tabs and tabs[0].get("url") not in ("", "about:blank"):  # sonst ist noch einer frei
                tab = self._request("new").get("tab")
        self._front(tab)
        self.panel.host.allow(url)
        result = self._request("open", tab=tab, url=url, timeout=60)
        text = self.read(tab=result.get("tab"))
        return text if result.get("loaded") else "Hinweis: Die Seite lädt noch.\n\n" + text

    def read(self, start: int = 0, tab=None) -> str:
        self._ensure()
        number = self._number(tab)
        self._front(number)
        page = self._request("read", tab=number)
        if not page.get("title") and not (page.get("text") or "").strip():  # lädt gerade (Weiterleitung)
            self._request("settle", tab=number)
            page = self._request("read", tab=number)
        self.tab, self.working = page.get("tab"), True
        self.pages[self.tab] = page
        return browser.page_text(page, start) + self._news()

    def tabs(self, action: str, tab=None) -> str:
        """Offene Tabs zeigen, zu einem wechseln oder einen schließen."""
        self._ensure()
        action = str(action or "").strip().lower()
        if action.startswith("wechs"):
            return self.read(tab=tab)
        if action.startswith("schl"):
            number = self._number(tab) or self.panel.shown
            self.pages.pop(number, None)
            left = self._request("close", tab=number).get("tabs") or []
            return f"Tab {number} geschlossen. " + browser.tab_list(left)
        return self._open_tabs()

    def describe(self, nr, tab=None) -> str:
        """Was hinter Nummer nr steckt – für die Rückfrage vor dem Klicken bzw. Eingeben."""
        page = self.pages.get(self._number(tab) or self.tab, {})
        item = next((i for i in page.get("items") or [] if i.get("nr") == int(nr)), None)
        where = f"{page.get('title') or ''}\n{page.get('url') or ''}".strip()
        if not item:
            return f"[{nr}]\n{where}"
        return f"[{nr}] {browser.KINDS.get(item.get('kind'), 'Element')}: {item.get('label') or ''}\n{where}"

    def _act(self, op: str, tab, **args) -> tuple[dict, int | None]:
        """Klick oder Eingabe in dem Tab, aus dem die Nummer stammt. → (Ergebnis, Tab, in dem es weitergeht)"""
        self._ensure()
        number = self._number(tab) or (self.tab if self.panel.tab(self.tab) else None)
        self._front(number)
        out = self._request(op, tab=number, **args)
        if out.get("result") == "password":
            raise ToolError("Passwörter gibt der Nutzer selbst ein – bitte ihn mit browser_nutzer_fragen.")
        if out.get("result") == "captcha":
            raise ToolError("Captchas löst der Nutzer selbst – bitte ihn mit browser_nutzer_fragen.")
        if out.get("result") == "missing":
            raise ToolError(f"Element [{args['nr']}] gibt es nicht (mehr) – erst browser_lesen.")
        out["opened"] = self._opened(out)
        return out, out["opened"] or number

    def _opened(self, out: dict) -> int | None:
        """Der Tab, der dabei aufging, fertig geladen – keiner, wenn er nur eine Datei brachte und schon wieder zu ist."""
        number = (out.get("opened") or [None])[-1]
        try:
            return self._request("settle", tab=number) and number if number else None
        except ToolError:
            if self.stop is not None and self.stop.is_set():
                raise
            return None

    def click(self, nr, tab=None) -> str:
        out, number = self._act("click", tab, nr=int(nr))
        done = (f"Geklickt, neuer Tab {number} geöffnet." if out["opened"] else
                "Geklickt, neue Seite geladen." if out.get("navigated") else "Geklickt.")
        return f"{done}\n\n{self.read(tab=number)}"

    def type(self, nr, text: str, enter: bool = False, tab=None) -> str:
        _out, number = self._act("type", tab, nr=int(nr), text=str(text), enter=bool(enter))
        return "Eingegeben." + (f"\n\n{self.read(tab=number)}" if enter else self._news())

    def back(self, tab=None) -> str:
        """Eine Seite zurück, wie der Knopf in der Leiste."""
        out, number = self._act("back", tab)
        return ("Davor war hier keine andere Seite.\n\n" if out.get("result") == "none" else "") + self.read(tab=number)

    # ------------------------------------------------------------ Bild, Maus und Tastatur

    def picture(self, full: bool = False, tab=None) -> tuple[Path, str]:
        """→ (PNG, was darauf zu sehen ist)"""
        self._ensure()
        number = self._number(tab)
        self._front(number)
        path = images.stamped("Browser %f")
        page = self._request("picture", tab=number, path=str(path), full=full, pixels=images.MODEL_PIXELS)
        if page.get("url") in (None, "", "about:blank"):
            raise ToolError("Im Browser ist noch keine Seite offen – erst browser_oeffnen.")
        self.tab, self.working = page.get("tab"), True
        return path, browser.picture_text(page, full) + self._news()

    def plan(self, steps: list[tuple], tab=None) -> str:
        """Die Aktionen für die Rückfrage, bei Klicks mit dem, was gerade an der Stelle liegt."""
        page = self.page(tab)
        labels = {i: self._request("point", tab=page.get("tab"), x=step[1][0], y=step[1][1]).get("label")
                  for i, step in enumerate(steps) if step[0] == "klick"}
        return "\n".join([page.get("title") or "", page.get("url") or "", "", steuerung.summary(steps, labels)]).strip()

    def operate(self, steps: list[tuple], tab=None) -> str:
        """Schritte aus steuerung.parse, einer nach dem anderen: So wirkt „Stopp“ sofort, und keine Taste bleibt unten."""
        for step in steps:
            point = step[1] if step[0] == "klick" else step[2] if step[0] == "scrollen" else None
            if point and not all(0 <= v <= steuerung.SCALE for v in point):
                raise ToolError(f"Punkt {point[0]:.0f}, {point[1]:.0f} liegt außerhalb des Bildes (x und y von 0 bis "
                                f"{steuerung.SCALE}).")
        self._ensure()
        number = self._number(tab) or (self.tab if self.panel.tab(self.tab) else None)
        self._front(number)
        site, done, problem = None, 0, ""

        def do(kind: str, **args):
            nonlocal site
            site = self._request("input", tab=number, kind=kind, site=site, **args).get("site")

        try:
            for step in steps:
                if step[0] == "klick":
                    do("click", x=step[1][0], y=step[1][1], button=step[2], count=2 if step[3] else 1)
                elif step[0] == "scrollen":
                    x, y = step[2] or (steuerung.SCALE / 2, steuerung.SCALE / 2)
                    do("scroll", x=x, y=y, notches=step[1])
                elif step[0] == "text":
                    do("text", text=step[1])
                elif step[0] == "warten":
                    self._pause(step[1] / 1000)
                else:
                    try:
                        do("keys", keys=step[1], down=True)
                        self._pause(step[2] / 1000 if step[0] == "halten" else PRESS)
                    finally:
                        self.panel.host.tell("input", tab=number, kind="keys", keys=step[1], down=False)
                done += 1
        except ToolError as e:
            if not done or self.stop is not None and self.stop.is_set():
                raise
            problem = f" Dann abgebrochen: {e}"
        opened = self._opened(self._request("rest", tab=number)) if site else None  # sonst nur gewartet
        if opened or number:
            self.tab, self.working = opened or number, True
        return (f"{done} von {len(steps)} Aktionen ausgeführt.{problem}" if problem else f"{done} Aktionen ausgeführt.") + (
            f" Dabei ging Tab {opened} auf." if opened else "") + self._news()

    def _pause(self, seconds: float):
        if self.stop is None:
            time.sleep(seconds)
        elif self.stop.wait(seconds):
            raise ToolError("Vom Nutzer gestoppt.")

    def ask_user(self, message: str, stop: threading.Event | None = None) -> str:
        """Hinweis zeigen und warten, bis der Nutzer „Fertig – weiter“ oder „Abbrechen“ drückt (oder gestoppt wird)."""
        self._ensure()
        self._front(self._number(None))
        answer = threading.Event()
        self.app.ui(self.panel.ask, str(message).strip() or tr('Bitte im Browser weitermachen.'), answer)
        while not answer.wait(0.25):
            if stop is not None and stop.is_set():
                self.app.ui(self.panel._finish, False)
                return "Abgebrochen (Antwort gestoppt)."
        if self.panel._result != "done":
            return "Der Nutzer hat abgebrochen."
        return "Der Nutzer ist fertig.\n\n" + self.read()
