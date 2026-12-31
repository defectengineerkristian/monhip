"""Fenster „Eigene Werkzeuge“ (Einstellungen → Werkzeuge): ansehen, ein- und ausschalten, löschen."""

import dataclasses
import tkinter as tk
from tkinter import ttk

import dialogs
import eigenwerkzeuge
import icons
import plattform
from i18n import error_text, tr
from widgets import scrolled


class OwnToolsWindow:
    def __init__(self, app):
        self.app, self.items = app, []
        s = lambda v: round(v * app.ui_scale)  # noqa: E731
        win = self.win = dialogs.window(tr('Eigene Werkzeuge'), app.settings_win, resizable=True)
        win.minsize(s(560), s(480))
        body = ttk.Frame(win, padding=14)
        body.pack(fill=tk.BOTH, expand=True)
        ttk.Label(body, style="Muted.TLabel", wraplength=s(640), text=tr(
            'Kleine Python-Programme, die sich das Modell geschrieben hat und die du freigegeben hast. Sie bleiben, auch '
            'wenn du den Chat löschst. Neue entstehen im Chat, zum Beispiel mit „Schreib dir dafür ein eigenes Werkzeug“. '
            'Änderungen gelten ab dem nächsten Chat.')).pack(
            anchor="w")
        frame, self.list = app._listbox(body, height=6)
        frame.pack(fill=tk.X, pady=(10, 8))
        self.list.bind("<<ListboxSelect>>", lambda e: self._show())
        self.list.bind("<Delete>", lambda e: self.delete())
        self.about = ttk.Label(body, wraplength=s(640), justify=tk.LEFT)
        self.about.pack(anchor="w")
        row = ttk.Frame(body)
        row.pack(anchor="w", pady=(6, 8))
        self.active, self.free = tk.BooleanVar(master=win), tk.BooleanVar(master=win)
        self.boxes = [ttk.Checkbutton(row, text=text, variable=var, command=self._changed) for text, var in (
            (tr('In neuen Chats verwenden'), self.active), (tr('Ohne Rückfrage ausführen'), self.free))]
        for box in self.boxes:
            box.pack(side=tk.LEFT, padx=(0, 18))
        bottom = ttk.Frame(body)  # vor dem Code gepackt: bleibt beim Verkleinern sichtbar
        bottom.pack(side=tk.BOTTOM, fill=tk.X, pady=(10, 0))
        ttk.Button(bottom, text=tr('Schließen'), command=win.destroy).pack(side=tk.RIGHT)
        self.delete_btn = ttk.Button(bottom, text=tr('Löschen'), command=self.delete, **icons.opts("delete"))
        self.delete_btn.pack(side=tk.LEFT)
        frame, self.code = scrolled(body, wrap=tk.NONE, height=16, width=86, font=(plattform.MONO_FONT, 9), padx=8, pady=6)
        frame.pack(fill=tk.BOTH, expand=True)
        app.theme.register_text(self.code)
        self.fill()
        win.bind("<Escape>", lambda e: win.destroy())
        dialogs.present(win, app.settings_win, focus=self.list)

    def fill(self, name: str | None = None):
        self.items = eigenwerkzeuge.items()
        self.list.delete(0, tk.END)
        for own in self.items:
            self.list.insert(tk.END, own.name + ("" if own.active else "  ·  " + tr('ausgeschaltet')))
        if not self.items:
            self.list.insert(tk.END, tr('(noch keine eigenen Werkzeuge)'))
        else:
            i = next((i for i, own in enumerate(self.items) if own.name == name), 0)
            self.list.selection_set(i)
            self.list.see(i)
        self._show()

    def selected(self) -> eigenwerkzeuge.Own | None:
        sel = self.list.curselection()
        return self.items[sel[0]] if sel and sel[0] < len(self.items) else None

    def _show(self):
        own = self.selected()
        self.about.configure(text=own.description if own else "")
        self.active.set(bool(own and own.active))
        self.free.set(bool(own and not own.ask))
        for w in (*self.boxes, self.delete_btn):
            w.state(["!disabled"] if own else ["disabled"])
        self.code.configure(state=tk.NORMAL)
        self.code.delete("1.0", tk.END)
        self.code.insert("1.0", own.code if own else "")
        self.code.configure(state=tk.DISABLED)

    def _changed(self):
        own = self.selected()
        if own:
            self._try(lambda: eigenwerkzeuge.save(dataclasses.replace(own, active=self.active.get(), ask=not self.free.get())))
            self.fill(own.name)

    def delete(self):
        own = self.selected()
        if own and dialogs.askyesno(tr('Eigenes Werkzeug löschen?'), tr(
                '„{0}“ steht dem Modell dann nicht mehr zur Verfügung. Der Code kommt in den Papierkorb.', own.name),
                parent=self.win):
            self._try(lambda: eigenwerkzeuge.remove(own.name))
            self.fill()

    def _try(self, work):
        try:
            work()
        except Exception as e:  # noqa: BLE001 – Datei gesperrt, Papierkorb voll …
            dialogs.showerror(tr('Eigene Werkzeuge'), error_text(e) or type(e).__name__, parent=self.win)
