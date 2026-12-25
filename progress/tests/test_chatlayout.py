"""Alle Designs müssen lesbar sein und sich mitten im Chat umschalten lassen, ohne den Verlauf zu ändern."""

import os
import re
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

APP = Path(__file__).resolve().parents[2] / "app"
sys.path.insert(0, str(APP))


def luminance(color):
    rgb = [int(color[n:n + 2], 16) / 255 for n in (1, 3, 5)]
    return sum(weight * (v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4)
               for weight, v in zip((.2126, .7152, .0722), rgb))


def contrast(a, b):
    lower, higher = sorted((luminance(a), luminance(b)))
    return (higher + .05) / (lower + .05)


class Design(unittest.TestCase):
    def test_text_contrast(self):
        from themes import THEMES

        self.assertEqual([p["label"] for p in THEMES.values()], ["Night", "Day", "Mint"])
        night = THEMES["dark"]
        for key, p in THEMES.items():
            c, look = p["chat"], p["look"]
            for part, same in ((p, night), (c, night["chat"]), (look, night["look"])):
                self.assertEqual(set(part), set(same), key)  # jedes Design hat alle Farben
            for colors, bg, roles in [(p, p["surface"], "fg muted"), (c, p["surface"], "fg muted accent link"),
                                      (p, p["bg"], "fg muted accent"), (p, p["sidebar"], "fg muted"),
                                      (p, p["accent"], "accent_fg"), (c, c["code_bg"], "code_fg kw str num"),
                                      (c, c["think_bg"], "think_fg muted"), (c, c["code_hdr"], "muted"),
                                      (c, p["bg"], "link error ok warn"), (p, p["select_bg"], "select_fg"),
                                      (look, p["surface"], "label"), (look, look["tint"][0], "label"),
                                      (look, look["tint_hover"][0], "label"), (look, look["hover"][0], "label")]:
                for role in roles.split():
                    self.assertGreaterEqual(contrast(colors[role], bg), 4.5, (key, bg, role))
            self.assertGreaterEqual(contrast(*look["tip"]), 4.5, key)
            for color in look["send"]:  # Pfeil im Senden-Knopf: für Grafiken genügt 3
                self.assertGreaterEqual(contrast(look["glyph"], color), 3, (key, color))

    def test_old_designs(self):
        from themes import OLD_KEYS, THEMES, label_to_key
        self.assertTrue(set(OLD_KEYS.values()) <= set(THEMES))
        self.assertFalse(set(OLD_KEYS) & set(THEMES))
        self.assertEqual([label_to_key(p["label"]) for p in THEMES.values()], list(THEMES))

    def test_start_follows_the_system_until_chosen(self):
        import konfig
        import themes
        self.assertEqual(konfig.DEFAULTS["theme"], "")
        for dark, key in ((True, "dark"), (False, "day"), (None, "dark")):
            with mock.patch("plattform.system_dark", return_value=dark):
                self.assertEqual(themes.start_key(""), key)
                for chosen in themes.THEMES:
                    self.assertEqual(themes.start_key(chosen), chosen)

    @unittest.skipUnless(os.environ.get("DISPLAY") or sys.platform == "win32", "braucht einen Bildschirm")
    def test_live_theme_change(self):
        # Eigener Tk-Prozess wie im GUI-Rauchtest. Keine echten Chats oder Modelle öffnen.
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as data:
            # „Windows-Standard“ gibt es nicht mehr: wer es eingestellt hatte, bekommt „Day“
            (Path(data) / "config.json").write_text('{"theme": "system"}', encoding="utf-8")
            result = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--app"],
                                    env={**os.environ, "MONHIP_DATA": data, "PYTHONDONTWRITEBYTECODE": "1"},
                                    capture_output=True, text=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("Design OK", result.stdout)

    def check_app(self):
        import tkinter as tk
        import monhip
        import konfig
        import themes

        root = tk.Tk()
        errors = []
        root.report_callback_exception = lambda _, exc, tb: errors.append(str(exc))
        app = monhip.App(root)
        v = app.view
        app.open_settings("look")

        def select(theme):
            pal = themes.THEMES[theme]
            app.theme_combo.set(pal["label"])
            app.theme_combo.event_generate("<<ComboboxSelected>>")
            root.update()
            self.assertEqual(errors, [])
            self.assertEqual(konfig.load_config()["theme"], theme)
            for tag in ("p", "td"):
                self.assertEqual(str(v.t.tag_cget(tag, "background")), pal["surface"])
            self.assertEqual(str(v.t.cget("background")), pal["bg"])
            self.assertTrue(app.send_btn.cget("image"))
            self.assertEqual(str(app.think_bar.cget("background")), pal["surface"])
            style, name = app.theme.style, app.send_btn.cget("style")
            self.assertNotIn("border", str(style.layout(name)))  # nur der Kreis, auch unter der Maus und mit Fokus
            for state in ([], ["active"], ["focus"], ["pressed", "active"]):
                self.assertEqual(style.lookup(name, "background", state), pal["surface"])
            self.assertEqual(int(str(v.t.cget("highlightthickness"))), 0)  # kein Rahmen, wenn man in den Chat klickt
            app.ctx_text.set("Kontext ≈ 10.239 / 262.144  ·  4 %")
            root.update()
            row = [w for w in app._meter.winfo_children() if w.winfo_ismapped()]
            self.assertTrue(row)
            for w in row:  # Kontextanzeige unter der Eingabe in voller Höhe
                self.assertGreaterEqual(w.winfo_height(), w.winfo_reqheight(), str(w))

        try:
            app.save_config()  # ohne eigene Wahl merkt sich Monhip kein Design
            self.assertEqual(konfig.load_config()["theme"], "system")
            self.assertEqual(app.theme.key, "day")
            self.assertEqual(app.theme_combo.get(), "Day")
            app.input.insert("1.0", "Entwurf")
            app.set_quote("Zitat")
            select("dark")
            self.assertTrue(v.t.tag_ranges("placeholder"))
            self.assertTrue(app.attach_bar.winfo_manager())
            v.user("Frage", actions={})
            v.show_pending()
            self.assertTrue(all(v.t.tag_ranges(f"pulse{i}") for i in range(3)))
            app.motion_var.set(True)
            app._motion_changed()
            self.assertIsNone(v._anim_job)
            select("day")
            self.assertTrue(v._pending)
            self.assertEqual(str(v.t.tag_cget("pulse0", "foreground")), themes.THEMES["day"]["look"]["dots"])
            self.assertTrue(konfig.load_config()["reduce_motion"])
            v.md_append("Eine **Ant")
            self.assertFalse(v._pending)
            self.assertFalse(v.t.tag_ranges("pulse0"))
            select("dark")
            v.md_append("wort")
            select("day")
            v.md_append("**\n\n- Eintrag\n\n```python\nprint(42)\n```")
            spoken, undone = [], []
            v.footer("Original", 3.2, lambda: undone.append(1), spoken.append)
            root.update()
            self.assertIn("\nEine Antwort\n", v.t.get("1.0", "end"))
            self.assertNotIn("Monhip", v.t.get("1.0", "end"))  # kein Titel über der Antwort
            self.assertEqual(len(v.cards_ui.buttons), 3)
            self.assertEqual(v.link_matches(re.compile("Antwort"), "1.0", lambda m: None, {"p"}), 1)
            self.assertEqual(v.t.get(*v.t.tag_ranges("link")), "Antwort")
            copied = []
            with mock.patch.object(v, "_copy", copied.append):  # die echte Zwischenablage nutzt evtl. ein anderer Test
                for button in v.cards_ui.buttons:
                    button.invoke()
            self.assertEqual((copied, spoken, undone), (["Original"], ["Original"], [1]))
            before = v.t.get("1.0", "end")
            for theme in ("mint", "day", "dark"):
                select(theme)
                app.set_mode("room")
                self.assertFalse(app.talk_btn.winfo_manager())
                app.set_mode("chat")
                self.assertTrue(app.talk_btn.winfo_manager())
            self.assertEqual(before, v.t.get("1.0", "end"))
            self.assertEqual(len(v.cards_ui.buttons), 3)
            self.assertEqual(app.input.get("1.0", "end-1c"), "Entwurf")
            self.assertEqual(app.quote, "Zitat")
            v.clear()
            self.assertFalse(v.cards_ui.buttons)
            self.assertEqual(v.t.get("1.0", "end-1c"), "")
            # Tabelle mitten im Stream: Kopf der Karte davor, Spalten ab dem Einzug der Karte
            v.think_static("Gedanke")
            v.md_append("| Name | Nr |\n|---|---|\n")
            select("day")
            v.md_append("| Monhip | 5 |\n")
            v.md_finish()
            edges = [name.split("#")[0] for _, name, _ in v.t.dump("1.0", "end", image=True)]
            for kind in ("start", "end"):  # eine Karte mit einem oberen und einem unteren Rand
                self.assertEqual(edges.count(str(v.cards_ui.edges[kind])), 1, kind)
            self.assertIn("Monhip\t5", v.t.get("1.0", "end"))
            tag = next(t for t in v.t.tag_names() if t.startswith("tbl:"))
            stop = int(str(root.tk.splitlist(v.t.tag_cget(tag, "tabs"))[0]))
            self.assertGreater(stop, v.inset + v.f_base.measure("Monhip"))
            # der Abstand vor der Antwort liegt außerhalb der Karte
            self.assertTrue(v.t.tag_ranges("gap_out"))
            self.assertEqual(str(v.t.tag_cget("gap_out", "background")), "")
            self.check_think_slider(app, root)
            self.check_loaded(app, root)
            self.assertEqual(errors, [])
        finally:
            app.on_close()

    def check_loaded(self, app, root):
        """Oben steht das geladene Modell; der Kontext nur unter der Eingabe."""
        import threading
        from i18n import tr
        app.server.model, app.server.vision, app.server.n_ctx = Path("Modell-Q8_0.gguf"), True, 262144
        app._loaded(app.server.model, threading.Event(), None)
        root.update()
        self.assertEqual(app.status_var.get(), tr('Geladen: {0}', "Modell-Q8_0") + tr('  ·  versteht Bilder'))
        self.assertIn("262.144", app.ctx_text.get())
        # llama.cpp zu alt für das Modell: gleich nach einer neueren Version suchen
        for unknown, answer, running, asked, searched in (("neu", True, {}, 1, 1), ("neu", False, {}, 1, 0),
                                                          ("neu", True, {str(app.srv_btn): None}, 1, 0),
                                                          ("", True, {}, 0, 0)):
            app.server.unknown = unknown
            with mock.patch("dialogs.askyesno", return_value=answer) as ask, \
                    mock.patch("dialogs.showerror") as failed, mock.patch.object(app, "open_settings"), \
                    mock.patch.object(app, "_downloads", running), mock.patch.object(app, "download_server") as search:
                app._loaded(Path("Modell.gguf"), threading.Event(), "Fehlertext")
            self.assertEqual((ask.call_count, search.call_count, failed.call_count), (asked, searched, 1 - asked))

    def check_think_slider(self, app, root):
        """„Denken“ neben „Senden“: die Stufen des geladenen Modells."""
        import denkstufen
        import konfig
        bar = app.think_bar
        self.assertFalse(bar.winfo_manager())  # kein Modell geladen

        def load(*levels, default="normal"):
            app.server.model, app.server.thinking = Path("m.gguf"), denkstufen.Thinking(levels, default)
            app._draw_meter()
            root.update()

        def press(x):
            bar.event_generate("<Button-1>", x=round(x), y=5)

        load("off", "low", "high", "xhigh", default="high")
        self.assertTrue(bar.winfo_ismapped())
        self.assertEqual((bar.value, app.sampling()["reasoning_effort"]), ("high", "high"))
        first, step, _width = bar._measure(bar._show)
        press(first + step)
        self.assertEqual((bar.value, app.sampling()["reasoning_effort"]), ("low", "low"))
        self.assertEqual(konfig.load_config()["think_levels"], {"off low high xhigh": "low"})
        bar.event_generate("<B1-Motion>", x=round(first + 9 * step), y=5)  # über das Ende hinaus gezogen
        self.assertEqual(bar.value, "xhigh")
        press(2)  # auf der Beschriftung
        self.assertEqual(bar.value, "xhigh")
        for _ in range(9):
            bar._choose(bar._index() - 1)
        self.assertEqual((bar.value, app.sampling()["chat_template_kwargs"]), ("off", {"enable_thinking": False}))
        app.set_mode("room")
        self.assertTrue(bar.winfo_manager())  # gilt auch für die eigene KI im Teamwork
        app.set_mode("chat")
        load("off", "short", "normal", "open")  # ohne eigene Stufen: eigene Wahl
        self.assertEqual((bar.value, "reasoning_effort" in app.sampling()), ("normal", False))
        load("off", "low", "high", "xhigh", default="high")
        self.assertEqual(bar.value, "off")
        widths = [round(bar._measure(show)[2]) for show in ((True, True), (False, True), (False, False))]
        self.assertEqual(widths, sorted(set(widths), reverse=True))
        for width in widths:  # wird es eng, fallen erst die Beschriftung und dann der Name weg
            self.assertTrue(bar.fit(width))
            self.assertEqual(int(bar.cget("width")), width)
        self.assertFalse(bar.fit(widths[-1] - 1))
        saved = konfig.load_config()["think_levels"]
        load()  # denkt nicht
        self.assertFalse(bar.winfo_manager())
        app.set_think_level("low")  # noch am Regler gezogen, als das Modell schon entladen war
        self.assertEqual(konfig.load_config()["think_levels"], saved)
        app.server.model = None
        app._draw_meter()


if __name__ == "__main__":
    if sys.argv[1:] == ["--app"]:
        Design().check_app()
        print("Design OK")
    else:
        unittest.main()
