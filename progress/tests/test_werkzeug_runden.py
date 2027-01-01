"""Werkzeuge sparsamer: mehrere Aufrufe je Antwort (parallel_tool_calls), lesende gleichzeitig ausgeführt, lange
Befehlsausgaben mit Anfang und Ende, Git-Werkzeuge nur bei einem Repository."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "app"))

import agent  # noqa: E402
import backend  # noqa: E402
import gitwork  # noqa: E402
import werkzeugtexte  # noqa: E402


def call(nr: int, name: str, **args) -> dict:
    return {"id": f"c{nr}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


class HeadAndTail(unittest.TestCase):
    def test_short_output_stays(self):
        self.assertEqual(agent._head_tail("kurz\nund gut"), "kurz\nund gut")

    def test_long_output_keeps_start_and_end(self):
        text = "\n".join(f"Zeile {i}" for i in range(20_000)) + "\nFEHLER: Test xyz fehlgeschlagen"
        out = agent._head_tail(text)
        self.assertLessEqual(len(out), agent.MAX_OUTPUT)
        self.assertTrue(out.startswith("Zeile 0\n"))
        self.assertTrue(out.endswith("FEHLER: Test xyz fehlgeschlagen"))
        self.assertRegex(out, r"…\(\d+ Zeilen ausgelassen\)…")
        for line in out.splitlines():  # an Zeilengrenzen geschnitten
            self.assertRegex(line, r"^(Zeile \d+|…\(\d+ Zeilen ausgelassen\)…|FEHLER: .*)$")


class GitOnlyWithRepository(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def names(self, a) -> set:
        return {t["function"]["name"] for t in a.tools}

    def test_without_repository_only_clone(self):
        a = agent.Agent(lambda *x: "yes", files=True, workspace=str(self.root), git=True)
        self.assertFalse(gitwork.has_repo([self.root]))
        self.assertIn("git_clone", self.names(a))
        self.assertNotIn("git_status", self.names(a))
        self.assertNotIn("git_status →", a.system_prompt())

    def test_repository_below_or_above(self):
        (self.root / "Projekte" / "app" / ".git").mkdir(parents=True)
        self.assertTrue(gitwork.has_repo([self.root]))
        self.assertTrue(gitwork.has_repo([self.root / "Projekte" / "app" / "src"]))  # Arbeitsordner im Repository
        a = agent.Agent(lambda *x: "yes", files=True, workspace=str(self.root), git=True)
        self.assertTrue({"git_status", "git_commit", "git_clone"} <= self.names(a))
        self.assertIn("git_status →", a.system_prompt())

    def test_too_deep_or_skipped_folders_dont_count(self):
        (self.root / "a" / "b" / "c" / "d" / ".git").mkdir(parents=True)
        (self.root / "node_modules" / "x" / ".git").mkdir(parents=True)
        self.assertFalse(gitwork.has_repo([self.root]))

    def test_too_many_folders_means_yes(self):
        with mock.patch.object(gitwork, "REPO_SCAN_MAX", 3):
            for i in range(5):
                (self.root / f"ordner{i}").mkdir()
            self.assertTrue(gitwork.has_repo([self.root]))


class ReadingToolsTogether(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.a = agent.Agent(lambda *x: "yes", files=True, workspace=self.tmp.name, confirm_actions=False)
        self.log = []

    def tearDown(self):
        self.tmp.cleanup()

    def run_calls(self, calls) -> list:
        turns = [calls, []]
        events = []

        def fake_turn(*_args):
            return ("fertig" if not turns[0] else ""), turns.pop(0), ""

        def slow(tag):
            def tool(**kw):
                self.log.append(("start", tag, kw.get("path")))
                time.sleep(0.3)
                self.log.append(("ende", tag, kw.get("path")))
                return f"{tag} {kw.get('path')}"
            return tool

        self.a.tool_read_file = slow("lesen")
        self.a.tool_write_file = slow("schreiben")
        messages = [{"role": "user", "content": "los"}]
        with mock.patch.object(agent, "chat_turn", side_effect=fake_turn):
            agent.run_conversation("http://x", messages, {}, self.a, threading.Event(),
                                   lambda kind, data: events.append(kind))
        self.messages = messages
        return events

    def test_reads_run_at_the_same_time_results_in_order(self):
        t = time.monotonic()
        events = self.run_calls([call(1, "read_file", path="a"), call(2, "read_file", path="b"),
                                 call(3, "read_file", path="c")])
        self.assertLess(time.monotonic() - t, 0.75)  # nacheinander wären es 0,9 s
        self.assertEqual([m["content"] for m in self.messages if m["role"] == "tool"],
                         ["lesen a", "lesen b", "lesen c"])
        self.assertEqual([m["tool_call_id"] for m in self.messages if m["role"] == "tool"], ["c1", "c2", "c3"])
        self.assertEqual([e for e in events if e.startswith("tool_")], ["tool_call", "tool_result"] * 3)

    def test_order_around_a_writing_tool_stays(self):
        self.run_calls([call(1, "read_file", path="a"), call(2, "write_file", path="a", content="x"),
                        call(3, "read_file", path="a")])
        self.assertEqual(self.log, [("start", "lesen", "a"), ("ende", "lesen", "a"), ("start", "schreiben", "a"),
                                    ("ende", "schreiben", "a"), ("start", "lesen", "a"), ("ende", "lesen", "a")])

    def test_strict_mode_asks_one_after_another(self):
        self.a.ask_every = True
        self.assertFalse(self.a.parallel_ok("read_file"))
        self.a.allow_all = True
        self.assertTrue(self.a.parallel_ok("read_file"))
        self.assertFalse(self.a.parallel_ok("write_file"))

    def test_prompt_mentions_calls_together(self):
        self.assertIn("zusammen in einem Schritt", self.a.system_prompt())


class Recorder(BaseHTTPRequestHandler):
    bodies = []

    def do_POST(self):
        Recorder.bodies.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        chunks = [{"choices": [{"delta": {"tool_calls": [
                      {"index": i, "function": {"name": "read_file", "arguments": json.dumps({"path": p})}}]}}]}
                  for i, p in enumerate(("a", "b"))]
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for c in chunks:
            self.wfile.write(f"data: {json.dumps(c)}\n\n".encode())
        self.wfile.write(b"data: [DONE]\n\n")

    def log_message(self, *_args):
        pass


class SeveralCallsPerAnswer(unittest.TestCase):
    def test_request_allows_several_calls_and_each_gets_an_id(self):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), Recorder)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            base = f"http://127.0.0.1:{srv.server_address[1]}"
            _text, calls, _ = backend.chat_turn(base, [{"role": "user", "content": "Hi"}], {}, werkzeugtexte.FILE_TOOLS,
                                                threading.Event(), lambda *e: None)
            self.assertIs(Recorder.bodies[-1]["parallel_tool_calls"], True)
            self.assertEqual([json.loads(c["function"]["arguments"])["path"] for c in calls], ["a", "b"])
            self.assertTrue(all(c["id"] for c in calls))
            self.assertNotEqual(calls[0]["id"], calls[1]["id"])
            backend.chat_turn(base, [{"role": "user", "content": "Hi"}], {}, None, threading.Event(), lambda *e: None)
            self.assertNotIn("parallel_tool_calls", Recorder.bodies[-1])  # ohne Werkzeuge nicht
        finally:
            srv.shutdown()
            srv.server_close()


class CutOff(unittest.TestCase):
    """Die Antwort war zu lang („Max. Antwort-Tokens“) und bricht mitten im Aufruf ab."""

    def test_arguments_become_valid_json(self):
        full = json.dumps({"path": "a.html", "content": "<p>\\ „x“ \n</p>", "edits": [{"old": "ä"}, {"new": ["b", 1]}]})
        for i in range(len(full)):
            self.assertIsInstance(json.loads(backend.whole_args(full[:i])), dict, full[:i])
        self.assertEqual(backend.whole_args(full), full)
        self.assertEqual(json.loads(backend.whole_args('{"path": "a.html", "content": "<p>Hal'))["content"], "<p>Hal")
        for raw in ("", "[1]", "x", '{"a": tru'):
            self.assertEqual(backend.whole_args(raw), "{}")

    def test_not_executed_but_still_sendable(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = agent.Agent(lambda *x: "yes", files=True, workspace=tmp, confirm_actions=False)
            broken = '{"path": "a.html", "content": "<p>Hal'
            self.assertIn("mehrere Aufrufe", a.execute("write_file", broken))
            self.assertEqual(list(Path(tmp).iterdir()), [])
        call = {"id": "c1", "type": "function", "function": {"name": "write_file", "arguments": broken}}
        sent = backend._api_messages([{"role": "assistant", "content": "", "tool_calls": [call]}])
        self.assertEqual(json.loads(sent[0]["tool_calls"][0]["function"]["arguments"])["content"], "<p>Hal")
        self.assertEqual(call["function"]["arguments"], broken)

    def cut_server(self, text: str, reason: str = "length") -> str:
        """Ein Modell, das nach text aufhört."""
        class Cut(Recorder):
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(200)
                self.end_headers()
                for c in ({"choices": [{"delta": {"content": text}}]},
                          {"choices": [{"delta": {}, "finish_reason": reason}], "timings": {"predicted_n": 50}}):
                    self.wfile.write(f"data: {json.dumps(c)}\n\n".encode())

        srv = ThreadingHTTPServer(("127.0.0.1", 0), Cut)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (srv.shutdown(), srv.server_close()))
        return f"http://127.0.0.1:{srv.server_port}"

    def test_a_cut_answer_says_so(self):
        url = self.cut_server("Es war")
        for most, word in ((50, "(50)"), (900, "Kontext"), (-1, "Kontext")):
            seen = []
            backend.chat_turn(url, [], {"max_tokens": most}, None, threading.Event(), lambda *e: seen.append(e))
            self.assertEqual([k for k, _ in seen], ["content", "info"])
            self.assertIn(word, seen[-1][1])

    def test_a_cut_summary_ends_with_a_whole_line(self):
        for text, reason, want in (("- a: 42\n- b: 1", "length", "- a: 42"), ("- a: 42\n- b: 16", "stop", None),
                                   ("Nur eine Zeile", "length", None)):
            with self.subTest(text=text):
                self.assertEqual(backend.ask(self.cut_server(text, reason), "", "", 50, 0), want or text)


if __name__ == "__main__":
    unittest.main()
