"""Seitenleiste „Browser“ rechts im Chat: Tabs, Zeile mit Zurück/Vor/Neu laden/Adresse, darunter die Seite. Wartet das
Modell auf den Nutzer (Anmeldung, Captcha), steht oben „Fertig – weiter“. BrowserTools: die Seite des Modells."""

import _tkinter
import threading
import tkinter as tk
import tkinter.font as tkfont
import webbrowser
from dataclasses import dataclass
from tkinter import ttk

import browser
import dialogs
import icons
import plattform
import tor
import web
from chatlayout import name_button
from fehler import ToolError
from i18n import tr
from themes import FAMILY
from widgets import rounded

WIDTH_SHARE = 0.5  # höchstens dieser Anteil am Fenster; der Chat behält seine Kopfzeile ganz (main_need)
MIN_WIDTH, MAX_WIDTH = 420, 980  # Breite höchstens bzw. mindestens (Pixel bei 100 %)


@dataclass
class Tab:
    number: int             # bleibt, solange der Tab offen ist
    hwnd: int | None        # sein Fenster (Windows)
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
        self._installing = False
        self._answer: threading.Event | None = None   # wartet das Modell gerade auf den Nutzer?
        self._result = ""
        self._before = before

        self.outer = ttk.Frame(app.root, style="Sidebar.TFrame", width=round(620 * s))
        self.outer.pack_propagate(False)
        self.sep = ttk.Separator(app.root, orient=tk.VERTICAL)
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
        for widget in (self.strip, self.url_entry):
            widget.bind("<Control-t>", lambda e: self.new_tab() or "break")
            widget.bind("<Control-w>", lambda e: self.close_tab(self.shown) or "break")

        # Hinweis, wenn das Modell auf den Nutzer wartet (Anmeldung, Captcha)
        self.banner = ttk.Frame(self.outer, style="Sidebar.TFrame", padding=(12, 4, 8, 8))
        self.banner_var = tk.StringVar()
        ttk.Label(self.banner, textvariable=self.banner_var, style="SidebarText.TLabel", wraplength=round(560 * s),
                  justify=tk.LEFT).pack(side=tk.TOP, anchor="w")
        bb = ttk.Frame(self.banner, style="Sidebar.TFrame")
        bb.pack(side=tk.TOP, anchor="w", pady=(6, 0))
        ttk.Button(bb, text=tr('Fertig – weiter'), style="Accent.TButton", command=lambda: self._finish(True),
                   **icons.opts("check", "accent_fg")).pack(side=tk.LEFT)
        ttk.Button(bb, text=tr('Abbrechen'), command=lambda: self._finish(False)).pack(side=tk.LEFT, padx=(6, 0))

        # Fläche für den Browser; solange er (noch) nicht da ist, ein Hinweis darin
        self.view = app.theme.register_frame(tk.Frame(self.outer, borderwidth=0, highlightthickness=0))
        self.view.pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        self.view.bind("<Configure>", lambda e: self._fit())
        self.note = ttk.Frame(self.view, padding=20)
        self.note_var = tk.StringVar()
        ttk.Label(self.note, textvariable=self.note_var, style="Muted.TLabel", wraplength=round(420 * s),
                  justify=tk.CENTER).pack()
        self.install_btn = ttk.Button(self.note, text=tr('Browser einrichten'), style="Accent.TButton",
                                      command=self.install, **icons.opts("download", "accent_fg"))
        self._show_note()

    # ------------------------------------------------------------ Sichtbarkeit

    def show(self):
        if not self.visible:
            self.visible = True
            root = self.app.root
            left = self._before.winfo_rootx() - root.winfo_rootx()  # Seitenleiste links
            room = root.winfo_width() - left - self._main_need()
            width = min(room, round(root.winfo_width() * WIDTH_SHARE), round(MAX_WIDTH * self.s))
            self.outer.configure(width=max(round(MIN_WIDTH * self.s), width))
            self.outer.pack(side=tk.RIGHT, fill=tk.Y, before=self._before)
            self.sep.pack(side=tk.RIGHT, fill=tk.Y, before=self._before)
        self._start()

    def hide(self):
        """Nur zuklappen – der Browser läuft weiter (Anmeldungen, offene Seite bleiben)."""
        if self.visible:
            self.visible = False
            self.outer.pack_forget()
            self.sep.pack_forget()
        if self._answer is not None:
            self._finish(False)

    def toggle(self):
        self.hide() if self.visible else self.show()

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
        if not browser.available():
            self.note_var.set(tr('Für den Browser braucht Monhip die Zusatzbibliothek pywebview (einmalig, etwa 20 MB).')
                              if plattform.WINDOWS else
                              tr('Für den Browser braucht Monhip pywebview: sudo apt install {0}', browser.LINUX_PACKAGES))
            if plattform.WINDOWS:
                self.install_btn.pack(pady=(12, 0))
        elif closed:
            self.note_var.set(tr('Der Browser lässt sich hier nicht über Tor leiten und bleibt deshalb zu.')
                              if self.host.problem else
                              tr('Der Browser ist zu. Gib oben eine Adresse ein, um ihn wieder zu öffnen.'))
        elif not browser.EMBED:
            self.note_var.set(tr('Der Browser öffnet sich unter Linux als eigenes Fenster.'))
            self.install_btn.pack_forget()
        else:
            self.note_var.set(tr('Browser startet …'))
            self.install_btn.pack_forget()
        self.note.place(relx=0.5, rely=0.3, anchor="center")

    def _start(self):
        if self.host.running() or not browser.available():
            self._show_note()
            return
        root = self.app.root
        size = (round(MAX_WIDTH * self.s * 0.8), root.winfo_height())
        pos = (root.winfo_rootx() + root.winfo_width(), root.winfo_rooty())  # Linux: rechts neben Monhip
        try:
            self.host.start(self.app.theme.pal, size, pos, self.app.cfg["web_decline_cookies"])
        except OSError as e:
            self.note_var.set(tr('Der Browser ließ sich nicht starten: {0}', e))
            return
        self._show_note()

    def _on_event(self, msg: dict):
        """Ereignisse des Browsers (im Tk-Thread)."""
        if self._closing:
            return
        event, tab = msg.get("event"), self.tab(msg.get("tab"))
        if event == "tab":
            self._add_tab(msg)
        elif event in ("loaded", "title") and tab:
            tab.url, tab.title = msg.get("url") or "", msg.get("title") or ""
            if tab.number == self.shown:
                self._show_address()
            self.strip.update_tabs(self.tabs, self.shown)
        elif event == "closed" and tab:
            self._remove_tab(tab)
        elif event == "exit":
            self.tabs, self.shown = [], None
            self.strip.pack_forget()
            self._set_address("")
            self._show_note(closed=True)

    # ------------------------------------------------------------ Tabs

    def tab(self, number: int | None) -> Tab | None:
        return next((tab for tab in self.tabs if tab.number == number), None)

    def _add_tab(self, msg: dict):
        tab = Tab(msg["tab"], msg.get("hwnd"), msg.get("opener"))
        at = next((i + 1 for i, other in enumerate(self.tabs) if other.number == tab.opener), len(self.tabs))
        while tab.opener and at < len(self.tabs) and self.tabs[at].opener == tab.opener:
            at += 1  # neben die Seite, die ihn geöffnet hat, hinter deren übrige
        self.tabs.insert(at, tab)
        browser.embed(tab.hwnd, self.view.winfo_id())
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
        tab, before = self.tab(number), self.tab(self.shown)
        if tab is None:
            return
        self.shown = number
        if browser.EMBED:
            self._fit()
            browser.show(tab.hwnd)
            if before and before is not tab:
                browser.show(before.hwnd, False)
            self.note.place_forget()
        self.host.tell("show", tab=number)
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
        if tab := self.tab(self.shown):
            browser.fit(tab.hwnd, self.view.winfo_width(), self.view.winfo_height())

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
        self.host.write_start_page(self.app.theme.pal)

    def install(self):
        if self._installing:
            return
        self._installing = True
        self.install_btn.state(["disabled"])
        self.note_var.set(tr('Installiere pywebview … (das dauert etwa eine Minute)'))

        def done(_result, error):
            self._installing = False
            self.install_btn.state(["!disabled"])
            if error:
                self.note_var.set(error)
                return
            self.install_btn.pack_forget()
            self._start()

        self.app.background(browser.install, done)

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
        self.host.tell("go", tab=self.shown, where=url)

    def _external(self):
        url = self.url_var.get().strip()
        if not url.startswith(("http://", "https://")):
            return
        if not browser.over_tor() or dialogs.askyesno(tr('Browser'), tr(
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
    """Der Browser für das Modell (Hintergrund-Thread): öffnen, lesen, klicken, eingeben, den Nutzer etwas erledigen
    lassen."""

    def __init__(self, panel: BrowserPanel):
        self.panel = panel
        self.app = panel.app
        self.pages: dict[int, dict] = {}   # zuletzt gelesene Seite je Tab (für die Bestätigung: was wird geklickt?)
        self.tab: int | None = None        # Tab, den das Modell zuletzt gelesen hat
        self.working = False               # hat es in dieser Antwort schon einen Tab benutzt?
        self.stop: threading.Event | None = None

    def begin(self, stop: threading.Event | None):
        """Neue Antwort: Das Modell beginnt in dem Tab, den der Nutzer gerade sieht. stop bricht das Warten ab."""
        self.stop, self.working = stop, False

    def is_open(self) -> bool:
        """Ist die Seitenleiste gerade offen? Dann soll das Modell den Browser auch für Suchen nehmen."""
        return self.panel.visible

    def _ensure(self):
        if not browser.available():
            self.app.ui(self.panel.show)
            raise ToolError(
                "Der Browser ist noch nicht eingerichtet. Bitte den Nutzer, ihn in der Seitenleiste „Browser“ "
                "einzurichten (Knopf „Browser einrichten“), oder lies die Seite mit fetch_url.")
        if browser.over_tor():
            try:
                web.tor_port()
            except web.TorError as e:  # sonst zeigte der Browser nur, dass die Seite nicht erreichbar ist
                raise ToolError(str(e)) from None
        if not self.panel.host.running() or not self.panel.visible:
            started = threading.Event()
            self.app.ui(lambda: (self.panel.show(), started.set()))
            started.wait(10)

    def _request(self, op: str, **args) -> dict:
        return self.panel.host.request(op, stop=self.stop, **args) or {}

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
            self.app.ui(self.panel.show_tab, tab)

    def open(self, url: str, new_tab: bool = False) -> str:
        url = browser.normalize_url(url)
        self._ensure()
        tab = self._number(None)
        if new_tab:
            tabs = self._request("tabs").get("tabs") or []
            if len(tabs) > 1 or tabs and tabs[0].get("url") not in ("", "about:blank"):  # sonst ist noch einer frei
                tab = self._request("new").get("tab")
        self._front(tab)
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
        return browser.page_text(page, start)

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
        if out.get("result") == "missing":
            raise ToolError(f"Element [{args['nr']}] gibt es nicht (mehr) – erst browser_lesen.")
        opened = (out.get("opened") or [None])[-1]
        if opened:
            self._request("settle", tab=opened)
        return out, opened or number

    def click(self, nr, tab=None) -> str:
        out, number = self._act("click", tab, nr=int(nr))
        done = (f"Geklickt, neuer Tab {number} geöffnet." if out.get("opened") else
                "Geklickt, neue Seite geladen." if out.get("navigated") else "Geklickt.")
        return f"{done}\n\n{self.read(tab=number)}"

    def type(self, nr, text: str, enter: bool = False, tab=None) -> str:
        _out, number = self._act("type", tab, nr=int(nr), text=str(text), enter=bool(enter))
        return "Eingegeben." + (f"\n\n{self.read(tab=number)}" if enter else "")

    def back(self, tab=None) -> str:
        """Eine Seite zurück, wie der Knopf in der Leiste."""
        out, number = self._act("back", tab)
        return ("Davor war hier keine andere Seite.\n\n" if out.get("result") == "none" else "") + self.read(tab=number)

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
