"""Monhip: lokale GGUF-Modelle laden, chatten und als Agent arbeiten lassen (Aufbau: siehe CLAUDE.md)."""

import queue
import secrets
import sys
import threading
import time
import tkinter as tk
from collections import deque
from datetime import datetime, timedelta
from pathlib import Path
from tkinter import filedialog, ttk
from tkinter import font as tkfont

import plattform
import protokoll
import zweitstart
from i18n import error_text, initialize, tr

# vor den übrigen Modulen: sie übersetzen schon beim Import
plattform.DATA_DIR.mkdir(parents=True, exist_ok=True)
initialize(plattform.DATA_DIR / "config.json")
if __name__ == "__main__":  # … und brauchen eine halbe Sekunde
    if not zweitstart.first():
        sys.exit()
    protokoll.install()

import browserpanel
import chatlayout
import chats
import checkpoints
import context
import denkstufen
import dialogs
import documents
import experte
import filedrop
import icons
import images
import konfig
import llamacpp
import medien
import prozesse
import quellen
import rechenstand
import rechenstation
import rechenstation_netz as station_net
import reminders
import rueckfrage
import sprachausgabe
import spracherkennung as speech
import teamwork_netz as room_net
import teamwork_projekt as projekt
import tor
import web
from antwort import AntwortMixin
from backend import LlamaServer, model_name
from chatview import ChatView
from context import TIME_FMT
from einstellungen import EinstellungenMixin
from expertenmodus import ExpertenModusMixin
from fehler import ToolError
from konfig import load_config, same_path
from modelle import ModelleMixin
from speicher import size_text
from sprache import SpracheMixin
from teamwork import RoomMode
from themes import FAMILY, ThemeManager, hover_row, mix_hex, start_key
from werkzeugtexte import describe_call, format_args, result_ok
from widgets import (ActionBox, EditMenu, GrowingText, LevelSlider, ModeSwitch, PopupMenu, bar_png, bind_right_click,
                     scrolled)

VERSION = "0.2.0"  # daran erkennt das Update ein neues Release
ICON_FILE = Path(__file__).resolve().with_name("monhip.ico")
MAX_ATTACHMENTS = 10
NOTIFY_AFTER = 15  # Sekunden: was schneller fertig ist, meldet sich nicht
STACK_SETTLE_MS = 300  # so lange nach dem Ziehen am Fenster kommen die verdeckten Bereiche zurück …
STACK_STARTUP_MS = 1500  # … bzw. nach dem Start
METER_PAD = 6  # Abstand über und unter der Kontextanzeige


def _ico_png(path: Path) -> str:
    """Größtes PNG in einer .ico-Datei (base64): Fenstersymbol unter Linux."""
    import base64
    import struct
    data = path.read_bytes()
    count = struct.unpack("<H", data[4:6])[0]
    best = None
    for i in range(count):
        size, offset = struct.unpack("<II", data[14 + 16 * i:22 + 16 * i])
        if data[offset:offset + 4] == b"\x89PNG" and (best is None or size > best[0]):
            best = (size, offset)
    if not best:
        raise ValueError("Kein PNG in der .ico-Datei.")
    return base64.b64encode(data[best[1]:best[1] + best[0]]).decode("ascii")


class App(EinstellungenMixin, ModelleMixin, SpracheMixin, ExpertenModusMixin, AntwortMixin):
    """Hauptfenster. Größere Teile stehen in den Mixins (self ist dort die App)."""

    version = VERSION  # für einstellungen.py; VERSION oben liest der Release-Workflow

    def __init__(self, root: tk.Tk):
        self.root = root
        self.cfg = load_config()
        if not self.cfg["client_id"]:
            self.cfg["client_id"] = secrets.token_hex(8)
        web.use_tor(self.cfg.get("web_route") == "tor")  # alle Internetzugriffe der KI
        self.tor_proc = tor.TorProcess(lambda t: self.events.put(("log", t)))  # Monhips eigenes Tor
        self._tor_job: threading.Event | None = None  # läuft gerade das Einrichten bzw. Starten von Tor?
        self.app_dir = konfig.APP_DIR
        self.mode = None                 # "chat" | "room" | "images" (set_mode)
        self._main_size, self._stack_slim, self._stack_job = None, False, None
        self._chat_title = tr('Neuer Chat')
        self.events: queue.Queue = queue.Queue()
        self.server = LlamaServer(lambda t: self.events.put(("log", t)))
        self.server.slot_dir = rechenstand.DIR if self.cfg.get("kv_save", True) else None
        self._kv_chat: str | None = None   # dieser Chat liegt auf Platz rechenstand.SLOT des Servers
        self._kv_lock = threading.Lock()    # Speichern/Wiederherstellen und Senden nie gleichzeitig
        self._start_tokens = 0              # so lang ist der Anfang, den alle Chats gemeinsam haben
        self._start_saved = False           # … und liegt schon auf der Platte
        self._kv_saving: threading.Thread | None = None     # speichert gerade einen Rechenstand
        self._kv_restoring: threading.Thread | None = None  # lädt gerade einen
        self._ahead: tuple | None = None    # wofür read_ahead zuletzt lief
        self._ahead_stop = threading.Event()
        self._title_stop = threading.Event()
        self._think_job = None              # nach dem Bewegen des Denkreglers
        self.servers = llamacpp.find_llama_servers()
        self._downloads: dict[str, threading.Event] = {}  # laufende Downloads → Abbruch-Signal
        self.recorder = speech.Recorder()
        self._transcribing = False  # das Mikrofon ist aus, aber die letzten Wörter fehlen noch
        self._spoken = ""           # diktierte Wörter im Eingabefeld, die sich noch ändern können
        self._send_spoken = None    # mitten im Diktat auf „Senden“ gedrückt: in diesem Chat
        self.speaker = sprachausgabe.Speaker(on_error=lambda text: self.ui(self._tts_error, text),
                                             log=lambda t: self.events.put(("log", t)))
        self._tts_live = False   # die laufende Antwort wird schon beim Entstehen vorgelesen
        self.background(images.cleanup_temp)
        self.models: list[Path] = []
        self.remote_models: list[station_net.RemoteModel] = []  # Modelle gekoppelter Rechenstationen
        self.sel_model: Path | station_net.RemoteModel | None = None
        self._loading: threading.Event | None = None  # Abbruch-Signal des laufenden Ladens
        self.history: list[dict] = []
        self.chat_data: dict | None = None  # None = noch nicht gespeichert
        self.graphic_figures: dict[str, set[str]] = {}  # je Chat: Figuren, die das Bildmodell schon gemalt hat
        self.stop_event = threading.Event()
        self.load_cancel = threading.Event()
        self.busy = False
        self.stream_q: deque = deque()  # Chat-Ereignisse, daraus wird gleichmäßig „getippt“
        self.turn: dict = {}             # Zustand der laufenden Antwort
        self._draining = False
        self._poll_cost = 0.0            # geglättete Dauer von _poll_once in Sekunden
        self.attachments: list[dict] = []
        self.quote: str | None = None    # „Antworten“ auf eine markierte Stelle
        self.expert_job: experte.Job | None = None   # laufende Auswertung (Experten-Modus)
        self._expert_job_chat: str | None = None      # … dieses Chats
        self._expert_text = ""                        # ihr Fortschritt
        self._expert_paused = False                   # „Pausieren“ ist angekommen
        self._ctx: tuple[int | None, bool] = (None, False)  # belegte Tokens, genau gemessen?
        self._meter_gen = 0              # ältere Schätzungen überschreiben keine neueren Messungen
        self._hover = None
        self._pointer = None             # Chat unter dem Mauszeiger
        self._menu_item = None           # Chat mit offenem Menü
        self._dots: set = set()          # Chats, bei denen „•••“ steht
        self._ctx_item = None
        self._tree_rows = self._expert_rows = None  # zuletzt gezeigte Zeilen der beiden Chatlisten
        self.sources_win = None
        self.dl_win = None

        try:
            root.attributes("-alpha", 0.0)  # unsichtbar aufbauen, fertig gefärbt einblenden
        except tk.TclError:
            pass
        root.title("Monhip")
        try:
            if plattform.WINDOWS:
                root.iconbitmap(default=str(ICON_FILE))  # auch für alle Dialoge
            else:  # X11/Wayland können keine .ico
                self._icon = tk.PhotoImage(master=root, data=_ico_png(ICON_FILE))
                root.iconphoto(True, self._icon)
        except (tk.TclError, OSError, ValueError):
            pass
        root.minsize(900, 600)
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.theme = ThemeManager(root)
        self.ui_scale = max(1.0, float(root.tk.call("tk", "scaling")) / 1.333)
        # Platz für die Teamwork-Seitenleiste, höchstens der Bildschirm
        root.geometry(f"{min(round(1320 * self.ui_scale), root.winfo_screenwidth() - 40)}x"
                      f"{min(round(980 * self.ui_scale), root.winfo_screenheight() - 90)}")
        dialogs.setup(root, self.theme, self.ui_scale)
        self.edit_menu = EditMenu(root, self.ui_scale, (tr('Ausschneiden'), tr('Kopieren'), tr('Einfügen'),
                                                        tr('Alles markieren')), self.theme.register_menu)
        self._chip_fonts = (tkfont.Font(font=(FAMILY, 9)), tkfont.Font(font=(FAMILY, 8)))

        self._build_sidebar()
        self._build_main()
        self.images = medien.ImageMode(self, self.image_side, self.main_frame)
        self.layout = chatlayout.Layout(self)
        self._build_settings()
        self.set_theme(start_key(self.cfg["theme"]), save=False)
        self.sources = quellen.SourcePanel(self, before=self.main_frame)
        self._sources_open = False           # vor dem Wechsel in einen anderen Bereich offen?
        self.browser = browserpanel.BrowserPanel(self, before=self.main_frame,
                                                 main_need=lambda: self.top_bar.winfo_reqwidth())
        self.browser_tools = browserpanel.BrowserTools(self.browser)
        self._browser_in: set[str] = set()   # Bereiche, in denen der Browser offen war
        self.station = rechenstation.Rechenstation(self)  # vor RoomMode: dessen Leiste zeigt sie
        self.room = RoomMode(self, self.room_side, self.room_view)
        self.refresh_models()
        self.station.startup()
        self.refresh_chat_list()
        self.new_chat()
        self.set_mode(self.cfg.get("mode", "chat"))
        self._slim_stack(STACK_STARTUP_MS)
        self.main_frame.bind("<Configure>", self._on_main_resize, add="+")
        for key in ("<Control-n>", "<Command-n>") if plattform.MAC else ("<Control-n>",):
            root.bind(key, lambda e: self.images.new_image() if self.mode == "images" else self.new_chat())
        root.after(300, lambda: filedrop.enable_drop(root, self._on_drop))
        self.root.after(50, self._poll_events)
        self.root.after(3000, self._check_reminders)  # auch verpasste
        self.root.after(2000, self._poll_processes)
        self.root.after(6000, self._startup_update_check)
        self.theme.present(root, fade_ms=220)

    # ================================================================ Threads

    def ui(self, fn, *args):
        """fn(*args) im Tk-Thread ausführen – aus anderen Threads der einzige Weg zur Oberfläche."""
        self.events.put(("call", (fn, args)))

    def ui_wait(self, fn, *args):
        """Wie ui(), wartet aber auf das Ergebnis – nie aus dem Tk-Thread."""
        done, box = threading.Event(), []

        def run():
            try:
                box.append(fn(*args))
            finally:
                done.set()

        self.ui(run)
        done.wait()
        return box[0]

    def background(self, work, done=None):
        """work() im Hintergrund, danach done(ergebnis, fehlertext | None) im Tk-Thread."""
        def run():
            try:
                result, err = work(), None
            except Exception as e:
                protokoll.mistake(e)
                result, err = None, error_text(e) or type(e).__name__
            if done:
                self.ui(done, result, err)
        threading.Thread(target=run, daemon=True).start()

    # ================================================================ Oberfläche: Seitenleiste

    def _build_sidebar(self):
        side = ttk.Frame(self.root, style="Sidebar.TFrame", width=round(260 * self.ui_scale))
        side.pack(side=tk.LEFT, fill=tk.Y)
        side.pack_propagate(False)

        modes = ttk.Frame(side, style="Sidebar.TFrame", padding=(8, 10, 8, 6))
        modes.pack(side=tk.TOP, fill=tk.X)
        self.mode_switch = ModeSwitch(modes, [("chat", "Chat"), ("room", tr('Netzwerk')), ("images", tr('Medien'))],
                                      self.set_mode, self.ui_scale)
        self.mode_switch.pack(fill=tk.X)

        bottom = ttk.Frame(side, style="Sidebar.TFrame", padding=(8, 6, 8, 10))
        bottom.pack(side=tk.BOTTOM, fill=tk.X)
        ttk.Button(bottom, text=tr('Einstellungen'), style="Sidebar.TButton", **icons.opts("settings", lower=1),
                   command=self.open_settings).pack(fill=tk.X)

        # übereinander; set_mode() holt eins nach vorn
        body = ttk.Frame(side, style="Sidebar.TFrame")
        body.pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        body.rowconfigure(0, weight=1)
        body.columnconfigure(0, weight=1)
        self.chat_side = ttk.Frame(body, style="Sidebar.TFrame")
        self.room_side = ttk.Frame(body, style="Sidebar.TFrame")
        self.image_side = ttk.Frame(body, style="Sidebar.TFrame")
        self.chat_side.grid(row=0, column=0, sticky="nsew")
        self.room_side.grid(row=0, column=0, sticky="nsew")
        self.image_side.grid(row=0, column=0, sticky="nsew")

        # der Experten-Abschnitt unten wird vor der Chatliste eingepackt, damit sie den Platz dazwischen füllt
        top = ttk.Frame(self.chat_side, style="Sidebar.TFrame", padding=(8, 6, 8, 6))
        top.pack(side=tk.TOP, fill=tk.X)
        ttk.Label(top, text=tr('CHATS'), style="Sidebar.TLabel").pack(anchor="w", pady=(0, 2))
        self.new_chat_btn = ttk.Button(top, text=tr('Neuer Chat'), style="Sidebar.TButton", command=self.new_chat,
                                       **icons.opts("add", lower=1))
        self.new_chat_btn.pack(fill=tk.X)
        self._build_expert_section(self.chat_side)

        lf = ttk.Frame(self.chat_side, style="Sidebar.TFrame", padding=(8, 0, 2, 0))
        lf.pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        self.chat_tree = self._make_chat_tree(lf)

        menu = PopupMenu(self.root, self.ui_scale)
        menu.add_command(label=tr('Umbenennen…'), command=lambda: self.rename_chat(self._ctx_item))
        menu.add_command(label=tr('Löschen'), command=lambda: self.delete_chat(self._ctx_item))
        self.theme.register_menu(menu)
        self.chat_menu = menu

    def _make_chat_tree(self, parent: ttk.Frame, **kw) -> ttk.Treeview:
        """Chatliste mit Bildlaufleiste; die Spalte „menu“ („•••“) öffnet das Menü."""
        tree = ttk.Treeview(parent, columns=("menu",), show="tree", selectmode="browse", style="Sidebar.Treeview",
                            **kw)
        tree.column("#0", width=160, stretch=True)
        tree.column("menu", width=round(30 * self.ui_scale), minwidth=round(30 * self.ui_scale), stretch=False,
                    anchor="center")
        sb = ttk.Scrollbar(parent, orient=tk.VERTICAL, command=tree.yview, style="Sidebar.Vertical.TScrollbar")
        tree.configure(yscrollcommand=sb.set)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        tree.tag_configure("group", font=(FAMILY, 8, "bold"))
        tree.bind("<<TreeviewSelect>>", self._on_chat_select)
        tree.bind("<Motion>", self._on_tree_hover)
        tree.bind("<Leave>", self._on_tree_leave)
        tree.bind("<Button-1>", self._on_tree_click)
        bind_right_click(tree, self._on_tree_menu)
        tree.bind("<F2>", lambda e: self.rename_chat(self._current_tree_chat(e.widget)))
        tree.bind("<Delete>", lambda e: self.delete_chat(self._current_tree_chat(e.widget)))
        return tree

    # ================================================================ Oberfläche: Chatbereich

    def _build_main(self):
        ttk.Separator(self.root, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y)
        # tk.Frame: ein ttk.Frame malt beim Ziehen am Fenster seine ganze Fläche neu
        outer = self.theme.register_frame(tk.Frame(self.root, borderwidth=0, highlightthickness=0))
        outer.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.main_frame = outer  # trägt auch den Bereich Medien
        # Chat und Netzwerk
        main = self.main_content = self.theme.register_frame(tk.Frame(outer, borderwidth=0, highlightthickness=0))
        main.pack(fill=tk.BOTH, expand=True)

        # ---- Kopfzeile
        top = self.top_bar = ttk.Frame(main, style="Top.TFrame", padding=(24, 16, 20, 10))
        top.pack(side=tk.TOP, fill=tk.X)
        self.title_var = tk.StringVar(value=tr('Neuer Chat'))
        # width=1 + Gewicht: ein langer Titel wird gekürzt (layout.fit_header), statt die Modellauswahl zu verdrängen
        self.chat_title = ttk.Label(top, style="Title.TLabel", width=1)
        self.chat_title.grid(row=0, column=0, rowspan=2, sticky="ew", padx=(0, 12))
        self.model_var = tk.StringVar()
        self.model_combo = ttk.Combobox(top, textvariable=self.model_var, state="readonly", width=32)
        self.model_combo.grid(row=0, column=2, sticky="e")
        self.model_combo.bind("<<ComboboxSelected>>", lambda e: self._select_model(self.model_combo.current()))
        self.theme.register_combo(self.model_combo)
        self.load_btn = ttk.Button(top, text=tr('Modell laden'), style="Load.TButton", command=self.load_model,
                                   **icons.opts("play", "accent"))
        self.load_btn.grid(row=0, column=3, padx=(6, 0))
        self.unload_btn = ttk.Button(top, width=3, style="Header.TButton", command=self.unload_model, **icons.only("stop"))
        self.unload_btn.grid(row=0, column=4, padx=(4, 0))
        self.sources_btn = ttk.Button(top, width=3, style="Header.TButton", command=lambda: self.sources.toggle(),
                                      **icons.only("page"))
        self.sources_btn.grid(row=0, column=5, padx=(10, 0))
        self.browser_btn = ttk.Button(top, width=3, style="Header.TButton", command=lambda: self.browser.toggle(),
                                      **icons.only("globe"))
        self.browser_btn.grid(row=0, column=6, padx=(4, 0))
        self.status_var = tk.StringVar(value=tr('Kein Modell geladen'))
        self._status_base = (tr('Kein Modell geladen'), False)  # Status ohne Zusatz der Rechenstation
        self._status_labels = [ttk.Label(top, style="Muted.TLabel")]
        # rechts bündig mit dem letzten Knopf
        self._status_labels[0].grid(row=1, column=2, columnspan=5, sticky="e", pady=(3, 0))
        # wird es eng, werden Titel und Modellauswahl schmaler
        top.columnconfigure(0, weight=3)
        top.columnconfigure(2, weight=1)
        ttk.Separator(main).pack(side=tk.TOP, fill=tk.X)

        # ---- Eingabe (zuerst gepackt, damit sie beim Verkleinern sichtbar bleibt)
        meter = ttk.Frame(main, padding=(0, METER_PAD))  # Kontextanzeige
        meter.pack(side=tk.BOTTOM, fill=tk.X)
        self._meter = meter
        self.ctx_text = tk.StringVar()
        self.ctx_btn = ttk.Button(meter, textvariable=self.ctx_text, style="Meter.TButton", compound="right")
        self._ctx_image = None
        # laufende Hintergrund-Prozesse
        self.proc_link = ttk.Label(meter, style="Muted.TLabel", font=(FAMILY, 8, "underline"), cursor="hand2")
        self.proc_link.bind("<Button-1>", lambda e: self.open_processes())
        self._proc_count, self.proc_win = 0, None
        # Experten-Modus: Stand und „Pausieren · Stoppen“ bzw. „Fortsetzen“
        self.expert_bar = ttk.Frame(meter)
        self.expert_links = ttk.Frame(self.expert_bar)
        self.expert_links.pack(side=tk.RIGHT)  # zuerst: Wird es eng, endet eher der Text davor
        self.expert_status = tk.StringVar()
        ttk.Label(self.expert_bar, textvariable=self.expert_status, style="Muted.TLabel", font=(FAMILY, 8)).pack(
            side=tk.LEFT)
        inp = ttk.Frame(main, style="Composer.TFrame", padding=(12, 8, 12, 10))
        inp.pack(side=tk.BOTTOM, fill=tk.X)
        self._inp_frame = inp
        self.input = GrowingText(inp, width=1, wrap=tk.WORD, font=(FAMILY, 11), padx=8, pady=4)
        self.input.pack(side=tk.TOP, fill=tk.X, padx=(0, round(12 * self.ui_scale)), pady=(3, 5))
        self.input.bind("<Return>", self._on_enter)
        self.input.bind("<<Paste>>", self._on_paste)
        self.input.bind("<KeyRelease>", self._typing)
        self.theme.register_text(self.input, role="inner")
        inp.bind("<Button-1>", lambda e: self.input.focus_set())
        self.send_btn = ttk.Button(inp, text=tr('Senden'), style="Send.TButton", command=self._send_or_stop)
        self.send_btn.pack(side=tk.RIGHT)
        self.mic_btn = ttk.Button(inp, text=tr('Diktieren'), style="Send.TButton", command=self.toggle_dictation)
        self.mic_btn.pack(side=tk.RIGHT)
        self.attach_btn = ttk.Button(inp, style="Tool.TButton", width=2, command=self.pick_attachments,
                                     **icons.only("add", size=18))
        self.attach_btn.pack(side=tk.LEFT, fill=tk.Y, padx=(0, 8))
        # gewählte Denkstufe, links neben dem Mikrofon (_show_think); ein Klick öffnet den Regler
        self.think_btn = ttk.Button(inp, style="Level.TButton", **icons.opts("think", "muted", 14))
        self.think_bar = LevelSlider(main, self.think_btn, self.set_think_level, self.input, inp, self.ui_scale)
        self.ctx_box = ActionBox(main, self.ctx_btn, self.compress_offer, self.compress_chat, self.input, inp,
                                 self.ui_scale)
        inp.bind("<Configure>", lambda e: self._fit_think(), add="+")
        # Anhänge und Zitat
        self.attach_bar = ttk.Frame(main, padding=(0, 6, 0, 6))
        self.question = rueckfrage.Question(self, main)

        # ---- Verlauf: Chat und Gruppenchat übereinander
        box = self.theme.register_frame(tk.Frame(main, borderwidth=0, highlightthickness=0))
        box.pack(side=tk.TOP, fill=tk.BOTH, expand=True, pady=(0, round(8 * self.ui_scale)))  # Abstand zur Eingabe
        box.rowconfigure(0, weight=1)
        box.columnconfigure(0, weight=1)
        self.chat_frame, self.chat, self.view = self._make_chat_view(box)
        self.room_frame, self.room_chat, self.room_view = self._make_chat_view(box)
        self.view.single = chatlayout.SingleChat(self.view)
        self.chat.configure(takefocus=True)
        self.view.on_quote = self.set_quote  # nur im normalen Chat
        self.chat_frame.grid(row=0, column=0, sticky="nsew")
        self.room_frame.grid(row=0, column=0, sticky="nsew")

    def _make_chat_view(self, parent):
        frame = tk.Frame(parent, borderwidth=0, highlightthickness=0)
        text = tk.Text(frame, wrap=tk.WORD, font=(FAMILY, 11), pady=14, width=1, height=1, borderwidth=0,
                       highlightthickness=0, relief=tk.FLAT)
        sb = ttk.Scrollbar(frame, orient=tk.VERTICAL, command=text.yview)
        text.configure(yscrollcommand=sb.set)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        self.theme.register_text(text, role="plain")
        view = ChatView(text, self.ui_scale, register_menu=self.theme.register_menu,
                        open_link=lambda url: self.browser.open_link(url))
        view.attach_scrollbar(sb)
        view.fixed_column()
        return frame, text, view

    # ================================================================ Modus: Chat | Netzwerk | Medien

    def set_mode(self, mode: str):
        mode = mode if mode in ("chat", "room", "images") else "chat"
        if mode == self.mode:
            return
        first, before = self.mode is None, self.mode
        self.mode = self.cfg["mode"] = mode
        room, images = mode == "room", mode == "images"
        self.mode_switch.select(mode, animate=not first and not self.theme.reduce_motion)
        self.room.mentions.hide()
        self._draw_meter()  # im Teamwork: Kontext der eigenen KI
        if room:
            self.room.estimate(50)  # nur im sichtbaren Bereich
        self._update_expert_row()
        if not first:
            self._restore_stack()
        # nur der sichtbare Verlauf verarbeitet Größenänderungen
        self.view.set_active(mode == "chat")
        self.room_view.set_active(room)
        {"chat": self.chat_side, "room": self.room_side, "images": self.image_side}[mode].tkraise()
        if not images:
            (self.room_frame if room else self.chat_frame).tkraise()
        if mode == "chat":  # die Seitenleisten gehören zum Chat
            if self._sources_open:
                self.sources.show(animate=False)
        elif before in ("chat", None):
            self._sources_open = self.sources.visible
            self.sources.hide(animate=False)
        if self.browser.visible:
            self._browser_in.add(before)
        else:
            self._browser_in.discard(before)
        if mode in self._browser_in:
            self.browser.show()
        elif mode != "chat":  # dort hat ihn vielleicht gerade das Modell geöffnet
            self.browser.hide()
        if images:
            self.images.show()
            if self.recorder.active:  # dort ist das Mikrofon nicht zu sehen
                self.toggle_dictation()
        else:
            self.images.hide()
        self.refresh_send()
        self.question.place()
        self.update_title()
        (self.images.prompt if images else self.input).focus_set()

    def _covered(self) -> list:
        """Was unter dem sichtbaren Bereich liegt."""
        out = [side for key, side in (("chat", self.chat_side), ("room", self.room_side), ("images", self.image_side))
               if key != self.mode]
        if self.mode == "images":
            out.append(self.main_content)
        else:
            out.append(self.room_frame if self.mode == "chat" else self.chat_frame)
        return out

    def _slim_stack(self, restore_ms: int):
        """Verdeckte Bereiche für restore_ms ausblenden: solange ordnet Tk nur, was zu sehen ist. Danach liegen sie
        wieder bereit, damit der Wechsel zwischen den Bereichen schnell bleibt."""
        if not self._stack_slim:
            self._stack_slim = True
            for area in self._covered():
                area.pack_forget() if area is self.main_content else area.grid_remove()
        if self._stack_job:
            self.root.after_cancel(self._stack_job)
        self._stack_job = self.root.after(restore_ms, self._restore_stack)

    def _on_main_resize(self, e):
        """Ziehen am Fenster oder eine Seitenleiste, die aufgleitet."""
        if (e.width, e.height) != self._main_size:
            self._main_size = (e.width, e.height)
            self._slim_stack(STACK_SETTLE_MS)

    def _restore_stack(self):
        if self._stack_job:
            self.root.after_cancel(self._stack_job)
            self._stack_job = None
        if not self._stack_slim:
            return
        self._stack_slim = False
        for area in (self.chat_side, self.room_side, self.image_side, self.chat_frame, self.room_frame):
            if not area.winfo_manager():
                area.grid()
        if not self.main_content.winfo_manager():
            self.main_content.pack(fill=tk.BOTH, expand=True)
        {"chat": self.chat_side, "room": self.room_side, "images": self.image_side}[self.mode].tkraise()
        if self.mode == "images":
            self.images.page.lift()
        else:
            (self.room_frame if self.mode == "room" else self.chat_frame).tkraise()

    def _on_drop(self, paths):
        """Dateien aufs Fenster gezogen."""
        if self.mode == "images":
            self.images.on_drop(paths)
        else:
            self.add_attachments(paths)

    def update_title(self):
        if self.mode == "room":
            info = self.room.info
            title = f"Teamwork  ·  {info['room']}" if info else tr('Netzwerk')
        else:
            title = self._chat_title
        self.title_var.set(title)

    def theme_chat(self) -> dict:
        """Chatfarben des Designs."""
        return self.theme.pal["chat"]

    # ================================================================ Chatliste

    def refresh_chat_list(self):
        """Beide Chatlisten; neu gefüllt nur, wenn sich etwas geändert hat."""
        rows, experts, last = [], [], None
        running = self._expert_job_chat if self.expert_job else None
        for c in chats.list_all():
            if c.get("expert"):
                experts.append((c["id"], "  " + c["title"] + (tr(' · wertet aus …') if c["id"] == running else ""),
                                "chat"))
                continue
            group = chats.group_label(c["updated"])
            if group != last:
                rows.append((f"grp:{group}", "  " + group.upper(), "group"))
                last = group
            rows.append((c["id"], "  " + c["title"], "chat"))
        self._fill_tree(self.chat_tree, rows, "_tree_rows")
        if self._fill_tree(self.expert_tree, experts, "_expert_rows"):
            self._show_expert_list(len(experts))
        self._sync_tree_selection()

    def _fill_tree(self, tree: ttk.Treeview, rows: list, attr: str) -> bool:
        """Liste füllen, falls sich rows geändert hat (gemerkt in self.<attr>) → ob neu gefüllt."""
        if rows == getattr(self, attr):
            return False
        setattr(self, attr, rows)
        gone = set(tree.get_children())
        self._dots -= gone
        if self._hover in gone:
            self._hover = None
        tree.delete(*gone)
        for iid, text, tag in rows:
            tree.insert("", tk.END, iid=iid, text=text, tags=(tag,))
        return True

    def _chat_trees(self) -> tuple[ttk.Treeview, ttk.Treeview]:
        return self.chat_tree, self.expert_tree

    def _tree_of(self, item) -> ttk.Treeview | None:
        """Die Liste, in der der Chat steht."""
        return next((t for t in self._chat_trees() if item and t.exists(item)), None)

    def _sync_tree_selection(self):
        cid = self.chat_data["id"] if self.chat_data else None
        for tree in self._chat_trees():
            if cid and tree.exists(cid):
                if tree.selection() != (cid,):
                    tree.selection_set(cid)
                tree.see(cid)
            elif tree.selection():
                tree.selection_remove(*tree.selection())
        self._update_dots()

    def _set_title(self, title: str):
        self._chat_title = title
        self.update_title()

    def _current_tree_chat(self, tree: ttk.Treeview | None = None):
        sel = (tree or self.chat_tree).selection()
        return sel[0] if sel and not sel[0].startswith("grp:") else None

    def _on_chat_select(self, e=None):
        self._set_hover(None)
        self._update_dots()
        sel = (e.widget if e is not None else self.chat_tree).selection()
        if not sel:
            return
        item = sel[0]
        if self.chat_data and item == self.chat_data["id"]:
            return
        if item.startswith("grp:"):
            self._sync_tree_selection()
            return
        if self.busy:
            self._sync_tree_selection()
            dialogs.showinfo("Monhip", tr('Bitte warten, bis die Antwort fertig ist (oder „Stopp“ drücken).'))
            return
        self.open_chat(item)

    def _set_hover(self, item):
        if item == self._hover:
            return
        old = self._tree_of(self._hover)
        if old:
            hover_row(old, self._hover, False)
        self._hover = None
        tree = self._tree_of(item)
        if tree and not item.startswith("grp:") and item not in tree.selection():
            hover_row(tree, item, True)
            self._hover = item

    def _on_tree_hover(self, e):
        row = e.widget.identify_row(e.y) or None
        self._set_hover(row)
        if row != self._pointer:
            self._pointer = row
            self._update_dots()

    def _on_tree_leave(self, _e=None):
        self._set_hover(None)
        self._pointer = None
        self._update_dots()

    def _update_dots(self):
        """„•••“ beim geöffneten Chat, unter der Maus und bei offenem Menü zeigen."""
        selected = [i for tree in self._chat_trees() for i in tree.selection()]
        want = {i for i in (self._pointer, self._menu_item, *selected)
                if i and not i.startswith("grp:") and self._tree_of(i)}
        for i in self._dots - want:
            tree = self._tree_of(i)
            if tree:
                tree.set(i, "menu", "")
        for i in want - self._dots:
            self._tree_of(i).set(i, "menu", "•••")
        self._dots = want

    def _on_tree_click(self, e):
        """Klick auf „•••“ öffnet das Menü, ohne den Chat zu wechseln."""
        tree = e.widget
        item = tree.identify_row(e.y)
        if tree.identify_column(e.x) != "#1" or not item or item.startswith("grp:"):
            return None
        x, y, _w, h = tree.bbox(item, "menu")
        self._open_chat_menu(item, tree.winfo_rootx() + x, tree.winfo_rooty() + y + h)
        return "break"

    def _on_tree_menu(self, e):
        item = e.widget.identify_row(e.y)
        if not item or item.startswith("grp:"):
            return
        self._open_chat_menu(item, e.x_root, e.y_root)

    def _open_chat_menu(self, item, x, y):
        menu = self.expert_menu if self.expert_tree.exists(item) else self.chat_menu
        self._ctx_item = self._menu_item = item
        self._update_dots()
        menu.tk_popup(x, y)
        self._menu_item = None
        self._update_dots()

    def rename_chat(self, chat_id):
        if not chat_id:
            return
        current = self.chat_data if self.chat_data and self.chat_data["id"] == chat_id else None
        data = current or chats.load(chat_id)
        if not data:
            return
        title = dialogs.askstring(tr('Chat umbenennen'), tr('Neuer Name:'), data.get("title", ""))
        if not title:
            return
        data["title"] = title
        if current is not None:
            self._set_title(title)
            if self.busy:  # wird nach der Antwort ohnehin gespeichert
                tree = self._tree_of(chat_id)
                if tree:
                    tree.item(chat_id, text="  " + title)
                return
            data["messages"] = self.history
        chats.save_soon(data, touch=False, on_error=self._chat_save_failed)  # Sortierung bleibt
        self.refresh_chat_list()

    def delete_chat(self, chat_id):
        if not chat_id:
            return
        is_current = self.chat_data and self.chat_data["id"] == chat_id
        if is_current and self.busy:
            dialogs.showinfo("Monhip", tr('Dieser Chat läuft gerade noch. Bitte erst „Stopp“ drücken.'))
            return
        if self.expert_job and self._expert_job_chat == chat_id:
            self.expert_job.stop_event.set()
        chats.delete(chat_id)
        if self._kv_chat == chat_id:
            self._kv_chat = None

        def erase():  # nach einem evtl. laufenden Speichern
            with self._kv_lock:
                rechenstand.erase(chat_id)

        threading.Thread(target=erase, daemon=True).start()
        if is_current:
            self.chat_data = None
            self.new_chat()
        self.refresh_chat_list()

    # ================================================================ Chat öffnen / anzeigen

    def new_chat(self):
        if self.mode == "room":  # Strg+N führt zurück in den Chat
            self.set_mode("chat")
        if self.busy:
            return
        self.speaker.stop()
        self._kv_leave()
        self.chat_data = None
        self.history = []
        self.sources.clear()
        self._set_title(tr('Neuer Chat'))
        self._sync_tree_selection()
        self._show_placeholder()
        self._estimate_context()
        self._update_expert_row()
        self.input.focus_set()

    def open_chat(self, chat_id):
        data = chats.load(chat_id)
        if not data:
            dialogs.showerror("Monhip", tr('Der Chat konnte nicht geladen werden.'))
            self.refresh_chat_list()
            return
        self.speaker.stop()
        same = data.get("id") == (self.chat_data or {}).get("id")
        if not same:
            self._kv_leave()
        self.chat_data = data
        self.history = data.get("messages", [])
        self._set_title(data.get("title", "Chat"))
        self._render_history()
        self._update_expert_row()
        self._sync_tree_selection()  # auch, wenn nicht per Klick geöffnet
        if not same:
            self._kv_enter()
        self.input.focus_set()

    def _show_placeholder(self):
        expert = (self.chat_data or {}).get("experte")
        if expert and self.server.model:
            self.view.placeholder(tr('Experte für „{0}“', Path(expert['quelle']).name),
                                  tr(
                                      'Stelle Fragen zu den Dokumenten im Ordner – die KI sucht die passenden '
                                      'Stellen und nennt Datei und Seite.\n\nDie Auswertung steht unten im Fenster; '
                                      'Fragen gehen schon, während sie läuft.'))
        elif self.server.model:
            self.view.placeholder(tr('Womit kann ich helfen?'), tr('Geladen: {0}', model_name(self.server.model)))
        else:
            self.view.placeholder(tr('Kein Modell geladen'), tr('Oben rechts ein Modell auswählen und „Modell laden“ klicken.'))

    def _render_history(self):
        """Gespeicherten Chat anzeigen, Denkprozesse und Werkzeuge zugeklappt."""
        self.view.clear()
        self.sources.load_history(self.history)
        if not self.history:
            self._show_placeholder()
            return
        results = {m.get("tool_call_id"): m.get("content") or "" for m in self.history if m.get("role") == "tool"}
        made = {m.get("tool_call_id"): m["_made"] for m in self.history if m.get("_made")}
        with self.view.batch():
            for i, m in enumerate(self.history):
                role, content = m.get("role"), m.get("content") or ""
                if m.get("_summary_before"):  # davor kennt das Modell nur noch die Zusammenfassung
                    self.view.think_static(m["_summary_before"], self._summary_title(m.get("_summary_count") or i),
                                           icon="≡")
                if m.get("_steps_before"):  # ebenso bei den Schritten einer langen Antwort
                    self.view.think_static(m["_steps_before"], tr('Frühere Schritte zusammengefasst'), icon="≡")
                if role == "user":
                    self.view.user(m.get("_text", content), self._display_files(m.get("_files")), m.get("_quote"),
                                   self._msg_actions(i))
                elif role == "assistant":
                    if m.get("_thinking"):
                        self.view.think_static(m["_thinking"], m.get("_thinking_title"), m.get("_thinking_secs"))
                    if content:
                        self.view.markdown(content)
                    for c in m.get("tool_calls") or []:
                        fn = c.get("function", {})
                        res = results.get(c.get("id"))
                        icon, label, detail = describe_call(fn.get("name", ""), fn.get("arguments", ""), res)
                        self.view.tool_static(label, detail, format_args(fn.get("arguments", "")), res,
                                              result_ok(res), icon)
                        self.view.cards(self._display_files(made.get(c.get("id"))))
                    if content and not m.get("tool_calls"):
                        self.view.footer(content, undo=self._undo_fn(m), speak=self.read_aloud)
                    elif self._undo_fn(m):
                        self.view.undo_link(self._undo_fn(m))
        self.view.scroll_end()
        self._link_citations("1.0")
        self._estimate_context()

    def _link_citations(self, start: str):
        """Quellenangaben wie „Mietvertrag.pdf, Seite 4“ klickbar machen."""
        if self.expert_library() is None:
            return
        found = quellen.citation_pattern(self.sources.documents())
        if not found:
            return
        pattern, names = found

        def open_source(m):
            rel = names.get(m.group("name").lower())
            if rel:
                self.sources.open_doc(rel, int(m.group("nr")) if m.group("nr") else None)

        self.view.link_matches(pattern, start, open_source, quellen.ANSWER_TAGS)

    def _save_chat(self, touch: bool = True):
        if self.chat_data is None:
            return
        self.chat_data["messages"] = self.history
        chats.save_soon(self.chat_data, touch=touch, on_error=self._chat_save_failed)
        self.refresh_chat_list()

    def _chat_save_failed(self, e: Exception):
        """Aus dem Schreib-Thread von chats.save_soon."""
        self.ui(self.view.note, tr('Chat konnte nicht gespeichert werden: {0}', error_text(e) or e), "error")

    # ================================================================ Erinnerungen, Prozesse, Benachrichtigungen

    def _check_reminders(self):
        """Fällige Erinnerungen als Benachrichtigung (braucht ~1 s, daher im Thread)."""
        try:
            fired = reminders.due()
        except OSError:
            fired = []
        now = datetime.now()
        for item in fired:
            due = datetime.strptime(item["due"], "%Y-%m-%d %H:%M")
            text = item["text"] + (tr('  (verpasst – war für {0:%d.%m. %H:%M} Uhr)', due)
                                   if now - due > timedelta(minutes=2) else "")
            threading.Thread(target=self._notify_reminder, args=(text,), daemon=True).start()
        if fired:
            self._fill_memory()
        self.root.after(15_000, self._check_reminders)

    # ---------------------------------------------------------------- Hintergrund-Prozesse

    def _poll_processes(self):
        """„2 Hintergrund-Prozesse laufen“ unter der Eingabe."""
        n = len(prozesse.running())
        if n != self._proc_count:
            self._proc_count = n
            if n:
                self.proc_link.configure(text=tr('{0} Hintergrund-Prozess läuft', n) if n == 1
                                         else tr('{0} Hintergrund-Prozesse laufen', n))
                if not self.proc_link.winfo_ismapped():
                    self.proc_link.pack(side=tk.RIGHT, padx=(0, 16))
            else:
                self.proc_link.pack_forget()
        self.root.after(2000, self._poll_processes)

    def open_processes(self):
        """Fenster mit allen Hintergrund-Prozessen dieser Sitzung."""
        if self.proc_win and self.proc_win.winfo_exists():
            self.proc_win.lift()
            return
        win = self.proc_win = dialogs.window(tr('Hintergrund-Prozesse'), self.root, resizable=True)
        win.minsize(round(560 * self.ui_scale), round(360 * self.ui_scale))
        body = ttk.Frame(win, padding=12)
        body.pack(fill=tk.BOTH, expand=True)
        ttk.Label(body, text=tr('Programme, die die KI im Hintergrund gestartet hat (z. B. ein Webserver). Sie enden '
                                'spätestens mit Monhip.'), style="Muted.TLabel").pack(anchor="w")
        lf, lst = self._listbox(body, height=5)
        lf.pack(fill=tk.X, pady=(6, 8))
        ttk.Label(body, text=tr('Ausgabe (das Neueste unten)')).pack(anchor="w")
        of, out = scrolled(body, wrap=tk.WORD, height=14, font=(plattform.MONO_FONT, 9), padx=8, pady=6)
        of.pack(fill=tk.BOTH, expand=True, pady=(4, 0))
        self.theme.register_text(out)
        out.configure(state=tk.DISABLED)
        bf = ttk.Frame(body)
        bf.pack(fill=tk.X, pady=(10, 0))
        ttk.Button(bf, text=tr('Schließen'), command=win.destroy).pack(side=tk.RIGHT)
        stop_btn = ttk.Button(bf, text=tr('Stoppen'), **icons.opts("stop"))
        stop_btn.pack(side=tk.LEFT)
        state = {"items": [], "shown": None, "follow": True}
        # erst nach dem Einblenden hat das Feld seine Höhe
        out.bind("<Configure>", lambda e: out.see(tk.END) if state["follow"] else None)

        def selected():
            sel = lst.curselection()
            return state["items"][sel[0]] if sel and sel[0] < len(state["items"]) else None

        def update():
            if not win.winfo_exists():
                return
            items = list(reversed(prozesse.items()))  # neueste zuerst
            keep = selected()
            if not items:
                lines = [tr('(keine Hintergrund-Prozesse)')]
            else:
                lines = []
                for p in items:
                    rc = p.proc.poll()
                    status = tr('läuft') if rc is None else tr('beendet (Exit-Code {0})', rc)
                    lines.append(f"[{p.nr}] {p.name}  ·  {status}  ·  {p.cwd}")
            if lines != list(lst.get(0, tk.END)):
                lst.delete(0, tk.END)
                for line in lines:
                    lst.insert(tk.END, line)
            state["items"] = items
            pick = keep if keep in items else (items[0] if items else None)
            if pick:
                i = items.index(pick)
                if lst.curselection() != (i,):
                    lst.selection_clear(0, tk.END)
                    lst.selection_set(i)
            text = pick.tail() if pick else ""
            if (pick, text) != state["shown"]:
                new_pick = not state["shown"] or state["shown"][0] is not pick
                if out.winfo_ismapped():  # folgt dem Ende, bis man selbst hochscrollt
                    state["follow"] = new_pick or out.yview()[1] >= 0.999
                top = out.yview()[0]
                state["shown"] = (pick, text)
                out.configure(state=tk.NORMAL)
                out.delete("1.0", tk.END)
                out.insert("1.0", text or (tr('(noch keine Ausgabe)') if pick else ""))
                out.configure(state=tk.DISABLED)
                if state["follow"]:
                    out.see(tk.END)
                else:
                    out.yview_moveto(top)
            stop_btn.state(["!disabled"] if pick and pick.running() else ["disabled"])

        def tick():
            if win.winfo_exists():
                update()
                win.after(1000, tick)

        def stop():
            p = selected()
            if p and p.running() and dialogs.askyesno(
                    tr('Hintergrund-Prozesse'), tr('„{0}“ stoppen (samt allen Programmen, die er gestartet hat)?',
                                                  p.name), parent=win):
                self.background(p.stop, lambda _r, _e: None)

        stop_btn.configure(command=stop)
        lst.bind("<<ListboxSelect>>", lambda e: update())
        win.bind("<Escape>", lambda e: win.destroy())
        tick()
        dialogs.present(win, self.root, size=(round(820 * self.ui_scale), round(520 * self.ui_scale)))

    def in_front(self) -> bool:
        """Hat Monhip den Tastaturfokus und ist nicht minimiert?"""
        try:
            return bool(str(self.root.tk.call("focus"))) and self.root.state() != "iconic"
        except tk.TclError:
            return True

    def notify_done(self, title: str, text: str, started: float | None = None):
        """Benachrichtigung, solange Monhip im Hintergrund liegt; was seit started schneller als NOTIFY_AFTER ging,
        meldet sich nicht."""
        if not self.notify_var.get() or self.in_front():
            return
        if started is not None and time.monotonic() - started < NOTIFY_AFTER:
            return
        threading.Thread(target=reminders.notify, args=(title, text[:200]), kwargs={"reminder": False},
                         daemon=True).start()

    def _notify_reminder(self, text: str):
        if not reminders.notify(tr('Erinnerung'), text):  # Benachrichtigungen aus
            self.ui(dialogs.showinfo, tr('Erinnerung'), text)

    def _screenshot_from_worker(self):
        """Aus dem Agenten-Thread: wartet auf das Foto."""
        done, box = threading.Event(), {}
        self.ui(self._take_screenshot, done, box)
        done.wait()
        if "error" in box:
            raise RuntimeError(box["error"])
        return box["shot"]

    def _take_screenshot(self, done: threading.Event, box: dict):
        """Monhip dafür kurz minimieren."""
        self.root.iconify()

        def shoot():
            try:
                box["shot"] = images.screenshot()
            except Exception as e:
                box["error"] = error_text(e) or type(e).__name__
            finally:
                self.root.deiconify()
                self.root.lift()
                done.set()

        self.root.after(500, shoot)  # Minimier-Animation abwarten

    # ================================================================ Anhänge (Dokumente)

    def pick_attachments(self):
        files = filedialog.askopenfilenames(
            title=tr('Dokumente, Bilder und Audio anhängen'), parent=self.root,
            filetypes=[(tr('Dokumente, Bilder und Audio'), "*.pdf *.docx *.xlsx *.pptx *.odt *.ods *.odp *.rtf *.txt *.md "
                                                       "*.csv *.json *.html *.htm *.xml *.log *.png *.jpg *.jpeg *.bmp "
                                                       "*.gif *.wav *.mp3 *.flac *.ogg"),
                       (tr('Bilder'), "*.png *.jpg *.jpeg *.bmp *.gif"), ("Audio", "*.wav *.mp3 *.flac *.ogg"),
                       (tr('Programme'), "*.exe *.dll"), (tr('Alle Dateien'), "*.*")])
        self.add_attachments(files)

    def add_attachments(self, paths):
        """Dateien anhängen; gelesen wird im Hintergrund."""
        skipped, thumb = 0, round(220 * self.ui_scale)
        for p in paths:
            p = Path(p)
            if any(same_path(a["path"], p) for a in self.attachments):
                continue
            if len(self.attachments) >= MAX_ATTACHMENTS:
                skipped += 1
                continue
            att = {"path": p, "status": "loading", "doc": None, "error": ""}
            self.attachments.append(att)
            share = self.mode == "room"  # im Raum geht jede Datei, Unlesbares nur zum Herunterladen
            self.background(lambda p=p, lang=self._speech_language(): self._read_attachment(p, thumb, lang, share),
                            lambda doc, err, att=att: self._attached(att, doc, err))
        self._render_attachments()
        if skipped:
            dialogs.showinfo("Monhip", tr('Höchstens {0} Dateien pro Nachricht – {1} wurden nicht angehängt.', MAX_ATTACHMENTS, skipped))
        self.input.focus_set()

    @staticmethod
    def _read_attachment(path: Path, thumb_size: int, language: str, share: bool = False) -> documents.Document:
        """Hintergrund-Thread. share: Unlesbares wird zum Herunterladen angehängt."""
        try:
            return App._read_readable(path, thumb_size, language)
        except ValueError:
            if not share or not path.is_file():
                raise
        if path.stat().st_size > room_net.MAX_FILE:
            raise ValueError(tr('Zu groß zum Teilen ({0}, höchstens 100 MB).', size_text(path.stat().st_size)))
        return documents.Document(path, projekt.file_kind(path), "", share_only=True)

    @staticmethod
    def _read_readable(path: Path, thumb_size: int, language: str) -> documents.Document:
        if images.is_image(path):  # Vorschau als PNG, weil Tk kein JPG kann
            return images.read(path, images.TEMP_DIR / f"vorschau-{secrets.token_hex(4)}.png", thumb_size)
        if speech.is_audio(path):
            if not speech.ready():
                raise ValueError(tr('Zum Abschreiben erst die Spracherkennung herunterladen (Einstellungen → Sprache).'))
            text = speech.transcribe(path, language)
            if not text.strip():
                raise ValueError(tr('In der Aufnahme wurde keine Sprache erkannt.'))
            return documents.Document(path, tr('Audio ({0}, abgeschrieben)', path.suffix[1:].upper()), text)
        return documents.read(path)

    def _attached(self, att: dict, doc, err: str | None):
        if any(a is att for a in self.attachments):  # inzwischen entfernt oder gesendet?
            att.update(status="error" if err else "ok", doc=doc, error=err or "")
            self._render_attachments()

    def remove_attachment(self, att: dict):
        if att in self.attachments:
            self.attachments.remove(att)
        self._render_attachments()

    def _render_attachments(self):
        """Zitat und Anhänge über dem Eingabefeld."""
        bar = self.attach_bar
        for w in bar.winfo_children():
            w.destroy()
        if not self.attachments and not self.quote:
            bar.pack_forget()
            return
        bar.pack(side=tk.BOTTOM, fill=tk.X, after=self._inp_frame)
        self.layout.align(self.main_content.winfo_width())
        if self.quote:
            short = " ".join(self.quote.split())
            short = short if len(short) <= 90 else short[:89].rstrip() + "…"
            self._chip(bar, tr('Antwort auf'), f"„{short}“", "ChipInfo.TLabel",
                       lambda: (setattr(self, "quote", None), self._render_attachments()), icon="reply"
                       ).pack(side=tk.TOP, anchor="w", pady=(0, 4))
        avail = max(300, self.chat.winfo_width() - round(36 * self.ui_scale))
        f_name, f_info = self._chip_fonts
        row, used = None, avail
        for att in self.attachments:
            name = att["path"].name
            name = name if len(name) <= 34 else name[:22] + "…" + name[-10:]
            icon = None
            if att["status"] == "loading":
                style = "ChipInfo.TLabel"
                info = tr('wird abgeschrieben …') if speech.is_audio(att["path"]) else tr('wird gelesen …')
            elif att["status"] == "ok":
                info, style = att["doc"].info, "ChipInfo.TLabel"
            else:
                info, style, icon = att["error"][:70], "ChipError.TLabel", "warning"
            chip = self._chip(bar, name, info, style, lambda a=att: self.remove_attachment(a), icon=icon)
            # aus den Schriftmaßen: update_idletasks könnte hier andere Ereignisse auslösen
            width = (f_name.measure(name) + f_info.measure(info) + round((63 + (23 if icon else 0)) * self.ui_scale))
            if row is None or used + width > avail:  # neue Zeile
                row = ttk.Frame(bar)
                row.pack(side=tk.TOP, fill=tk.X, pady=(0, 4))
                used = 0
            chip.pack(in_=row, side=tk.LEFT, padx=(0, 6))
            chip.lift()  # sonst läge die später erzeugte Zeile darüber
            used += width

    @staticmethod
    def _chip(parent, label: str, info: str, info_style: str, on_close, icon: str | None = None) -> ttk.Frame:
        """Kärtchen „Name  Info  ✕“."""
        chip = ttk.Frame(parent, style="Chip.TFrame", padding=(10, 4, 3, 4))
        role = "error" if icon == "warning" else "fg"
        ttk.Label(chip, text=label, style="Chip.TLabel",
                  **(icons.opts(icon, role, disabled=None) if icon else {})).pack(side=tk.LEFT)
        ttk.Label(chip, text=info, style=info_style).pack(side=tk.LEFT, padx=(8, 0))
        ttk.Button(chip, style="Chip.TButton", width=2, command=on_close,
                   **icons.only("close", "muted", 12, active="fg")).pack(side=tk.LEFT, padx=(6, 0))
        return chip

    def _on_paste(self, _e=None):
        """Strg+V: Dateien und Bilder anhängen, Text normal einfügen."""
        files = filedrop.clipboard_files(self.root)
        if files:
            self.add_attachments(files)
            return "break"
        if filedrop.clipboard_has_image(self.root):
            self.background(images.save_clipboard, self._pasted_image)
            return "break"
        return None

    def _pasted_image(self, path: Path | None, _err):
        if path:
            self.add_attachments([path])
        else:
            dialogs.showerror("Monhip", tr('Das Bild aus der Zwischenablage konnte nicht übernommen werden.'))

    def _display_files(self, files: list[dict] | None) -> list[dict] | None:
        """Kärtchen-Daten für die Anzeige, bei Bildern mit Vorschau."""
        if not files:
            return files
        out = []
        for f in files:
            if f.get("image"):
                p = chats.image_path(f["image"])
                f = {**f, "path": str(p), "thumb": str(chats.thumb_path(p))}
            elif f.get("preview"):  # vom Werkzeug grafiken_erstellen; path ist die Datei im Projekt
                f = {**f, "thumb": str(chats.image_path(f["preview"]))}
            out.append(f)
        return out

    # ================================================================ Statuszeile

    def _set_status(self, text: str, ok: bool = False):
        """Statuszeile des Modells: Haken, wenn geladen, dahinter ggf. die Freigabe als Rechenstation."""
        self._status_base = (text, ok)
        station = getattr(self, "station", None)
        for label in self._status_labels:
            label.configure(**(icons.opts("check", "ok", 14, disabled=None) if ok else {"image": ""}))
        self.status_var.set(text + (station.status_suffix() if station else ""))

    def refresh_status(self):
        self._set_status(*self._status_base)

    def _flash_status(self, text: str, ms: int = 8000):
        """Hinweis in der Statuszeile; danach steht dort wieder das Modell."""
        self.status_var.set(text)
        self.root.after(ms, self.refresh_status)

    def on_error(self):
        self._flash_status(tr('Unerwarteter Fehler, Näheres in den Einstellungen unter „Erweitert“'), 15000)

    def to_front(self):
        """Monhip wurde noch einmal gestartet: das offene Fenster zeigen."""
        if self.root.state() == "iconic":
            self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    # ================================================================ Kontextanzeige

    @staticmethod
    def _summary_title(count: int) -> str:
        return tr('Ältere Unterhaltung zusammengefasst  ·  {0} Nachrichten', count)

    def _estimate_context(self):
        """Kontextanzeige schätzen; genaue Werte kommen nach jeder Antwort."""
        self._meter_gen += 1
        gen, self._ctx = self._meter_gen, (None, False)
        self._draw_meter()
        if not (self.server.is_running() and self.server.model and self.server.n_ctx):
            return
        window, _budget = self._window({}, self._make_agent(), self.stop_event, None)
        messages = window.prepare(window.plain())

        def done(total, err):
            if gen == self._meter_gen and not err:
                self._ctx = (total, False)
                self._draw_meter()

        self.background(lambda: context.measure(window.base_url, messages, window.tools, window.image_tokens)[0], done)

    def _set_context(self, used: int):
        self._meter_gen += 1
        self._ctx = (used, True)
        self._draw_meter()

    def _fix_meter_height(self):
        """Feste Höhe: änderte sie sich beim Bereichswechsel, vermäße Tk den ganzen Verlauf neu."""
        m = self._meter
        m.update_idletasks()
        m.configure(height=max(w.winfo_reqheight() for w in m.winfo_children()) + 2 * METER_PAD)
        m.pack_propagate(False)

    def _show_think(self):
        """Denkstufe des geladenen Modells. Ohne Modell, oder wenn es nicht denkt, ist sie nicht da."""
        levels = self.server.thinking.levels if self.server.model else ()
        self.think_bar.set_levels([(level, denkstufen.label(level)) for level in levels],
                                  self._think_level() if levels else None, animate=not self.theme.reduce_motion)
        self._fit_think()

    def _fit_think(self):
        """Die Denkstufe bekommt den Platz, den die Knöpfe übrig lassen."""
        btn, s = self.think_btn, self.ui_scale
        taken = sum(b.winfo_reqwidth() for b in (btn, self.send_btn, self.mic_btn, self.attach_btn))
        if not self.think_bar.items or taken + 60 * s > self._inp_frame.winfo_width():
            btn.pack_forget()
        elif not btn.winfo_manager():
            btn.pack(side=tk.RIGHT, padx=(round(6 * s), round(10 * s)), after=self.mic_btn)

    def think_hint(self) -> str:
        level = self.think_bar.hover or self.think_bar.value
        return tr('Denken: {0}', denkstufen.label(level)) + "\n" + denkstufen.hint(level, self.server.thinking.own)

    def _draw_meter(self):
        """„Kontext 9.800 / 16.384 · 60 %“ mit Balken; im Teamwork der eigenen KI."""
        self._show_think()
        btn = self.ctx_btn
        total = self.server.n_ctx if self.server.model else None
        room = self.mode == "room"
        used, exact = self.room.ctx if room else self._ctx
        if self.mode not in ("chat", "room") or not total or (room and not self.room.connected):
            btn.pack_forget()
            return
        if not btn.winfo_manager():
            btn.pack(side=tk.RIGHT)
        fmt = lambda n: f"{n:,}".replace(",", ".")
        label = tr('Kontext deiner KI') if room else tr('Kontext')
        if used is None:
            self.ctx_text.set(f"{label} … / {fmt(total)}")
            btn.configure(image="")
            return
        frac = min(1.0, used / total)
        self.ctx_text.set(f"{label} {'' if exact else '≈ '}{fmt(used)} / {fmt(total)}  ·  {round(frac * 100)} %")
        col = self.theme_chat()
        color = col["ok"] if frac < 0.75 else col["warn"] if frac < 0.9 else col["error"]
        w, h = round(64 * self.ui_scale), max(4, round(5 * self.ui_scale))
        track = mix_hex(self.theme.pal["bg"], col["muted"], 0.35)
        before, self._ctx_image = self._ctx_image, tk.PhotoImage(master=btn, format="png", data=bar_png(
            w, h, max(h, round(w * frac)) if frac else 0, color, track, round(8 * self.ui_scale)))
        btn.configure(image=self._ctx_image)  # erst danach darf das alte Bild weg

    # ================================================================ Rückgängig, Fassungen, Bearbeiten, Zitat

    def _undo_fn(self, msg: dict):
        """Klick auf „Rückgängig“; None, wenn es nichts zurückzunehmen gibt."""
        nr = msg.get("_checkpoint")
        if not nr or msg.get("_checkpoint_undone") or not (checkpoints.DIR / str(nr) / "stand.json").is_file():
            return None
        return lambda: self._undo_answer(msg)

    def _undo_answer(self, msg: dict):
        """Datei-Änderungen einer Antwort zurücknehmen; der jetzige Stand wird vorher gesichert."""
        title = tr('Änderungen rückgängig machen?')
        if self.busy:
            dialogs.showinfo(title, tr('Bitte warten, bis die laufende Antwort fertig ist (oder „Stopp“).'))
            return
        if msg.get("_checkpoint_undone"):
            dialogs.showinfo(title, tr('Die Datei-Änderungen dieser Antwort sind schon rückgängig gemacht.'))
            return
        nr = msg.get("_checkpoint")
        try:
            data = checkpoints.load(nr)
        except ToolError:
            dialogs.showinfo(title, tr('Den alten Stand dieser Antwort gibt es nicht mehr – Monhip hebt nur die '
                                       'letzten {0} auf.', checkpoints.KEEP))
            return
        if not dialogs.askyesno(title, tr('Diesen Stand wiederherstellen:\n\n{0}',
                                          checkpoints.describe(data, max_paths=20, ui=True)), parent=self.root):
            return
        chat = self.chat_data

        def done(lines, err):
            if err:
                dialogs.showerror(title, tr('Wiederherstellen fehlgeschlagen: {0}', err))
                return
            msg["_checkpoint_undone"] = True
            if chat is not None and chat is self.chat_data:
                self._save_chat(touch=False)
                self.view.note(tr('Datei-Änderungen dieser Antwort rückgängig gemacht:') + "\n" + "\n".join(lines))
            elif chat is not None:
                chats.save_soon(chat, touch=False, on_error=self._chat_save_failed)

        self.background(lambda: checkpoints.restore(nr, plattform.recycle, before=checkpoints.Checkpoint()), done)

    def _msg_actions(self, index: int) -> dict:
        """Aktionen unter der eigenen Nachricht index."""
        m = self.history[index] if index < len(self.history) else {}
        actions = {"on_edit": lambda new_text: self.edit_message(index, new_text)}
        if m.get("_variants"):
            actions["versions"] = (m.get("_variant", 0), len(m["_variants"]))
            actions["on_version"] = lambda k: self.switch_version(index, k)
        return actions

    def _tail(self, index: int) -> list[dict]:
        """Verlauf ab Nachricht index als Fassung zum Aufbewahren."""
        first = {k: v for k, v in self.history[index].items() if k not in ("_variants", "_variant")}
        return [first] + self.history[index + 1:]

    def switch_version(self, index: int, k: int):
        """Zu einer anderen Fassung einer bearbeiteten Nachricht wechseln, samt Antworten. `_variants`: Verläufe ab
        hier, None an der Stelle `_variant` (diese Fassung steht im Verlauf)."""
        if self.busy:
            dialogs.showinfo("Monhip", tr('Bitte warten, bis die laufende Antwort fertig ist (oder „Stopp“).'))
            return
        m = self.history[index] if 0 <= index < len(self.history) else {}
        variants, cur = list(m.get("_variants") or []), m.get("_variant", 0)
        if not 0 <= k < len(variants) or k == cur or not variants[k]:
            return
        variants[cur] = self._tail(index)
        target, variants[k] = variants[k], None
        self.history = self.history[:index] + [{**target[0], "_variants": variants, "_variant": k}] + target[1:]
        y = self.chat.yview()[0]
        self._save_chat(touch=False)  # Reihenfolge der Chats bleibt
        self._render_history()
        self.view.scroll_to(y)

    def edit_message(self, index: int, new_text: str) -> bool:
        """Eigene Nachricht ändern: die bisherige Fassung bleibt (‹ 1/2 ›), das Modell antwortet neu. False = geht
        gerade nicht."""
        if self.busy:
            dialogs.showinfo("Monhip", tr('Bitte warten, bis die laufende Antwort fertig ist (oder „Stopp“).'))
            return False
        if not (0 <= index < len(self.history)) or self.history[index].get("role") != "user":
            return False
        prepared = self._prepare_turn()
        if not prepared:
            return False
        old = self.history[index]
        old_text = old.get("_text", old.get("content") or "")
        old_head = self._with_quote(old.get("_quote"), old_text)
        content = old.get("content") or ""
        docs_part = content[len(old_head):].lstrip("\n") if content.startswith(old_head) else ""
        new_head = self._with_quote(old.get("_quote"), new_text)
        msg = {**old, "content": "\n\n".join(p for p in (new_head, docs_part) if p),
               "_time": datetime.now().strftime(TIME_FMT)}
        if "_text" in old:
            msg["_text"] = new_text
        # bisherige Fassung samt Antworten aufheben; die neue ist die letzte
        variants = list(old.get("_variants") or [None])
        variants[old.get("_variant", 0)] = self._tail(index)
        msg["_variants"], msg["_variant"] = variants + [None], len(variants)
        self.history = self.history[:index] + [msg]
        self._save_chat()
        self._render_history()
        self._launch_turn(*prepared)
        return True

    @staticmethod
    def _with_quote(quote: str | None, text: str) -> str:
        """So geht ein Zitat ans Modell."""
        if not quote:
            return text
        block = "Ich beziehe mich auf diese Stelle deiner Antwort:\n" + "\n".join(
            "> " + ln for ln in quote.strip().splitlines())
        return f"{block}\n\n{text}" if text else block

    def _clear_compose(self):
        self.attachments.clear()
        self.quote = None
        self._render_attachments()

    def set_quote(self, text: str):
        self.quote = text.strip()[:2000]
        self._render_attachments()
        self.input.focus_set()

    # ================================================================ Bestätigungen

    def _confirm_from_worker(self, title, text, release: bool = False) -> str:
        """Aus einem Hintergrund-Thread: wartet auf die Antwort von ask_confirm."""
        done, box = threading.Event(), {}
        self.events.put(("confirm", (title, text, done, box, release)))
        done.wait()
        return box.get("answer", "no")

    def ask_confirm(self, title: str, text: str, release: bool = False) -> str:
        """Bestätigungsdialog mit Vorschau, z. B. Dateiinhalt oder Befehl → "yes", "no" oder "all". release: Freigabe
        eines eigenen Werkzeugs → "yes", "no" oder "free" (künftig ohne Rückfrage)."""
        win = dialogs.window(title, self.root, resizable=True)
        body = ttk.Frame(win, padding=16)
        body.pack(fill=tk.BOTH, expand=True)
        ttk.Label(body, text=title, style="Title.TLabel").pack(anchor="w")
        intro = tr('Nach der Freigabe steht es dem Modell in neuen Chats bereit und bleibt, auch wenn du diesen Chat löschst. '
                   'Es läuft mit deinen Rechten auf diesem Rechner – sieh dir den Code an:') if release else tr(
            'Das Modell möchte folgende Aktion ausführen:')
        ttk.Label(body, text=intro, style="Muted.TLabel", wraplength=round(620 * self.ui_scale)).pack(
            anchor="w", pady=(2, 8))
        lines = text.count("\n") + 1
        frame, box = scrolled(body, wrap=tk.WORD, width=88, height=max(4, min(lines + 1, 26 if release else 18)),
                              font=(plattform.MONO_FONT, 9), padx=8, pady=6)
        frame.pack(fill=tk.BOTH, expand=True)
        box.insert("1.0", text)
        box.configure(state=tk.DISABLED)
        self.theme.register_text(box)
        result = {"answer": "no"}

        def answer(value):
            result["answer"] = value
            win.destroy()

        bf = ttk.Frame(body)
        bf.pack(fill=tk.X, pady=(12, 0))
        ttk.Button(bf, text=tr('Ablehnen'), command=lambda: answer("no")).pack(side=tk.RIGHT)
        if release:
            free = tk.BooleanVar(master=win, value=False)
            ok = ttk.Button(bf, text=tr('Werkzeug freigeben'), style="Accent.TButton",
                            command=lambda: answer("free" if free.get() else "yes"))
            ttk.Checkbutton(bf, text=tr('Künftig ohne Rückfrage ausführen'), variable=free).pack(side=tk.LEFT)
        else:
            ttk.Button(bf, text=tr('Alle erlauben'), command=lambda: answer("all")).pack(side=tk.RIGHT, padx=(0, 6))
            ok = ttk.Button(bf, text=tr('Erlauben'), style="Accent.TButton", command=lambda: answer("yes"))
            ttk.Label(bf, text=tr('„Alle erlauben“ gilt bis zum Ende dieser Antwort.'), style="Muted.TLabel").pack(
                side=tk.LEFT)
        ok.pack(side=tk.RIGHT, padx=(0, 6))
        win.bind("<Escape>", lambda e: answer("no"))
        win.protocol("WM_DELETE_WINDOW", lambda: answer("no"))
        self.notify_done(tr('Monhip wartet auf deine Bestätigung'), title)
        dialogs.present(win, self.root, modal=True, focus=ok)
        return result["answer"]

    # ================================================================ Event-Schleife

    STREAM_EVENTS = {"assistant_start", "request", "reasoning", "content", "tool_call", "tool_result", "stats", "info",
                     "error", "confirm", "question", "done", "usage", "compress", "compressed", "steps", "context_full",
                     "progress", "made"}

    def _poll_events(self):
        """Ereignisse aus den Threads abholen; die nächste Runde wird zuerst geplant (auch bei offenem Dialog)."""
        fast = self.busy or self.stream_q or self.room.ai_busy  # während einer Antwort flüssiger
        # Zeichnen braucht höchstens die halbe Zeit, der Rest bleibt für Maus und Tastatur
        self.root.after(max(15, min(150, round(2000 * self._poll_cost))) if fast else 50, self._poll_events)
        started = time.perf_counter()
        try:
            self._poll_once()
        finally:
            spent = min(time.perf_counter() - started, 0.2)  # ein offener Dialog darin zählt nicht voll
            self._poll_cost = 0.7 * self._poll_cost + 0.3 * spent if fast else 0.0

    def _poll_once(self):
        logs = []
        try:
            while True:
                kind, data = self.events.get_nowait()
                if kind == "log":       # beim Laden kommen Hunderte Zeilen: gesammelt einfügen
                    logs.append(data)
                elif kind in self.STREAM_EVENTS:
                    self.stream_q.append((kind, data))
                else:
                    self._handle(kind, data)
        except queue.Empty:
            pass
        if logs:
            self._append_log("".join(logs))
        self._drain_stream()

    def _handle(self, kind, data):
        if kind == "call":
            fn, args = data
            fn(*args)
        elif kind == "room":            # vom Gastgeber
            self.room.on_client_event(*data)
        elif kind == "room_ai":         # Antwort der eigenen KI im Raum
            self.room.on_ai_event(data)
        elif kind == "room_ready":      # Raum erstellt oder beigetreten
            self.room.on_ready(data)

    def _append_log(self, text: str):
        self.log.configure(state=tk.NORMAL)
        self.log.insert(tk.END, text)
        if int(self.log.index("end-1c").split(".")[0]) > 5000:
            self.log.delete("1.0", "1000.0")
        self.log.see(tk.END)
        self.log.configure(state=tk.DISABLED)

    # ================================================================ Beenden

    def on_close(self):
        self.station.shutdown()  # bleibt für den nächsten Start eingeschaltet
        self.save_config()
        self.root.withdraw()  # sofort weg; Server und Raum brauchen evtl. ein paar Sekunden
        self.stop_event.set()
        self.load_cancel.set()  # auch kein Wiederladen nach einem Bild
        if self._tor_job:
            self._tor_job.set()
        self.tor_proc.stop()
        if self.expert_job:  # fertige Dateien sind gespeichert, nächstes Mal geht es weiter
            self.expert_job.stop_event.set()
        for cancel in self._downloads.values():
            cancel.set()
        self.recorder.cancel()
        self.speaker.shutdown()
        if self.busy:
            self.save_running()
        else:  # Rechenstand des offenen Chats sichern
            self._kv_save(self._kv_pending())
        self.room.ai_stop.set()
        self.room.shutdown()
        prozesse.stop_all()
        self.browser.shutdown()
        self.images.shutdown()
        speech.shutdown()
        self.server.stop()
        chats.flush()
        self.root.destroy()


if __name__ == "__main__":
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Monhip")  # Taskleiste: eigenes Symbol
    except Exception:
        pass
    # WM_CLASS für den Desktop-Eintrag unter Linux
    root = tk.Tk() if plattform.WINDOWS else tk.Tk(className="Monhip")
    root.report_callback_exception = protokoll.from_tk
    monhip = App(root)
    protokoll.notify = lambda: monhip.ui(monhip.on_error)
    zweitstart.listen(lambda done: monhip.ui(lambda: (monhip.to_front(), done())))
    root.mainloop()
