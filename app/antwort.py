"""Antwort-Ablauf im Chat (Teil von monhip.App): Nachricht senden, Werkzeuge und Kontext vorbereiten, die Antwort im
Hintergrund holen und ihren Text-Strom gleichmäßig in den Chat schreiben."""

import os
import tempfile
import threading
import time
import tkinter as tk
from datetime import datetime
from pathlib import Path

import browser
import chats
import context
import denkstufen
import dialogs
import eigenwerkzeuge
import experte
import grafiken
import images
import rechenstand
import sdcpp
import web
from agent import Agent, run_conversation
from backend import chat_turn, end_thinking, model_name, thinking_title
from context import TIME_FMT, TIME_NOTE, tool_budget, with_time
from fehler import ToolError
from i18n import error_text, number, tr
from konfig import DEFAULTS
from werkzeugtexte import describe_call, format_args, off_hint, result_ok
from widgets import precise_timer

THINK_SETTLE_MS = 700  # so lange steht der Denkregler still, bevor das Modell neu einliest
SAVE_EVERY = 60  # Sekunden: so oft wird der Chat während einer langen Antwort gespeichert
MAX_TITLES = 40  # so viele Denkprozesse einer Antwort bekommen Überschriften – sonst rechnet das Modell minutenlang


def whole_steps(messages: list) -> list:
    """Ohne einen Schritt am Ende, dessen Ergebnisse noch ausstehen."""
    last = max((i for i, m in enumerate(messages) if m.get("role") == "assistant"), default=None)
    if last is not None and len(messages) - last <= len(messages[last].get("tool_calls") or []):
        return messages[:last]
    return messages


class AntwortMixin:
    """Teil von monhip.App – self ist die App."""

    def _api_message(self, m: dict) -> dict:
        """Nachricht für den Server: Nutzernachrichten mit ihrer festen Uhrzeit, gespeicherte Bilder als `_image_files`
        (ohne Bildverständnis nur ein Hinweis)."""
        m = with_time(m)
        rels = m.get("_images")
        if not rels:
            return m
        files, missing = [], []
        for rel in rels:
            p = chats.image_path(rel)
            if self.server.vision and p.is_file():
                files.append(str(p))
            else:
                missing.append(p.name.split("-", 1)[-1])
        text = m.get("content") or ""
        if missing:
            note = "[Hier war ein Bild, das gerade nicht verfügbar ist: " + ", ".join(missing) + "]"
            text = f"{text}\n\n{note}" if text else note
        return {**m, "content": text, "_image_files": files}

    def _compose_message(self, text: str, docs: list) -> tuple[str, list[dict]]:
        """Nachricht ans Modell: Text + Dokumente, zusammen höchstens etwa 60 % des Kontexts."""
        if not docs:
            return text, []
        per_doc = max(4000, int(self._ctx_value() * 0.6 * 3) // len(docs))
        parts, meta = ([text] if text else []), []
        for doc in docs:
            body, note = doc.text, ""
            if len(body) > per_doc:
                body = body[:per_doc]
                note = (f"\n[… gekürzt: nur die ersten {per_doc} von {len(doc.text)} Zeichen passen in den "
                        "Kontext]")
            parts.append(f'<dokument name="{doc.name}" art="{doc.kind}">\n{body}{note}\n</dokument>')
            meta.append({"name": doc.name, "info": doc.info + (" · gekürzt" if note else ""), "path": str(doc.path)})
        return "\n\n".join(parts), meta

    def _on_enter(self, e):
        if e.state & 0x0001:  # Shift
            return None
        self.send()
        return "break"

    def _stop_shown(self) -> bool:
        """Hält der runde Knopf gerade die Antwort an? Bei einer Rückfrage schickt er eigenen Text ab."""
        return self.busy and self.mode == "chat" and not (self.question.open and self.input.get("1.0", tk.END).strip())

    def refresh_send(self):
        self._send_label(self._stop_shown())

    def _send_or_stop(self):
        if self._stop_shown():
            self.stop_event.set()
        else:
            self.send()

    def _set_busy(self, busy: bool):
        if busy != self.busy:  # fürs gleichmäßige „Tippen“
            precise_timer(busy)
        self.busy = busy
        if self.mode == "chat":  # im Raum bleibt der Knopf „Senden“
            self._send_label(busy)

    def _send_label(self, stop: bool):
        label = tr('Stopp') if stop else tr('Senden')
        self.send_btn.configure(text=label, image=self.layout.round_image("stop" if stop else "send"), compound="image")

    def send(self):
        if self.busy and self.mode == "chat" and not self.question.open:
            return
        if self.recorder.active or self._transcribing:  # erst die letzten Wörter, dann geht es von selbst weiter
            self._send_spoken = self._place()
            if self.recorder.active:
                self.toggle_dictation()
            return
        text = self.input.get("1.0", tk.END).strip()
        if self.busy and self.mode == "chat":
            if text:
                self.input.delete("1.0", tk.END)
                self.question.answer(text)
            return
        if any(a["status"] == "loading" for a in self.attachments):
            dialogs.showinfo("Monhip", tr('Die angehängten Dokumente werden noch gelesen – einen Moment bitte.'))
            return
        docs = [a["doc"] for a in self.attachments if a["status"] == "ok"]
        if not text and not docs:
            return
        pics = [d for d in docs if d.image]
        quote = self.quote if text else None
        if self.mode == "room":  # Text und lesbare Dokumente an die KIs, jede Datei zum Herunterladen
            content, _meta = self._compose_message(text, [d for d in docs if not d.image and not d.share_only])
            notes = [f"[{'Bild' if d.image else 'Datei'} geteilt: {d.name}]" for d in docs if d.image or d.share_only]
            content = "\n\n".join(p for p in (content, "\n".join(notes)) if p)
            shares = [{"path": str(d.path), "name": d.name, "info": d.info, "image": bool(d.image)} for d in docs]
            if self.room.send(text, self._with_quote(quote, content), shares):
                self.input.delete("1.0", tk.END)
                self._clear_compose()
            return
        only_shared = [d.name for d in docs if d.share_only]
        if only_shared:
            dialogs.showinfo("Monhip", "„" + "“, „".join(only_shared) + tr(
                '“ kann das Modell nicht lesen – solche Dateien lassen sich nur in Teamwork teilen. Bitte entfernen'
                ' (✕).'))
            return
        if pics and self.server.model and not self.server.vision:
            dialogs.showinfo("Monhip", tr(
                'Das geladene Modell kann keine Bilder ansehen. Dafür muss neben dem Modell eine mmproj-Datei '
                'liegen und unter Einstellungen → Modelle „Bildverständnis laden“ eingeschaltet sein – dann das '
                'Modell neu laden.'))
            return
        prepared = self._prepare_turn()
        if not prepared:
            return

        if self.chat_data is None:
            self.chat_data = chats.new_chat()
            self.chat_data["title"] = chats.make_title(text or docs[0].name)
            self._set_title(self.chat_data["title"])

        try:  # Bilder zum Chat kopieren: sie gehen auch später noch ans Modell
            rels = [chats.store_image(self.chat_data["id"], d.shown or d.path, d.thumb) for d in pics]
        except OSError as e:
            dialogs.showerror("Monhip", tr('Bild konnte nicht gespeichert werden: {0}', e))
            return
        self.input.delete("1.0", tk.END)
        content, files_meta = self._compose_message(text, [d for d in docs if not d.image])
        files_meta += [{"name": d.name, "info": d.info, "image": rel} for d, rel in zip(pics, rels)]
        self._clear_compose()
        self.view.user(text, self._display_files(files_meta), quote, self._msg_actions(len(self.history)))
        msg = {"role": "user", "content": self._with_quote(quote, content), "_time": datetime.now().strftime(TIME_FMT)}
        if docs or quote:  # für die Anzeige statt des ganzen Modelltexts
            msg["_text"] = text
        if docs:
            msg["_files"] = files_meta
        if quote:
            msg["_quote"] = quote
        if rels:
            msg["_images"] = rels
        self.history.append(msg)
        self._save_chat()
        self._launch_turn(*prepared)

    def _prepare_turn(self):
        """(params, agent) für eine Antwort oder None, wenn gerade keine geht."""
        if not self.server.is_running() or not self.server.model:
            dialogs.showinfo("Monhip", tr('Bitte zuerst oben rechts ein Modell laden.'))
            return None
        try:
            params = self.sampling()
        except ValueError:
            dialogs.showerror("Monhip", tr('Temperatur, Max. Tokens oder Presence Penalty ungültig (Einstellungen → '
                                           'Modelle).'))
            return None

        if (self.agent_var.get() or self.cmd_var.get()):
            try:
                Path(self.ws_var.get()).mkdir(parents=True, exist_ok=True)
            except OSError as e:
                dialogs.showerror("Monhip", tr('Arbeitsordner nicht verfügbar: {0}', e))
                return None
        return params, self._make_agent()

    def sampling(self) -> dict:
        """Einstellungen für jede Antwort (Chat und Teamwork); ValueError bei Tippfehlern."""
        params = {"temperature": float(self.temp_var.get().replace(",", ".")), "max_tokens": int(self.maxtok_var.get())}
        presence = float(self.presence_var.get().replace(",", ".") or 0)
        if presence:
            params["presence_penalty"] = presence
        return {**params, **denkstufen.params(self._think_level(), params["max_tokens"])}

    # ---------------------------------------------------------------- Denkregler

    def _think_level(self) -> str:
        return denkstufen.chosen(self.cfg, self.server.thinking)

    def set_think_level(self, level: str):
        """Regler bewegt: gilt ab der nächsten Antwort."""
        if level not in self.server.thinking.levels:  # das Modell ist gerade entladen, z. B. für ein Bild
            return
        denkstufen.remember(self.cfg, self.server.thinking, level)
        self.save_config()
        self._show_think()
        self._ahead = None
        self._ahead_stop.set()
        if self._think_job:
            self.root.after_cancel(self._think_job)
        self._think_job = self.root.after(THINK_SETTLE_MS, self._think_settled)

    def _think_settled(self):
        """Der Regler steht: schon mit der neuen Stufe einlesen, damit die nächste Antwort nicht darauf wartet."""
        self._think_job = None
        if self.busy or self.room.ai_busy or self.expert_job or not self.server.is_running():
            return
        if self.server.thinking.own and not self.history:
            self._start_saved = False
            self._kv_enter(loaded=True)  # den Anfang mit dieser Stufe gibt es vielleicht schon
        self.read_ahead()

    def _make_agent(self) -> Agent | None:
        """Werkzeuge nach den aktuellen Einstellungen."""
        files, commands, web_access = self.agent_var.get(), self.cmd_var.get(), self.web_var.get()
        mem, rem = self.memory_var.get(), self.reminder_var.get()
        shots = self.screen_var.get() and self.server.vision
        control = self.control_var.get() and self.server.vision
        expert = (self.chat_data or {}).get("experte")
        library = experte.Library(Path(expert["quelle"])) if expert else None
        net = self.group_vars["network"].get()  # diese drei nur im Chat, nicht im Teamwork
        dev = self.group_vars["devices"].get()
        sysinfo = self.group_vars["system"].get()
        side = browser.available()
        usable = side and (browser.CAN_TOR or not web.tor_enabled())  # nie an Tor vorbei
        chat = self.chat_data if self.history else None  # ein Chat behält die eigenen Werkzeuge, mit denen er begann
        own = commands and self.group_vars["own"].get() and eigenwerkzeuge.active(
            chat.get("eigene_werkzeuge", []) if chat else None)
        if not (files or commands or web_access or mem or rem or shots or control or library or net or dev or sysinfo):
            return None
        return Agent(self._confirm_from_worker, files=files, commands=commands, workspace=self.ws_var.get(),
                     folders=self.extra_folders, confirm_actions=self.confirm_var.get(),
                     web_access=web_access, memory=mem, reminders=rem,
                     vision=self.server.vision, screenshot=self._screenshot_from_worker if shots else None,
                     expert=library, expert_start=self._expert_from_worker, git=self.git_var.get(),
                     groups={g: v.get() for g, v in self.group_vars.items()}, control=control,
                     browser=self.browser_tools if web_access and usable else None,
                     browser_only=self.web_browser_var.get(), browser_tor=side and not usable,
                     audiobook=files, network=net, paint=files and sdcpp.ready(self.images.model_key()),
                     devices=dev, system_info=sysinfo, attached=self._attached_files, ask_user=self.question.ask,
                     own=own, approve=lambda title, text: self._confirm_from_worker(title, text, release=True),
                     author=model_name(self.server.model) if self.server.model else "")

    def _graphics_job(self, window, url: dict):
        """Werkzeug grafiken_erstellen (Thread der Antwort): nachfragen und malen lassen. Reicht der Grafikspeicher
        nicht für beide Modelle, ist das Sprachmodell so lange entladen."""
        chat_id, stop, key = self.chat_data["id"], self.stop_event, self.images.model_key()
        keep, earlier = chat_id if self.kv_var.get() else "", self.graphic_figures.setdefault(chat_id, set())
        put = lambda text: self.events.put(("progress", text))  # noqa: E731
        texts = {"save": tr('Sichere den Stand des Chats …'), "load": tr('Lade das Bildmodell …'),
                 "unload": tr('Entlade das Sprachmodell für die Grafiken …'),
                 "reload": tr('Lade das Sprachmodell wieder …')}

        def run(orders: list, style: str, ok, backup) -> tuple[str, Path | None, list[dict]]:
            total, begun, painter = len(orders), [], sdcpp.spec(key)["name"]
            question = [tr('{0} Grafiken mit {1}', total, painter) if total > 1 else tr('Eine Grafik mit {0}', painter)]
            try:
                folder = Path(os.path.commonpath([o.target.parent for o in orders]))
                question[0] += "\n" + tr('Ordner: {0}', folder)
            except ValueError:  # auf mehreren Laufwerken
                folder = None
            if self.images.needs_swap(key):
                question.append(tr('Das Sprachmodell wird dafür kurz entladen und danach wieder geladen.'))
            if style:
                question.append(tr('Stil: {0}', style))
            for o in orders:
                name = o.target.relative_to(folder).as_posix() if folder else str(o.target)
                question.append(name + (f" ({tr('wird ersetzt')})" if o.target.exists() else "") + "\n" + o.text)
            if not ok(tr('Grafiken erstellen?'), "\n\n".join(question)):
                return "Vom Nutzer abgelehnt.", None, []
            backup(*(o.target for o in orders))

            def progress(i, order):
                begun.append(time.monotonic())
                left = (begun[-1] - begun[0]) / i * (total - i) if i else 0
                put(tr('Male Grafik {0} von {1}: {2}', i + 1, total, order.target.name)
                    + (tr(' · noch ca. {0} Min.', round(left / 60)) if left >= 45 else ""))

            def phase(name):
                if name in texts:
                    put(texts[name])

            try:
                res = self.images.ai_graphics(orders, style, stop, phase, progress, keep, earlier)
            except sdcpp.Cancelled:
                return "Abgebrochen.", None, []
            except (RuntimeError, OSError, ValueError) as e:
                raise ToolError(str(e)) from None
            finally:
                url["base"] = window.base_url = self.server.base_url
            earlier.update(grafiken.figures(orders))
            text = grafiken.report(orders, res["failure"], self.server.vision)
            if res["reload_error"]:
                text += f"\nDas Sprachmodell ließ sich danach nicht wieder laden: {res['reload_error']}"
            if not res["items"] and not stop.is_set():
                raise ToolError(text)
            overview = grafiken.sheet(orders, images.stamped("Grafiken")) if self.server.vision else None
            return text, overview, self._graphic_cards(chat_id, res["items"])

        return run

    def _graphic_cards(self, chat_id: str, orders: list) -> list[dict]:
        """Kärtchen mit kleiner Vorschau, die beim Chat gespeichert ist."""
        px, cards = round(120 * self.ui_scale), []
        images.TEMP_DIR.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="vorschau-", dir=images.TEMP_DIR) as folder:
            for o in orders:
                small = Path(folder) / f"{o.target.stem}.png"
                images.convert(o.target, small, px * 3 // 2, px)
                cards.append({"name": o.target.name, "info": "{} × {}".format(*o.result), "path": str(o.target),
                              "preview": chats.store_image(chat_id, small)})
        return cards

    def _attached_files(self) -> dict[str, str]:
        return {f["name"]: f["path"] for m in list(self.history) for f in m.get("_files") or [] if f.get("path")}

    def _system_prompt(self, agent: Agent | None) -> str:
        system = self.sys_text.get("1.0", tk.END).strip() + "\n\n" + TIME_NOTE
        system = (system + "\n\n" + agent.system_prompt()).strip() if agent else system.strip()
        hint = off_hint(self.screen_var.get(), self.control_var.get(), self.server.vision)
        return system + "\n\n" + hint if hint else system

    def _image_tokens(self) -> int:
        """Höchstens so viele Tokens kostet ein Bild im Verlauf."""
        if not self.server.vision:
            return 0
        try:
            return int(self.imgtok_var.get())
        except ValueError:
            return DEFAULTS["image_tokens"]

    def _window(self, params: dict, agent: Agent | None, stop: threading.Event, report) -> tuple[context.Window, int]:
        """(Was vom Verlauf ans Modell geht, Platz für ältere Werkzeug-Ergebnisse in Zeichen)."""
        system, tools, n_ctx = self._system_prompt(agent), agent.tools if agent else None, self._ctx_value()
        budget = tool_budget(n_ctx, tools, system)
        return context.Window(self.server.base_url, system, self.history, [self._api_message(m) for m in self.history],
                              tools, n_ctx, params.get("max_tokens") or 0, self._image_tokens(), stop, report,
                              self.compress_var.get(), budget), budget

    def _wait_restored(self):
        """Im Hintergrund: Laden bzw. Speichern des Rechenstands abwarten."""
        restoring = self._kv_restoring
        if restoring:
            restoring.join()
        with self._kv_lock:
            pass

    def _place(self) -> tuple:
        """Wohin „Senden“ gerade schickt: Bereich und Chat."""
        return self.mode, (self.chat_data or {}).get("id")

    def _typing(self, _e=None):
        if self.question.open:
            self.refresh_send()
        if self._ahead != self._ahead_state() and self.input.get("1.0", "end-1c").strip():
            self.read_ahead()

    def _ahead_state(self) -> tuple:
        return self.server.port, (self.chat_data or {}).get("id"), len(self.history)

    def read_ahead(self):
        """Das Modell liest schon ein, was vor der nächsten Nachricht feststeht (Werkzeuge, Anweisungen, Verlauf) – die
        Antwort darauf beginnt dann sofort. Läuft nach dem Laden und beim ersten Zeichen einer neuen Nachricht; Senden
        bricht es ab."""
        self._ahead_stop.set()
        if (self.mode != "chat" or self.busy or self.room.ai_busy or self.expert_job or not self.server.is_running()
                or not self.server.model):
            return
        self._ahead = self._ahead_state()
        try:
            params = self.sampling()
        except ValueError:
            return
        agent, stop, used = self._make_agent(), threading.Event(), []
        self._ahead_stop = stop
        window, _budget = self._window(params, agent, stop, lambda *_: None)
        params = {**params, "max_tokens": 1}
        if self.kv_var.get():
            params["id_slot"] = rechenstand.SLOT
        start = self._start_id() if self.kv_var.get() and not self.history else None

        def work():
            self._wait_restored()
            started, messages = time.monotonic(), None if stop.is_set() else window.ahead()
            if messages is None:
                return
            chat_turn(window.base_url, messages + [{"role": "user", "content": "…"}], params, window.tools, stop,
                      lambda kind, data: used.append(data) if kind == "usage" else None)
            if stop.is_set():
                return
            seconds = time.monotonic() - started
            self.events.put(("log", tr('Anfang der nächsten Anfrage schon eingelesen ({0} s).\n', number(seconds))))
            if start and used:
                self._kv_save_start(start, used[-1], seconds, stop)

        self.background(work)

    def _launch_turn(self, params: dict, agent: Agent | None):
        """Lässt das Modell auf den Verlauf antworten; das Ergebnis kommt als „done“."""
        self._ahead_stop.set()
        self._title_stop.set()
        if self.chat_data is not None:
            self.chat_data.setdefault("eigene_werkzeuge", [o.name for o in agent.own.values()] if agent else [])
        self.turn = {"step": 0, "think": None, "thinks": [], "tool": None, "tps": None, "t0": time.monotonic(),
                     "agent": agent,  # für „Rückgängig“ unter der Antwort
                     "saved": time.monotonic(), "new": lambda: []}
        turn = self.turn
        self._start_live_tts()
        asked = next((m.get("_text", m.get("content")) for m in reversed(self.history) if m.get("role") == "user"), "")
        self.sources.question(asked if isinstance(asked, str) else "")
        self.view.t.mark_set("quellen:start", "end-1c")  # ab hier: Quellenangaben dieser Antwort
        self.view.t.mark_gravity("quellen:start", "left")
        if self.expert_job:  # beide teilen sich das Modell
            self.expert_job.pause_chat.set()
        self._set_busy(True)
        self.stop_event.clear()
        put = lambda k, t: self.events.put((k, t))
        window, budget = self._window(params, agent, self.stop_event, put)
        if self.kv_var.get():  # fester Platz für den Rechenstand
            params = {**params, "id_slot": rechenstand.SLOT}
        url = {"base": window.base_url}  # anderer Port, wenn das Sprachmodell zwischendurch neu lädt (model_away)
        if agent and "hoerbuch_erstellen" in agent._allowed:
            agent.audiobook_fn = self._audiobook_job(window, url, self._audiobook_voice())
        if agent and "grafiken_erstellen" in agent._allowed:
            agent.graphics_fn = self._graphics_job(window, url)
        if agent:
            agent.progress = lambda text: put("progress", text)

        def work():
            self._wait_restored()
            try:
                messages = window.begin()
            except Exception as e:  # Zählen ging nicht
                put("error", tr('Kontext konnte nicht geprüft werden: {0}', e))
                messages = window.plain()
            if self.stop_event.is_set():
                put("done", [])
                return
            n_before = len(messages)
            turn["new"] = lambda: whole_steps(messages[n_before:])
            try:
                run_conversation(lambda: url["base"], messages, params, agent, self.stop_event, put, budget=budget,
                                 prepare=window.prepare, on_overflow=window.overflow)
            except Exception as e:
                put("error", error_text(e))
            put("done", messages[n_before:])

        threading.Thread(target=work, daemon=True).start()

    # ---------------------------------------------------------------- Von Hand komprimieren

    def compress_offer(self) -> tuple[str, bool]:
        """Was ein Klick auf die Kontextanzeige anbietet: (Text, ausführbar?)."""
        if self.busy or self.room.ai_busy:
            return tr('Erst, wenn die Antwort fertig ist'), False
        if self.room.compressible() if self.mode == "room" else self._compressible():
            return tr('Jetzt komprimieren'), True
        return tr('Noch nichts zu komprimieren'), False

    def _compressible(self) -> list[context.Part]:
        return context.by_hand(self.history, [self._api_message(m) for m in self.history])

    def compress_hint(self) -> str:
        return tr('Fasst zusammen, was vor der letzten Nachricht steht.\n'
                  'Zu lesen bleibt alles.') if self.ctx_box.ready else ""

    def compress_chat(self):
        """„Jetzt komprimieren“: das Modell kennt danach statt der älteren Nachrichten ihre Zusammenfassung."""
        if self.mode == "room":
            self.room.compress()
            return
        parts = [] if self.busy or self.room.ai_busy or not self.server.is_running() else self._compressible()
        if not parts:
            return
        self._ahead_stop.set()
        self._title_stop.set()
        if self.expert_job:  # beide teilen sich das Modell
            self.expert_job.pause_chat.set()
        began, history = time.monotonic(), self.history
        base_url, n_ctx, stop = self.server.base_url, self._ctx_value(), self.stop_event
        self.turn = {"new": lambda: [], "saved": began}  # nicht mehr die vorige Antwort (save_running)
        stop.clear()
        self._set_busy(True)

        def show(part):
            self.view.hide_pending()
            self.view.show_pending(tr('Fasse frühere Schritte zusammen …') if part.steps else
                                   tr('Fasse ältere Unterhaltung zusammen …'))

        def put(part, text):
            part.put(history, text)
            if not part.steps:
                history[part.at]["_summary_count"] = part.at
            self._save_chat(touch=False)

        def work():
            self._wait_restored()
            for part in parts:
                self.ui(show, part)
                text = part.summarize(base_url, n_ctx, stop)
                if text is None:
                    return
                self.ui(put, part, text)

        def done(_result, err):
            if self.expert_job:
                self.expert_job.pause_chat.clear()
            self.view.hide_pending()
            self._set_busy(False)
            self._render_history()
            if err:
                self.view.note(tr('Komprimieren nicht möglich: {0}', err), "error")
            elif not stop.is_set():
                self.notify_done(tr('Unterhaltung komprimiert'), self._chat_title, began)
            self._ahead = None
            self.read_ahead()

        self.background(work, done)

    # ---------------------------------------------------------------- Text-Strom der Antwort

    def _drain_stream(self):
        """Je Durchlauf nur einen Teil des Textes ausgeben (mehr bei großem Rückstand) – so erscheint er gleichmäßig."""
        if self._draining or not self.stream_q:
            return
        self._draining = True
        try:
            q = self.stream_q
            backlog = sum(len(d) for k, d in q if k == "content")
            # nach „Stopp“ den Rest sofort zeigen
            budget = backlog if self.stop_event.is_set() or self.theme.reduce_motion else max(3, -(-backlog // 6))
            text, reasoning = [], []

            def flush():
                if reasoning:
                    self._on_reasoning("".join(reasoning))
                    reasoning.clear()
                if text:
                    self._on_content("".join(text))
                    text.clear()

            while q:
                kind, data = q[0]
                if kind == "content":
                    if budget <= 0:
                        break
                    if reasoning:
                        flush()
                    piece = data[:budget]
                    if len(piece) < len(data):
                        q[0] = (kind, data[len(piece):])
                    else:
                        q.popleft()
                    budget -= len(piece)
                    text.append(piece)
                elif kind == "reasoning":
                    if text:
                        flush()
                    q.popleft()
                    reasoning.append(data)
                else:
                    flush()
                    q.popleft()
                    self._handle_stream(kind, data)
            flush()
        finally:
            self._draining = False

    def _on_reasoning(self, data: str):
        if self.turn.get("think") is None:
            if not data.strip():  # nur Leerzeichen
                return
            request = self.turn.get("request")
            self.turn["think"] = self.view.think_begin(
                request and (lambda n: self.answer_now(self.view, n, request)))
            self.turn["think_step"] = self.turn.get("step", 0)
        self.view.think_append(self.turn["think"], data)

    def answer_now(self, view, block: int, request: str):
        """„Jetzt antworten“ an einem laufenden Denkprozess (Chat und Teamwork)."""
        base_url = self.server.base_url

        def ended(ok, _err):
            if not ok and view.is_live(block):
                self._flash_status(tr('„Jetzt antworten“ geht hier noch nicht – bitte llama.cpp aktualisieren.'))

        view.think_no_action(block)
        self.background(lambda: end_thinking(base_url, request), ended)

    def _on_content(self, data: str):
        self._close_think()
        self.view.md_append(data)
        if self._tts_live:
            self.speaker.feed(data)

    def _close_think(self):
        n = self.turn.get("think")
        if n is not None:
            secs = self.view.think_end(n)
            self.turn.setdefault("thinks", []).append((n, self.turn.get("think_step", 0), secs))
            self.turn["think"] = None

    def _handle_stream(self, kind, data):
        view = self.view
        if kind == "assistant_start":
            self._close_think()
            if self._tts_live:
                self.speaker.flush()
            view.md_finish()
            self.turn["step"] = self.turn.get("step", 0) + 1
            view.show_pending()
            if time.monotonic() - self.turn["saved"] > SAVE_EVERY:
                self.save_running()
        elif kind == "tool_call":
            self._close_think()
            name, args = data
            icon, label, detail = describe_call(name, args)
            self.turn["tool"], self.turn["call"] = view.tool_begin(label, detail, format_args(args), icon), data
            self.sources.tool_call(name, args)
        elif kind == "tool_result":
            if self.turn.get("tool") is not None:
                view.tool_end(self.turn["tool"], data, result_ok(data), describe_call(*self.turn["call"], data)[2])
                self.turn["tool"] = None
            self.sources.tool_result(data)
        elif kind == "made":
            view.hide_pending()
            view.cards(self._display_files(data))
        elif kind == "stats":
            self.turn["tps"] = data
        elif kind == "request":
            self.turn["request"] = data
        elif kind == "usage":
            self._set_context(data)
        elif kind == "context_full":
            self._close_think()
            view.hide_pending()
            view.note(tr(context.FULL_NOTE), "warn")
            view.show_pending(tr('Komprimiere die Unterhaltung …'))
        elif kind == "compress":
            view.hide_pending()
            view.show_pending(tr('Fasse frühere Schritte zusammen …') if data else
                              tr('Fasse ältere Unterhaltung zusammen …'))
        elif kind == "progress":  # langes Werkzeug (Hörbuch, Decompiler)
            view.hide_pending()
            view.show_pending(data)
        elif kind == "compressed":
            index, summary, count = data
            if 0 <= index < len(self.history):
                self.history[index]["_summary_before"] = summary
                self.history[index]["_summary_count"] = count
                self._save_chat(touch=False)
            view.hide_pending()
            view.think_static(summary, self._summary_title(count), icon="≡")
            view.show_pending()
        elif kind == "steps":
            view.hide_pending()
            view.think_static(data, tr('Frühere Schritte zusammengefasst'), icon="≡")
            view.show_pending()
        elif kind == "info":
            self._close_think()
            view.note(data)
        elif kind == "error":
            self._close_think()
            view.note(tr('Fehler: {0}', data), "error")
            self.turn["failed"] = True
        elif kind == "confirm":
            title, text, done, box, release = data
            box["answer"] = self.ask_confirm(title, text, release)
            done.set()
        elif kind == "question":
            self.question.show(*data)
            if self._tts_live:
                self.speaker.feed("\n\n" + "\n".join([data[0], *data[1]]) + "\n")
                self.speaker.flush()
        elif kind == "done":
            self._finish_turn(data)

    def _finish_turn(self, new_messages: list):
        if self.expert_job:
            self.expert_job.pause_chat.clear()
        self._close_think()
        self.question.close()
        self.view.hide_pending()
        self.view.md_finish()
        self._link_citations("quellen:start")
        for m in new_messages:  # Bilder der Werkzeuge zum Chat kopieren
            shown = m.pop("_image_files", None)
            if shown and self.chat_data:
                rels = []
                for f in shown:
                    try:
                        rels.append(chats.store_image(self.chat_data["id"], Path(f)))
                    except OSError:
                        pass
                if rels:
                    m["_images"] = rels
        self.history.extend(new_messages)
        self._fill_memory()  # das Modell hat evtl. etwas gemerkt
        assistants = [m for m in new_messages if m.get("role") == "assistant"]
        jobs = []
        for n, step, secs in self.turn.get("thinks", []):
            if 0 < step <= len(assistants):
                msg = assistants[step - 1]
                msg["_thinking_secs"] = secs
                if len(msg.get("_thinking", "")) >= 40:  # für ein paar Wörter lohnt keine Überschrift
                    jobs.append((n, msg))
        if self.stop_event.is_set():
            self.view.note(tr('[gestoppt]'))
        last = assistants[-1] if assistants else None
        answered = bool(last and last.get("content") and not last.get("tool_calls"))
        cp = getattr(self.turn.get("agent"), "checkpoint", None)
        if last and cp and cp.nr and cp.entries:
            last["_checkpoint"] = cp.nr
        if answered:
            self.view.footer(last["content"], self.turn.get("tps"), undo=self._undo_fn(last), speak=self.read_aloud)
        elif last and last.get("_checkpoint"):
            self.view.undo_link(self._undo_fn(last))
        self._end_live_tts(last["content"] if answered else None)
        if self.chat_data and not self.turn.get("failed"):
            self._kv_chat = self.chat_data["id"]  # sein Stand liegt jetzt auf dem festen Platz
        self._set_busy(False)
        self._save_chat()
        if not self.stop_event.is_set():
            self.notify_done(tr('Antwort mit Fehler beendet') if self.turn.get("failed") and not answered
                             else tr('Antwort fertig'), self._chat_title, self.turn.get("t0"))
        if jobs and self.think_title_var.get():
            self._make_think_titles(jobs[-MAX_TITLES:])

    def save_running(self):
        """Den Chat mit den fertigen Schritten der laufenden Antwort speichern – geht etwas schief, sind sie noch da."""
        self.turn["saved"] = time.monotonic()
        if self.chat_data is not None:
            self.chat_data["messages"] = self.history + self.turn["new"]()
            chats.save_soon(self.chat_data, touch=False, on_error=self._chat_save_failed)
            self.chat_data["messages"] = self.history

    def _make_think_titles(self, jobs: list):
        """Im Hintergrund eine kurze Überschrift für jeden Denkprozess formulieren."""
        if not self.server.is_running():
            return
        base_url, gen, chat = self.server.base_url, self.view.gen, self.chat_data
        items = [(n, msg, msg["_thinking"]) for n, msg in jobs]

        def work():
            for n, msg, text in items:
                title = None
                while title is None:  # die nächste Antwort geht vor
                    if self.busy or self.room.ai_busy:
                        time.sleep(0.5)
                        continue
                    stop = self._title_stop = threading.Event()
                    try:
                        title = thinking_title(base_url, text, stop)
                    except Exception:
                        title = ""
                    if stop.is_set():
                        title = None
                if title:
                    self.ui(self._set_think_title, gen, n, msg, chat, title)

        threading.Thread(target=work, daemon=True).start()

    def _set_think_title(self, gen: int, n: int, msg: dict, chat: dict | None, title: str):
        msg["_thinking_title"] = title
        if gen == self.view.gen:
            self.view.set_think_title(n, title)
        if chat is self.chat_data:
            if not self.busy:  # sonst wird nach der laufenden Antwort gespeichert
                chats.save_soon(chat, touch=False)
        elif chat and chats.exists(chat["id"]):
            chats.save_soon(chat, touch=False)
