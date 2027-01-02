"""Die beiden Fenster hinter Einstellungen → Werkzeuge: Standard-Werkzeuge ein- und ausschalten; Werkzeuge, die sich die
KI selbst geschrieben hat, ein- und ausschalten, ansehen und löschen."""

import tkinter as tk
from dataclasses import replace
from datetime import datetime
from tkinter import ttk

import dialogs
import eigenwerkzeuge
import icons
import plattform
from chatlayout import name_button
from i18n import error_text, tr
from themes import FAMILY
from widgets import ScrollPane, scrolled


class ToolWindow:
    """Kleines Fenster über den Einstellungen; show() holt ein schon offenes nach vorn."""
    title = ""

    def __init__(self, app):
        self.app = app
        self.px = lambda v: round(v * app.ui_scale)
        win = self.win = dialogs.window(tr(self.title), app.settings_win)
        self.body = ttk.Frame(win, padding=16)
        self.body.pack(fill=tk.BOTH, expand=True)
        self.build()
        ttk.Button(self.body, text=tr('Schließen'), command=win.destroy).pack(anchor="e", pady=(14, 0))
        win.bind("<Escape>", lambda e: win.destroy())
        dialogs.present(win, app.settings_win)
        win.focus_set()

    @classmethod
    def show(cls, app):
        window = app.tool_windows.get(cls)
        if window and window.win.winfo_exists():
            window.refresh()
            window.win.lift()
            window.win.focus_set()
        else:
            app.tool_windows[cls] = cls(app)

    def build(self):
        """Inhalt von body; packt von oben nach unten."""

    def refresh(self):
        """Der Inhalt kann sich inzwischen geändert haben."""

    def hint(self, widget, text: str):
        name_button(widget, lambda: text, lambda: self.app.theme.pal["look"]["tip"])


class StandardTools(ToolWindow):
    title = 'Standard-Werkzeuge'

    def build(self):
        app, groups = self.app, self.app.group_vars
        files, commands, internet = app.agent_var.get, app.cmd_var.get, app.web_var.get
        shell = tr('Befehle & Programme (PowerShell, Python)') if plattform.WINDOWS else tr(
            'Befehle & Programme (Bash, Python)')
        control = [(0, tr('Programme bedienen (fragt je Fenster)'), app.control_var, None, tr(
            'Das Modell darf ein Fenster mit Tastatur und Maus steuern, nur mit Bildverständnis'))]
        # (Einrückung, Text, Schalter, was er voraussetzt, Kurztext)
        columns = [[
            (0, tr('Dateien & Ordner'), app.agent_var, None, tr(
                'Lesen, schreiben, Bilder ansehen, Programmierprojekte – nur in den freigegebenen Ordnern')),
            (1, tr('Word, Excel, PowerPoint, PDF'), groups["office"], files, ""),
            (1, tr('PDFs, Bilder & Grafiken'), groups["media"], files, ""),
            (1, tr('Dateien ordnen & Speicher'), groups["organize"], files, ""),
            (1, tr('Rückgängig (Checkpoints)'), groups["checkpoints"], files, ""),
            (1, tr('Git & GitHub'), app.git_var, files, tr(
                'Commits, Branches, Push und Pull Requests; Push fragt jedes Mal')),
            (1, tr('Programme untersuchen (EXE, DLL)'), groups["programs"], files, ""),
            (0, shell, app.cmd_var, None, ""),
            (1, tr('Programmier-Helfer'), groups["dev"], commands, tr(
                'Tests, Bauen, Python-Umgebung, lokale Webserver')),
            (1, tr('Hintergrund-Prozesse'), groups["processes"], commands, "")], [
            (0, tr('Internet (Websuche, Seiten lesen)'), app.web_var, None, ""),
            (1, tr('Dateien herunterladen'), groups["download"], lambda: files() and internet(),
             tr('Braucht auch „Dateien & Ordner“')),
            (0, tr('Arbeitsplan'), groups["plan"], lambda: files() or commands(), ""),
            (0, tr('Rückfragen zum Anklicken'), groups["ask"], None, ""),
            (0, tr('Rechnen'), groups["calc"], None, ""),
            (0, tr('Eigene Webseiten ansehen'), groups["preview"], lambda: files() or commands(), ""),
            (0, tr('Zwischenablage'), groups["clipboard"], None, ""),
            (0, tr('Netzwerk ansehen'), groups["network"], None, ""),
            (0, tr('Geräte (USB, Bluetooth, seriell)'), groups["devices"], None, ""),
            (0, tr('System ansehen (Programme, Protokoll)'), groups["system"], None, ""),
            (0, tr('Bildschirmfotos (fragt jedes Mal)'), app.screen_var, None, tr(
                'Das Modell darf deinen Bildschirm ansehen, nur mit Bildverständnis')),
            *(control if plattform.CAN_CONTROL else [])]]
        self.boxes = []
        table = ttk.Frame(self.body)
        table.pack(fill=tk.X)
        for c, rows in enumerate(columns):
            for r, (indent, text, var, needs, tip) in enumerate(rows):
                box = ttk.Checkbutton(table, text=text, variable=var, command=self._changed)
                box.grid(row=r, column=c, sticky="w", pady=self.px(2),
                         padx=(self.px(24) * indent + (self.px(32) if c else 0), 0))
                if tip:
                    self.hint(box, tip)
                self.boxes.append((box, needs))
        self._lock()

    def _changed(self):
        self._lock()
        self.app.save_config()

    def _lock(self):
        """Sperren, was ohne seine Voraussetzung nichts bewirkt."""
        for box, needs in self.boxes:
            box.state(["!disabled" if needs is None or needs() else "disabled"])


class OwnTools(ToolWindow):
    title = 'Eigene Werkzeuge'

    def build(self):
        app = self.app
        self.allow = ttk.Checkbutton(self.body, text=tr('Die KI darf eigene Werkzeuge schreiben und benutzen'),
                                     variable=app.group_vars["own"], command=app.save_config)
        self.allow.pack(anchor="w")
        self.needs = ttk.Label(self.body, style="Muted.TLabel", text=tr(
            'Dafür bei den Standard-Werkzeugen „Befehle & Programme“ einschalten.'))
        ttk.Separator(self.body).pack(fill=tk.X, pady=self.px(12))
        frame = ttk.Frame(self.body)
        frame.pack(fill=tk.BOTH, expand=True)
        self.pane = ScrollPane(frame)
        app.theme.register_frame(self.pane.canvas)
        self.refresh()
        self.pane.inner.update_idletasks()
        self.pane.canvas.configure(width=self.px(560), height=min(max(
            self.pane.inner.winfo_reqheight(), self.px(40)), self.px(400)))

    def refresh(self):
        commands = self.app.cmd_var.get()
        self.allow.state(["!disabled" if commands else "disabled"])
        if commands:
            self.needs.pack_forget()
        else:
            self.needs.pack(anchor="w", padx=(self.px(24), 0), after=self.allow)
        inner, self.rows = self.pane.inner, {}
        for w in inner.winfo_children():
            w.destroy()
        for own in eigenwerkzeuge.items():
            self._row(inner, own)
        if not self.rows:
            ttk.Label(inner, style="Muted.TLabel", wraplength=self.px(540), justify=tk.LEFT, text=tr(
                'Noch keine. Sie entstehen im Chat, zum Beispiel mit „Schreib dir dafür ein eigenes Werkzeug“.')).pack(
                anchor="w")
        self.pane.catch_wheel()

    def _row(self, inner, own: eigenwerkzeuge.Own):
        if self.rows:
            ttk.Separator(inner).pack(fill=tk.X, pady=self.px(9))
        row = ttk.Frame(inner)
        row.pack(fill=tk.X)
        row.columnconfigure(0, weight=1)
        active, free = tk.BooleanVar(master=row, value=own.active), tk.BooleanVar(master=row, value=not own.ask)
        on = ttk.Checkbutton(row, text=own.name, variable=active, style="Strong.TCheckbutton",
                             command=lambda: self._save(own.name, active=active.get()))
        alone = ttk.Checkbutton(row, text=tr('ohne Rückfrage'), variable=free,
                                command=lambda: self._save(own.name, ask=not free.get()))
        code = ttk.Button(row, width=3, command=lambda: self._code(own.name), **icons.only("page"))
        delete = ttk.Button(row, width=3, command=lambda: self._delete(own.name), **icons.only("delete"))
        for i, w in enumerate((on, alone, code, delete)):
            w.grid(row=0, column=i, sticky="w", padx=(0 if not i else self.px(8), self.px(4) if i == 3 else 0))
        for w, text in ((on, tr('In neuen Chats verwenden')), (alone, tr('Läuft, ohne dich vorher zu fragen')),
                        (code, tr('Code ansehen')), (delete, tr('Löschen'))):
            self.hint(w, text)
        for r, text, font in ((1, own.description, (FAMILY, 9)), (2, written(own), (FAMILY, 8))):
            ttk.Label(row, text=text, style="Muted.TLabel", font=font, wraplength=self.px(520), justify=tk.LEFT).grid(
                row=r, column=0, columnspan=4, sticky="w", padx=(self.px(24), 0), pady=(self.px(3), 0))
        self.rows[own.name] = {"active": on, "free": alone, "code": code, "delete": delete}

    def _save(self, name: str, **switch):
        """Schalter speichern – im Stand von jetzt: Ein Chat kann das Werkzeug inzwischen geändert haben."""
        self._try(lambda: eigenwerkzeuge.save(replace(eigenwerkzeuge.get(name), **switch)))

    def _delete(self, name: str):
        if dialogs.askyesno(tr('Eigenes Werkzeug löschen?'), tr(
                '„{0}“ steht dem Modell dann nicht mehr zur Verfügung. Der Code kommt in den Papierkorb.', name),
                parent=self.win):
            self._try(lambda: eigenwerkzeuge.remove(name))
            self.refresh()

    def _code(self, name: str):
        own = self._try(lambda: eigenwerkzeuge.get(name))
        if not own:
            return
        win = dialogs.window(name, self.win, resizable=True)
        body = ttk.Frame(win, padding=14)
        body.pack(fill=tk.BOTH, expand=True)
        ttk.Button(body, text=tr('Schließen'), command=win.destroy).pack(side=tk.BOTTOM, anchor="e", pady=(10, 0))
        frame, text = scrolled(body, wrap=tk.NONE, height=min(30, own.code.count("\n") + 2), width=90,
                               font=(plattform.MONO_FONT, 9), padx=8, pady=6)
        frame.pack(fill=tk.BOTH, expand=True)
        text.insert("1.0", own.code)
        text.configure(state=tk.DISABLED)
        self.app.theme.register_text(text)
        win.bind("<Escape>", lambda e: win.destroy())
        dialogs.present(win, self.win)
        win.focus_set()

    def _try(self, work):
        try:
            return work()
        except Exception as e:  # noqa: BLE001 – Datei gesperrt, Papierkorb voll, inzwischen gelöscht …
            dialogs.showerror(tr(self.title), error_text(e) or type(e).__name__, parent=self.win)
            self.refresh()


def written(own: eigenwerkzeuge.Own) -> str:
    """„Entwickelt am 31.12.2026 um 14:05 Uhr von Qwen4“, darunter die letzte Änderung."""
    lines = []
    for (when, author), by, alone in (
            (own.made, 'Entwickelt am {0} um {1} Uhr von {2}', 'Entwickelt am {0} um {1} Uhr'),
            (own.edited, 'Geändert am {0} um {1} Uhr von {2}', 'Geändert am {0} um {1} Uhr')):
        try:
            at = datetime.fromisoformat(when)
        except ValueError:  # aus der Zeit vor v0.2.1
            continue
        lines.append(tr(by if author else alone, at.strftime("%d.%m.%Y"), at.strftime("%H:%M"), author))
    return "\n".join(lines) or tr('Entwickelt vor v0.2.1, noch ohne Zeitpunkt und KI')
