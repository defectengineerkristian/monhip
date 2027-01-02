"""Sprachmodelle (Teil von monhip.App): Auswahl, Modellordner, llama.cpp und Modelle herunterladen, Laden und Entladen
(auch von einer Rechenstation), Rechenstand langer Chats."""

import contextlib
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, ttk

import dialogs
import downloads
import konfig
import llamacpp
import plattform
import rechenstand
import rechenstation_netz as station_net
import sdcpp
import sprachausgabe
import spracherkennung as speech
from backend import (CATALOG, catalog_files, find_mmproj, find_models, link_files, model_name, model_size, suggested)
from i18n import error_text, number, tr
from konfig import DEFAULTS, same_path
from speicher import size_text
from werkzeugtexte import installed_toolchains


def custom_server_label() -> str:
    """Letzter Eintrag der Backend-Auswahl; beginnt mit tr('Eigene')."""
    return tr('Eigene llama-server.exe…') if plattform.WINDOWS else tr('Eigener llama-server…')


class ModelleMixin:
    """Teil von monhip.App – self ist die App."""

    def open_model_dir(self):
        konfig.MODEL_DIR.mkdir(exist_ok=True)
        try:
            plattform.open_path(konfig.MODEL_DIR)
        except OSError as e:
            dialogs.showerror("Monhip", error_text(e))

    def refresh_models(self):
        konfig.MODEL_DIR.mkdir(exist_ok=True)
        # Bild-, Stimm- und Diktiermodelle sind nichts für den Chat
        skip = (sdcpp.MODEL_DIR, sprachausgabe.VOICE_DIR, speech.MODEL_DIR)
        self.models = [p for p in find_models([str(konfig.MODEL_DIR)] + self.cfg["folders"])
                       if not any(p.is_relative_to(d) for d in skip)]
        for f in self.cfg["extra_models"]:
            p = Path(f)
            if p.is_file() and p not in self.models:
                self.models.append(p)
        self.remote_models = self.station.models() if hasattr(self, "station") else []
        choices = self.models + self.remote_models
        self.settings_model_combo.configure(
            values=[f"{model_name(p)}   ({size_text(self._model_bytes(p))})" for p in choices])
        if choices:
            info = tr('{0} Modelle gefunden', len(self.models))
            if self.remote_models:
                info += tr('  ·  {0} von gekoppelten PCs', len(self.remote_models))
            self.models_info.set(info)
            self.model_combo.configure(values=[model_name(p) for p in choices])
        else:
            self.models_info.set(tr('Keine .gguf-Modelle gefunden – in den Modellordner legen und „Aktualisieren“ '
                                    'klicken, oder über „Herunterladen…“ laden.'))
            self.settings_model_var.set("")
            self.model_combo.configure(values=[])
            self.model_var.set(tr('Keine Modelle – siehe Einstellungen'))

        idx = self._model_index(self.sel_model or self.cfg["last_model"] or None)
        if idx is None and choices:
            idx = 0
        self.sel_model = None
        if idx is not None:
            self._select_model(idx)
        self._fill_sources()

    @staticmethod
    def _model_bytes(model) -> int:
        return model.size if isinstance(model, station_net.RemoteModel) else model_size(model)

    def _model_index(self, wanted) -> int | None:
        """Platz in der Modellauswahl (wanted: Pfad, Modell einer Rechenstation oder Eintrag aus config.json)."""
        if not wanted:
            return None
        key = str(wanted)
        if key.startswith(station_net.REMOTE_PREFIX):
            return next((i for i, m in enumerate(self.models + self.remote_models) if str(m) == key), None)
        wanted = Path(key)
        idx = next((i for i, p in enumerate(self.models) if same_path(p, wanted)), None)
        if idx is None:  # inzwischen verschoben: gleicher Dateiname
            idx = next((i for i, p in enumerate(self.models) if p.name.lower() == wanted.name.lower()), None)
        return idx

    def _select_model(self, idx: int):
        choices = self.models + self.remote_models
        if idx is None or not (0 <= idx < len(choices)):
            return
        self.sel_model = choices[idx]
        self.model_combo.current(idx)
        self.settings_model_combo.current(idx)

    def add_folder(self, parent=None) -> bool:
        d = filedialog.askdirectory(title=tr('Ordner mit GGUF-Modellen wählen'), parent=parent or self.root)
        if not d:
            return False
        if not any(same_path(d, f) for f in [str(konfig.MODEL_DIR)] + self.cfg["folders"]):
            self.cfg["folders"].append(str(Path(d)))
            self.save_config()
        self.refresh_models()
        return True

    def add_file(self, parent=None):
        f = filedialog.askopenfilename(title=tr('GGUF-Modell öffnen'), filetypes=[(tr("GGUF-Modelle"), "*.gguf")],
                                       parent=parent or self.root)
        if f:
            f = str(Path(f))
            if not any(same_path(f, x) for x in self.cfg["extra_models"]):
                self.cfg["extra_models"].append(f)
            self.cfg["last_model"] = f
            self.sel_model = Path(f)
            self.save_config()
            self.refresh_models()

    # ---------------------------------------------------------------- Modellordner-Dialog

    def open_sources(self):
        """Dialog „Weitere Modellordner“."""
        if self.sources_win and self.sources_win.winfo_exists():
            self.sources_win.lift()
            return
        win = dialogs.window(tr('Weitere Modellordner'), self.settings_win, resizable=True)
        win.minsize(520, 300)
        self.sources_win = win
        body = ttk.Frame(win, padding=12)
        body.pack(fill=tk.BOTH, expand=True)
        ttk.Label(body, text=tr(
            'In diesen Ordnern (inkl. aller Unterordner) wird nach .gguf-Modellen gesucht. Der eigene Ordner '
            '„modelle“ ist immer dabei:')).pack(anchor="w")
        lf, lst = self._listbox(body)
        lf.pack(fill=tk.BOTH, expand=True, pady=(6, 0))
        self.sources_list = lst
        lst.bind("<Double-Button-1>", lambda e: self._change_source())
        lst.bind("<Delete>", lambda e: self._remove_source())

        bf = ttk.Frame(body)
        bf.pack(fill=tk.X, pady=(8, 0))
        ttk.Button(bf, text=tr('Ordner hinzufügen…'), style="Accent.TButton",
                   command=lambda: self.add_folder(win)).pack(side=tk.LEFT)
        ttk.Button(bf, text=tr('Datei hinzufügen…'), command=lambda: self.add_file(win)).pack(side=tk.LEFT, padx=(4, 0))
        ttk.Button(bf, text=tr('Ändern…'), command=self._change_source).pack(side=tk.LEFT, padx=(4, 0))
        ttk.Button(bf, text=tr('Entfernen'), command=self._remove_source).pack(side=tk.LEFT, padx=(4, 0))
        ttk.Button(bf, text=tr('Schließen'), command=win.destroy).pack(side=tk.RIGHT)
        ttk.Label(body, style="Muted.TLabel",
                  text=tr('„Entfernen“ nimmt den Eintrag nur aus der Liste, die Modelldateien bleiben erhalten.')
                  ).pack(anchor="w", pady=(6, 0))
        self._fill_sources()
        dialogs.present(win, self.settings_win, size=(round(760 * self.ui_scale), round(400 * self.ui_scale)))

    def _sources(self) -> list[tuple[str, str]]:
        return ([("own", str(konfig.MODEL_DIR))] + [("folders", f) for f in self.cfg["folders"]] +
                [("extra_models", f) for f in self.cfg["extra_models"]])

    def _fill_sources(self):
        if not (self.sources_win and self.sources_win.winfo_exists()):
            return
        lst = self.sources_list
        sel = lst.curselection()
        lst.delete(0, tk.END)
        for kind, path in self._sources():
            p = Path(path)
            if kind in ("own", "folders"):
                if not p.is_dir():
                    info = tr('Ordner nicht gefunden')
                else:
                    n = sum(1 for m in self.models if m.is_relative_to(p))
                    info = tr('{0} Modell', n) if n == 1 else tr('{0} Modelle', n)
                lst.insert(tk.END, f"{tr('Eigener Ordner') if kind == 'own' else tr('Ordner')}  ·  {info}  ·  {path}")
            else:
                lst.insert(tk.END, tr('Datei  ·  ') + ("" if p.is_file() else tr('nicht gefunden  ·  ')) + path)
        if sel and sel[0] < lst.size():
            lst.selection_set(sel[0])

    def _selected_source(self):
        sel = self.sources_list.curselection()
        items = self._sources()
        if not sel or sel[0] >= len(items):
            dialogs.showinfo(tr('Modellordner'), tr('Bitte zuerst einen Eintrag in der Liste auswählen.'),
                             parent=self.sources_win)
            return None
        if items[sel[0]][0] == "own":
            dialogs.showinfo(tr(
                'Modellordner'), tr(
                'Der eigene Ordner „modelle“ gehört zum Programm und wird immer durchsucht – Modelle einfach dort '
                'hineinlegen.'), parent=self.sources_win)
            return None
        return items[sel[0]]

    def _change_source(self):
        item = self._selected_source()
        if not item:
            return
        kind, old = item
        if kind == "folders":
            new = filedialog.askdirectory(title=tr('Neuen Modellordner wählen'), parent=self.sources_win,
                                          initialdir=old if Path(old).is_dir() else None)
        else:
            new = filedialog.askopenfilename(title=tr('GGUF-Modell wählen'), parent=self.sources_win,
                                             filetypes=[(tr("GGUF-Modelle"), "*.gguf")])
        if not new:
            return
        lst = self.cfg[kind]
        i = lst.index(old)
        if any(same_path(new, x) for x in lst):
            lst.pop(i)  # schon vorhanden
        else:
            lst[i] = str(Path(new))
        self.save_config()
        self.refresh_models()

    def _remove_source(self):
        item = self._selected_source()
        if not item:
            return
        kind, path = item
        self.cfg[kind].remove(path)
        self.save_config()
        self.refresh_models()

    # ---------------------------------------------------------------- Backend (llama.cpp) und Downloads

    def _on_server_selected(self, _e=None):
        if self.server_var.get().startswith(tr('Eigene')):
            if plattform.WINDOWS:
                f = filedialog.askopenfilename(title=tr('llama-server.exe wählen'),
                                               filetypes=[("llama-server", "*.exe")], parent=self.settings_win)
            else:
                f = filedialog.askopenfilename(title=tr('llama-server wählen'), parent=self.settings_win,
                                               filetypes=[("llama-server", "llama-server*"), (tr('Alle Dateien'), "*")])
            self.server_var.set(f or (self.servers[0]["label"] if self.servers else ""))

    def _selected_server(self) -> dict | None:
        v = self.server_var.get()
        for s in self.servers:
            if s["label"] == v:
                return s
        if v and Path(v).is_file():
            return {"label": v, "exe": v}
        return None

    def _refresh_servers(self, select_exe: str | None = None):
        """server/ neu einlesen und die Backend-Auswahl aktualisieren."""
        self.servers = llamacpp.find_llama_servers()
        labels = [s["label"] for s in self.servers]
        self.server_combo.configure(values=labels + [custom_server_label()])
        match = [s["label"] for s in self.servers if select_exe and same_path(s["exe"], select_exe)]
        if match:
            self.server_var.set(match[0])
        elif self.server_var.get() not in labels and not Path(self.server_var.get()).is_file():
            self.server_var.set(labels[0] if labels else "")

    def _download_flow(self, btn, status, name, find, lines, install, finished, current, note="", confirm=True):
        """Version suchen → nachfragen → herunterladen; währenddessen bricht derselbe Knopf ab. lines(plan) = was fehlt
        (leer: alles aktuell), finished(plan, Ergebnis) und current(plan) liefern den Text für die Statuszeile."""
        key = str(btn)
        if key in self._downloads:
            self._downloads[key].set()
            return
        if btn.instate(["disabled"]):
            return
        btn.configure(state=tk.DISABLED)
        status.set(tr('Erkenne Grafikkarte und suche die neueste Version …'))
        label = btn.cget("text")

        def planned(plan, err):
            btn.configure(state=tk.NORMAL)
            missing = [] if err else lines(plan)
            if err:
                status.set(tr('Suche fehlgeschlagen: {0}', err))
            elif not missing:
                status.set(tr('Alles aktuell: {0}', current(plan)))
            elif confirm and not dialogs.askyesno(tr('{0} herunterladen', name), downloads.question(plan, missing, note),
                                                  parent=self.settings_win):
                status.set(tr('Download abgebrochen.'))
            else:
                load(plan)

        def load(plan):
            cancel, started = threading.Event(), time.monotonic()
            self._downloads[key] = cancel
            btn.configure(text=tr('Download abbrechen'))
            progress(0, plan["size"])
            self.background(lambda: install(plan, lambda done, total: self.ui(progress, done, total), cancel),
                            lambda result, err: installed(plan, cancel, result, err, started))

        def progress(done, total):
            pct = f"{done * 100 / total:.0f} % " if total else ""
            status.set(tr('Lade {0} … {1}({2} / {3})', name, pct, size_text(done), size_text(total)))

        def installed(plan, cancel, result, err, started):
            self._downloads.pop(key, None)
            btn.configure(text=label)
            if not err:
                status.set(finished(plan, result))
                self.notify_done(tr('Download fertig'), name, started)
            elif cancel.is_set():
                status.set(tr('Download abgebrochen.'))
            else:
                status.set(tr('Download von {0} fehlgeschlagen: {1}', name, err))
                self.notify_done(tr('Download fehlgeschlagen'), name, started)

        self.background(find, planned)

    def download_server(self, confirm=True):
        def label(plan):
            return f"llama.cpp {plan['tag']} ({plan['kind']})"

        def current(plan):
            self._refresh_servers(str(plan["target"] / llamacpp.SERVER_EXE))
            return label(plan)

        def finished(plan, exe):
            self._refresh_servers(str(exe))
            self.save_config()
            return tr('llama.cpp {0} ({1}) installiert – Modelle können jetzt geladen werden.', plan['tag'], plan['kind'])

        self._download_flow(self.srv_btn, self.srv_status, "llama.cpp", llamacpp.plan,
                            lambda plan: downloads.file_lines((label(plan), plan["program"])),
                            llamacpp.install, finished, current, confirm=confirm)

    # ---------------------------------------------------------------- Laden / Entladen

    def _set_load_buttons(self, state):
        for b in (self.load_btn, self.load_btn2):
            b.configure(state=state)

    def load_model(self):
        model = self.sel_model
        if isinstance(model, station_net.RemoteModel):
            self._load_remote(model)
            return
        if not model:
            if not self.models:
                dialogs.showinfo("Monhip", tr(
                    'Es wurden keine Modelle gefunden. Lege deine .gguf-Modelle in den Ordner „modelle“ '
                    '(„Modellordner öffnen“) oder lade eines herunter.'))
                self.open_settings("models")
            else:
                dialogs.showinfo("Monhip", tr('Bitte zuerst ein Modell auswählen.'))
            return
        server = self._selected_server()
        if not server:
            if dialogs.askyesno("Monhip", tr(
                'Zum Laden von Modellen wird llama.cpp gebraucht, das noch nicht installiert ist.\n\nJetzt die '
                'passende Version für deine Grafikkarte von GitHub herunterladen (einmalig, je nach Grafikkarte '
                '20–600 MB)?')):
                self.open_settings("models")
                self.download_server(confirm=False)
            return
        try:
            ctx = int(self.ctx_var.get())
        except ValueError:
            dialogs.showerror("Monhip", tr('Kontext muss eine Zahl sein (Einstellungen → Modelle).'))
            return
        mmproj = find_mmproj(model) if self.vision_var.get() else None
        try:
            image_tokens = int(self.imgtok_var.get()) if self.imgtok_var.get().strip() else None
        except ValueError:
            dialogs.showerror("Monhip", tr('„Max. Tokens pro Bild“ muss eine Zahl sein (Einstellungen → Modelle).'))
            return
        if self.images.busy:
            dialogs.showinfo("Monhip", tr('Gerade entsteht ein Bild oder Video. Bitte warten, bis es fertig ist, oder es im '
                                          'Bereich „Medien“ stoppen – dann das Sprachmodell laden.'))
            return
        self._begin_load(model, server, ctx, mmproj, image_tokens)

    def _warm_up(self):
        """Einmaliges, das sonst bei der ersten Antwort das Fenster kurz anhielte."""
        threading.Thread(target=installed_toolchains, daemon=True).start()
        if plattform.WINDOWS:  # beim ersten Emoji durchsucht Tk alle Schriften
            self.root.after(200, lambda: self.root.tk.call("font", "measure", self.view.t.cget("font"), "😀"))

    def _begin_load(self, model: Path, server: dict, ctx: int, mmproj: Path | None, image_tokens: int | None,
                    waiter=None):
        """Eigenes Modell laden (alles geprüft); waiter(fehlertext | None) meldet einer Rechenstation das Ende."""
        self.cfg["last_model"] = str(model)
        self.save_config()
        self.load_cancel.set()  # ein noch laufendes Laden
        cancel = self.load_cancel = self._loading = threading.Event()
        ngl, extra = self.ngl_var.get().strip(), self.extra_var.get()
        self._warm_up()
        self._set_load_buttons(tk.DISABLED)
        self._set_status(tr('Lade {0} …', model_name(model)))

        pending = self._kv_pending()  # bevor das alte Modell geht

        def work():
            self._kv_save(pending)
            self.images.stop_server()  # erst Grafikspeicher frei machen, dann verteilt ihn llama-server
            self.server.start(server, model, ctx, ngl, extra, cancel, mmproj=mmproj, image_tokens=image_tokens)

        started = time.monotonic()
        self.background(work, lambda _, err: self._loaded(model, cancel, err, started, waiter))

    def _load_remote(self, model: station_net.RemoteModel):
        """Modell einer Rechenstation: dort laden, hier nur das Relay."""
        self.cfg["last_model"] = str(model)
        self.save_config()
        self.load_cancel.set()
        cancel = self.load_cancel = self._loading = threading.Event()
        self._warm_up()
        self._set_load_buttons(tk.DISABLED)
        self._set_status(tr('Lade {0} …', model_name(model)))
        pending = self._kv_pending()

        def work():
            self._kv_save(pending)
            self.station.connect(model, cancel)

        started = time.monotonic()
        self.background(work, lambda _, err: self._loaded(model, cancel, err, started))

    def load_for_station(self, path: Path, finished):
        """Ein gekoppeltes Gerät möchte dieses Modell (Tk-Thread). Hier wird nichts gefragt: Einwände gehen über
        finished(fehlertext | None) ans Gerät."""
        server, ctx, image_tokens = self._selected_server(), None, None
        try:
            ctx = int(self.ctx_var.get())
            image_tokens = int(self.imgtok_var.get()) if self.imgtok_var.get().strip() else None
        except ValueError:
            pass
        if path not in self.models:
            problem = tr('Dieses Modell gibt es hier nicht (mehr).')
        elif not server:
            problem = tr('Auf diesem PC ist llama.cpp noch nicht eingerichtet.')
        elif ctx is None:
            problem = tr('Kontext muss eine Zahl sein (Einstellungen → Modelle).')
        elif self.busy or self.room.ai_busy or (self.expert_job and not self._expert_paused):
            problem = tr('Hier antwortet gerade eine KI – bitte gleich noch einmal versuchen.')
        elif self._loading is not None and not self._loading.is_set():
            problem = tr('Hier wird gerade ein Modell geladen – bitte gleich noch einmal versuchen.')
        elif self.images.busy:
            problem = tr('Hier entsteht gerade ein Bild – bitte warten, bis es fertig ist.')
        else:
            problem = None
        if problem:
            finished(problem)
            return
        self._select_model(self.models.index(path))
        mmproj = find_mmproj(path) if self.vision_var.get() else None
        self._begin_load(path, server, ctx, mmproj, image_tokens, waiter=finished)

    def _loaded(self, model, cancel: threading.Event, err: str | None, started: float | None = None, waiter=None):
        if self._loading is cancel:
            self._loading = None
        if cancel.is_set():  # inzwischen entladen
            if waiter:
                waiter(tr('Das Laden wurde abgebrochen.'))
            return
        self._set_load_buttons(tk.NORMAL)
        if err:
            remote = isinstance(model, station_net.RemoteModel)
            self._set_status(tr('Rechenstation nicht verfügbar') if remote else
                             tr('Laden fehlgeschlagen – Details unter Einstellungen → Erweitert (Server-Log)'))
            self.notify_done(tr('Modell konnte nicht geladen werden'), model_name(model), started)
            if waiter:  # am PC sitzt evtl. niemand
                waiter(err)
            elif self.server.unknown and not remote:
                if dialogs.askyesno("Monhip", err + "\n\n" + tr('Jetzt nach einer neueren Version suchen?')):
                    self.open_settings("models")
                    if str(self.srv_btn) not in self._downloads:  # sonst bräche das den laufenden Download ab
                        self.download_server()
            else:
                dialogs.showerror("Monhip", err)
            return
        self.notify_done(tr('Modell geladen'), model_name(model), started)
        vision = tr('  ·  versteht Bilder') if self.server.vision else ""
        self._set_status(tr('Geladen: {0}', model_name(model)) + vision, ok=True)
        if self.view.is_placeholder:
            self._show_placeholder()
        self.room.model_changed()
        self.images.model_changed()
        self._estimate_context()
        self._start_tokens, self._start_saved = 0, False
        self._kv_enter(loaded=True)
        self.read_ahead()
        if waiter:
            waiter(None)

    def unload_model(self):
        self.load_cancel.set()
        self._loading = None
        self.stop_event.set()
        if self.expert_job:
            self.expert_job.stop_event.set()
        pending = None if self.busy else self._kv_pending()
        self.server.model = None
        threading.Thread(target=lambda: (self._kv_save(pending), self.server.stop()), daemon=True).start()
        self._set_status(tr('Kein Modell geladen'))
        self._set_load_buttons(tk.NORMAL)
        if self.view.is_placeholder:
            self._show_placeholder()
        self.room.model_changed()
        self.images.model_changed()
        self._estimate_context()

    @contextlib.contextmanager
    def model_away(self, status: str, phase=lambda _p: None, keep: str = ""):
        """Das Sprachmodell überlässt einem anderen Modell den Grafikspeicher und kommt danach wieder, auch nach Abbruch
        oder Fehler (blockiert, im Hintergrund). keep: Kennung des Chats, der gerade antwortet – sein Rechenstand wird
        gesichert, damit das Modell ihn nicht neu einlesen muss. → {"error": warum es nicht wieder lud}"""
        llm, last, cancel, state = self.server, self.server.last, self.load_cancel, {"error": None}
        if keep:
            phase("save")
            with self._kv_lock:
                rechenstand.save(llm, keep, self._ctx[0] or 0)
        phase("unload")
        self.ui(self._set_status, status)
        llm.stop()
        try:
            yield state
        finally:
            if not cancel.is_set():  # sonst hat der Nutzer es inzwischen selbst entladen oder Monhip beendet
                phase("reload")
                self.ui(self._set_status, tr('Lade {0} wieder …', model_name(last["model"])))
                try:
                    llm.restart(cancel, last)
                    self.ui_wait(self._model_back, last["model"])
                    self._wait_restored()
                except Exception as e:  # die Antwort meldet es beim nächsten Schritt
                    state["error"] = str(e)
                    if not cancel.is_set():
                        self.ui(self._set_status, tr('Laden fehlgeschlagen – Details unter Einstellungen → '
                                                     'Erweitert (Server-Log)'))

    def _model_back(self, model):
        self._kv_chat = None  # auf dem neuen Server liegt noch kein Chat
        self._loaded(model, threading.Event(), None)

    # ---------------------------------------------------------------- Rechenstand langer Chats

    def _kv_toggled(self):
        self.server.slot_dir = rechenstand.DIR if self.kv_var.get() else None

    def _kv_pending(self) -> tuple[str, int] | None:
        """(Chat, Tokens), dessen Stand auf dem festen Platz liegt und jetzt gespeichert werden soll. Nur im
        Tk-Thread."""
        self._ahead_stop.set()  # sonst wartet das Speichern, bis alles eingelesen ist
        chat_id, self._kv_chat = self._kv_chat, None
        used = self._ctx[0] or 0
        if not (chat_id and self.kv_var.get() and used - self._start_tokens >= rechenstand.MIN_TOKENS):
            return None
        return chat_id, used

    def _kv_save(self, pending: tuple[str, int] | None, stop: threading.Event | None = None):
        """Rechenstand speichern, außer stop ist gesetzt; blockiert."""
        if pending and self.server.is_running():
            with self._kv_lock:
                n = 0 if stop and stop.is_set() else rechenstand.save(self.server, *pending)
            if n:
                self.events.put(("log", tr('Rechenstand gespeichert ({0} Tokens).\n', n)))

    def _start_id(self) -> str:
        """Kennung des Anfangs, den alle Chats gemeinsam haben. Eigene Denkstufen eines Modells stehen mit darin."""
        thinking, level = self.server.thinking, self._think_level()
        return rechenstand.start_id(self.server, level if thinking.own and level != thinking.default else "")

    def _kv_save_start(self, start: str, tokens: int, seconds: float, stop: threading.Event):
        """Den Anfang aller Chats speichern, wenn er lange zum Einlesen brauchte oder der gespeicherte veraltet ist."""
        self._start_tokens = tokens
        if seconds > (1 if self._start_saved else rechenstand.START_SECONDS):
            self._start_saved = True
            self._kv_save((start, tokens), stop)

    def _kv_leave(self):
        """Der Chat wird verlassen: seinen Rechenstand im Hintergrund speichern."""
        pending = None if self.busy else self._kv_pending()
        if pending:
            self._kv_saving = threading.Thread(target=self._kv_save, args=(pending,), daemon=True)
            self._kv_saving.start()

    def _kv_enter(self, loaded: bool = False):
        """Chat geöffnet oder Modell geladen: Rechenstand im Hintergrund wiederherstellen – nach dem Laden sonst
        wenigstens den Anfang aller Chats."""
        chat_id, server = (self.chat_data or {}).get("id"), self.server
        if (not (self.kv_var.get() and server.is_running() and server.model and (chat_id or loaded))
                or (chat_id and self._kv_chat == chat_id)):
            return

        saving, common = self._kv_saving, self._start_id() if loaded else None

        def work():
            if saving:  # erst den Stand des verlassenen Chats sichern
                saving.join()
            with self._kv_lock:
                n = rechenstand.restore(server, chat_id)
                start = rechenstand.restore(server, common) if common and not n else 0
            if n:
                self.ui(self._kv_restored, chat_id, n)
            elif start:
                self._start_saved = True
                self.events.put(("log", tr('Anfang aller Chats wiederhergestellt ({0} Tokens).\n', start)))

        self._kv_restoring = threading.Thread(target=work, daemon=True)
        self._kv_restoring.start()

    def _kv_restored(self, chat_id: str, n: int):
        if (self.chat_data or {}).get("id") == chat_id:
            self._kv_chat = chat_id
        self._append_log(tr('Rechenstand des Chats wiederhergestellt ({0} Tokens).\n', n))

    # ---------------------------------------------------------------- Kontextgröße

    def _ctx_value(self) -> int:
        """Kontext in Tokens: der des geladenen Modells, sonst der eingestellte."""
        if self.server.n_ctx:
            return self.server.n_ctx
        try:
            return int(self.ctx_var.get())
        except ValueError:
            return DEFAULTS["ctx"]

    # ---------------------------------------------------------------- Modell herunterladen

    def open_download(self):
        if self.dl_win and self.dl_win.winfo_exists():
            self.dl_win.lift()
            return
        win = self.dl_win = dialogs.window(tr('Modell herunterladen'), self.settings_win)
        body = ttk.Frame(win, padding=10)
        body.pack(fill=tk.BOTH, expand=True)
        about = {
            "qwen4-35b-a3b": tr(
                'Mixture-of-Experts mit Bildverständnis: Je Schritt sind nur 3 Mrd. Parameter aktiv, deshalb schnell – auch '
                'wenn ein Teil im Arbeitsspeicher liegt. Q8_0 ist nahezu verlustfrei, in zwei Teilen. Braucht ca. {0} GB '
                'Arbeits- und Grafikspeicher zusammen.', CATALOG["qwen4-35b-a3b"]["need_gb"]),
            "qwen4-35b-a3b-q4": tr(
                'Dasselbe Modell stärker verkleinert (Q4_K_M): etwas ungenauer, dafür schneller und für PCs mit weniger '
                'Speicher. Zwei Teile, mit Bildverständnis. Braucht ca. {0} GB Arbeits- und Grafikspeicher zusammen.',
                CATALOG["qwen4-35b-a3b-q4"]["need_gb"]),
            "qwen4-35b-a3b-uncensored": tr(
                'Dasselbe Modell ohne die üblichen Ablehnungen (von AtomicChat, Apache 2.0): Es beantwortet auch Fragen, '
                'die das Original verweigert. Q8_0 in zwei Teilen, mit Bildverständnis. Braucht ca. {0} GB Arbeits- und '
                'Grafikspeicher zusammen.', CATALOG["qwen4-35b-a3b-uncensored"]["need_gb"]),
        }
        choices = {f"{e['name']}  ({e['gb']:.0f} GB)": key for key, e in CATALOG.items()}
        own = tr('Eigener Direktlink …')
        ttk.Label(body, text=tr('Empfohlenes Modell oder eigener Link:')).pack(anchor="w", pady=(0, 2))
        ram = plattform.memory()[0]
        this_pc = "\n" + tr('Dieser PC hat {0} GB Arbeitsspeicher.', round(ram / 2 ** 30)) if ram else ""
        best = suggested(ram)
        choice_var = tk.StringVar(value=next(label for label, key in choices.items() if key == best))
        combo = ttk.Combobox(body, textvariable=choice_var, values=[*choices, own], state="readonly")
        combo.pack(fill=tk.X)
        info = ttk.Label(body, style="Muted.TLabel", justify=tk.LEFT, wraplength=round(600 * self.ui_scale))
        info.pack(anchor="w", pady=(4, 6))
        url_var = tk.StringVar()
        entry = ttk.Entry(body, textvariable=url_var)
        entry.pack(fill=tk.X)
        target_label = ttk.Label(body, style="Muted.TLabel")
        target_label.pack(anchor="w", pady=4)
        self.dl_bar = ttk.Progressbar(body, maximum=100)
        self.dl_bar.pack(fill=tk.X)
        self.dl_label = ttk.Label(body, text="")
        self.dl_label.pack(anchor="w")
        cancel = threading.Event()

        def chosen(_e=None):
            key = choices.get(choice_var.get())
            if key:
                info.configure(text=about[key] + this_pc)
                entry.pack_forget()
                target_label.configure(text=tr('Ziel: {0}', konfig.MODEL_DIR / CATALOG[key]["folder"]))
            else:
                info.configure(text=tr(
                    'Direktlink zu einer .gguf-Datei (z.B. Hugging Face → Files → Datei → Link kopieren):'))
                entry.pack(fill=tk.X, before=target_label)
                entry.focus_set()
                target_label.configure(text=tr('Ziel: {0}', konfig.MODEL_DIR))

        def close():
            cancel.set()
            win.destroy()

        def start():
            key = choices.get(choice_var.get())
            files = catalog_files(key, konfig.MODEL_DIR) if key else self._link_files(url_var.get().strip())
            if files and self._download(files, cancel):
                start_btn.configure(state=tk.DISABLED)
                combo.configure(state=tk.DISABLED)
                entry.configure(state=tk.DISABLED)

        combo.bind("<<ComboboxSelected>>", chosen)
        chosen()
        bf = ttk.Frame(body)
        bf.pack(pady=(6, 0))
        start_btn = ttk.Button(bf, text=tr('Herunterladen'), style="Accent.TButton", command=start)
        start_btn.pack(side=tk.LEFT, padx=4)
        ttk.Button(bf, text=tr('Abbrechen'), command=close).pack(side=tk.LEFT, padx=4)
        win.protocol("WM_DELETE_WINDOW", close)
        entry.bind("<Return>", lambda e: start_btn.invoke())
        dialogs.present(win, self.settings_win, size=(round(660 * self.ui_scale), round(300 * self.ui_scale)),
                        focus=combo)

    def _link_files(self, url: str) -> list[tuple[str, Path]] | None:
        files = link_files(url, konfig.MODEL_DIR)
        if not files:
            dialogs.showerror("Download", tr('Der Link muss auf eine .gguf-Datei zeigen.'), parent=self.dl_win)
        return files

    def _download(self, files: list[tuple[str, Path]], cancel: threading.Event) -> bool:
        """Fehlende Dateien laden; danach ist die erste (das Modell) ausgewählt."""
        main, started = files[0][1], time.monotonic()
        self._downloads["modell"] = cancel
        self.background(lambda: downloads.fetch_files(files, lambda d, n: self.ui(self._dl_update, d, n), cancel),
                        lambda _, err: self._dl_finished(cancel, err, main, started))
        return True

    def _dl_update(self, done, total):
        if self.dl_win and self.dl_win.winfo_exists():
            if total:
                self.dl_bar["value"] = done * 100 / total
            self.dl_label.configure(text=f"{number(done / 2 ** 30, 2)} / {number(total / 2 ** 30, 2)} GB")

    def _dl_finished(self, cancel: threading.Event, err: str | None, main: Path, started: float | None = None):
        if self._downloads.get("modell") is cancel:
            del self._downloads["modell"]
        open_win = self.dl_win and self.dl_win.winfo_exists()
        if err:
            if open_win:  # sonst selbst abgebrochen
                self.notify_done(tr('Download fehlgeschlagen'), model_name(main), started)
                dialogs.showerror("Download", tr('Fehlgeschlagen: {0}', err), parent=self.dl_win)
            return
        self.notify_done(tr('Modell heruntergeladen'), model_name(main), started)
        self.sel_model = main
        self.refresh_models()
        if open_win:
            self.dl_win.destroy()
        dialogs.showinfo("Download", tr('Modell heruntergeladen und zur Liste hinzugefügt.'))
