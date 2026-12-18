"""Experten-Modus: einen Dokumentenordner auswerten lassen (experte.py) und im Chat damit arbeiten. In der Seitenleiste
eine eigene Unterkategorie „EXPERTEN-MODUS“ unter den Chats (wie TEAMWORK und RECHENSTATION unter Netzwerk): „Neuer
Experten-Chat“ und die Liste der Experten-Chats. Unter der Eingabe Fortschritt, Pausieren und Löschen der Auswertung.
Teil von monhip.App (ExpertenModusMixin)."""

from i18n import tr

import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, ttk

import chats
import dialogs
import experte
import icons
from themes import FAMILY
from widgets import PopupMenu

EXPERT_ROWS = 5  # so viele Experten-Chats zeigt die Liste ohne Bildlauf


class ExpertenModusMixin:
    """Teil von monhip.App – self ist die App."""

    def expert_library(self) -> "experte.Library | None":
        """Dokumente des Experten-Chats (für die Quellen-Seitenleiste) – sonst None."""
        expert = (self.chat_data or {}).get("experte")
        return experte.Library(Path(expert["quelle"])) if expert and expert.get("quelle") else None

    # ---------------------------------------------------------------- Seitenleiste: Unterkategorie „EXPERTEN-MODUS“

    def _build_expert_section(self, parent: ttk.Frame):
        """Abschnitt unten in der Chat-Leiste: Überschrift, „Neuer Experten-Chat“, darunter die Experten-Chats (eine
        eigene Liste wie die Chatliste) bzw. ein kurzer Hinweis, solange es keine gibt. Unten eingepackt, damit die
        Chatliste darüber den übrigen Platz bekommt."""
        box = ttk.Frame(parent, style="Sidebar.TFrame", padding=(8, 6, 2, 8))
        box.pack(side=tk.BOTTOM, fill=tk.X)
        ttk.Label(box, text=tr('EXPERTEN-MODUS'), style="Sidebar.TLabel").pack(anchor="w", pady=(6, 2))
        ttk.Button(box, text=tr('Neuer Experten-Chat'), style="Sidebar.TButton", command=self.new_expert_chat,
                   **icons.opts("folder", lower=1)).pack(fill=tk.X, padx=(0, 6))
        self.expert_hint = ttk.Label(box, text=tr('Einen Ordner mit Dokumenten auswerten lassen und Fragen dazu '
                                                  'stellen.'), style="SidebarMuted.TLabel",
                                     wraplength=round(220 * self.ui_scale))
        self.expert_list = ttk.Frame(box, style="Sidebar.TFrame")
        self.expert_tree = self._make_chat_tree(self.expert_list, height=1)

        menu = PopupMenu(self.root, self.ui_scale)
        menu.add_command(label=tr('Umbenennen…'), command=lambda: self.rename_chat(self._ctx_item))
        menu.add_command(label=tr('Experten-Modus beenden'), command=lambda: self._end_expert_mode(self._ctx_item))
        menu.add_command(label=tr('Löschen'), command=lambda: self.delete_chat(self._ctx_item))
        self.theme.register_menu(menu)
        self.expert_menu = menu

    def _show_expert_list(self, count: int):
        """Liste der Experten-Chats so hoch wie nötig (höchstens EXPERT_ROWS Zeilen), ohne Einträge der Hinweis."""
        if count:
            self.expert_hint.pack_forget()
            self.expert_tree.configure(height=min(count, EXPERT_ROWS))
            if not self.expert_list.winfo_manager():
                self.expert_list.pack(fill=tk.X, pady=(4, 0))
        else:
            self.expert_list.pack_forget()
            self.expert_hint.pack(anchor="w", padx=(10, 6), pady=(4, 0))

    # ---------------------------------------------------------------- Experten-Chat beginnen und beenden

    def _expert_ready(self) -> bool:
        """Kann eine Auswertung beginnen? Sonst ein Hinweis, warum nicht."""
        if self.busy:
            dialogs.showinfo(tr('Experten-Modus'), tr('Bitte warten, bis die laufende Antwort fertig ist.'))
            return False
        if not (self.server.is_running() and self.server.model):
            dialogs.showinfo(tr('Experten-Modus'), tr('Zuerst oben rechts ein Modell laden – es wertet die Dokumente aus.'))
            return False
        if self.expert_job:
            dialogs.showinfo(tr(
                'Experten-Modus'), tr(
                'Es läuft schon eine Auswertung („{0}“). Bitte warten, bis sie fertig ist, oder sie unten im '
                'Fenster stoppen.',
                self.expert_job.source.name))
            return False
        return True

    def new_expert_chat(self):
        """„Neuer Experten-Chat“: Ordner wählen und auswerten lassen – in einem neuen Chat, der wie der Ordner heißt."""
        if not self._expert_ready():
            return
        choice = self._expert_dialog()
        if not choice:
            return
        folder, focus = choice
        self.new_chat()
        self.chat_data = chats.new_chat()
        self.chat_data["title"] = folder.name or str(folder)
        self._set_title(self.chat_data["title"])
        self.chat_data["experte"] = {"quelle": str(folder), "schwerpunkt": focus}
        self._save_chat()
        self._show_placeholder()
        self._start_expert_job()

    def _end_expert_mode(self, chat_id: str | None):
        """Menü eines Experten-Chats: wieder ein normaler Chat (die Auswertung bleibt erhalten) – dazu wird er
        geöffnet."""
        if not chat_id:
            return
        if not (self.chat_data and self.chat_data["id"] == chat_id):
            if self.busy:
                dialogs.showinfo(tr('Experten-Modus'), tr('Bitte warten, bis die laufende Antwort fertig ist.'))
                return
            self.open_chat(chat_id)
            if not (self.chat_data and self.chat_data["id"] == chat_id):
                return
        self._expert_off()

    def _expert_off(self) -> bool:
        cfg = (self.chat_data or {}).get("experte")
        if not cfg:
            return True
        if self.busy:
            dialogs.showinfo(tr('Experten-Modus'), tr('Bitte warten, bis die laufende Antwort fertig ist.'))
            return False
        if self.expert_job and self._expert_job_chat == self.chat_data["id"]:
            if not dialogs.askyesno(tr(
                'Experten-Modus beenden'), tr(
                'Die Auswertung läuft noch. Anhalten und den Experten-Modus für diesen Chat beenden?\n\nDie '
                'bisherigen Ergebnisse bleiben erhalten – beim erneuten Einschalten geht es dort weiter.')):
                return False
            self.expert_job.stop_event.set()
        self.chat_data.pop("experte", None)
        self._save_chat(touch=False)
        if self.view.is_placeholder:
            self._show_placeholder()
        self._update_expert_row()
        return True

    def _expert_dialog(self) -> tuple[Path, str] | None:
        """Ordner wählen, dann kurzer Dialog mit Anzahl der Dokumente und optionalem Schwerpunkt."""
        chosen = filedialog.askdirectory(title=tr('Ordner mit den Dokumenten wählen'), parent=self.root)
        if not chosen:
            return None
        folder = Path(chosen).resolve()
        count = len(experte.find_documents(folder))
        if not count:
            dialogs.showinfo(tr(
                'Experten-Modus'), tr(
                'In diesem Ordner wurden keine lesbaren Dokumente gefunden (PDF, Word, Excel, PowerPoint, '
                'OpenDocument, RTF, Text).'))
            return None
        status = experte.status_of(folder)
        if status:
            about = (tr('{0} Dokumente – {1} davon sind schon ausgewertet; neue und geänderte werden ergänzt.', count, status['ok']))
        else:
            about = (tr(
                '{0} Dokumente. Jedes wird einzeln vom geladenen Modell zusammengefasst und für die Suche erfasst –'
                ' bei vielen Dateien kann das Stunden dauern. Fragen gehen schon währenddessen.',
                count))
        win = dialogs.window(tr('Experten-Modus'), self.root)
        body = ttk.Frame(win, padding=18)
        body.pack(fill=tk.BOTH, expand=True)
        wrap = round(460 * self.ui_scale)
        ttk.Label(body, text=tr('Experten-Modus'), style="Title.TLabel").pack(anchor="w")
        ttk.Label(body, text=str(folder), wraplength=wrap).pack(anchor="w", pady=(8, 0))
        ttk.Label(body, text=about, style="Muted.TLabel", wraplength=wrap).pack(anchor="w", pady=(4, 12))
        ttk.Label(body, text=tr('Schwerpunkt (optional)')).pack(anchor="w")
        focus = tk.StringVar(value=(status or {}).get("schwerpunkt", ""))
        entry = ttk.Entry(body, textvariable=focus, width=58)
        entry.pack(fill=tk.X, pady=(4, 2))
        ttk.Label(body, text=tr(
            'Zum Beispiel „Kündigungsfristen“ – jede Zusammenfassung arbeitet das zusätzlich heraus. Ein geänderter'
            ' Schwerpunkt wertet alle Dokumente neu aus.'), style="Muted.TLabel",
                  wraplength=wrap).pack(anchor="w")
        result = {}

        def start(_e=None):
            result["focus"] = focus.get().strip()
            win.destroy()

        bf = ttk.Frame(body)
        bf.pack(fill=tk.X, pady=(16, 0))
        ttk.Button(bf, text=tr('Abbrechen'), command=win.destroy).pack(side=tk.RIGHT)
        ttk.Button(bf, text=tr('Auswertung starten'), style="Accent.TButton", command=start).pack(side=tk.RIGHT,
                                                                                            padx=(0, 6))
        entry.bind("<Return>", start)
        win.bind("<Escape>", lambda e: win.destroy())
        dialogs.present(win, self.root, modal=True, focus=entry)
        return (folder, result["focus"]) if "focus" in result else None

    # ---------------------------------------------------------------- Auswertung und Leiste unter der Eingabe

    def _start_expert_job(self, cfg: dict | None = None):
        """Auswertung für den Experten-Chat starten bzw. fortsetzen (fertige Dokumente werden übersprungen)."""
        cfg = cfg or (self.chat_data or {}).get("experte")
        if not cfg or self.expert_job:
            return
        if not (self.server.is_running() and self.server.model):
            dialogs.showinfo(tr('Experten-Modus'), tr('Zum Fortsetzen zuerst oben rechts ein Modell laden.'))
            return
        holder = {}
        job = experte.Job(Path(cfg["quelle"]), self.server.base_url, self._ctx_value(), self.server.vision,
                          cfg.get("schwerpunkt", ""), lambda k, d: self.ui(self._expert_event, holder["job"], k, d))
        holder["job"] = job
        self.expert_job, self._expert_job_chat = job, self.chat_data["id"]
        self._expert_t0 = time.monotonic()
        self._expert_text, self._expert_paused = tr('Auswertung „{0}“ beginnt …', job.source.name), False
        if self.busy:  # gestartet von der KI mitten in einer Antwort
            job.pause_chat.set()
        job.start()
        self._update_expert_row()
        self.refresh_chat_list()  # „· wertet aus …“ beim Experten-Chat

    def _expert_event(self, job, kind: str, data):
        """Fortschritt der Auswertung (aus dem Job-Thread über self.ui)."""
        if job is not self.expert_job:
            return
        name = job.source.name
        if kind == "start":
            self._expert_text = (tr('Auswertung „{0}“: {1} von {2} Dokumenten', name, data['total'] - data['todo'], data['total'])
                                 if data["todo"] else tr('Auswertung „{0}“: alles aktuell, Überblick wird geprüft', name))
        elif kind == "file":
            if data["rel"]:
                self._expert_text = (tr(
                    'Auswertung „{0}“: {1} von {2} · {3}{4}',
                    name,
                    data['done'],
                    data['total'],
                    Path(data['rel']).name,
                    self._eta_text(data.get('eta'))))
            else:
                self._expert_text = tr('Auswertung „{0}“: Gesamtüberblick wird erstellt', name)
        elif kind == "page":  # eingescanntes PDF: Seite für Seite
            self._expert_text = (tr(
                'Auswertung „{0}“: {1} von {2} · {3} · Seite {4} von {5}{6}',
                name,
                data['done'],
                data['total'],
                Path(data['rel']).name,
                data['page'],
                data['pages'],
                self._eta_text(data.get('eta'))))
        elif kind in ("paused", "resumed"):
            self._expert_paused = kind == "paused"
        elif kind in ("finished", "stopped", "fatal"):
            self.expert_job = None
            if kind == "fatal":
                note = str(data)
            else:
                extras = [f"{data[k]} {label}" for k, label in (("scan", tr('Scans ohne Bildverständnis nicht gelesen')),
                                                                 ("fehler", tr('nicht lesbar')), ("leer", tr('ohne Text')))
                          if data.get(k)]
                note = ((tr(
                    'Auswertung abgeschlossen: {0} von {1} Dokumenten in „{2}“ ausgewertet',
                    data['ok'],
                    data['total'],
                    name) if kind == "finished" else
                         tr(
                             'Auswertung gestoppt: {0} von {1} Dokumenten in „{2}“ ausgewertet – „Fortsetzen“ macht'
                             ' dort weiter',
                             data['ok'],
                             data['total'],
                             name)) + (f" ({', '.join(extras)})" if extras else "") + ".")
            if kind != "stopped":  # gestoppt hat man selbst (oder ein Bild braucht den Grafikspeicher)
                self.notify_done(tr('Auswertung fertig') if kind == "finished" else tr('Auswertung abgebrochen'),
                                 note, self._expert_t0)
            if self.chat_data and self.chat_data["id"] == self._expert_job_chat and not self.busy:
                self.view.note(note, "warn" if kind == "fatal" else "note")
            self.refresh_chat_list()  # „· wertet aus …“ wieder weg
        self._update_expert_row()

    @staticmethod
    def _eta_text(eta: float | None) -> str:
        """„ · noch ca. 12 Min.“ bzw. „ · noch ca. 2,5 Std.“ (leer, solange die Restzeit unbekannt ist)."""
        if eta is None:
            return ""
        return (tr(' · noch ca. {0} Std.', f'{eta / 3600:.1f}'.replace('.', ',')) if eta >= 5400
                else tr(' · noch ca. {0} Min.', max(1, round(eta / 60))))

    def _update_expert_row(self):
        """Leiste unten links (nur bei einem Experten-Chat oder einer laufenden Auswertung): Fortschritt bzw. Stand,
        passende Verweise."""
        cfg = (self.chat_data or {}).get("experte")
        job = self.expert_job
        if self.mode == "room" or not (cfg or job):
            self.expert_bar.pack_forget()
            return
        if not self.expert_bar.winfo_manager():
            self.expert_bar.pack(side=tk.LEFT)
        for w in self.expert_links.winfo_children():
            w.destroy()
        if job:
            # Zusatz erst hier: ein schon unterwegs befindlicher Fortschritt überschreibt ihn sonst
            pause = (tr(' · angehalten') if self._expert_paused else tr(' · wird angehalten …')) if job.pause_user.is_set() else ""
            self.expert_status.set(self._expert_text + pause)
            self._expert_link(tr('Fortsetzen') if job.pause_user.is_set() else tr('Pausieren'), self._expert_pause)
            self._expert_link(tr('Stoppen'), lambda: job.stop_event.set())
            return
        if not cfg:
            self.expert_status.set("")
            return
        folder = Path(cfg["quelle"])
        st = experte.status_of(folder)
        if not folder.is_dir():
            self.expert_status.set(tr('Ordner „{0}“ nicht gefunden', folder.name))
        elif st and st["fertig"]:
            self.expert_status.set(tr('Experte für „{0}“ · {1} Dokumente', folder.name, st['ok']))
            self._expert_link(tr('Aktualisieren'), self._start_expert_job)
        else:
            self.expert_status.set(tr(
                'Auswertung „{0}“ unvollständig ({1} von {2})',
                folder.name,
                st['ok'] if st else 0,
                st['dateien'] if st and st['dateien'] else '…'))
            self._expert_link(tr('Fortsetzen'), self._start_expert_job)
        if st:
            self._expert_link(tr('Auswertung löschen'), self._expert_delete)

    def _expert_delete(self):
        """Auswertung des Experten-Chats in den Papierkorb (die Dokumente bleiben); danach ein normaler Chat."""
        cfg = (self.chat_data or {}).get("experte")
        if not cfg or self.expert_job:
            return
        if self.busy:
            dialogs.showinfo(tr('Experten-Modus'), tr('Bitte warten, bis die laufende Antwort fertig ist.'))
            return
        folder = Path(cfg["quelle"])
        if not dialogs.askyesno(tr('Auswertung löschen'), tr(
                'Die Auswertung von „{0}“ löschen?\n\nZusammenfassungen, Überblick und Suchindex kommen in den '
                'Papierkorb – die Dokumente im Ordner bleiben unverändert. Der Experten-Modus dieses Chats endet.',
                folder.name), parent=self.root):
            return
        self.chat_data.pop("experte", None)
        self._save_chat(touch=False)
        if self.view.is_placeholder:
            self._show_placeholder()
        self._update_expert_row()

        def done(_r, err):
            if err:
                dialogs.showerror(tr('Auswertung löschen'), tr('Die Auswertung ließ sich nicht löschen: {0}', err))

        self.background(lambda: experte.delete(folder), done)

    def _expert_link(self, text: str, command):
        link = ttk.Label(self.expert_links, text=text, style="Muted.TLabel", font=(FAMILY, 8, "underline"),
                         cursor="hand2")
        link.pack(side=tk.LEFT, padx=(8, 0))
        link.bind("<Button-1>", lambda e: command())

    def _expert_pause(self):
        job = self.expert_job
        if job:
            if job.pause_user.is_set():
                job.pause_user.clear()
            else:
                job.pause_user.set()
            self._update_expert_row()

    def _expert_from_worker(self, folder: Path, focus: str) -> str:
        """Werkzeug ordner_auswerten (im Agenten-Thread): den Chat im Tk-Thread zum Experten-Chat machen."""
        done, box = threading.Event(), {}

        def run():
            try:
                box["msg"] = self._expert_start_from_ai(folder, focus)
            except Exception as e:
                box["msg"] = tr('Fehler: {0}', e)
            finally:
                done.set()

        self.ui(run)
        done.wait()
        return box["msg"]

    def _expert_start_from_ai(self, folder: Path, focus: str) -> str:
        if self.expert_job:
            return (f"Fehler: Es läuft schon eine Auswertung („{self.expert_job.source.name}“) – erst danach ist eine "
                    "weitere möglich.")
        count = len(experte.find_documents(folder))
        if not count:
            return "Fehler: In diesem Ordner gibt es keine lesbaren Dokumente."
        if self.chat_data is None:
            return "Fehler: Kein Chat geöffnet."
        self.chat_data["experte"] = {"quelle": str(Path(folder).resolve()), "schwerpunkt": focus}
        self._save_chat(touch=False)
        self._start_expert_job()
        return (f"Experten-Modus gestartet: {count} Dokumente in „{Path(folder).name}“ werden im Hintergrund "
                "ausgewertet (Fortschritt unten im Fenster). Die Werkzeuge zum Durchsuchen gibt es ab der nächsten "
                "Nachricht; ausgewertete Dokumente sind sofort durchsuchbar.")
