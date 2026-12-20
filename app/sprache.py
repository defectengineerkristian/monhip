"""Sprache: Diktat, Vorlesen, Gesprächsmodus und Hörbücher (Stimmen und Spracherkennung herunterladen). Teil von
monhip.App (SpracheMixin)."""

from i18n import tr

import threading
import time
from pathlib import Path

import dialogs
import hoerbuch
import hoerbuchtext
import icons
import pdftext
import pdfwerk
import plattform
import sdcpp
import sprachausgabe
import spracherkennung as speech
from agent import ToolError
from backend import model_name


class SpracheMixin:
    """Teil von monhip.App – self ist die App."""

    # ---------------------------------------------------------------- Spracherkennung (whisper.cpp)

    def _speech_settings(self) -> tuple[str, str]:
        """(Modell-Dateiname, Sprachkürzel) aus den Einstellungen – nur im Tk-Thread lesen."""
        model = next((k for k, v in speech.MODELS.items() if v == self.speech_model_var.get()), speech.DEFAULT_MODEL)
        return model, speech.LANGUAGES.get(self.speech_lang_var.get(), "de")

    def toggle_dictation(self):
        """Mikrofon: Aufnahme starten bzw. beim zweiten Klick abschreiben und ins Eingabefeld setzen (im Gesprächsmodus
        abschicken); beendet laufendes Vorlesen."""
        if self._transcribing:
            return
        self.speaker.stop()  # nicht die eigene Stimme aufnehmen
        model, language = self._speech_settings()
        if self.recorder.active:
            try:
                path = self.recorder.stop()
            except RuntimeError as e:
                self.mic_btn.configure(width=2, **icons.only("mic", size=18, label=tr("Diktieren")))
                dialogs.showerror(tr('Spracherkennung'), tr('Die Aufnahme konnte nicht gespeichert werden: {0}', e))
                return
            self._transcribing = True
            self.mic_btn.configure(text="…", width=2, image="")

            def work():
                try:
                    return speech.transcribe(path, model, language)
                finally:
                    path.unlink(missing_ok=True)

            self.background(work, self._dictated)
            return
        if not speech.ready(model):
            if dialogs.askyesno(tr(
                'Spracherkennung'), tr(
                'Zum Diktieren wird die Spracherkennung (whisper.cpp und ein Whisper-Modell) gebraucht. Sie läuft '
                'komplett auf deinem PC.\n\nJetzt herunterladen (einmalig, je nach Grafikkarte etwa 0,5–1,5 GB)?')):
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
        self._tick_recording()

    def _tick_recording(self):
        if not self.recorder.active:
            return
        secs = int(self.recorder.seconds())
        if secs >= 600:  # höchstens 10 Minuten am Stück
            return self.toggle_dictation()
        self.mic_btn.configure(text=f"{secs // 60}:{secs % 60:02d}", width=5, **icons.opts("stop", size=18))
        self.root.after(250, self._tick_recording)

    def _dictated(self, text: str, err: str | None):
        self._transcribing = False
        self.mic_btn.configure(width=2, **icons.only("mic", size=18, label=tr("Diktieren")))
        if err:
            dialogs.showerror(tr('Spracherkennung'), err)
            return
        spoken = " ".join(text.split())
        if not spoken:
            if self.talk_mode:  # im Gespräch kein Dialog – einfach noch einmal versuchen
                self.view.note(tr('Nichts verstanden – zum Sprechen noch einmal aufs Mikrofon klicken.'))
                return
            dialogs.showinfo(tr('Spracherkennung'), tr('Es wurde nichts erkannt. War das Mikrofon an (und nicht stumm)?'))
            return
        before = self.input.get("insert-1c", "insert")
        self.input.insert("insert", (" " if before and not before.isspace() else "") + spoken)
        self.input.focus_set()
        if self.talk_mode and self.mode == "chat" and not self.busy:
            self.send()

    def download_speech(self, confirm=True):
        model = self._speech_settings()[0]

        def offer(plan):
            if not plan["program"] and not plan["model"]:
                self.speech_status.set(tr('Alles aktuell: {0}', speech.describe(model)))
                return None
            parts = []
            if plan["program"]:
                parts.append(f"whisper.cpp {plan['tag']} ({plan['kind']}): {plan['program'][2] / 1024 ** 2:.0f} MB")
            if plan["model"]:
                parts.append(tr('Modell {0}: {1:.0f} MB', plan['model'][0], plan['model'][2] / 1024 ** 2))
            return (tr('Spracherkennung herunterladen'), (tr('Grafikkarte: {0}\n', plan['gpu']) if plan['gpu'] else "")
                    + "\n".join(parts)
                    + tr('\n\nZusammen {0:.0f} MB – jetzt herunterladen?', plan['size'] / 1024 ** 2), tr('Spracherkennung'))

        def finished(plan, _):
            self.speech_status.set(tr('Installiert: {0} – zum Diktieren auf das Mikrofon neben dem Eingabefeld klicken.',
                                      speech.describe(model)))

        self._download_flow(self.speech_btn, self.speech_status, lambda: speech.plan(model), offer, speech.install,
                            finished, confirm)

    # ---------------------------------------------------------------- Sprachausgabe (Piper) und Gesprächsmodus

    def _tts_voice(self) -> str:
        """Gewählte Stimme (Schlüssel in sprachausgabe.VOICES) – nur im Tk-Thread lesen."""
        key = next((k for k, v in sprachausgabe.VOICES.items() if v["label"] == self.tts_voice_var.get()),
                   self.cfg.get("tts_voice"))
        return sprachausgabe.voice_key(key, self.cfg.get("ui_language", "de"))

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
                    'Zum Vorlesen wird die Sprachausgabe (Piper und eine Stimme) gebraucht. Sie läuft komplett auf '
                    'deinem PC.\n\nJetzt herunterladen (einmalig, etwa 20–135 MB je nach Stimme)?')):
                self.open_settings("speech")
                self.download_tts(confirm=False)
            return
        self.speaker.say(text, voice, sprachausgabe.speed_value(self._tts_speed_key()), tag=text)

    def _start_live_tts(self):
        """Zu Beginn einer Antwort: im Gesprächsmodus bzw. mit „automatisch vorlesen“ schon mitlesen."""
        self._tts_live = False
        if not (self.talk_mode or self.tts_auto_var.get()):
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

    def toggle_talk(self):
        """Gesprächsmodus an/aus: zuhören, ein Klick aufs Mikrofon schickt ab, die Antwort wird vorgelesen."""
        if self.talk_mode:
            self._end_talk()
            return
        model, voice = self._speech_settings()[0], self._tts_voice()
        missing = [name for name, ok in ((tr('Spracherkennung (etwa 0,5–1,5 GB)'), speech.ready(model)),
                                         (tr('Sprachausgabe (etwa 20–135 MB)'), sprachausgabe.ready(voice))) if not ok]
        if missing:
            if dialogs.askyesno(tr('Gesprächsmodus'), tr(
                    'Für den Gesprächsmodus fehlt noch: {0}. Beides läuft komplett auf deinem PC.\n\nJetzt '
                    'herunterladen?', ", ".join(missing))):
                self.open_settings("speech")
                if not speech.ready(model):
                    self.download_speech(confirm=False)
                if not sprachausgabe.ready(voice):
                    self.download_tts(confirm=False)
            return
        self.talk_mode = True
        self.talk_btn.configure(**icons.only("headset", "accent", size=18, label=tr("Gesprächsmodus")))
        self.view.note(tr('Gesprächsmodus: Sprich einfach – ein Klick aufs Mikrofon schickt ab, die Antwort wird '
                          'vorgelesen. Der Kopfhörer-Knopf beendet ihn.'))
        if not (self.recorder.active or self._transcribing or self.busy):
            self.toggle_dictation()

    def _end_talk(self):
        if not self.talk_mode:
            return
        self.talk_mode = False
        self.talk_btn.configure(**icons.only("headset", size=18, label=tr("Gesprächsmodus")))
        if self.recorder.active:
            self.recorder.cancel()
            self.mic_btn.configure(width=2, **icons.only("mic", size=18, label=tr("Diktieren")))
        self.speaker.stop()

    def download_tts(self, confirm=True):
        voice = self._tts_voice()

        def offer(plan):
            if not plan["program"] and not plan["weights"]:
                self.tts_status.set(tr('Alles aktuell: {0}', sprachausgabe.describe(voice)))
                return None
            parts = []
            if plan["program"]:
                parts.append(f"Piper {plan['tag']}: {plan['program'][0][2] / 1024 ** 2:.0f} MB")
            if plan["weights"]:
                parts.append(tr('Stimme {0}: {1:.0f} MB', sprachausgabe.VOICES[voice]["label"],
                                sum(w[2] for w in plan["weights"]) / 1024 ** 2))
            return (tr('Sprachausgabe herunterladen'), "\n".join(parts)
                    + tr('\n\nZusammen {0:.0f} MB – jetzt herunterladen?', plan['size'] / 1024 ** 2), tr('Sprachausgabe'))

        def finished(plan, _):
            self.tts_status.set(tr('Installiert: {0} – „Vorlesen“ steht unter jeder Antwort.',
                                   sprachausgabe.describe(voice)))

        self._download_flow(self.tts_btn, self.tts_status, lambda: sprachausgabe.plan(voice), offer,
                            sprachausgabe.install, finished, confirm)

    # ---------------------------------------------------------------- Hörbuch (hoerbuch.py, hoerbuchtext.py)

    def _audiobook_voice(self) -> str:
        key = next((k for k, v in hoerbuch.VOICES.items() if v["label"] == self.audiobook_voice_var.get()),
                   self.cfg.get("audiobook_voice"))
        return hoerbuch.voice_key(key)

    def download_audiobook(self, confirm=True):
        voice = self._audiobook_voice()

        def offer(plan):
            if not (plan["program"] or plan["nvidia"] or plan["ffmpeg"] or plan["weights"]):
                self.audiobook_status.set(tr('Alles aktuell: {0}', hoerbuch.describe(voice)))
                return None
            mb = lambda n: n / 1024 ** 2  # noqa: E731
            parts = []
            if plan["program"]:
                parts.append(f"audio.cpp {plan['tag']} ({plan['kind']}): {mb(plan['program'][0][2]):.0f} MB")
            if plan["nvidia"]:
                parts.append(tr('NVIDIA-Bibliotheken (cuFFT …): {0:.0f} MB', mb(sum(x[2] for x in plan["nvidia"]))))
            if plan["ffmpeg"]:
                parts.append(tr('ffmpeg (MP3): {0:.0f} MB', mb(plan["ffmpeg"][2])))
            for name, _url, size, _dest, _sha in plan["weights"]:
                parts.append(tr('Sprachmodell {0}: {1:.1f} GB', name, size / 1e9))
            return (tr('Hörbuch-Stimme herunterladen'), (tr('Grafikkarte: {0}\n', plan['gpu']) if plan['gpu'] else "")
                    + "\n".join(parts) + tr('\n\nZusammen {0:.1f} GB – jetzt herunterladen?', plan['size'] / 1e9)
                    + "\n\n" + hoerbuch.LICENSE, tr('Hörbuch-Stimme'))

        def finished(plan, _):
            self.audiobook_status.set(tr('Installiert: {0} – im Chat z. B. „Mach aus der PDF ein Hörbuch“.',
                                         hoerbuch.describe(voice)))

        self._download_flow(self.audiobook_btn, self.audiobook_status, lambda: hoerbuch.plan(voice), offer,
                            hoerbuch.install, finished, confirm)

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
            except (pdftext.PDFError, ValueError) as e:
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
