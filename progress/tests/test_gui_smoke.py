"""Rauchtest der Oberfläche unter Windows und Linux, in einem eigenen Prozess ohne echte Daten: alle Seiten der
Einstellungen, alle Designs, ein Chat mit Markdown, Code und Werkzeug-Blöcken, ein Teamwork-Raum als Gastgeber (echter
Server auf 127.0.0.1) – jede Tk-Fehlermeldung zählt als Fehler. Prüft auch, dass die Knöpfe Symbole haben, wo es eine
Icon-Schrift gibt (Windows: Segoe, Linux: app/fonts/MonhipIcons.ttf mit Pillow): python -m unittest discover -s progress/tests -p test_gui_smoke.py
"""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from unittest import mock

APP = Path(__file__).resolve().parents[2] / "app"


def images_in(widget) -> int:
    """So viele ttk-Knöpfe/-Beschriftungen unter widget zeigen ein Bild (Symbol)."""
    count = 0
    for child in widget.winfo_children():
        try:
            count += bool(str(child.cget("image")))
        except Exception:  # Widget ohne image-Option
            pass
        count += images_in(child)
    return count


class FakeLlama(BaseHTTPRequestHandler):
    """Nachgestellter llama-server: denkt, bis „Jetzt antworten“ kommt, und merkt sich die Anfragen."""

    def log_message(self, *args):
        pass

    def do_POST(self):
        srv, body = self.server, json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/tokenize":
            return self.reply({"tokens": list(range(len(body["content"]) // 4))})
        if self.path.endswith("/control"):
            srv.ended.append(body)
            srv.answer.set()
            return self.reply({"success": True})
        srv.requests.append(body)
        if not body["stream"]:  # Überschrift des Denkprozesses
            return self.reply({"choices": [{"message": {"content": "Überlegt kurz"}}]})
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        self.chunk({"role": "assistant"})
        if body["max_tokens"] > 1:
            self.chunk({"reasoning_content": "Ich überlege noch eine ganze Weile, bevor ich etwas dazu schreibe. "})
            srv.answer.wait(20)
            self.chunk({"content": "Hier ist die Antwort."})
        self.wfile.write(b"data: [DONE]\n\n")

    def chunk(self, delta):
        self.wfile.write(f"data: {json.dumps({'id': 'chatcmpl-7', 'choices': [{'delta': delta}]})}\n\n".encode())
        self.wfile.flush()

    def reply(self, data):
        raw = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def gui_worker():
    sys.path.insert(0, str(APP))
    import i18n
    with tempfile.TemporaryDirectory() as directory:
        data = Path(directory)
        config_file = data / "config.json"
        config_file.write_text(json.dumps({"ui_language": "de", "room_name": "Tester", "room_ai": "Helfer"}),
                               encoding="utf-8")
        initialize = i18n.initialize
        with mock.patch.object(i18n, "initialize", side_effect=lambda _path: initialize(config_file)):
            import monhip
        import chats
        import konfig
        import chatview
        import checkpoints
        import dialogs
        import experte
        import galerie
        import icons
        import images
        import medien
        import browser
        import memory
        import reminders
        import teamwork_netz as room
        import teamwork as roomui
        import themes
        import wachstum
        import tkinter as tk

        konfig.APP_DIR = data
        konfig.CONFIG_FILE = config_file
        konfig.MODEL_DIR = data / "modelle"
        chats.CHAT_DIR = data / "chats"
        chats.IMAGE_DIR = chats.CHAT_DIR / "bilder"
        checkpoints.DIR = data / "checkpoints"
        memory.FILE = data / "gedaechtnis.json"
        reminders.FILE = data / "erinnerungen.json"
        images.TEMP_DIR = data / "temp"
        roomui.CACHE_DIR = data / "cache"
        wachstum.DIR = data / "kulturen"
        root = tk.Tk()
        errors = []
        root.report_callback_exception = lambda *args: errors.append(args[1])
        app = monhip.App(root)
        app.app_dir = data
        report = {}

        def steps():
            # Einstellungen: jede Seite einmal
            for tab in app.settings_tabs:
                app.open_settings(tab)
                yield
            # Designs: alle, zuletzt wieder dunkel. Das offene Einstellungsfenster passt seine Breite jeweils an: jede
            # Seite hat Platz, und der letzte Reiter endet bündig mit dem Rahmen darunter
            nb, last = app.settings_nb, len(app.settings_nb.tabs()) - 1

            def tab_at(x):
                try:
                    return int(nb.index(f"@{x},8"))
                except (tk.TclError, ValueError):
                    return -1

            flush = report["tabs_flush"] = {}
            for key in themes.THEMES:
                app.set_theme(key, save=False)
                yield
                yield
                end = nb.winfo_width() + 20  # erstes Pixel rechts vom letzten Reiter
                while end > 0 and tab_at(end - 1) != last:
                    end -= 1
                pane = nb.nametowidget(nb.select()).winfo_width()
                flush[key] = {"end": end, "width": nb.winfo_width(),
                              "fits": max(f.winfo_reqwidth() for f in app.settings_tabs.values()) <= pane}
            app.close_settings()
            app.set_theme("dark", save=False)
            # Seitenleiste „Browser“ ohne pywebview: Hinweis und „Browser einrichten“, nichts wird gestartet
            with mock.patch.object(browser, "available", return_value=False):
                app.browser.show()
                for _ in range(100):  # unter Last erscheint die Leiste erst nach einigen Runden
                    yield
                    if app.browser.outer.winfo_ismapped():
                        break
                report["browser"] = {"shown": bool(app.browser.outer.winfo_ismapped()),
                                     "setup": app.browser.install_btn.winfo_manager() == "pack",
                                     "header": app.top_bar.winfo_width() >= app.top_bar.winfo_reqwidth() or
                                               app.main_frame.winfo_width() < app.top_bar.winfo_reqwidth()}
                app.browser.hide()
                yield
                report["browser"]["hidden"] = not app.browser.outer.winfo_ismapped()
            # Chat-Leiste, Unterkategorie „Experten-Modus“: neuer Experten-Chat (Ordnerwahl, geladenes Modell und
            # Auswertung nachgestellt) in der eigenen Liste, danach „Experten-Modus beenden“ → zu den Chats
            folder = data / "Verträge"
            folder.mkdir()
            job = SimpleNamespace(source=folder, pause_user=threading.Event(), pause_chat=threading.Event(),
                                  stop_event=threading.Event(), started=[])
            job.start = lambda: job.started.append(True)
            with mock.patch.object(app, "_expert_dialog", return_value="Fristen"), \
                    mock.patch("expertenmodus.filedialog.askdirectory", return_value=str(folder)), \
                    mock.patch.object(app.server, "is_running", return_value=True), \
                    mock.patch.object(app.server, "model", Path("m.gguf")), \
                    mock.patch.object(experte, "Job", return_value=job):
                app.new_expert_chat()
                for _ in range(100):
                    if app.expert_job:
                        break
                    yield
            yield
            cid = app.chat_data["id"]
            expert = report["expert"] = {
                "title": app.chat_data["title"], "focus": app.chat_data["experte"]["schwerpunkt"],
                "started": job.started, "in_experts": app.expert_tree.exists(cid),
                "in_chats": app.chat_tree.exists(cid), "selected": app.expert_tree.selection() == (cid,),
                "running": app.expert_tree.item(cid, "text").strip(), "bar": bool(app.expert_bar.winfo_manager())}
            app._expert_event(job, "finished", {"ok": 1, "total": 1})
            yield
            expert["done"] = app.expert_tree.item(cid, "text").strip()
            app._end_expert_mode(cid)
            yield
            expert["ended"] = {"in_chats": app.chat_tree.exists(cid), "in_experts": app.expert_tree.exists(cid),
                               "selected": app.chat_tree.selection() == (cid,),
                               "bar": bool(app.expert_bar.winfo_manager()), "list": bool(app.expert_list.winfo_manager())}
            app.new_chat()
            yield
            # Experimenteller Modus: Kultur anlegen, zusehen, anhalten, im Chat ausprobieren, löschen (Wachsen und Laden
            # nachgestellt)
            grown_model, said, loads = data / "klein.gguf", [], []
            grown_model.write_bytes(b"GGUF" + bytes(2000))

            class FakeCulture:
                ident, started = 1, False

                def __init__(self, state, exe, ngl, extra, log, tell):
                    self.state, self.tell, self.stop_event = state, tell, threading.Event()

                def start(self):
                    self.started = True

                def stop(self):
                    self.tell("stopped", None)

                def grow(self, share):
                    self.state["history"].append({"learn": share, "test": share, "general": 1.0, "genes": 3})
                    self.state["genes"] = [[7, 0.5, []]]
                    self.state["samples"] = [["Wort: Hund", "B", "Ein Tier", "B"]]
                    folder = wachstum.folder_of(self.state)
                    folder.mkdir(parents=True, exist_ok=True)
                    (folder / "stand.json").write_text(json.dumps(self.state), encoding="utf-8")
                    self.tell("generation", len(self.state["history"]) - 1)

            def lines(canvas):  # Kurven, also Linien mit mehr als zwei Punkten
                return sum(canvas.type(i) == "line" and len(canvas.coords(i)) > 4 for i in canvas.find_all())

            with mock.patch.object(wachstum, "Culture", FakeCulture), \
                    mock.patch.object(app, "_selected_server", return_value={"exe": "llama-server"}), \
                    mock.patch.object(app, "models", [grown_model]), \
                    mock.patch.object(app, "_begin_load", side_effect=lambda model, *_a, lora=None: loads.append(
                        (model.name, lora and lora.name))), \
                    mock.patch.object(wachstum, "build", return_value=data / "generation-2.gguf"), \
                    mock.patch.object(wachstum, "delete", side_effect=lambda s: (
                        wachstum.folder_of(s) / "stand.json").unlink()), \
                    mock.patch.object(dialogs, "showinfo", side_effect=lambda _title, text, **_kw: said.append(text)), \
                    mock.patch.object(dialogs, "askyesno", side_effect=lambda _title, text, **_kw: (
                        said.append(text) or True)):
                app.open_growth()
                win = app.growth_win
                for _ in range(300):
                    if win.models and win.canvas.winfo_width() > 1:
                        break
                    yield
                growth = report["growth"] = {"models": list(win.model_box["values"]), "new": win.state is None,
                                             "delete_off": win.delete_btn.instate(["disabled"])}
                win.environment_box.current(2)  # eigene Beispiele, aber noch keine eingetragen
                win._show_choice()
                yield
                growth["examples"] = win.examples_frame.winfo_manager() == "grid"
                win._start_or_stop()
                growth["too_few"] = said.pop()
                win.environment_box.current(0)
                win._show_choice()
                win._start_or_stop()
                culture = app.culture
                for _ in range(100):
                    if culture.started:
                        break
                    yield
                for share in (0.5, 0.6, 0.75):
                    culture.grow(share)
                    yield
                culture.tell("trial", (3, 12))
                yield
                yield
                growth["running"] = {
                    "started": culture.started, "button": str(win.go.cget("text")), "curves": lines(win.canvas),
                    "legend": win.legend.get("1.0", "end").split(), "status": str(win.status.cget("text")),
                    "line": app.growth_status.winfo_manager() and app.growth_status.cget("text"),
                    "locked": win.culture_box.instate(["disabled"]),
                    "answers": win.answers.get("2.0", "2.end").split("\t"), "images_wait": app.images._unload_chat()}
                win._show_generation(1)
                growth["hover"] = win.legend.get("1.0", "end").split()[:4]
                for key in themes.THEMES:  # gezeichnet wird in den Farben des neuen Designs
                    app.set_theme(key, save=False)
                    yield
                    growth.setdefault("colors", []).append(win.canvas.cget("background") == app.theme.pal["bg"])
                app.set_theme("dark", save=False)
                said.clear()
                app.load_model(grown_model)  # hält nach Rückfrage an und lädt dann
                for _ in range(100):
                    if loads:
                        break
                    yield
                growth["load_original"] = {"asked": len(said), "loads": list(loads), "running": app.culture is not None}
                win._load(culture.state["id"])
                growth["paused"] = [str(win.go.cget("text")), win.try_btn.instate(["!disabled"]),
                                    bool(win.bar.winfo_ismapped()), app.growth_status.winfo_manager()]
                loads.clear()
                win._try()
                for _ in range(100):
                    if loads:
                        break
                    yield
                growth["try"] = {"loads": list(loads), "closed": not win.alive()}
                app.open_growth()
                win = app.growth_win
                win._choose(1)
                win._delete()
                growth["deleted"] = [len(win.states), win.state is None]
                win.win.destroy()
            # Ein gewachsenes Modell antwortet ohne System-Prompt, Werkzeuge, Uhrzeit und Denken und auf jede Frage für
            # sich. Ein Experten-Chat braucht seine Dokumente: Dort fragt es immer nach, auch wenn der Nutzer das sonst
            # abgeschaltet hat
            app.confirm_var.set(False)
            ask = [app._make_agent().confirm_actions]
            with mock.patch.object(app.server, "model", grown_model), \
                    mock.patch.object(app.server, "last", {"lora": data / "generation-2.gguf"}):
                asked = {"role": "user", "content": "Hund?", "_time": "2026-12-28 18:00"}
                growth["plain"] = [app._make_agent(), app._system_prompt(None), app._think_level(),
                                   app._api_message(asked)["content"]]
                talk = [asked, {"role": "assistant", "content": "B"}, {**asked, "content": "Tisch?"}]
                with mock.patch.object(app, "history", talk), \
                        mock.patch.object(app.server, "is_running", return_value=True):
                    growth["alone"] = [m["content"] for m in app._window({}, None, None, None)[0].plain()]
                    params, _agent = app._prepare_turn()
                    growth["greedy"] = [params["temperature"], params["presence_penalty"], params["max_tokens"]]
                    with mock.patch.object(app, "_window", side_effect=AssertionError):
                        app.read_ahead()  # vor der nächsten Frage steht nichts fest
                app._handle_stream("info", "Schreib „weiter“")
                growth["cut"] = "kein Ende" in app.view.t.get("1.0", "end")
                app._show_placeholder()
                growth["greeting"] = "ohne System-Prompt" in app.view.t.get("1.0", "end")
                with mock.patch.object(app, "chat_data", {"experte": {"quelle": str(data)}}):
                    ask.append(app._make_agent().confirm_actions)
                growth["label"] = app.model_label(grown_model)
            growth["asks"] = ask
            app.confirm_var.set(True)
            yield
            # Chat: Markdown, Code, Werkzeuge, Gedankengang
            v = app.view
            v.clear()
            v.user("Hallo **Monhip**")
            v.markdown("# Titel\n\n- Punkt *eins*\n- Punkt `zwei`\n\n```python\nprint('hi')\n```\n\n| a | b |\n|---|---|\n| 1 | 2 |")
            n = v.tool_begin("Websuche", "monhip", '{"query": "monhip"}', icon="🌐")
            v.tool_end(n, "Ergebnis", True)
            v.tool_static("Datei lesen", "a.txt", '{"path": "a.txt"}', "Inhalt", False, icon="✎")
            t = v.think_begin()
            v.think_append(t, "Ich überlege …")
            v.think_end(t)
            v.footer("{}", 12.5)
            yield
            # Vorab einlesen, dann eine Antwort mit „Jetzt antworten“ – alles an einem nachgestellten llama-server
            llama = ThreadingHTTPServer(("127.0.0.1", 0), FakeLlama)
            llama.requests, llama.ended, llama.answer = [], [], threading.Event()
            threading.Thread(target=llama.serve_forever, daemon=True).start()
            until = lambda ok: iter(lambda t=time.time() + 20: bool(ok()) or time.time() > t, True)
            with mock.patch.object(app.server, "is_running", return_value=True), \
                    mock.patch.object(app.server, "model", Path("m.gguf")), \
                    mock.patch.object(app.server, "n_ctx", 32768), \
                    mock.patch.object(app.server, "port", llama.server_port):
                app.new_chat()
                app.read_ahead()
                for _ in until(lambda: llama.requests):
                    yield
                app.input.insert("1.0", "Hallo")
                app._typing()  # schon eingelesen – keine zweite Anfrage
                yield
                ahead = list(llama.requests)
                app.send()
                for _ in until(lambda: "Jetzt antworten" in v.t.get("1.0", "end")):
                    yield
                link = next(iter(v.t.tag_nextrange("link", "1.0")), None)
                v.t.see(link)
                yield
                x, y, _w, _h = v.t.bbox(link)
                for event in ("<Motion>", "<Button-1>"):
                    v.t.event_generate(event, x=x + 3, y=y + 3)
                yield
                link_gone = "Jetzt antworten" not in v.t.get("1.0", "end")
                for _ in until(lambda: not app.busy and len(llama.requests) > 2):
                    yield
                app.input.insert("1.0", "W")
                app._typing()  # neuer Verlauf: die Antwort von eben liest es gleich mit ein
                for _ in until(lambda: len(llama.requests) > 3):
                    yield
                app.input.delete("1.0", "end")
            llama.shutdown()
            real, last = llama.requests[1], llama.requests[-1]
            report["ahead"] = {
                "one": len(ahead) == 1, "tokens": ahead[0]["max_tokens"], "slot": ahead[0]["id_slot"],
                "same_start": ahead[0]["messages"][0] == real["messages"][0] and bool(ahead[0]["tools"])
                and ahead[0]["tools"] == real["tools"], "limit": real["thinking_budget_tokens"],
                "ended": llama.ended, "link_gone": link_gone, "answer": "Hier ist die Antwort." in v.t.get("1.0", "end"),
                "open": bool(v.t.tag_cget(f"body:{max(n for n, b in v.blocks.items() if b['kind'] == 'think')}", "elide")
                             in ("0", "")), "next": [m["role"] for m in last["messages"]], "next_tokens": last["max_tokens"]}
            app.new_chat()
            yield
            v.clear()
            # Mausrad: unter Linux (Tk 8.6) als Taste 5, sonst <MouseWheel> – der Chat muss weich nach unten scrollen
            v.markdown("\n\n".join(f"Absatz {i}: " + "Text " * 30 for i in range(80)))
            yield
            v.t.yview_moveto(0)
            v._stick = False
            yield
            for _ in range(3):
                if sys.platform == "win32":
                    v.t.event_generate("<MouseWheel>", delta=-120, x=20, y=20)
                else:
                    v.t.event_generate("<Button-5>", x=20, y=20)
            for _ in range(8):  # ~0,15 s weiches Scrollen
                yield
            report["wheel_scrolled"] = v.t.yview()[0] > 0
            # Ziehen in einem schmalen Fenster: Spaltenbreite bleibt beim Ziehen, danach kommt die passende;
            # ein einzelner Sprung (Maximieren, Andocken) gilt sofort
            root.minsize(400, 300)
            root.geometry("820x700")
            for _ in range(5):
                yield
            time.sleep(0.25)
            yield
            frame = v.t.master

            def expect():
                return min(frame.winfo_width() - v._sb.winfo_width(), v._s(chatview.MAX_COLUMN) + 2 * v._padx)

            root.geometry("790x700")  # erster Schritt nach einer Pause: sofort
            root.update()
            jump = {"width": v.t.winfo_width(), "expect": expect()}
            before = v.t.winfo_width()
            with mock.patch.object(chatview, "COLUMN_SETTLE_MS", 600):  # auch ein ausgelasteter Rechner schafft das
                root.geometry("760x700")  # gleich danach: Ziehen
                root.update()
                during = v.t.winfo_width()
            time.sleep(0.7)
            yield
            yield
            report["column"] = {"before": before, "during": during, "after": v.t.winfo_width(), "expect": expect(),
                                "jump": jump}
            # Teamwork: Raum als Gastgeber auf 127.0.0.1, Seitenleiste mit Symbolen
            app.set_mode("room")
            with mock.patch.object(app.room, "show_invite"):
                app.room.create("Testraum", "127.0.0.1", 0, room.new_key())
                deadline = time.time() + 15
                while not app.room.connected and time.time() < deadline:
                    yield
            report["connected"] = app.room.connected
            report["state"] = app.room.state
            yield
            report["room_icons"] = images_in(app.room_side)
            app.room.open_tasks()
            yield
            app.room._tasks_win.destroy()
            with mock.patch.object(dialogs, "askyesno", return_value=True):
                app.room.leave()
            yield
            # Bilder: Galerie mit einem Bild, große Vorschau, Platzhalter, zurück in den Chat
            probe = tk.PhotoImage(master=root, width=64, height=48)
            probe.put("#3366aa", to=(0, 0, 64, 48))
            probe.write(str(data / "probe.png"), format="png")
            app.images.gallery = galerie.Gallery(data / "bilder")
            item = app.images.gallery.add((data / "probe.png").read_bytes(),
                                          {"prompt": "Ein blaues Rechteck", "width": 64, "height": 48, "seed": 1})
            app.set_mode("images")
            yield
            app.images.show_image(item)
            yield
            report["images"] = {"listed": len(app.images.tree.get_children()), "shown": app.images.shown is item,
                                "icons": images_in(app.images.page), "page": app.images.page.winfo_ismapped()}
            # Unterbereiche: „Bild bearbeiten“ markiert, ohne Formatwahl, mit Zeile für die Vorlage
            ims = app.images
            report["images"]["create_selected"] = ims.create_btn.instate(["selected"])
            ims.set_mode("edit")
            yield
            report["images"]["edit"] = {
                "selected": ims.edit_btn.instate(["selected"]) and not ims.create_btn.instate(["selected"]),
                "format_hidden": not ims.format_combo.winfo_manager(), "row": bool(ims.source_row.winfo_manager())}
            with mock.patch.object(dialogs, "showerror"):  # Linux ohne Pillow/ImageMagick: Vorlage geht nicht
                ims._use_in("edit")(item)  # Galerie-Bild weiterbearbeiten
                deadline = time.time() + 30
                while ims.source is None and time.time() < deadline:
                    yield
            report["images"]["edit"]["source"] = ims.source is not None and ims.mode == "edit"
            # „Modell laden“ mit fehlender Datei: nachfragen, herunterladen (nachgestellt), danach laden
            key = ims.model_key()
            state = {"ready": False, "installed": 0, "progress": []}
            plan = {"program": [], "weights": [("teil.gguf", "http://example.invalid/teil.gguf", 2000,
                                                data / "teil.gguf")], "size": 2000, "tag": "", "kind": ""}

            def fake_install(_plan, progress, _cancel):
                for done in (1000, 2000):
                    progress(done, 2000)
                    state["progress"].append(done)
                state["ready"] = True
                state["installed"] += 1

            with mock.patch.object(medien.sdcpp, "ready", lambda _k: state["ready"]), \
                    mock.patch.object(medien.sdcpp, "plan", return_value=plan), \
                    mock.patch.object(medien.sdcpp, "install", side_effect=fake_install), \
                    mock.patch.object(dialogs, "askyesno", return_value=True), \
                    mock.patch.object(ims.server, "start", side_effect=lambda k, _c: setattr(ims.server, "model", k)), \
                    mock.patch.object(ims.server, "is_running", lambda: ims.server.model is not None):
                ims.load()
                deadline = time.time() + 30
                while (ims.busy or ims._checking or ims.server.model != key) and time.time() < deadline:
                    yield
                yield
                report["images"]["load"] = {"installed": state["installed"], "progress": state["progress"],
                                            "loaded": ims.server.model == key, "engine": ims.engine_var.get()}
            ims.server.model = None
            app.images.new_image()
            yield
            report["images"]["back_to_create"] = ims.mode == "create" and ims.create_btn.instate(["selected"])
            # Unterbereich „3D-Modell“: keine Beschreibung, dafür Feinheit und Vorlage; ein fertiges Modell in der
            # Galerie zeigt seine eigenen Aktionen (Ansehen, STL, GLB)
            ims.set_mode("3d")
            yield
            glb = data / "modell.glb"
            glb.write_bytes(b"glTF")  # Inhalt egal – hier geht es nur um die Oberfläche
            model = ims.gallery.add_model((data / "probe.png").read_bytes(), glb, {"prompt": "Ein Würfel",
                                                                                   "width": 64, "height": 48})
            ims.refresh_list(select=model["file"])
            ims.show_image(model)
            yield
            report["images"]["3d"] = {
                "selected": ims.model3d_btn.instate(["selected"]), "button": ims.gen_btn.cget("text"),
                "no_prompt": not ims._inp.winfo_manager(), "detail": bool(ims.res_combo.winfo_manager()),
                "source_row": bool(ims.source_row.winfo_manager()), "variants": len(ims.pick.cget("values")),
                "actions3d": bool(ims.actions3d.winfo_manager()) and not ims.actions.winfo_manager()}
            ims.set_mode("create")
            yield
            report["images"]["3d"]["back"] = bool(ims._inp.winfo_manager()) and not ims.res_combo.winfo_manager()
            # 3D-Modell aus einer Beschreibung: Bildmodell laden, Bild erzeugen, Bildmodell beenden, dann TRELLIS.2 –
            # Bild und 3D-Modell landen in der Galerie (Bildmodell und trellis-cli nachgestellt)
            ims.set_mode("3d")
            ims.from_var.set("text")
            ims._on_from()
            yield
            text_ui = {"prompt": bool(ims._inp.winfo_manager()), "no_source": not ims.source_row.winfo_manager(),
                       "improve": bool(ims.improve_btn.winfo_manager())}
            calls, before = [], len(ims.gallery.snapshot())
            import trellis

            def fake_start(key, _stop):
                calls.append("laden")
                ims.server.model = key

            def fake_generate(prompt, w, h, count, seed, stop, on_progress=None, **_kw):
                calls.append(("bild", prompt, w, h))
                if on_progress:
                    on_progress(1, 1, None)
                return [(data / "probe.png").read_bytes()]

            def fake_trellis(variant, image, out, res, seed, stop, on_progress=None, log=None):
                calls.append(("3d", Path(image).is_file(), res))
                if on_progress:
                    on_progress({"stage": 4, "step": 3, "steps": 12, "eta": None})
                out.write_bytes(b"glTF")
                return out

            with mock.patch.object(medien.sdcpp, "ready", return_value=True), \
                    mock.patch.object(trellis, "ready", return_value=True), \
                    mock.patch.object(ims.server, "ready_for", side_effect=lambda k: ims.server.model == k), \
                    mock.patch.object(ims.server, "start", side_effect=fake_start), \
                    mock.patch.object(ims.server, "generate", side_effect=fake_generate), \
                    mock.patch.object(ims.server, "stop", side_effect=lambda *a: calls.append("beenden")), \
                    mock.patch.object(trellis, "generate", side_effect=fake_trellis):
                ims.server.model = None
                ims.prompt.delete("1.0", "end")
                ims.prompt.insert("1.0", "eine Teekanne aus Porzellan")
                ims.generate()
                deadline = time.time() + 20
                while (ims.busy or not calls or calls[-1][0] != "3d") and time.time() < deadline:
                    yield
                for _ in range(5):
                    yield
            items = ims.gallery.snapshot()
            report["images"]["text3d"] = {
                "ui": text_ui, "order": [c if isinstance(c, str) else c[0] for c in calls],
                "hint": bool(calls) and len(calls) > 1 and calls[1][1].startswith("eine Teekanne aus Porzellan")
                and calls[1][1].endswith(medien.OBJECT_HINT),
                "new_items": len(items) - before, "model_first": bool(items and items[0].get("model3d")),
                "image_linked": bool(items and items[0].get("image") == items[1]["file"]),
                "shown": ims.shown is items[0] if items else False, "busy": ims.busy}
            ims.server.model = None
            ims.from_var.set("image")
            ims._on_from()
            ims.set_mode("create")
            yield
            app.set_mode("chat")
            report["images"]["hidden"] = not app.images.page.winfo_ismapped()
            report["chat_icons"] = images_in(app.root)
            report["render"] = bool(icons.RENDER)
            report["family"] = icons.FAMILY

        it = steps()

        def tick():
            try:
                next(it)
                root.after(80, tick)
            except StopIteration:
                finish()
            except BaseException as error:
                errors.append(error)
                finish()

        def finish():
            report["errors"] = [f"{type(e).__name__}: {e}" for e in errors]
            print("REPORT " + json.dumps(report, ensure_ascii=False))
            app.room.server = app.room.client = None
            app.on_close()

        root.after(600, tick)
        root.mainloop()


@unittest.skipUnless(os.environ.get("DISPLAY") or sys.platform == "win32", "GUI benötigt einen Bildschirm")
class GuiSmoke(unittest.TestCase):
    def test_settings_themes_chat_and_room(self):
        result = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--gui-worker"], text=True,
                                capture_output=True, timeout=120, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
        lines = [ln for ln in result.stdout.splitlines() if ln.startswith("REPORT ")]
        self.assertTrue(lines, result.stdout + result.stderr)
        report = json.loads(lines[-1][7:])
        self.assertEqual(report["errors"], [], result.stderr)
        self.assertTrue(report["connected"], report)
        self.assertTrue(report["wheel_scrolled"], "Mausrad scrollt den Chat nicht")
        self.assertEqual(report["ahead"], {
            "one": True, "tokens": 1, "slot": 0, "same_start": True, "limit": 5461,
            "ended": [{"id": "chatcmpl-7", "action": "reasoning_end"}], "link_gone": True, "answer": True, "open": False,
            "next": ["system", "user", "assistant", "user"], "next_tokens": 1})
        self.assertEqual(report["browser"], {"shown": True, "setup": sys.platform == "win32", "header": True,
                                             "hidden": True}, report["browser"])
        self.assertEqual({k: v for k, v in report["tabs_flush"].items()
                          if not v["fits"] or v["end"] != v["width"]}, {},
                         "Einstellungen: Seite passt nicht ins Fenster oder Reiter enden nicht bündig mit dem Rahmen")
        img = report["images"]
        self.assertEqual((img["listed"], img["shown"], img["page"], img["hidden"]), (1, True, True, True), img)
        # Bereich Bilder: Unterbereiche, Vorlage aus der Galerie, fehlende Datei laden und danach das Modell laden
        self.assertTrue(img["create_selected"] and img["back_to_create"], img)
        self.assertEqual((img["edit"]["selected"], img["edit"]["format_hidden"], img["edit"]["row"]),
                         (True, True, True), img)
        if sys.platform == "win32" or importable("PIL"):
            self.assertTrue(img["edit"]["source"], img)
        self.assertEqual((img["load"]["installed"], img["load"]["progress"], img["load"]["loaded"]),
                         (1, [1000, 2000], True), img)
        self.assertIn("Qwen-Image 2.1", img["load"]["engine"])  # Standard-Bildmodell, „Geladen: …“
        self.assertEqual(img["3d"], {"selected": True, "button": "3D-Modell erzeugen", "no_prompt": True, "detail": True,
                                     "source_row": True, "variants": 3, "actions3d": True, "back": True}, img)
        self.assertEqual(img["text3d"], {
            "ui": {"prompt": True, "no_source": True, "improve": True},
            "order": ["laden", "bild", "beenden", "3d"],  # Bildmodell aus dem Grafikspeicher, bevor TRELLIS.2 rechnet
            "hint": True, "new_items": 2, "model_first": True, "image_linked": True, "shown": True, "busy": False}, img)
        self.assertEqual(report["expert"], {
            "title": "Verträge", "focus": "Fristen", "started": [True], "in_experts": True, "in_chats": False,
            "selected": True, "running": "Verträge · wertet aus …", "bar": True, "done": "Verträge",
            "ended": {"in_chats": True, "in_experts": False, "selected": True, "bar": False, "list": False}})
        growth = report["growth"]
        self.assertEqual((growth["models"], growth["new"], growth["delete_off"], growth["examples"]),
                         (["klein  (2,0 KB)"], True, True, True), growth)
        self.assertIn("mindestens 8 Beispiele", growth["too_few"])
        self.assertEqual(growth["running"], {
            "started": True, "button": "Anhalten", "curves": 3, "status": "Generation 3 entsteht: Mutation 3 von 12",
            "legend": "Generation 2 ● neue Aufgaben 75 % ● Übungsaufgaben 75 % ● übriges Wissen 100 %".split(),
            "line": "Wächst · Generation 2 · 75 % richtig", "locked": True, "images_wait": False,
            "answers": ["Wort: Hund", "B", "Ein Tier ✗", "B ✓"]})
        self.assertEqual((growth["hover"], set(growth["colors"])), (["Generation", "1", "●", "neue"], {True}))
        self.assertEqual(growth["load_original"], {"asked": 1, "loads": [["klein.gguf", None]], "running": False})
        self.assertEqual(growth["paused"], ["Weiter wachsen lassen", True, False, ""])
        self.assertEqual(growth["try"], {"loads": [["klein.gguf", "generation-2.gguf"]], "closed": True})
        self.assertEqual((growth["deleted"], growth["asks"], growth["label"]),
                         ([0, True], [False, True], "klein · gewachsen, Generation 2"))
        self.assertEqual((growth["plain"], growth["greeting"]), ([None, "", "off", "Hund?"], True))
        self.assertEqual((growth["alone"], growth["greedy"], growth["cut"]), (["", "Tisch?"], [0, 0, 1000], True))
        col = report["column"]
        self.assertEqual(col["during"], col["before"], f"Spalte ändert beim Ziehen ihre Breite: {col}")
        self.assertLessEqual(abs(col["after"] - col["expect"]), 2, f"Spalte hat danach nicht die richtige Breite: {col}")
        self.assertLessEqual(abs(col["jump"]["width"] - col["jump"]["expect"]), 2,
                             f"einzelner Größensprung wartet unnötig: {col}")
        if report["render"]:  # Icon-Schrift da: Seitenleiste des Raums mit Symbolen (wie unter Windows)
            self.assertGreaterEqual(report["room_icons"], 5, report)
        if sys.platform.startswith("linux") and importable("PIL"):
            self.assertTrue(report["render"], "Linux mit Pillow: Symbole müssen gezeichnet werden")
            self.assertEqual(report["family"], "Monhip Icons")


def importable(name: str) -> bool:
    import importlib.util
    return importlib.util.find_spec(name) is not None


if __name__ == "__main__":
    if sys.argv[1:] == ["--gui-worker"]:
        gui_worker()
    else:
        unittest.main()
