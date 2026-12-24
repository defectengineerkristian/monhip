"""Tests für Denkstufen, „Jetzt antworten“ und das Vorab-Einlesen (denkstufen; backend.end_thinking, chat_turn;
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
import denkstufen


class Server(BaseHTTPRequestHandler):
    """Streamt eine Antwort mit Denkprozess und merkt sich die Anfragen."""

    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.seen.append((self.path, body))
        if self.path == "/apply-template":
            text = self.server.template(**{k: v for k, v in body.items() if k != "messages"})
            self.reply({"prompt": text} if text else {"error": {}}, "application/json", 200 if text else 500)
            return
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

    def do_GET(self):
        self.reply({"chat_template": "{{ messages }}<think>"}, "application/json")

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
        for level, max_tokens, budget in (("normal", 4096, 2730), ("normal", 20000, 8192), ("short", 20000, 1024),
                                          ("short", 600, 400), ("normal", -1, 8192), ("high", 20000, 8192),
                                          ("xhigh", 20000, 13333), ("xhigh", -1, None)):
            self.assertEqual(denkstufen.params(level, max_tokens).get("thinking_budget_tokens"), budget, level)

    def test_unlimited_and_off(self):
        self.assertEqual(denkstufen.params("open", 4096), {"reasoning_control": True})
        self.assertEqual(denkstufen.params("off", 4096), {"chat_template_kwargs": {"enable_thinking": False}})
        self.assertEqual(denkstufen.params("none", 4096), {"reasoning_control": True, "reasoning_effort": "none"})

    def test_short_asks_for_low_effort_unless_the_model_refuses(self):
        params = denkstufen.params("short", 4096)
        self.assertEqual(params["reasoning_effort"], "low")
        self.assertNotIn("reasoning_effort", denkstufen.params("normal", 4096))
        self.assertEqual(self.events(params)[-1], ("content", "Ja."))
        self.srv.seen.clear()
        self.srv.no_effort = True
        self.assertEqual(self.events(params)[-1], ("content", "Ja."))
        self.assertEqual([body.get("reasoning_effort") for _, body in self.srv.seen], ["low", None])
        self.assertEqual(self.srv.seen[1][1]["thinking_budget_tokens"], 1024)

    def test_levels_come_from_the_loaded_model(self):
        self.srv.template = template("low", "high", default="high")
        thinking = backend.LlamaServer(lambda *_: None)._thinking(self.url)
        self.assertEqual((thinking, thinking.own), ((("off", "low", "high"), "high"), True))
        self.srv.template = lambda **_: None
        self.assertEqual(backend.LlamaServer(lambda *_: None)._thinking(self.url), denkstufen.UNKNOWN)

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


def template(*levels, default="", switch=True, strict=True, free=False):
    """Bildet eine Chat-Vorlage nach: levels kennt sie, unbekannte lehnt sie ab (strict), übergeht sie oder reicht sie
    durch (free); switch: enable_thinking wirkt."""
    def render(reasoning_effort=None, chat_template_kwargs=None):
        if switch and (chat_template_kwargs or reasoning_effort == "none"):
            return "aus"
        if reasoning_effort in (None, *levels) or free:
            return f"Stufe {reasoning_effort or default}"
        return None if strict else f"Stufe {default}"
    return render


class Levels(unittest.TestCase):
    LIMITS = ("short", "normal", "open")

    def test_levels_of_known_models(self):
        ticks = iter(range(99))
        for name, render, text, levels, default in (
                ("Qwen4", template("low", "high", "xhigh", default="high"), "", "off low high xhigh", "high"),
                ("Qwen3.8", template("low", "medium", "xhigh", default="xhigh"), "", "off low medium xhigh", "xhigh"),
                ("Qwen3.6", template(strict=False), "<think>", "off short normal open", "normal"),
                ("DeepSeek-R1", template(strict=False, switch=False), "<think>", "short normal open", "normal"),
                ("Qwen3-Coder", template(strict=False, switch=False), "optional reasoning", "", "normal"),
                ("gpt-oss", template(default="medium", switch=False, free=True), "", "low medium high", "medium"),
                ("DeepSeek-V4", template("high", "max", strict=False), "", "off normal high max", "normal"),
                ("Hy3", template("low", "high", default="</think>"), "", "off low high", "off"),
                ("mit Uhrzeit", lambda **_: f"Tick {next(ticks)}", "", "off short normal open", "normal"),
                ("alte llama.cpp", lambda **_: None, "", "off short normal open", "normal")):
            with self.subTest(name):
                self.assertEqual(denkstufen.detect(render, text), (tuple(levels.split()), default))

    def test_only_off_by_effort(self):
        def render(reasoning_effort=None, **_):
            return "aus" if reasoning_effort == "none" else "an"
        self.assertEqual(denkstufen.detect(render, "").levels, ("none", *self.LIMITS))

    def test_choice_is_kept_per_set_of_levels(self):
        qwen4, plain = denkstufen.Thinking(("off", "low", "high"), "high"), denkstufen.UNKNOWN
        cfg = {"think_limit": "normal", "think_levels": {}}
        self.assertEqual([denkstufen.chosen(cfg, t) for t in (qwen4, plain)], ["high", "normal"])
        denkstufen.remember(cfg, qwen4, "low")
        self.assertEqual([denkstufen.chosen(cfg, t) for t in (qwen4, plain)], ["low", "normal"])
        for old, expected in (("off", ["off", "off"]), ("short", ["low", "short"]), ("none", ["high", "open"])):
            cfg = {"think_limit": old}  # Einstellung bis v0.1.0
            self.assertEqual([denkstufen.chosen(cfg, t) for t in (qwen4, plain)], expected, old)
        for broken in ("x", {"off low high": "max"}, {"off low high": []}):
            self.assertEqual(denkstufen.chosen({"think_levels": broken}, qwen4), "high")
        self.assertEqual(denkstufen.chosen(cfg, denkstufen.Thinking()), "normal")

    def test_every_level_has_a_name(self):
        for level in ("off", *denkstufen.EFFORTS, *denkstufen.LIMITS):
            self.assertTrue(denkstufen.label(level))
            self.assertNotEqual(denkstufen.hint(level, True), denkstufen.hint(level, False))

    def test_station_passes_the_levels_on(self):
        thinking = denkstufen.Thinking(("off", "normal", "high", "max"), "normal")
        self.assertEqual(denkstufen.from_info(denkstufen.to_info(thinking)), thinking)
        self.assertEqual(denkstufen.from_info({"id": "x"}), denkstufen.UNKNOWN)  # ältere Rechenstation
        self.assertEqual(denkstufen.from_info({"stufen": ["low", 5, ["x"], "low", "quatsch"], "stufe": []}),
                         (("low",), "low"))
        self.assertEqual(denkstufen.from_info(denkstufen.to_info(denkstufen.Thinking())), denkstufen.Thinking())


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
