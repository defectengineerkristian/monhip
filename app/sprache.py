"""Diktat, Vorlesen und Hörbücher. Teil von monhip.App (SpracheMixin)."""

import threading
import time
import tkinter as tk
from pathlib import Path

import dialogs
import downloads
import hoerbuch
import hoerbuchtext
import llamacpp
import pdftext
import pdfwerk
import plattform
import sdcpp
import sprachausgabe
import spracherkennung as speech
from backend import model_name
from fehler import ToolError
from i18n import tr


class SpracheMixin:

    # ---------------------------------------------------------------- Spracherkennung

    def _speech_language(self) -> str:
        """Kürzel der gesprochenen Sprache – nur im Tk-Thread lesen."""
        return speech.LANGUAGES.get(self.speech_lang_var.get(), "de")

    def toggle_dictation(self):
        """Mikrofon: Der Text erscheint schon beim Sprechen im Eingabefeld, ein zweiter Klick beendet das Diktat.
        Laufendes Vorlesen hört auf."""
        if self._transcribing:
            return
        self.speaker.stop()  # nicht die eigene Stimme aufnehmen
        if self.recorder.active:
            self._transcribing = True
            self.recorder.stop()
            self.show_mic()
            return
        if not speech.ready():
            if dialogs.askyesno(tr('Spracherkennung'), tr(
                    'Zum Diktieren fehlt noch das Modell, das Gesprochenes aufschreibt ({0}). Es läuft komplett auf '
                    'deinem PC.\n\nJetzt herunterladen (einmalig, etwa 0,5 GB, dazu llama.cpp und ffmpeg, falls sie '
                    'noch fehlen)?', speech.NAME)):
                self.open_settings("speech")
                self.download_speech(confirm=False)
            return
        try:
            self.recorder.start()
        except RuntimeError as e:
            dialogs.showerror(tr('Spracherkennung'), tr(
                'Die Aufnahme konnte nicht starten: {0}\n\nIst ein Mikrofon angeschlossen und in Windows freigegeben?',
                e) if plattform.WINDOWS else tr(
                'Die Aufnahme konnte nicht starten: {0}\n\nIst ein Mikrofon angeschlossen und in den '
                'Systemeinstellungen als Eingang gewählt?', e))
            return
        self.input.focus_set()
        language = self._speech_language()
        show = lambda done, words: self.ui_wait(self._show_spoken, done, words)  # noqa: E731
        self.background(lambda: speech.dictate(self.recorder, language, show), self._dictated)
        self._tick_recording()

    def _tick_recording(self):
        if not self.recorder.active:
            return
        if self.recorder.seconds() >= 600:  # höchstens 10 Minuten am Stück
            return self.toggle_dictation()
        self.show_mic()
        self.root.after(250, self._tick_recording)

    def show_mic(self):
        """Runder Knopf neben „Senden“: Mikrofon, während der Aufnahme Stopp und die Zeit, beim Abschreiben Punkte."""
        text, kind = tr("Diktieren"), "wait" if self._transcribing else "mic"
        if self.recorder.active:
            secs = int(self.recorder.seconds())
            text, kind = f"{secs // 60}:{secs % 60:02d}", "record"
        self.mic_btn.configure(text=text, image=self.layout.round_image(kind),
                               compound="right" if kind == "record" else "image")
        self._fit_think()

    def mic_hint(self) -> str:
        if self.recorder.active:
            return tr('Diktat beenden')
        return tr('Die letzten Wörter fehlen noch …') if self._transcribing else tr("Diktieren")

    def _show_spoken(self, done: str, words: str) -> bool:
        """Diktiertes ins Eingabefeld: done endgültig, words gedämpft dahinter, bis der nächste Aufruf es ersetzt.
        False: Die Wörter vom letzten Mal hat der Nutzer angefasst, also bleiben sie, wie sie sind."""
        box, spot, follow = self.input, "insert", self.input.dlineinfo("insert")
        if self._spoken:
            area = [str(i) for i in box.tag_ranges("spoken")]
            if not area or self._touched(area[0], area[-1]):
                self._keep_spoken()
                return False
            box.delete(area[0], area[-1])
            spot = area[0]
        before = box.get(f"{spot}-1c", spot)
        gap = " " if before and not before.isspace() else ""
        self._spoken = words and (" " if done else gap) + words
        box.insert(spot, done and gap + done, (), self._spoken, "spoken")
        if follow:  # wer weiter oben nachliest, bleibt dort
            box.see("insert")
        self._typing()
        return True

    def _touched(self, start: str, end: str) -> bool:
        """Ist zwischen start und end etwas geändert oder markiert, oder steht die Schreibmarke darin?"""
        box = self.input
        chosen = [str(i) for i in box.tag_ranges("sel")]
        return (box.get(start, end) != self._spoken
                or box.compare(start, "<=", "insert") and box.compare("insert", "<", end)
                or bool(chosen) and box.compare(chosen[0], "<", end) and box.compare(chosen[-1], ">", start))

    def _keep_spoken(self):
        self.input.tag_remove("spoken", "1.0", tk.END)
        self._spoken = ""

    def _dictated(self, heard: bool, err: str | None):
        """Das Diktat ist zu Ende, sein Text steht schon da."""
        send, self._send_spoken, self._transcribing = self._send_spoken, None, False
        self.recorder.cancel()
        self._keep_spoken()
        self.show_mic()
        if err:
            dialogs.showerror(tr('Spracherkennung'), err)
        elif send == self._place() and self.input.get("1.0", tk.END).strip():
            self.send()
        elif not heard:
            dialogs.showinfo(tr('Spracherkennung'),
                             tr('Es wurde nichts erkannt. War das Mikrofon an (und nicht stumm)?'))

    def download_speech(self, confirm=True):
        def finished(plan, _result):
            if plan["program"]:  # das neue llama.cpp auch fürs Chatten anbieten
                self._refresh_servers(str(plan["target"] / llamacpp.SERVER_EXE))
                self.save_config()
            return tr('Installiert: {0} – zum Diktieren auf das Mikrofon neben „Senden“ klicken.', speech.describe())

        self._download_flow(
            self.speech_btn, self.speech_status, tr('Spracherkennung'), speech.plan,
            lambda plan: downloads.file_lines((f"llama.cpp {plan['tag']} ({plan['kind']})", plan["program"]),
                                              ("ffmpeg", [plan["ffmpeg"]] if plan["ffmpeg"] else []),
                                              (speech.NAME, plan["weights"])), speech.install, finished,
            lambda _p: speech.describe(), confirm=confirm)

    def remove_whisper(self):
        """„Alte Whisper-Dateien löschen“ – der Knopf steht nur da, solange es welche gibt."""
        if not dialogs.askyesno(tr('Spracherkennung'), tr(
                'Aufnahmen schreibt jetzt ein anderes Modell ab. Programm und Modelle von Whisper in den Papierkorb '
                'verschieben?'), parent=self.settings_win):
            return
        self.whisper_btn.configure(state=tk.DISABLED)

        def done(_result, err):
            if err:
                self.whisper_btn.configure(state=tk.NORMAL)
                dialogs.showerror(tr('Spracherkennung'), err, parent=self.settings_win)
            else:
                self.whisper_btn.grid_remove()

        self.background(speech.remove_old_files, done)

    # ---------------------------------------------------------------- Sprachausgabe

    def _tts_voice(self) -> str:
        """Schlüssel in sprachausgabe.VOICES – nur im Tk-Thread lesen."""
        return next((k for k, v in sprachausgabe.VOICES.items() if v["label"] == self.tts_voice_var.get()),
                    sprachausgabe.DEFAULT_VOICE)

    def _tts_speed_key(self) -> str:
        return next((k for k, v in sprachausgabe.speed_labels().items() if v == self.tts_speed_var.get()), "normal")

    def read_aloud(self, text: str):
        """„Vorlesen“ unter einer Antwort – ein zweiter Klick beendet es."""
        if self.speaker.active and self.speaker.tag == text:
            self.speaker.stop()
            return
        voice = self._tts_voice()
        if not sprachausgabe.ready(voice):
            if dialogs.askyesno(tr('Sprachausgabe'), tr(
                    'Zum Vorlesen fehlt noch die Stimme. Sie läuft komplett auf deinem PC.\n\nJetzt herunterladen '
                    '(einmalig, {0})?', sprachausgabe.download_size(voice))):
                self.open_settings("speech")
                self.download_tts(confirm=False)
            return
        self.speaker.say(text, voice, sprachausgabe.speed_value(self._tts_speed_key()), tag=text)

    def try_voice(self):
        """„Anhören“ neben der Auswahl – ein zweiter Klick beendet es."""
        self.read_aloud(sprachausgabe.sample(self._tts_voice()))

    def _start_live_tts(self):
        """Zu Beginn einer Antwort: mit „automatisch vorlesen“ schon mitlesen."""
        self._tts_live = False
        if not self.tts_auto_var.get():
            return
        voice = self._tts_voice()
        if sprachausgabe.ready(voice):
            self.speaker.start(voice, sprachausgabe.speed_value(self._tts_speed_key()), tag="live")
            self._tts_live = True

    def _end_live_tts(self, text: str | None):
        """Antwort fertig: den Rest vorlesen (bzw. nach „Stopp“ abbrechen); text = die Antwort für „Vorlesen“."""
        if not self._tts_live:
            return
        self._tts_live = False
        if self.stop_event.is_set():
            self.speaker.stop()
            return
        self.speaker.finish()
        if text and self.speaker.active:
            self.speaker.tag = text  # „Vorlesen“ unter genau dieser Antwort hält es an

    def _tts_error(self, text: str):
        self._tts_live = False
        dialogs.showerror(tr('Sprachausgabe'), text)

    def download_tts(self, confirm=True):
        voice = self._tts_voice()
        self._download_flow(
            self.tts_btn, self.tts_status, tr('Sprachausgabe'), lambda: sprachausgabe.plan(voice),
            lambda plan: downloads.file_lines(
                (f"{plan['name']} {plan['tag']}", plan["program"]),
                (tr('Stimme {0}', sprachausgabe.VOICES[voice]["label"]), plan["weights"])), sprachausgabe.install,
            lambda *_: tr('Installiert: {0} – „Vorlesen“ steht unter jeder Antwort.', sprachausgabe.describe(voice)),
            lambda _p: sprachausgabe.describe(voice), sprachausgabe.license_note(voice), confirm)

    # ---------------------------------------------------------------- Hörbuch (hoerbuch.py, hoerbuchtext.py)

    def _audiobook_voice(self) -> str:
        key = next((k for k, v in hoerbuch.VOICES.items() if v["label"] == self.audiobook_voice_var.get()),
                   self.cfg.get("audiobook_voice"))
        return hoerbuch.voice_key(key)

    def download_audiobook(self, confirm=True):
        voice = self._audiobook_voice()
        self._download_flow(
            self.audiobook_btn, self.audiobook_status, tr('Hörbuch-Stimme'), lambda: hoerbuch.plan(voice),
            lambda plan: downloads.file_lines(
                (f"audio.cpp {plan['tag']} ({plan['kind']})", plan["program"]),
                (tr('NVIDIA-Bibliotheken'), plan["nvidia"]), ("ffmpeg", [plan["ffmpeg"]] if plan["ffmpeg"] else []),
                (tr('Sprachmodell'), plan["weights"])), hoerbuch.install,
            lambda *_: tr('Installiert: {0} – im Chat z. B. „Mach aus der PDF ein Hörbuch“.', hoerbuch.describe(voice)),
            lambda _p: hoerbuch.describe(voice), hoerbuch.LICENSE, confirm)

    def _audiobook_job(self, window, url: dict, voice: str):
        """Werkzeug hoerbuch_erstellen (Thread der Antwort): PDF aufbereiten, nachfragen, bei zu wenig Grafikspeicher
        zusammenfassen und Sprachmodell entladen, Hörbuch erzeugen, Sprachmodell wieder laden."""
        put = lambda k, t: self.events.put((k, t))  # noqa: E731

        def run(src: Path, kapitel: str, seiten: str, target: Path, vorschau: bool, ok) -> str:
            try:
                pages = pdftext.extract_lines(src.read_bytes())
                first = 1
                if seiten.strip():
                    pick = pdfwerk.auswahl(seiten, len(pages))
                    pages, first = [pages[i] for i in pick], (pick[0] + 1 if pick else 1)
                language = hoerbuchtext.detect_language(pages)
                book = hoerbuchtext.prepare(pages, language, first_page=first)
                chosen = hoerbuchtext.select(book["chapters"], kapitel) if book["chapters"] else []
            except (ToolError, ValueError) as e:
                raise ToolError(str(e)) from None
            if book["chars"] < 200 or not chosen:
                raise ToolError("In der PDF steht kaum lesbarer Text – vermutlich ist sie eingescannt. Daraus lässt "
                                "sich so kein Hörbuch machen.")
            book["title"] = book["title"] or src.stem
            if vorschau:
                return hoerbuchtext.overview(book, chosen, language)
            if not hoerbuch.ready(voice):
                raise ToolError("Die Hörbuch-Stimme ist auf diesem Rechner noch nicht eingerichtet. Bitte den Nutzer, "
                                "sie unter Einstellungen → Sprache → Hörbuch mit „Herunterladen“ einzurichten "
                                "(einmalig etwa 3–4 GB) – danach geht es.")
            chars = sum(len(p) for i in chosen for p in book["chapters"][i]["paragraphs"])
            fast = hoerbuch.backend_of(hoerbuch.find_cli()) == "cuda"
            work = hoerbuchtext.duration_text(chars * (0.25 if fast else 2.0), language)
            llm = self.server
            swap = bool(llm.uses_gpu() and llm.model) and (  # Rechenstation: das Modell liegt woanders
                (free := sdcpp.free_vram_mib()) is None or free < hoerbuch.NEED_MIB)
            question = tr('„{0}“: {1} von {2} Kapiteln, {3} Hördauer.\nDas Erzeugen dauert {4}.\nZiel: {5}',
                          book["title"], len(chosen), len(book["chapters"]),
                          hoerbuchtext.duration_text(chars, language), work, target)
            if swap:
                question += "\n\n" + tr('Das Sprachmodell wird dafür entladen, der Chat zusammengefasst – danach wird '
                                         'es wieder geladen und macht weiter.')
            if not ok(tr('Hörbuch erstellen?'), question):
                return "Vom Nutzer abgelehnt."
            started, last, compressed, reload_error = time.monotonic(), llm.last if swap else None, False, None
            self.images.stop_server()  # ein geladenes Bildmodell gibt seinen Grafikspeicher frei
            if swap:
                put("progress", tr('Fasse den bisherigen Chat zusammen …'))
                compressed = bool(window.compress_now())
                if self.stop_event.is_set():
                    return "Abgebrochen."
                put("progress", tr('Entlade das Sprachmodell für das Hörbuch …'))
                self.ui(self._set_status, tr('Sprachmodell entladen – nach dem Hörbuch wird es wieder geladen …'))
                llm.stop()
            names = {"total": len(chosen)}

            def progress(done, total, nr, title):
                pct = int(done * 100 / max(1, total))
                put("progress", tr('Hörbuch: {0} % · Kapitel {1} – {2}', pct, nr, title))

            result, failure = None, None
            try:
                result = hoerbuch.render(book, chosen, target, voice, language, self.stop_event, progress,
                                         lambda t: self.events.put(("log", t)))
            except hoerbuch.Cancelled:
                failure = "cancel"
            except (RuntimeError, OSError) as e:
                failure = str(e)
            finally:
                if swap:
                    put("progress", tr('Lade das Sprachmodell wieder …'))
                    self.ui(self._set_status, tr('Lade {0} wieder …', model_name(last["model"])))
                    try:
                        llm.restart(threading.Event(), last)
                        url["base"] = window.base_url = llm.base_url
                        self.ui(self._loaded, last["model"], threading.Event(), None)
                    except Exception as e:  # die Antwort scheitert dann beim nächsten Schritt mit dieser Meldung
                        reload_error = str(e)
                        self.ui(self._set_status, tr('Laden fehlgeschlagen – Details unter Einstellungen → '
                                                    'Erweitert (Server-Log)'))
            note = ""
            if swap:
                note = (" Dein Sprachmodell war dafür entladen"
                        + (" – der Verlauf davor ist jetzt zusammengefasst" if compressed else "") + ".")
            if reload_error:
                note += f" Das Sprachmodell ließ sich danach nicht wieder laden: {reload_error}"
            done_files = sorted(target.glob("*.mp3")) if target.is_dir() else []
            if failure == "cancel":
                return (f"Abgebrochen. {len(done_files)} fertige Kapitel liegen in {target}; ein neuer Aufruf macht "
                        "mit den fehlenden weiter." + note)
            if failure:
                raise ToolError(f"Hörbuch fehlgeschlagen: {failure}.{note}")
            self.ui(self.notify_done, tr('Hörbuch fertig'), book["title"], started)
            minutes = round(result["seconds"] / 60)
            files = ", ".join(f.name for f in result["files"][:8]) + (" …" if len(result["files"]) > 8 else "")
            skipped = (f" {result['skipped']} Kapitel waren schon fertig und wurden übersprungen."
                       if result["skipped"] else "")
            return (f"Hörbuch „{book['title']}“ fertig: {len(result['files'])} von {names['total']} Kapiteln als MP3 "
                    f"in {target} ({minutes // 60} h {minutes % 60} min Hördauer). Dateien: {files}.{skipped}{note}")

        return run
