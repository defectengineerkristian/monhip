"""Text im Chat markieren: sichtbar über Text, Code und Tabellen, mit der Maus auch in Sprechblasen; Knöpfe und
Zugeklapptes kommen beim Kopieren nicht mit: python -m unittest discover -s progress/tests -p test_markieren.py"""

import gc
import os
from pathlib import Path
import sys
import time
from types import SimpleNamespace
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "app"))

ANSWER = "Antwort mit `Code`:\n\n```python\nprint(1)\n```\n\n| A | B |\n|---|---|\n| 1 | 2 |\n\n> Zitat\n\n- Punkt"


@unittest.skipUnless(os.environ.get("DISPLAY") or sys.platform == "win32", "braucht einen Bildschirm")
class Marking(unittest.TestCase):
    @classmethod
    def tearDownClass(cls):
        gc.collect()  # Tk-Reste hier: In einem anderen Thread wartet jede Schrift eine Sekunde auf Tk

    def setUp(self):
        import tkinter as tk
        from chatlayout import SingleChat
        from chatview import ChatView
        from themes import THEMES
        self.root = tk.Tk()
        self.addCleanup(self.close)
        self.root.geometry("800x500+5000+40")  # neben dem Bildschirm
        self.t = tk.Text(self.root, wrap="word", borderwidth=0, highlightthickness=0, background=THEMES["dark"]["bg"])
        self.t.pack(fill="both", expand=True)
        v = self.view = ChatView(self.t)
        v.single = SingleChat(v)
        v.apply_theme(THEMES["dark"])
        self.copied, self.quoted = [], []
        v._copy = self.copied.append  # nicht in die echte Zwischenablage
        v.on_quote = self.quoted.append
        self.clock = 0
        self.root.update()
        self.wait(lambda: not v._layout_job)  # danach steht die Breite der Sprechblasen fest

    def close(self):
        for job in self.root.tk.splitlist(self.root.tk.call("after", "info")):
            self.root.tk.call("after", "cancel", job)
        self.root.destroy()

    def wait(self, done):
        end = time.monotonic() + 10
        while not done() and time.monotonic() < end:
            self.root.update()
            time.sleep(0.01)

    def bubble(self, text, **kw):
        self.view.user(text, **kw)
        self.root.update()
        return self.view.bubbles[-1][0]

    def mouse(self, widget, event, x, y):
        self.clock += 40
        widget.event_generate(event, x=x, y=y, time=self.clock)

    def click(self, widget, x, y, times=1):
        self.clock += 5000  # sonst zählt es als Doppelklick
        for _ in range(times):
            self.mouse(widget, "<Button-1>", x, y)
            self.mouse(widget, "<ButtonRelease-1>", x, y)
        self.root.update()

    def drag(self, widget, start, end, release=True):
        self.clock += 5000
        self.mouse(widget, "<Button-1>", *start)
        self.mouse(widget, "<B1-Motion>", *end)
        if release:
            self.mouse(widget, "<ButtonRelease-1>", *end)
        self.root.update()

    def x(self, before):
        """Wo der Text nach before in der ersten Zeile einer Sprechblase beginnt."""
        return self.view._s(14) + self.view.f_base.measure(before.replace("\t", "    "))

    def test_selection_lies_above_all_text(self):
        from chatview import BUBBLE_ROWS
        self.bubble("Frage", actions={})
        self.view.think_static("Gedanke")
        self.view.tool_static("Datei lesen", "a.txt", "{}", "Inhalt", True)
        self.view.markdown(ANSWER)
        names = self.t.tag_names()
        covering = {name for name in names[names.index("sel") + 1:] if self.t.tag_cget(name, "background")}
        self.assertEqual(covering, {*BUBBLE_ROWS, "actions"})
        self.assertEqual(self.t.cget("inactiveselectbackground"), self.t.cget("selectbackground"))

    def test_links(self):
        opened = self.view.open_link = mock.Mock()
        self.view.markdown("Siehe [Beispiel](https://example.org/a) und https://example.org/b.")
        self.root.update()
        for tag, url in (("lnk:", "https://example.org/a"), ("lnk:", "https://example.org/b")):
            ranges = [self.t.tag_ranges(name) for name in self.t.tag_names() if name.startswith(tag)]
            x, y, w, h = self.t.bbox(ranges[opened.call_count][0])
            self.mouse(self.t, "<Motion>", x + w // 2, y + h // 2)
            self.click(self.t, x + w // 2, y + h // 2)
            opened.assert_called_with(url)

    def test_only_the_header_under_the_mouse_lights_up(self):
        v = self.view
        v.markdown("Davor.")
        for name in ("a.txt", "b.txt", "c.txt"):
            v.tool_static("Datei lesen", name, "{}", "Inhalt", True)
        v.think_static("Gedanke", "Titel")
        self.root.update()
        heads = [n for n, b in v.blocks.items() if b["kind"] in ("tool", "think")]

        def lit():
            return [n for n in heads if "hover" in self.t.tag_names(f"hdr:{n}.first")]

        def point(n):
            x, y, _w, h = self.t.bbox(f"hdr:{n}.first")
            self.mouse(self.t, "<Motion>", x + 3, y + h // 2)
            self.root.update()
            return x + 3, y + h // 2

        for n in (*heads, *reversed(heads)):  # von einer direkt zur nächsten
            point(n)
            self.assertEqual(lit(), [n])
        self.click(self.t, *point(heads[1]))
        self.assertTrue(v.blocks[heads[1]]["open"])
        self.assertEqual((lit(), v._cursor), ([heads[1]], "hand2"))
        self.mouse(self.t, "<Motion>", 5, 5)
        self.root.update()
        self.assertEqual((lit(), v._cursor), ([], "xterm"))

    @unittest.skipUnless(sys.platform == "win32", "liest die Pixel über Windows")
    def test_arrows_at_half_height_of_the_digits(self):
        """„‹ 2/2 ›“ unter einer bearbeiteten Nachricht."""
        from test_chatlayout import colors
        self.bubble("Frage", actions={"versions": (1, 2), "on_version": lambda k: None})
        first = self.t.tag_nextrange("uver", "1.0")[0]
        _x, top, _w, height, _base = self.t.dlineinfo(first)

        def middle(i):
            x, _y, width, _h = self.t.bbox(f"{first} + {i} chars")
            points = [(x + dx, top + dy) for dy in range(height) for dx in range(width)]
            found = colors(self.t, points) or self.skipTest("Windows gibt hier kein Bild her")
            rows = [y for (_x, y), c in zip(points, found) if c != self.view.bg]
            return (min(rows) + max(rows)) / 2

        digit = middle(2)
        for arrow in (0, 6):
            self.assertAlmostEqual(middle(arrow), digit, delta=1)

    def test_gap_between_text_and_tools(self):
        def gaps():
            return len(self.t.tag_ranges("gap_out")) // 2

        v = self.view
        self.bubble("Frage", actions={})
        for name in ("a.txt", "b.txt"):
            v.tool_static("Datei lesen", name, "{}", "Inhalt", True)
        self.assertEqual(gaps(), 0)
        v.markdown("Satz.")
        v.tool_line("⚙", "Websuche", "", True)
        self.assertEqual(gaps(), 2)  # vor und nach dem Satz
        v.markdown("```\nCode\n```")
        v.show_pending()
        self.assertEqual(gaps(), 4)
        v.hide_pending()
        self.assertEqual(gaps(), 3)

    def test_drag_in_a_bubble(self):
        c = self.bubble("Wie sortiere ich\teine Liste 😀 in Python?")
        self.t.tag_add("sel", "1.0", "end")
        self.drag(c, (self.x("Wie "), 14), (self.x("Wie sortiere ich\teine Liste 😀"), 14))
        self.assertEqual(self.view._selection(), "sortiere ich\teine Liste 😀")
        self.assertEqual(c.selection_get(), "sortiere ich    eine Liste 😀")  # so hebt Tk es hervor
        self.assertFalse(self.t.tag_ranges("sel"))  # immer nur eine Markierung
        self.t.event_generate("<<Copy>>")
        self.assertEqual(self.copied, ["sortiere ich\teine Liste 😀"])
        self.drag(c, (self.x("Wie sortiere"), 14), (0, 14))  # rückwärts, über den Rand hinaus
        self.assertEqual(self.view._selection(), "Wie sortiere")
        answer = self.view._quote_pop.winfo_children()[0].winfo_children()[0]
        self.mouse(answer, "<Button-1>", 2, 2)
        self.assertEqual(self.quoted, ["Wie sortiere"])
        self.assertEqual(self.view._selection(), "")
        self.assertIsNone(self.view._quote_pop)

    def test_double_and_triple_click(self):
        c = self.bubble("Ein Wort, noch eins\nZweiter Absatz")
        at = self.x("Ein W")
        self.click(c, at, 14, 2)
        self.assertEqual(self.view._selection(), "Wort")
        self.click(c, at, 14, 3)
        self.assertEqual(self.view._selection(), "Ein Wort, noch eins\n")
        self.click(c, at, 14)  # ein einzelner Klick hebt sie auf
        self.assertEqual(self.view._selection(), "")
        self.click(c, at, 14, 2)
        self.click(self.t, 5, 5)  # auch einer daneben
        self.assertEqual(self.view._selection(), "")

    def test_menu_copies_the_marked_text(self):
        first, second = self.bubble("Erste Nachricht"), self.bubble("Zweite Nachricht")
        self.click(first, self.x("Er"), 14, 2)
        self.view.bubble_menu.tk_popup = lambda x, y: None
        for c, text, copied in ((first, "Erste Nachricht", "Erste"), (second, "Zweite Nachricht", "Zweite Nachricht")):
            self.view._on_bubble_menu(SimpleNamespace(widget=c, x_root=0, y_root=0), text)
            self.assertEqual(self.view._bubble_text, copied)

    def test_selection_across_messages(self):
        def colors(c):
            return {c.itemcget(i, "fill") for i in c.find_all() if c.type(i) == "rectangle"}

        v = self.view
        first = self.bubble("Frage eins", actions={"on_edit": lambda text: True})
        plain = colors(first)
        thought = v.think_static("Gedanke")
        v.markdown(ANSWER)
        v.footer(ANSWER, 30.5, None, print)
        self.bubble("Frage zwei", actions={"on_edit": lambda text: True})
        v.markdown("Ende.")
        self.t.tag_add("sel", "1.0", "end-1c")
        self.root.update()
        self.assertNotEqual(colors(first), plain)  # auch die eigene Nachricht ist hervorgehoben
        answer = "Antwort mit Code:\n\nprint(1)\n\nA\tB\n1\t2\n\nZitat\n\n•\tPunkt\n\n"
        self.assertEqual(v._selection(), f"Frage eins\n\n{answer}Frage zwei\n\nEnde.\n")
        v.toggle(thought)
        self.assertIn("Gedanke\n", v._selection())  # aufgeklappt gehört er dazu
        self.t.tag_remove("sel", "1.0", "end")
        self.root.update()
        self.assertEqual(colors(first), plain)
        self.assertEqual(v._selection(), "")
        tps = self.t.search("30", "1.0")  # nur eine Bedienzeile markiert: dann doch ihr Text
        self.t.tag_add("sel", tps, f"{tps}+4c")
        self.assertEqual(v._selection(), "30,5" if "30,5" in self.t.get("1.0", "end") else "30.5")

    def test_long_message_scrolls_along(self):
        text = "\n".join(f"Zeile {i}" for i in range(1, 80))
        c = self.bubble(text)
        self.view.markdown("Antwort.\n\n" * 30)
        self.view.scroll_to(0)
        self.root.update()
        self.drag(c, (self.x(""), 12), (200, 560), release=False)
        self.wait(lambda: not self.view._mark_job)
        self.assertEqual(self.view._selection(), text)
        self.assertLessEqual(c.winfo_y() + c.winfo_height(), self.t.winfo_height())  # Ende der Nachricht zu sehen …
        self.assertGreater(c.winfo_y() + c.winfo_height(), 0)  # … und nicht weitergescrollt
        self.mouse(c, "<ButtonRelease-1>", 200, 560)

    def test_colors_in_every_design(self):
        from test_chatlayout import contrast
        from themes import THEMES, rgb
        self.bubble("Eigene")
        self.view.other("Andere")
        for key, pal in THEMES.items():
            self.view.apply_theme(pal)
            for (c, _, _), paper in zip(self.view.bubbles, (pal["chat"]["bubble"], pal["chat"]["code_hdr"])):
                marked, ink = c.cget("selectbackground"), c.cget("selectforeground")
                self.assertGreaterEqual(contrast(marked, ink), 4.5, key)
                self.assertGreater(sum(abs(a - b) for a, b in zip(rgb(marked), rgb(paper))), 45, key)

    def test_copy_key(self):
        """Der Verlauf ist schreibgeschützt, Kopieren geht trotzdem – auf dem Mac mit Cmd statt Strg."""
        import tkinter as tk
        from chatview import ChatView
        text = tk.Text(self.root)
        with mock.patch.object(text, "bind_class", return_value="") as bind:
            ChatView(text)
        key = next(call.args[2] for call in bind.call_args_list if call.args[1:2] == ("<KeyPress>",))
        for mac, state, allowed in ((False, 4, True), (False, 8, False), (True, 8, True), (True, 4, True)):
            with mock.patch("plattform.MAC", mac):
                for keysym, result in (("c", None if allowed else "break"), ("x", "break")):
                    self.assertEqual(key(SimpleNamespace(keysym=keysym, state=state, widget=text)), result)


if __name__ == "__main__":
    unittest.main()
