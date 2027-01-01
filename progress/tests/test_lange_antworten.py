"""Lange Antworten: Das Modell arbeitet ohne Höchstzahl an Schritten, bis es fertig ist oder der Nutzer „Stopp“ drückt.
Wird der Kontext knapp, fasst Monhip die früheren Schritte zusammen; die Anzeige bleibt flott, und der Chat wird
zwischendurch gespeichert: python -m unittest discover -s progress/tests -p test_lange_antworten.py"""

import gc
import itertools
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "app"))

import agent  # noqa: E402
import arbeitsplan  # noqa: E402
import context  # noqa: E402
import teamwork_netz as room  # noqa: E402
from backend import ContextFull  # noqa: E402


def call(nr: int, name: str = "read_file", **args) -> dict:
    return {"id": f"c{nr}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


class AgentCase(unittest.TestCase):
    """Ein Agent, dessen „read_file“ nur mitschreibt."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.a = agent.Agent(lambda *x: "yes", files=True, workspace=tmp.name, confirm_actions=False)
        self.a.tool_read_file = self.read
        self.ran, self.events, self.stop = [], [], threading.Event()
        self.messages = [{"role": "user", "content": "Lies alles."}]

    def read(self, path):
        self.ran.append(path)
        return f"Inhalt von {path} " + "x" * 300

    def kinds(self, *wanted) -> list:
        return [k for k, _ in self.events if k in wanted]

    def check_order(self, messages: list):
        """Hinter jedem Schritt stehen genau die Ergebnisse seiner Aufrufe."""
        open_calls = []
        for m in messages:
            if m["role"] == "tool":
                self.assertEqual(m["tool_call_id"], open_calls.pop(0))
            else:
                self.assertEqual(open_calls, [])
                open_calls = [c["id"] for c in m.get("tool_calls") or []]
        self.assertEqual(open_calls, [])


class NoStepLimit(AgentCase):
    def run_turns(self, turn):
        """turn(n) → Werkzeugaufrufe des n-ten Schritts"""
        count = itertools.count(1)

        def fake(*_args):
            calls = turn(next(count))
            return ("" if calls else "Fertig."), calls, ""

        with mock.patch.object(agent, "chat_turn", side_effect=fake):
            agent.run_conversation("http://x", self.messages, {}, self.a, self.stop, lambda *e: self.events.append(e))
        self.check_order(self.messages)

    def test_works_on_until_the_model_is_done(self):
        self.run_turns(lambda n: [call(n, path=f"{n}.txt")] if n <= 300 else [])
        self.assertEqual(self.ran, [f"{n}.txt" for n in range(1, 301)])
        self.assertEqual(self.messages[-1], {"role": "assistant", "content": "Fertig."})
        self.assertEqual(self.kinds("info", "error"), [])  # kein Hinweis, kein „weiter“ nötig

    def test_stop_ends_an_endless_loop(self):
        def read(path):  # der 150. Aufruf hängt
            if len(self.ran) >= 150:
                time.sleep(8)
            return self.read(path)

        self.a.tool_read_file = read
        pressed = []

        def press():
            while len(self.ran) < 150:
                time.sleep(0.01)
            time.sleep(0.1)
            pressed.append(time.monotonic())
            self.stop.set()

        threading.Thread(target=press, daemon=True).start()
        self.run_turns(lambda n: [call(n, path="immer dieselbe.txt")])  # ohne „Stopp“ liefe das ewig
        self.assertLess(time.monotonic() - pressed[0], 1)
        self.assertEqual(self.messages[-1]["content"], agent.STOPPED)

    def test_after_stop_every_call_has_a_result(self):
        written = []
        self.a.tool_write_file = lambda path, content: written.append(path) or self.stop.set() or "Gespeichert."
        self.run_turns(lambda n: [call(i, "write_file", path=f"{i}", content="x") for i in range(3)])
        self.assertEqual(written, ["0"])  # nur was schon lief
        self.assertEqual([m["content"] for m in self.messages[2:]], ["Gespeichert."] + [agent.STOPPED] * 2)

    def test_stop_while_the_model_writes_a_call(self):
        self.run_turns(lambda n: self.stop.set() or [call(1, path="a")])
        self.assertEqual((self.ran, self.messages[-1]["content"]), ([], agent.STOPPED))
        self.assertEqual(self.kinds("tool_call"), [])


class EarlierSteps(AgentCase):
    """Wird es mitten in der Antwort eng, gehen die früheren Schritte als Zusammenfassung mit."""

    N_CTX = 4000

    def work(self, steps: int, history=None, system="System", hidden=0, auto=True, summarize=None, results=None):
        """Das nachgestellte Modell ruft steps-mal ein Werkzeug auf und lehnt ab, was nicht in den Kontext passt;
        hidden: so viele Tokens zählt es mehr als Monhip. → (Window, Anfragen, Nachrichten der Antwort)"""
        self.covered, self.sent, self.refused = [], [], 0
        history = history or self.messages

        def fake_summarize(_url, previous, part, _n_ctx, _stop, prompt):
            if prompt is context.STEPS_PROMPT:
                self.assertEqual(part[0]["content"], history[-1]["content"])  # die Aufgabe ist immer dabei
                self.assertEqual(bool(previous), bool(self.covered))
                self.covered += [m["tool_call_id"] for m in part if m["role"] == "tool"]
                return f"Erledigt bis {self.covered[-1]}."
            return "Früher ging es um Obst."

        def fake_turn(_url, messages, _params, _tools, stop, _on_event):
            if stop.is_set():
                return "", [], ""
            size = context.measure("", messages)[0] + hidden
            if size > self.N_CTX:
                self.refused += 1
                raise ContextFull(size, self.N_CTX)
            self.sent.append(messages)
            n = len(self.sent)
            return ("", [call(n, path=f"{n}.txt")], "") if n <= steps else ("Fertig.", [], "")

        if results:
            self.a.tool_read_file = lambda path: results.get(path) or self.read(path)
        window = context.Window("", system, history, history, None, self.N_CTX, 0, 0, self.stop,
                                lambda *e: self.events.append(e), auto)
        with mock.patch.object(context, "count_tokens", side_effect=OSError), \
                mock.patch.object(context, "summarize", summarize or fake_summarize), \
                mock.patch.object(agent, "chat_turn", side_effect=fake_turn):
            messages = window.begin()
            before = len(messages)
            agent.run_conversation("", messages, {}, self.a, self.stop, lambda *e: self.events.append(e),
                                   prepare=window.prepare, on_overflow=window.overflow)
        for send in self.sent:
            self.assertEqual([m["role"] for m in send[:2]], ["system", "user"])
            self.check_order(send)
        self.check_order(messages)
        return window, self.sent, messages[before:]

    def size(self, messages) -> int:
        with mock.patch.object(context, "count_tokens", side_effect=OSError):
            return context.measure("", messages)[0]

    def test_summarized_before_the_context_is_full(self):
        _w, sent, new = self.work(80)
        self.assertEqual(self.refused, 0)
        self.assertLessEqual(max(map(self.size, sent)), context.limit(self.N_CTX, 0))
        self.assertEqual(len(new), 161)  # im Chat bleibt alles stehen
        kept = [m["tool_call_id"] for m in sent[-1] if m["role"] == "tool"]
        self.assertEqual(self.covered + kept, [f"c{n}" for n in range(1, 81)])  # nichts doppelt, nichts vergessen
        self.assertIn(f"Erledigt bis {self.covered[-1]}.", sent[-1][1]["content"])
        self.assertTrue(sent[-1][1]["content"].startswith("Lies alles.\n\n"))
        times = len(self.kinds("steps"))
        self.assertEqual(self.kinds("compress", "steps", "context_full"), ["compress", "steps"] * times)
        self.assertLess(times, 80 / 6)  # selten: danach liest das Modell neu ein
        marks = [m["_steps_before"] for m in new if m.get("_steps_before")]
        self.assertEqual(marks, [[d for k, d in self.events if k == "steps"][-1]])  # nur der neueste Stand

    def test_next_question_continues_without_reading_again(self):
        _w, sent, new = self.work(60)
        history = self.messages + new + [{"role": "user", "content": "Und jetzt?"}]
        after = context.Window("", "System", history, history, None, self.N_CTX, 0, 0, self.stop, lambda *e: None)
        plain = [{k: v for k, v in m.items() if k[0] != "_"} for m in after.plain()]
        last = [{k: v for k, v in m.items() if k[0] != "_"} for m in sent[-1]]
        self.assertEqual(plain[:len(last)], last)  # derselbe Anfang wie zuletzt: llama.cpp hat ihn noch
        self.assertEqual(plain[len(last):], [{"role": "assistant", "content": "Fertig."}, history[-1]])
        with mock.patch.object(context, "count_tokens", side_effect=OSError), \
                mock.patch.object(context, "summarize", return_value="ALLES"):
            self.assertTrue(after.compress_now())
        self.assertEqual(after.start, 2 + len(last) - 2)
        self.assertEqual(after.plain()[1:], history[-1:])

    def test_marks_point_into_the_whole_history(self):
        _w, _sent, new = self.work(40)
        history = self.messages + new + [{"role": "user", "content": "x" * 9000}]
        got = []
        after = context.Window("", "System", history, history, None, self.N_CTX, 0, 0, self.stop,
                               lambda *e: got.append(e))
        with mock.patch.object(context, "count_tokens", side_effect=OSError), \
                mock.patch.object(context, "summarize", return_value="ALLES"):
            after.begin()
        self.assertEqual(got[-1], ("compressed", (len(history) - 1, "ALLES", len(history) - 1)))

    def test_refused_requests(self):
        """Der Server zählt mehr als Monhip: dann wird eben nach der Absage zusammengefasst."""
        _w, sent, _new = self.work(60, hidden=1200)
        self.assertEqual(len(sent), 61)
        self.assertGreater(self.refused, 0)
        self.assertEqual(self.covered, [f"c{n}" for n in range(1, len(self.covered) + 1)])
        self.assertEqual(len(self.kinds("context_full")), 1)  # der Hinweis kommt nur einmal

    def test_little_to_gain_waits(self):
        """Fast alles belegen Anweisungen und Werkzeuge: nicht nach jedem Schritt neu zusammenfassen."""
        _w, sent, _new = self.work(60, system="S" * 9300)
        self.assertEqual(len(sent), 61)
        self.assertLessEqual(len(self.kinds("steps")), 60 / 4)

    def test_work_plan_stays_word_for_word(self):
        plans = [arbeitsplan.render(arbeitsplan.normalize([{"text": t, "status": s} for t, s in rows])) for rows in (
            [("Dateien lesen", "in_arbeit"), ("Bericht schreiben", "offen")],
            [("Dateien lesen", "erledigt"), ("Bericht schreiben", "in_arbeit")])]
        _w, sent, _new = self.work(90, results={"2.txt": plans[0], "60.txt": plans[1]})
        state = [next((k for k, p in enumerate(plans) if p in send[1]["content"]), None) for send in sent]
        self.assertEqual(sorted(set(state), key=state.index), [None, 0, 1])  # alter Plan, dann nur noch der neue
        both = [send for send in sent if any(p in m["content"] for m in send[2:] for p in plans[1:])]
        self.assertTrue(all(plans[0] not in send[1]["content"] for send in both[5:]))

    def test_older_questions_go_first(self):
        history = [{"role": role, "content": "Äpfel " * 100} for role in ("user", "assistant") * 3] + self.messages
        _w, sent, _new = self.work(60, history=history)
        self.assertEqual(self.kinds("compressed", "steps")[:2], ["compressed", "steps"])
        self.assertEqual(self.kinds("compressed").count("compressed"), 1)
        self.assertIn("Obst", sent[-1][0]["content"])
        self.assertNotIn("Äpfel", json.dumps(sent[-1], ensure_ascii=False))

    def test_stop_while_summarizing(self):
        _w, sent, new = self.work(60, summarize=lambda *_a: self.stop.set())
        self.assertLess(len(sent), 60)
        self.assertEqual(self.kinds("compress", "steps"), ["compress"])
        self.assertFalse(any("_steps_before" in m for m in new))

    def test_failed_summary_drops_the_steps_and_goes_on(self):
        _w, sent, _new = self.work(60, summarize=mock.Mock(side_effect=RuntimeError("kaputt")))
        self.assertEqual(len(sent), 61)
        self.assertIn(context.FALLBACK, sent[-1][1]["content"])
        self.assertIn("info", self.kinds("info"))

    def test_one_huge_result_is_shortened(self):
        _w, sent, _new = self.work(3, results={"1.txt": "y" * 40_000})
        self.assertEqual(len(sent), 4)
        self.assertIn("gekürzt", sent[1][-1]["content"])

    def test_switched_off(self):
        with self.assertRaises(ContextFull):  # „ältere Nachrichten zusammenfassen“ ist aus
            self.work(200, auto=False)
        self.assertEqual(self.kinds("compress", "steps"), [])


class Saving(unittest.TestCase):
    """Während einer langen Antwort wird der Chat gespeichert – nur mit fertigen Schritten."""

    def test_only_whole_steps(self):
        from antwort import whole_steps
        first = [{"role": "assistant", "content": "", "tool_calls": [call(1), call(2)]},
                 {"role": "tool", "tool_call_id": "c1", "content": "a"},
                 {"role": "tool", "tool_call_id": "c2", "content": "b"}]
        last = {"role": "assistant", "content": "", "tool_calls": [call(3)]}
        for messages, kept in (([], 0), (first[:1], 0), (first[:2], 0), (first, 3), (first + [last], 3),
                               (first + [{"role": "assistant", "content": "Fertig."}], 4)):
            self.assertEqual(whole_steps(messages), messages[:kept])

    def test_saved_copy_leaves_the_chat_alone(self):
        import antwort
        step = [{"role": "assistant", "content": "", "tool_calls": [call(1)]},
                {"role": "tool", "tool_call_id": "c1", "content": "a"}]
        question = {"role": "user", "content": "Frage"}
        app = SimpleNamespace(history=[question], chat_data={"id": "1", "messages": []}, _chat_save_failed=None,
                              turn={"new": lambda: step, "saved": 0})
        saved = []
        with mock.patch.object(antwort.chats, "save_soon",
                               lambda chat, **kw: saved.append((list(chat["messages"]), kw))):
            antwort.AntwortMixin.save_running(app)
            app.chat_data = None
            antwort.AntwortMixin.save_running(app)  # ohne Chat nichts zu tun
        self.assertEqual(saved, [([question, *step], {"touch": False, "on_error": None})])
        self.assertEqual(app.history, [question])
        self.assertGreater(app.turn["saved"], 0)


class LongRoomAnswer(unittest.TestCase):
    def test_others_see_all_of_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            server = room.RoomServer("Testraum", room.new_key(), "127.0.0.1", 0, Path(tmp) / "raum.json")
            server.discoverable = False
            server.start()
            self.addCleanup(server.stop)
            client = room.RoomClient("127.0.0.1", server.port, server.key, {"name": "Max", "ai": "Max-KI"},
                                     lambda *a: None)
            client.join()
            mid = client.post("ai", "", done=False)
            client.patch(mid, tools=[{"icon": "▤", "label": "Datei lesen", "detail": f"{i}.txt", "ok": True}
                                     for i in range(300)])
            self.assertEqual([t["detail"] for t in server.messages[mid]["tools"]], [f"{i}.txt" for i in range(300)])
            for _ in range(2):  # zu lang: der Rest fällt weg, die Antwort endet trotzdem
                client.patch(mid, "x" * (room.MAX_TEXT - 10))
            client.patch(mid, "y" * 100, done=True)
            self.assertEqual(len(server.messages[mid]["text"]), room.MAX_TEXT)
            self.assertTrue(server.messages[mid]["done"])


@unittest.skipUnless(os.environ.get("DISPLAY") or sys.platform == "win32", "braucht einen Bildschirm")
class ClosedBlocks(unittest.TestCase):
    """Der Inhalt zugeklappter Blöcke steht nicht im Textfeld: Tk würde sonst mit jedem Schritt langsamer."""

    @classmethod
    def tearDownClass(cls):
        gc.collect()  # Tk-Reste hier: In einem anderen Thread wartet jede Schrift eine Sekunde auf Tk

    def setUp(self):
        import tkinter as tk
        from chatview import ChatView
        from themes import THEMES
        self.root = tk.Tk()
        self.addCleanup(self.close)
        self.root.geometry("800x500+5000+40")  # neben dem Bildschirm
        self.t = tk.Text(self.root, wrap="word", borderwidth=0, highlightthickness=0, background=THEMES["dark"]["bg"])
        self.t.pack(fill="both", expand=True)
        self.v = ChatView(self.t)
        self.v.reduce_motion = True
        self.v.apply_theme(THEMES["dark"])
        self.root.update()

    def close(self):
        for job in self.root.tk.splitlist(self.root.tk.call("after", "info")):
            self.root.tk.call("after", "cancel", job)
        self.root.destroy()

    def text(self) -> str:
        return self.t.get("1.0", "end-1c")

    def test_contents_come_and_go(self):
        v = self.v
        v.markdown("Davor.")
        first = v.tool_begin("Datei lesen", "a.txt", "path: a.txt")
        v.tool_end(first, "eins\nzwei", True)
        second = v.think_static("Ein Gedanke", "Titel")
        v.markdown("Danach.")
        closed = self.text()
        for word in ("path: a.txt", "zwei", "Ein Gedanke"):
            self.assertNotIn(word, closed)
        v.toggle(second)
        v.toggle(first)
        lines = self.text().split("\n")
        at = [next(i for i, line in enumerate(lines) if word in line)
              for word in ("Davor.", "a.txt", "path: a.txt", "eins", "zwei", "Titel", "Ein Gedanke", "Danach.")]
        self.assertEqual(at, sorted(at))
        self.assertEqual(at[4], at[3] + 1)
        v.toggle(first)
        v.toggle(second)
        self.assertEqual(self.text(), closed)

    def test_open_while_it_is_written(self):
        def write(open_at):
            self.v.clear()
            steps = [lambda: self.v.think_append(n, "\nEins\n"), lambda: self.v.think_append(n, "zwei "),
                     lambda: self.v.think_append(n, "und drei\n\n"), lambda: self.v.think_end(n)]
            n = self.v.think_begin()
            for i, step in enumerate(steps):
                if i == open_at:
                    self.v.toggle(n)
                step()
            k = self.v.tool_begin("Datei lesen", "a.txt", "path: a.txt")
            if open_at < 4:
                self.v.toggle(k)
            self.v.tool_end(k, "Inhalt", True)
            self.v.md_append("Die Antwort")
            for block in (n, k) if open_at == 4 else ():  # erst, während die Zeile dahinter entsteht
                self.v.toggle(block)
            self.v.md_append(" geht weiter.")
            self.v.md_finish()
            return [(kind, value, index) for kind, value, index in self.t.dump("1.0", "end", text=True, tag=True)
                    if ":" not in value]

        late = write(4)
        self.assertIn("Die Antwort geht weiter.", self.text())
        for i in range(4):
            self.assertEqual(write(i), late, i)

    def test_reading_while_the_answer_goes_on(self):
        v = self.v
        v.markdown("\n\n".join(f"Absatz {i}" for i in range(40)))
        done = v.tool_begin("Datei lesen", "a.txt", "path: a.txt")
        v.tool_end(done, "\n".join(f"Zeile {i}" for i in range(100)), True)
        v.md_append("Die Antwort")
        self.root.update()
        v.toggle(done)
        self.root.update()
        top = self.t.index("@0,0")
        for _ in range(5):
            v.md_append(" geht weiter.\n\nNoch ein Absatz")
            self.root.update()
        self.assertEqual(self.t.index("@0,0"), top)  # was man gerade liest, bleibt stehen
        v.toggle(done)
        self.root.update()
        v.scroll_end()
        v.md_append(" bis zum Ende.")
        self.root.update()
        self.assertIsNotNone(self.t.dlineinfo("end-1c"))  # unten läuft die Antwort wieder mit

    def test_answers_side_by_side(self):
        v = self.v
        slots, blocks = [v.slot_new(), v.slot_new()], []
        for sid in slots:
            with v.slot(sid):
                blocks.append(v.think_begin())
                v.think_append(blocks[-1], f"Gedanke {len(blocks)}")
        for n in blocks:
            v.toggle(n)
        for i in (1, 0):
            with v.slot(slots[i]):
                v.think_append(blocks[i], " weiter")
                v.think_end(blocks[i])
                v.markdown(f"Antwort {i + 1}")
        words = ("Gedanke 1 weiter", "Antwort 1", "Gedanke 2 weiter", "Antwort 2")
        self.assertEqual([line for line in self.text().split("\n") if line in words], list(words))


if __name__ == "__main__":
    unittest.main()
