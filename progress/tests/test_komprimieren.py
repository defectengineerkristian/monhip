"""Von Hand komprimieren: Ein Klick auf die Kontextanzeige fasst zusammen, was vor der letzten Frage steht, und die
Schritte der letzten Antwort; im Chat bleibt alles stehen. Im Teamwork gilt es für die eigene KI. Einmal die Auswahl für
sich, einmal die ganze App mit nachgestelltem llama-server: python -m unittest discover -s progress/tests
-p test_komprimieren.py"""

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
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "app"))

import arbeitsplan  # noqa: E402
import context  # noqa: E402

LONG = "Der Turm hat 214 Stufen. " * 100  # 2.500 Zeichen


def rounds(count: int) -> list[dict]:
    return [m for i in range(count) for m in ({"role": "user", "content": f"Frage {i}"},
                                              {"role": "assistant", "content": f"Antwort {i}: {LONG}"})]


def steps(count: int, result: str = LONG, last=()) -> list[dict]:
    """Eine Frage, count Werkzeug-Schritte und die Antwort."""
    out = [{"role": "user", "content": "Lies alles."}]
    for i in range(count):
        call = {"id": f"c{i}", "type": "function", "function": {"name": "read_file", "arguments": f'{{"path": "{i}"}}'}}
        out += [{"role": "assistant", "content": "", "tool_calls": [call]},
                {"role": "tool", "tool_call_id": f"c{i}", "content": f"Inhalt {i}: {result}"}]
    return out + [dict(m) for m in last]


DONE = {"role": "assistant", "content": "Alles gelesen."}


class ByHand(unittest.TestCase):
    def compress(self, history: list, answer=lambda part: f"KURZ {part.mark}") -> list:
        """Alles Mögliche zusammenfassen → Stellen; danach geht ans Modell nur noch der Rest."""
        parts = context.by_hand(history, history)
        for part in parts:
            with mock.patch.object(context, "summarize", lambda *_a: answer(part)):
                part.put(history, part.summarize("", 32768, threading.Event()))
        return parts

    def sent(self, history: list) -> list:
        return context.Window("", "System", history, history, None, 32768, 0, 0, threading.Event(), None).plain()

    def test_older_rounds_and_the_steps_of_the_last_answer(self):
        history = rounds(3) + steps(4, last=[DONE])
        before = json.dumps(history)
        old, work = self.compress(history)
        self.assertEqual((old.mark, old.at, old.old), ("_summary_before", 6, history[:6]))
        self.assertEqual((work.mark, work.at, len(work.old)), ("_steps_before", len(history) - 1, 9))
        self.assertEqual(work.old[0]["content"], "Lies alles.")  # die Aufgabe ist dabei
        system, question, answer = self.sent(history)
        self.assertIn("KURZ _summary_before", system["content"])
        self.assertTrue(question["content"].startswith("Lies alles.\n\n"))
        self.assertIn("KURZ _steps_before", question["content"])
        self.assertEqual(answer["content"], "Alles gelesen.")
        kept = [{k: v for k, v in m.items() if k[0] != "_"} for m in history]
        self.assertEqual(json.dumps(kept), before)  # im Chat bleibt alles
        self.assertEqual(context.by_hand(history, history), [])

    def test_only_what_is_worth_it(self):
        for h in ([], [DONE], rounds(1), rounds(2), steps(1, last=[DONE]), steps(4, "kurz", last=[DONE])):
            self.assertEqual(context.by_hand(h, h), [])
        images = [{"role": "user", "content": "Was ist das?", "_image_files": ["a.png"]}, DONE] * 2 + rounds(1)
        for history, marks in ((rounds(3), ["_summary_before"]), (images, ["_summary_before"]),
                               (steps(2, last=[DONE]), ["_steps_before"])):
            self.assertEqual([p.mark for p in context.by_hand(history, history)], marks)

    def test_again_later(self):
        history = steps(3, last=[DONE])
        self.compress(history)
        history += steps(3, last=[DONE])[1:]  # dieselbe Antwort ging weiter
        (part,) = self.compress(history, lambda p: f"{p.previous} + {len(p.old)}")
        self.assertEqual((part.at, part.previous), (len(history) - 1, "KURZ _steps_before"))
        self.assertEqual([m["_steps_before"] for m in history if "_steps_before" in m], ["KURZ _steps_before + 8"])
        history += rounds(3)
        (part,) = self.compress(history, lambda p: "ALLES")
        self.assertEqual((part.mark, part.at, part.previous, len(part.old)),
                         ("_summary_before", len(history) - 2, None, 6))  # ohne die schon erledigten Schritte
        history += rounds(2)
        (part,) = context.by_hand(history, history)
        self.assertEqual((part.previous, part.old), ("ALLES", history[-6:-2]))  # nur, was dazukam

    def test_a_stopped_answer_keeps_its_last_step_and_the_plan(self):
        plan = arbeitsplan.render(arbeitsplan.normalize([{"text": "Lesen", "status": "in_arbeit"}]))
        history = steps(4)
        history[2]["content"] = plan
        (part,) = self.compress(history)
        self.assertEqual([m["role"] for m in self.sent(history)], ["system", "user", "assistant", "tool"])
        self.assertTrue(history[part.at]["_steps_before"].endswith(plan))
        history += steps(3)[1:]
        (part,) = self.compress(history, lambda p: "WEITER")
        self.assertEqual(part.previous, "KURZ _steps_before")
        self.assertEqual(history[part.at]["_steps_before"], f"WEITER\n\n{plan}")
        history += steps(3)[1:]
        history[-1]["content"] = plan  # der neuere steht ohnehin noch da
        (part,) = self.compress(history, lambda p: "FAST")
        self.assertEqual(history[part.at]["_steps_before"], "FAST")

    def test_a_finished_answer_is_not_called_open(self):
        self.assertNotIn("offen", context.DONE_PROMPT)
        for history, prompt in ((steps(4, last=[DONE]), context.DONE_PROMPT), (steps(4), context.STEPS_PROMPT)):
            (part,) = context.by_hand(history, history)
            with mock.patch.object(context, "ask", return_value="KURZ") as ask:
                part.summarize("", 32768, threading.Event())
            self.assertEqual(ask.call_args.args[1], prompt)

    def test_stop_and_errors_change_nothing(self):
        history = rounds(3)
        (part,) = context.by_hand(history, history)
        stop = threading.Event()
        with mock.patch.object(context, "ask", side_effect=lambda *_a: stop.set() or "halb"):
            self.assertIsNone(part.summarize("", 32768, stop))
        with mock.patch.object(context, "ask", side_effect=OSError("weg")), self.assertRaises(OSError):
            part.summarize("", 32768, threading.Event())
        self.assertEqual(history, rounds(3))


class FakeLlama(BaseHTTPRequestHandler):
    """Fasst zusammen, sobald server.go frei ist; server.fail: antwortet mit einem Fehler."""

    def log_message(self, *args):
        pass

    def do_POST(self):
        srv, body = self.server, json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/tokenize":
            return self.reply(200, json.dumps({"tokens": list(range(len(body["content"]) // 4))}))
        summary = body["max_tokens"] > 1
        (srv.summaries if summary else srv.ahead).append(body["messages"])
        if summary:
            srv.go.wait(20)
            if srv.fail:
                return self.reply(500, json.dumps({"error": {"message": "kein Platz"}}))
        text = f"Kurzfassung {len(srv.summaries)}" if summary else "x"
        self.reply(200, f"data: {json.dumps({'choices': [{'delta': {'content': text}}]})}\n\ndata: [DONE]\n\n")

    def reply(self, status, text):
        try:
            self.send_response(status)
            self.send_header("Content-Length", str(len(text.encode())))
            self.end_headers()
            self.wfile.write(text.encode())
        except OSError:  # nach „Stopp“ ist die Verbindung zu
            pass


def gui_worker():
    import tkinter as tk
    import chats
    import monhip
    import teamwork_netz as room
    root, errors, report = tk.Tk(), [], {}
    root.report_callback_exception = lambda *args: errors.append(repr(args[1]))
    app = monhip.App(root)
    root.geometry("1100x760")
    llama = ThreadingHTTPServer(("127.0.0.1", 0), FakeLlama)
    llama.summaries, llama.ahead, llama.go, llama.fail = [], [], threading.Event(), False
    threading.Thread(target=llama.serve_forever, daemon=True).start()
    app.server.model, app.server.n_ctx, app.server.port = Path("m.gguf"), 32768, llama.server_port
    app.server.is_running = lambda: True
    box, shown = app.ctx_box, lambda: app.view.t.get("1.0", "end")

    def until(ok):
        end = time.time() + 20
        while not ok() and time.time() < end:
            yield

    def click():
        """Auf die Kontextanzeige und dann auf die Fläche darüber → was dort stand."""
        app.ctx_btn.invoke()
        root.update()
        seen = [box.label, box.open and box.winfo_rooty() + box.winfo_height() <= app.ctx_btn.winfo_rooty()]
        box.event_generate("<Button-1>", x=20, y=10)
        root.update()
        box.close()
        return seen

    def marks():
        return [(i, k, m[k]) for i, m in enumerate(app.history) for k in ("_summary_before", "_steps_before") if k in m]

    def steps_():
        app.chat_data, app.history = chats.new_chat(), rounds(1)
        app._save_chat()
        app._render_history()
        yield from until(lambda: app._ctx[0])
        report["little"] = [*click(), app.busy]
        app.history += rounds(2) + steps(4, last=[DONE])
        app._render_history()
        yield from until(lambda: app._ctx[0] and app._ctx[0] > 3000)
        report["start"] = [*click(), app.busy, app._stop_shown()]
        yield from until(lambda: llama.summaries and "Fasse ältere Unterhaltung zusammen" in shown())
        report["during"] = [*click(), "Fasse ältere Unterhaltung zusammen" in shown(), app.turn["new"](), marks()]
        before, app._ctx = app._ctx[0], (None, False)
        llama.go.set()
        yield from until(lambda: not app.busy and llama.ahead and app._ctx[0])
        text = shown()
        titles = ("6 Nachrichten", "Frühere Schritte zusammengefasst", "Antwort 0", "Antwort 1")
        report["done"] = [marks(), app.history[6]["_summary_count"], before - app._ctx[0] > 3500, click()[0],
                          [title in text for title in titles]]
        ahead = llama.ahead[-1]  # schon eingelesen: die Zusammenfassung statt der alten Nachrichten
        report["ahead"] = [[m["role"] for m in ahead], "Kurzfassung 1" in ahead[0]["content"],
                           "Kurzfassung 2" in ahead[1]["content"], "Turm" in json.dumps(ahead)]
        chats.flush()
        report["saved"] = [[k for k in m if k.endswith("_before")] for m in chats.load(app.chat_data["id"])["messages"]
                           if any(k.endswith("_before") for k in m)]

        app.history += rounds(4)  # „Stopp“ und Fehler lassen alles, wie es ist
        llama.go.clear()
        old, asked = marks(), len(llama.summaries)
        click()
        yield from until(lambda: len(llama.summaries) > asked)
        app._send_or_stop()
        yield from until(lambda: not app.busy)
        report["stopped"] = [marks() == old, "Komprimieren nicht möglich" in shown()]
        llama.fail = True
        llama.go.set()
        click()
        yield from until(lambda: not app.busy)
        yield
        report["failed"] = [marks() == old, "kein Platz" in shown()]
        llama.fail = False

        app.set_mode("room")  # im Teamwork: für die eigene KI
        with mock.patch.object(app.room, "show_invite"):
            app.room.create("Testraum", "127.0.0.1", 0, room.new_key())
            yield from until(lambda: app.room.connected)
        other = room.RoomClient("127.0.0.1", app.room.server.port, app.room.info["key"],
                                {"name": "Max", "ai": "Max-KI"}, lambda *a: None)
        other.join()
        sent = [other.post("human", f"Nachricht {i}: {LONG}") for i in range(4)]
        yield from until(lambda: sent[-1] in app.room.messages)
        app.room.estimate(0)
        yield from until(lambda: app.room.ctx[0])
        full = app.room.ctx[0]
        llama.go.clear()
        report["room"] = [click()[0], app.room.ai_busy, click()[0]]
        llama.go.set()
        yield from until(lambda: not app.room.ai_busy and app.room.ctx[0] and app.room.ctx[0] < full)
        last = app.room.summaries[-1]
        report["room_done"] = [last["upto"] == sent[-1], last["count"], last["text"].startswith("Kurzfassung"),
                               click()[0], [len(app.room._context(None, auto)) for auto in (True, False)],
                               "3 Nachrichten" in app.room.view.t.get("1.0", "end")]
        other.leave()

        app.set_mode("chat")  # Monhip wird mittendrin geschlossen
        llama.go.clear()
        asked = len(llama.summaries)
        click()
        yield from until(lambda: len(llama.summaries) > asked)
        report["closing"] = [app.busy, app.chat_data["id"], len(app.history), marks()]

    run = steps_()

    def tick():
        try:
            next(run)
            root.after(30, tick)
            return
        except StopIteration:
            pass
        except Exception as e:  # noqa: BLE001
            import traceback
            traceback.print_exc()
            errors.append(repr(e))
        print("REPORT " + json.dumps(report | {"errors": errors}, ensure_ascii=False), flush=True)
        with mock.patch("dialogs.askyesno", return_value=True):
            app.on_close()

    root.after(400, tick)
    root.mainloop()


@unittest.skipUnless(os.environ.get("DISPLAY") or sys.platform == "win32", "GUI benötigt einen Bildschirm")
class WholeApp(unittest.TestCase):
    def test_click_on_the_context_display(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as data:
            (Path(data) / "config.json").write_text(json.dumps({
                "ui_language": "de", "agent_workspace": str(Path(data) / "arbeit"), "room_name": "Tester",
                "room_ai": "Helfer"}), encoding="utf-8")
            result = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--gui-worker"], text=True,
                                    capture_output=True, timeout=100, encoding="utf-8",
                                    env={**os.environ, "MONHIP_DATA": data, "PYTHONDONTWRITEBYTECODE": "1",
                                         "PYTHONIOENCODING": "utf-8"})
            lines = [ln for ln in result.stdout.splitlines() if ln.startswith("REPORT ")]
            self.assertTrue(lines, result.stdout + result.stderr)
            report = json.loads(lines[-1][7:])
            self.assertEqual(report["errors"], [], result.stderr)
            busy, chat, count, marked = report["closing"]
            saved = json.loads((Path(data) / "chats" / f"{chat}.json").read_text(encoding="utf-8"))["messages"]
            self.assertEqual((busy, len(saved)), (True, count))
            self.assertEqual([[i, k, m[k]] for i, m in enumerate(saved) for k in m if k.endswith("_before")], marked)
        self.assertEqual(report["little"], ["Noch nichts zu komprimieren", True, False])
        self.assertEqual(report["start"], ["Jetzt komprimieren", True, True, True])  # mit „Stopp“ statt „Senden“
        self.assertEqual(report["during"], ["Erst, wenn die Antwort fertig ist", True, True, [], []])
        marks = [[6, "_summary_before", "Kurzfassung 1"], [15, "_steps_before", "Kurzfassung 2"]]
        self.assertEqual(report["done"], [marks, 6, True, "Noch nichts zu komprimieren", [True] * 4])
        self.assertEqual(report["ahead"], [["system", "user", "assistant", "user"], True, True, False])
        self.assertEqual(report["saved"], [["_summary_before"], ["_steps_before"]])
        self.assertEqual(report["stopped"], [True, False])
        self.assertEqual(report["failed"], [True, True])
        self.assertEqual(report["room"], ["Jetzt komprimieren", True, "Erst, wenn die Antwort fertig ist"])
        self.assertEqual(report["room_done"], [True, 3, True, "Noch nichts zu komprimieren", [1, 1], True])


if __name__ == "__main__":
    gui_worker() if sys.argv[1:] == ["--gui-worker"] else unittest.main()
