"""Rückfrage des Modells mitten in der Arbeit (Werkzeug nutzer_fragen): Frage und fertige Antworten stehen über der
Eingabe. Beantwortet wird sie mit einem Klick oder mit eigenem Text in der Eingabe."""

import threading
import tkinter as tk
from tkinter import ttk

from i18n import tr


class Question:
    """ask() kommt aus dem Agenten-Thread, alles andere aus dem Tk-Thread."""

    def __init__(self, app, parent):
        self.app = app
        self._job: tuple[threading.Event, dict] | None = None  # die offene Frage
        self._buttons: list[ttk.Button] = []
        self._wrap = 0
        s = self._s = lambda v: round(v * app.ui_scale)
        self.bar = ttk.Frame(parent, style="Composer.TFrame", padding=(s(16), s(12), s(16), s(12)))
        self.text = ttk.Label(self.bar, style="Question.TLabel", justify=tk.LEFT)
        self.text.pack(fill=tk.X)
        self.hint = ttk.Label(self.bar, style="QuestionHint.TLabel",
                              text=tr('Oder schreib unten eine eigene Antwort und drück Enter.'))
        self.bar.bind("<Configure>", lambda e: self._fit(e.width))

    @property
    def open(self) -> bool:
        return self._job is not None

    def ask(self, question: str, answers: list[str], stop: threading.Event | None) -> str | None:
        """Wartet auf die Antwort; None nach „Stopp“."""
        done, box = threading.Event(), {}
        self.app.events.put(("question", (question, answers, done, box)))
        while not done.wait(0.1):
            if stop is not None and stop.is_set():
                self.app.ui(self._drop, done)
                return None
        return box["answer"]

    def show(self, question: str, answers: list[str], done: threading.Event, box: dict):
        if self.app.stop_event.is_set():
            return
        self.close()
        self._job = (done, box)
        self.text.configure(text=question)
        for answer in answers:
            b = ttk.Button(self.bar, text=answer, style="Answer.TButton", command=lambda a=answer: self.answer(a))
            b.bind("<Return>", lambda e: e.widget.invoke())
            b.pack(fill=tk.X, pady=(self._s(8 if not self._buttons else 6), 0))
            self._buttons.append(b)
        self.hint.pack(anchor="w", pady=(self._s(8), 0))
        self.place()
        self.app.notify_done(tr('Monhip hat eine Frage'), question)

    def place(self):
        """Nur im Chat sichtbar, direkt über Eingabe und Anhängen."""
        if not self.open or self.app.mode != "chat":
            self.bar.pack_forget()
            return
        below = self.app.attach_bar if self.app.attach_bar.winfo_manager() else self.app._inp_frame
        self.bar.pack(side=tk.BOTTOM, fill=tk.X, after=below, pady=(self._s(6), self._s(8)))
        self.app.layout.align(self.app.main_content.winfo_width())

    def answer(self, text: str):
        done, box = self._job
        box["answer"] = text
        self.close()
        done.set()
        self.app.input.focus_set()

    def close(self):
        if not self.open:
            return
        self._job = None
        self.bar.pack_forget()
        self.hint.pack_forget()
        for b in self._buttons:
            b.destroy()
        self._buttons.clear()
        self.app.refresh_send()

    def _drop(self, done: threading.Event):
        """Nach „Stopp“ – nur, wenn inzwischen keine andere Frage offen ist."""
        if self._job and self._job[0] is done:
            self.close()

    def _fit(self, width: int):
        wrap = max(self._s(160), width - self._s(64))
        if wrap != self._wrap:
            self._wrap = wrap
            self.text.configure(wraplength=wrap)
            ttk.Style().configure("Answer.TButton", wraplength=wrap)  # der Knopf selbst kennt die Option nicht
