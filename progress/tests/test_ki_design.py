"""Das experimentelle Design muss sich mitten im Chat rückstandsfrei umschalten lassen."""

import os
import re
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

APP = Path(__file__).resolve().parents[2] / "app"
sys.path.insert(0, str(APP))


class Design(unittest.TestCase):
    def test_text_contrast(self):
        from themes import THEMES

        def luminance(color):
            rgb = [int(color[n:n + 2], 16) / 255 for n in (1, 3, 5)]
            return sum(weight * (v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4)
                       for weight, v in zip((.2126, .7152, .0722), rgb))

        p = THEMES["ai"]
        c = p["chat"]
        for colors, bg, roles in [(p, "bg", "fg muted accent"), (p, "accent", "accent_fg"),
                                  (p, "sidebar", "fg muted accent"), (p, "side_sel", "fg muted accent"),
                                  (c, "bubble", "bubble_fg"), (c, "code_bg", "code_fg kw str com num"),
                                  (c, "think_bg", "think_fg muted"), (c, "code_hdr", "muted")]:
            for role in roles.split():
                lower, higher = sorted((luminance(colors[bg]), luminance(colors[role])))
                self.assertGreaterEqual((higher + .05) / (lower + .05), 4.5, (bg, role))

    @unittest.skipUnless(os.environ.get("DISPLAY") or sys.platform == "win32", "braucht einen Bildschirm")
    def test_live_theme_change(self):
        # Eigener Tk-Prozess wie im GUI-Rauchtest. Keine echten Chats oder Modelle öffnen.
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as data:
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
            app.theme_combo.set(themes.THEMES[theme]["label"])
            app.theme_combo.event_generate("<<ComboboxSelected>>")
            root.update()
            self.assertEqual(konfig.load_config()["theme"], theme)
            self.assertEqual(v.modern, theme == "ai")
            self.assertEqual(errors, [])

        try:
            self.assertEqual(app.theme.key, "dark")
            app.input.insert("1.0", "Entwurf")
            app.set_quote("Zitat")
            select("ai")
            self.assertTrue(v.t.tag_ranges("welcome"))
            self.assertEqual(app.field.pack_info()["side"], "top")
            self.assertTrue(app.attach_bar.winfo_manager())
            self.assertTrue(app.send_btn.cget("image"))
            v.user("Frage", actions={})
            v.show_pending()
            self.assertTrue(all(v.t.tag_ranges(f"pulse{i}") for i in range(3)))
            app.motion_var.set(True)
            app._motion_changed()
            self.assertIsNone(v._anim_job)
            select("system")
            self.assertFalse(v.t.tag_ranges("pulse0"))
            self.assertTrue(v._pending)
            select("ai")
            self.assertTrue(konfig.load_config()["reduce_motion"])
            v.md_append("Eine **Ant")
            self.assertFalse(v._pending)
            self.assertFalse(v.t.tag_ranges("pulse0"))
            select("dark")
            v.md_append("wort")
            select("ai")
            v.md_append("**\n\n- Eintrag\n\n```python\nprint(42)\n```")
            spoken, undone = [], []
            v.footer("Original", 3.2, lambda: undone.append(1), spoken.append)
            root.update()
            self.assertIn("Eine Antwort", v.t.get("1.0", "end"))
            self.assertEqual(len(v.cards_ui.buttons), 3)
            self.assertEqual(v.link_matches(re.compile("Antwort"), "1.0", lambda m: None, {"p"}), 1)
            self.assertEqual(v.t.get(*v.t.tag_ranges("link")), "Antwort")
            for button in v.cards_ui.buttons:
                button.invoke()
            self.assertEqual(v.t.clipboard_get(), "Original")
            self.assertEqual((spoken, undone), (["Original"], [1]))
            select("dark")
            before = v.t.get("1.0", "end")
            self.assertFalse(v.cards_ui.buttons)
            self.assertFalse(v.t.tag_ranges("decoration"))
            self.assertEqual(app.field.pack_info()["side"], "left")
            select("ai")
            app.set_mode("room")
            self.assertFalse(app.talk_btn.winfo_manager())
            app.set_mode("chat")
            self.assertTrue(app.talk_btn.winfo_manager())
            select("dark")
            self.assertEqual(before, v.t.get("1.0", "end"))
            self.assertEqual(app.input.get("1.0", "end-1c"), "Entwurf")
            self.assertEqual(app.quote, "Zitat")
            select("ai")
            v.clear()
            self.assertFalse(v.cards_ui.sections)
            self.assertFalse(v.cards_ui.buttons)
            self.assertEqual(v.t.get("1.0", "end-1c"), "")
            select("dark")
            v.md_append("| Name | Nr |\n|---|---|\n")
            select("ai")
            v.md_append("| Monhip | 5 |\n")
            v.md_finish()
            self.assertTrue(v.t.tag_ranges("card_author"))
            self.assertIn("Monhip\t5", v.t.get("1.0", "end"))
        finally:
            app.on_close()


if __name__ == "__main__":
    if sys.argv[1:] == ["--app"]:
        Design().check_app()
        print("Design OK")
    else:
        unittest.main()
