"""Tests für „Denken“ begrenzen, „Jetzt antworten“ und das Vorab-Einlesen (backend.think_params, end_thinking, chat_turn;
context.Window.ahead): python -m unittest discover -s progress/tests -p test_denken.py"""

import json
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "app"))

import antwort
import backend
import context


class Server(BaseHTTPRequestHandler):
    """Streamt eine Antwort mit Denkprozess und merkt sich die Anfragen."""

    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.seen.append((self.path, body))
        if self.path.endswith("/control"):
            self.reply({"success": body["id"] == "chatcmpl-1"}, "application/json")
            return
        if self.server.no_effort and "reasoning_effort" in body:
            self.reply({"error": {"message": 'reasoning_effort "low" is not supported by the chat template'}},
                       "application/json", 400)
            return
        deltas = [{"role": "assistant"}, {"reasoning_content": "Hm."}, {"content": "Ja."}]
        chunks = [{"id": "chatcmpl-1", "choices": [{"delta": d}]} for d in deltas]
        self.reply("".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n", "text/event-stream")

    def reply(self, data, kind, code=200):
        raw = (data if isinstance(data, str) else json.dumps(data)).encode()
        self.send_response(404 if self.server.old and self.path.endswith("/control") else code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class Thinking(unittest.TestCase):
    def setUp(self):
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), Server)
        self.srv.seen, self.srv.old, self.srv.no_effort = [], False, False
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (self.srv.shutdown(), self.srv.server_close()))
        self.url = f"http://127.0.0.1:{self.srv.server_port}"

    def events(self, params):
        seen = []
        backend.chat_turn(self.url, [{"role": "user", "content": "Hi"}], params, None, threading.Event(),
                          lambda *e: seen.append(e))
        return seen

    def test_answer_keeps_a_third(self):
        self.assertEqual(backend.think_params("normal", 4096)["thinking_budget_tokens"], 2730)
        self.assertEqual(backend.think_params("normal", 20000)["thinking_budget_tokens"], 8192)
        self.assertEqual(backend.think_params("short", 20000)["thinking_budget_tokens"], 1024)
        self.assertEqual(backend.think_params("short", 600)["thinking_budget_tokens"], 400)
        self.assertEqual(backend.think_params("normal", -1)["thinking_budget_tokens"], 8192)

    def test_unlimited_and_off(self):
        self.assertEqual(backend.think_params("none", 4096), {"reasoning_control": True})
        self.assertEqual(backend.think_params("off", 4096), {"chat_template_kwargs": {"enable_thinking": False}})

    def test_short_asks_for_low_effort_unless_the_model_refuses(self):
        params = backend.think_params("short", 4096)
        self.assertEqual(params["reasoning_effort"], "low")
        self.assertNotIn("reasoning_effort", backend.think_params("normal", 4096))
        self.assertEqual(self.events(params)[-1], ("content", "Ja."))
        self.srv.seen.clear()
        self.srv.no_effort = True
        self.assertEqual(self.events(params)[-1], ("content", "Ja."))
        self.assertEqual([body.get("reasoning_effort") for _, body in self.srv.seen], ["low", None])
        self.assertEqual(self.srv.seen[1][1]["thinking_budget_tokens"], 1024)

    def test_only_the_answer_remains(self):
        for text in ("Antwort", "<think>hm</think>\n\nAntwort", "Thinking Process:\n1. hm</think>Antwort",
                     "Antwort<think>und noch"):
            self.assertEqual(backend.without_thoughts(text), "Antwort")

    def test_request_id_comes_before_the_thinking(self):
        self.assertEqual(self.events({"reasoning_control": True}),
                         [("request", "chatcmpl-1"), ("reasoning", "Hm."), ("content", "Ja.")])
        self.assertEqual([k for k, _ in self.events({})], ["reasoning", "content"])

    def test_end_thinking(self):
        self.assertTrue(backend.end_thinking(self.url, "chatcmpl-1"))
        self.assertEqual(self.srv.seen, [("/v1/chat/completions/control",
                                          {"id": "chatcmpl-1", "action": "reasoning_end"})])
        self.assertFalse(backend.end_thinking(self.url, "chatcmpl-2"))  # antwortet schon
        self.srv.old = True
        self.assertFalse(backend.end_thinking(self.url, "chatcmpl-1"))  # ältere llama.cpp-Fassung


class Titles(unittest.TestCase):
    def test_the_next_answer_goes_first(self):
        """Eine neue Frage bricht die Überschrift ab; danach wird sie doch noch geschrieben."""
        app = SimpleNamespace(server=SimpleNamespace(is_running=lambda: True, base_url="http://x"), busy=False,
                              view=SimpleNamespace(gen=1), room=SimpleNamespace(ai_busy=False), chat_data={},
                              _set_think_title=None)
        done, calls = threading.Event(), []
        app.ui = lambda _fn, *args: (calls.append(args[-1]), done.set())

        def title(_url, text, stop):
            calls.append(text)
            if len(calls) == 1:
                stop.set()  # wie _launch_turn
                return "Hal"
            return "Titel"

        with mock.patch.object(antwort, "thinking_title", title):
            antwort.AntwortMixin._make_think_titles(app, [(1, {"_thinking": "lange überlegt"})])
            self.assertTrue(done.wait(5))
        self.assertEqual(calls, ["lange überlegt", "lange überlegt", "Titel"])


class Ahead(unittest.TestCase):
    def window(self, history, budget=None):
        return context.Window("http://x", "System", history, history, None, 8192, 1000, 0, threading.Event(),
                              lambda *a: None, budget=budget)

    def test_same_start_as_the_real_request(self):
        call = lambda n: [{"role": "assistant", "content": "", "tool_calls": [
            {"id": n, "function": {"name": "read_file", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": n, "content": "Zeile\n" * 900}]
        old = [{"role": "user", "content": "Frage"}, *call("1"), *call("2"), {"role": "assistant", "content": "So."}]
        new = old + [{"role": "user", "content": "Und nun?"}]
        with mock.patch.object(context, "count_tokens", return_value=2000):
            ahead = self.window(old, 3000).ahead()
            real = self.window(new, 3000)
            sent = real.prepare(real.begin())
        self.assertEqual(ahead, sent[:-1])
        self.assertLess(len(ahead[3]["content"]), 3000)  # das ältere Werkzeug-Ergebnis ist auch hier gekürzt
        self.assertEqual(ahead[5]["content"], "Zeile\n" * 900)

    def test_not_when_the_history_gets_summarized_first(self):
        with mock.patch.object(context, "count_tokens", return_value=8000):
            self.assertIsNone(self.window([{"role": "user", "content": "x"}]).ahead())


if __name__ == "__main__":
    unittest.main()
