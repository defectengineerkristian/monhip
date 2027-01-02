"""Alle Designs müssen lesbar sein und sich mitten im Chat umschalten lassen, ohne den Verlauf zu ändern."""

import os
import re
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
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


def colors(widget, points):
    """So sind diese Punkte des Widgets gezeichnet (nur Windows), auch wenn ein anderes Fenster darüber liegt. None:
    Windows gibt hier kein Bild her, alles bleibt schwarz."""
    import ctypes
    from ctypes import c_int, c_uint, c_void_p
    user32, gdi32 = ctypes.WinDLL("user32"), ctypes.WinDLL("gdi32")
    for fn, result, *args in (
            (user32.GetDC, c_void_p, c_void_p), (user32.ReleaseDC, c_int, c_void_p, c_void_p),
            (user32.PrintWindow, c_int, c_void_p, c_void_p, c_uint), (gdi32.CreateCompatibleDC, c_void_p, c_void_p),
            (gdi32.CreateCompatibleBitmap, c_void_p, c_void_p, c_int, c_int),
            (gdi32.SelectObject, c_void_p, c_void_p, c_void_p), (gdi32.GetPixel, c_uint, c_void_p, c_int, c_int),
            (gdi32.DeleteObject, c_int, c_void_p), (gdi32.DeleteDC, c_int, c_void_p)):
        fn.restype, fn.argtypes = result, args
    window, dc = widget.winfo_toplevel(), user32.GetDC(None)
    memory, bitmap = gdi32.CreateCompatibleDC(dc), gdi32.CreateCompatibleBitmap(
        dc, window.winfo_width(), window.winfo_height())
    old = gdi32.SelectObject(memory, bitmap)
    user32.PrintWindow(window.winfo_id(), memory, 3)  # nur der Inhalt, samt allem, was nicht GDI zeichnet
    left, top = widget.winfo_rootx() - window.winfo_rootx(), widget.winfo_rooty() - window.winfo_rooty()
    found = [gdi32.GetPixel(memory, left + x, top + y) for x, y in points]
    gdi32.SelectObject(memory, old)
    gdi32.DeleteObject(bitmap)
    gdi32.DeleteDC(memory)
    user32.ReleaseDC(None, dc)
    return ["#%02x%02x%02x" % (c & 255, c >> 8 & 255, c >> 16 & 255) for c in found] if any(found) else None


class Design(unittest.TestCase):
    def test_text_contrast(self):
        from themes import THEMES

        self.assertEqual([p["label"] for p in THEMES.values()], ["Night", "Day", "Mint"])
        night = THEMES["dark"]
        for key, p in THEMES.items():
            c, look = p["chat"], p["look"]
            for part, same in ((p, night), (c, night["chat"]), (look, night["look"])):
                self.assertEqual(set(part), set(same), key)  # jedes Design hat alle Farben
            for colors, bg, roles in [(p, p["surface"], "fg muted"), (p, p["bg"], "fg muted accent"),
                                      (c, p["bg"], "fg muted accent link error ok warn"), (p, p["sidebar"], "fg muted"),
                                      (p, p["accent"], "accent_fg"), (c, c["code_bg"], "code_fg kw str num"),
                                      (c, c["think_bg"], "think_fg muted"), (c, c["code_hdr"], "muted"),
                                      (p, p["select_bg"], "select_fg"), (look, p["surface"], "label"),
                                      (look, look["hover"][0], "label")]:
                for role in roles.split():
                    self.assertGreaterEqual(contrast(colors[role], bg), 4.5, (key, bg, role))
            self.assertGreaterEqual(contrast(*look["tip"]), 4.5, key)
            for role in ("code_bg", "code_hdr", "think_bg", "rule"):  # Flächen heben sich vom Chat ab
                self.assertGreaterEqual(contrast(c[role], p["bg"]), 1.06, (key, role))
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
            for tag in ("p", "td"):  # eine Sprechblase hat nur der Nutzer
                self.assertEqual(str(v.t.tag_cget(tag, "background")), "")
            self.assertEqual(str(v.t.cget("background")), pal["bg"])
            self.assertTrue(app.send_btn.cget("image"))
            self.assertEqual((app.think_bar.col["paper"], app.think_bar.col["fill"]), (pal["surface"], pal["look"]["send"][0]))
            style, name = app.theme.style, app.send_btn.cget("style")
            self.assertNotIn("border", str(style.layout(name)))  # nur der Kreis, auch unter der Maus und mit Fokus
            for state in ([], ["active"], ["focus"], ["pressed", "active"]):
                self.assertEqual(style.lookup(name, "background", state), pal["surface"])
            self.assertEqual(int(str(v.t.cget("highlightthickness"))), 0)  # kein Rahmen, wenn man in den Chat klickt
            fields = [name for name in app.theme._images if name.startswith(("MS.Composer.field", "MS.Input.field"))]
            self.assertEqual(len(fields), 2)  # auch die Eingabefelder sehen angeklickt aus wie sonst
            self.assertEqual(app.new_chat_btn.cget("style"), "Sidebar.TButton")
            app.ctx_text.set("Kontext ≈ 10.239 / 262.144  ·  4 %")
            app.ctx_btn.pack(side="right")
            root.update()
            self.assertGreaterEqual(app.ctx_btn.winfo_height(), app.ctx_btn.winfo_reqheight())  # in voller Höhe
            app._draw_meter()
            self.assertFalse(app.ctx_btn.winfo_manager())  # kein Modell geladen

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
            self.assertEqual(len(v.single.buttons), 3)
            self.assertEqual(v.link_matches(re.compile("Antwort"), "1.0", lambda m: None, {"p"}), 1)
            self.assertEqual(v.t.get(*v.t.tag_ranges("link")), "Antwort")
            copied = []
            with mock.patch.object(v, "_copy", copied.append):  # die echte Zwischenablage nutzt evtl. ein anderer Test
                for button in v.single.buttons:
                    button.invoke()
            self.assertEqual((copied, spoken, undone), (["Original"], ["Original"], [1]))
            before = v.t.get("1.0", "end")
            for theme in ("mint", "day", "dark"):
                select(theme)
                for mode in ("room", "chat"):
                    app.set_mode(mode)
            self.assertEqual(before, v.t.get("1.0", "end"))
            self.assertEqual(len(v.single.buttons), 3)
            self.assertEqual(app.input.get("1.0", "end-1c"), "Entwurf")
            self.assertEqual(app.quote, "Zitat")
            v.clear()
            self.assertFalse(v.single.buttons)
            self.assertEqual(v.t.get("1.0", "end-1c"), "")
            v.think_static("Gedanke")
            v.md_append("| Name | Nr |\n|---|---|\n")
            select("day")
            v.md_append("| Monhip | 5 |\n")
            v.md_finish()
            self.assertIn("Monhip\t5", v.t.get("1.0", "end"))
            tag = next(t for t in v.t.tag_names() if t.startswith("tbl:"))
            stop = int(str(root.tk.splitlist(v.t.tag_cget(tag, "tabs"))[0]))
            self.assertGreater(stop, v.f_base.measure("Monhip"))
            self.check_chat_list(app, root)
            self.check_browser_width(app, root)
            self.check_margins(app, root)
            self.check_input(app, root)
            self.check_dictation(app, root)
            self.check_speech_setup(app)
            self.check_think_slider(app, root)
            self.check_loaded(app, root)
            self.check_context_box(app, root)
            self.check_scroll_pane(app, root)
            self.assertEqual(errors, [])
        finally:
            app.on_close()

    def check_chat_list(self, app, root):
        """Runde Ecken haben der gewählte Chat und der unter der Maus – sonst keiner, auch nicht nachdem sie weg ist."""
        import chats
        ids, tree, pal = [], app.chat_tree, app.theme.pal
        for title in ("Eins", "Zwei", "Drei"):
            chat = chats.new_chat()
            chat["title"] = title
            chat["messages"].append({"role": "user", "content": "Hallo"})
            chats.save(chat)
            ids.append(chat["id"])
        app.refresh_chat_list()
        app.open_chat(ids[0])
        root.update()
        gap = max(1, round(app.ui_scale))

        def point_at(chat):
            x, y, _w, h = tree.bbox(chat)
            tree.event_generate("<Motion>", x=x + 30, y=y + h // 2)
            root.update()

        def check(hovered=None):
            self.assertEqual([i for i in ids if "hover" in tree.item(i, "tags")], [hovered] if hovered else [])
            self.assertEqual([i for i in ids if tree.get_children(i)], [hovered] if hovered else [])
            self.assertFalse(any(tree.item(i, "open") for i in ids))  # Der Untereintrag ist nie zu sehen
            for chat in ids if sys.platform == "win32" else ():
                x, y, w, h = tree.bbox(chat)
                fill = pal["side_sel"] if chat == ids[0] else pal["side_hover"] if chat == hovered else pal["sidebar"]
                corners = [(x, y + gap), (x + w - 1, y + gap), (x, y + h - 1 - gap), (x + w - 1, y + h - 1 - gap)]
                sides = [(x + w // 3, y + gap), (x + w // 3, y + h - 1 - gap), (x, y + h // 2), (x + w - 1, y + h // 2)]
                self.assertIn(colors(tree, corners + sides), ([pal["sidebar"]] * 4 + [fill] * 4, None), chat)

        check()
        for chat in ids[1:]:
            point_at(chat)
            check(chat)
        point_at(ids[0])  # schon gewählt
        check()
        point_at(ids[2])
        tree.event_generate("<Leave>")
        root.update()
        check()
        self.assertEqual(app.chat_data["id"], ids[0])
        app.new_chat()

    def check_browser_width(self, app, root):
        """Die Kante am Browser verschiebt nur die Grenze zum Chat, und die Breite steht in den Einstellungen."""
        import browser
        import browserpanel
        import konfig
        panel, side = app.browser, app.mode_switch.master.master
        root.geometry(f"{round(1200 * app.ui_scale)}x{round(700 * app.ui_scale)}")  # oder so breit wie der Bildschirm
        with mock.patch.object(browser, "available", return_value=False):  # ohne Firefox
            panel.show()
            for _ in range(20):
                root.update()
                time.sleep(0.01)
            sizes = [w.winfo_width() for w in (root, side, app.main_frame, panel.outer)]
            x = panel.sash.winfo_rootx() + 2
            for event, at in (("<Button-1>", x), ("<B1-Motion>", x + 20), ("<ButtonRelease-1>", x + 20)):
                panel.sash.event_generate(event, rootx=at, rooty=300)
                root.update()
            self.assertEqual([w.winfo_width() for w in (root, side, app.main_frame, panel.outer)],
                             [sizes[0], sizes[1], sizes[2] + 20, sizes[3] - 20])
            self.assertEqual(konfig.load_config()["browser_width"], round((sizes[3] - 20) / app.ui_scale))
            panel.set_width(5000)
            root.update()
            self.assertEqual(app.main_frame.winfo_width(), round(browserpanel.CHAT_WIDTH * app.ui_scale))
            self.check_narrow_header(app, root)
            panel.hide()

    def check_narrow_header(self, app, root):
        """Im schmalsten Chat bleiben Modellauswahl und Knöpfe beisammen; Titel und Status enden mit „…“."""
        from i18n import tr
        title, status, s, font = app.chat_title, app._status_labels[0], app.ui_scale, app.layout.fonts[0]
        before, buttons = app.title_var.get(), [app.load_btn, app.unload_btn, app.sources_btn, app.browser_btn]
        name, loaded = "Entwickle mir ein Spiel mit Ebenen", tr('Geladen: {0}', "Ein-langer-Name-35B-A3B-Q4_K_XL")

        def shown():
            root.update()
            end = title.winfo_rootx() + font.measure(title.cget("text"))
            self.assertLessEqual(end, status.winfo_rootx())
            self.assertLessEqual(status.winfo_rootx() + status.winfo_width(), app.browser.sash.winfo_rootx())
            gaps = [b.winfo_rootx() - a.winfo_rootx() - a.winfo_width() for a, b in zip(buttons, buttons[1:])]
            self.assertLessEqual(max(gaps), round(12 * s))
            self.assertGreater(app.model_combo.winfo_width(), round(50 * s))
            return title.cget("text"), status.cget("text")

        app.title_var.set(name)
        app._set_status(loaded, ok=True)
        cut = shown()
        for text, full in zip(cut, (name, loaded)):
            self.assertTrue(len(text) > 8 and text.endswith("…") and full.startswith(text[:-1]), text)
        status.event_generate("<Enter>")  # ungekürzt steht er im Hinweis
        end, tip = time.monotonic() + 5, None
        while not tip and time.monotonic() < end:
            root.update()
            tip = next((w for w in status.winfo_children() if w.winfo_class() == "Toplevel"), None)
        self.assertEqual(tip.winfo_children()[0].cget("text"), loaded)
        status.event_generate("<Leave>")
        app.browser.set_width(app.browser.width - round(60 * s))
        self.assertGreater(len("".join(shown())), len("".join(cut)))  # mehr Platz, mehr Text
        hint = "Eine Meldung bekommt auch den Platz des Titels"
        app.status_var.set(hint)
        self.assertEqual(shown()[1], hint)
        app.title_var.set("Kurz")
        app._set_status(tr('Kein Modell geladen'))
        self.assertEqual(shown(), ("Kurz", tr('Kein Modell geladen')))
        app.title_var.set(before)
        bar = app.expert_bar  # Experten-Modus: „Stoppen“ bleibt zu sehen, eher endet der Text davor
        app.expert_status.set("Ein langer Stand der Auswertung " * 3)
        app._expert_link("Stop", lambda: None)
        bar.pack(side="left")
        root.update()
        link = app.expert_links.winfo_children()[0]
        self.assertTrue(link.winfo_viewable())
        self.assertLessEqual(link.winfo_rootx() + link.winfo_width(), bar.winfo_rootx() + bar.winfo_width())
        link.destroy()
        bar.pack_forget()

    def check_margins(self, app, root):
        """Um das Nachrichtenfeld herum bleibt Platz, und es ist so breit wie der Chat – nach jeder Größenänderung."""
        import time
        scale = app.ui_scale
        gap, area, field, chat = round(24 * scale), app.main_content, app._inp_frame, app.view.t

        def sides():
            left = field.winfo_rootx() - area.winfo_rootx()
            return left, area.winfo_width() - left - field.winfo_width()

        def settled():
            return (abs(field.winfo_rootx() - chat.winfo_rootx() - gap) <= 1 and min(sides()) >= gap
                    and app.layout.compact == (area.winfo_width() < round(760 * scale)))

        seen = set()
        for width in (1000, 860, 980):
            before = area.winfo_width()
            root.geometry(f"{round(width * scale)}x{round(660 * scale)}")
            end = time.monotonic() + 5
            while time.monotonic() < end and not (area.winfo_width() != before and settled()):
                root.update()
                time.sleep(0.01)
            self.assertGreaterEqual(min(sides()), gap, width)
            self.assertLessEqual(max(sides()) - min(sides()), gap, width)  # rechts kommt nur der Scrollbalken dazu
            self.assertLessEqual(abs(field.winfo_rootx() - chat.winfo_rootx() - gap), 1, width)  # bündig mit dem Text
            self.assertEqual(app.layout.compact, area.winfo_width() < round(760 * scale), width)  # Kopfzeile
            below = min(w.winfo_rooty() for w in (field, app.attach_bar) if w.winfo_ismapped())
            for lower, upper in ((area.winfo_rooty() + area.winfo_height(), field.winfo_rooty() + field.winfo_height()),
                                 (below, app.chat_frame.winfo_rooty() + app.chat_frame.winfo_height())):
                self.assertGreaterEqual(lower - upper, round(8 * scale), width)
            seen.add(field.winfo_width())
        self.assertGreater(len(seen), 1)  # das Feld ist mitgewachsen

    def check_input(self, app, root):
        """Die Eingabe ist eine Zeile hoch und wächst mit dem Text; ist er zu lang, kommt ein Scrollbalken."""
        field = app.input

        def look(text):
            field.delete("1.0", "end")
            field.insert("1.0", text)
            root.update()
            return int(field.cget("height")), bool(field.bar.winfo_ismapped())

        before = field.get("1.0", "end-1c")
        for text, shown in (("", (1, False)), ("kurz", (1, False)), ("a\nb\nc", (3, False)), ("a\n", (2, False)),
                            ("\n".join("abcde"), (5, False))):
            self.assertEqual(look(text), shown, text)
        self.assertGreater(look("viele Wörter in einem Absatz " * 12)[0], 1)  # Umbrüche zählen mit
        most, bar = look("Zeile\n" * 60)
        self.assertTrue(bar)
        self.assertTrue(5 <= most <= field.most, most)
        self.assertGreaterEqual(field.bar.winfo_rootx(), field.winfo_rootx() + field.winfo_width())
        self.assertLessEqual(field.bar.winfo_rootx() + field.bar.winfo_width(),
                             app._inp_frame.winfo_rootx() + app._inp_frame.winfo_width())
        self.assertEqual(look("wieder kurz"), (1, False))
        self.assertEqual(look(before), (1, False))

    def check_error_log(self, app, root):
        """Ein unerwarteter Fehler steht kurz in der Statuszeile, der Knopf in den Einstellungen öffnet das Protokoll."""
        import protokoll
        from i18n import tr
        with mock.patch.object(app, "_flash_status") as flash, mock.patch.object(protokoll, "record") as record:
            app.background(lambda: {}["fehlt"])
            app.background(lambda: open("gibt-es-nicht"))
            end = time.monotonic() + 10
            while not record.called and time.monotonic() < end:
                time.sleep(0.01)
            app.on_error()
        self.assertEqual([type(call.args[0]) for call in record.call_args_list], [KeyError])
        self.assertIn(tr('Erweitert'), flash.call_args.args[0])
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(protokoll, "FILE", Path(tmp) / "fehler.log"), \
                mock.patch("plattform.open_path") as opened, mock.patch("dialogs.showinfo") as info:
            app.error_log_btn.invoke()
            self.assertEqual((opened.called, info.called), (False, True))
            protokoll.FILE.write_text("x", encoding="utf-8")
            app.error_log_btn.invoke()
            opened.assert_called_once_with(protokoll.FILE)
        with mock.patch.object(root, "focus_force") as focus:
            app.to_front()
        focus.assert_called_once_with()

    def check_browser_in_modes(self, app):
        """Der Browser bleibt in dem Bereich, in dem er offen war. Ein Link öffnet ihn auch im Teamwork."""
        with mock.patch.object(app.browser, "_start"), mock.patch("browser.available", lambda: True):
            seen = []
            app.browser.show()
            app.set_mode("room")
            seen.append(app.browser.visible)
            app.room_view.open_link("https://example.org/")
            seen.append(app.browser.visible)
            app.set_mode("images")
            seen.append(app.browser.visible)
            app.browser.hide()
            app.set_mode("room")
            seen.append(app.browser.visible)
            app.browser.hide()
            app.set_mode("chat")
            seen.append(app.browser.visible)
            app.browser.hide()
            app.set_mode("images")
            app.browser.show()  # das Modell arbeitet im Hintergrund weiter
            app.set_mode("chat")
            seen.append(app.browser.visible)
            app.browser.hide()
        self.assertEqual(seen, [False, True, False, True, True, True])

    def check_dictation(self, app, root):
        """Das Mikrofon steht rund und gleich groß links neben „Senden“ und zeigt, was es gerade tut; Gesprochenes
        erscheint nach und nach im Eingabefeld."""
        from types import SimpleNamespace
        from i18n import tr
        mic, send = app.mic_btn, app.send_btn
        self.assertEqual(mic.winfo_rootx() + mic.winfo_width(), send.winfo_rootx())
        self.assertEqual((mic.winfo_width(), mic.winfo_height(), mic.winfo_rooty()),
                         (send.winfo_width(), send.winfo_height(), send.winfo_rooty()))
        self.assertEqual((mic.cget("style"), str(mic.cget("compound"))), (send.cget("style"), "image"))
        idle = str(mic.cget("image"))
        for active, writing, label, hint in ((True, False, "1:05", tr('Diktat beenden')),
                                             (False, True, None, tr('Die letzten Wörter fehlen noch …'))):
            with mock.patch.object(app, "recorder", SimpleNamespace(active=active, seconds=lambda: 65.4)), \
                    mock.patch.object(app, "_transcribing", writing):
                app.show_mic()
                root.update()
                self.assertEqual(app.mic_hint(), hint)
                self.assertNotEqual(str(mic.cget("image")), idle)
                if label:
                    self.assertEqual((mic.cget("text"), str(mic.cget("compound"))), (label, "right"))
        before, box = app.input.get("1.0", "end-1c"), app.input
        text = lambda: box.get("1.0", "end-1c")  # noqa: E731
        soft = lambda: "|".join(box.get(a, b) for a, b in zip(  # noqa: E731
            box.tag_ranges("spoken")[::2], box.tag_ranges("spoken")[1::2]))  # was sich noch ändern kann
        self.assertEqual(str(box.tag_cget("spoken", "foreground")), app.theme.pal["muted"])

        def start(typed="", cursor="end"):
            app._dictated(True, None)
            box.delete("1.0", "end")
            box.insert("1.0", typed)
            box.mark_set("insert", cursor)

        # Vorläufiges wird ersetzt, Fertiges bleibt, und die Schreibmarke läuft mit
        start("Hallo")
        for done, words, whole, open_ in (
                ("", "das", "Hallo das", " das"), ("", "dass ich", "Hallo dass ich", " dass ich"),
                ("Dass ich gehe.", "Und", "Hallo Dass ich gehe. Und", " Und"), ("", "", "Hallo Dass ich gehe.", ""),
                ("", "Neu", "Hallo Dass ich gehe. Neu", " Neu"),
                ("Neu ist es.", "", "Hallo Dass ich gehe. Neu ist es.", "")):
            self.assertTrue(app._show_spoken(done, words))
            self.assertEqual((text(), soft(), box.compare("insert", "==", "end-1c")), (whole, open_, True))
        # mitten in einem Text, ohne doppelte Leerzeichen; was der Nutzer danach tippt, bleibt dahinter
        start("Vorn  hinten", "1.5")
        app._show_spoken("", "mitten")
        box.insert("insert", "!")
        app._show_spoken("Mitten drin.", "Und")
        self.assertEqual(text(), "Vorn Mitten drin. Und! hinten")
        # Angefasst heißt: geändert, hineingeklickt oder markiert. Dann bleibt der Text, und weiter geht es an der Marke
        for touch in (lambda: box.delete("insert-1c"), lambda: box.mark_set("insert", "1.9"),
                      lambda: box.mark_set("insert", "1.3"), lambda: box.tag_add("sel", "1.2", "1.7"),
                      lambda: box.insert("1.8", "xx"), lambda: box.delete("1.0", "end")):
            start("Alt")
            app._show_spoken("", "eins zwei drei")
            touch()
            kept = text()
            self.assertFalse(app._show_spoken("Eins zwei drei vier.", "fünf"))
            self.assertEqual((text(), soft(), app._spoken), (kept, "", ""))
            box.tag_remove("sel", "1.0", "end")
            box.mark_set("insert", "end")
            self.assertTrue(app._show_spoken("", "vier"))
            self.assertEqual(text(), f"{kept} vier".strip())
        for elsewhere in (lambda: box.mark_set("insert", "1.1"), lambda: box.tag_add("sel", "1.0", "1.3")):
            start("Alt")  # daneben stört nicht
            app._show_spoken("", "eins")
            elsewhere()
            self.assertTrue(app._show_spoken("", "eins zwei"))
            self.assertEqual(text(), "Alt eins zwei")
            box.tag_remove("sel", "1.0", "end")
        start()
        app._show_spoken("viele Wörter " * 400, "und mehr")
        root.update()
        self.assertTrue(box.dlineinfo("insert"))  # auch bei langem Text ist zu sehen, wo es weitergeht
        self.assertEqual(box.yview()[1], 1)
        box.yview_moveto(0)  # wer oben nachliest, bleibt dort
        app._show_spoken("", "und noch viel mehr")
        root.update()
        self.assertEqual(box.yview()[0], 0)
        app._dictated(True, None)
        self.assertEqual((soft(), app._spoken), ("", ""))  # am Ende ist alles ganz normaler Text
        box.delete("1.0", "end")
        box.insert("1.0", before)
        self.assertEqual((str(mic.cget("image")), app.mic_hint()), (idle, tr("Diktieren")))
        self.assertFalse(app._transcribing)

    def dictate(self, app, speech):
        """Vom Klick aufs Mikrofon bis zum Text, mit einem nachgestellten Modell im echten Hintergrund-Thread."""
        from types import SimpleNamespace
        from i18n import tr
        root, box = app.root, app.input
        recorder = app.recorder = SimpleNamespace(active=False, seconds=lambda: 3, cancel=mock.Mock())
        recorder.start = lambda: setattr(recorder, "active", True)
        recorder.stop = lambda: setattr(recorder, "active", False)
        said, seen = ["Hallo", "Hallo Welt"], []
        here = lambda *given: (given, threading.current_thread() is threading.main_thread())  # noqa: E731
        app.background(lambda: app.ui_wait(here, 1, 2), lambda *result: seen.append(result))
        self.wait(app, lambda: seen)
        self.assertEqual(seen.pop(), (((1, 2), True), None))

        def dictate(rec, language, show):
            seen.append((rec, language, threading.current_thread() is threading.main_thread()))
            for words in said:
                seen.append(show("", words))
            self.wait(app, lambda: not rec.active, own_thread=True)
            if said:
                show(said[-1] + ".", "")
            return bool(said)

        def finish():
            self.wait(app, lambda: not app._transcribing and not recorder.active)

        with mock.patch.object(speech, "dictate", dictate), mock.patch.object(speech, "ready", return_value=True), \
                mock.patch.object(app, "send") as send, mock.patch("dialogs.showinfo") as info, \
                mock.patch("dialogs.showerror") as error:
            box.delete("1.0", "end")
            app.toggle_dictation()
            self.wait(app, lambda: box.get("1.0", "end-1c") == "Hallo Welt")
            self.assertEqual(seen, [(recorder, app._speech_language(), False), True, True])
            self.assertEqual(app.mic_hint(), tr('Diktat beenden'))
            app.toggle_dictation()
            self.assertEqual((app._transcribing, app.mic_hint()), (True, tr('Die letzten Wörter fehlen noch …')))
            app.toggle_dictation()  # zu früh: wird übergangen
            finish()
            self.assertEqual(box.get("1.0", "end-1c"), "Hallo Welt.")
            recorder.cancel.assert_called()
            for shown in (send, info, error):
                shown.assert_not_called()
            # nichts verstanden
            said.clear()
            app.toggle_dictation()
            app.toggle_dictation()
            finish()
            info.assert_called_once()
            # das Modell startet nicht: Die Aufnahme hört auf, und es steht da, warum
            recorder.cancel = mock.Mock(side_effect=recorder.stop)
            with mock.patch.object(speech, "dictate", side_effect=RuntimeError("zu alt")), \
                    mock.patch("protokoll.mistake"):
                app.toggle_dictation()
                finish()
            self.assertEqual(error.call_args.args[1], "zu alt")
        # „Senden“ mitten im Diktat: erst die letzten Wörter, dann geht die Nachricht ab
        said[:] = ["Schick das"]
        with mock.patch.object(speech, "dictate", dictate), mock.patch.object(speech, "ready", return_value=True), \
                mock.patch.object(app, "_prepare_turn", return_value=None) as prepared:
            box.delete("1.0", "end")
            app.toggle_dictation()
            self.wait(app, lambda: box.get("1.0", "end-1c") == "Schick das")
            app.send()
            app.send()
            prepared.assert_not_called()
            self.assertTrue(app._transcribing)
            finish()
            prepared.assert_called_once()
            self.assertEqual(box.get("1.0", "end-1c"), "Schick das.")
            # während einer Antwort wird nichts abgeschickt, also läuft das Diktat weiter
            app.toggle_dictation()
            with mock.patch.object(app, "busy", True):
                app.send()
            self.assertTrue(recorder.active)
            app.toggle_dictation()
            finish()
            prepared.assert_called_once()
            # wer danach gleich den Chat wechselt, schickt es nicht versehentlich dort ab
            app.toggle_dictation()
            app.send()
            before, app.chat_data = app.chat_data, {"id": "ein anderer"}
            finish()
            prepared.assert_called_once()
            self.assertIn("Schick das.", box.get("1.0", "end-1c"))
            app.chat_data = before
            # unter „Medien“ ist das Mikrofon nicht zu sehen, also läuft es dort auch nicht weiter
            app.toggle_dictation()
            self.assertTrue(recorder.active)
            app.set_mode("images")
            finish()
            app.set_mode("chat")
            prepared.assert_called_once()
        root.update()

    def wait(self, app, ready, own_thread=False):
        """Ereignisse abarbeiten (im Tk-Thread), bis ready() stimmt."""
        deadline = time.monotonic() + 10
        while not ready():
            self.assertLess(time.monotonic(), deadline)
            if not own_thread:
                app.root.update()
            time.sleep(0.01)

    def check_speech_setup(self, app):
        """Diktat von der Aufnahme bis zum Text, das Einrichten und der Knopf für die Reste von Whisper."""
        from tkinter import ttk
        from types import SimpleNamespace
        import konfig
        import llamacpp
        import spracherkennung as speech
        from i18n import tr
        from speicher import size_text
        before = app.input.get("1.0", "end-1c")
        with mock.patch.dict(vars(app)):
            self.dictate(app, speech)
        app.input.delete("1.0", "end")
        app.input.insert("1.0", before)
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(vars(app)), \
                mock.patch.object(app, "background", lambda work, done: done(work(), None)):
            # noch kein Modell: erst fragen, dann gleich herunterladen
            with mock.patch.object(speech, "ready", return_value=False), mock.patch("dialogs.askyesno") as ask, \
                    mock.patch.object(app, "open_settings") as opened, mock.patch.object(app, "download_speech") as load:
                for answer in (False, True):
                    ask.return_value = answer
                    app.toggle_dictation()
                    self.assertEqual((opened.called, load.called), (answer, answer))
            load.assert_called_once_with(confirm=False)
            plan = {"tag": "b1", "kind": "CPU", "target": Path(tmp), "program": [("a", "", 5)], "ffmpeg": ("b", "", 5),
                    "weights": [("c", "", 5)]}
            with mock.patch.object(app, "_download_flow") as flow, mock.patch.object(app, "save_config"), \
                    mock.patch.object(app, "_refresh_servers") as refresh:
                app.download_speech()
                lines, _install, finished = flow.call_args.args[4:7]
                self.assertEqual([line.split(":")[0] for line in lines(plan)],
                                 ["llama.cpp b1 (CPU)", "ffmpeg", speech.NAME])
                finished({**plan, "program": []}, None)
                refresh.assert_not_called()
                finished(plan, None)
                refresh.assert_called_once_with(str(Path(tmp) / llamacpp.SERVER_EXE))
            # fürs Chatten steht das Modell nicht zur Wahl
            files = [speech.MODEL_DIR / speech.MODEL, konfig.MODEL_DIR / "chat.gguf"]
            for file in files:
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_bytes(b"GGUF")
            app.refresh_models()
            self.assertEqual(app.models, files[1:])
            for file in files:
                file.unlink()
            app.refresh_models()
            page = ttk.Frame(app.settings_win)
            with mock.patch.object(speech, "old_size", return_value=2 ** 31), \
                    mock.patch.object(speech, "remove_old_files") as remove, mock.patch("dialogs.askyesno") as ask:
                app._speech_tab(page)
                self.assertEqual(app.whisper_btn.cget("text"),
                                 tr('Alte Whisper-Dateien löschen ({0})', size_text(2 ** 31)))
                for answer in (False, True):
                    ask.return_value = answer
                    app.whisper_btn.invoke()
                    self.assertEqual((remove.called, app.whisper_btn.winfo_manager()),
                                     (answer, "" if answer else "grid"))
            page.destroy()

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

    def check_scroll_pane(self, app, root):
        """Teamwork-Leiste, „Eigene Werkzeuge“: Scrollbalken und Mausrad nur, wenn nicht alles zu sehen ist."""
        import tkinter as tk
        from tkinter import ttk
        from widgets import ScrollPane
        win = tk.Toplevel(root)
        win.geometry("300x200+5000+40")
        pane = ScrollPane(win)
        for count, scrolls in ((3, False), (40, True), (3, False)):
            for row in pane.inner.winfo_children():
                row.destroy()
            rows = [ttk.Label(pane.inner, text=f"Zeile {i}") for i in range(count)]
            for row in rows:
                row.pack()
            pane.catch_wheel()
            self.wait(app, lambda: bool(pane.bar.winfo_ismapped()) == scrolls)
            rows[1].event_generate("<Button-5>" if sys.platform == "linux" else "<MouseWheel>",
                                   **({} if sys.platform == "linux" else {"delta": -120}))
            root.update()
            self.assertEqual(pane.canvas.canvasy(0) > 0, scrolls)
        win.destroy()

    def check_context_box(self, app, root):
        """Ein Klick auf die Kontextanzeige klappt darüber die Fläche zum Komprimieren auf (test_komprimieren)."""
        btn, box = app.ctx_btn, app.ctx_box
        app._ctx = (99614, True)
        app._draw_meter()
        root.update()
        self.assertIn("38 %", app.ctx_text.get())
        self.assertTrue(btn.cget("image"))
        ran, right = [], lambda w: w.winfo_rootx() + w.winfo_width()
        self.assertEqual(right(btn), right(app._inp_frame))
        with mock.patch.object(box, "command", lambda: ran.append(1)):
            for ready in (False, True):
                with mock.patch.object(box, "offer", lambda ready=ready: ("Jetzt komprimieren", ready)):
                    btn.invoke()
                root.update()
                self.assertTrue(box.winfo_ismapped())
                self.assertLessEqual(box.winfo_rooty() + box.winfo_height(), btn.winfo_rooty())
                self.assertEqual(right(box), right(btn))
                shown = [box.itemcget(i, "text") for i in box.find_all() if box.type(i) == "text"]
                self.assertEqual(shown, ["Jetzt komprimieren"])
                self.assertEqual(bool(app.compress_hint()), ready)
                box.event_generate("<Motion>", x=20, y=10)
                self.assertEqual(bool(box.hover), ready)
                box.event_generate("<Button-1>", x=20, y=10)
                root.update()
                self.assertEqual((len(ran), box.open), (int(ready), not ready))
                box.close()
        btn.invoke()
        with mock.patch.object(box, "_redraw") as drawn:  # an den Ecken scheint das Eingabefeld durch
            app.input.insert("1.0", "eins\nzwei\ndrei")
            root.update()
            self.assertTrue(drawn.called)
            app.input.delete("1.0", "end")
            root.update()
        box.close()
        for close in (lambda: app.input.event_generate("<Button-1>"), btn.invoke, lambda: app.set_mode("images")):
            btn.invoke()
            self.assertTrue(box.open)
            close()
            root.update()
            self.assertFalse(box.open)
        self.assertFalse(btn.winfo_ismapped())  # nicht im Bereich „Medien“
        app.set_mode("chat")
        root.update()
        self.assertTrue(btn.winfo_ismapped())
        app.server.model = app.server.n_ctx = None
        app._draw_meter()

    def check_think_slider(self, app, root):
        """Kästchen mit der Denkstufe neben „Senden“; ein Klick öffnet darüber den Regler."""
        import denkstufen
        import konfig
        bar, box = app.think_bar, app.think_btn
        self.assertFalse(box.winfo_manager())  # kein Modell geladen

        def load(*levels, default="normal"):
            app.server.model, app.server.thinking = Path("m.gguf"), denkstufen.Thinking(levels, default)
            app._draw_meter()
            root.update()

        def mouse(event, stufe, y=26):
            first, step, _width, _named = bar._layout()
            bar.event_generate(event, x=round(first + stufe * step), y=round(y * bar.s))
            root.update()

        load("off", "low", "high", "xhigh", default="high")
        self.assertTrue(box.winfo_ismapped())
        self.assertFalse(bar.open)
        self.assertEqual((box.cget("text"), app.sampling()["reasoning_effort"]), (denkstufen.label("high"), "high"))
        box.invoke()
        root.update()
        self.assertTrue(bar.winfo_ismapped())
        self.assertLessEqual(bar.winfo_rooty() + bar.winfo_height(), box.winfo_rooty())
        shown = [bar.itemcget(i, "text") for i in bar.find_all() if bar.type(i) == "text"]
        self.assertEqual(shown, [denkstufen.label(level) for level in ("off", "low", "high", "xhigh")])
        mouse("<Button-1>", 1)
        self.assertEqual((bar.value, app.sampling()["reasoning_effort"]), ("low", "low"))
        self.assertEqual(box.cget("text"), denkstufen.label("low"))
        self.assertEqual(konfig.load_config()["think_levels"], {"off low high xhigh": "low"})
        mouse("<B1-Motion>", 2.4)
        self.assertEqual((bar.value, round(bar._pos, 1)), ("high", 2.4))  # folgt der Maus …
        mouse("<B1-Motion>", 9)  # über das Ende hinaus
        mouse("<ButtonRelease-1>", 9)
        self.assertEqual((bar.value, bar._pos), ("xhigh", 3))  # … und rastet ein
        mouse("<Button-1>", 1, y=3)  # auf dem Rand
        self.assertEqual(bar.value, "xhigh")
        for _ in range(9):
            bar._choose(bar._index() - 1)
        self.assertEqual((bar.value, app.sampling()["chat_template_kwargs"]), ("off", {"enable_thinking": False}))
        box.invoke()
        self.assertFalse(bar.open)
        for close in (lambda: app.input.event_generate("<Button-1>"), lambda: bar.close(True), lambda: load("off", "low")):
            box.invoke()
            self.assertTrue(bar.open)
            close()
            root.update()
            self.assertFalse(bar.open)
        app.set_mode("room")
        self.assertTrue(box.winfo_manager())  # gilt auch für die eigene KI im Teamwork
        app.set_mode("chat")
        self.check_browser_in_modes(app)
        self.check_error_log(app, root)
        load("off", "short", "normal", "open")  # ohne eigene Stufen: eigene Wahl
        self.assertEqual((bar.value, "reasoning_effort" in app.sampling()), ("normal", False))
        load("off", "low", "high", "xhigh", default="high")
        self.assertEqual(bar.value, "off")
        saved = konfig.load_config()["think_levels"]
        load()  # denkt nicht
        self.assertFalse(box.winfo_manager())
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
