"""Rechenstation – Oberfläche und Ablauf (Netz: rechenstation_netz.py). Ein PC gibt sein Sprachmodell frei, andere
Monhip-Rechner wählen es in der Modellauswahl: gerechnet wird dort, Werkzeuge, Dateien und Rückfragen bleiben lokal.
config.json: „freigabe“, „freigabe_geraete“, „rechenstationen“."""

import secrets
import threading
import time
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import ttk

import backend
import chats
import context
import denkstufen
import dialogs
import direkt
import icons
import plattform
import rechenstation_netz as net
import teamwork_netz as room
from agent import Agent, run_conversation
from backend import find_mmproj, model_name, model_size
from context import TIME_FMT, TIME_NOTE, tool_budget, with_time
from i18n import error_text, tr
from konfig import DEFAULTS
from themes import FAMILY
from werkzeugtexte import describe_call, result_ok
from widgets import PopupMenu, scrolled

# liest das Modell, bleibt deshalb deutsch
REMOTE_PROMPT = ("Fernarbeit: Du arbeitest auf dem Rechner „{device}“. Dein Nutzer sitzt gerade nicht davor, sondern gibt "
                 "dir die Aufträge vom PC „{station}“ aus – dorthin gehen auch deine Rückfragen. Ergebnisse schickst du "
                 "mit datei_senden dorthin oder fasst sie in deiner Antwort zusammen.")


def _when(stamp) -> datetime | None:
    try:
        return datetime.fromisoformat(str(stamp)) if stamp else None
    except ValueError:
        return None


class Rechenstation:
    def __init__(self, app):
        self.app = app
        self.server: net.StationServer | None = None
        self.reach: dict[str, bool | None] = {}   # Rechenstation (sid) → erreichbar? None = wird geprüft
        self.denied: set[str] = set()             # dort nicht mehr zugelassen
        self.version = 0                          # zählt Änderungen – danach baut sich die Leiste „Netzwerk“ neu
        self._menus: dict[tuple, tuple] = {}      # Einträge → (PopupMenu, Befehle)
        # Fernarbeit am PC: Verlauf je Gerät, offene Fenster, bereite Geräte
        self.remote_log: dict[str, list] = {}
        self.windows: dict[str, RemoteWindow] = {}
        self.ready: set[str] = set()
        self.remote_busy: set[str] = set()
        # Fernarbeit auf dem Gerät: Rechenstation (sid) → RemoteWorker, Hinweisfenster
        self.workers: dict[str, RemoteWorker] = {}
        self._banners: dict[str, tk.Toplevel] = {}
        cfg = app.cfg
        for key, kind in (("freigabe", dict), ("freigabe_geraete", dict), ("rechenstationen", list)):
            if not isinstance(cfg.get(key), kind):
                cfg[key] = kind()
        cfg["rechenstationen"] = [s for s in cfg["rechenstationen"] if net.valid_station(s)]
        cfg["freigabe_geraete"] = {k: d for k, d in cfg["freigabe_geraete"].items()
                                   if net.DEVICE_RE.fullmatch(str(k)) and isinstance(d, dict) and d.get("key")}
        if not net.SID_RE.fullmatch(str(cfg["freigabe"].get("id", ""))):
            cfg["freigabe"]["id"] = secrets.token_hex(8)

    # ================================================================ Allgemein

    def startup(self):
        """Eingeschaltete Freigabe wieder öffnen, gekoppelte Rechenstationen abfragen."""
        if self.app.cfg["freigabe"].get("on"):
            self.start_sharing(quiet=True)
        for st in self.stations():
            if st.get("fernarbeit"):
                self._start_worker(st["sid"])
        if self.stations():
            self.refresh()

    def shutdown(self):
        for sid in list(self.workers):
            self._stop_worker(sid)
        net.close_direct()
        srv, self.server = self.server, None
        if srv:
            self._store_seen(srv)
            srv.stop()
        plattform.keep_awake(False)

    def changed(self):
        """Leiste „Netzwerk“ und Statuszeile neu."""
        self.version += 1
        if getattr(self.app, "room", None):
            self.app.room.refresh_panel()
        self.app.refresh_status()
        self.keep_awake()

    def keep_awake(self):
        """Kein Ruhezustand: freigegeben, mit Fernarbeit oder solange ein Modell wächst (Experimenteller Modus)."""
        plattform.keep_awake(bool(self.server or getattr(self.app, "culture", None))
                             or any(w.running for w in self.workers.values()))

    def status_suffix(self) -> str:
        """„· freigegeben“ bzw. welches Gerät das Modell gerade nutzt."""
        srv = self.server
        if not srv:
            return ""
        devices = self.app.cfg["freigabe_geraete"]
        names = [devices[kid].get("name") or "?" for kid in srv.active_devices() if kid in devices]
        return tr('  ·  freigegeben, {0} aktiv', ", ".join(names)) if names else tr('  ·  freigegeben')

    # ================================================================ Freigabe (dieser PC rechnet)

    def _local(self):
        """Hier geladenes eigenes Sprachmodell (nicht das einer Rechenstation). Ein gewachsenes bleibt auf diesem PC:
        Wer sein Original anfordert, bekommt es frisch geladen."""
        srv = self.app.server
        return srv.model if srv.uses_gpu() and srv.model and not srv.grown else None

    def _backend(self):
        path = self._local()
        return (self.app.server.base_url, backend.API_KEY, net.model_id(path)) if path else None

    def _loaded(self) -> dict | None:
        path, srv = self._local(), self.app.server
        if not path:
            return None
        return {"id": net.model_id(path), "name": model_name(path), "vision": bool(srv.vision),
                "n_ctx": int(srv.n_ctx or 0), **denkstufen.to_info(srv.thinking)}

    def _models(self) -> list[dict]:
        """Was ein Gerät laden lassen darf (Server-Thread: ohne Tk)."""
        vision, out = bool(self.app.cfg.get("vision", True)), []
        for p in list(self.app.models):
            try:
                size = model_size(p)
            except OSError:
                size = 0
            out.append({"id": net.model_id(p), "name": model_name(p), "size": size,
                        "vision": vision and find_mmproj(p) is not None})
        return out

    def _load(self, mid: str) -> dict:
        """Ein Gerät möchte ein anderes Modell (Server-Thread): im Tk-Thread laden und darauf warten."""
        path = next((p for p in list(self.app.models) if net.model_id(p) == mid), None)
        if path is None:
            raise net.StationError(404, "Dieses Modell gibt es hier nicht (mehr).")
        box, done = {}, threading.Event()

        def finished(err):
            box["err"] = err
            done.set()

        self.app.ui(self.app.load_for_station, path, finished)
        if not done.wait(net.LOAD_TIMEOUT):
            raise net.StationError(504, "Das Laden dauert zu lange.")
        if box.get("err"):
            raise net.StationError(409, str(box["err"]))
        info = self._loaded()
        if not info or info["id"] != mid:
            raise net.StationError(409, "Das Modell wurde gleich wieder entladen.")
        return info

    def share_dialog(self):
        app, f = self.app, self.app.cfg["freigabe"]
        win = dialogs.window(tr('Modell freigeben'), app.root)
        body = ttk.Frame(win, padding=18)
        body.pack(fill=tk.BOTH, expand=True)
        wrap = round(440 * app.ui_scale)
        ttk.Label(body, text=tr('Modell freigeben'), style="Title.TLabel").grid(row=0, column=0, columnspan=2,
                                                                              sticky="w")
        ttk.Label(body, text=tr(
            'Gekoppelte Geräte nutzen dann die Sprachmodelle dieses PCs: Gerechnet wird hier, ihre Werkzeuge, Dateien '
            'und Rückfragen bleiben bei ihnen. Gekoppelt wird am Gerät über Netzwerk → „Im Heimnetz suchen“, hier '
            'klickst du dann „Zulassen“.'), style="Muted.TLabel", wraplength=wrap).grid(
            row=1, column=0, columnspan=2, sticky="w", pady=(4, 10))
        addrs = room.local_addresses()
        options = [tr('0.0.0.0  (alle Netzwerke)')] + [f"{ip}  ({tr(kind)})" for ip, kind in addrs]
        bind = f.get("bind") or "0.0.0.0"
        name_var = tk.StringVar(value=f.get("name") or net.this_device())
        addr_var = tk.StringVar(value=next((o for o in options if o.split()[0] == bind), options[0]))
        port_var = tk.StringVar(value=str(f.get("port") or net.PORT))
        switch_var = tk.BooleanVar(value=bool(f.get("wechseln", True)))
        name_entry = ttk.Entry(body, textvariable=name_var, width=40)
        combo = ttk.Combobox(body, textvariable=addr_var, values=options, state="readonly", width=38)
        app.theme.register_combo(combo)
        for r, (label, w) in enumerate(((tr('Name dieses PCs'), name_entry), (tr('Erreichbar über'), combo),
                                        ("Port", ttk.Entry(body, textvariable=port_var, width=10))), start=2):
            ttk.Label(body, text=label).grid(row=r, column=0, sticky="w", padx=(0, 12), pady=4)
            w.grid(row=r, column=1, sticky="w", pady=4)
        ttk.Checkbutton(body, text=tr('Geräte dürfen Modelle laden und wechseln'), variable=switch_var).grid(
            row=5, column=0, columnspan=2, sticky="w", pady=(8, 0))
        direct_var = app.room.direct_option(body, 6, bool(f.get("direkt")), addrs, tr(
            'Ein neues Gerät koppelst du von unterwegs mit „Kopplungscode kopieren“ links in der Leiste.'))
        ttk.Label(body, text=tr(
            'Im Heimnetz und über ein VPN (z. B. Tailscale oder das VPN deines Routers) gehen die Inhalte '
            'unverschlüsselt durchs Netz – dort ist das in Ordnung.'), style="Muted.TLabel", wraplength=wrap).grid(
            row=8, column=0, columnspan=2, sticky="w", pady=(10, 0))

        def ok(_e=None):
            name = net.clean_name(name_var.get())
            if not name:
                dialogs.showerror(tr('Modell freigeben'), tr(
                    'Bitte einen Namen mit 2–24 Zeichen eingeben (Buchstaben, Ziffern, Punkt, Binde- und '
                    'Unterstrich).'), parent=win)
                return
            try:
                port = int(port_var.get())
                if not 0 < port < 65536:
                    raise ValueError(port)
            except ValueError:
                dialogs.showerror(tr('Modell freigeben'), tr('Der Port muss eine Zahl sein.'), parent=win)
                return
            f.update(name=name, bind=addr_var.get().split()[0], port=port, wechseln=bool(switch_var.get()),
                     direkt=bool(direct_var.get()))
            if not f["direkt"]:
                f["direkt_code"] = ""  # verschickte Kopplungscodes gelten nicht mehr
            win.destroy()
            self.start_sharing()

        bf = ttk.Frame(body)
        bf.grid(row=9, column=0, columnspan=2, sticky="e", pady=(14, 0))
        ttk.Button(bf, text=tr('Freigeben'), style="Accent.TButton", command=ok).pack(side=tk.LEFT)
        ttk.Button(bf, text=tr('Abbrechen'), command=win.destroy).pack(side=tk.LEFT, padx=(6, 0))
        win.bind("<Return>", ok)
        win.bind("<Escape>", lambda e: win.destroy())
        dialogs.present(win, app.root, modal=True, focus=name_entry)

    def start_sharing(self, quiet: bool = False) -> bool:
        """quiet (beim Start): Probleme nur ins Server-Log."""
        app, f = self.app, self.app.cfg["freigabe"]
        if self.server:
            return True
        srv = net.StationServer(f.get("name") or net.this_device(), f["id"], app.cfg["freigabe_geraete"],
                                bind=f.get("bind") or "0.0.0.0", port=int(f.get("port") or net.PORT),
                                allow_switch=bool(f.get("wechseln", True)), owner=app.cfg.get("room_name", ""))
        srv.backend, srv.loaded, srv.models, srv.load = self._backend, self._loaded, self._models, self._load
        srv.on_knock = lambda k: app.ui(self._on_knock, srv, k)
        srv.on_activity = lambda: app.ui(self.changed)
        srv.on_report = lambda dev, events: app.ui(self._on_report, dev, events)
        srv.on_file = self._on_file
        srv.on_remote = lambda: app.ui(self._tick)
        try:
            srv.start()
        except OSError as e:
            msg = tr('Die Freigabe konnte nicht starten ({0}). Ist der Port {1} schon belegt oder die Adresse {2} nicht '
                     '(mehr) vorhanden? Dann unter Netzwerk → „Modell freigeben“ eine andere wählen.', e, srv.port,
                     srv.bind)
            if quiet:
                app.events.put(("log", tr('Rechenstation: {0}', msg) + "\n"))
            else:
                f["on"] = False
                app.save_config()
                dialogs.showerror(tr('Modell freigeben'), msg)
            self.changed()
            return False
        self.server = srv
        f["on"] = True
        if f.get("direkt") and not direkt.missing():
            self._open_direct(srv)
        app.save_config()
        app.events.put(("log", tr('Rechenstation: Modell freigegeben als „{0}“ (Port {1}).', srv.name, srv.port) + "\n"))
        self.changed()
        app.root.after(10000, self._tick_loop, srv)
        return True

    def toggle_direct(self):
        """Diesen PC auch ohne VPN erreichbar machen oder das beenden."""
        srv, f = self.server, self.app.cfg["freigabe"]
        if not srv:
            return
        if srv.direct:
            srv.close_direct()
            f["direkt_code"] = ""  # verschickte Kopplungscodes gelten nicht mehr
        elif direkt.missing():
            dialogs.showerror(tr('Direktverbindung'), error_text(direkt.missing()))
            return
        elif dialogs.askyesno(tr('Direktverbindung'), tr(
                'Gekoppelte Geräte erreichen diesen PC dann auch ohne VPN. {0}\n\nEin neues Gerät koppelst du von '
                'unterwegs mit dem Kopplungscode. Einschalten?', direkt.how_it_works(
                    self.app.cfg.get("web_route") == "tor"))) and self.server is srv:
            self._open_direct(srv)
        f["direkt"] = srv.direct is not None
        self.app.save_config()
        self.changed()

    def _open_direct(self, srv: net.StationServer):
        f = self.app.cfg["freigabe"]
        if not direkt.SECRET_RE.fullmatch(str(f.get("direkt_code") or "")):
            f["direkt_code"] = secrets.token_hex(16)
        srv.open_direct(f["direkt_code"], lambda: self.app.ui(self.changed))

    def copy_code(self):
        """Damit koppelt sich ein Gerät von unterwegs; hier muss trotzdem jemand „Zulassen“ klicken."""
        f, root = self.app.cfg["freigabe"], self.app.root
        root.clipboard_clear()
        root.clipboard_append(net.make_code(f["id"], f["direkt_code"]))
        dialogs.showinfo(tr('Kopplungscode'), tr(
            'Der Kopplungscode ist in der Zwischenablage. Füge ihn auf dem anderen Gerät ein: Netzwerk → „Im Heimnetz '
            'suchen“ → „Adresse oder Code…“. Hier fragt Monhip dann, ob du das Gerät zulässt.\n\nBeendest du die '
            'Direktverbindung, gilt der Code nicht mehr; gekoppelte Geräte bleiben gekoppelt.'))

    def _tick_loop(self, srv):
        """Welche Geräte sind für Fernarbeit bereit?"""
        if self.server is srv:
            self._tick()
            self.app.root.after(10000, self._tick_loop, srv)

    def _tick(self):
        srv = self.server
        ready = {kid for kid in list(self.app.cfg["freigabe_geraete"]) if srv and srv.ready(kid) is not None}
        if ready != self.ready:
            self.ready = ready
            self.changed()
        for w in list(self.windows.values()):
            w.refresh()

    def stop_sharing(self):
        srv, self.server = self.server, None
        if srv:
            self._store_seen(srv)
            threading.Thread(target=srv.stop, daemon=True).start()  # wartet bis zu einer halben Sekunde
        self.app.cfg["freigabe"]["on"] = False
        self.app.save_config()
        self.app.events.put(("log", tr('Rechenstation: Freigabe beendet.') + "\n"))
        self.changed()

    def _store_seen(self, srv: net.StationServer):
        devices = self.app.cfg["freigabe_geraete"]
        with srv.cond:
            seen = dict(srv.seen)
        for kid, t in seen.items():
            if kid in devices:
                devices[kid]["last"] = datetime.fromtimestamp(t).isoformat(timespec="minutes")

    def _on_knock(self, srv: net.StationServer, k: dict):
        """Ein Gerät möchte koppeln (mit Prüfcode zum Vergleichen)."""
        if self.server is not srv:
            return
        app = self.app
        who = (tr('„{0}“ mit dem Gerät „{1}“', k["name"], k["geraet"]) if k["name"] else
               tr('Das Gerät „{0}“', k["geraet"]))
        app.notify_done(tr('Rechenstation'), tr('{0} möchte die Sprachmodelle dieses PCs nutzen.', who))
        allow, _ = dialogs.ask_with_option(
            tr('Rechenstation'), tr('{0} möchte die Sprachmodelle dieses PCs nutzen.\n\nPrüfcode: {1}\nAuf dem Gerät '
                                    'steht derselbe Code – stimmt er überein, kommt die Anfrage wirklich von dort. '
                                    'Zulassen?\n\n(Anfrage von {2})', who, k["code"], tr(k["ip"])),
            "", yes=tr('Zulassen'), no=tr('Ablehnen'), parent=app.root)
        if self.server is srv and srv.decide(k["id"], allow) and allow:
            app.save_config()
            self.changed()

    def remove_device(self, kid: str):
        d = self.app.cfg["freigabe_geraete"].get(kid)
        if not d or not dialogs.askyesno(tr('Rechenstation'), tr(
                '„{0}“ entfernen? Danach kann dieses Gerät die Sprachmodelle dieses PCs nicht mehr nutzen – bis es neu '
                'gekoppelt wird.', d.get("name") or "?")):
            return
        if self.server:
            self.server.revoke(kid)
        else:
            self.app.cfg["freigabe_geraete"].pop(kid, None)
        self.app.save_config()
        self.changed()

    # ================================================================ Nutzen (anderer PC rechnet)

    def stations(self) -> list[dict]:
        return self.app.cfg["rechenstationen"]

    def find(self, sid: str) -> dict | None:
        return next((s for s in self.stations() if s.get("sid") == sid), None)

    def models(self) -> list[net.RemoteModel]:
        """Zuletzt bekannte Modelle aller gekoppelten Rechenstationen."""
        return [net.RemoteModel(st, m) for st in self.stations() for m in st.get("models") or []
                if isinstance(m, dict) and net.MODEL_ID_RE.fullmatch(str(m.get("id", "")))]

    def refresh(self, sids=None):
        """Modelllisten im Hintergrund holen – und ob die Rechenstationen erreichbar sind."""
        targets = [dict(st) for st in self.stations() if sids is None or st["sid"] in sids]
        if not targets:
            return
        for st in targets:
            self.reach[st["sid"]] = None
        self.changed()

        def one(st, results):
            link = net.StationLink(st)
            try:
                results[st["sid"]] = (link.call("GET", "/api/modelle", timeout=10), link.host, None)
            except (net.StationError, OSError, ValueError) as e:
                results[st["sid"]] = (None, None, e)

        def work():
            results: dict = {}
            threads = [threading.Thread(target=one, args=(st, results), daemon=True) for st in targets]
            for t in threads:
                t.start()
            for t in threads:
                t.join(40)
            return results

        self.app.background(work, self._refreshed)

    def _refreshed(self, results: dict | None, _err):
        for sid, (res, host, problem) in (results or {}).items():
            st = self.find(sid)
            if not st:
                continue
            if res is None:
                self.reach[sid] = False
                if isinstance(problem, net.StationError) and problem.code == 401:
                    self.denied.add(sid)
                continue
            self.reach[sid] = True
            self.denied.discard(sid)
            st["name"] = net.clean_name(res.get("name"), st.get("name") or "Rechenstation")
            models = []
            for m in res.get("modelle") or []:
                if isinstance(m, dict) and net.MODEL_ID_RE.fullmatch(str(m.get("id", ""))):
                    info = net.RemoteModel(st, m)  # prüft Name und Größe
                    models.append({"id": info.id, "name": info.title, "size": info.size, "vision": info.vision})
            st["models"] = models[:200]
            st["wechseln"], st["direkt"] = bool(res.get("wechseln", True)), bool(res.get("direkt"))
            if host and host in st["addrs"]:  # beim nächsten Mal zuerst
                st["addrs"] = [host] + [a for a in st["addrs"] if a != host]
        self.app.save_config()
        self.app.refresh_models()
        self.changed()

    def paired(self, k: net.Pairing):
        """Koppeln hat geklappt: merken und die Modelle holen."""
        st = k.station()
        self.app.cfg["rechenstationen"] = [s for s in self.stations() if s["sid"] != st["sid"]] + [st]
        self.app.save_config()
        self.refresh([st["sid"]])
        dialogs.showinfo(tr('Rechenstation'), tr(
            'Mit „{0}“ gekoppelt. Seine Sprachmodelle stehen gleich oben in der Modellauswahl (mit „· {0}“ dahinter) – '
            'gerechnet wird dort, Werkzeuge und Rückfragen bleiben hier.', st["name"]))

    def allow_direct(self, sid: str) -> bool:
        """Kopplungscode einer schon gekoppelten Rechenstation: ab jetzt auch ohne VPN. False: erst koppeln."""
        st = self.find(sid)
        if not st or sid in self.denied:
            return False
        st["direkt"] = True
        self.app.save_config()
        self.refresh([sid])
        return True

    def remove_station(self, sid: str):
        st = self.find(sid)
        if not st or not dialogs.askyesno(tr('Rechenstation'), tr(
                'Kopplung mit „{0}“ aufheben? Seine Modelle verschwinden aus der Modellauswahl; für eine neue Kopplung '
                'muss dort wieder jemand „Zulassen“ klicken.', st["name"])):
            return
        model = self.app.server.model
        if isinstance(model, net.RemoteModel) and model.sid == sid:
            self.app.unload_model()
        self._stop_worker(sid)
        net.close_direct(sid)
        self.app.cfg["rechenstationen"] = [s for s in self.stations() if s["sid"] != sid]
        self.reach.pop(sid, None)
        self.denied.discard(sid)
        self.app.save_config()
        self.app.refresh_models()
        self.changed()

    def connect(self, model: net.RemoteModel, cancel: threading.Event):
        """Blockiert: dort laden lassen, hier das Relay starten."""
        st = self.find(model.sid)
        if not st:
            raise RuntimeError(tr('Diese Rechenstation ist nicht mehr gekoppelt.'))
        link = net.StationLink(st)
        info = link.call("POST", "/api/laden", {"id": model.id}, timeout=net.LOAD_TIMEOUT).get("modell") or {}
        if cancel.is_set():
            raise RuntimeError(tr('Das Laden wurde abgebrochen.'))
        relay = net.Relay(link, model.id, lambda: backend.API_KEY)
        try:
            n_ctx = int(info.get("n_ctx") or 0) or None
        except (TypeError, ValueError):
            n_ctx = None
        self.app.server.connect_remote(relay, model, bool(info.get("vision")), n_ctx, denkstufen.from_info(info))

    # ================================================================ Fernarbeit am PC (dieses Gerät steuern)

    def open_remote(self, kid: str):
        if not self.server:
            dialogs.showinfo(tr('Fernarbeit'), tr('Dafür muss die Freigabe laufen („Modell freigeben“).'))
            return
        w = self.windows.get(kid)
        if w and w.win.winfo_exists():
            w.win.deiconify()
            w.win.lift()
            return
        self.windows[kid] = RemoteWindow(self, kid)

    def files_dir(self, device: str) -> Path:
        """Hierher kommen Dateien, die die KI auf einem Gerät schickt."""
        return plattform.downloads_dir() / "Monhip-Fernarbeit" / net.clean_name(device, "Geraet")

    def _log(self, kid: str, text: str, tag: str, path: str | None = None):
        """Zeile im Verlauf eines Geräts (bleibt, bis Monhip endet) und im offenen Fenster."""
        log = self.remote_log.setdefault(kid, [])
        log.append((text, tag, path))
        if len(log) > 3000:
            del log[:1000]
        w = self.windows.get(kid)
        if w and w.win.winfo_exists():
            w.insert(text, tag, path)

    def _device_name(self, kid: str) -> str:
        return (self.app.cfg["freigabe_geraete"].get(kid) or {}).get("name") or "?"

    def _on_file(self, kid: str, name: str, data: bytes):
        """Datei vom Gerät (Server-Thread): unter einem freien Namen ablegen."""
        folder = self.files_dir(self._device_name(kid))
        folder.mkdir(parents=True, exist_ok=True)
        target, n = folder / name, 2
        while target.exists():
            target = folder / f"{Path(name).stem} ({n}){Path(name).suffix}"
            n += 1
        target.write_bytes(data)
        self.app.ui(self._log, kid, "  ", "info")
        self.app.ui(self._log, kid, tr('Datei: {0}', target.name), "datei", str(target))
        self.app.ui(self._log, kid, "\n", "info")

    def _on_report(self, kid: str, events: list):
        """Was das Gerät meldet (Tk-Thread)."""
        name = self._device_name(kid)
        for e in events:
            typ = e.get("typ")
            if typ == "start":
                self.remote_busy.add(kid)
                self._log(kid, "\n" + tr('KI auf „{0}“:', name) + "\n", "info")
            elif typ == "text":
                self._log(kid, str(e.get("text") or ""), "ki")
            elif typ == "werkzeug":
                detail = str(e.get("detail") or "")
                self._log(kid, f"\n  • {e.get('label') or ''}" + (f": {detail}" if detail else "") + "\n", "info")
            elif typ == "ergebnis" and not e.get("ok"):
                self._log(kid, f"    {str(e.get('text') or '')[:300]}\n", "fehler")
            elif typ == "info":
                self._log(kid, f"  {str(e.get('text') or '')[:300]}\n", "info")
            elif typ == "frage":
                self._question(kid, e)
            elif typ == "fertig":
                self.remote_busy.discard(kid)
                problem = str(e.get("fehler") or "")
                self._log(kid, f"\n{problem}\n" if problem else "\n", "fehler" if problem else "ki")
                self.app.notify_done(tr('Fernarbeit'), tr('„{0}“ ist mit dem Auftrag fertig.', name))
        for w in list(self.windows.values()):
            w.refresh()

    def _question(self, kid: str, e: dict):
        """Rückfrage der KI auf dem Gerät – die Antwort geht zurück."""
        name = self._device_name(kid)
        title, text = str(e.get("titel") or tr('Rückfrage'))[:200], str(e.get("text") or "")[:6000]
        self.app.notify_done(tr('Fernarbeit'), tr('„{0}“ wartet auf deine Bestätigung: {1}', name, title))
        answer = self.app.ask_confirm(f"{name}: {title}", text)
        if self.server:
            self.server.send(kid, {"typ": "antwort", "frage": str(e.get("frage") or ""), "wahl": answer})
        verdict = tr('zugelassen') if answer in ("yes", "all") else tr('abgelehnt')
        self._log(kid, "  " + tr('Rückfrage „{0}“: {1}', title, verdict) + "\n", "info")

    # ================================================================ Fernarbeit auf diesem Gerät (wird gesteuert)

    def toggle_remote(self, sid: str):
        st = self.find(sid)
        if not st:
            return
        if st.get("fernarbeit"):
            st["fernarbeit"] = False
            self._stop_worker(sid)
        else:
            if not dialogs.askyesno(tr('Fernarbeit erlauben'), tr(
                    'Dann kann „{0}“ der KI auf diesem Rechner Aufträge geben – auch wenn niemand davor sitzt. Sie '
                    'arbeitet mit den Werkzeugen und Ordnern dieses Rechners (Einstellungen → Werkzeuge) und rechnet mit '
                    'dem Modell von „{0}“. Änderungen, Befehle und Dateien nach außen bestätigt jemand an „{0}“. Solange '
                    'die Fernarbeit an ist, bleibt dieser Rechner wach.\n\nErlauben?', st["name"])):
                return
            st["fernarbeit"] = True
            self._start_worker(sid)
        self.app.save_config()
        self.changed()

    def _start_worker(self, sid: str):
        w = self.workers.get(sid)
        if not (w and w.running):
            w = self.workers[sid] = RemoteWorker(self, sid)
            w.start()

    def _stop_worker(self, sid: str):
        w = self.workers.pop(sid, None)
        if w:
            w.stop()
        self._banner(sid, None)

    def _banner(self, sid: str, text: str | None):
        """Hinweis auf dem Gerät, solange ein Auftrag läuft – mit „Stoppen“ für den, der davor sitzt."""
        old = self._banners.pop(sid, None)
        if old is not None and old.winfo_exists():
            old.destroy()
        if text is None:
            return
        app, st = self.app, self.find(sid) or {}
        win = dialogs.window(tr('Fernarbeit'), app.root)
        try:
            win.attributes("-topmost", True)
        except tk.TclError:
            pass
        body = ttk.Frame(win, padding=16)
        body.pack(fill=tk.BOTH, expand=True)
        ttk.Label(body, text=tr('„{0}“ lässt die KI auf diesem Rechner arbeiten', st.get("name") or "?"),
                  style="Title.TLabel").pack(anchor="w")
        ttk.Label(body, text=chats.make_title(text, 160), style="Muted.TLabel",
                  wraplength=round(420 * app.ui_scale)).pack(anchor="w", pady=(6, 12))
        ttk.Button(body, text=tr('Stoppen'), command=lambda: self._stop_job(sid), **icons.opts("stop")).pack(anchor="e")
        win.protocol("WM_DELETE_WINDOW", lambda: None)  # bleibt, solange der Auftrag läuft
        dialogs.present(win, app.root)
        self._banners[sid] = win

    def _stop_job(self, sid: str):
        w = self.workers.get(sid)
        if w:
            w.stop_job.set()

    # ================================================================ Leiste „Netzwerk“

    def build_section(self, p: ttk.Frame, wrap: int):
        """Auch im Raum, unter dessen Teilnehmern."""
        app = self.app
        indent = round(34 * app.ui_scale)

        def sub(text: str):
            ttk.Label(p, text=text, style="SidebarMuted.TLabel", wraplength=wrap - indent).pack(
                anchor="w", padx=(indent, 0))

        ttk.Label(p, text=tr('RECHENSTATION'), style="Sidebar.TLabel").pack(anchor="w", pady=(14, 2))
        srv = self.server
        if srv:
            ttk.Button(p, text=tr('Freigabe beenden'), style="Sidebar.TButton", command=self.stop_sharing,
                       **icons.opts("stop", lower=1)).pack(fill=tk.X)
            sub(tr('„{0}“ · Port {1}', srv.name, srv.port))
            ttk.Button(p, text=tr('Direktverbindung beenden') if srv.direct else tr('Ohne VPN erreichbar machen'),
                       style="Sidebar.TButton", command=self.toggle_direct,
                       **icons.opts("globe", lower=1)).pack(fill=tk.X)
            if srv.direct:
                sub(srv.direct.describe())
                ttk.Button(p, text=tr('Kopplungscode kopieren'), style="Sidebar.TButton", command=self.copy_code,
                           **icons.opts("copy", lower=1)).pack(fill=tk.X)
        else:
            ttk.Button(p, text=tr('Modell freigeben'), style="Sidebar.TButton", command=self.share_dialog,
                       **icons.opts("robot", lower=1)).pack(fill=tk.X)
        active = set(srv.active_devices()) if srv else set()
        devices = sorted(app.cfg["freigabe_geraete"].items(), key=lambda kv: str(kv[1].get("name", "")).lower())
        for kid, d in devices:
            b = ttk.Button(p, text=d.get("name") or "?", style="Sidebar.TButton",
                           **icons.opts("person", "ok" if kid in active or kid in self.ready else "fg", lower=1))
            b.configure(command=lambda kid=kid, b=b: self._popup(b, [
                (tr('Steuern…'), lambda: self.open_remote(kid)), (tr('Entfernen…'), lambda: self.remove_device(kid))]))
            b.pack(fill=tk.X, pady=(4, 0))
            text = self._device_text(srv, kid, d, kid in active)
            if kid in self.ready:
                text = tr('bereit für Fernarbeit') + (tr(' · arbeitet') if kid in self.remote_busy else "")
            sub(text)
        for st in self.stations():
            state = self.reach.get(st["sid"])
            role = "ok" if state else "muted" if state is None else "error"
            b = ttk.Button(p, text=st.get("name") or "?", style="Sidebar.TButton",
                           **icons.opts("robot", role, lower=1))
            b.configure(command=lambda sid=st["sid"], b=b, on=bool(st.get("fernarbeit")): self._popup(b, [
                (tr('Modelle aktualisieren'), lambda: self.refresh([sid])),
                (tr('Fernarbeit beenden') if on else tr('Fernarbeit erlauben…'), lambda: self.toggle_remote(sid)),
                (tr('Kopplung aufheben…'), lambda: self.remove_station(sid))]))
            b.pack(fill=tk.X, pady=(4, 0))
            sub(self._station_text(st, state) + (tr(' · Fernarbeit an') if st.get("fernarbeit") else ""))

    @staticmethod
    def _device_text(srv, kid: str, d: dict, active: bool) -> str:
        if active:
            return tr('nutzt gerade die Modelle')
        t = srv.seen.get(kid) if srv else None
        when = datetime.fromtimestamp(t) if t else _when(d.get("last"))
        if not when:
            return tr('gekoppelt, noch nicht verbunden')
        stamp = when.strftime("%H:%M") if when.date() == datetime.now().date() else when.strftime("%d.%m.%Y")
        return tr('zuletzt {0}', stamp)

    def _station_text(self, st: dict, state) -> str:
        if state is None:
            return tr('wird geprüft …')
        if not state:
            return tr('nicht mehr zugelassen – bitte neu koppeln') if st["sid"] in self.denied else tr(
                'nicht erreichbar')
        n = len(st.get("models") or [])
        if net.direct_connected(st["sid"]):
            return tr('direkt verbunden · 1 Modell') if n == 1 else tr('direkt verbunden · {0} Modelle', n)
        return tr('erreichbar · 1 Modell') if n == 1 else tr('erreichbar · {0} Modelle', n)

    def _popup(self, widget: tk.Widget, entries: list):
        app = self.app
        labels = tuple(label for label, _command in entries)
        if labels not in self._menus:
            menu, slots = PopupMenu(app.root, app.ui_scale), [None] * len(labels)
            for i, label in enumerate(labels):
                menu.add_command(label=label, command=lambda i=i, slots=slots: slots[i]())
            app.theme.register_menu(menu)
            self._menus[labels] = (menu, slots)
        menu, slots = self._menus[labels]
        for i, (_label, command) in enumerate(entries):
            slots[i] = command
        menu.tk_popup(widget.winfo_rootx(), widget.winfo_rooty() + widget.winfo_height())


# ---------------------------------------------------------------- Fenster am PC

class RemoteWindow:
    """Aufträge an ein Gerät mit Fernarbeit; Antwort, Schritte, Rückfragen und Dateien kommen über _on_report."""

    def __init__(self, owner: Rechenstation, kid: str):
        self.owner, self.kid = owner, kid
        app = owner.app
        self.name = owner._device_name(kid)
        self._files: dict[str, str] = {}
        win = self.win = dialogs.window(tr('„{0}“ steuern', self.name), app.root, resizable=True)
        body = ttk.Frame(win, padding=14)
        body.pack(fill=tk.BOTH, expand=True)
        ttk.Label(body, text=tr('„{0}“ steuern', self.name), style="Title.TLabel").pack(anchor="w")
        self.status = tk.StringVar()
        ttk.Label(body, textvariable=self.status, style="Muted.TLabel", wraplength=round(680 * app.ui_scale)).pack(
            anchor="w", pady=(2, 8))
        foot = ttk.Frame(body)  # zuerst angeordnet: bleibt im kleinen Fenster sichtbar
        foot.pack(side=tk.BOTTOM, fill=tk.X, pady=(8, 0))
        row = ttk.Frame(body)
        row.pack(side=tk.BOTTOM, fill=tk.X, pady=(10, 0))
        frame, t = scrolled(body, wrap=tk.WORD, width=90, height=20, font=(FAMILY, 10), padx=10, pady=8)
        frame.pack(fill=tk.BOTH, expand=True)
        app.theme.register_text(t)
        c = app.theme_chat()
        t.tag_configure("ich", font=(FAMILY, 10, "bold"))
        t.tag_configure("info", foreground=c["muted"])
        t.tag_configure("fehler", foreground=c["error"])
        t.tag_configure("datei", foreground=c["link"], underline=True)
        t.tag_bind("datei", "<Enter>", lambda e: t.configure(cursor="hand2"))
        t.tag_bind("datei", "<Leave>", lambda e: t.configure(cursor=""))
        t.tag_bind("datei", "<Button-1>", self._open_file)
        t.configure(state=tk.DISABLED)
        self.text = t
        ef, self.entry = scrolled(row, wrap=tk.WORD, height=3, font=(FAMILY, 10), padx=8, pady=6)
        ef.pack(side=tk.LEFT, fill=tk.X, expand=True)
        app.theme.register_text(self.entry)
        self.entry.bind("<Return>", self._on_enter)
        bf = ttk.Frame(row)
        bf.pack(side=tk.LEFT, padx=(8, 0), fill=tk.Y)
        ttk.Button(bf, text=tr('Senden'), style="Accent.TButton", command=self.send).pack(fill=tk.X)
        ttk.Button(bf, text=tr('Stopp'), command=self.stop, **icons.opts("stop")).pack(fill=tk.X, pady=(4, 0))
        ttk.Button(foot, text=tr('Neuer Auftrag'), command=self.new, **icons.opts("add")).pack(side=tk.LEFT)
        ttk.Button(foot, text=tr('Empfangene Dateien'), command=self.open_folder, **icons.opts("folder")).pack(
            side=tk.LEFT, padx=(6, 0))
        ttk.Label(foot, text=tr('Änderungen, Befehle und Dateien nach außen bestätigst du hier.'),
                  style="Muted.TLabel").pack(side=tk.RIGHT)
        win.protocol("WM_DELETE_WINDOW", self.close)
        win.bind("<Escape>", lambda e: self.close())
        for text, tag, path in owner.remote_log.get(kid, []):
            self.insert(text, tag, path)
        dialogs.present(win, app.root, size=(round(780 * app.ui_scale), round(640 * app.ui_scale)))
        self.entry.focus_set()
        self.refresh()

    def insert(self, text: str, tag: str, path: str | None = None):
        t = self.text
        tags: tuple = (tag,)
        if path:
            key = f"datei{len(self._files)}"
            self._files[key] = path
            tags = (tag, key)
        t.configure(state=tk.NORMAL)
        t.insert(tk.END, text, tags)
        t.configure(state=tk.DISABLED)
        t.see(tk.END)

    def _open_file(self, e):
        for tag in self.text.tag_names(f"@{e.x},{e.y}"):
            if tag in self._files:
                plattform.open_path(self._files[tag])
                return

    def refresh(self):
        if not self.win.winfo_exists():
            return
        srv = self.owner.server
        info = srv.ready(self.kid) if srv else None
        if not srv:
            self.status.set(tr('Die Freigabe ist aus – erst „Modell freigeben“.'))
        elif info is None:
            self.status.set(tr('„{0}“ ist nicht bereit. Ist dort Monhip offen, das Gerät mit dem Netz verbunden und die '
                               'Fernarbeit an (Netzwerk → RECHENSTATION → „{1}“ → Fernarbeit erlauben)?',
                               self.name, srv.name))
        else:
            tools = ", ".join(info.get("werkzeuge") or []) or tr('keine – dort unter Einstellungen → Werkzeuge')
            state = tr('arbeitet gerade') if info.get("beschaeftigt") or self.kid in self.owner.remote_busy else tr(
                'bereit')
            self.status.set(tr('{0}  ·  Werkzeuge: {1}', state, tools))

    def _on_enter(self, e):
        if e.state & 0x1:  # Umschalt+Enter: neue Zeile
            return None
        self.send()
        return "break"

    def send(self):
        text = self.entry.get("1.0", tk.END).strip()
        srv = self.owner.server
        if not text:
            return
        if not srv or not srv.send(self.kid, {"typ": "aufgabe", "id": secrets.token_hex(6), "text": text}):
            self.refresh()
            self.owner._log(self.kid, "\n" + tr('Nicht gesendet – „{0}“ ist gerade nicht bereit.', self.name) + "\n",
                            "fehler")
            return
        self.entry.delete("1.0", tk.END)
        self.owner._log(self.kid, "\n" + tr('Du: {0}', text) + "\n", "ich")

    def stop(self):
        srv = self.owner.server
        if srv and srv.send(self.kid, {"typ": "stopp"}):
            self.owner._log(self.kid, "\n  " + tr('Stopp geschickt.') + "\n", "info")

    def new(self):
        srv = self.owner.server
        if srv and srv.send(self.kid, {"typ": "neu"}):
            self.owner._log(self.kid, "\n— " + tr('Neuer Auftrag: Die KI fängt ohne den bisherigen Verlauf an.') + " —\n",
                            "info")

    def open_folder(self):
        folder = self.owner.files_dir(self.name)
        folder.mkdir(parents=True, exist_ok=True)
        plattform.open_path(folder)

    def close(self):
        self.owner.windows.pop(self.kid, None)
        self.win.destroy()


# ---------------------------------------------------------------- Fernarbeit auf dem Gerät

def _number(cfg: dict, key: str, cast):
    try:
        return cast(cfg.get(key))
    except (TypeError, ValueError):
        return DEFAULTS[key]


class _Reporter:
    """Bündelt die Meldungen eines Auftrags (alle 0,3 s); Rückfragen und das Ende gehen sofort."""

    def __init__(self, link: net.StationLink):
        self.link, self.items = link, []
        self.lock, self.wake, self.done = threading.Lock(), threading.Event(), threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def add(self, ev: dict):
        with self.lock:
            if ev.get("typ") == "text" and self.items and self.items[-1].get("typ") == "text":
                self.items[-1]["text"] += ev["text"]
            else:
                self.items.append(dict(ev))
        if ev.get("typ") in ("frage", "fertig", "start"):
            self.wake.set()

    def _run(self):
        while True:
            self.wake.wait(0.3)
            self.wake.clear()
            with self.lock:
                batch, self.items = self.items, []
            for attempt in range(5 if batch else 0):
                try:
                    self.link.call("POST", "/api/bericht", {"ereignisse": batch}, timeout=30)
                    break
                except (net.StationError, OSError, ValueError):
                    time.sleep(1 + 2 * attempt)
            if self.done.is_set():
                with self.lock:
                    if not self.items:
                        return

    def close(self):
        self.done.set()
        self.wake.set()
        self.thread.join(timeout=60)


class RemoteWorker:
    """Holt Aufträge der Rechenstation ab (hier ist nichts von außen erreichbar) und lässt sie von der KI mit den
    Werkzeugen dieses Rechners und dem Modell der Rechenstation erledigen. Änderungen, Befehle und Dateien nach außen
    bestätigt immer jemand am PC."""

    def __init__(self, owner: Rechenstation, sid: str):
        self.owner, self.sid = owner, sid
        self.running = False
        self.stop_job = threading.Event()
        self.job: threading.Thread | None = None
        self.history: list[dict] = []
        self.chat: dict | None = None
        self.answers: dict[str, list] = {}  # Rückfrage → [Event, Wahl]
        self.relay: net.Relay | None = None
        self._wake = threading.Event()

    @property
    def busy(self) -> bool:
        return bool(self.job and self.job.is_alive())

    def start(self):
        self.running = True
        threading.Thread(target=self._loop, daemon=True).start()

    def stop(self):
        self.running = False
        self.stop_job.set()
        self._wake.set()
        relay, self.relay = self.relay, None
        if relay:
            relay.stop()

    def _status(self) -> dict:
        cfg = self.owner.app.cfg
        tools = [name for name, on in ((tr('Dateien'), cfg.get("agent_enabled")), (tr('Befehle'), cfg.get("agent_commands")),
                                      (tr('Internet'), cfg.get("web_enabled")),
                                      (tr('Bildschirm'), cfg.get("screenshots_enabled")),
                                      (tr('Programme bedienen'), cfg.get("control_enabled"))) if on]
        model = self.owner.app.server.model
        return {"werkzeuge": tools, "beschaeftigt": self.busy, "modell": model_name(model) if model else ""}

    def _loop(self):
        """Ist die Rechenstation weg, mit wachsender Pause neu versuchen."""
        pause = 5
        while self.running:
            st = self.owner.find(self.sid)
            if not st or not st.get("fernarbeit"):
                break
            link = net.StationLink(st)
            try:
                res = link.call("POST", "/api/auftrag", {"wait": net.REMOTE_WAIT, "status": self._status()},
                                timeout=net.REMOTE_WAIT + 20)
                pause = 5
            except (net.StationError, OSError, ValueError):
                self._wake.wait(pause)
                self._wake.clear()
                pause = min(60, pause * 2)
                continue
            for cmd in res.get("befehle") or []:
                if isinstance(cmd, dict) and self.running:
                    self._command(link, cmd)
        self.running = False

    def _command(self, link: net.StationLink, cmd: dict):
        typ = cmd.get("typ")
        if typ == "aufgabe":
            job = str(cmd.get("id") or "")[:24]
            if self.busy:
                rep = _Reporter(link)
                rep.add({"typ": "fertig", "job": job, "fehler": "Hier läuft schon ein Auftrag – bitte warten oder stoppen."})
                rep.close()
                return
            self.stop_job = threading.Event()
            self.job = threading.Thread(target=self._run, args=(link, job, str(cmd.get("text") or "")[:20000],
                                                                self.stop_job), daemon=True)
            self.job.start()
        elif typ == "antwort":
            box = self.answers.get(str(cmd.get("frage") or ""))
            if box:
                box[1] = str(cmd.get("wahl") or "no")
                box[0].set()
        elif typ == "stopp":
            self.stop_job.set()
        elif typ == "neu" and not self.busy:
            self.history, self.chat = [], None

    def _run(self, link: net.StationLink, job: str, text: str, stop: threading.Event):
        """Ein Auftrag (eigener Thread): Modell der Rechenstation übers Relay, Werkzeuge hier."""
        app = self.owner.app
        cfg = app.cfg
        rep = _Reporter(link)
        st = self.owner.find(self.sid) or {}
        app.ui(self.owner._banner, self.sid, text)
        app.events.put(("log", tr('Fernarbeit: Auftrag von „{0}“ – {1}', st.get("name") or "?",
                                  chats.make_title(text, 60)) + "\n"))
        try:
            rep.add({"typ": "start", "job": job})
            info = link.call("GET", "/api/modelle", timeout=15).get("info")
            if not isinstance(info, dict) or not info.get("id"):
                raise RuntimeError("Auf dem PC ist gerade kein Sprachmodell geladen – bitte dort eines laden.")
            url = self._relay(link, str(info["id"]))
            vision, files = bool(info.get("vision")), bool(cfg.get("agent_enabled"))
            groups = cfg.get("tool_groups") if isinstance(cfg.get("tool_groups"), dict) else {}
            agent = Agent(lambda title, body: self._ask(rep, job, title, body, stop), files=files,
                          commands=bool(cfg.get("agent_commands")), workspace=str(cfg.get("agent_workspace") or ""),
                          folders=list(cfg.get("agent_folders") or []), confirm_actions=True,
                          web_access=bool(cfg.get("web_enabled")), vision=vision,
                          screenshot=app._screenshot_from_worker if vision and cfg.get("screenshots_enabled") else None,
                          control=bool(vision and cfg.get("control_enabled")), groups=groups,
                          git=bool(files and cfg.get("git_enabled")), network=bool(groups.get("network", True)),
                          devices=bool(groups.get("devices", True)), system_info=bool(groups.get("system", True)),
                          send_file=(lambda p: self._send(link, p)) if files else None)
            system = "\n\n".join(part for part in (
                str(cfg.get("system_prompt") or "").strip(), TIME_NOTE,
                REMOTE_PROMPT.format(device=net.this_device(), station=st.get("name") or "PC"),
                agent.system_prompt()) if part)
            self.history.append({"role": "user", "content": text, "_time": datetime.now().strftime(TIME_FMT)})
            max_tokens, n_ctx = _number(cfg, "max_tokens", int), int(info.get("n_ctx") or DEFAULTS["ctx"])
            level = denkstufen.chosen(cfg, denkstufen.from_info(info))
            params = {"temperature": _number(cfg, "temperature", float), "max_tokens": max_tokens,
                      "presence_penalty": _number(cfg, "presence_penalty", float),
                      **denkstufen.params(level, max_tokens)}

            def report(kind, data):
                if kind == "compressed":
                    self.history[data[0]]["_summary_before"] = data[1]
                elif kind == "info":
                    rep.add({"typ": "info", "job": job, "text": str(data)[:300]})

            budget = tool_budget(n_ctx, agent.tools, system)
            window = context.Window(url, system, self.history, [with_time(m) for m in self.history], agent.tools, n_ctx,
                                    max_tokens, _number(cfg, "image_tokens", int) if vision else 0, stop, report,
                                    budget=budget)
            messages = window.begin()
            n_before = len(messages)
            run_conversation(url, messages, params, agent, stop, self._events(rep, job), budget=budget,
                             prepare=window.prepare, on_overflow=window.overflow)
            self.history += messages[n_before:]
            self._save_chat(text)
            rep.add({"typ": "fertig", "job": job, "fehler": "Gestoppt." if stop.is_set() else ""})
        except Exception as e:  # noqa: BLE001 – geht als Meldung an den PC
            rep.add({"typ": "fertig", "job": job, "fehler": error_text(e) or type(e).__name__})
        finally:
            rep.close()
            app.ui(self.owner._banner, self.sid, None)

    @staticmethod
    def _events(rep: _Reporter, job: str):
        """Ereignisse von run_conversation als Meldungen an den PC."""
        state = {"thinking": False}

        def on_event(kind, data):
            if kind == "assistant_start":
                state["thinking"] = False
            elif kind == "reasoning" and not state["thinking"]:
                state["thinking"] = True
                rep.add({"typ": "denkt", "job": job})
            elif kind == "content":
                rep.add({"typ": "text", "job": job, "text": str(data)})
            elif kind == "tool_call":
                _icon, label, detail = describe_call(*data)
                rep.add({"typ": "werkzeug", "job": job, "label": label, "detail": detail})
            elif kind == "tool_result":
                rep.add({"typ": "ergebnis", "job": job, "ok": result_ok(data), "text": str(data or "")[:300]})
            elif kind == "info":
                rep.add({"typ": "info", "job": job, "text": str(data)[:300]})
        return on_event

    def _ask(self, rep: _Reporter, job: str, title: str, text: str, stop: threading.Event) -> str:
        """Rückfrage (Werkzeug-Thread) an den PC schicken und höchstens 30 Minuten warten."""
        qid, box = secrets.token_hex(6), [threading.Event(), "no"]
        self.answers[qid] = box
        rep.add({"typ": "frage", "job": job, "frage": qid, "titel": title, "text": text[:6000]})
        started = time.monotonic()
        while not box[0].wait(0.5):
            if stop.is_set() or not self.running or time.monotonic() - started > 1800:
                break
        self.answers.pop(qid, None)
        return box[1] if box[0].is_set() and box[1] in ("yes", "no", "all") else "no"

    def _send(self, link: net.StationLink, path) -> str:
        return str(link.send_file(path, Path(path).name).get("name") or Path(path).name)

    def _relay(self, link: net.StationLink, model: str) -> str:
        """Eigenes Relay – das oben gewählte Modell bleibt, wie es ist."""
        relay = self.relay
        if not (relay and relay.running and relay.model == model):
            if relay:
                relay.stop()
            relay = self.relay = net.Relay(link, model, lambda: backend.API_KEY)
            relay.start()
        relay.link = link
        return f"http://127.0.0.1:{relay.port}"

    def _save_chat(self, first: str):
        """Auch hier in der Chatliste: Man sieht später, was die KI getan hat."""
        if self.chat is None:
            self.chat = chats.new_chat()
            self.chat["title"] = tr('Fernarbeit: {0}', chats.make_title(first, 30))
            self.chat["fernarbeit"] = (self.owner.find(self.sid) or {}).get("name", "")
        self.chat["messages"] = list(self.history)
        try:
            chats.save(self.chat)
        except OSError:
            return
        self.owner.app.ui(self.owner.app.refresh_chat_list)
