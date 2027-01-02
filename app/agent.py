"""Agenten-Modus: Werkzeuge, mit denen das Modell auf dem PC (in freigegebenen Ordnern) und im Internet arbeitet.
Neues Werkzeug: Methode `tool_<name>` hier, Schema und Anzeigename in werkzeugtexte.py. Bilder fürs Modell: Pfad in
self._images (run_conversation hängt sie an)."""

import dataclasses
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import unquote

import absturz
import anweisungen
import arbeitsplan
import bauen
import bildwerk
import browser
import checkpoints
import dateien
import dekompiler
import documents
import eigenwerkzeuge
import filedrop
import geraete
import gitwork
import grafiken as graphics
import images
import lokalweb
import memory
import netzwerk
import office
import ordnen
import pdfsatz
import pdfwerk
import plattform
import programmblick
import projektvorlagen as projects
import protokoll
import prozesse
import quelltext
import rechner
import reminders
import seriell
import speicher
import steuerung
import systemblick
import testlauf
import umgebung
import web
import webansicht
import werkzeugtexte as texte
from backend import STOP_POLL, ContextFull, chat_turn
from context import compact
from fehler import ToolError
from i18n import tr
from speicher import size_text
from werkzeugtexte import describe_call, format_args, preview

MAX_OUTPUT = 20_000
OUTPUT_HEAD = 4_000  # lange Befehlsausgaben: so viel vom Anfang, der Rest vom Ende (dort stehen Fehler und Ergebnis)
SHARE_MAX = 100 * 1024 * 1024  # Teamwork: je Datei (wie room.MAX_FILE)
DOWNLOAD_MAX = 500 * 1024 * 1024       # projekt_download auf einmal


def _process_output(r: subprocess.CompletedProcess) -> str:
    out = (r.stdout + r.stderr).decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n").strip()
    return f"Exit-Code {r.returncode}\n{_head_tail(out) or '(keine Ausgabe)'}"


def _output(r: subprocess.CompletedProcess) -> str:
    return _head_tail((r.stdout + r.stderr).decode("utf-8", "replace").replace("\r\n", "\n").strip()) or "(keine Ausgabe)"


def _head_tail(text: str, limit: int = MAX_OUTPUT - 200, head: int = OUTPUT_HEAD) -> str:
    """Anfang und Ende behalten, die Mitte auslassen (an Zeilengrenzen)."""
    if len(text) <= limit:
        return text
    start = text.rfind("\n", 0, head) + 1 or head
    end = text.find("\n", len(text) - (limit - head)) + 1 or len(text) - (limit - head)
    lines = text.count("\n", start, end)
    return f"{text[:start]}…({lines} Zeilen ausgelassen)…\n{text[end:]}"


def _syntax(name: str, text: str, before: str | None = None) -> str:
    """Hinweis auf einen Syntaxfehler nach dem Schreiben – spart eine Runde."""
    problem = quelltext.check(name, text)
    if not problem:
        return ""
    old = " Er bestand schon vor dieser Änderung." if before is not None and quelltext.check(name, before) else ""
    return f"\nAchtung – {problem}\nBitte korrigieren.{old}"


def _flag(value) -> bool:
    """Manche Modelle schicken true als Text."""
    return str(value).strip().lower() in ("true", "1", "yes", "ja")


class Agent:
    def __init__(self, confirm, files: bool = False, commands: bool = False, workspace: str = "",
                 folders=(), confirm_actions: bool = True, web_access: bool = False,
                 cmd_timeout: int = 120, memory: bool = False, reminders: bool = False, vision: bool = False,
                 screenshot=None, team=None, team_write: bool = False, team_info: dict | None = None,
                 share_files: bool = False, expert=None, expert_start=None, notes=None, room=None,
                 git: bool = False, always_ask: bool = True, ask_every: bool = False, groups: dict | None = None,
                 control: bool = False, images: str = "", browser=None, browser_only: bool = False,
                 browser_tor: bool = False, audiobook: bool = False, network: bool = False, send_file=None,
                 videos: str = "", devices: bool = False, system_info: bool = False, attached=None, ask_user=None,
                 own=None, approve=None, author: str = "", paint: bool = False):
        self.confirm = confirm              # confirm(titel, text) → "yes" | "no" | "all", blockiert bis zur Antwort
        self.groups = {g: bool((groups or {}).get(g, True)) for g in texte.TOOL_GROUPS}
        # Teamwork: always_ask=False („Alles erlauben“) fragt auch in _ask_always nicht, ask_every („Strikt“) vor jeder
        # Aktion
        self.always_ask, self.ask_every = always_ask, ask_every
        self._granted = False               # über _ask_every schon erlaubt
        # team(aktion, **argumente) → dict; team_info: {"name", "host", "local"}
        self.team, self.team_info = team, team_info or {}
        self.team_local = Path(self.team_info["local"]).resolve() if team and self.team_info.get("local") else None
        # share(pfad) schickt eine Datei in den Chat
        self.share = None
        self.shared = 0
        self.send_file = send_file  # Fernarbeit: send_file(pfad) → Name beim PC
        # images/videos = Name des Modells; image_fn(art, text, anzahl, format, bild), video_fn(text, sekunden, format,
        # bild)
        self.images = images
        self.image_fn = None
        self.videos = videos
        self.video_fn = None
        # audiobook_fn(pdf, kapitel, seiten, ziel, vorschau, ok)
        self.audiobook_fn = None
        # graphics_fn(aufträge, stil, ok, sichern) → (Text, Übersichtsbild, Kärtchen für den Chat)
        self.graphics_fn = None
        self._made: list[dict] = []         # Kärtchen unter der nächsten Werkzeug-Antwort (pop_made)
        self.ask_user = ask_user            # ask_user(frage, antworten, stop) → Text oder None nach „Stopp“
        # own: eigene Werkzeuge dieses Chats; approve(titel, text) → "no" | "yes" | "free" (künftig ohne Rückfrage)
        self.own = {o.tool: o for o in own or []} if commands and self.groups["own"] else {}
        self.approve = approve
        self.author = author                # Name des Modells, steht bei seinen eigenen Werkzeugen
        self.attached = attached            # attached() → {Name: Pfad} der im Chat angehängten Dateien
        self.progress = lambda text: None   # zeigt im Chat, was ein langes Werkzeug gerade macht
        # expert = experte.Library des Chats; expert_start(ordner, schwerpunkt) macht ihn zum Experten-Chat
        self.expert, self.expert_start = expert, expert_start
        self.notes = notes                  # notes(text) → Meldung
        # room.task, room.task_list, room.status, room.ask
        self.room = room
        self.files = files
        self.commands = commands
        self.web = web_access
        self.memory = memory
        self.reminders = reminders
        self.git = bool(git and files)
        # ein Checkpoint je Antwort
        self.checkpoint = checkpoints.Checkpoint() if files else None
        self._restored: set[int] = set()    # in dieser Antwort schon wiederhergestellt
        self.vision = vision
        self.screenshot = screenshot if vision else None  # screenshot() → (Pfad, Breite, Höhe), blockiert
        self.browser = browser if web_access else None  # browserpanel.BrowserTools
        # dann geht das Web nur über ihn (der Nutzer sieht mit)
        self.browser_only = bool(self.browser) and (browser_only or bool(getattr(self.browser, "is_open",
                                                                                  lambda: False)()))
        self.browser_tor = browser_tor      # es gäbe ihn, er kann hier aber nicht über Tor (macOS)
        self.control = bool(control and vision)
        self._controlled: set[int] = set()      # in dieser Antwort erlaubte …
        self._refused: set[int] = set()         # … und abgelehnte Fenster
        self._images: list[Path] = []       # für die nächste Werkzeug-Antwort (pop_images)
        self.ws = Path(workspace).resolve() if (files or commands) else None
        self.roots: list[Path] = []
        if self.ws:
            for f in [self.ws, *folders]:
                r = Path(f).resolve()
                if r not in self.roots:
                    self.roots.append(r)
        self.confirm_actions = confirm_actions
        self.allow_all = False
        self.cmd_timeout = cmd_timeout
        self.stop: threading.Event | None = None  # setzt run_conversation
        self.repo = self.git and gitwork.has_repo(self.roots)  # ohne Repository nur git_clone (spart Kontext)
        g = self.groups
        self.tools = [tool for on, tools in (
            (g["calc"], texte.CALC_TOOLS),
            (files, texte.FILE_TOOLS),
            (files and vision, texte.VIEW_TOOLS),
            (files and g["checkpoints"], texte.CHECKPOINT_TOOLS),
            (files and g["office"], texte.OFFICE_TOOLS),
            (files and g["organize"], texte.ORGANIZE_TOOLS),
            (files and g["media"], texte.MEDIA_TOOLS),
            (audiobook and files and g["media"], texte.AUDIOBOOK_TOOLS),
            (paint and files and g["media"], texte.GRAPHIC_TOOLS),
            (network and g["network"], texte.NETWORK_TOOLS),
            (devices and g["devices"], texte.DEVICE_TOOLS),
            (devices and g["devices"] and commands, texte.SERIAL_TOOLS),
            (commands and g["dev"], texte.DEV_TOOLS),
            (system_info and g["system"], texte.SYSTEM_TOOLS),
            (files and g["programs"], texte.PROGRAM_TOOLS),
            (commands, texte.CMD_TOOLS),
            (commands and g["processes"], texte.PROCESS_TOOLS),
            ((files or commands) and g["plan"], texte.PLAN_TOOLS),
            (self.git, texte.GIT_TOOLS if self.repo else texte.GIT_CLONE_TOOLS),
            (web_access and not self.browser_only, texte.WEB_TOOLS),
            (self.browser, texte.BROWSER_TOR_TOOLS if web.tor_enabled() else texte.BROWSER_TOOLS),
            (self.browser and vision and self.browser.can_see, texte.BROWSER_SEE_TOOLS),
            (files and web_access and g["download"], texte.DOWNLOAD_TOOLS),
            (g["clipboard"], texte.CLIPBOARD_TOOLS),
            (self.screenshot, texte.SCREEN_TOOLS),
            (self.control, texte.CONTROL_TOOLS),
            (memory, texte.MEMORY_TOOLS),
            (reminders, texte.REMINDER_TOOLS),
            (team, texte.TEAM_TOOLS),
            (team and team_write, texte.TEAM_WRITE_TOOLS),
            (team and files, texte.TEAM_DOWNLOAD_TOOLS),
            (team and files and team_write, texte.TEAM_UPLOAD_TOOLS),
            (share_files and files, texte.SHARE_TOOLS),
            (send_file and files, texte.REMOTE_TOOLS),
            (images, texte.IMAGE_TOOLS),
            (videos, texte.VIDEO_TOOLS),
            (expert, texte.EXPERT_TOOLS),
            (expert_start and files and not expert, texte.EXPERT_START_TOOLS),
            (notes, texte.NOTES_TOOLS),
            (room, texte.ROOM_TOOLS),
            (ask_user and g["ask"], texte.ASK_TOOLS),
            ((files or commands) and g["preview"], texte.PREVIEW_TOOLS),
            (approve and commands and g["own"], texte.OWN_TOOLS),
            (self.own, [eigenwerkzeuge.schema(o) for o in self.own.values()])) if on for tool in tools]
        self.team_write = bool(team and team_write)
        self._web_ports: set[int] = set()  # in dieser Antwort erlaubte Ports
        self._own_sites: set[str] = set()  # … und eigene Seiten, die das Modell im Browser bedienen darf
        self._elsewhere: set[str] = set()  # Befehle, die einen anderen Browser öffnen und schon abgewiesen wurden
        self._allowed = {t["function"]["name"] for t in self.tools}

    def system_prompt(self) -> str:
        parts = []

        def add(when, text: str):
            """when: Bedingung oder Name eines Werkzeugs."""
            if when in self._allowed if isinstance(when, str) else when:
                parts.append(text)

        add("rechnen", texte.CALC_PROMPT)
        if self.files or self.commands:
            add(True, texte.FILE_PROMPT.format(system=plattform.NAME, ws=self.ws,
                                               folders="\n".join(f"- {r}" for r in self.roots)))
        add("plan_setzen", texte.PLAN_PROMPT)
        add("create_pdf", texte.OFFICE_PROMPT)
        add("create_project", texte.PROJECT_PROMPT)
        add("checkpoint_zurueck", texte.CHECKPOINT_PROMPT)
        add("dateien_ordnen", texte.ORGANIZE_PROMPT)
        add("pdf_bearbeiten", texte.MEDIA_PROMPT)
        add("hoerbuch_erstellen", texte.AUDIOBOOK_PROMPT)
        add("grafiken_erstellen", texte.GRAPHIC_PROMPT)
        if self.commands:
            add(True, texte.CMD_PROMPT.format(shell=texte.SHELL, tools=texte.installed_toolchains(),
                                              hints=texte.shell_hints()))
            add("prozess_starten", texte.PROCESS_PROMPT)
            running = prozesse.prompt_block()
            add(bool(running), running)
        if self.roots:
            add(True, anweisungen.HINT)
            rules = anweisungen.prompt_block(self.roots)  # nicht mit format() – die Dateien können {} enthalten
            add(bool(rules), rules)
        add(self.repo, texte.GIT_PROMPT)
        add(self.web and not self.browser_only, texte.WEB_PROMPT)
        if self.browser:
            text = texte.BROWSER_OPEN_PROMPT if self.browser_only else texte.BROWSER_PROMPT
            add(not web.tor_enabled(), text)
            add(web.tor_enabled(), text.replace(texte.GOOGLE, texte.DUCKDUCKGO) + "\n" + texte.BROWSER_OVER_TOR_PROMPT)
            add("browser_bild", texte.BROWSER_SEE_PROMPT)
        add(self.web and self.browser_tor, texte.BROWSER_NO_TOR_PROMPT)
        add(self.web and self.commands and web.tor_enabled(), texte.TOR_PROMPT)
        add(self.files and self.vision, texte.VISION_PROMPT)
        add("take_screenshot", texte.SCREEN_PROMPT)
        add("fenster_bedienen", texte.CONTROL_PROMPT)
        add("netzwerk_ansehen", texte.NETWORK_PROMPT)
        add("code_gliederung", texte.OUTLINE_PROMPT)
        add("geraete_ansehen", texte.DEVICES_PROMPT)
        add("seriell", texte.SERIAL_PROMPT)
        add("tests_ausfuehren", texte.TESTS_PROMPT)
        add("bauen_pruefen", texte.BUILD_PROMPT)
        add("python_umgebung", texte.VENV_PROMPT)
        add("webserver_pruefen", texte.LOCALWEB_PROMPT)
        add("webseite_ansehen", texte.PREVIEW_PROMPT + (" " + texte.PREVIEW_BROWSER_PROMPT if self.browser else ""))
        add("eigenes_werkzeug", texte.OWN_PROMPT)
        add("system_ansehen", texte.SYSTEM_PROMPT)
        add("programm_ansehen", texte.PROGRAM_PROMPT)
        if self.memory:
            add(True, texte.MEMORY_PROMPT.format(notes=memory.prompt_block()))
        if self.reminders:
            add(True, texte.REMINDER_PROMPT.format(notice=texte.NOTICE, items=reminders.prompt_block()))
        if self.team:
            rights = "Du darfst dort lesen und schreiben." if self.team_write else "Du darfst dort nur lesen."
            if self.team_local and self.commands:
                rights += (f" Der Ordner liegt bei dir unter {self.team_local}; Befehle (Bauen, Tests) führst du mit "
                           f"run_command und cwd={self.team_local} aus.")
            add(True, texte.TEAM_PROMPT.format(name=self.team_info.get("name", "Projekt"),
                                               host=self.team_info.get("host", "dem Gastgeber"), rights=rights))
            upload = (", mit projekt_upload legst du Dateien von deinem Rechner hinein – jede Art, auch Bilder und "
                      "Programme" if "projekt_upload" in self._allowed else "")
            add("projekt_download", texte.TEAM_TRANSFER_PROMPT.format(upload=upload))
        add("datei_teilen", texte.SHARE_PROMPT)
        add("bild_erzeugen", texte.IMAGE_PROMPT.format(model=self.images))
        add("video_erzeugen", texte.VIDEO_PROMPT.format(model=self.videos))
        if self.expert:
            files = self.expert.info.get("dateien", {})
            done = sum(1 for e in files.values() if e.get("status") == "ok")
            state = ("" if self.expert.info.get("fertig") else
                     f", davon {done} schon ausgewertet – die Auswertung läuft noch")
            add(True, texte.EXPERT_PROMPT.format(name=self.expert.source.name, count=len(files), state=state,
                                                 overview=self.expert.prompt_block()))
        add(bool(self._allowed & texte.PARALLEL_TOOLS),
            "Unabhängige Aufrufe (z. B. mehrere Dateien oder Webseiten lesen) stellst du zusammen in einem Schritt.")
        add("nutzer_fragen", texte.ASK_PROMPT)
        add(True, "Wenn die Aufgabe erledigt ist" + (" und nichts mehr zu fragen bleibt" if "nutzer_fragen" in self._allowed
                                                     else "") + ", antworte ohne weiteren Werkzeugaufruf.")
        return "\n\n".join(parts)

    def parallel_ok(self, name: str) -> bool:
        return name in texte.PARALLEL_TOOLS and name in self._allowed and (not self.ask_every or self.allow_all)

    def _path(self, raw: str = ".") -> Path:
        if not self.roots:
            raise PermissionError("Dateizugriff ist ausgeschaltet.")
        raw = os.path.expandvars(os.path.expanduser(str(raw or ".").strip().strip('"')))
        p = Path(raw)
        full = (p if p.is_absolute() else self.ws / p).resolve()
        for r in self.roots:
            if full == r or r in full.parents:
                return full
        raise PermissionError(f"Kein Zugriff auf {full} – freigegeben sind nur: "
                              + ", ".join(str(r) for r in self.roots))

    def _sichern(self, *paths: Path):
        """Alten Stand für den Checkpoint sichern: nach der Bestätigung, vor der Änderung."""
        if self.checkpoint:
            for p in paths:
                self._neue_ordner(Path(p).parent)
                self.checkpoint.save(p)

    def _neue_ordner(self, folder: Path):
        """Obersten noch fehlenden Ordner für den Checkpoint vermerken."""
        top = None
        while not folder.exists() and folder.parent != folder:
            top, folder = folder, folder.parent
        if top:
            self._sichern(top)

    def _confirm(self, title: str, text: str) -> str:
        """Nach „Stopp“ gilt alles als abgelehnt – ein gestopptes Werkzeug läuft evtl. noch weiter."""
        if self.stop is not None and self.stop.is_set():
            return "no"
        answer = self.confirm(title, text)
        return "no" if self.stop is not None and self.stop.is_set() else answer

    def _ok(self, title: str, text: str) -> bool:
        if not self.confirm_actions or self.allow_all or self._granted:
            return True
        answer = self._confirm(title, text)
        if answer == "all":
            self.allow_all = True
        return answer in ("yes", "all")

    def _ask_every(self, name: str, raw_args: str) -> bool | None:
        """„Strikt“: vor jeder Aktion fragen. None = nicht gefragt."""
        if (not self.ask_every or self.allow_all or name in texte.QUIET_TOOLS
            or (name in texte.CONFIRMS_ITSELF and self.confirm_actions and self.always_ask)):
            return None
        _icon, label, _detail = describe_call(name, raw_args)
        answer = self._confirm(tr('{0} erlauben?', label), format_args(raw_args))
        if answer == "all":
            self.allow_all = True
        return answer in ("yes", "all")

    def execute(self, name: str, raw_args: str) -> str:
        try:
            if name not in self._allowed:
                return f"Fehler: Werkzeug '{name}' ist nicht verfügbar."
            try:
                args = json.loads(raw_args) if raw_args.strip() else {}
            except ValueError:
                raise ToolError("Nicht ausgeführt: Der Aufruf ist unvollständig, die Antwort war zu lang. Lange Inhalte auf "
                                "mehrere Aufrufe verteilen, z. B. erst ein Grundgerüst schreiben und es dann mit "
                                "edit_file ergänzen.") from None
            if not isinstance(args, dict):
                raise ValueError("Argumente müssen ein JSON-Objekt sein.")
            asked = self._ask_every(name, raw_args)
            if asked is False:
                return "Vom Nutzer abgelehnt."
            self._granted = bool(asked)  # dann entfallen die Rückfragen des Werkzeugs selbst
            try:
                out = self._run_own(name, args) if name in self.own else str(getattr(self, f"tool_{name}")(**args))
            finally:
                self._granted = False
        except ToolError as e:
            out = f"Fehler: {e}"
        except TypeError as e:
            out = f"Fehler: falsche Argumente für {name}: {e}"
        except subprocess.TimeoutExpired as e:
            out = f"Fehler: Zeitlimit von {e.timeout:.0f} s überschritten, Prozess abgebrochen."
        except Exception as e:
            protokoll.mistake(e)
            out = f"Fehler: {type(e).__name__}: {e}"
        return out if len(out) <= MAX_OUTPUT else out[:MAX_OUTPUT] + "\n…(gekürzt)"

    # ------------------------------------------------------------ Dateien lesen

    def tool_list_directory(self, path=".", depth=1):
        root = self._path(path)
        if not root.is_dir():
            raise NotADirectoryError(f"{root} ist kein Ordner.")
        # die Anweisungen der freigegebenen Ordner selbst stehen schon im System-Prompt
        return dateien.list_directory(root, depth) + ("" if root in self.roots else anweisungen.list_note(root))

    def tool_read_file(self, path, start_line=1, end_line=None):
        p = self._path(path)
        if p.suffix.lower() in documents.CONVERTED:
            text = documents.read(p).text
        else:
            text = dateien.read_text(p)
        return dateien.numbered(text, start_line, end_line)

    def tool_search_files(self, pattern="*", text="", path="."):
        return dateien.search_files(self._path(path), pattern, text)

    # ------------------------------------------------------------ Dateien schreiben

    def tool_write_file(self, path, content):
        p = self._path(path)
        verb = tr('überschreiben') if p.exists() else tr('anlegen')
        if not self._ok(tr('Datei {0}?', verb), f"{p}\n\n{preview(content)}"):
            return "Vom Nutzer abgelehnt."
        self._sichern(p)
        p.parent.mkdir(parents=True, exist_ok=True)
        # Beim Überschreiben bleiben Kodierung und Zeilenenden – sonst liefe ein Shell-Skript nicht mehr bzw. zeigte
        # Excel
        # die Umlaute einer CSV falsch an
        encoding, newline = "utf-8", os.linesep
        if p.is_file():
            try:
                old, enc = dateien.read_with_encoding(p)
                encoding, newline = enc or encoding, dateien.newline_of(old) or newline
            except (OSError, ValueError):  # binär oder zu groß: wie eine neue
                pass
        data, used = dateien.encode_text(dateien.with_newlines(content, newline), encoding)
        p.write_bytes(data)
        return (f"{len(content)} Zeichen nach {p} geschrieben." + dateien.encoding_note(encoding, used)
                + _syntax(p.name, content))

    def tool_edit_file(self, path, old_text=None, new_text=None, edits=None):
        pairs = dateien.edit_pairs(old_text, new_text, edits)
        p = self._path(path)
        text, encoding = dateien.read_with_encoding(p)
        if not encoding:
            raise dateien.unknown_encoding(p.name)
        changed, shown = text, []
        for i, (old, new) in enumerate(pairs, 1):  # eine spätere Stelle sieht die früheren
            try:
                old, new = dateien.match_edit(changed, old, new)
            except ToolError as e:
                raise ToolError(f"Änderung {i} von {len(pairs)}: {e} Es wurde nichts geändert." if len(pairs) > 1
                                else str(e)) from None
            new = dateien.with_newlines(new, dateien.newline_of(text))  # keine gemischten Zeilenenden
            changed = changed.replace(old, new, 1)
            shown.append((old, new))
        if len(shown) == 1:
            ok = self._ok(tr('Datei ändern?'), tr('{0}\n\n– bisher –\n{1}\n\n– neu –\n{2}', p,
                                                  preview(shown[0][0], 800), preview(shown[0][1], 800)))
        else:
            each = max(150, 2400 // len(shown))
            ok = self._ok(tr('Datei ändern ({0} Stellen)?', len(shown)), f"{p}\n\n" + "\n\n".join(
                tr('– Stelle {0}, bisher –\n{1}\n– neu –\n{2}', i, preview(o, each), preview(n, each))
                for i, (o, n) in enumerate(shown, 1)))
        if not ok:
            return "Vom Nutzer abgelehnt."
        self._sichern(p)
        data, used = dateien.encode_text(changed, encoding)
        p.write_bytes(data)
        where = f" ({len(shown)} Stellen)" if len(shown) > 1 else ""
        return f"{p} geändert{where}." + dateien.encoding_note(encoding, used) + _syntax(p.name, changed, before=text)

    def tool_create_directory(self, path):
        p = self._path(path)
        if not p.exists():
            self._sichern(p)
        p.mkdir(parents=True, exist_ok=True)
        return f"Ordner {p} ist vorhanden."

    def tool_move_path(self, source, destination):
        src, dst = self._path(source), self._path(destination)
        if not src.exists():
            raise FileNotFoundError(f"{src} gibt es nicht.")
        if src in self.roots:
            raise PermissionError("Ein freigegebener Ordner selbst kann nicht verschoben werden.")
        if dst.is_dir():
            dst = dst / src.name
        if dst.exists():
            raise FileExistsError(f"{dst} gibt es schon.")
        if not self._ok(tr('Verschieben?'), f"{src}\n→ {dst}"):
            return "Vom Nutzer abgelehnt."
        self._neue_ordner(dst.parent)
        if self.checkpoint:  # nur vermerken – zurück geht es mit derselben Bewegung
            self.checkpoint.save_move(src, dst)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))
        return f"{src} → {dst} verschoben."

    def tool_copy_path(self, source, destination):
        src, dst = self._path(source), self._path(destination)
        if not src.exists():
            raise FileNotFoundError(f"{src} gibt es nicht.")
        if dst.is_dir():
            dst = dst / src.name
        if dst.exists():
            raise FileExistsError(f"{dst} gibt es schon.")
        if not self._ok(tr('Kopieren?'), f"{src}\n→ {dst}"):
            return "Vom Nutzer abgelehnt."
        self._sichern(dst)
        dst.parent.mkdir(parents=True, exist_ok=True)
        if src.is_dir():
            shutil.copytree(src, dst)
        else:
            shutil.copy2(src, dst)
        return f"{src} → {dst} kopiert."

    def tool_delete_path(self, path):
        p = self._path(path)
        if not p.exists():
            raise FileNotFoundError(f"{p} gibt es nicht.")
        if p in self.roots:
            raise PermissionError("Ein freigegebener Ordner selbst kann nicht gelöscht werden.")
        if not self._ok(tr('In den Papierkorb verschieben?'), str(p)):
            return "Vom Nutzer abgelehnt."
        self._sichern(p)
        plattform.recycle(p)
        return f"{p} liegt jetzt im Papierkorb."

    def tool_open_path(self, path):
        p = self._path(path)
        if not p.exists():
            raise FileNotFoundError(f"{p} gibt es nicht.")
        if p.is_file() and (p.suffix.lower() in dateien.EXEC_SUFFIXES
                            or (not plattform.WINDOWS and not p.suffix and os.access(p, os.X_OK))):
            return "Fehler: Programme und Skripte bitte mit run_command bzw. run_python starten."
        if self.browser and p.is_file() and p.suffix.lower() in webansicht.PAGES:
            return self.tool_browser_oeffnen(str(p))
        if not self._ok(tr('Öffnen?'), str(p)):
            return "Vom Nutzer abgelehnt."
        plattform.open_path(p)
        return f"{p} wurde geöffnet."

    # ------------------------------------------------------------ Projekte & Office

    def tool_create_project(self, name, language, path="."):
        lang = projects.resolve(language)
        if not lang:
            return f"Fehler: unbekannte Sprache '{language}'. Möglich: {projects.languages()}."
        target = self._path(path) / projects.folder_name(name)
        if target.exists() and any(target.iterdir()):
            return f"Fehler: {target} existiert bereits und ist nicht leer."
        files = projects.files_for(lang, name)
        if not self._ok(tr('Projekt anlegen?'), f"{target}\n\n" + "\n".join(files)):
            return "Vom Nutzer abgelehnt."
        self._sichern(target)
        for rel, content in files.items():
            f = target / rel
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(content, encoding="utf-8")
        missing = [t for t in projects.TEMPLATES[lang]["tools"] if not shutil.which(t)]
        note = ""
        if projects.TEMPLATES[lang]["tools"] and len(missing) == len(projects.TEMPLATES[lang]["tools"]):
            note = f"\nHinweis: Auf diesem PC wurde keins von {', '.join(missing)} gefunden – zum Bauen muss es installiert werden."
        return (f"Projekt angelegt: {target}\nDateien:\n" + "\n".join(f"- {r}" for r in files)
                + f"\nStarten: {projects.run_hint(lang, name)}{note}")

    def _office_target(self, path, suffix) -> Path:
        p = self._path(path)
        if p.suffix.lower() == suffix:
            return p
        replaceable = {"", ".doc", ".docx", ".rtf", ".odt", ".txt", ".md", ".xls", ".xlsx", ".csv", ".ods",
                       ".ppt", ".pptx", ".odp", ".pdf"}
        return p.with_suffix(suffix) if p.suffix.lower() in replaceable else p.with_name(p.name + suffix)

    def tool_create_word_document(self, path, markdown, title=""):
        p = self._office_target(path, ".docx")
        if not self._ok(tr('Word-Dokument erstellen?'), f"{p}\n\n{preview((title + chr(10) * 2 if title else '') + markdown)}"):
            return "Vom Nutzer abgelehnt."
        self._sichern(p)
        office.write_docx(p, markdown, title)
        return f"Word-Dokument gespeichert: {p} ({size_text(p.stat().st_size)})"

    def tool_create_excel_workbook(self, path, sheets):
        p = self._office_target(path, ".xlsx")
        if isinstance(sheets, str):
            sheets = json.loads(sheets)
        sheets = sheets if isinstance(sheets, list) else [sheets]
        summary = "\n".join(f"Blatt „{s.get('name', '?')}“: {len(s.get('rows') or [])} Zeilen"
                            for s in sheets if isinstance(s, dict))
        if not self._ok(tr('Excel-Arbeitsmappe erstellen?'), f"{p}\n\n{summary}"):
            return "Vom Nutzer abgelehnt."
        self._sichern(p)
        office.write_xlsx(p, sheets)
        return f"Excel-Arbeitsmappe gespeichert: {p} ({size_text(p.stat().st_size)})"

    def tool_create_presentation(self, path, slides, title="", subtitle=""):
        p = self._office_target(path, ".pptx")
        if isinstance(slides, str):
            slides = json.loads(slides)
        names = "\n".join(f"- {s.get('title', '')}" if isinstance(s, dict) else f"- {s}" for s in slides or [])
        if not self._ok(tr('PowerPoint erstellen?'), f"{p}\n\n{title}\n{names}"):
            return "Vom Nutzer abgelehnt."
        self._sichern(p)
        office.write_pptx(p, slides, title, subtitle)
        count = len(slides or []) + (1 if title else 0)
        return f"Präsentation mit {count} Folien gespeichert: {p} ({size_text(p.stat().st_size)})"

    def tool_create_pdf(self, path, markdown, title=""):
        p = self._office_target(path, ".pdf")
        if not self._ok(tr('PDF erstellen?'), f"{p}\n\n{preview((title + chr(10) * 2 if title else '') + markdown)}"):
            return "Vom Nutzer abgelehnt."
        self._sichern(p)
        pages = pdfsatz.write_pdf(p, markdown, title)
        return f"PDF mit {pages} Seite{'' if pages == 1 else 'n'} gespeichert: {p} ({size_text(p.stat().st_size)})"

    # ------------------------------------------------------------ Herunterladen, Zwischenablage

    def tool_download_file(self, url, path=""):
        info = web.download_info(str(url).strip())
        target = self._path(path or ".")
        if not path or target.is_dir() or str(path).rstrip().endswith(("/", "\\")):
            target = self._path(str(target / info["name"]))
        if target.is_dir():
            raise IsADirectoryError(f"{target} ist ein Ordner.")
        if info["size"] and info["size"] > DOWNLOAD_MAX:
            raise ToolError(f"Die Datei ist zu groß ({size_text(info['size'])}, höchstens {size_text(DOWNLOAD_MAX)}).")
        size = f"\n{size_text(info['size'])}" if info["size"] else ""
        verb = tr('überschreiben') if target.exists() else tr('speichern')
        if not self._ok(tr('Datei herunterladen und {0}?', verb), f"{info['url']}\n→ {target}{size}"):
            return "Vom Nutzer abgelehnt."
        self._sichern(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        n, ctype, final = web.download(info["url"], target, DOWNLOAD_MAX)
        hint = (" – als Programm/Skript ist sie als „aus dem Internet“ markiert"
                if target.suffix.lower() in dateien.EXEC_SUFFIXES else "")
        return f"Heruntergeladen: {target} ({size_text(n)}, {ctype}){hint}. Quelle: {final}"

    def tool_clipboard_read(self):
        files = filedrop.clipboard_files()
        text = None if files else filedrop.clipboard_text()
        image = not files and not text and filedrop.clipboard_has_image()
        if not (files or text or image):
            return "Die Zwischenablage ist leer (oder enthält nichts, was ich lesen kann)."
        shown = ("\n".join(files) if files else preview(text, 800) if text else tr('ein Bild'))
        if not self._ask_always(tr('Zwischenablage lesen?'), shown):  # kann Passwörter enthalten
            return "Vom Nutzer abgelehnt."
        if files:
            return "Kopierte Dateien:\n" + "\n".join(f"- {f}" for f in files)
        if text:
            return f"Text aus der Zwischenablage ({len(text)} Zeichen):\n{text}"
        if not self.vision:
            return "Die Zwischenablage enthält ein Bild – ohne Bildverständnis kann ich es nicht ansehen."
        img = images.save_clipboard()
        if not img:
            raise ToolError("Das Bild in der Zwischenablage ließ sich nicht lesen.")
        self._images.append(images.for_model(img))
        return "Bild aus der Zwischenablage – du siehst es mit diesem Ergebnis."

    def tool_clipboard_write(self, text):
        if not self._ok(tr('In die Zwischenablage kopieren?'), preview(str(text))):
            return "Vom Nutzer abgelehnt."
        filedrop.set_clipboard_text(str(text))
        return f"{len(str(text))} Zeichen liegen in der Zwischenablage – der Nutzer kann sie mit Strg+V einfügen."

    # ------------------------------------------------------------ Befehle

    def _cwd(self, cwd) -> Path:
        if self.team_local and cwd:  # Gastgeber: Befehle auch im gemeinsamen Projektordner
            p = Path(os.path.expandvars(str(cwd).strip().strip('"')))
            p = (p if p.is_absolute() else self.team_local / p).resolve()
            if (p == self.team_local or self.team_local in p.parents) and p.is_dir():
                return p
        d = self._path(cwd or ".")
        if not d.is_dir():
            raise NotADirectoryError(f"{d} ist kein Ordner.")
        return d

    def _opens_elsewhere(self, command, found: bool | None = None) -> bool:
        """Soll der Befehl eine Seite in einem anderen Browser öffnen, geht er erst beim zweiten Mal durch."""
        if not self.browser or command in self._elsewhere:
            return False
        if browser.opens_elsewhere(command) if found is None else found:
            self._elsewhere.add(command)
            return True
        return False

    def tool_run_command(self, command, cwd=".", timeout_seconds=None):
        d = self._cwd(cwd)
        if self._opens_elsewhere(command):
            return texte.ELSEWHERE
        timeout = max(5, min(int(timeout_seconds or self.cmd_timeout), 1800))
        title = tr('PowerShell-Befehl ausführen?') if plattform.WINDOWS else tr('Bash-Befehl ausführen?')
        if not self._ok(title, tr('Ordner: {0}\n\n{1}', d, command)):
            return "Vom Nutzer abgelehnt."
        venv = self._venv(d)
        out = _process_output(self._run(plattform.shell_argv(command), d, timeout, self._command_env(venv, command)))
        return out + (f"\n(lief in der Python-Umgebung {venv})" if venv else "")

    def _command_env(self, venv: Path | None, command) -> dict | None:
        env = umgebung.env(venv) if venv else None
        if self.browser and command not in self._elsewhere:  # manche Entwicklungsserver öffnen sonst von selbst einen
            env = dict(env or os.environ, BROWSER="none")
        return absturz.env(env) if absturz.starts_python(str(command)) else env

    def _run(self, argv: list[str], cwd: Path, timeout: float, env: dict | None = None) -> subprocess.CompletedProcess:
        """Wie subprocess.run, aber „Stopp“ beendet den Prozess samt Unterprozessen sofort."""
        p = plattform.popen(argv, bound=True, group=not plattform.WINDOWS, cwd=cwd, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, env=env)
        deadline = time.monotonic() + timeout
        while True:
            try:
                out, err = p.communicate(timeout=STOP_POLL)  # Wiederholen verliert keine Ausgabe
                return subprocess.CompletedProcess(argv, p.returncode, out, err)
            except subprocess.TimeoutExpired:
                stopped = self.stop is not None and self.stop.is_set()
                if not stopped and time.monotonic() < deadline:
                    continue
                plattform.kill_tree(p)
                out, err = p.communicate()
                if stopped:
                    note = "\n(Abgebrochen – vom Nutzer gestoppt.)".encode()
                    return subprocess.CompletedProcess(argv, p.returncode, out, err + note)
                raise subprocess.TimeoutExpired(argv, timeout) from None

    def tool_run_python(self, code, cwd="."):
        d = self._cwd(cwd)
        if self._opens_elsewhere(code, bool(re.search(r"\bwebbrowser\.(open|get)", str(code)))):
            return texte.ELSEWHERE
        if not self._ok(tr('Python-Code ausführen?'), tr('Ordner: {0}\n\n{1}', d, preview(code, 3000))):
            return "Vom Nutzer abgelehnt."
        venv = self._venv(d)
        exe = umgebung.python(venv) if venv else Path(umgebung.base_python())
        with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False, encoding="utf-8") as f:
            f.write(code)
        try:
            env = absturz.env(dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1"))
            r = self._run([str(exe), f.name], d, self.cmd_timeout, umgebung.env(venv, env) if venv else env)
        finally:
            Path(f.name).unlink(missing_ok=True)
        return _process_output(r)

    # ------------------------------------------------------------ Web-Werkzeuge (nur lesend)

    def tool_browser_oeffnen(self, url, neuer_tab=False):
        return self.browser.open(self._page_url(url), _flag(neuer_tab))

    def _page_url(self, raw) -> str:
        """Eine HTML-Datei aus den freigegebenen Ordnern wird zur Adresse, alles andere bleibt."""
        text = str(raw or "").strip().strip('"')
        first = re.split(r"[\\/]", text)[0]
        local = re.match(r"(?i)file:|[a-z]:[\\/]|[\\/~.]", text)  # eindeutig ein Pfad
        found = re.match(r"(?i)(.+?\.(?:x?html?|svg))(?=[?#]|$)", text)  # „#“ kann auch zum Namen eines Ordners gehören
        name = found[1] if found else re.split(r"[?#]", text)[0]
        if not local and (":" in first or not found):
            return text
        for path in dict.fromkeys((text, name)):
            try:
                file, root = self._page_file(path)
                return self.browser.serve(file, root) + text[len(path):]
            except (ToolError, OSError) as e:
                problem = e
        if local or "." not in first or first == name:
            raise problem
        return text  # example.org/index.html

    def _page_file(self, raw: str) -> tuple[Path, Path]:
        """(HTML-Datei oder die index.html eines Ordners, der freigegebene Ordner, in dem sie liegt)"""
        if raw.lower().startswith("file:"):
            raw = unquote(re.sub(r"(?i)^file:/+(?=[a-z]:)|^file://", "", raw))
        file = self._path(raw)
        file = file / "index.html" if file.is_dir() else file
        if not file.is_file():
            raise FileNotFoundError(f"{file} gibt es nicht.")
        if file.suffix.lower() not in webansicht.PAGES:
            raise ToolError("Nur HTML-Dateien und Adressen wie http://localhost:8000.")
        return file, max((r for r in self.roots if r in file.parents), key=lambda r: len(r.parts))

    def _browser_ok(self, title: str, text: str, tab) -> bool:
        """Klicken und Tippen im Browser: fragt jedes Mal, bei Seiten auf diesem PC nur einmal je Adresse und Antwort."""
        site = browser.own_site(self.browser.page(tab).get("url"))
        if site in self._own_sites:
            return True
        if site:
            text += "\n\n" + tr('Gilt für alle Aktionen auf {0} bis zum Ende dieser Antwort.', site)
        if not self._ok(title, text):
            return False
        if site:
            self._own_sites.add(site)
        return True

    def tool_browser_bild(self, ganze_seite=False, tab=None):
        path, text = self.browser.picture(_flag(ganze_seite), tab)
        self._images.append(images.for_model(path))
        return text

    def tool_browser_bedienen(self, aktionen=None, bild=True, tab=None):
        steps = steuerung.parse(aktionen)
        if not steps:
            return self.tool_browser_bild(tab=tab)
        if not self._browser_ok(tr('Im Browser klicken und tippen?'), self.browser.plan(steps, tab), tab):
            return "Vom Nutzer abgelehnt."
        text = self.browser.operate(steps, tab)
        return f"{text}\n\n{self.tool_browser_bild()}" if _flag(bild) else text

    def tool_browser_lesen(self, start=0, tab=None):
        return self.browser.read(int(start or 0), tab)

    def tool_browser_klicken(self, nr, tab=None):
        if not self._browser_ok(tr('Im Browser klicken?'), self.browser.describe(nr, tab), tab):
            return "Vom Nutzer abgelehnt."
        return self.browser.click(nr, tab)

    def tool_browser_eingeben(self, nr, text, enter=False, tab=None):
        if not self._browser_ok(tr('Im Browser eingeben?'), self.browser.describe(nr, tab) + "\n\n" + str(text), tab):
            return "Vom Nutzer abgelehnt."
        return self.browser.type(nr, text, _flag(enter), tab)

    def tool_browser_zurueck(self, tab=None):
        return self.browser.back(tab)

    def tool_browser_tabs(self, aktion, tab=None):
        return self.browser.tabs(aktion, tab)

    def tool_browser_nutzer_fragen(self, nachricht):
        return self.browser.ask_user(nachricht, self.stop)

    def tool_web_search(self, query):
        return web.search(query)

    def tool_fetch_url(self, url, start=0):
        return web.fetch(url, start=int(start or 0))

    # ------------------------------------------------------------ Bilder (nur mit Bildverständnis)

    def tool_view_image(self, path):
        p = self._path(path)
        images.check(p)
        self._images.append(images.for_model(p))
        return f"Bild {p.name} ({size_text(p.stat().st_size)}) – es ist diesem Ergebnis angehängt."

    def tool_take_screenshot(self):
        if not self.allow_all:  # fragt auch, wenn Aktionen sonst nicht bestätigt werden müssen
            answer = self._confirm(tr(
                'Bildschirmfoto aufnehmen?'), tr(
                'Das Modell möchte deinen Bildschirm sehen.\n\nMonhip wird dafür kurz minimiert. Das Bild bleibt auf '
                'deinem PC und wird mit dem Chat gespeichert.'))
            if answer == "all":
                self.allow_all = True
            elif answer != "yes":
                return "Vom Nutzer abgelehnt."
        path, w, h = self.screenshot()
        self._images.append(images.for_model(path))
        return f"Bildschirmfoto aufgenommen ({w} × {h} Pixel) – es ist diesem Ergebnis angehängt."

    # ------------------------------------------------------------ Programme bedienen (steuerung.py)

    def tool_fenster_liste(self):
        wins = steuerung.windows()
        if not wins:
            return "Keine Programmfenster gefunden."
        lines = []
        for w in wins[:40]:
            try:
                steuerung.check_allowed(w)
                lines.append("- " + steuerung.describe(w))
            except ToolError:
                lines.append("- " + steuerung.describe(w) + " · gesperrt")
        return "Offene Fenster (oberstes zuerst):\n" + "\n".join(lines)

    def tool_fenster_bedienen(self, fenster, aktionen=None, bild=True):
        win = steuerung.find(fenster)
        steuerung.check_allowed(win)
        steps = steuerung.parse(aktionen)
        if win["hwnd"] in self._refused:  # das Modell versuchte es sonst gleich erneut
            return "Vom Nutzer abgelehnt – für dieses Fenster in dieser Antwort nicht erneut versuchen."
        if win["hwnd"] not in self._controlled:
            what = f"„{win['title']}“ ({win['exe']})"
            plan = steuerung.summary(steps) if steps else tr('(nur ansehen)')
            # auch nach „Alle erlauben“: Tastatur und Maus wirken auf ein fremdes Programm
            if not self._ask_always(tr('Fenster bedienen?'), tr(
                    'Das Modell möchte das Fenster {0} mit Tastatur und Maus bedienen und Bilder davon sehen (bis zum '
                    'Ende dieser Antwort).\n\nBitte währenddessen nicht selbst tippen oder klicken – ein Klick in ein '
                    'anderes Fenster oder „Stopp“ bricht ab.\n\nErste Aktionen:\n{1}', what, plan)):
                self._refused.add(win["hwnd"])
                return "Vom Nutzer abgelehnt."
            self._controlled.add(win["hwnd"])
        done = steuerung.run(win, steps, self.stop)
        if not _flag(bild):
            return f"{done} Aktionen ausgeführt in {steuerung.describe(win)}."
        path, _w, _h = steuerung.capture(win)
        self._images.append(path)
        return (f"{done} Aktionen ausgeführt. Bild von {steuerung.describe(steuerung.find(win['hwnd']))} angehängt "
                "– Klickstellen relativ zum Bild angeben (x, y von 0 bis 1000).")

    # ------------------------------------------------------------ Teamwork: gemeinsamer Projektordner

    def tool_projekt_list(self, path=".", depth=2):
        return self.team("list", path=path, depth=depth)["text"]

    def tool_projekt_read(self, path, start_line=1, end_line=None):
        return self.team("read", path=path, start_line=start_line, end_line=end_line)["text"]

    def tool_projekt_search(self, pattern="*", text="", path="."):
        return self.team("search", pattern=pattern, text=text, path=path)["text"]

    def tool_projekt_write(self, path, content):
        if not self._ok(tr('Im Projektordner schreiben?'), f"{path}\n\n{preview(content)}"):
            return "Vom Nutzer abgelehnt."
        return self.team("write", path=path, content=content)["text"] + _syntax(str(path), content)

    def tool_projekt_edit(self, path, old_text, new_text):
        if not self._ok(tr(
            'Im Projektordner ändern?'), tr(
            '{0}\n\n– bisher –\n{1}\n\n– neu –\n{2}',
            path,
            preview(old_text, 800),
            preview(new_text, 800))):
            return "Vom Nutzer abgelehnt."
        return self.team("edit", path=path, old_text=old_text, new_text=new_text)["text"]

    def tool_projekt_mkdir(self, path):
        return self.team("mkdir", path=path)["text"]

    def tool_projekt_delete(self, path):
        if not self._ok(tr('Im Projektordner löschen?'), str(path)):
            return "Vom Nutzer abgelehnt."
        return self.team("delete", path=path)["text"]

    def _local_file(self, raw) -> tuple[Path, int]:
        p = self._path(raw)
        if not p.is_file():
            raise ToolError(f"{p} ist keine Datei.")
        size = p.stat().st_size
        if size > SHARE_MAX:
            raise ToolError(f"{p.name} ist zu groß ({size_text(size)}, höchstens {SHARE_MAX // 1024 ** 2} MB).")
        return p, size

    def tool_projekt_upload(self, local_path, path="", overwrite=False):
        src, size = self._local_file(local_path)
        target = str(path or "").strip() or src.name
        note = ("\n\n" + tr('Eine vorhandene Datei wird ersetzt (der Gastgeber hebt die alte Fassung auf).')
                if overwrite else "")
        if not self._ask_always(tr('Datei in den Projektordner hochladen?'), tr(
                '{0}  ({1})\n→ Projektordner „{2}“: {3}', src, size_text(size), self.team_info.get("name", ""),
                target) + note):
            return "Vom Nutzer abgelehnt."
        return self.team("upload", file=src, path=target, overwrite=bool(overwrite))["text"]

    @staticmethod
    def _host_tree(tree) -> tuple[str, str, list[tuple[str, int]]]:
        """Antwort des Gastgebers auf „tree“ prüfen → (Art, Basis, [(Pfad, Größe)]) – ein fremder Gastgeber könnte sonst
        mit „../“ neben den Zielordner schreiben."""
        def clean(raw, allow_dot=False) -> str:
            parts = raw.split("/") if isinstance(raw, str) else []
            if allow_dot and raw == ".":
                return raw
            if not parts or "\\" in raw or any(p in ("", ".", "..") or ":" in p for p in parts):
                raise ToolError("Der Gastgeber hat einen ungültigen Pfad gemeldet – abgebrochen.")
            return raw

        if not isinstance(tree, dict) or tree.get("kind") not in ("file", "dir") or not isinstance(tree.get("files"), list):
            raise ToolError("Unerwartete Antwort des Gastgebers.")
        kind, base = tree["kind"], clean(tree.get("base"), allow_dot=tree.get("kind") == "dir")
        files = []
        for item in tree["files"]:
            if not (isinstance(item, (list, tuple)) and len(item) == 2 and isinstance(item[1], int) and item[1] >= 0):
                raise ToolError("Unerwartete Antwort des Gastgebers.")
            rel = clean(item[0])
            if base != "." and not (rel == base or rel.startswith(base + "/")):
                raise ToolError("Der Gastgeber hat einen Pfad außerhalb des gewählten Ordners gemeldet – abgebrochen.")
            files.append((rel, item[1]))
        if kind == "file" and [rel for rel, _ in files] != [base]:
            raise ToolError("Unerwartete Antwort des Gastgebers.")
        return kind, base, files

    def tool_projekt_download(self, path=".", local_path=""):
        kind, base, files = self._host_tree(self.team("tree", path=path or "."))
        total = sum(size for _, size in files)
        if not files:
            return f"Im Projektordner unter „{base}“ gibt es keine Dateien."
        if total > DOWNLOAD_MAX:
            raise ToolError(f"Zusammen {size_text(total)} – zu viel auf einmal (höchstens {DOWNLOAD_MAX // 1024 ** 2} MB). "
                            "Bitte einen Unterordner oder einzelne Dateien holen.")
        project = re.sub(r'[<>:"/\\|?*]', "_", self.team_info.get("name") or "Projekt")
        if kind == "file":
            target = self._path(local_path) if local_path else self._path(Path(project) / base)
            if target.is_dir():
                target = target / Path(base).name
            plan = [(base, target)]
            where = target
        else:
            where = self._path(local_path) if local_path else self._path(Path(project) / ("" if base == "." else base))
            plan = [(rel, self._path(where / (rel if base == "." else rel[len(base) + 1:]))) for rel, _ in files]
            if any(where not in target.parents for _, target in plan):  # z. B. über eine Verknüpfung
                raise ToolError(f"Ein Ziel läge außerhalb von {where} – abgebrochen.")
        exists = sum(1 for _, t in plan if t.exists())
        if not self._ok(tr('Aus dem Projektordner auf deinen Rechner holen?'),
                        f"{len(plan)} {tr('Datei') if len(plan) == 1 else tr('Dateien')} ({size_text(total)}) → {where}"
                        + ("\n\n" + tr('Vorhandene Dateien, die überschrieben werden: {0}', exists) if exists else "")):
            return "Vom Nutzer abgelehnt."
        for rel, target in plan:
            self.team("download", path=rel, dest=target)
        return (f"{len(plan)} {'Datei' if len(plan) == 1 else 'Dateien'} ({size_text(total)}) nach {where} geholt."
                + (" Programme und Skripte darunter sind als „aus dem Internet“ markiert." if any(
                    Path(rel).suffix.lower() in dateien.EXEC_SUFFIXES for rel, _ in plan) else ""))

    def tool_datei_teilen(self, path):
        src, size = self._local_file(path)
        if not self.share:
            raise ToolError("Teilen geht gerade nicht (keine laufende Antwort im Raum).")
        if self.shared >= 10:
            raise ToolError("Höchstens 10 Dateien je Antwort.")
        if not self._ask_always(tr('Datei in den Chat schicken?'), tr(
                '{0}  ({1})\n\nAlle im Raum sehen sie unter der Antwort deiner KI und können sie herunterladen.',
                src, size_text(size))):
            return "Vom Nutzer abgelehnt."
        item = self.share(src)
        self.shared += 1
        return f"„{item['name']}“ ({size_text(size)}) ist geteilt – alle im Raum sehen die Datei unter deiner Antwort."

    def tool_datei_senden(self, path):
        src, size = self._local_file(path)
        if not self.send_file:
            raise ToolError("Dateien schicken geht nur bei Fernarbeit.")
        if not self._ask_always(tr('Datei an den PC schicken?'), tr(
                '{0}  ({1})\n\nSie landet dort im Ordner „Monhip-Fernarbeit“ unter den Downloads.', src,
                size_text(size))):
            return "Vom Nutzer abgelehnt."
        name = self.send_file(src)
        return f"„{name}“ ({size_text(size)}) ist beim PC angekommen."

    # ------------------------------------------------------------ Bilder (Teamwork)

    def tool_bild_erzeugen(self, beschreibung, format="quadrat", anzahl=1):
        text, count = self._image_args(beschreibung, anzahl)
        fmt = {"quadrat": "square", "hochformat": "portrait", "querformat": "landscape"}.get(
            str(format or "quadrat").strip().lower(), "square")
        if not self._ask_always(tr('Bild erzeugen und im Raum teilen?'), text + "\n\n" + tr(
                'Anzahl: {0}, Format: {1}. Alle im Raum sehen das Ergebnis unter der Antwort deiner KI.', count,
                format) + "\n" + tr(texte.UNLOAD_NOTE)):
            return "Vom Nutzer abgelehnt."
        return self.image_fn("create", text, count, fmt, None)

    def tool_bild_bearbeiten(self, anweisung, bild="", anzahl=1):
        text, count = self._image_args(anweisung, anzahl)
        name = str(bild or "").strip()
        if not self._ask_always(tr('Bild bearbeiten und im Raum teilen?'), f"{name or tr('Zuletzt geteiltes Bild')}: {text}"
                                "\n\n" + tr('Anzahl: {0}. Alle im Raum sehen das Ergebnis unter der Antwort deiner KI.',
                                           count) + "\n" + tr(texte.UNLOAD_NOTE)):
            return "Vom Nutzer abgelehnt."
        return self.image_fn("edit", text, count, None, name)

    def tool_video_erzeugen(self, beschreibung, format="", laenge=3, bild=""):
        if not self.video_fn:
            raise ToolError("Videos gehen gerade nicht (keine laufende Antwort im Raum).")
        text = str(beschreibung or "").strip()
        if not text:
            raise ToolError("Die Beschreibung ist leer.")
        try:
            seconds = max(1, min(5, int(laenge or 3)))
        except (TypeError, ValueError):
            seconds = 3
        fmt = {"querformat": "landscape", "hochformat": "portrait"}.get(str(format or "").strip().lower())
        name = str(bild or "").strip()
        start = tr('Startbild: {0}', name) + "\n\n" if name else ""
        if not self._ask_always(tr('Video erzeugen und im Raum teilen?'), start + text + "\n\n" + tr(
                '{0} Sekunden, Format: {1}. Das dauert einige Minuten; alle im Raum sehen das Video unter der Antwort '
                'deiner KI.', seconds, format or (tr('wie das Startbild') if name else "querformat"))
                + "\n" + tr(texte.UNLOAD_NOTE)):
            return "Vom Nutzer abgelehnt."
        return self.video_fn(text, seconds, fmt, name)

    def _image_args(self, text, count) -> tuple[str, int]:
        if not self.image_fn:
            raise ToolError("Bilder gehen gerade nicht (keine laufende Antwort im Raum).")
        text = str(text or "").strip()
        if not text:
            raise ToolError("Die Beschreibung ist leer.")
        try:
            count = max(1, min(4, int(count or 1)))
        except (TypeError, ValueError):
            count = 1
        return text, count

    # ------------------------------------------------------------ Experten-Modus

    def _expert(self, fn, *args):
        try:
            return fn(*args)
        except LookupError as e:
            raise ToolError(str(e)) from None

    def tool_experte_suchen(self, suchbegriffe, datei=""):
        return self._expert(self.expert.search, suchbegriffe, datei)

    def tool_experte_lesen(self, datei, von=1, bis=None):
        return self._expert(self.expert.read, datei, von, bis)

    def tool_experte_zusammenfassung(self, datei):
        return self._expert(self.expert.summary, datei)

    def tool_experte_liste(self, seite=1, filter=""):
        return self._expert(self.expert.listing, seite, filter)

    def tool_ordner_auswerten(self, ordner, schwerpunkt=""):
        folder = self._path(ordner)
        if not folder.is_dir():
            raise ToolError(f"{folder} ist kein Ordner.")
        focus = str(schwerpunkt or "").strip()
        if not self._ok(tr('Ordner auswerten (Experten-Modus)?'),
                        tr(
                            '{0}\n\nMonhip wertet alle Dokumente darin im Hintergrund aus – bei vielen Dateien kann '
                            'das Stunden dauern. Dieser Chat wird danach zum Experten für den Ordner.',
                            folder)
                        + ("\n\n" + tr('Schwerpunkt: {0}', focus) if focus else "")):
            return "Vom Nutzer abgelehnt."
        return self.expert_start(folder, focus)

    def tool_arbeitsstand_speichern(self, inhalt):
        """Ohne Rückfrage: nur eine Notiz in Monhips Daten."""
        text = str(inhalt or "").strip()
        if not text:
            raise ToolError("Der Arbeitsstand ist leer.")
        if len(text) > texte.NOTES_MAX:
            raise ToolError(f"Zu lang ({len(text)} Zeichen, höchstens {texte.NOTES_MAX}) – bitte knapper zusammenfassen.")
        return self.notes(text)

    # ohne Rückfrage: nur Koordination im Raum

    def tool_aufgabe_anlegen(self, text, fuer=""):
        return self.room.task("add", text=text, owner=fuer)

    def tool_aufgabe_uebernehmen(self, nr):
        return self.room.task("claim", nr=nr)

    def tool_aufgabe_erledigt(self, nr, ergebnis=""):
        return self.room.task("done", nr=nr, note=ergebnis)

    def tool_aufgaben_liste(self):
        return self.room.task_list()

    def tool_status_setzen(self, text=""):
        return self.room.status(text)

    def tool_ki_fragen(self, ki, frage):
        return self.room.ask(ki, frage)

    def pop_images(self) -> list[Path]:
        found, self._images = self._images, []
        return found

    def pop_made(self) -> list[dict]:
        found, self._made = self._made, []
        return found

    # ------------------------------------------------------------ Rechnen

    def tool_rechnen(self, ausdruck):
        return rechner.rechnen(ausdruck)

    # ------------------------------------------------------------ Aufräumen: Dateien ordnen, Speicher, PDFs, Bilder

    def tool_dateien_ordnen(self, verschiebungen, ordner="."):
        base = self._path(ordner)
        moves = ordnen.plan(base, verschiebungen, self._path, self.roots)
        if not moves:
            return "Nichts zu tun – alles liegt schon am Ziel."
        if not self._ok(tr('{0} Einträge verschieben bzw. umbenennen?', len(moves)), ordnen.preview(moves, base)):
            return "Vom Nutzer abgelehnt."
        done, errors = ordnen.ausfuehren(moves, before_move=self.checkpoint.save_move if self.checkpoint else None,
                                         before_dir=self._neue_ordner)
        out = f"{done} von {len(moves)} Einträgen verschoben bzw. umbenannt."
        if errors:
            out += f"\n{len(errors)} Fehler (z. B. Datei geöffnet):\n" + "\n".join(f"- {e}" for e in errors[:15])
        return out + "\nRückgängig: checkpoint_zurueck (ohne nr in der nächsten Antwort)."

    def tool_speicher_analysieren(self, ordner=".", doppelte=False):
        raw = os.path.expandvars(os.path.expanduser(str(ordner or ".").strip().strip('"')))
        try:
            root = self._path(raw)
        except PermissionError:  # nur Namen und Größen, nach Rückfrage
            root = Path(raw).resolve()
            if not Path(raw).is_absolute():
                raise
            if not self._ask_always(tr('Speicherplatz außerhalb der freigegebenen Ordner ansehen?'), tr(
                    '{0}\n\nDas Modell sieht dabei nur Namen und Größen von Ordnern und Dateien, keine Inhalte. Es wird '
                    'nichts verändert.', root)):
                return "Vom Nutzer abgelehnt."
        if not root.is_dir():
            raise NotADirectoryError(f"{root} ist kein Ordner.")
        return speicher.analyse(root, duplicates=_flag(doppelte))

    def tool_pdf_bearbeiten(self, aktion, dateien, ziel, seiten="", grad=None):
        aktion = str(aktion or "").strip().lower().replace("ü", "ue")
        if aktion not in ("zusammenfuegen", "seiten", "aufteilen", "drehen"):
            raise ToolError("aktion muss zusammenfuegen, seiten, aufteilen oder drehen sein.")
        paths = [self._path(d) for d in ([dateien] if isinstance(dateien, str) else dateien or [])]
        if aktion == "zusammenfuegen" and len(paths) < 2:
            raise ToolError("Zum Zusammenfügen mindestens zwei PDFs angeben.")
        if aktion != "zusammenfuegen" and len(paths) != 1:
            raise ToolError(f"Für {aktion} genau eine PDF angeben.")
        for p in paths:
            if not p.is_file():
                raise FileNotFoundError(f"{p} gibt es nicht.")
        turn = int(grad or 0) % 360 if aktion == "drehen" else 0
        if aktion == "drehen" and turn not in (90, 180, 270):
            raise ToolError("grad muss 90, 180 oder 270 sein.")
        docs = [pdfwerk.Document(p) for p in paths]  # vor der Rückfrage: kaputte PDFs gleich melden
        target = self._path(ziel)
        if aktion != "aufteilen" and target.is_dir():
            target = target / f"{paths[0].stem} ({aktion}).pdf"
        elif aktion != "aufteilen" and target.suffix.lower() != ".pdf":
            target = target.with_name(target.name + ".pdf")
        doc = docs[0]
        if aktion == "zusammenfuegen":
            items = [(d, i, 0) for d in docs for i in range(len(d.pages))]
            what = ("{0} PDFs ({1} Seiten) zusammenfügen", len(docs), len(items))  # (Text, Werte) für tr
        else:
            pick = pdfwerk.auswahl(seiten, len(doc.pages))
            if aktion == "drehen":
                chosen = set(pick)
                items = [(doc, i, turn if i in chosen else 0) for i in range(len(doc.pages))]
                what = ("{0} von {1} Seiten um {2}° drehen", len(chosen), len(doc.pages), turn)
            else:
                items = [(doc, i, 0) for i in pick]
                what = (("{0} Seiten als einzelne PDFs", len(items)) if aktion == "aufteilen"
                        else ("{0} von {1} Seiten übernehmen", len(items), len(doc.pages)))
        if aktion == "aufteilen":
            if target.exists() and not target.is_dir():
                raise ToolError(f"{target} ist eine Datei – bei aufteilen ist ziel ein Ordner.")
            outputs = [(target / f"{paths[0].stem} - Seite {it[1] + 1}.pdf", [it]) for it in items]
        else:
            outputs = [(target, items)]
        exists = [o for o, _ in outputs if o.exists()]
        names = ", ".join(p.name for p in paths)
        overwritten = tr('\n\nWird überschrieben: {0}', ", ".join(o.name for o in exists[:5])) if exists else ""
        if not self._ok(tr('PDF bearbeiten?'), tr('{0}\n\nAus: {1}\nNach: {2}', tr(*what), names, target) + overwritten):
            return "Vom Nutzer abgelehnt."
        if aktion == "aufteilen":
            self._neue_ordner(target)
        for out, its in outputs:
            self._sichern(out)
            pdfwerk.write(out, its)
        if aktion == "aufteilen":
            return f"{len(outputs)} PDFs angelegt in {target}:\n" + "\n".join(f"- {o.name}" for o, _ in outputs[:20])
        return f"{what[0].format(*what[1:])}: {target} ({len(items)} Seiten, {size_text(target.stat().st_size)})"

    def tool_bilder_bearbeiten(self, dateien, ziel="", max_kante=None, format="", qualitaet=None, drehen=None):
        opts = bildwerk.options(max_kante, format, qualitaet, drehen)
        files = bildwerk.collect(dateien, self._path)
        target = self._path(ziel) if ziel else self._path(files[0].parent / "bearbeitet")
        if target.exists() and not target.is_dir():
            raise ToolError(f"{target} ist eine Datei – ziel muss ein Ordner sein.")
        jobs = bildwerk.plan(files, target, opts)
        names = "\n".join(s.name for s, _ in jobs[:10]) + ("\n" + tr('…und {0} weitere', len(jobs) - 10) if len(jobs) > 10 else "")
        if not self._ok(tr('{0} Bilder bearbeiten?', len(jobs)), tr(
                '{0}\nZiel: {1}\nDie Originale bleiben unverändert.\n\n{2}', bildwerk.describe(opts), target, names)):
            return "Vom Nutzer abgelehnt."
        self._neue_ordner(target)
        for _, dst in jobs:
            self._sichern(dst)
        done, errors = bildwerk.run(jobs, opts, self.stop)
        return bildwerk.summary(done, errors, target)

    def tool_netzwerk_ansehen(self, bereich="dieser_pc"):
        return netzwerk.report(str(bereich or "dieser_pc"), ask=self._ok)

    def _venv(self, d: Path) -> Path | None:
        """Python-Umgebung des Projekts (in d oder darüber, innerhalb der Freigabe)."""
        return umgebung.find(d, self.roots + ([self.team_local] if self.team_local else []))

    def tool_tests_ausfuehren(self, path=".", befehl="", filter="", timeout_seconds=None):
        d = self._cwd(path)
        venv = self._venv(d)
        if befehl:
            kind, command = "eigener Befehl", str(befehl)
        else:
            found = testlauf.detect(d, umgebung.base_python(), str(umgebung.python(venv)) if venv else None,
                                    str(filter or ""))
            if not found:
                raise ToolError(f"In {d} erkenne ich kein Testsystem (pytest, unittest, npm, cargo, go, dotnet, "
                                "Maven, Gradle) – gib den Testbefehl mit befehl an.")
            kind, command = found
        timeout = max(10, min(int(timeout_seconds or max(600, self.cmd_timeout)), 1800))
        if not self._ok(tr('Tests ausführen?'), tr('Ordner: {0}\n\n{1}', d, command)):
            return "Vom Nutzer abgelehnt."
        env = dict(umgebung.env(venv) if venv else os.environ, CI="1", PYTHONIOENCODING="utf-8", FORCE_COLOR="0",
                   NO_COLOR="1")  # npm-Testprogramme warten sonst auf Eingaben
        t = time.monotonic()
        r = self._run(plattform.shell_argv(command), d, timeout, env)
        out = (r.stdout + r.stderr).decode("utf-8", "replace")
        return _head_tail(testlauf.summarize(kind, command, r.returncode, out, time.monotonic() - t, d, self.roots))

    def tool_bauen_pruefen(self, path=".", befehl="", timeout_seconds=None):
        d = self._cwd(path)
        venv = self._venv(d)
        steps = [bauen.Step("Eigener Befehl", str(befehl))] if befehl else bauen.detect(
            d, umgebung.base_python(), str(umgebung.python(venv)) if venv else None)
        if not steps:
            inside = bauen.nested(d, umgebung.base_python())
            raise ToolError(f"In {d} erkenne ich nichts zum Bauen – " + (
                "Projekte gibt es in: " + ", ".join(inside) + "; path entsprechend angeben." if inside else
                "gib den Befehl mit befehl an."))
        commands = [s.command for s in steps if s.command]
        if commands and not self._ok(tr('Bauen und prüfen?'), tr('Ordner: {0}\n\n{1}', d, "\n".join(commands))):
            return "Vom Nutzer abgelehnt."
        timeout = max(10, min(int(timeout_seconds or max(600, self.cmd_timeout)), 1800))
        env = bauen.environment(umgebung.env(venv) if venv else dict(os.environ))
        parts = []
        for step in steps:
            t = time.monotonic()
            if not step.command:
                parts.append(bauen.python_report(d, *bauen.check_python(d, self.stop), time.monotonic() - t, self.roots))
            elif step.program and not shutil.which(step.program, path=env.get("PATH")):
                parts.append(f"{step.kind}: {step.program} ist hier nicht installiert.")
            elif bauen.missing_packages(d, step):
                parts.append(f"{step.kind}: node_modules fehlt – zuerst npm install in {d}.")
            else:
                r = self._run(plattform.shell_argv(step.command), d, timeout, env)
                out = (r.stdout + r.stderr).decode("utf-8", "replace")
                parts.append(bauen.summarize(step, r.returncode, out, time.monotonic() - t, d, self.roots))
        return _head_tail("\n\n".join(parts))

    def tool_webseite_ansehen(self, seite, ansicht="beide", ganze_seite=False):
        seite, views, file, root = str(seite or "").strip().strip('"'), webansicht.views_for(ansicht), None, None
        if re.match(r"(?i)https?://|localhost\b|127\.0\.0\.1\b|\[::1\]", seite):
            seite, port = lokalweb.check_url(seite)
            if not self._local_port(port, seite):
                return "Vom Nutzer abgelehnt."
        else:
            file, root = self._page_file(seite)
        shots, text = webansicht.look(seite, views, _flag(ganze_seite), file, root, self._page_network(), self.vision,
                                      self.stop)
        self._images += [images.for_model(p) for p in shots]
        return text

    def _page_network(self) -> str:
        """Was eine eigene Seite aus dem Internet laden darf (z. B. Schriften): wie die Websuche."""
        if not self.web:
            return "off"
        if not web.tor_enabled():
            return "direct"
        port = web.find_tor()
        return f"tor:{port}" if port else "off"

    def tool_nutzer_fragen(self, frage, antworten=None):
        question = str(frage or "").strip()
        if not question:
            raise ToolError("Die Frage fehlt.")
        if isinstance(antworten, str):
            antworten = [a.strip(" -•\t") for a in re.split(r"[\n;|]", antworten)]
        answers = [" ".join(str(a.get("text") or a.get("antwort") or "" if isinstance(a, dict) else a).split())
                   for a in antworten or []]
        answers = [a[:200] for a in dict.fromkeys(answers) if a][:6]
        answer = self.ask_user(question[:800], answers, self.stop)
        return STOPPED if answer is None else texte.ANSWER + answer

    # ------------------------------------------------------------ Eigene Werkzeuge

    def tool_eigenes_werkzeug(self, aktion, name="", beschreibung="", code="", beispiel=None):
        if aktion == "ansehen":
            return eigenwerkzeuge.details(eigenwerkzeuge.get(name)) if name else eigenwerkzeuge.listing()
        if aktion == "loeschen":
            own = eigenwerkzeuge.get(name)
            if not self._ask_always(tr('Eigenes Werkzeug löschen?'), f"{own.name}\n\n{own.description}"):
                return "Vom Nutzer abgelehnt."
            eigenwerkzeuge.remove(own.name)
            return f"Gelöscht: {own.name} (der Code liegt im Papierkorb)."
        if aktion != "speichern":
            raise ToolError("aktion ist speichern, ansehen oder loeschen.")
        own = eigenwerkzeuge.draft(name, beschreibung, code)
        if isinstance(beispiel, str):
            beispiel = json.loads(beispiel) if beispiel.strip() else None
        if beispiel is not None:
            eigenwerkzeuge.check_args(own, beispiel)
        known = any(o.name == own.name for o in eigenwerkzeuge.items())
        text = tr('{0}\n{1}\n\nArgumente: {2}', own.name, own.description, eigenwerkzeuge.signature(own))
        if beispiel is not None:
            text += "\n" + tr('Probelauf gleich nach der Freigabe mit: {0}', json.dumps(beispiel, ensure_ascii=False))
        if self.stop is not None and self.stop.is_set():
            return STOPPED
        answer = self.approve(tr('Eigenes Werkzeug ersetzen?') if known else tr('Eigenes Werkzeug freigeben?'),
                              f"{text}\n\n{own.code}")
        if answer not in ("yes", "free") or (self.stop is not None and self.stop.is_set()):
            return "Vom Nutzer abgelehnt."
        done = f"Gespeichert: {own.tool} – steht in neuen Chats bereit, in diesem noch nicht."
        if beispiel is not None:
            r = self._start_own(own, beispiel)
            if r.returncode:
                raise ToolError("Der Probelauf ist fehlgeschlagen, nichts gespeichert:\n" + _process_output(r))
            done += "\nProbelauf:\n" + _output(r)
        eigenwerkzeuge.save(dataclasses.replace(eigenwerkzeuge.signed(own, self.author), ask=answer != "free"))
        return done

    def _run_own(self, name: str, args: dict) -> str:
        own = eigenwerkzeuge.get(name)  # der Nutzer kann es inzwischen geändert, ausgeschaltet oder gelöscht haben
        if not own.active:
            raise ToolError("Der Nutzer hat dieses Werkzeug ausgeschaltet.")
        eigenwerkzeuge.check_args(own, args)
        if own.changed:
            answer = self.approve(tr('Eigenes Werkzeug freigeben?'), tr(
                '{0} – der Code wurde seit der letzten Freigabe geändert.', own.name) + f"\n\n{own.code}")
            if answer not in ("yes", "free"):
                return "Vom Nutzer abgelehnt."
            own = dataclasses.replace(own, ask=answer != "free", changed=False)
            eigenwerkzeuge.save(own)
        if own.ask and not self._ok(tr('Eigenes Werkzeug „{0}“ ausführen?', own.name),
                                    format_args(json.dumps(args, ensure_ascii=False))):
            return "Vom Nutzer abgelehnt."
        r = self._start_own(own, args)
        if r.returncode:
            raise ToolError(_process_output(r))
        return _output(r)

    def _start_own(self, own, args: dict) -> subprocess.CompletedProcess:
        with tempfile.TemporaryDirectory(prefix="werkzeug-") as tmp:
            script, given = Path(tmp) / f"{own.name}.py", Path(tmp) / "argumente.json"
            script.write_text(own.code, encoding="utf-8")
            given.write_text(json.dumps(args), encoding="utf-8")
            env = absturz.env(dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1"))
            return self._run(eigenwerkzeuge.command(umgebung.base_python(), script, given), self._cwd("."),
                             max(eigenwerkzeuge.TIMEOUT, self.cmd_timeout), env)

    def tool_python_umgebung(self, path=".", pakete=None):
        d = self._cwd(path)
        if isinstance(pakete, str):
            pakete = [x for x in re.split(r"[,\s]+", pakete) if x]
        umgebung.pip_args(d, pakete)  # Namen prüfen, bevor gefragt wird
        have = self._venv(d)
        text = tr('Ordner: {0}', d) + "\n\n" + (tr('Umgebung: {0}', have) if have else
                                                 tr('Neue Umgebung: {0}', d / ".venv"))
        if pakete:
            text += "\n" + tr('Pakete (aus dem Internet): {0}', ", ".join(map(str, pakete)))
        if not self._ok(tr('Python-Umgebung einrichten?'), text):
            return "Vom Nutzer abgelehnt."
        return umgebung.setup(d, pakete, self._run)

    def tool_webserver_pruefen(self, url, methode="GET", daten=None):
        url, port = lokalweb.check_url(url)
        if not self._local_port(port, url):
            return "Vom Nutzer abgelehnt."
        return lokalweb.fetch(url, str(methode or "GET"), daten)

    def _local_port(self, port: int, url: str) -> bool:
        if port not in self._web_ports:
            if not self._ok(tr('Lokalen Webserver abrufen?'), tr(
                    '{0}\n\nNur Adressen auf diesem PC. Monhip fragt einmal je Port und Antwort.', url)):
                return False
            self._web_ports.add(port)
        return True

    def tool_system_ansehen(self, art="ueberblick", suche=""):
        return systemblick.report(str(art or "ueberblick"), str(suche or ""))

    def tool_systemprotokoll(self, stunden=48):
        return systemblick.log_report(int(stunden or 48))

    def _program(self, raw) -> Path:
        """Programm aus einem freigegebenen Ordner oder dem Chat (Anhänge nennt das Modell nur beim Namen)."""
        name = str(raw or "").strip().strip('"')
        attached = self.attached().get(name) if self.attached else None
        path = Path(attached) if attached else self._path(name)
        if not path.exists():
            raise FileNotFoundError(f"{path} gibt es nicht.")
        return path

    def tool_programm_ansehen(self, path, suche=""):
        return programmblick.report(self._program(path), str(suche or ""))

    def tool_programm_dekompilieren(self, path, name="", suche="", ziel="", start=1):
        given = self._program(path)
        if given.is_dir():
            raise ToolError("Das ist ein Ordner – programm_ansehen zeigt, welche Programme darin liegen.")
        src, note = dekompiler.source(given), ""
        if src != given:
            try:
                self._path(str(src))
            except PermissionError:
                raise ToolError(f"Der eigentliche Code steckt in {src.name} neben dem Programm. Bitte den Nutzer, "
                                "diese Datei anzuhängen oder den Ordner freizugeben.") from None
            note = f"(Code aus {src.name})\n"
        target = self._path(ziel) if ziel else None
        if target and target.exists() and (not target.is_dir() or any(target.iterdir())):
            raise ToolError(f"{target} ist schon belegt – bitte einen neuen Ordner nennen.")
        tool = dekompiler.needed(src)
        if tool and not dekompiler.find(tool):  # wird erst bei Bedarf geladen
            plan = dekompiler.plan(tool)
            if not self._ask_always(tr('Decompiler herunterladen?'), dekompiler.question(plan)):
                return "Vom Nutzer abgelehnt."
            dekompiler.install(plan, lambda done, total: self.progress(
                tr('Decompiler wird heruntergeladen: {0} %', done * 100 // max(1, total))),
                self.stop or threading.Event())
        if target:
            if not self._ok(tr('Quelltext speichern?'), f"{src}\n→ {target}"):
                return "Vom Nutzer abgelehnt."
            self._sichern(target)
            return note + dekompiler.export(src, target, str(suche or ""), self.stop, self.progress)
        return note + dekompiler.decompile(src, str(name or ""), str(suche or ""), int(start or 1), self.stop,
                                           self.progress)

    def tool_code_gliederung(self, path="."):
        return quelltext.outline(self._path(path), dateien.SKIP_DIRS)

    def tool_geraete_ansehen(self, art="alle"):
        return geraete.report(str(art or "alle"), roots=self.roots, serial_tool="seriell" in self._allowed)

    def tool_seriell(self, port, baud=9600, senden=None, zeilenende="LF", lesen_ms=2000, warten_ms=None):
        try:
            name, _ = seriell.normalize(port)
            text = f"{name} mit {int(baud or 9600)} Baud"
            if senden:
                body = tr('{0}\n\nSenden: {1}', text, preview(str(senden), 800))
            else:
                body = tr('{0} – nur lesen', text)
            if not self._ok(tr('Serielles Gerät ansprechen?'), body + "\n\n" + tr(
                    'Viele Boards und 3D-Drucker starten beim Öffnen des Anschlusses neu.')):
                return "Vom Nutzer abgelehnt."
            return _head_tail(seriell.talk(port, baud, str(senden) if senden else None, str(zeilenende or "LF"),
                                           lesen_ms, warten_ms, stop=self.stop))
        except (ToolError, ValueError) as e:
            raise ToolError(str(e)) from None

    def tool_hoerbuch_erstellen(self, path, kapitel="", seiten="", ziel="", vorschau=False):
        src = self._path(path)
        if not src.is_file():
            raise FileNotFoundError(f"{src} gibt es nicht.")
        if src.suffix.lower() != ".pdf":
            raise ToolError("Hörbücher gehen nur aus PDF-Dateien.")
        if not self.audiobook_fn:
            raise ToolError("Hörbücher gibt es nur im Chat.")
        target = self._path(ziel) if ziel else self._path(src.parent / f"{src.stem} (Hörbuch)")
        if target.exists() and not target.is_dir():
            raise ToolError(f"{target} ist eine Datei – ziel muss ein Ordner sein.")
        return self.audiobook_fn(src, str(kapitel or ""), str(seiten or ""), target, _flag(vorschau), self._ok)

    def tool_grafiken_erstellen(self, stil="", grafiken=None):
        orders = graphics.read_orders(grafiken, self._path)
        if not self.graphics_fn:
            raise ToolError("Grafiken gibt es nur im Chat.")
        text, overview, made = self.graphics_fn(orders, str(stil or ""), self._ok, self._sichern)
        self._images += [overview] if overview else []
        self._made += made
        return text

    # ------------------------------------------------------------ Arbeitsplan

    def tool_plan_setzen(self, schritte):
        return arbeitsplan.render(arbeitsplan.normalize(schritte))

    # ------------------------------------------------------------ Checkpoints (Rückgängig)

    def tool_checkpoints_liste(self):
        found = checkpoints.recent()
        if not found:
            return "Noch keine Checkpoints – bisher wurden keine Dateien geändert."
        own = self.checkpoint.nr if self.checkpoint else None
        return "Checkpoints (neueste zuerst):\n" + "\n".join(
            checkpoints.describe(c, note=" (diese Antwort)" if c["nr"] == own else "") for c in found)

    def tool_checkpoint_zurueck(self, nr=None):
        own = self.checkpoint.nr if self.checkpoint else None
        if nr in (None, ""):
            earlier = [c for c in checkpoints.recent(5) if c["nr"] != own]
            if not earlier:
                raise ToolError("Es gibt keinen früheren Checkpoint – in den letzten Antworten wurden keine "
                                "Dateien geändert.")
            nr = earlier[0]["nr"]
        nr = int(str(nr).strip().lstrip("#[").rstrip("]"))
        # Gesehen: zweimal dasselbe zurücksetzen, dann den eigenen Checkpoint – das holte die Änderungen wieder zurück
        if nr in self._restored:
            return f"Der Stand vor Checkpoint [{nr}] ist in dieser Antwort schon wiederhergestellt – nichts weiter zu tun."
        if nr == own and self._restored:
            raise ToolError(f"Checkpoint [{nr}] hält den Stand von vor dem Rückgängigmachen in dieser Antwort – ihn "
                            "wiederherzustellen hieße, die Änderungen zurückzuholen. Das nur, wenn der Nutzer es in "
                            "einer neuen Nachricht ausdrücklich möchte.")
        data = checkpoints.load(nr)
        for e in data.get("eintraege", []):
            for key in ("pfad", "von"):  # nur, solange die Ordner noch freigegeben sind
                if key in e:
                    self._path(e[key])
        if not self._ok(tr('Änderungen rückgängig machen?'), tr(
                'Diesen Stand wiederherstellen:\n\n{0}', checkpoints.describe(data, max_paths=20, ui=True))):
            return "Vom Nutzer abgelehnt."
        lines = checkpoints.restore(nr, plattform.recycle, before=self.checkpoint)
        self._restored.add(nr)
        undo = ("\nDie Dateien sind jetzt auf diesem Stand – nichts weiter zu tun."
                + (f" Möchte der Nutzer das später selbst zurücknehmen: in einer neuen Antwort checkpoint_zurueck mit "
                   f"nr={self.checkpoint.nr}." if self.checkpoint and self.checkpoint.nr not in (None, nr) else ""))
        return f"Stand vor Checkpoint [{nr}] wiederhergestellt:\n" + "\n".join(lines) + undo

    # ------------------------------------------------------------ Hintergrund-Prozesse

    def tool_prozess_starten(self, command, cwd=".", name=""):
        d = self._cwd(cwd)
        if self._opens_elsewhere(command):
            return texte.ELSEWHERE
        if not self._ok(tr('Im Hintergrund starten?'), tr(
                'Ordner: {0}\n\n{1}\n\nLäuft weiter, bis er sich selbst beendet, gestoppt oder Monhip geschlossen wird.',
                d, command)):
            return "Vom Nutzer abgelehnt."
        venv = self._venv(d)
        p = prozesse.start(plattform.shell_argv(command), d, name or command, env=self._command_env(venv, command))
        p.wait_end(3)  # Adresse des Servers, sofortige Fehler
        return (f"Prozess [{p.nr}] „{p.name}“ – {p.status()}\n{p.read_new() or '(noch keine Ausgabe)'}\n\n"
                f"Weiter mit prozess_ausgabe nr={p.nr}, beenden mit prozess_stoppen nr={p.nr}.")

    def tool_prozess_ausgabe(self, nr=None, warten=0):
        if nr in (None, ""):
            return prozesse.listing()
        p = prozesse.get(nr)
        out = p.read_new(warten)
        return f"Prozess [{p.nr}] „{p.name}“ – {p.status()}\n{out or '(keine neue Ausgabe)'}"

    def tool_prozess_stoppen(self, nr):
        p = prozesse.get(nr)
        if not p.running():
            return f"Prozess [{p.nr}] „{p.name}“ ist schon {p.status()}."
        p.stop()
        rest = p.read_new()
        return f"Prozess [{p.nr}] „{p.name}“ gestoppt." + (f"\nLetzte Ausgabe:\n{rest}" if rest else "")

    # ------------------------------------------------------------ Git & GitHub

    def _repo(self, path=".") -> Path:
        """Wurzel des Git-Repositorys – sie muss selbst in einem freigegebenen Ordner liegen."""
        p = self._path(path)
        return self._path(gitwork.toplevel(p if p.is_dir() else p.parent))

    def _repo_files(self, repo: Path, files) -> list[str]:
        """Dateien relativ zum Repository (müssen darin liegen)."""
        rel = []
        for f in [files] if isinstance(files, str) else files or []:
            p = (repo / str(f).strip().strip('"')).resolve()
            if p != repo and repo not in p.parents:
                raise ToolError(f"{f} liegt nicht im Repository {repo}.")
            rel.append(p.relative_to(repo).as_posix())
        return rel

    def _ask_always(self, title: str, text: str) -> bool:
        """Für alles, was nach außen wirkt (Datei verlässt den Rechner, Push) oder über die Freigaben hinausgeht: fragt
        immer, „Alle“ gilt nur für diese Aktion."""
        if not self.always_ask or self._granted:
            return True
        return self._confirm(title, text) in ("yes", "all")

    def tool_git_status(self, path="."):
        repo = self._repo(path)
        status = gitwork.out(repo, "status", "--short", "--branch")
        r = gitwork.run(repo, "log", "--oneline", "-n", "5")
        log = gitwork.text(r) if not r.returncode else "(noch keine Commits)"
        remotes = sorted({f"{name} {gitwork.safe_url(url)}" for name, url, *_ in
                          (ln.split() for ln in gitwork.out(repo, "remote", "-v").splitlines()) if url})
        return (f"Repository: {repo}\n{status}\n\nLetzte Commits:\n{log}\n\nRemotes:\n"
                + ("\n".join(remotes) or "(keine – noch nicht mit GitHub verbunden)"))

    def tool_git_diff(self, path=".", file="", commit=""):
        repo = self._repo(path)
        only = ["--", *self._repo_files(repo, file)] if file else []
        commit = str(commit or "").strip()
        if commit:
            if commit.startswith("-"):
                raise ToolError(f"'{commit}' ist kein Commit.")
            diff = gitwork.out(repo, "show", "--stat", "--patch", commit, *only)
        else:
            has_head = not gitwork.run(repo, "rev-parse", "--verify", "-q", "HEAD").returncode
            diff = gitwork.out(repo, "diff", "--stat", "--patch", *(["HEAD"] if has_head else ["--cached"]), *only)
            new = gitwork.out(repo, "ls-files", "--others", "--exclude-standard", *only)
            if new:
                diff += "\n\nNeue Dateien (noch nicht in Git – Inhalt mit read_file ansehen):\n" + new
        if len(diff) > texte.GIT_DIFF_MAX:
            diff = diff[:texte.GIT_DIFF_MAX] + "\n…(gekürzt – einzelne Dateien mit file ansehen)"
        return diff or "Keine Änderungen."

    def tool_git_commit(self, message, path=".", files=None):
        repo = self._repo(path)
        message = str(message or "").strip()
        if not message:
            raise ToolError("Die Commit-Nachricht fehlt.")
        rel = self._repo_files(repo, files)
        for key in ("user.name", "user.email"):
            if gitwork.run(repo, "config", key).returncode:
                raise ToolError("Git kennt Name bzw. E-Mail des Nutzers noch nicht. Bitte den Nutzer, das einmal "
                                "einzurichten: git config --global user.name \"Vorname Nachname\" und "
                                "git config --global user.email \"name@example.com\".")
        changes = gitwork.out(repo, "status", "--short", "--", *rel)
        if not changes:
            return "Nichts zu committen – keine Änderungen" + (" an diesen Dateien." if rel else ".")
        branch = gitwork.out(repo, "branch", "--show-current") or tr('(kein Branch)')
        if not self._ok(tr('Commit anlegen?'), tr('{0}  ·  Branch {1}\n\n{2}\n\n{3}', repo, branch, message,
                                                 preview(changes, 2000))):
            return "Vom Nutzer abgelehnt."
        gitwork.out(repo, "add", "--all", "--", *rel)
        gitwork.out(repo, "commit", "-m", message, *(["--", *rel] if rel else []), timeout=300)
        return "Commit angelegt: " + gitwork.out(repo, "log", "--oneline", "-n", "1")

    def tool_git_branch(self, name, path=".", create=False):
        repo = self._repo(path)
        name = gitwork.check_branch_name(name)
        create = _flag(create)
        exists = not gitwork.run(repo, "rev-parse", "--verify", "-q", f"refs/heads/{name}").returncode
        if create and exists:
            raise ToolError(f"Den Branch '{name}' gibt es schon – ohne create zu ihm wechseln.")
        if not self._ok(tr('Neuen Branch anlegen?') if create else tr('Branch wechseln?'), f"{repo}\n\n→ {name}"):
            return "Vom Nutzer abgelehnt."
        r = gitwork.run(repo, "switch", *(["-c"] if create else []), name)
        if r.returncode:
            raise ToolError(gitwork.text(r) + "\n\nUncommittete Änderungen vorher committen oder den Nutzer fragen.")
        return f"Jetzt auf Branch '{name}'." + (f"\n{gitwork.text(r)}" if gitwork.text(r) else "")

    def tool_git_pull(self, path="."):
        repo = self._repo(path)
        branch = gitwork.current_branch(repo)
        up = gitwork.upstream(repo)
        if not up:
            raise ToolError(f"Der Branch '{branch}' ist noch nicht mit GitHub verbunden (erst git_push).")
        if not self._ok(tr('Von GitHub holen?'), f"{repo}\n\n{up} → {branch}"):
            return "Vom Nutzer abgelehnt."
        r = gitwork.run(repo, "pull", "--ff-only", timeout=300)
        if r.returncode:
            raise ToolError(gitwork.text(r) + "\n\nDer Stand auf GitHub und der lokale sind auseinandergelaufen "
                            "oder lokale Änderungen stehen im Weg – nichts erzwingen, dem Nutzer die Lage erklären.")
        return gitwork.text(r) or "Schon auf dem neuesten Stand."

    def tool_git_push(self, path="."):
        repo = self._repo(path)
        branch = gitwork.current_branch(repo)
        url, gh = gitwork.origin(repo)
        up = gitwork.upstream(repo)
        if up:
            commits = gitwork.out(repo, "log", "--oneline", f"{up}..HEAD")
            if not commits:
                return f"Nichts hochzuladen – {up} ist schon auf dem Stand."
        else:
            commits = gitwork.out(repo, "log", "--oneline", "-n", "10")
        where = f"github.com/{gh[0]}/{gh[1]}" if gh else gitwork.safe_url(url)
        new = "" if up else tr(' (wird auf GitHub neu angelegt)')
        warn = tr('\n\nAchtung: direkt auf den Haupt-Branch.') if branch in ("main", "master") else ""
        if not self._ask_always(tr('Zu GitHub hochladen?'),
                                tr('{0}\n\nZiel: {1}\nBranch: {2}{3}\n\n{4}{5}', repo, where, branch, new, commits, warn)):
            return "Vom Nutzer abgelehnt."
        r = gitwork.run(repo, "push", "--set-upstream", "origin", "HEAD", timeout=300)  # nie --force
        if r.returncode:
            raise ToolError(gitwork.text(r) + "\n\nWurde der Push abgelehnt, weil GitHub neuere Commits hat: erst "
                            "git_pull. Niemals erzwingen.")
        return gitwork.text(r) or f"Branch '{branch}' hochgeladen."

    def tool_git_clone(self, url, path=""):
        url = str(url or "").strip()
        if not url.startswith("https://"):
            raise ToolError("Nur https-Adressen, z. B. https://github.com/name/projekt.")
        name = url.rstrip("/").removesuffix(".git").rsplit("/", 1)[-1]
        if not path and (not name or name in (".", "..") or ":" in name):
            raise ToolError("Aus der URL ergibt sich kein Ordnername – path angeben.")
        target = self._path(path or name)
        if path and target.is_dir() and any(target.iterdir()):  # wie git: Unterordner im vorhandenen Ordner
            target = self._path(target / name)
        if target.exists() and (not target.is_dir() or any(target.iterdir())):
            raise ToolError(f"{target} gibt es schon und ist nicht leer – einen anderen path wählen.")
        if not self._ok(tr('Repository herunterladen?'), f"{gitwork.safe_url(url)}\n→ {target}"):
            return "Vom Nutzer abgelehnt."
        self._sichern(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        r = gitwork.run(target.parent, "clone", "--", url, str(target), timeout=1800)
        if r.returncode:
            raise ToolError(gitwork.text(r))
        return f"Repository heruntergeladen nach {target}.\nLetzte Commits:\n" + gitwork.out(
            target, "log", "--oneline", "-n", "3")

    def tool_github_pull_request(self, title, path=".", body=""):
        repo = self._repo(path)
        title, body = str(title or "").strip(), str(body or "").strip()
        if not title:
            raise ToolError("Der Titel fehlt.")
        branch = gitwork.current_branch(repo)
        url, gh = gitwork.origin(repo)
        if not gh:
            raise ToolError(f"origin ist kein GitHub-Repository ({gitwork.safe_url(url)}).")
        up = gitwork.upstream(repo)
        if not up:
            raise ToolError(f"Der Branch '{branch}' ist noch nicht auf GitHub – erst git_push.")
        if gitwork.out(repo, "log", "--oneline", f"{up}..HEAD"):
            raise ToolError("Es gibt Commits, die noch nicht auf GitHub sind – erst git_push.")
        tok = gitwork.token()
        target = gitwork.pr_target(*gh, branch, tok)
        if target["head"] == target["base"]:
            raise ToolError(f"'{branch}' ist selbst der Ziel-Branch. Für einen Pull Request die Arbeit in einen "
                            "eigenen Branch legen (git_branch mit create=true, dann git_push).")
        if not self._ask_always(tr('Pull Request erstellen?'), f"{target['repo']}: {target['head']} → {target['base']}"
                                                          f"\n\n{title}\n\n{preview(body, 1500)}"):
            return "Vom Nutzer abgelehnt."
        pr = gitwork.create_pull_request(target, title, body, tok)
        return f"Pull Request #{pr.get('number')} erstellt: {pr.get('html_url')}"

    # ------------------------------------------------------------ Gedächtnis & Erinnerungen

    def tool_remember(self, text):
        note = memory.add(text)
        return f"Gemerkt als [{note['id']}]: {note['text']}"

    def tool_forget(self, id):
        return f"Notiz [{id}] gelöscht." if memory.remove(int(id)) else f"Fehler: Eine Notiz [{id}] gibt es nicht."

    def tool_set_reminder(self, text, in_minutes=None, at=None):
        item = reminders.add(text, reminders.parse_time(at, in_minutes))
        return f"Erinnerung [{item['id']}] gestellt: {reminders.describe(item)}"

    def tool_cancel_reminder(self, id):
        return (f"Erinnerung [{id}] gelöscht." if reminders.remove(int(id))
                else f"Fehler: Eine offene Erinnerung [{id}] gibt es nicht.")


STOPPED = "Abgebrochen – vom Nutzer gestoppt."


def _start(agent: Agent, name: str, args: str) -> tuple[threading.Thread, dict]:
    box = {}

    def work():
        try:
            box["out"] = agent.execute(name, args)
        except Exception as e:  # execute fängt selbst alles ab – nur zur Sicherheit
            box["out"] = f"Fehler: {type(e).__name__}: {e}"

    t = threading.Thread(target=work, daemon=True)
    t.start()
    return t, box


def _wait(job: tuple[threading.Thread, dict], stop) -> str:
    """Bei „Stopp“ sofort zurück; was weiterläuft, endet im Hintergrund, sein Ergebnis wird verworfen."""
    t, box = job
    while t.is_alive():
        t.join(STOP_POLL)
        if t.is_alive() and stop.is_set():
            return STOPPED
    return box.get("out", STOPPED)


def run_conversation(base_url, messages, params, agent: Agent | None, stop, on_event, budget: int | None = None,
                     prepare=None, on_overflow=None):
    """Chat-Schleife: mit Werkzeugen, bis keine mehr gerufen werden oder stop gesetzt ist – bewusst ohne Höchstzahl an
    Schritten. prepare(messages) → was vor jedem Schritt ans Modell geht; on_overflow → kleinere Fassung bei „Kontext
    voll“ oder None. base_url darf eine Funktion sein (das Modell kann mittendrin neu geladen werden)."""
    url = base_url if callable(base_url) else (lambda: base_url)
    tools = agent.tools if agent else None
    if agent:
        agent.stop = stop
        if agent.browser:
            agent.browser.begin(stop)
    prepare = prepare or (lambda m: compact(m, budget) if budget else m)
    while True:
        on_event("assistant_start", "")
        send = prepare(messages)
        for attempt in range(5):
            try:
                text, calls, reasoning = chat_turn(url(), send, params, tools, stop, on_event)
                break
            except ContextFull as e:
                retry = on_overflow(messages, send, e) if on_overflow and attempt < 4 else None
                if stop.is_set():
                    return
                if retry is None:
                    raise
                send = retry
        msg = {"role": "assistant", "content": text}
        if calls:
            msg["tool_calls"] = calls
        if reasoning.strip():
            msg["_thinking"] = reasoning.strip()
        messages.append(msg)
        if not calls or not tools:
            return
        jobs = {}  # schon gestartet: Index → (Thread, Ergebnis)
        for i, c in enumerate(calls):
            if stop.is_set():  # jeder Aufruf braucht ein Ergebnis, sonst lehnen manche Vorlagen die nächste Frage ab
                messages.append({"role": "tool", "tool_call_id": c["id"], "content": STOPPED})
                continue
            name, args = c["function"]["name"], c["function"]["arguments"]
            if i not in jobs and agent.parallel_ok(name):
                # die direkt folgenden lesenden Aufrufe mit starten – vor bzw. nach einem anderen Werkzeug bleibt die
                # Reihenfolge, die Ergebnisse kommen der Reihe nach
                j = i
                while j < len(calls) and agent.parallel_ok(calls[j]["function"]["name"]):
                    jobs[j] = _start(agent, calls[j]["function"]["name"], calls[j]["function"]["arguments"])
                    j += 1
            on_event("tool_call", (name, args))
            result = _wait(jobs.pop(i, None) or _start(agent, name, args), stop)
            on_event("tool_result", result)
            msg = {"role": "tool", "tool_call_id": c["id"], "content": result}
            shown = None if stop.is_set() else agent.pop_images()
            if shown:
                msg["_image_files"] = [str(p) for p in shown]
            made = None if stop.is_set() else agent.pop_made()
            if made:
                msg["_made"] = made
                on_event("made", made)
            messages.append(msg)
        if stop.is_set():
            return
