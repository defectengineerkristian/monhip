"""Rückfrage zum Anklicken (nutzer_fragen) und die Fenster der eigenen Werkzeuge: Freigabe und Verwaltung. Der Teil mit
Fenstern läuft in einem eigenen Prozess ohne echte Daten."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "app"))

import agent  # noqa: E402
import werkzeugtexte  # noqa: E402


class AskTool(unittest.TestCase):
    def setUp(self):
        self.asked = []

    def agent(self, answer="Blau", **kw):
        def ask(question, answers, stop):
            self.asked.append((question, answers))
            return answer
        return agent.Agent(lambda *a: "no", web_access=True, ask_user=ask, **kw)

    def run_tool(self, a, **args):
        return a.execute("nutzer_fragen", json.dumps(args))

    def test_answer_reaches_the_model(self):
        out = self.run_tool(self.agent(), frage=" Welche Farbe? ", antworten=["Blau", "Grün  hell"])
        self.assertEqual(out, "Antwort des Nutzers: Blau")
        self.assertEqual(self.asked, [("Welche Farbe?", ["Blau", "Grün hell"])])

    def test_untidy_answers(self):
        a = self.agent()
        self.run_tool(a, frage="?", antworten=["A", "A", "", {"text": "B"}, {"antwort": "C"}, 4, "5", "6", "7"])
        self.run_tool(a, frage="?", antworten="- ja\n- nein")
        self.run_tool(a, frage="Offen?")
        self.assertEqual([answers for _, answers in self.asked], [["A", "B", "C", "4", "5", "6"], ["ja", "nein"], []])
        self.assertIn("Fehler", self.run_tool(a, frage="  ", antworten=["x"]))
        self.assertEqual(len(self.asked), 3)

    def test_stop_ends_the_question(self):
        self.assertEqual(self.run_tool(self.agent(None), frage="Was?", antworten=["x"]), agent.STOPPED)

    def test_only_where_somebody_can_answer(self):
        names = lambda a: {s["function"]["name"] for s in a.tools}  # noqa: E731
        self.assertIn("nutzer_fragen", names(self.agent()))
        self.assertNotIn("nutzer_fragen", names(self.agent(groups={"ask": False})))
        self.assertNotIn("nutzer_fragen", names(agent.Agent(lambda *a: "no", files=True, commands=True)))
        self.assertNotIn("nutzer_fragen", werkzeugtexte.PARALLEL_TOOLS)

    def test_header_shows_the_answer(self):
        args = json.dumps({"frage": "Welche Farbe soll die Überschrift auf der ersten Seite bekommen?", "antworten": ["Blau"]})
        self.assertEqual(werkzeugtexte.describe_call("nutzer_fragen", args)[0], "?")
        self.assertTrue(werkzeugtexte.describe_call("nutzer_fragen", args)[2].startswith("Welche Farbe soll"))
        detail = werkzeugtexte.describe_call("nutzer_fragen", args, "Antwort des Nutzers: Blau")[2]
        self.assertRegex(detail, r"^Welche Farbe .{5,}… → Blau$")
        self.assertNotIn("→", werkzeugtexte.describe_call("nutzer_fragen", args, agent.STOPPED)[2])


def gui_worker():
    import tkinter as tk
    import dialogs
    import eigenwerkzeuge
    import konfig
    import monhip
    import plattform
    from werkzeuge_fenster import OwnTools, StandardTools

    root = tk.Tk()
    errors, report = [], {}
    root.report_callback_exception = lambda *args: errors.append(repr(args[1]))
    app = monhip.App(root)
    root.geometry("1100x760")
    app.notify_done = lambda *a, **k: None

    def buttons(parent, text):
        found = [w for w in parent.winfo_children() if w.winfo_class() == "TButton" and str(w.cget("text")) == text]
        return found + [b for w in parent.winfo_children() for b in buttons(w, text)]

    def ask(question, answers):
        got = []
        threading.Thread(target=lambda: got.append(app.question.ask(question, answers, app.stop_event)),
                         daemon=True).start()
        return got

    def wait(ok):
        for _ in range(200):
            if ok():
                return
            yield

    def steps():
        q = app.question
        app.busy = True
        app.stop_event.clear()
        app.refresh_send()
        got = ask("Welche Farbe?", ["Blau", "Grün"])
        yield from wait(lambda: q.open and q.bar.winfo_ismapped())
        above = q.bar.winfo_rooty() + q.bar.winfo_height() <= app._inp_frame.winfo_rooty()
        same = q.bar.winfo_rootx() == app._inp_frame.winfo_rootx() and q.bar.winfo_width() == app._inp_frame.winfo_width()
        app.set_mode("room")
        yield
        hidden = not q.bar.winfo_manager()
        app.set_mode("chat")
        yield from wait(lambda: q.bar.winfo_ismapped())
        buttons(q.bar, "Grün")[0].invoke()
        yield from wait(lambda: got)
        report["click"] = [got, above, same, hidden, q.open, bool(q.bar.winfo_manager())]

        got = ask("Und die Schrift?", ["Groß"])
        yield from wait(lambda: q.open)
        stop_shown = app._stop_shown()
        app.input.insert("1.0", "Mittel")
        app._typing()
        report["typed"] = [stop_shown, app._stop_shown()]
        app._send_or_stop()
        yield from wait(lambda: got)
        report["typed"] += [got, app.input.get("1.0", "end-1c"), app.stop_event.is_set(), app.busy]

        got = ask("Noch etwas?", ["Nein"])
        yield from wait(lambda: q.open)
        app._send_or_stop()  # ohne eigenen Text hält der Knopf die Antwort an
        yield from wait(lambda: got and not q.open)
        report["stopped"] = [got, app.stop_event.is_set(), q.open]
        app.stop_event.clear()
        app.busy = False
        app.refresh_send()

        for key, press in (("no", "Ablehnen"), ("yes", "Werkzeug freigeben"), ("free", "Werkzeug freigeben")):
            answers = []

            def click(press=press, key=key):
                win = next((w for w in root.winfo_children() if isinstance(w, tk.Toplevel) and w.winfo_viewable()
                            and buttons(w, press)), None)
                if win is None:  # Fenster noch nicht da
                    root.after(100, click)
                    return
                if key == "free":
                    box = [w for f in win.winfo_children() for g in f.winfo_children() for w in g.winfo_children()
                           if w.winfo_class() == "TCheckbutton"][0]
                    box.invoke()
                buttons(win, press)[0].invoke()
            root.after(200, click)
            answers.append(app.ask_confirm("Eigenes Werkzeug freigeben?", "def werkzeug(): …", True))
            report[f"approve_{key}"] = answers[0]
            yield

        code = "def werkzeug(ort: str) -> str:\n    return ort\n"
        for name in ("eins", "zwei"):
            own = eigenwerkzeuge.draft(name, f"Das Werkzeug {name}.", code)
            eigenwerkzeuge.save(eigenwerkzeuge.signed(own, f"Modell {name}"))
        app.open_settings("tools")
        yield

        def walk(widget):
            return [widget] + [w for child in widget.winfo_children() for w in walk(child)]

        def texts(widget):
            return [str(w.cget("text")) for w in walk(widget) if w.winfo_class() in ("TLabel", "TCheckbutton")]

        def press(text):
            buttons(app.settings_tabs["tools"], text)[0].invoke()
            root.update()

        press("Verwaltung Eigene-Werkzeuge")
        w = app.tool_windows[OwnTools]
        shown = texts(w.win)
        w.rows["eins"]["active"].invoke()
        w.rows["eins"]["free"].invoke()
        first = eigenwerkzeuge.get("eins")
        press("Verwaltung Eigene-Werkzeuge")  # kein zweites Fenster
        w.rows["zwei"]["code"].invoke()
        root.update()
        seen = next(c for c in w.win.winfo_children() if c.winfo_class() == "Toplevel")
        seen_code = next(c for c in walk(seen) if c.winfo_class() == "Text").get("1.0", "end")
        seen.destroy()
        removed = []
        plattform.recycle = lambda path, *a: (removed.append(path.name), path.unlink())
        dialogs.askyesno = lambda *a, **k: True
        w.rows["zwei"]["delete"].invoke()
        report["manage"] = [[t for t in shown if t in ("eins", "zwei")], first.active, first.ask, first.made[1],
                            removed[:], list(w.rows), seen_code.strip() == code.strip(),
                            app.tool_windows[OwnTools] is w]
        report["by"] = [t for t in shown if "Modell" in t]
        w.rows["eins"]["delete"].invoke()
        report["empty"] = [list(w.rows), any("Noch keine" in t for t in texts(w.win))]
        yield

        press("Verwaltung Standard-Werkzeuge")
        s = app.tool_windows[StandardTools]
        box = {str(b.cget("text")): b for b, _needs in s.boxes}
        locked = lambda: [t for t, b in box.items() if b.instate(["disabled"])]  # noqa: E731
        on = locked()
        box["Dateien & Ordner"].invoke()  # damit ist auch gesperrt, was ohne Dateien nichts kann
        box["Rechnen"].invoke()
        saved = konfig.load_config()
        report["standard"] = [on, len(locked()), "Git & GitHub" in locked(), saved["agent_enabled"],
                              saved["tool_groups"]["calc"], app.agent_var.get()]
        next(b for t, b in box.items() if t.startswith("Befehle & Programme")).invoke()
        press("Verwaltung Eigene-Werkzeuge")
        w.win.update()
        report["needs"] = [len(locked()), w.allow.instate(["disabled"]), w.needs.winfo_ismapped()]
        app.close_settings()
        report["closed"] = [bool(x.win.winfo_exists()) for x in (s, w)]
        yield

    run = steps()

    def tick():
        try:
            next(run)
        except StopIteration:
            pass
        except Exception as e:  # noqa: BLE001
            import traceback
            traceback.print_exc()
            errors.append(repr(e))
        else:
            root.after(50, tick)
            return
        print("REPORT " + json.dumps(report | {"errors": errors}), flush=True)
        app.on_close()

    root.after(500, tick)
    root.mainloop()


@unittest.skipUnless(os.environ.get("DISPLAY") or sys.platform == "win32", "GUI benötigt einen Bildschirm")
class Windows(unittest.TestCase):
    def test_question_approval_and_management(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as data:
            (Path(data) / "config.json").write_text(json.dumps({"ui_language": "de", "agent_enabled": True,
                                                                "agent_commands": True}), encoding="utf-8")
            result = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--gui-worker"], text=True,
                                    capture_output=True, timeout=90, encoding="utf-8",
                                    env={**os.environ, "MONHIP_DATA": data, "PYTHONDONTWRITEBYTECODE": "1",
                                         "PYTHONIOENCODING": "utf-8"})
            self.assertTrue((Path(data) / "werkzeuge" / "werkzeuge.json").is_file())  # nichts neben dem Programm
        lines = [ln for ln in result.stdout.splitlines() if ln.startswith("REPORT ")]
        self.assertTrue(lines, result.stdout + result.stderr)
        report = json.loads(lines[-1][7:])
        self.assertEqual(report["errors"], [], result.stderr)
        # Antwort, über der Eingabe, gleich breit, in anderen Bereichen verborgen, danach zu
        self.assertEqual(report["click"], [["Grün"], True, True, True, False, False])
        self.assertEqual(report["typed"], [True, False, ["Mittel"], "", False, True])
        self.assertEqual(report["stopped"], [[None], True, False])
        self.assertEqual([report[f"approve_{k}"] for k in ("no", "yes", "free")], ["no", "yes", "free"])
        self.assertEqual(report["manage"], [["eins", "zwei"], False, False, "Modell eins",
                                            ["zwei.py"], ["eins"], True, True])
        for name, text in zip(("eins", "zwei"), report["by"], strict=True):  # wann und von welcher KI
            self.assertRegex(text, rf"^Entwickelt am \d\d\.\d\d\.\d{{4}} um \d\d:\d\d Uhr von Modell {name}$")
        self.assertEqual(report["empty"], [[], True])
        self.assertEqual(report["standard"], [[], 7, True, False, False, False])
        self.assertEqual(report["needs"], [11, True, 1])
        self.assertEqual(report["closed"], [False, False])


if __name__ == "__main__":
    if sys.argv[1:] == ["--gui-worker"]:
        gui_worker()
    else:
        unittest.main()
