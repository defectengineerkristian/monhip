"""Einstellungsfenster (Modelle, Werkzeuge, Gedächtnis, Medien, Darstellung, Sprache, Erweitert) samt Updates,
Oberflächensprache, Design und „Suchen über“ (direkt oder über Tor). Teil von monhip.App (EinstellungenMixin)."""

from i18n import LANGUAGES as UI_LANGUAGES, tr, tr_in

import json
import sys
import threading
import tkinter as tk
import webbrowser
from pathlib import Path
from tkinter import filedialog, ttk

import aktualisieren
import dialogs
import hoerbuch
import icons
import images
import memory
import plattform
import reminders
import sprachausgabe
import spracherkennung as speech
import tor
import web
import konfig
from konfig import same_path
from modelle import custom_server_label
from agent import TOOL_GROUPS
from themes import FAMILY, label_to_key, THEMES
from widgets import scrolled


SETTINGS_PAD = 12  # Rand um die Reiter im Einstellungsfenster (Pixel)


def route_labels() -> dict[str, str]:
    """Einstellung „Suchen über“ (web_route)."""
    return {"direct": tr('DuckDuckGo (direkt)'), "tor": tr('DuckDuckGo über Tor (anonym)')}


class EinstellungenMixin:
    """Teil von monhip.App – self ist die App. Die Variablen der Einstellungen (self.agent_var …) legt
    _build_settings an; der Rest der App liest sie dort."""

    def _build_settings(self):
        win = tk.Toplevel(self.root)
        win.withdraw()
        win.title(tr('Einstellungen'))
        w, h = round(840 * self.ui_scale), round(600 * self.ui_scale)
        win.geometry(f"{w}x{h}")
        win.minsize(560, 460)
        win.transient(self.root)
        win.protocol("WM_DELETE_WINDOW", self.close_settings)
        win.bind("<Escape>", lambda e: self.close_settings())
        self.theme.register_window(win)
        self.settings_win = win
        self._settings_placed = False
        self._tabrow: tuple[str, int] | None = None  # (Design, Breite der Reiterzeile) – _settings_width()

        outer = ttk.Frame(win, padding=SETTINGS_PAD)
        outer.pack(fill=tk.BOTH, expand=True)
        bar = ttk.Frame(outer)
        bar.pack(side=tk.BOTTOM, fill=tk.X, pady=(10, 0))
        ttk.Button(bar, text=tr('Schließen'), command=self.close_settings).pack(side=tk.RIGHT)
        ttk.Label(bar, text=tr('Monhip v{0}  ·  Änderungen werden automatisch gespeichert.', self.version),
                  style="Muted.TLabel").pack(side=tk.LEFT)
        nb = ttk.Notebook(outer, style="Settings.TNotebook")  # Reiter je nach Platzbedarf breiter: _settings_width()
        nb.pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        self.settings_nb = nb
        tabs = {}
        for key, title in [("models", tr('Modelle')), ("tools", tr('Werkzeuge')), ("memory", tr('Gedächtnis')),
                           ("images", tr('Medien')), ("look", tr('Darstellung')), ("speech", tr('Sprache')),
                           ("log", tr('Erweitert'))]:
            tabs[key] = ttk.Frame(nb, padding=14)
            nb.add(tabs[key], text=title)
        self.settings_tabs = tabs

        # ---- Modelle: Auswahl und Laden, darunter Backend, Parameter und System-Prompt
        t = tabs["models"]
        t.columnconfigure(2, weight=1)
        ttk.Label(t, text=tr('Modell')).grid(row=0, column=0, sticky="w", padx=(0, 12))
        self.settings_model_var = tk.StringVar()
        self.settings_model_combo = ttk.Combobox(t, textvariable=self.settings_model_var, state="readonly",
                                                 font=(FAMILY, 10))
        self.settings_model_combo.grid(row=0, column=1, columnspan=2, sticky="ew")
        self.settings_model_combo.bind("<<ComboboxSelected>>",
                                       lambda e: self._select_model(self.settings_model_combo.current()))
        self.theme.register_combo(self.settings_model_combo)
        self.models_info = tk.StringVar()
        ttk.Label(t, textvariable=self.models_info, style="Muted.TLabel", wraplength=round(560 * self.ui_scale)).grid(
            row=1, column=1, columnspan=2, sticky="w", pady=(2, 0))
        bf = ttk.Frame(t)
        bf.grid(row=2, column=1, columnspan=2, sticky="ew", pady=(6, 0))
        for i, (txt, cmd) in enumerate([(tr('Aktualisieren'), self.refresh_models),
                                        (tr('Modellordner öffnen'), self.open_model_dir),
                                        (tr('Weitere Ordner…'), self.open_sources),
                                        (tr('Datei öffnen…'), lambda: self.add_file(self.settings_win)),
                                        (tr('Herunterladen…'), self.open_download)]):
            ttk.Button(bf, text=txt, command=cmd).grid(row=0, column=i, sticky="ew", padx=(0 if i == 0 else 4, 0))
            bf.columnconfigure(i, weight=1)
        lb = ttk.Frame(t)
        lb.grid(row=3, column=1, columnspan=2, sticky="w", pady=(8, 0))
        self.load_btn2 = ttk.Button(lb, text=tr('Modell laden'), style="Accent.TButton", command=self.load_model,
                                    **icons.opts("play", "accent_fg"))
        self.load_btn2.pack(side=tk.LEFT)
        ttk.Button(lb, text=tr('Entladen'), command=self.unload_model, **icons.opts("stop")).pack(
            side=tk.LEFT, padx=(4, 0))
        self._status_labels.append(ttk.Label(lb, textvariable=self.status_var, style="Muted.TLabel"))
        self._status_labels[-1].pack(side=tk.LEFT, padx=(10, 0))
        ttk.Separator(t).grid(row=4, column=0, columnspan=3, sticky="ew", pady=12)

        self.server_var = tk.StringVar()
        labels = [s["label"] for s in self.servers] + [custom_server_label()]
        ttk.Label(t, text="Backend").grid(row=5, column=0, sticky="w", padx=(0, 12))
        self.server_combo = ttk.Combobox(t, textvariable=self.server_var, values=labels, state="readonly")
        self.server_combo.grid(row=5, column=1, columnspan=2, sticky="ew")
        self.server_combo.bind("<<ComboboxSelected>>", self._on_server_selected)
        self.theme.register_combo(self.server_combo)
        if self.cfg["server_exe"]:
            match = [s["label"] for s in self.servers if s["exe"] == self.cfg["server_exe"]]
            self.server_var.set(match[0] if match else self.cfg["server_exe"])
        elif self.servers:
            self.server_var.set(self.servers[0]["label"])
        sf = ttk.Frame(t)
        sf.grid(row=6, column=1, columnspan=2, sticky="ew", pady=(6, 8))
        self.srv_btn = ttk.Button(sf, text=tr('llama.cpp herunterladen / aktualisieren'), command=self.download_server)
        self.srv_btn.pack(side=tk.LEFT)
        self.srv_status = tk.StringVar(value=tr('Neueste Version von github.com/ggml-org/llama.cpp, passend zur Grafikkarte')
                                       if self.servers else tr('Noch nicht installiert – wird zum Laden von Modellen gebraucht'))
        ttk.Label(sf, textvariable=self.srv_status, style="Muted.TLabel", wraplength=round(400 * self.ui_scale)
                  ).pack(side=tk.LEFT, padx=(10, 0))

        # Parameter je eine Zeile: Feld, daneben der Hinweis
        self.ctx_var = tk.StringVar(value=str(self.cfg["ctx"]))
        self.ngl_var = tk.StringVar(value=self.cfg["ngl"])
        self.extra_var = tk.StringVar(value=self.cfg["extra_args"])
        self.temp_var = tk.StringVar(value=str(self.cfg["temperature"]))
        self.maxtok_var = tk.StringVar(value=str(self.cfg["max_tokens"]))
        self.presence_var = tk.StringVar(value=str(self.cfg["presence_penalty"]))
        self.vision_var = tk.BooleanVar(value=self.cfg["vision"])
        self.imgtok_var = tk.StringVar(value=str(self.cfg["image_tokens"]))
        rows = [(tr('Kontext (Tokens)'), self.ctx_var, tr('Mindestens 16384 für Websuche')),
                (tr('GPU-Layers'), self.ngl_var, tr('„auto“ passt das Modell an den Grafikspeicher an')),
                (tr('Extra-Argumente'), self.extra_var, tr('z. B. --n-cpu-moe 10 oder -fa on')),
                (tr('Temperatur'), self.temp_var, tr('niedriger = sachlicher, höher = kreativer')),
                (tr('Presence Penalty'), self.presence_var,
                 tr('bremst Wiederholungen – gegen Denkschleifen bei Qwen (empfohlen 1,5; 0 = aus)')),
                (tr('Max. Antwort-Tokens'), self.maxtok_var, ""),
                (tr('Max. Tokens pro Bild'), self.imgtok_var, tr('mehr = Details und kleine Schrift besser erkennbar, braucht aber mehr Kontext'))]
        for r, (txt, var, hint) in enumerate(rows, start=7):
            ttk.Label(t, text=txt).grid(row=r, column=0, sticky="w", padx=(0, 12), pady=(3, 0))
            ttk.Entry(t, textvariable=var, width=22).grid(row=r, column=1, sticky="w", pady=(3, 0))
            if hint:
                ttk.Label(t, text=hint, style="Muted.TLabel", wraplength=round(380 * self.ui_scale)).grid(
                    row=r, column=2, sticky="w", padx=(10, 0), pady=(3, 0))
        r = 7 + len(rows)
        ttk.Checkbutton(t, text=tr('Bildverständnis laden (mmproj-Datei im Ordner des Modells, ca. 1 GB Grafikspeicher)'),
                        variable=self.vision_var).grid(row=r, column=0, columnspan=3, sticky="w", pady=(8, 0))
        self.compress_var = tk.BooleanVar(value=self.cfg["auto_compress"])
        self.kv_var = tk.BooleanVar(value=self.cfg["kv_save"])
        opts = ttk.Frame(t)
        opts.grid(row=r + 1, column=0, columnspan=3, sticky="w", pady=(4, 0))
        ttk.Checkbutton(opts, text=tr('Ältere Unterhaltung automatisch zusammenfassen, wenn der Kontext knapp wird'),
                        variable=self.compress_var).pack(anchor="w")
        ttk.Checkbutton(opts, text=tr('Rechenstand langer Chats speichern – sie öffnen sich danach ohne neues Einlesen '
                                      '(braucht Speicherplatz, wirkt ab dem nächsten Laden)'),
                        variable=self.kv_var, command=self._kv_toggled).pack(anchor="w", pady=(4, 0))
        ttk.Separator(t).grid(row=r + 2, column=0, columnspan=3, sticky="ew", pady=12)

        ttk.Label(t, text=tr('System-Prompt – wird jeder Unterhaltung als Anweisung vorangestellt:')).grid(
            row=r + 3, column=0, columnspan=3, sticky="w", pady=(0, 6))
        sys_frame, self.sys_text = scrolled(t, wrap=tk.WORD, font=(FAMILY, 10), padx=8, pady=6, height=4)
        sys_frame.grid(row=r + 4, column=0, columnspan=3, sticky="nsew")
        t.rowconfigure(r + 4, weight=1)  # der System-Prompt bekommt den übrigen Platz
        self.sys_text.insert("1.0", self.cfg["system_prompt"])
        self.theme.register_text(self.sys_text)

        # ---- Werkzeuge
        t = tabs["tools"]
        self.web_var = tk.BooleanVar(value=self.cfg["web_enabled"])
        self.agent_var = tk.BooleanVar(value=self.cfg["agent_enabled"])
        self.cmd_var = tk.BooleanVar(value=self.cfg["agent_commands"])
        self.git_var = tk.BooleanVar(value=self.cfg["git_enabled"])
        self.confirm_var = tk.BooleanVar(value=self.cfg["agent_confirm"])
        self.ws_var = tk.StringVar(value=self.cfg["agent_workspace"])
        self.extra_folders: list[str] = list(self.cfg["agent_folders"])
        web = ttk.Frame(t)
        web.grid(row=0, column=0, columnspan=2, sticky="w")
        ttk.Checkbutton(web, text=tr('Internetzugriff (Websuche & Seiten lesen)'), variable=self.web_var).pack(
            anchor="w")
        self.web_browser_var = tk.BooleanVar(value=self.cfg["web_via_browser"])
        self.web_browser_check = ttk.Checkbutton(
            web, text=tr('Über den Browser in der Seitenleiste – du siehst mit und erledigst Anmeldungen und Captchas '
                         '(sonst im Hintergrund)'), variable=self.web_browser_var)
        self.web_browser_check.pack(anchor="w", padx=(24, 0), pady=(4, 0))
        # Suchen über: direkt oder über Tor (web.use_tor) – mit Tor nie heimlich direkt, ohne Browser-Seitenleiste
        route = self._route_frame = ttk.Frame(web)
        route.pack(anchor="w", padx=(24, 0), pady=(8, 0))
        ttk.Label(route, text=tr('Suchen über')).pack(side=tk.LEFT)
        labels = route_labels()
        self.route_var = tk.StringVar(value=labels.get(self.cfg.get("web_route"), labels["direct"]))
        combo = ttk.Combobox(route, textvariable=self.route_var, values=list(labels.values()), state="readonly",
                             width=32)
        combo.pack(side=tk.LEFT, padx=(8, 0))
        combo.bind("<<ComboboxSelected>>", lambda e: self._on_route())
        self.theme.register_combo(combo)
        self.tor_row = ttk.Frame(web)
        self.tor_status = tk.StringVar()
        ttk.Label(self.tor_row, textvariable=self.tor_status, style="Muted.TLabel",
                  wraplength=round(560 * self.ui_scale)).pack(anchor="w")
        self.tor_btn = ttk.Button(self.tor_row, text=tr('Erneut prüfen'), command=lambda: self._ensure_tor(ask=True),
                                  **icons.opts("refresh"))
        self.tor_btn.pack(anchor="w", pady=(4, 0))
        # warum es (wieder) „direkt“ ist – nach einem abgelehnten oder gescheiterten Tor-Modus
        self._route_note = tk.StringVar()
        self._route_note_label = ttk.Label(web, textvariable=self._route_note, style="Muted.TLabel",
                                           wraplength=round(560 * self.ui_scale))
        self._show_route(ask=False)  # beim Start: ein eingerichtetes Tor gleich starten, aber nichts fragen
        ttk.Separator(t).grid(row=3, column=0, columnspan=2, sticky="ew", pady=12)
        self.screen_var = tk.BooleanVar(value=self.cfg["screenshots_enabled"])
        ttk.Checkbutton(t, text=tr(
            'Dateien & Ordner – lesen, schreiben, Bilder ansehen, Word/Excel/PowerPoint, Programmierprojekte'), variable=self.agent_var).grid(row=4, column=0, columnspan=2,
                                                                                     sticky="w")
        ttk.Checkbutton(t, text=tr('Befehle & Programme ausführen (PowerShell, Python)') if plattform.WINDOWS else
                        tr('Befehle & Programme ausführen (Bash, Python)'), variable=self.cmd_var).grid(
            row=5, column=0, columnspan=2, sticky="w", pady=(4, 0))
        ttk.Checkbutton(t, text=tr(
            'Git & GitHub – Commits, Branches, Push und Pull Requests (nur mit Dateien & Ordner; Push fragt jedes Mal)'),
            variable=self.git_var).grid(row=6, column=0, columnspan=2, sticky="w", pady=(4, 0))
        ttk.Checkbutton(t, text=tr(
            'Bildschirmfotos – das Modell darf deinen Bildschirm ansehen (fragt jedes Mal, nur mit Bildverständnis)'), variable=self.screen_var).grid(
            row=7, column=0, columnspan=2, sticky="w", pady=(4, 0))
        # Programme bedienen nur unter Windows (steuerung.py)
        self.control_var = tk.BooleanVar(value=self.cfg["control_enabled"] and plattform.CAN_CONTROL)
        if plattform.CAN_CONTROL:
            ttk.Checkbutton(t, text=tr(
                'Programme bedienen – das Modell darf ein Fenster mit Tastatur und Maus steuern (fragt je Fenster, nur '
                'mit Bildverständnis)'), variable=self.control_var).grid(row=8, column=0, columnspan=2, sticky="w",
                                                                         pady=(4, 0))
        ttk.Checkbutton(t, text=tr('Jede Aktion bestätigen (empfohlen)'), variable=self.confirm_var).grid(
            row=9, column=0, columnspan=2, sticky="w", pady=(4, 0))
        # Werkzeuggruppen einzeln abschaltbar (jede kostet Kontext); gesperrt, solange ihre Voraussetzung aus ist
        ttk.Label(t, text=tr('Werkzeuggruppen'), style="Muted.TLabel").grid(row=10, column=0, columnspan=2, sticky="w",
                                                                            pady=(10, 2))
        gf = ttk.Frame(t)
        gf.grid(row=11, column=0, columnspan=2, sticky="ew")
        saved = self.cfg["tool_groups"] if isinstance(self.cfg.get("tool_groups"), dict) else {}
        self.group_vars = {g: tk.BooleanVar(value=bool(saved.get(g, True))) for g in TOOL_GROUPS}
        self._group_boxes = {}
        for i, (g, label) in enumerate((
                ("calc", tr('Rechnen')), ("checkpoints", tr('Rückgängig (Checkpoints)')), ("plan", tr('Arbeitsplan')),
                ("office", tr('Word, Excel, PowerPoint, PDF')), ("organize", tr('Dateien ordnen & Speicher')),
                ("media", tr('PDFs & Bilder bearbeiten')), ("processes", tr('Hintergrund-Prozesse')),
                ("download", tr('Dateien herunterladen')), ("clipboard", tr('Zwischenablage')),
                ("network", tr('Netzwerk ansehen')), ("devices", tr('Geräte (USB, Bluetooth, seriell)')),
                ("dev", tr('Programmier-Helfer (Tests, Python-Umgebung, lokale Webserver)')),
                ("system", tr('System ansehen (Programme, Protokoll)')))):
            box = ttk.Checkbutton(gf, text=label, variable=self.group_vars[g])
            box.grid(row=i // 3, column=i % 3, sticky="w", padx=(0, 18), pady=(2, 0))
            self._group_boxes[g] = box
        for var in (self.agent_var, self.cmd_var, self.web_var):
            var.trace_add("write", lambda *a: self._update_group_boxes())
        self._update_group_boxes()
        ttk.Label(t, text=tr(
            'Freigegebene Ordner – nur hier darf das Modell lesen und schreiben. ★ = Arbeitsordner (Standard für '
            'neue Dateien):'), style="Muted.TLabel",
                  wraplength=round(600 * self.ui_scale)).grid(row=12, column=0, columnspan=2, sticky="w", pady=(10, 2))
        lf, self.folder_list = self._listbox(t, height=4)
        lf.grid(row=13, column=0, columnspan=2, sticky="nsew")
        self.folder_list.bind("<Delete>", lambda e: self._remove_folder())
        bf = ttk.Frame(t)
        bf.grid(row=14, column=0, columnspan=2, sticky="w", pady=(6, 0))
        ttk.Button(bf, text=tr('Ordner hinzufügen…'), command=self._add_folder).pack(side=tk.LEFT)
        ttk.Button(bf, text=tr('Als Arbeitsordner'), command=self._main_folder, **icons.opts("star")).pack(
            side=tk.LEFT, padx=(4, 0))
        ttk.Button(bf, text=tr('Entfernen'), command=self._remove_folder).pack(side=tk.LEFT, padx=(4, 0))
        t.columnconfigure(0, weight=1)
        t.rowconfigure(13, weight=1)
        self._fill_folders()

        # ---- Gedächtnis und Erinnerungen
        t = tabs["memory"]
        self.memory_var = tk.BooleanVar(value=self.cfg["memory_enabled"])
        self.reminder_var = tk.BooleanVar(value=self.cfg["reminders_enabled"])
        wrap = round(600 * self.ui_scale)
        ttk.Checkbutton(t, text=tr('Gedächtnis – das Modell darf sich Dinge über alle Chats hinweg merken'),
                        variable=self.memory_var).grid(row=0, column=0, sticky="w")
        ttk.Label(t, text=tr(
            'Zum Beispiel „Merk dir, dass ich kurze Antworten mag“. Jeder neue Chat bekommt das Gemerkte mit.'), style="Muted.TLabel", wraplength=wrap).grid(row=1, column=0, sticky="w",
                                                                                     pady=(2, 6))
        frame, self.memory_list = self._listbox(t, height=4)
        frame.grid(row=2, column=0, sticky="nsew")
        self.memory_list.bind("<Delete>", lambda e: self._forget_selected())
        bf = ttk.Frame(t)
        bf.grid(row=3, column=0, sticky="w", pady=(6, 0))
        ttk.Button(bf, text=tr('Löschen'), command=self._forget_selected).pack(side=tk.LEFT)
        ttk.Button(bf, text=tr('Alles vergessen'), command=self._forget_all).pack(side=tk.LEFT, padx=(4, 0))
        ttk.Separator(t).grid(row=4, column=0, sticky="ew", pady=12)
        ttk.Checkbutton(t, text=tr('Erinnerungen – das Modell darf Erinnerungen stellen (Windows-Benachrichtigung)')
                        if plattform.WINDOWS else
                        tr('Erinnerungen – das Modell darf Erinnerungen stellen (Benachrichtigung auf dem Desktop)'),
                        variable=self.reminder_var).grid(row=5, column=0, sticky="w")
        ttk.Label(t, text=tr(
            'Zum Beispiel „Erinnere mich in 20 Minuten an den Ofen“. Fällige Erinnerungen erscheinen, solange das '
            'Programm läuft – sonst beim nächsten Start.'), style="Muted.TLabel",
                  wraplength=wrap).grid(row=6, column=0, sticky="w", pady=(2, 6))
        frame, self.reminder_list = self._listbox(t, height=4)
        frame.grid(row=7, column=0, sticky="nsew")
        self.reminder_list.bind("<Delete>", lambda e: self._cancel_selected_reminder())
        ttk.Button(t, text=tr('Löschen'), command=self._cancel_selected_reminder).grid(row=8, column=0, sticky="w",
                                                                                 pady=(6, 0))
        t.columnconfigure(0, weight=1)
        t.rowconfigure(2, weight=1)
        t.rowconfigure(7, weight=1)
        self._fill_memory()

        # ---- Sprache (whisper.cpp)
        t = tabs["speech"]
        self.speech_model_var = tk.StringVar(value=speech.MODELS.get(self.cfg["speech_model"],
                                                                     speech.MODELS[speech.DEFAULT_MODEL]))
        self.speech_lang_var = tk.StringVar(value=next((k for k, v in speech.LANGUAGES.items()
                                                        if v == self.cfg["speech_language"]), tr("Deutsch")))
        ttk.Label(t, text=tr('Spracherkennung'),
                  style="Title.TLabel").grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 12))
        self.speech_btn = ttk.Button(t, text=tr('Spracherkennung herunterladen / aktualisieren'),
                                     command=self.download_speech)
        self.speech_btn.grid(row=2, column=0, columnspan=2, sticky="w")
        self.speech_status = tk.StringVar(value=speech.describe())
        ttk.Label(t, textvariable=self.speech_status, style="Muted.TLabel", wraplength=wrap).grid(
            row=3, column=0, columnspan=2, sticky="w", pady=(2, 12))
        for r, (label, var, values) in enumerate(((tr('Modell'), self.speech_model_var, list(speech.MODELS.values())),
                                                  (tr('Sprache'), self.speech_lang_var, list(speech.LANGUAGES))), 4):
            ttk.Label(t, text=label).grid(row=r, column=0, sticky="w", padx=(0, 12), pady=3)
            combo = ttk.Combobox(t, textvariable=var, values=values, state="readonly", width=48)
            combo.grid(row=r, column=1, sticky="w", pady=3)
            self.theme.register_combo(combo)
        # ---- Sprachausgabe (Piper): Vorlesen und Gesprächsmodus
        ttk.Separator(t).grid(row=6, column=0, columnspan=2, sticky="ew", pady=14)
        ttk.Label(t, text=tr('Sprachausgabe'), style="Title.TLabel").grid(
            row=7, column=0, columnspan=2, sticky="w", pady=(0, 12))
        self.tts_btn = ttk.Button(t, text=tr('Sprachausgabe herunterladen / aktualisieren'), command=self.download_tts)
        self.tts_btn.grid(row=8, column=0, columnspan=2, sticky="w")
        voice = sprachausgabe.voice_key(self.cfg["tts_voice"], self.cfg["ui_language"])
        self.tts_status = tk.StringVar(value=sprachausgabe.describe(voice))
        ttk.Label(t, textvariable=self.tts_status, style="Muted.TLabel", wraplength=wrap).grid(
            row=9, column=0, columnspan=2, sticky="w", pady=(2, 12))
        speeds = sprachausgabe.speed_labels()
        self.tts_voice_var = tk.StringVar(value=sprachausgabe.VOICES[voice]["label"])
        self.tts_speed_var = tk.StringVar(value=speeds.get(self.cfg["tts_speed"], speeds["normal"]))
        for r, (label, var, values) in enumerate((
                (tr('Stimme'), self.tts_voice_var, [v["label"] for v in sprachausgabe.VOICES.values()]),
                (tr('Tempo'), self.tts_speed_var, list(speeds.values()))), 10):
            ttk.Label(t, text=label).grid(row=r, column=0, sticky="w", padx=(0, 12), pady=3)
            combo = ttk.Combobox(t, textvariable=var, values=values, state="readonly", width=48)
            combo.grid(row=r, column=1, sticky="w", pady=3)
            self.theme.register_combo(combo)
            combo.bind("<<ComboboxSelected>>", lambda e: self.tts_status.set(sprachausgabe.describe(self._tts_voice())))
        self.tts_auto_var = tk.BooleanVar(value=self.cfg["tts_auto"])
        ttk.Checkbutton(t, text=tr('Antworten automatisch vorlesen'), variable=self.tts_auto_var).grid(
            row=12, column=0, columnspan=2, sticky="w", pady=(8, 0))
        ttk.Label(t, text=tr(
            'Unter jeder Antwort steht „Vorlesen“. Im Gesprächsmodus (Kopfhörer neben dem Mikrofon) geht das Gesagte '
            'gleich ab, und die Antwort wird vorgelesen. Die Sprachausgabe läuft auf dem Prozessor und braucht keinen '
            'Grafikspeicher.'), style="Muted.TLabel", wraplength=wrap).grid(
            row=13, column=0, columnspan=2, sticky="w", pady=(4, 0))
        # ---- Hörbuch (Qwen3-TTS über audio.cpp): Werkzeug hoerbuch_erstellen
        ttk.Separator(t).grid(row=14, column=0, columnspan=2, sticky="ew", pady=14)
        ttk.Label(t, text=tr('Hörbuch'), style="Title.TLabel").grid(
            row=15, column=0, columnspan=2, sticky="w", pady=(0, 12))
        self.audiobook_btn = ttk.Button(t, text=tr('Hörbuch-Stimme herunterladen / aktualisieren'),
                                        command=self.download_audiobook)
        self.audiobook_btn.grid(row=16, column=0, columnspan=2, sticky="w")
        book_voice = hoerbuch.voice_key(self.cfg["audiobook_voice"])
        self.audiobook_status = tk.StringVar(value=hoerbuch.describe(book_voice))
        ttk.Label(t, textvariable=self.audiobook_status, style="Muted.TLabel", wraplength=wrap).grid(
            row=17, column=0, columnspan=2, sticky="w", pady=(2, 12))
        self.audiobook_voice_var = tk.StringVar(value=hoerbuch.VOICES[book_voice]["label"])
        ttk.Label(t, text=tr('Stimme')).grid(row=18, column=0, sticky="w", padx=(0, 12), pady=3)
        combo = ttk.Combobox(t, textvariable=self.audiobook_voice_var, state="readonly", width=48,
                             values=[v["label"] for v in hoerbuch.VOICES.values()])
        combo.grid(row=18, column=1, sticky="w", pady=3)
        combo.bind("<<ComboboxSelected>>",
                   lambda e: self.audiobook_status.set(hoerbuch.describe(self._audiobook_voice())))
        self.theme.register_combo(combo)
        ttk.Label(t, text=tr(
            'Im Chat: „Mach aus der PDF ein Hörbuch“ – Monhip lässt Seitenzahlen, Kopfzeilen, Fußnoten und '
            'Verzeichnisse weg und speichert eine MP3 je Kapitel neben der PDF. Die Stimme läuft auf der Grafikkarte; '
            'das Sprachmodell wird dafür entladen und danach wieder geladen.'), style="Muted.TLabel",
                  wraplength=wrap).grid(row=19, column=0, columnspan=2, sticky="w", pady=(4, 0))
        t.columnconfigure(1, weight=1)

        # ---- Bilder (stable-diffusion.cpp)
        self.images.build_settings(tabs["images"])

        # ---- Darstellung
        t = tabs["look"]
        ttk.Label(t, text=tr('Design')).grid(row=0, column=0, sticky="w", padx=(0, 12))
        self.theme_var = tk.StringVar()
        self.theme_combo = ttk.Combobox(t, textvariable=self.theme_var, state="readonly", width=28,
                                        values=[th["label"] for th in THEMES.values()])
        self.theme_combo.grid(row=0, column=1, sticky="w")
        self.theme_combo.bind("<<ComboboxSelected>>",
                              lambda e: self.set_theme(label_to_key(self.theme_var.get())))
        self.theme.register_combo(self.theme_combo)
        self.motion_var = tk.BooleanVar(value=self.cfg["reduce_motion"])
        ttk.Checkbutton(t, text=tr("Animationen reduzieren"), variable=self.motion_var,
                        command=self._motion_changed).grid(row=0, column=2, padx=16, sticky="w")
        ttk.Label(t, text=tr('Eigene Farben: in themes.py einen Eintrag in THEMES anpassen oder hinzufügen.'),
                  style="Muted.TLabel").grid(row=1, column=0, columnspan=2, sticky="w", pady=(10, 0))
        ttk.Separator(t).grid(row=2, column=0, columnspan=2, sticky="ew", pady=14)
        self.think_title_var = tk.BooleanVar(value=self.cfg["think_titles"])
        ttk.Checkbutton(t, text=tr('Denkprozess mit kurzer Überschrift zusammenfassen'),
                        variable=self.think_title_var).grid(row=3, column=0, columnspan=2, sticky="w")
        ttk.Label(t, text=tr(
            'Nach jeder Antwort fasst das geladene Modell seinen (zugeklappten) Denkprozess in wenigen Wörtern '
            'zusammen – eine kleine zusätzliche Anfrage. Ausgeschaltet heißt der Block einfach „Gedankengang“.'), style="Muted.TLabel",
                  wraplength=round(560 * self.ui_scale)).grid(row=4, column=0, columnspan=2, sticky="w", pady=(4, 0))

        ttk.Label(t, text=tr("Oberflächensprache")).grid(row=5, column=0, sticky="w", pady=(18, 0))
        self.ui_language_var = tk.StringVar(value=next(
            label for label, code in UI_LANGUAGES.items() if code == self.cfg["ui_language"]))
        self.ui_language_combo = ttk.Combobox(t, textvariable=self.ui_language_var, values=list(UI_LANGUAGES),
                                             state="readonly", width=28)
        self.ui_language_combo.grid(row=5, column=1, sticky="w", pady=(18, 0))
        self.ui_language_combo.bind("<<ComboboxSelected>>", self._change_ui_language)
        self.theme.register_combo(self.ui_language_combo)

        ttk.Separator(t).grid(row=6, column=0, columnspan=2, sticky="ew", pady=14)
        self.notify_var = tk.BooleanVar(value=self.cfg["notify_done"])
        ttk.Checkbutton(t, text=tr('Benachrichtigen, wenn etwas fertig ist, während Monhip im Hintergrund ist'),
                        variable=self.notify_var).grid(row=7, column=0, columnspan=2, sticky="w")
        ttk.Label(t, text=tr(
            'Zum Beispiel eine längere Antwort, ein Bild, eine Auswertung, ein Download oder ein geladenes Modell – '
            'und wenn eine Aktion auf deine Bestätigung wartet. Was in wenigen Sekunden fertig ist, meldet sich '
            'nicht.'), style="Muted.TLabel", wraplength=round(560 * self.ui_scale)).grid(
            row=8, column=0, columnspan=2, sticky="w", pady=(4, 0))
        self.autostart_var = tk.BooleanVar(value=plattform.autostart_enabled())
        ttk.Checkbutton(t, text=tr('Monhip beim Anmelden starten'), variable=self.autostart_var,
                        command=self._toggle_autostart).grid(row=9, column=0, columnspan=2, sticky="w", pady=(12, 0))
        ttk.Label(t, text=tr(
            'Praktisch für die Rechenstation: Nach einem Neustart sind die Freigabe bzw. die Fernarbeit von selbst '
            'wieder da.'), style="Muted.TLabel", wraplength=round(560 * self.ui_scale)).grid(
            row=10, column=0, columnspan=2, sticky="w", pady=(4, 0))

        # ---- Erweitert: Server-Log, darunter manuelle Updates (aktualisieren.py)
        t = tabs["log"]
        updates = ttk.Frame(t)
        updates.pack(side=tk.BOTTOM, fill=tk.X, pady=(12, 0))  # zuerst unten: bleibt sichtbar
        ttk.Label(t, text=tr('Server-Log'), style="Title.TLabel").pack(side=tk.TOP, anchor="w", pady=(0, 6))
        log_frame, self.log = scrolled(t, wrap=tk.NONE, state=tk.DISABLED, font=(plattform.MONO_FONT, 9),
                                            padx=6, pady=4)
        log_frame.pack(fill=tk.BOTH, expand=True)
        self.theme.register_text(self.log)
        self._build_updates(updates)

    # ---------------------------------------------------------------- Manuelle Updates (aktualisieren.py)

    def _build_updates(self, f: ttk.Frame):
        """Einstellungen → Erweitert: neueste Fassung suchen und einspielen (vor allem Linux und macOS)."""
        ttk.Separator(f).pack(fill=tk.X, pady=(0, 10))
        ttk.Label(f, text=tr('Updates'), style="Title.TLabel").pack(anchor="w")
        self.update_kind, self.update_info, self.update_cancel = aktualisieren.install_kind(), None, None
        self.update_status = tk.StringVar(value=tr('Installiert: Monhip v{0}', self.version) + (
            "" if self.cfg.get("update_prompt", True) else
            tr('  ·  Beim Start fragt Monhip erst nach dem nächsten Update wieder.')))
        ttk.Label(f, textvariable=self.update_status, wraplength=round(620 * self.ui_scale)).pack(anchor="w",
                                                                                                 pady=(4, 6))
        row = ttk.Frame(f)
        row.pack(anchor="w")
        self.update_check_btn = ttk.Button(row, text=tr('Nach Updates suchen'), command=self.check_updates,
                                           **icons.opts("refresh"))
        self.update_check_btn.pack(side=tk.LEFT)
        self.update_btn = ttk.Button(row, text=tr('Jetzt aktualisieren'), style="Accent.TButton",
                                     command=self.run_update, **icons.opts("download", "accent_fg"))
        self.update_notes_btn = ttk.Button(row, text=tr('Was ist neu?'), command=lambda: webbrowser.open(
            (self.update_info or {}).get("page") or aktualisieren.RELEASES_PAGE))
        hint = {"setup": tr('Monhip wurde mit dem Windows-Installer eingerichtet: Das Update lädt den neuen Installer und '
                            'startet ihn.'),
                "deb": tr('Monhip ist als Linux-Paket installiert: Das Update lädt das neue Paket, installiert wird es '
                          'nach Eingabe deines Passworts.'),
                "git": tr('Monhip läuft aus einem Git-Klon: Das Update holt den neuesten Stand mit „git pull“.'),
                "files": tr('Das Update ersetzt die Programmdateien (app und Monhip.pyw) durch die neue Fassung. Chats, '
                            'Modelle und Einstellungen bleiben; die bisherigen Programmdateien liegen danach als '
                            '„app.vorher“ daneben.')}[self.update_kind]
        ttk.Label(f, text=hint, style="Muted.TLabel", wraplength=round(620 * self.ui_scale)).pack(anchor="w",
                                                                                                 pady=(6, 0))

    def check_updates(self):
        self.update_check_btn.state(["disabled"])
        self.update_status.set(tr('Suche auf GitHub …'))
        self.background(aktualisieren.latest, self._update_checked)

    def _update_checked(self, info: dict | None, err: str | None):
        self.update_check_btn.state(["!disabled"])
        self.update_info = info
        self.update_btn.pack_forget()
        self.update_notes_btn.pack_forget()
        if err:
            self.update_status.set(tr('Suche fehlgeschlagen: {0}', err))
            return
        remote, local = info["version"], self.version
        if aktualisieren.newer(remote, local):
            self.update_status.set(tr('Neue Version v{0} ist da (installiert: v{1}).', remote, local))
            self.update_btn.pack(side=tk.LEFT, padx=(6, 0))
            self.update_notes_btn.pack(side=tk.LEFT, padx=(6, 0))
        elif aktualisieren.newer(local, remote):
            self.update_status.set(tr('Installiert ist v{0} – neuer als die neueste Veröffentlichung auf GitHub (v{1}).',
                                      local, remote))
        else:
            self.update_status.set(tr('Monhip ist auf dem neuesten Stand (v{0}).', local))

    def _startup_update_check(self):
        """Beim Start (nicht mit Windows-Installer – dort fragt der Starter): einmal je Update fragen."""
        ask, changed = aktualisieren.startup_state(self.cfg, self.version)
        if changed:
            self.save_config()
        if ask and self.update_kind != "setup":
            self.background(aktualisieren.latest, self._startup_update_found)

    def _startup_update_found(self, info: dict | None, err: str | None):
        if err or not info or not aktualisieren.newer(info["version"], self.version) or not self.cfg.get("update_prompt"):
            return  # offline, nichts Neues oder inzwischen abgelehnt: still
        self._update_checked(info, None)  # Einstellungen → Erweitert zeigt es dann auch
        notes = aktualisieren.notes_text(info.get("notes", ""))
        yes, _ = dialogs.ask_with_option(
            tr('Update verfügbar'),
            tr('Monhip v{0} ist da (installiert: v{1}).', info["version"], self.version) + (f"\n\n{notes}" if notes else ""),
            "", yes=tr('Jetzt aktualisieren'), no=tr('Nein danke'), parent=self.root)
        if yes:
            self.run_update(confirm=False)
            return
        self.cfg["update_prompt"] = False
        self.save_config()
        self.update_status.set(tr('Neue Version v{0} ist da (installiert: v{1}).', info["version"], self.version)
                               + tr('  ·  Beim Start fragt Monhip erst nach dem nächsten Update wieder.'))

    def run_update(self, confirm: bool = True):
        info, kind = self.update_info, self.update_kind
        if not info or self.update_cancel:
            return
        if confirm and not dialogs.askyesno(tr('Jetzt aktualisieren'), tr(
                'Monhip v{0} wird geladen und eingespielt. Danach startet Monhip neu – laufende Antworten, Downloads und '
                'Räume werden dabei beendet.\n\nJetzt aktualisieren?', info["version"]), parent=self.settings_win):
            return
        self.update_btn.state(["disabled"])
        cancel = self.update_cancel = self._downloads["update"] = threading.Event()

        def progress(done, total):
            pct = f" {done * 100 // total} %" if total else ""
            self.ui(self.update_status.set, tr('Lade Monhip v{0} …{1}', info["version"], pct))

        def work():
            if kind == "git":
                return "git", aktualisieren.git_pull()
            name, asset = aktualisieren.asset_for(info, kind)
            folder = plattform.downloads_dir() if kind == "deb" else images.TEMP_DIR
            path = aktualisieren.fetch(asset, folder / name, progress, cancel)
            if kind == "files":
                return "files", aktualisieren.apply_files(path)
            if kind == "deb" and aktualisieren.deb_command(path):
                self.ui(self.update_status.set, tr('Installiere das Paket – bitte im Fenster des Systems das Passwort '
                                                   'eingeben …'))
                return "deb", aktualisieren.install_deb(path)
            return kind, path

        self.background(work, self._update_done)

    def _update_done(self, result, err: str | None):
        self.update_cancel = None
        self._downloads.pop("update", None)
        self.update_btn.state(["!disabled"])
        if err:
            self.update_status.set(tr('Update fehlgeschlagen: {0}', err))
            return
        kind, detail = result
        version = self.update_info["version"]
        self.cfg["update_prompt"] = True  # aktualisiert: beim nächsten Update wird beim Start wieder gefragt
        self.save_config()
        if kind == "setup":  # der neue Installer übernimmt – Monhip muss dafür zu sein
            self.update_status.set(tr('Der Installer für v{0} startet …', version))
            plattform.start_detached([str(detail)], str(Path(detail).parent))
            self.root.after(800, self.on_close)
            return
        if kind == "deb" and isinstance(detail, Path):  # ohne pkexec: Befehl zeigen
            command = f"sudo apt install {detail}"
            self.root.clipboard_clear()
            self.root.clipboard_append(command)
            self.update_status.set(tr('Paket geladen: {0}', detail))
            dialogs.showinfo(tr('Jetzt aktualisieren'), tr(
                'Das Paket liegt bereit. Installieren braucht Administratorrechte – bitte im Terminal ausführen (der Befehl '
                'ist schon in der Zwischenablage):\n\n{0}\n\nDanach Monhip neu starten.', command), parent=self.settings_win)
            return
        self.update_status.set(tr('Monhip v{0} ist eingespielt.', version))
        if dialogs.askyesno(tr('Jetzt aktualisieren'), tr('Monhip v{0} ist eingespielt. Jetzt neu starten?', version)
                            + ("\n\n" + tr(detail) if kind == "files" and detail else ""), parent=self.settings_win):
            self.restart()

    def _change_ui_language(self, _event=None):
        """Neue Oberflächensprache speichern und Monhip neu starten; läuft gerade etwas, wird vorher gefragt."""
        language = UI_LANGUAGES.get(self.ui_language_var.get())
        if not language or language == self.cfg["ui_language"]:
            return
        self.cfg["ui_language"] = language
        self.save_config()
        title = tr_in(language, 'Oberflächensprache')
        running = (self.busy or self.room.ai_busy or self.expert_job or self._downloads or self.room.client
                   or self.room.server or self.images.busy)
        if running:
            if not dialogs.askyesno(title, tr_in(
                    language, 'Monhip startet neu, um die Oberflächensprache zu wechseln. Laufende Antworten, Downloads '
                              'und Auswertungen werden dabei abgebrochen, ein Teamwork-Raum wird verlassen.\n\nJetzt neu '
                              'starten?'), parent=self.settings_win):
                dialogs.showinfo(title, tr_in(language, 'Die neue Oberflächensprache wird beim nächsten Start von '
                                                        'Monhip verwendet.'), parent=self.settings_win)
                return
        else:
            dialogs.showinfo(title, tr_in(language, 'Monhip startet jetzt neu, um die Oberflächensprache zu wechseln.'),
                             parent=self.settings_win)
        self.restart()

    def restart(self):
        """Monhip beenden (wie über das Fenster-X) und über Monhip.pyw ohne Konsolenfenster neu starten."""
        self.on_close()
        exe = Path(sys.executable)
        exe = exe.with_name("pythonw.exe") if exe.with_name("pythonw.exe").exists() else exe
        plattform.start_detached([str(exe), str(plattform.CODE_DIR / "Monhip.pyw")], plattform.CODE_DIR)

    def open_settings(self, tab: str | None = None):
        win = self.settings_win
        if tab:
            self.settings_nb.select(self.settings_tabs[tab])
        if win.winfo_viewable():
            win.lift()
            win.focus_set()
            return
        geometry = None
        if not self._settings_placed:
            self.root.update_idletasks()
            # so hoch, wie der längste Reiter braucht, höchstens 90 % des Bildschirms
            screen = win.winfo_screenheight()
            w = min(self._settings_width(), win.winfo_screenwidth())
            h = max(round(600 * self.ui_scale), min(win.winfo_reqheight(), int(screen * 0.9)))
            x = self.root.winfo_rootx() + max(0, (self.root.winfo_width() - w) // 2)
            y = min(self.root.winfo_rooty() + max(0, (self.root.winfo_height() - h) // 3), max(0, screen - h - 48))
            geometry = f"{w}x{h}+{x}+{y}"
            self._settings_placed = True
        self.theme.present(win, geometry)
        win.focus_set()

    def _settings_width(self) -> int:
        """Breite des Einstellungsfensters: Reiterzeile ungekürzt plus Rand; braucht eine Seite mehr, bekommen alle
        Reiter gleich viel mehr Innenabstand. „Windows-Standard“: Reiter stehen links, nur der Inhalt bekommt Platz.
        Gemessen an
        unsichtbaren Notizbüchern, je Design neu."""
        if not self._tabrow or self._tabrow[0] != self.theme.key:
            s = self.theme.style
            full, empty = ttk.Notebook(self.settings_win), ttk.Notebook(self.settings_win)
            for tab in self.settings_nb.tabs():
                full.add(ttk.Frame(full), text=self.settings_nb.tab(tab, "text"))
            full.update_idletasks()
            margins = self._pixels(s.lookup("TNotebook", "tabmargins"))
            # links oben rechts unten – fehlt „rechts“, gilt „links“ (wie bei jedem ttk-Rand)
            sides = margins[0] + (margins[2] if len(margins) > 2 else margins[0]) if margins else 0
            row = full.winfo_reqwidth() - empty.winfo_reqwidth() + sides
            content = max(t.winfo_reqwidth() for t in self.settings_tabs.values()) + empty.winfo_reqwidth()
            full.destroy()
            empty.destroy()
            if self._pixels(s.lookup("TNotebook.Tab", "padding")):  # Reiter mit eigenem Innenabstand (nicht nativ)
                n = len(self.settings_nb.tabs())
                extra = max(0, -(-(content - row) // (2 * n)))  # je Reiter links und rechts so viel mehr

                def wider(pad):  # 1 bis 4 Werte wie bei jedem ttk-Rand → links oben rechts unten
                    v = self._pixels(pad)
                    left, top = v[0], v[1] if len(v) > 1 else v[0]
                    right, bottom = v[2] if len(v) > 2 else left, v[3] if len(v) > 3 else top
                    return (left + extra, top, right + extra, bottom)

                s.configure("Settings.TNotebook.Tab", padding=wider(s.lookup("TNotebook.Tab", "padding")))
                s.map("Settings.TNotebook.Tab", padding=[(*m[:-1], wider(m[-1]))
                                                         for m in s.map("TNotebook.Tab", "padding")])
                row += 2 * n * extra
            self._tabrow = (self.theme.key, max(row, content))
        return self._tabrow[1] + 2 * SETTINGS_PAD

    def _pixels(self, value) -> list[int]:
        """ttk-Maß (Tupel oder Tcl-Liste, auch „2p“) → Pixel; leer → []."""
        return [round(self.root.winfo_fpixels(str(v))) for v in self.root.tk.splitlist(value)] if value else []

    def _fit_settings(self):
        """Nach einem Designwechsel: Fensterbreite an die neue Reiterzeile anpassen (Höhe und Lage bleiben)."""
        win = self.settings_win
        height = win.geometry().split("x", 1)[1].split("+", 1)[0]
        win.geometry(f"{min(self._settings_width(), win.winfo_screenwidth())}x{height}")

    def close_settings(self):
        self.save_config()
        self.settings_win.withdraw()

    def _motion_changed(self):
        self.theme.reduce_motion = self.motion_var.get() or plattform.system_reduces_motion()
        for view in (self.view, self.room_view):
            view.reduce_motion = self.theme.reduce_motion
            if view.reduce_motion:
                view._stop_scroll()
            view.refresh_motion()

    def set_theme(self, key: str, save: bool = True):
        theme = self.theme.apply(key)
        self.theme_var.set(theme["label"])
        self._motion_changed()
        self.layout.apply(self.theme.key == "ai")
        self.view.apply_theme(theme["chat"])
        self.room_view.apply_theme(theme["chat"])
        p = self.theme.pal
        if p:
            self.mode_switch.set_colors(bg=p["sidebar"], track=p["side_hover"] if p["dark"] else p["side_sel"],
                                        pill=p["side_sel"] if p["dark"] else p["surface"], border=p["accent"],
                                        fg=p["fg"], muted=p["muted"])
        else:  # Windows-Standard: neutrale Grautöne auf der Fensterfarbe
            r, g, b = (v // 257 for v in self.root.winfo_rgb(self.root.cget("background")))
            self.mode_switch.set_colors(bg=f"#{r:02x}{g:02x}{b:02x}", track="#e1e1e1", pill="#ffffff",
                                        border="#0b63c5", fg="#1b1b1b", muted="#5f5f5f")
        if hasattr(self, "room"):
            self.room.refresh_panel()  # Teilnehmerliste nutzt Farben aus dem Design
        if hasattr(self, "sources"):
            self.sources.refresh_theme()
        if hasattr(self, "images"):
            self.images.refresh_theme()
        if getattr(self, "_settings_placed", False):  # andere Reiterbreite
            self._fit_settings()
        muted = theme.get("muted", "#777777")
        for tree in self._chat_trees():
            tree.tag_configure("group", foreground=muted)
        self._meter_cache.clear()
        self._draw_meter()
        self._fix_meter_height()  # die Zeile unter der Eingabe kann je Design anders hoch sein
        for tree in self._chat_trees():
            tree.tag_configure("hover", background=theme.get("side_hover", "#e8e8e8"))
        self.cfg["theme"] = self.theme.key
        if save:
            self.save_config()

    # ---------------------------------------------------------------- Konfiguration speichern

    def save_config(self):
        server = self._selected_server()
        try:
            ctx = int(self.ctx_var.get())
        except ValueError:
            ctx = self.cfg["ctx"]  # Tippfehler: bisherige Zahl behalten
        self.cfg.update({
            "ui_language": UI_LANGUAGES.get(self.ui_language_var.get(), self.cfg["ui_language"]),
            "server_exe": server["exe"] if server else "",
            "ctx": ctx,
            "ngl": self.ngl_var.get().strip() or "auto",
            "extra_args": self.extra_var.get(),
            "vision": self.vision_var.get(),
            "image_tokens": self.imgtok_var.get().strip(),
            "temperature": self.temp_var.get(),
            "max_tokens": self.maxtok_var.get(),
            "presence_penalty": self.presence_var.get(),
            "system_prompt": self.sys_text.get("1.0", tk.END).strip(),
            "think_titles": self.think_title_var.get(),
            "notify_done": self.notify_var.get(),
            "auto_compress": self.compress_var.get(),
            "kv_save": self.kv_var.get(),
            "agent_enabled": self.agent_var.get(),
            "agent_commands": self.cmd_var.get(),
            "git_enabled": self.git_var.get(),
            "tool_groups": {g: v.get() for g, v in self.group_vars.items()},
            "agent_workspace": self.ws_var.get(),
            "agent_folders": list(self.extra_folders),
            "agent_confirm": self.confirm_var.get(),
            "web_enabled": self.web_var.get(),
            "web_via_browser": self.web_browser_var.get(),
            "web_route": self._route(),
            "memory_enabled": self.memory_var.get(),
            "reminders_enabled": self.reminder_var.get(),
            "screenshots_enabled": self.screen_var.get(),
            "control_enabled": self.control_var.get(),
            "speech_model": self._speech_settings()[0],
            "speech_language": self._speech_settings()[1],
            "tts_voice": self._tts_voice(),
            "tts_speed": self._tts_speed_key(),
            "tts_auto": self.tts_auto_var.get(),
            "audiobook_voice": self._audiobook_voice(),
            "theme": self.theme.key,
            "reduce_motion": self.motion_var.get(),
            **(self.images.settings() if hasattr(self, "images") else {}),
        })
        try:
            konfig.CONFIG_FILE.write_text(json.dumps(self.cfg, indent=2, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass

    # ---------------------------------------------------------------- Freigegebene Ordner

    def _update_group_boxes(self):
        """Werkzeuggruppen ohne ihre Voraussetzung (Dateien, Befehle, Internet) gesperrt zeigen."""
        files, cmd, web_access = self.agent_var.get(), self.cmd_var.get(), self.web_var.get()
        needs = {"checkpoints": files, "office": files, "organize": files, "media": files, "processes": cmd, "dev": cmd,
                 "plan": files or cmd, "download": files and web_access}
        for g, box in self._group_boxes.items():
            box.state(["!disabled"] if needs.get(g, True) else ["disabled"])

    def _fill_folders(self):
        lst = self.folder_list
        lst.delete(0, tk.END)
        lst.insert(tk.END, f"★  {self.ws_var.get()}")
        for f in self.extra_folders:
            lst.insert(tk.END, f"     {f}")

    def _add_folder(self):
        d = filedialog.askdirectory(title=tr('Ordner für das Modell freigeben'), parent=self.settings_win)
        if not d:
            return
        d = str(Path(d))
        if not any(same_path(d, f) for f in [self.ws_var.get(), *self.extra_folders]):
            self.extra_folders.append(d)
        self._fill_folders()
        self.save_config()

    def _selected_folder(self) -> int | None:
        sel = self.folder_list.curselection()
        if not sel:
            dialogs.showinfo(tr('Freigegebene Ordner'), tr('Bitte zuerst einen Ordner in der Liste auswählen.'),
                             parent=self.settings_win)
            return None
        return sel[0]

    def _main_folder(self):
        i = self._selected_folder()
        if not i:  # None oder schon der Arbeitsordner
            return
        new = self.extra_folders.pop(i - 1)
        self.extra_folders.insert(0, self.ws_var.get())
        self.ws_var.set(new)
        self._fill_folders()
        self.save_config()

    def _remove_folder(self):
        i = self._selected_folder()
        if i is None:
            return
        if i == 0:
            if not self.extra_folders:
                dialogs.showinfo(tr(
                    'Freigegebene Ordner'), tr(
                    'Mindestens ein Arbeitsordner wird gebraucht. Erst einen weiteren Ordner hinzufügen.'), parent=self.settings_win)
                return
            self.ws_var.set(self.extra_folders.pop(0))
        else:
            self.extra_folders.pop(i - 1)
        self._fill_folders()
        self.save_config()

    # ---------------------------------------------------------------- Gedächtnis & Erinnerungen

    def _listbox(self, parent, **kw) -> tuple[ttk.Frame, tk.Listbox]:
        frame, lst = scrolled(parent, tk.Listbox, **{"activestyle": "none", "exportselection": False,
                                                     "font": (FAMILY, 9), **kw})
        self.theme.register_list(lst)
        return frame, lst

    def _fill_memory(self):
        """Listen im Reiter „Gedächtnis“ neu füllen (nach Werkzeugaufrufen, fälligen Erinnerungen, Löschen)."""
        self._memory_items = memory.load()
        self._reminder_items = reminders.load()
        for lst, items, text, empty in (
                (self.memory_list, self._memory_items, lambda n: n["text"], tr('(noch nichts gemerkt)')),
                (self.reminder_list, self._reminder_items, reminders.describe, tr('(keine offenen Erinnerungen)'))):
            lst.delete(0, tk.END)
            for item in items:
                lst.insert(tk.END, f"[{item['id']}]  {text(item)}")
            if not items:
                lst.insert(tk.END, empty)

    @staticmethod
    def _picked(lst: tk.Listbox, items: list[dict]) -> dict | None:
        sel = lst.curselection()
        return items[sel[0]] if sel and sel[0] < len(items) else None

    def _forget_selected(self):
        note = self._picked(self.memory_list, self._memory_items)
        if note:
            memory.remove(note["id"])
            self._fill_memory()

    def _forget_all(self):
        if self._memory_items and dialogs.askyesno(tr('Gedächtnis'), tr('Alles Gemerkte löschen?'), parent=self.settings_win):
            memory.clear()
            self._fill_memory()

    def _cancel_selected_reminder(self):
        item = self._picked(self.reminder_list, self._reminder_items)
        if item:
            reminders.remove(item["id"])
            self._fill_memory()

    # ---------------------------------------------------------------- Suchen über: direkt oder über Tor (tor.py)

    def _route(self) -> str:
        """Einstellung „Suchen über“: "direct" oder "tor"."""
        label = self.route_var.get() if hasattr(self, "route_var") else ""
        return next((k for k, v in route_labels().items() if v == label), self.cfg.get("web_route", "direct"))

    def _on_route(self):
        """„Suchen über“ geändert: gilt sofort für alle Internetzugriffe der KI (web.use_tor)."""
        self._route_note_label.pack_forget()
        self._set_route(self._route())
        self._show_route(ask=True)

    def _set_route(self, key: str):
        self.route_var.set(route_labels()[key])
        self.cfg["web_route"] = key
        web.use_tor(key == "tor")
        if key != "tor":  # Monhips eigenes Tor wird nicht mehr gebraucht
            if self._tor_job:
                self._tor_job.set()
            threading.Thread(target=self.tor_proc.stop, daemon=True).start()
        self.save_config()

    def _show_route(self, ask: bool):
        """Mit Tor: die Browser-Seitenleiste nicht anbieten (sie ginge direkt ins Netz) und Tor bereitmachen."""
        tor_on = self._route() == "tor"
        self.web_browser_check.state(["disabled"] if tor_on else ["!disabled"])
        if not tor_on:
            self.tor_row.pack_forget()
            return
        if not self.tor_row.winfo_manager():
            self.tor_row.pack(anchor="w", padx=(24, 0), pady=(4, 0), after=self._route_frame)
        self._ensure_tor(ask)

    def _ensure_tor(self, ask: bool):
        """Tor-Modus: läuft schon ein Tor? Sonst Monhips eigenes starten – fehlt es, fragen (ask) und laden. Abgelehnt:
        zurück auf „direkt“."""
        if self._tor_job and not self._tor_job.is_set():
            return  # läuft schon (Einrichten bzw. Starten)
        self.tor_status.set(tr('Suche Tor …'))
        self.tor_btn.configure(state=tk.DISABLED)

        def found(port, _err):
            self.tor_btn.configure(state=tk.NORMAL)
            if self._route() != "tor":
                return
            if port:
                self._show_tor(port)
            elif tor.find_exe():
                self._start_tor()
            elif ask:
                self._offer_tor()
            else:
                self._show_tor(None)

        self.background(web.find_tor, found)

    def _start_tor(self):
        """Monhips eigenes Tor im Hintergrund starten (Verbinden dauert ein paar Sekunden)."""
        job = self._tor_job = threading.Event()
        self.tor_status.set(tr('Starte Tor und verbinde mit dem Tor-Netz …'))

        def started(port, err):
            if job.is_set() or self._route() != "tor":
                return
            job.set()
            if err:
                self.tor_status.set(tr('Tor ließ sich nicht starten: {0} – bis dahin geht die KI nicht ins Internet. '
                                       '„Erneut prüfen“ versucht es noch einmal.', err))
            else:
                self._show_tor(port)

        self.background(lambda: self.tor_proc.start(job), started)

    def _offer_tor(self):
        """Kein Tor da: das offizielle Tor suchen, fragen, ob Monhip es einrichten soll, laden – dann starten."""
        job = self._tor_job = threading.Event()
        self.tor_status.set(tr('Suche das offizielle Tor auf torproject.org …'))

        def progress(done, total):
            if not job.is_set():
                self.tor_status.set(tr('Lade Tor … {0:.0f} % ({1:.0f} von {2:.0f} MB)', done * 100 / max(1, total),
                                       done / 1024 ** 2, total / 1024 ** 2))

        def installed(_exe, err):
            if job.is_set() or self._route() != "tor":
                return
            job.set()
            if err:
                self._route_back(tr('Tor ließ sich nicht einrichten: {0}', err))
            else:
                self._start_tor()

        def planned(plan, err):
            if job.is_set() or self._route() != "tor":
                return
            if err:
                job.set()
                self._route_back(tr('Tor ließ sich nicht finden: {0}', err))
                return
            if not dialogs.askyesno(tr('Tor einrichten'), tr(
                    'Für „Suchen über Tor“ braucht Monhip das Programm Tor – gerade läuft keines (auch kein Tor '
                    'Browser).\n\nSoll Monhip das offizielle Tor jetzt herunterladen und im Hintergrund starten? Es '
                    'läuft nur, solange Monhip läuft.\n\nTor {0} von torproject.org: {1:.0f} MB\n{2}',
                    plan["tag"], plan["size"] / 1024 ** 2, tor.LICENSE), parent=self.settings_win):
                job.set()
                self._route_back(tr('Ohne Tor bleibt es bei „DuckDuckGo (direkt)“.'))
                return
            self.tor_status.set(tr('Lade Tor … 0 %'))
            self.background(lambda: tor.install(plan, lambda d, n: self.ui(progress, d, n), job), installed)

        self.background(tor.plan, planned)

    def _route_back(self, why: str):
        """Tor-Modus ging nicht (abgelehnt, Fehler): zurück auf direkt – mit Begründung unter der Auswahl."""
        self._set_route("direct")
        self._show_route(ask=False)
        self._route_note.set(why)
        self._route_note_label.pack(anchor="w", padx=(24, 0), pady=(4, 0), after=self._route_frame)

    def _show_tor(self, port: int | None):
        if port and port == self.tor_proc.port:
            text = tr('Tor läuft (von Monhip gestartet) – Suche, Seiten und Downloads der KI gehen über Tor.')
        elif port == web.TOR_PORTS[0]:
            text = tr('Tor Browser läuft – Suche, Seiten und Downloads der KI gehen über Tor. Lass ihn geöffnet, '
                      'solange die KI im Internet sucht.')
        elif port:
            text = tr('Tor läuft (Port {0}) – Suche, Seiten und Downloads der KI gehen über Tor.', port)
        else:
            text = tr('Tor nicht gefunden – „Erneut prüfen“ richtet es ein. Bis dahin geht die KI nicht ins Internet '
                      '(nie ohne Tor).')
        self.tor_status.set(text + " " + tr('Die Browser-Seitenleiste nutzt die KI dabei nicht. Hinweis: '
                                            'DuckDuckGo lässt automatische Suchen über Tor oft nicht zu – '
                                            'Seiten lesen und Downloads gehen trotzdem.'))

    def _toggle_autostart(self):
        """Einstellungen → Darstellung: Monhip beim Anmelden starten (nur für diesen Benutzer)."""
        try:
            plattform.set_autostart(self.autostart_var.get())
        except OSError as e:
            dialogs.showerror("Monhip", tr('Der Autostart ließ sich nicht ändern: {0}', e))
        self.autostart_var.set(plattform.autostart_enabled())
