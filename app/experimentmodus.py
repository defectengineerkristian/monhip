"""Experimenteller Modus, Oberfläche (Teil von monhip.App): Abschnitt „EXPERIMENTELLER MODUS“ unter dem Experten-Modus
und das Fenster, in dem ein Modell wächst (wachstum.py): Umwelt wählen, zusehen, im Chat ausprobieren."""

import time
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import ttk

import dialogs
import erbgut
import icons
import sdcpp
import wachstum
from backend import find_models, model_name, model_size
from i18n import error_text, tr
from speicher import size_text
from themes import FAMILY
from widgets import Glide, scrolled


def environment_labels() -> dict[str, str]:
    return {"rule": tr('Geheime Regel herausfinden'), "articles": tr('Der, die oder das?'),
            "own": tr('Eigene Beispiele'), "drift": tr('Ohne Auslese – einfach treiben lassen')}


def environment_about(key: str) -> str:
    return {
        "rule": tr('Tiere gehören zu B, Dinge zu A – das verrät dem Modell niemand. Geprüft wird mit Wörtern, die es '
                   'beim Wachsen nie sieht.'),
        "articles": tr('Zu jedem Wort nur den richtigen Artikel nennen. Vor allem kleine Modelle werden darin besser.'),
        "own": tr('Je Zeile ein Beispiel, etwa „Wohin mit der Stromrechnung? Nur ein Wort. => Haus“. Mindestens {0}, '
                  'besser 40 oder mehr; ein Viertel dient nur der Prüfung.', wachstum.MIN_EXAMPLES),
        "drift": tr('Zufällige Mutationen sammeln sich an, nichts wird aussortiert. So siehst du, wie ein Modell nach '
                    'und nach zerfällt.')}[key]


def usual_probe() -> str:
    return tr('Erkläre in zwei Sätzen, was ein Bakterium ist.')


def outcome_text(reason: str) -> str:
    return {"known": tr('Das Modell löst diese Aufgaben schon von Natur aus.'),
            "solved": tr('Geschafft: Das Modell löst alle Übungsaufgaben.'),
            "settled": tr('Ausgewachsen: Auch viele neue Gene machen es nicht mehr besser.'),
            "decayed": tr('Zerfallen: Vom übrigen Wissen ist fast nichts mehr da.')}.get(reason, "")


def percent(share: float) -> str:
    return f"{round(100 * share)} %"


class ExperimentModusMixin:
    """Teil von monhip.App – self ist die App."""

    def _build_experiment_section(self, parent: ttk.Frame):
        box = ttk.Frame(parent, style="Sidebar.TFrame", padding=(8, 4, 2, 8))
        box.pack(side=tk.BOTTOM, fill=tk.X)
        ttk.Label(box, text=tr('EXPERIMENTELLER MODUS'), style="Sidebar.TLabel").pack(anchor="w", pady=(0, 2))
        ttk.Button(box, text=tr('Modell wachsen lassen'), style="Sidebar.TButton", command=self.open_growth,
                   **icons.opts("flask", lower=1)).pack(fill=tk.X, padx=(0, 6))
        self.growth_status = ttk.Label(box, style="SidebarMuted.TLabel", wraplength=round(220 * self.ui_scale))

    def _show_growth_status(self, text: str = ""):
        """Zeile unter dem Knopf, nur solange ein Modell wächst."""
        self.growth_status.configure(text=text)
        if text:
            self.growth_status.pack(anchor="w", padx=(10, 6), pady=(4, 0))
        else:
            self.growth_status.pack_forget()

    def open_growth(self):
        if self.growth_win and self.growth_win.alive():
            self.growth_win.raise_up()
        else:
            self.growth_win = GrowthWindow(self)

    # ---------------------------------------------------------------- Starten und anhalten

    def _growth_problem(self) -> str | None:
        """Warum gerade kein Modell wachsen kann."""
        if self.busy or self.room.ai_busy:
            return tr('Bitte warten, bis die laufende Antwort fertig ist.')
        if self.expert_job:
            return tr('Im Experten-Modus läuft noch eine Auswertung. Bitte warten, bis sie fertig ist, oder sie '
                      'stoppen.')
        if self._loading is not None and not self._loading.is_set():
            return tr('Gerade wird ein Modell geladen. Bitte warten, bis es fertig ist.')
        if self.images.busy:
            return tr('Gerade entsteht ein Bild oder Video. Bitte warten, bis es fertig ist.')
        if not self._selected_server():
            return tr('Dafür fehlt noch llama.cpp – herunterladen kannst du es unter Einstellungen → Modelle.')
        return None

    def start_growth(self, state: dict) -> bool:
        """Lässt eine Kultur (weiter) wachsen; das Modell im Chat macht dafür Platz."""
        problem = self._growth_problem()
        if problem:
            dialogs.showinfo(tr('Experimenteller Modus'), problem)
            return False
        unloading = None
        if self.server.model and self.server.uses_gpu():
            if not dialogs.askyesno(tr('Experimenteller Modus'), tr(
                    'Das Modell „{0}“ wird dafür aus dem Chat entladen. Fortfahren?', model_name(self.server.model))):
                return False
            unloading = self.unload_model()

        def make_room():
            if unloading:
                unloading.join()
            self.images.stop_server()

        def begin(_result, err):
            if self.culture is not culture:
                return
            if err or culture.stop_event.is_set():
                self._growth_event(culture, "fatal" if err else "stopped", err)
            else:
                culture.start()

        culture = wachstum.Culture(state, self._selected_server()["exe"], self.ngl_var.get().strip(),
                                   self.extra_var.get(), lambda text: self.events.put(("log", text)),
                                   lambda kind, data: self.ui(self._growth_event, culture, kind, data))
        self.culture, self._growth_t0, self._after_growth = culture, time.monotonic(), None
        self.station.keep_awake()
        self._growth_event(culture, "loading", None)
        self.background(make_room, begin)
        return True

    def _growth_event(self, culture, kind: str, data):
        """Meldung der Kultur (über self.ui aus ihrem Thread)."""
        if culture is not self.culture:
            return
        done = kind in ("finished", "stopped", "fatal")
        if done:
            self.culture = None
            self.station.keep_awake()
        if self.growth_win and self.growth_win.alive():
            self.growth_win.event(culture.state, kind, data)
        history = culture.state["history"]
        if done:
            self._show_growth_status()
            if kind != "stopped":
                text = error_text(data) if kind == "fatal" else outcome_text(data)
                self.notify_done(tr('Experimenteller Modus'), text, self._growth_t0)
            if kind == "fatal":
                dialogs.showerror(tr('Experimenteller Modus'), error_text(data))
            then, self._after_growth = self._after_growth, None
            if then:
                then()
        elif not history:
            self._show_growth_status(tr('Modell wird geladen …') if kind == "loading" else
                                     tr('Modell wird vermessen …'))
        else:
            last = history[-1]
            self._show_growth_status(tr('Wächst · Generation {0} · {1} richtig', len(history) - 1,
                                        percent(last["test"])))

    def stop_growth(self, then=None):
        """Anhalten; then() folgt, sobald die Grafikkarte frei ist."""
        self._after_growth = then
        self.culture.stop_event.set()
        if self.culture.ident:
            self.culture.stop()

    def growth_in_the_way(self, then) -> bool:
        """Wächst gerade ein Modell? Dann nach Rückfrage anhalten und danach then()."""
        if not self.culture:
            return False
        question = tr('Gerade wächst ein Modell. Soll es dafür angehalten werden? Sein Stand bleibt erhalten.')
        if dialogs.askyesno(tr('Experimenteller Modus'), question):
            if self.culture:
                self.stop_growth(then)
            else:  # während der Frage fertig geworden
                then()
        return True

    # ---------------------------------------------------------------- Im Chat ausprobieren

    def chat_with_grown(self, state: dict):
        """Das gewachsene Modell in den Chat laden (Original plus Adapter), in einem neuen Chat."""
        if self.culture:
            self.stop_growth(lambda: self.chat_with_grown(state))
            return
        problem = self._growth_problem()
        if problem:
            dialogs.showinfo(tr('Experimenteller Modus'), problem)
            return

        def built(path, err):
            if err:
                dialogs.showerror(tr('Experimenteller Modus'), err)
                return
            self.set_mode("chat")
            self.new_chat()
            self.load_model(Path(state["model"]), path)

        self.background(lambda: wachstum.build(state), built)


class GrowthWindow:
    """Kultur anlegen oder auswählen, beim Wachsen zusehen."""

    def __init__(self, app):
        self.app, self.scale = app, app.ui_scale
        self.states, self.state, self.models = [], None, []   # state: gewählte Kultur, None = neue
        self.shown: int | None = None                         # Generation unter dem Mauszeiger
        self._note = ""                                       # wie das Wachsen zuletzt endete
        win = self.win = dialogs.window(tr('Experimenteller Modus'), app.root, resizable=True)
        body = ttk.Frame(win, padding=self._s(16))
        body.pack(fill=tk.BOTH, expand=True)
        self.wrap = self._s(720)
        ttk.Label(body, text=tr('Modell wachsen lassen'), style="Title.TLabel").pack(anchor="w")
        about = tr('In jeder Generation entstehen kleine zufällige Veränderungen im Modell. Behalten wird nur, was die '
                   'Aufgaben besser löst und dem übrigen Wissen nicht schadet. Die Modelldatei selbst bleibt '
                   'unberührt. Am besten gelingt das mit kleinen Modellen, die ganz auf die Grafikkarte passen; große '
                   'MoE-Modelle wie Qwen4 lernen so kaum etwas dazu.')
        ttk.Label(body, style="Muted.TLabel", wraplength=self.wrap, justify=tk.LEFT, text=about).pack(
            anchor="w", pady=(self._s(4), self._s(10)))
        self._build_choice(body)
        self._build_buttons(body)
        self._build_progress(body)
        self._build_view(body)
        win.bind("<Escape>", lambda e: win.destroy())
        self._load(app.culture.state["id"] if app.culture else None)
        height = min(self._s(730), win.winfo_screenheight() - self._s(90))
        dialogs.present(win, app.root, size=(self._s(760), height))
        app.background(self._find_models, self._show_models)

    def _s(self, v: float) -> int:
        return round(v * self.scale)

    def alive(self) -> bool:
        return bool(self.win.winfo_exists())

    def raise_up(self):
        self.win.deiconify()
        self.win.lift()

    # ---------------------------------------------------------------- Aufbau

    def _build_choice(self, body: ttk.Frame):
        """Oben: welche Kultur, bei einer neuen Modell und Umwelt."""
        form = self.form = ttk.Frame(body)
        form.pack(fill=tk.X)
        form.columnconfigure(1, weight=1)
        pad = {"pady": self._s(3), "sticky": "ew"}

        def row(nr: int, caption: str, **kw) -> tuple[ttk.Label, ttk.Combobox]:
            label = ttk.Label(form, text=caption)
            label.grid(row=nr, column=0, sticky="w", padx=(0, self._s(10)))
            combo = ttk.Combobox(form, state="readonly", **kw)
            self.app.theme.register_combo(combo)
            combo.grid(row=nr, column=1, **pad)
            return label, combo

        _label, self.culture_box = row(0, tr('Kultur'))
        self.culture_box.bind("<<ComboboxSelected>>", lambda e: self._choose(self.culture_box.current()))
        self.delete_btn = ttk.Button(form, style="Tool.TButton", command=self._delete,
                                     **icons.only("delete", label=tr('Löschen')))
        self.delete_btn.grid(row=0, column=2, padx=(self._s(6), 0))
        self.model_label, self.model_box = row(1, tr('Modell'))
        self.environment_label, self.environment_box = row(2, tr('Umwelt'))
        self.environment_box.configure(values=list(environment_labels().values()))
        self.environment_box.current(0)
        self.environment_box.bind("<<ComboboxSelected>>", lambda e: self._show_choice())
        self.about = ttk.Label(form, style="Muted.TLabel", wraplength=self.wrap, justify=tk.LEFT)
        self.about.grid(row=3, column=0, columnspan=3, sticky="w", pady=(self._s(2), 0))
        self.examples_frame, self.examples = scrolled(form, wrap=tk.WORD, height=6, font=(FAMILY, 10), padx=8, pady=6)
        self.app.theme.register_text(self.examples)
        self.examples_frame.grid(row=4, column=0, columnspan=3, **pad)
        self.probe_label = ttk.Label(form, text=tr('Testfrage'))
        self.probe_label.grid(row=5, column=0, sticky="w", padx=(0, self._s(10)))
        self.probe = ttk.Entry(form)
        self.probe.insert(0, usual_probe())
        self.probe.grid(row=5, column=1, columnspan=2, **pad)

    def _build_buttons(self, body: ttk.Frame):
        row = ttk.Frame(body)
        row.pack(side=tk.BOTTOM, fill=tk.X, pady=(self._s(12), 0))
        self.go = ttk.Button(row, style="Accent.TButton", command=self._start_or_stop)
        self.go.pack(side=tk.LEFT)
        self.try_btn = ttk.Button(row, text=tr('Im Chat ausprobieren'), command=self._try)
        self.try_btn.pack(side=tk.LEFT, padx=(self._s(8), 0))
        ttk.Button(row, text=tr('Schließen'), command=self.win.destroy).pack(side=tk.RIGHT)

    def _build_progress(self, body: ttk.Frame):
        box = ttk.Frame(body)
        box.pack(side=tk.BOTTOM, fill=tk.X, pady=(self._s(8), 0))
        self.status = ttk.Label(box, style="Muted.TLabel", wraplength=self.wrap, justify=tk.LEFT)
        self.status.pack(anchor="w")
        self.bar = ttk.Progressbar(box, maximum=100)  # nur zu sehen, solange etwas wächst
        self.glide = Glide(self.bar)

    def _build_view(self, body: ttk.Frame):
        """Kurve über die Generationen, darunter die Antworten."""
        self.legend = tk.Text(body, height=1, font=(FAMILY, 9), cursor="arrow", takefocus=False, padx=0, pady=2)
        self.app.theme.register_text(self.legend, role="plain")
        self.legend.pack(fill=tk.X, pady=(self._s(10), 0))
        self.canvas = tk.Canvas(body, height=self._s(170), highlightthickness=0, borderwidth=0)
        self.canvas.pack(fill=tk.X)
        self.canvas.bind("<Configure>", lambda e: self._draw())
        self.canvas.bind("<Motion>", self._point)
        self.canvas.bind("<Leave>", lambda e: self._show_generation(None))
        frame, self.answers = scrolled(body, wrap=tk.WORD, height=6, font=(FAMILY, 9), padx=10, pady=6,
                                       state=tk.DISABLED)
        self.app.theme.register_text(self.answers)
        frame.pack(fill=tk.BOTH, expand=True, pady=(self._s(8), 0))

    # ---------------------------------------------------------------- Auswahl

    def _find_models(self) -> list[Path]:
        """Modelle zum Wachsen: die des Chats und Sprachmodelle, die zu Bildmodellen gehören; die kleinsten zuerst."""
        found = list(self.app.models)
        for path in find_models([str(sdcpp.MODEL_DIR)]) if sdcpp.MODEL_DIR.is_dir() else ():
            try:
                if path not in found and "tokenizer.chat_template" in erbgut.read_head(path)[0]:
                    found.append(path)
            except (OSError, ValueError, KeyError):
                continue
        return sorted(found, key=model_size)

    def _show_models(self, models, _err):
        if self.alive():
            self.models = models or []
            self.model_box.configure(values=[f"{model_name(p)}  ({size_text(model_size(p))})" for p in self.models])
            if self.models and self.model_box.current() < 0:
                self.model_box.current(0)

    def _load(self, wanted: str | None, note: str = ""):
        """Liste der Kulturen neu lesen und eine davon zeigen."""
        running = self.app.culture.state if self.app.culture else None
        self.states = [running if running and s["id"] == running["id"] else s for s in wachstum.listing()]
        if running and running not in self.states:
            self.states.insert(0, running)
        names = environment_labels()
        self.culture_box.configure(values=[tr('Neue Kultur')] + [
            f"{names.get(s['environment'], '?')}  ·  {model_name(Path(s['model']))}  ·  "
            f"{datetime.fromisoformat(s['created']):%d.%m.%Y, %H:%M}" for s in self.states])
        ids = [s["id"] for s in self.states]
        self._choose(ids.index(wanted) + 1 if wanted in ids else 0, note)

    def _choose(self, index: int, note: str = ""):
        self.state = self.states[index - 1] if index > 0 else None
        self.culture_box.current(max(0, index))
        self.shown, self._note = None, note
        self._show_choice()
        self._refresh()

    def _environment(self) -> str:
        if self.state:
            return self.state["environment"]
        return wachstum.ENVIRONMENTS[max(0, self.environment_box.current())]

    def _show_choice(self):
        """Nur zeigen, was zur Auswahl gehört."""
        new, key = self.state is None, self._environment()
        for widget, wanted in ((self.model_label, new), (self.model_box, new), (self.environment_label, new),
                               (self.environment_box, new), (self.examples_frame, new and key == "own"),
                               (self.probe_label, new and key == "drift"), (self.probe, new and key == "drift")):
            widget.grid() if wanted else widget.grid_remove()
        self.about.configure(text=environment_about(key) if new or key != "own" else tr(
            '{0} eigene Beispiele, ein Viertel dient nur der Prüfung.', len(self.state["examples"])))

    def _new_state(self) -> dict | None:
        key, examples = self._environment(), []
        if self.model_box.current() < 0:
            problem = tr('Bitte zuerst ein Modell auswählen.')
        elif key == "own":
            examples = wachstum.parse_examples(self.examples.get("1.0", tk.END))
            problem = "" if len(examples) >= wachstum.MIN_EXAMPLES and len({a for _q, a in examples}) > 1 else tr(
                'Bitte mindestens {0} Beispiele mit verschiedenen Antworten eintragen, je Zeile „Frage => Antwort“.',
                wachstum.MIN_EXAMPLES)
        else:
            problem = ""
        if problem:
            dialogs.showinfo(tr('Experimenteller Modus'), problem, parent=self.win)
            return None
        return wachstum.new_state(self.models[self.model_box.current()], key, examples,
                                  self.probe.get().strip() or usual_probe())

    # ---------------------------------------------------------------- Knöpfe

    def _start_or_stop(self):
        if self.app.culture:
            self.status.configure(text=tr('Wird angehalten …'))
            self.go.configure(state=tk.DISABLED)
            self.app.stop_growth()
            return
        state = self.state or self._new_state()
        if state and self.app.start_growth(state):
            self._load(state["id"])

    def _try(self):
        self.app.chat_with_grown(self.state)
        self.win.destroy()

    def _delete(self):
        if dialogs.askyesno(tr('Kultur löschen'), tr('Diese Kultur in den Papierkorb verschieben? Das Modell selbst '
                                                     'bleibt, wie es ist.'), parent=self.win):
            try:
                wachstum.delete(self.state)
            except OSError as e:
                dialogs.showerror(tr('Kultur löschen'), error_text(e), parent=self.win)
            self._load(None)

    # ---------------------------------------------------------------- Anzeige

    def event(self, state: dict, kind: str, data):
        """Meldung der wachsenden Kultur."""
        if kind in ("loading", "measuring"):
            self._progress(tr('Modell wird geladen …') if kind == "loading" else tr('Modell wird vermessen …'), 0)
        elif kind == "trial":
            self._progress(tr('Generation {0} entsteht: Mutation {1} von {2}', len(state["history"]), *data),
                           100 * data[0] / data[1])
        elif kind == "generation":
            self._refresh()
            lost = 1 - state["history"][-1]["general"] if state["environment"] == "drift" else 0
            self._progress(tr('Generation {0} entsteht …', len(state["history"])), 100 * lost)
        else:
            note = error_text(data) if kind == "fatal" else ""
            if kind == "stopped" and state["history"]:
                note = tr('Angehalten. Es kann jederzeit weiter wachsen.')
            self._load(state["id"] if state["history"] else None, note)

    def _progress(self, text: str, value: float):
        self.status.configure(text=text)
        self.glide.set(value)

    def _refresh(self):
        """Knöpfe, Kurve und Antworten auf den Stand der gewählten Kultur bringen."""
        running, state = bool(self.app.culture), self.state
        grown = bool(state and state["history"] and wachstum.active_genes(state))
        self.go.configure(state=tk.NORMAL, text=tr('Anhalten') if running else tr('Weiter wachsen lassen') if grown else
                          tr('Wachsen lassen'))
        self.try_btn.configure(state=tk.NORMAL if grown else tk.DISABLED)
        self.delete_btn.configure(state=tk.NORMAL if state and not running else tk.DISABLED)
        self.culture_box.configure(state=tk.DISABLED if running else "readonly")
        if running:
            self.bar.pack(fill=tk.X, pady=(self._s(4), 0))
        else:
            self.bar.pack_forget()
            done = outcome_text(state["ended"]) if state else ""
            minutes = tr('Bisher {0} Minuten gewachsen.', max(1, round(state["seconds"] / 60))) if grown else ""
            self._progress("  ".join(x for x in (self._note, done, minutes) if x), 0)
        self._draw()
        self._show_generation(self.shown)

    def refresh_theme(self):
        self._draw()
        self._show_generation(self.shown)

    def _series(self) -> list[tuple[str, str, str]]:
        """[(Schlüssel, Name, Farbe)] – die wichtigste Kurve zuletzt, damit sie oben liegt."""
        chat = self.app.theme.pal["chat"]
        if self._environment() == "drift":
            return [("general", tr('unverändertes Wissen'), chat["people"][0])]
        return [("general", tr('übriges Wissen'), chat["muted"]), ("learn", tr('Übungsaufgaben'), chat["people"][2]),
                ("test", tr('neue Aufgaben'), chat["people"][0])]

    def _history(self) -> list[dict]:
        return self.state["history"] if self.state else []

    def _place(self, generation: int, share: float) -> tuple[float, float]:
        """Punkt auf der Leinwand."""
        left, right, top, bottom = self._s(44), self._s(12), self._s(10), self._s(22)
        width, height = self.canvas.winfo_width() - left - right, self.canvas.winfo_height() - top - bottom
        return left + width * generation / max(8, len(self._history()) - 1), top + height * (1 - share)

    def _draw(self):
        c, pal, history = self.canvas, self.app.theme.pal, self._history()
        c.delete("all")
        c.configure(background=pal["bg"])
        muted, font = pal["muted"], (FAMILY, 8)
        last = max(8, len(history) - 1)
        for share in (0, 0.5, 1):
            x, y = self._place(0, share)
            c.create_line(x, y, self._place(last, share)[0], y, fill=pal["border"])
            c.create_text(x - self._s(8), y, text=percent(share), anchor="e", fill=muted, font=font)
        step = next(s for s in (1, 2, 5, 10, 20, 50, 100, 1000) if last / s <= 12)
        for generation in range(0, last + 1, step):
            x, y = self._place(generation, 0)
            c.create_text(x, y + self._s(5), text=str(generation), anchor="n", fill=muted, font=font)
        width = max(2, self._s(2))
        for key, _name, color in self._series():
            points = [self._place(i, entry[key]) for i, entry in enumerate(history)]
            if len(points) > 1:
                c.create_line(*points, fill=color, width=width, capstyle=tk.ROUND, joinstyle=tk.ROUND)
            if points:
                self._dot(*points[-1], color)
        self._mark()

    def _dot(self, x: float, y: float, color: str, tag: str = ""):
        r = self._s(4)
        self.canvas.create_oval(x - r, y - r, x + r, y + r, fill=color, outline=self.app.theme.pal["bg"],
                                width=max(1, self._s(2)), tags=tag)

    def _mark(self):
        """Senkrechte Linie und Punkte bei der Generation unter dem Mauszeiger."""
        self.canvas.delete("mark")
        if self.shown is None or self.shown >= len(self._history()):
            return
        x = self._place(self.shown, 0)[0]
        self.canvas.create_line(x, self._place(0, 1)[1], x, self._place(0, 0)[1], fill=self.app.theme.pal["muted"],
                                tags="mark")
        for key, _name, color in self._series():
            self._dot(*self._place(self.shown, self._history()[self.shown][key]), color, "mark")

    def _point(self, e):
        history = self._history()
        if history:
            first, width = self._place(0, 0)[0], self._place(1, 0)[0] - self._place(0, 0)[0]
            self._show_generation(max(0, min(len(history) - 1, round((e.x - first) / width))))

    def _show_generation(self, generation: int | None):
        """Werte über der Kurve und die Antworten dieser Generation (ohne Auswahl: der neuesten)."""
        history, chat = self._history(), self.app.theme.pal["chat"]
        self.shown = generation
        self._mark()
        at = len(history) - 1 if generation is None else generation
        self.legend.configure(state=tk.NORMAL)
        self.legend.delete("1.0", tk.END)
        if history:
            self.legend.insert(tk.END, tr('Generation {0}', at) + "     ")
        for key, name, color in reversed(self._series()):
            self.legend.tag_configure(key, foreground=color)
            self.legend.insert(tk.END, "● ", key, name + (f" {percent(history[at][key])}" if history else "") + "     ")
        self.legend.configure(state=tk.DISABLED)
        self._show_answers(at, chat)

    def _show_answers(self, generation: int, chat: dict):
        t, state = self.answers, self.state
        t.configure(state=tk.NORMAL)
        t.delete("1.0", tk.END)
        t.tag_configure("head", foreground=chat["muted"])
        for tag in ("ok", "error"):
            t.tag_configure(tag, foreground=chat[tag])
        if state and state["environment"] == "drift" and state["history"]:
            history = state["history"]
            t.insert(tk.END, state["probe"] + "\n", "head")
            for name, entry in ((tr('Original'), history[0]), (tr('Generation {0}', generation), history[generation])):
                t.insert(tk.END, name + ": ", "head", (entry.get("text") or "–") + "\n")
        elif state and state["samples"]:
            t.configure(tabs=(self._s(430), self._s(500), self._s(600)))
            heads = tr('Nie gesehene Aufgabe'), tr('richtig'), tr('Original'), tr('gewachsen')
            t.insert(tk.END, "\t".join(heads) + "\n", "head")
            for question, answer, before, now in state["samples"]:
                question = " ".join(question.split())
                t.insert(tk.END, (question if len(question) < 72 else question[:70] + "…") + f"\t{answer[:12]}")
                for said in (before, now):
                    right = said.strip().rstrip(".").lower() == answer.strip().rstrip(".").lower()
                    short = " ".join(said.split())[:14] + (" ✓" if right else " ✗") if said else "–"
                    t.insert(tk.END, "\t" + short, "ok" if right else "error" if said else "head")
                t.insert(tk.END, "\n")
        else:
            t.insert(tk.END, tr('Hier siehst du dann, wie das Modell vor und nach dem Wachsen antwortet.'), "head")
        t.configure(state=tk.DISABLED)
