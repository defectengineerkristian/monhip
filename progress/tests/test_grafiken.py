"""Grafiken fürs Projekt (grafiken_erstellen): Bestellung prüfen, Beschreibungen fürs Bildmodell, freistellen, nahtlose
Texturen, gleicher Ausschnitt für mehrere Haltungen, Abbruch mittendrin und der Ablauf im Chat – ohne echte Modelle:
python -m unittest discover -s progress/tests -p test_grafiken.py"""

import itertools
import json
import math
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "app"))

import agent  # noqa: E402
import checkpoints  # noqa: E402
import grafiken  # noqa: E402
import images  # noqa: E402
import sdcpp  # noqa: E402
import werkzeugtexte  # noqa: E402
from fehler import ToolError  # noqa: E402
from grafiken import Picture  # noqa: E402


def painted(w: int, h: int, box: tuple, color=(200, 60, 40), ground=(0, 0, 0), alpha: int = 2) -> Picture:
    """Farbiges Rechteck auf fast durchsichtigem Grund, wie es das Bildmodell liefert."""
    x0, y0, x1, y1 = box
    planes = []
    for inside, outside in zip((*color, 250), (*ground, alpha)):
        row = bytes([outside]) * x0 + bytes([inside]) * (x1 - x0) + bytes([outside]) * (w - x1)
        planes.append(bytes([outside]) * (w * y0) + row * (y1 - y0) + bytes([outside]) * (w * (h - y1)))
    return Picture(w, h, planes)


def solid(pic: Picture) -> tuple:
    """Kasten ohne den Hauch, den Pillow beim Verkleinern neben der Kante übrig lässt."""
    return Picture(pic.w, pic.h, [*pic.planes[:3], pic.planes[3].translate(grafiken.ALPHA)]).box()


def point(pic: Picture, x: int, y: int) -> tuple:
    return tuple(p[y * pic.w + x] for p in pic.planes)


class Folder(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name).resolve()
        for module, name, folder in ((images, "TEMP_DIR", "temp"), (checkpoints, "DIR", "checkpoints")):
            patch = mock.patch.object(module, name, self.dir / folder)
            patch.start()
            self.addCleanup(patch.stop)

    def orders(self, *items, **first) -> list:
        return grafiken.read_orders([dict(first)] if first else list(items), lambda name: self.dir / name)

    def order(self, name="a.png", art="freigestellt", beschreibung="a red box", **kw) -> dict:
        return {"datei": name, "art": art, "beschreibung": beschreibung, **kw}


class Orders(Folder):
    def test_defaults(self):
        a, b, c = self.orders(self.order("held", format="hochformat"),
                              self.order("wand.jpg", "Textur", format="querformat"),
                              self.order("himmel.jpg", "hintergrund", format="querformat", kante=5000))
        self.assertEqual((a.target.name, a.size, a.edge, a.kind), ("held.png", (832, 1216), 512, "freigestellt"))
        self.assertEqual((b.size, b.edge, b.kind), ((1024, 1024), 512, "textur"))  # Texturen immer quadratisch
        self.assertEqual((c.size, c.edge, c.kind), ((1216, 832), 1216, "bild"))

    def test_untidy_but_clear(self):
        one = json.dumps(self.order(kante="96"))
        for raw in (one, f"[{one}]", json.loads(one)):
            self.assertEqual(grafiken.read_orders(raw, lambda n: self.dir / n)[0].edge, 96)
        self.assertEqual(self.orders(self.order(kante="groß"))[0].edge, 512)

    def test_only_whole_pictures_are_endless(self):
        for kind, asked, got in (("bild", "waagerecht", "waagerecht"), ("bild", "Senkrecht ", "senkrecht"),
                                 ("bild", "überall", ""), ("freigestellt", "waagerecht", ""),
                                 ("textur", "senkrecht", "")):
            with self.subTest(art=kind, endlos=asked):
                self.assertEqual(self.orders(self.order(art=kind, endlos=asked))[0].endless, got)

    def test_mistakes_say_what_is_missing(self):
        (self.dir / "ordner.png").mkdir()
        for items, hint in (([], "Liste"), ([self.order(beschreibung=" ")], "beschreibung"),
                            ([{"datei": "x"}], "Grafik 1"),
                            ([self.order(art="logo")], "art ist"), ([self.order("a.jpg")], "durchsichtig"),
                            ([self.order("a.gif", "textur")], "auf .jpg"), ([self.order("ordner")], "Ordner"),
                            ([self.order(), self.order()], "doppelt"), ([self.order(f"{i}") for i in range(25)], "24"),
                            ([self.order(vorlage="fehlt.png")], "Vorlage"),
                            ([self.order(vorlage="b.png"), self.order("b.png")], "weiter vorn")):
            with self.subTest(hint=hint), self.assertRaisesRegex(ToolError, hint):
                grafiken.read_orders(items, lambda name: self.dir / name)
        with self.assertRaisesRegex(ToolError, "Liste"):
            grafiken.read_orders("drei Ritter", lambda name: self.dir / name)

    def test_template_from_the_same_order(self):
        a, b, c = self.orders(self.order("held.png", format="hochformat", kante=300),
                              self.order("held2.png", vorlage="held", beschreibung="running"),
                              self.order("szene.jpg", "bild", vorlage="held.png"))
        self.assertEqual((b.source, b.group, b.size, b.edge), (0, 0, (832, 1216), 300))  # gleicher Ausschnitt
        self.assertEqual((c.source, c.group, c.edge), (0, 2, 1216))  # anderes Bild, nur das Motiv ist gleich

    def test_poses_of_a_figure(self):
        """Sprachmodelle bestellen Laufphasen sonst einzeln, und jede zeigt eine andere Figur."""
        two = ["fox-1", "fox-2"]
        for poses, names in ((["running", "jumping"], two), ('["running", "jumping"]', two), ("run\njump", two),
                             ({"lauf 1": "running"}, ["fox-lauf-1"]),
                             ([{"datei": "fox_hop.png", "beschreibung": "jumping"}], ["fox_hop"]),
                             ([], []), (None, [])):
            with self.subTest(haltungen=poses):
                fox, *rest, log = self.orders(self.order("b/fox.png", kante=300, format="querformat", haltungen=poses),
                                              self.order("log.png"))
                self.assertEqual([o.target for o in rest], [self.dir / f"b/{name}.png" for name in names])
                self.assertEqual({(o.source, o.group, o.edge, o.size) for o in rest}, {(0, 0, 300, fox.size)} if rest
                                 else set())
                self.assertEqual((log.source, log.group), (None, len(rest) + 1))
        for figure, hint in ((self.order(haltungen=["x"] * 24), "24"), (self.order("", haltungen=["x"]), "Grafik 1"),
                             (self.order(haltungen=[" "]), "Grafik 2")):
            with self.subTest(hint=hint), self.assertRaisesRegex(ToolError, hint):
                self.orders(figure)

    def test_forgives_what_models_mix_up(self):
        """Echte Bestellungen: die Figur auf zwei Einträge verteilt, die Vorlage ohne Ordner oder die Datei selbst."""
        fox, *poses = self.orders(self.order("b/fox.png"),
                                  {"datei": "b/fox.png", "beschreibung": "", "haltungen": ["running", "jumping"]})
        self.assertEqual([(o.target.name, o.source) for o in (fox, *poses)],
                         [("fox.png", None), ("fox-1.png", 0), ("fox-2.png", 0)])
        (self.dir / "old.png").write_bytes(Picture.plain(60, 90, (9, 9, 9, 255)).png())  # schon gemalt
        pose, = self.orders({"datei": "old", "haltungen": ["running"]})
        self.assertEqual((pose.target.name, pose.template, pose.edge), ("old-1.png", self.dir / "old.png", 90))
        sky, log, moss = self.orders(self.order("b/sky.png", "bild", vorlage="sky.png", format="querformat"),
                                     self.order("b/log.png", vorlage=""), self.order("b/moss.png", vorlage="log.png"))
        self.assertEqual([(o.source, o.template, o.size) for o in (sky, log, moss)],
                         [(None, None, (1216, 832)), (None, None, (1024, 1024)), (1, None, (1024, 1024))])

    def test_template_from_disk_sets_format_and_size(self):
        for name, size, expected in (("hoch.png", (100, 260), (832, 1216)), ("breit.png", (260, 100), (1216, 832)),
                                     ("klein.png", (64, 60), (1024, 1024))):
            (self.dir / name).write_bytes(Picture.plain(*size, (1, 2, 3, 255)).png())
            o = self.orders(self.order("neu.png", vorlage=name, format="querformat"))[0]
            self.assertEqual((o.template, o.size, o.edge), (self.dir / name, expected, max(size)))

    def test_only_allowed_folders(self):
        a = agent.Agent(lambda *x: "yes", files=True, workspace=str(self.dir), paint=True)
        a.graphics_fn = lambda *x: self.fail("darf nicht malen")
        for bad in (self.order("../fremd.png"), self.order(vorlage="../fremd.png")):
            self.assertIn("Kein Zugriff", a.execute("grafiken_erstellen", json.dumps({"grafiken": [bad]})))


class Prompts(Folder):
    def text(self, style="", transparent=True, **order) -> str:
        orders = self.orders(**self.order(**order))
        return grafiken.prompt(orders[0], grafiken.style_for(orders[0], orders, style), transparent)

    def test_textures_stay_flat(self):
        """Mit einem Raum in der Beschreibung malt das Bildmodell einen Raum."""
        style = ("dark sci-fi first person shooter art, metal corridors with fog, neon cyan (#55e6ff) accents, "
                 "hand-painted")
        text = self.text(style, art="textur", beschreibung="blue wall panels of a sci-fi corridor, "
                         "corridor wall rivets, no perspective, even lighting")
        for word in ("corridor", "fog", "first person", "no perspective"):
            self.assertNotIn(word, text)
        for part in ("blue wall panels of a sci-fi style, wall rivets, even lighting", "neon cyan (#55e6ff) accents",
                     "hand-painted", "tileable"):
            self.assertIn(part, text)
        self.assertIn("dark flat panels", self.text(art="textur", beschreibung="dark ceiling panels"))
        self.assertIn("a flat panel with pipes", self.text(art="textur", beschreibung="a ceiling with pipes"))
        self.assertIn("corridors", self.text(style, beschreibung="a robot"))  # bei Figuren bleibt der Stil ganz

    def test_background(self):
        self.assertIn("transparent", self.text())
        self.assertIn("green #00FF00", self.text(transparent=False))
        self.assertIn("magenta", self.text(transparent=False, beschreibung="a small cactus"))  # nicht Grün auf Grün
        self.assertNotIn("transparent", self.text("soft light, on transparent background", art="bild"))
        self.assertIn("fully opaque", self.text(art="bild"))

    def test_layers_get_no_sky(self):
        """„Transparent sky above the trees“: Das Bildmodell malte trotzdem einen Himmel."""
        wood = "row of trees, transparent sky above the treetops"
        text = self.text(art="bild", beschreibung=wood)
        self.assertIn("row of trees, empty background above the treetops", text)
        self.assertIn("gaps showing empty background. ", self.text(
            art="bild", beschreibung="trees, gaps showing fully transparent background"))
        self.assertIn("cut-out on a fully transparent background", text)
        self.assertNotIn("fills the whole picture", text)
        self.assertIn("solid pure magenta", self.text(transparent=False, art="bild", beschreibung=wood))
        for other in ({"name": "a.jpg", "beschreibung": wood}, {"beschreibung": "sky, no transparent parts"},
                      {"beschreibung": "wide sky, 'transparent sky' is NOT wanted"}):
            with self.subTest(other):
                self.assertIn("fully opaque", self.text(art="bild", **other))

    def test_ground_seen_from_the_side(self):
        """So bestellen Sprachmodelle den Boden eines Laufspiels – als Textur wäre seine Oberkante ausgefranst."""
        for text in ("brown soil with grass tufts and small stones on the top edge",
                     "forest floor seen from the side: leaves, brown earth below",
                     "dark earth with mossy green grass on top, for a side-scrolling ground strip"):
            with self.subTest(text):
                order, = self.orders(self.order("g.png", "textur", text))
                self.assertEqual((order.kind, order.endless, order.strip, order.layer, order.size, order.text),
                                 ("bild", "waagerecht", True, True, (1216, 832), text))
                self.assertIn(f"strip of ground: {text}. Its upper edge", grafiken.prompt(order, "", True))
        for name, text in (("g.png", "flat top-down forest ground: path with leaves"),
                           ("g.png", "brick wall with moss on the top edge"),
                           ("g.jpg", "flat side-scrolling ground of dark earth")):  # JPG kennt keine Transparenz
            self.assertEqual(self.orders(self.order(name, "textur", text))[0].kind, "textur")

    def test_scenes_show_no_figures(self):
        """„… silhouettes for a runner game“ im Stil: Im Himmel liefen zwei Männchen."""
        style = "flat art, clean readable silhouettes for a side-scrolling runner game, big characters, warm light"
        sky, box = self.orders(self.order("sky.png", "bild", "morning sky"), self.order("b.png"))
        self.assertEqual(grafiken.style_for(sky, [sky, box], style), "flat art, warm light")
        self.assertEqual(grafiken.style_for(box, [sky, box], style),
                         "flat art, clean readable silhouettes, big characters, warm light")

    def test_earlier_figures_stay_out(self):
        """Wird nur der Wald nachbestellt, saßen sonst wieder Füchse darin."""
        fox, pose, sky, den = self.orders(self.order("f.png", beschreibung="a red fox, side view"),
                                          self.order("f2.png", beschreibung="jumping", vorlage="f.png"),
                                          self.order("s.png", "bild", "sky"), self.order("d.png", "bild", "fox den"))
        self.assertEqual(grafiken.figures([fox, pose, sky]), {"fox"})
        self.assertEqual(grafiken.style_for(sky, [sky], "flat art, orange fox", {"fox"}), "flat art")
        self.assertEqual(grafiken.style_for(den, [den], "flat art, orange fox", {"fox"}), "flat art, orange fox")

    def test_style_leaves_out_the_other_figures(self):
        """Ein Stil mit „fox with orange fur“ setzte den Fuchs auf jeden Baumstamm und in den Wald."""
        orders = self.orders(
            self.order("fuchs.png", beschreibung="side view of a red fox running to the right"),
            self.order("fuchs2.png", beschreibung="legs crossed", vorlage="fuchs.png"),
            self.order("stamm.png", beschreibung="ONLY a fallen tree log lying on the ground, no foxes"),
            self.order("orb.png", beschreibung="bright glowing orb"), self.order("wald.png", "bild", "autumn forest"),
            self.order("bau.png", "bild", "two foxes sleeping in their den"))
        art = "hand-painted game art, warm forest colors, bright light"
        style = f"{art}. Fox with orange fur and bushy tail, glowing orbs on transparent background"
        fox, orb = "Fox with orange fur and bushy tail", "glowing orbs"
        for order, parts in zip(orders, ([fox], [fox], [], [orb], [], [fox])):
            with self.subTest(order=order.name):
                self.assertEqual(grafiken.style_for(order, orders, style), ", ".join([art, *parts]))
        runner, log = self.orders(self.order(beschreibung="cartoon fox running, legs stretched"),
                                  self.order("b.png", beschreibung="tree log with moss"))
        style = "cartoon art, rich orange fur with white chest"  # ohne den Fuchs beim Namen zu nennen
        self.assertEqual(grafiken.style_for(runner, [runner, log], style), style)
        self.assertEqual(grafiken.style_for(log, [runner, log], style), "cartoon art")
        for style, rest in (("warm palette with orange fox, reds and greens", "warm palette, reds and greens"),
                            ("soft light, orange fox #e8722a with white chest", "soft light")):
            self.assertEqual(grafiken.style_for(runner, [runner, log], style), style)
            self.assertEqual(grafiken.style_for(log, [runner, log], style), rest)
        unnamed, leaves = self.orders(self.order("n.png", beschreibung="a game character"),  # Füllwörter, Farben
                                      self.order("l.png", beschreibung="orange leaves"))
        self.assertEqual(grafiken.style_for(leaves, [unnamed, leaves], "art with a soft glow"), "art with a soft glow")
        self.assertEqual(grafiken.style_for(leaves, [runner, leaves], "orange and teal with fox"), "orange and teal")

    def test_background_words_do_not_contradict(self):
        """Mit „pure black background“ im Auftrag bliebe der Hintergrund stehen."""
        text = self.text("crisp art, neon accents on a dark background, pure black background",
                         beschreibung="a white spaceship with orange cockpit, seen from above. Pure black background.")
        self.assertIn("a white spaceship with orange cockpit, seen from above. Style: crisp art, neon accents.", text)
        self.assertEqual(text.count("background"), 1)  # der verlangte durchsichtige
        for words in ("on transparent background", "with a black backdrop", "against white background"):
            self.assertTrue(self.text(beschreibung=f"red fox {words}").startswith("red fox. "), words)
        self.assertIn("city background", self.text(art="bild", beschreibung="a wide city background"))

    def test_endless_background(self):
        self.assertIn("beyond its left and right edges", self.text(art="bild", endlos="waagerecht"))
        self.assertNotIn("beyond", self.text(art="bild"))

    def test_further_pose_names_only_the_change(self):
        (self.dir / "held.png").write_bytes(Picture.plain(60, 90, (9, 9, 9, 255)).png())
        text = self.text("oil painting", vorlage="held.png", beschreibung="running.")
        self.assertIn("reference image", text)
        self.assertIn("running", text)
        self.assertNotIn("oil painting", text)  # das Aussehen gibt die Vorlage vor

    def test_model_texts_do_not_name_the_app(self):
        texts = json.dumps(werkzeugtexte.GRAPHIC_TOOLS, ensure_ascii=False) + werkzeugtexte.GRAPHIC_PROMPT
        self.assertNotIn("Monhip", texts)


def encoded(pic: Picture, kinds: list[int], n: int) -> bytes:
    """PNG mit den angegebenen Zeilenfiltern (0–4) im Wechsel."""
    rows, above = [], bytes(pic.w * n)
    for y in range(pic.h):
        row = b"".join(bytes(p[y * pic.w + x] for p in pic.planes[:n]) for x in range(pic.w))
        kind, out = kinds[y % len(kinds)], bytearray()
        for x, v in enumerate(row):
            a, b, c = (row[x - n], above[x], above[x - n]) if x >= n else (0, above[x], 0)
            p = a + b - c
            paeth = min((abs(p - a), 0, a), (abs(p - b), 1, b), (abs(p - c), 2, c))[2]
            out.append(v - (0, a, b, (a + b) // 2, paeth)[kind] & 255)
        rows.append(bytes([kind]) + out)
        above = row

    def part(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    data = zlib.compress(b"".join(rows))
    head = struct.pack(">IIBBBBB", pic.w, pic.h, 8, {1: 0, 2: 4, 3: 2, 4: 6}[n], 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + part(b"IHDR", head) + part(b"tEXt", b"x\0y") + part(b"IDAT", data[:20])
            + part(b"IDAT", data[20:]) + part(b"IEND", b""))


class Pixels(Folder):
    def noise(self, w=23, h=17) -> Picture:
        seed = [(i * 7919 + i * i * 31) % 256 for i in range(w * h * 4)]
        return Picture(w, h, [bytes(seed[c::4]) for c in range(4)])

    def test_png_with_every_filter(self):
        pic = self.noise()
        for kinds in ([0], [1], [2], [3], [4], [4, 3, 2, 1, 0]):
            with self.subTest(filter=kinds):
                self.assertEqual(Picture.read(encoded(pic, kinds, 4)).planes, pic.planes)
                rgb = Picture.read(encoded(pic, kinds, 3))
                self.assertEqual((rgb.planes[:3], set(rgb.planes[3])), (pic.planes[:3], {255}))
        red, green = pic.planes[:2]
        self.assertEqual(Picture.read(encoded(pic, [4], 1)).planes, [red, red, red, b"\xff" * len(red)])  # Graustufen
        self.assertEqual(Picture.read(encoded(pic, [3], 2)).planes, [red, red, red, green])
        self.assertEqual(Picture.read(pic.png()).planes, pic.planes)
        for broken in (b"GIF89a", encoded(pic, [0], 4).replace(b"\x08\x06\0\0\0", b"\x10\x06\0\0\0")):
            with self.assertRaises(ValueError):
                Picture.read(broken)

    def test_read_back_by_the_system(self):
        (self.dir / "a.png").write_bytes(painted(300, 200, (50, 40, 250, 160)).png())
        self.assertEqual(images.convert(self.dir / "a.png", self.dir / "b.png", 150, 150), (150, 100))
        small = Picture.read((self.dir / "b.png").read_bytes())
        self.assertEqual(point(small, 75, 50)[3], 250)

    def test_crop_reaches_beyond_the_picture(self):
        pic = painted(40, 30, (10, 5, 20, 25))
        cut = pic.crop(-5, -3, 45, 28)
        self.assertEqual((cut.w, cut.h, len(cut.planes[0])), (50, 31, 1550))
        self.assertEqual((point(cut, 0, 0), point(cut, 49, 30), point(cut, 44, 30)[3], point(cut, 15, 8)),
                         ((0, 0, 0, 0), (0, 0, 0, 0), 2, point(pic, 10, 5)))
        self.assertEqual(pic.crop(10, 5, 20, 25).planes[0], bytes([200]) * 200)
        self.assertEqual(Picture.plain(3, 2, (1, 2, 3, 0)).box(), None)
        self.assertEqual(point(pic.enlarged(3), 31, 17), point(pic, 10, 5))

    def test_cut_out_by_transparency(self):
        pic = painted(64, 48, (16, 8, 40, 40), ground=(30, 200, 30))
        self.assertTrue(grafiken.cut_out(pic))
        self.assertEqual(pic.box(), (16, 8, 40, 40))  # der Schleier (Deckkraft 2) ist weg
        self.assertEqual(point(pic, 20, 20), (200, 60, 40, 255))
        self.assertEqual(point(pic, 2, 2), (0, 0, 0, 0))
        self.assertEqual(point(pic, 14, 20), (200, 60, 40, 0))  # kein grüner Saum beim Verkleinern

    def test_cut_out_by_color(self):
        for ground in ((0, 255, 0), (250, 4, 251)):
            pic = painted(64, 48, (16, 8, 40, 40), ground=ground, alpha=255)
            pic.planes[3] = b"\xff" * len(pic.planes[3])
            half = bytearray(pic.planes[0]), bytearray(pic.planes[1]), bytearray(pic.planes[2])
            for plane, c, g in zip(half, (200, 60, 40), ground):  # weicher Rand: halb Motiv, halb Hintergrund
                for y in range(8, 40):
                    plane[y * 64 + 15] = (c + g) // 2
            pic.planes[:3] = [bytes(p) for p in half]
            self.assertTrue(grafiken.cut_out(pic))
            self.assertEqual((point(pic, 2, 2)[3], point(pic, 20, 20)), (0, (200, 60, 40, 255)))
            *color, alpha = point(pic, 15, 20)
            self.assertLess(max(abs(alpha - 128), *(abs(a - b) for a, b in zip(color, (200, 60, 40)))), 6)  # kein Saum
        self.assertFalse(grafiken.cut_out(Picture(23, 17, self.noise().planes[:3] + [b"\xff" * 391])))
        wood = Picture.plain(60, 50, (255, 0, 255, 255))
        wood.paste(Picture.plain(60, 35, (20, 60, 20, 255)), 0, 15)
        self.assertTrue(grafiken.cut_out(wood, layer=True))  # nur oben Hintergrund, sonst Motiv bis an den Rand
        self.assertEqual([point(wood, 30, y)[3] for y in (5, 40)], [0, 255])

    def test_stray_dot_does_not_widen_the_frame(self):
        """Ein falscher Bildpunkt im Eck machte alle Haltungen einer Figur viel zu groß."""
        pic = painted(200, 150, (20, 30, 90, 100), alpha=0)
        alpha = bytearray(pic.planes[3])
        alpha[-1] = 40
        pic.planes[3] = bytes(alpha)
        self.assertEqual(pic.box(), (20, 30, 90, 100))
        for y in range(5, 10):  # ein kleiner Funke gehört dagegen zum Motiv
            alpha[y * 200 + 150:y * 200 + 155] = b"\xff" * 5
        pic.planes[3] = bytes(alpha)
        self.assertEqual(pic.box(), (20, 5, 155, 100))
        self.assertIsNone(Picture.plain(9, 9, (1, 2, 3, 0)).box())

    def test_seamless_edges_meet(self):
        wave = [round(100 + 40 * math.sin(v / 21)) for v in range(200)]
        pic = Picture(200, 200, [bytes(wave * 200), bytes(v for v in wave for _ in range(200)), bytes(40000),
                                 b"\xff" * 40000])
        for across, down in ((True, True), (True, False), (False, True)):
            with self.subTest(across=across, down=down):
                done = grafiken.seamless(pic, across, down)
                w, h = 176 if across else 200, 176 if down else 200
                self.assertEqual((done.w, done.h), (w, h))
                for i in range(0, 176, 5):
                    jumps = [abs(point(done, 0, i)[c] - point(done, w - 1, i)[c]) for c in (0, 1) if across]
                    jumps += [abs(point(done, i, 0)[c] - point(done, i, h - 1)[c]) for c in (0, 1) if down]
                    self.assertLess(max(jumps), 12)
                self.assertLess(max(abs(a - b) for a, b in zip(point(done, 100, 90), (wave[100], wave[90]))), 4)

    def test_seam_is_the_cheapest_way(self):
        costs = [[(x * 7 + y * 5 + x * y * 3) % 11 for x in range(5)] for y in range(6)]
        ways = [way for way in itertools.product(range(5), repeat=6)
                if all(abs(a - b) < 2 for a, b in zip(way, way[1:]))]

        def price(way):
            return sum(row[x] for row, x in zip(costs, way))

        self.assertEqual(price(grafiken._path(costs)), min(map(price, ways)))
        for start in range(5):  # Texturen: sonst passt die Ecke nicht
            closed = [way for way in ways if abs(way[0] - start) < 2 and abs(way[-1] - start) < 2]
            self.assertEqual(price(grafiken._path(costs, start)), min(map(price, closed)))

    def test_endless_light_does_not_jump(self):
        """Ein Abendhimmel, rechts dunkler als links, war im fertigen Spiel bei jeder Wiederholung zu sehen."""
        light = [bytes(200 - x // 10 if y < 200 else (x * 89 + y * 53) % 200 for y in range(300) for x in range(500))]
        pic = Picture(500, 300, light * 3 + [b"\xff" * 150_000])
        wide = grafiken.seamless(pic, down=False)
        self.assertEqual((wide.w, wide.h), (440, 300))
        sky = wide.planes[0][100 * 440:101 * 440]
        self.assertLess(max(sky) - min(sky), 8)
        self.assertLess(abs(sky[220] - 178), 4)  # in der Mitte bleibt es, wie es war
        tall = grafiken.seamless(pic.turned(), across=False)
        self.assertEqual((tall.w, tall.h, tall.planes), (300, 440, wide.turned().planes))

    def test_endless_seam_goes_around_things(self):
        """Überblendet stand am Rand ein halb durchsichtiger Baum."""
        pic = Picture.plain(500, 200, (90, 160, 220, 255))
        pic.paste(Picture.plain(14, 120, (60, 40, 20, 255)), 2, 60)  # steht nur am linken Rand
        wide = grafiken.seamless(pic, down=False)
        self.assertEqual({point(wide, x, 120)[0] for x in range(wide.w)}, {90})  # weiter rechts ist Platz: ganz weg

    def test_changed_texture_fits_the_old_one(self):
        base, new = Picture.plain(100, 100, (20, 30, 40, 255)), Picture.plain(100, 100, (60, 90, 120, 255))
        spot = painted(20, 20, (0, 0, 20, 20), (200, 0, 0))
        new.paste(spot, 40, 40)
        pic = grafiken.inlay(base, new)
        self.assertEqual([point(pic, x, y)[:3] for x, y in ((0, 50), (99, 3), (50, 99))], [(20, 30, 40)] * 3)
        self.assertLess(max(abs(a - b) for a, b in zip(point(pic, 20, 20), (20, 30, 40))), 3)  # nicht mehr heller
        self.assertLess(point(pic, 50, 50)[1], 5)  # der Fleck ist da


class Painter:
    """Bildmodell-Ersatz: malt je Auftrag ein Rechteck und merkt sich, was verlangt war."""

    def __init__(self, *boxes, stop_after=99, fail=None):
        self.boxes, self.calls, self.stop_after, self.fail = boxes, [], stop_after, fail

    def __call__(self, text, w, h, refs):
        if len(self.calls) >= self.stop_after:
            raise self.fail or sdcpp.Cancelled("Abgebrochen.")
        box = self.boxes[len(self.calls) % len(self.boxes)]
        self.calls.append((text, w, h, refs))
        return painted(w, h, box).png()


class Paint(Folder):
    def paint(self, painter, *items, style="flat", transparent=True):
        self.list, self.steps = self.orders(*items), []
        failure = grafiken.paint(self.list, style, painter, transparent,
                                 lambda i, o: self.steps.append((i, o.target.name)))
        self.assertEqual(list((self.dir / "temp").iterdir()), [])  # aufgeräumt
        return failure

    def picture(self, name) -> Picture:
        return Picture.read((self.dir / name).read_bytes())

    def test_files_and_sizes(self):
        painter = Painter((200, 100, 700, 1100), (0, 0, 1024, 1024), (0, 0, 1216, 832))
        self.assertIsNone(self.paint(painter, self.order("neu/held.png", format="hochformat", kante=200),
                                     self.order("boden.png", "textur", kante=64),
                                     self.order("himmel.jpg", "bild", format="querformat")))
        self.assertEqual([o.result for o in self.list], [(101, 200), (64, 64), (1216, 832)])
        self.assertEqual(self.steps, [(0, "held.png"), (1, "boden.png"), (2, "himmel.jpg")])
        held = self.picture("neu/held.png")
        self.assertLess(point(held, 0, 0)[3], 20)
        self.assertEqual(point(held, 50, 100)[3], 255)
        self.assertEqual(images.size(self.dir / "himmel.jpg"), (1216, 832))

    def test_poses_share_the_same_frame(self):
        """Läuft die Figur, springt sie sonst bei jedem Bild in Größe und Lage."""
        seen = []

        def painter(_text, w, h, refs):
            """Erst eine hohe Figur; die nächsten Haltungen: wie die Vorlage, dann mit einem Arm weit nach rechts."""
            seen.append((w, h))
            if not refs:
                return painted(w, h, (300, 300, 500, 1100)).png()
            x0, y0, x1, y1 = solid(Picture.read(refs[0]))
            self.assertGreater(min(x0, y0, w - x1, h - y1), 140)  # Platz ringsum
            return painted(w, h, (x0, y0, x1 + 90 * (len(seen) == 3), y1)).png()

        self.assertIsNone(self.paint(painter, self.order("a.png", format="hochformat", kante=400),
                                     self.order("b.png", vorlage="a.png"), self.order("c.png", vorlage="a.png")))
        self.assertEqual(seen, [(832, 1216), (1024, 1024), (1024, 1024)])
        a, b, c = (self.boxed(n) for n in ("a.png", "b.png", "c.png"))
        self.assertEqual((a[0], a[0]), (b[0], c[0]))  # gleich große Dateien …
        for other in (b, c):
            self.assertLessEqual(max(abs(a[1][k] - other[1][k]) for k in (0, 1, 3)), 2)  # … mit gleich großer Figur
        self.assertGreater(c[1][2], a[1][2] + 30)
        self.assertLessEqual(abs(a[1][0] - (a[0][0] - a[1][2])), 2)  # mittig, also auch gespiegelt am selben Ort
        self.assertAlmostEqual(a[1][3] - a[1][1], 396, delta=3)  # kante gilt für die Figur, nicht für den Platz daneben
        self.assertIn("denselben Ausschnitt", grafiken.report(self.list, None, True))

    def boxed(self, name: str) -> tuple:
        pic = self.picture(name)
        return (pic.w, pic.h), solid(pic)

    def test_lying_figure_tells_the_gap_below(self):
        """Das Modell malt sie in die Mitte; sonst schwebte sie im Spiel über dem Boden."""
        painter = Painter((300, 100, 500, 1100), (152, 440, 872, 584))
        self.paint(painter, self.order("steht.png", format="hochformat"), self.order("liegt.png", vorlage="steht.png"))
        text = grafiken.report(self.list, None, True)
        free = int(re.search(r"liegt\.png .*unter der Figur sind (\d+) Pixel frei", text)[1])
        (_w, h), box = self.boxed("liegt.png")
        self.assertAlmostEqual(h - box[3], free, delta=4)
        self.assertGreater(free, 150)
        self.assertNotRegex(text, r"steht\.png – .*frei")

    def test_wider_pose_of_a_file_tells_its_scale(self):
        """Ein Schiff legt sich in die Kurve: breiter als die Vorlage, aber nicht kleiner."""
        (self.dir / "schiff.png").write_bytes(painted(200, 400, (4, 4, 196, 396), alpha=0).png())

        def painter(_text, w, h, refs):
            x0, y0, x1, y1 = solid(Picture.read(refs[0]))
            return painted(w, h, (x0 - 170, y0, x1 + 100, y1)).png()

        self.assertIsNone(self.paint(painter, self.order("links.png", vorlage="schiff.png"),
                                     self.order("links2.png", vorlage="schiff.png")))
        wide, high = self.list[0].scale
        self.assertAlmostEqual(high, 1, delta=0.02)
        self.assertEqual(self.list[1].result, self.list[0].result)
        size, box = self.boxed("links.png")
        self.assertAlmostEqual(size[0] / 200, wide * size[1] / 400, delta=0.02)
        self.assertAlmostEqual(box[3] - box[1], 392 * size[1] / 400, delta=3)
        self.assertRegex(grafiken.report(self.list, None, True), r"Vorlage bei 1,9\d-facher|Vorlage bei 1\.9\d-facher")

    def test_held_weapon_stays_at_the_edge(self):
        weapon = painted(300, 200, (4, 60, 296, 196), alpha=0)
        for y in range(60, 196):  # oben schmal, unten breit abgeschnitten
            gap = y * 300 + 4, y * 300 + 4 + (196 - y)
            weapon.planes[3] = weapon.planes[3][:gap[0]] + bytes(gap[1] - gap[0]) + weapon.planes[3][gap[1]:]
            weapon.planes[3] = weapon.planes[3][:y * 300 + 160 + (y - 60)] + bytes(140 - (y - 60)) + weapon.planes[3][
                (y + 1) * 300:]
        (self.dir / "waffe.png").write_bytes(weapon.png())
        refs = self.paint_refs(self.order("schuss.png", vorlage="waffe.png"))
        self.assertEqual((refs.w, refs.h, solid(refs)[3]), (1216, 832, 832))
        (self.dir / "kiste.png").write_bytes(painted(200, 200, (4, 4, 196, 196), alpha=0).png())
        refs = self.paint_refs(self.order("offen.png", vorlage="kiste.png"))  # ringsum gerade: kein Anschnitt
        self.assertEqual((refs.w, refs.h), (1024, 1024))
        self.assertGreater(min(solid(refs)[:2]), 140)

    def test_models_without_transparency_get_the_same_plain_ground(self):
        (self.dir / "held.png").write_bytes(painted(60, 90, (4, 4, 56, 86), alpha=0).png())
        for text, color in (("running", (0, 255, 0)), ("holding a green leaf", (255, 0, 255))):
            order = self.order("held2.png", vorlage="held.png", beschreibung=text)
            refs = self.paint_refs(order, transparent=False)
            self.assertEqual([point(refs, *at) for at in ((0, 0), (1023, 500))], [(*color, 255)] * 2)
            self.assertEqual(point(self.picture("held2.png"), 0, 0)[3], 0)  # beim Speichern wieder weg

    def paint_refs(self, order: dict, **how) -> Picture:
        found = []
        self.paint(lambda _t, w, h, refs: found.append(refs[0]) or refs[0], order, **how)
        return Picture.read(found[0])

    def test_pose_of_a_file_keeps_its_size(self):
        (self.dir / "held.png").write_bytes(painted(60, 90, (4, 4, 56, 86), alpha=0).png())
        seen = []

        def painter(_text, w, h, refs):
            ref = Picture.read(refs[0])
            seen.append((w, h, ref.w, ref.h, ref.box()))
            return refs[0]

        self.assertIsNone(self.paint(painter, self.order("held2.png", vorlage="held.png")))
        w, h, rw, rh, box = seen[0]
        self.assertEqual((w, h), (rw, rh))
        self.assertGreater(box[3] - box[1], 600)  # auch kleine Vorlagen kommen groß an
        self.assertLessEqual(max(abs(a - b) for a, b in zip(self.list[0].result, (60, 90))), 1)
        self.assertLessEqual(max(abs(a - b) for a, b in zip(self.boxed("held2.png")[1], (4, 4, 56, 86))), 1)

    def test_what_is_done_stays_after_a_stop(self):
        painter = Painter((100, 100, 900, 900), stop_after=2)
        failure = self.paint(painter, self.order("a.png"), self.order("b.png", vorlage="a.png"),
                             self.order("c.png", vorlage="a.png"), self.order("d.png"))
        self.assertIsInstance(failure, sdcpp.Cancelled)
        self.assertEqual([bool(o.result) for o in self.list], [True, True, False, False])
        self.assertEqual(sorted(p.name for p in self.dir.glob("*.png")), ["a.png", "b.png"])

    def test_error_while_saving_is_reported(self):
        with mock.patch.object(images, "convert", side_effect=ValueError("kein Platz")):
            self.assertEqual(str(self.paint(Painter((9, 9, 99, 99)), self.order())), "kein Platz")
        self.assertIsNone(self.list[0].result)

    def test_cut_off_subjects_are_named(self):
        """Ragt ein Motiv über das Bild hinaus (Feuerstrahl, Waffe in der Hand), weiß es das Sprachmodell."""
        self.paint(Painter((300, 300, 500, 1216), (0, 200, 400, 900), (200, 200, 600, 900)),
                   *(self.order(f"{n}.png", format="hochformat") for n in "abc"))
        self.assertEqual([o.cut for o in self.list], [("unten",), ("links",), ()])
        text = grafiken.report(self.list, None, True)
        self.assertRegex(text, r"1\. a\.png – \d+ × 512 Pixel, unten angeschnitten\n")
        self.assertRegex(text, r"3\. c\.png – \d+ × 512 Pixel\n")

    def test_endless_picture(self):
        self.paint(Painter((0, 0, 600, 832)), self.order("berge.png", "bild", format="querformat", endlos="waagerecht"))
        self.assertEqual(self.list[0].result, (1071, 832))
        pic = self.picture("berge.png")
        self.assertLess(abs(point(pic, 0, 400)[3] - point(pic, 1070, 400)[3]), 24)  # der Anfang des Übergangs
        self.assertEqual([point(pic, x, 400)[3] for x in (300, 800)], [255, 0])  # durchsichtiger Himmel bleibt es
        text = grafiken.report(self.list, None, True)
        self.assertIn("1071 × 832 Pixel, waagerecht endlos, stellenweise durchsichtig", text)
        self.assertIn("in einer Schleife", text)  # sonst zeichnen Modelle es zu selten nebeneinander …
        self.assertIn("auf ganze Pixel", text)  # … und mit feinen Linien dazwischen

    def test_strip_of_ground(self):
        painter = Painter((0, 400, 1216, 700), (0, 400, 1216, 832))
        self.paint(painter, self.order("g.png", "textur", "soil, grass along the top edge"), style="flat, red knight")
        self.assertEqual(self.list[0].result, (1071, 300))  # nichts Leeres darüber und darunter
        self.assertEqual({point(self.picture("g.png"), x, 20)[3] for x in range(0, 1071, 90)}, {255})
        self.assertIn("waagerecht endlos, Boden von der Seite", grafiken.report(self.list, None, True))
        self.assertIn("red knight", painter.calls[0][0])
        self.list[0].result = None
        grafiken.paint(self.list, "flat, red knight", painter, True, earlier={"knight"})
        self.assertNotIn("knight", painter.calls[1][0])

    def test_background_that_cannot_be_removed(self):
        noise = bytes((i * 7919 + i * i * 31) % 256 for i in range(64 * 64))
        png = Picture(64, 64, [noise, noise[::-1], noise, b"\xff" * 4096]).png()
        self.assertIsNone(self.paint(lambda *a: png, self.order()))
        self.assertIn("nicht entfernen", grafiken.report(self.list, None, True))

    def test_overview_and_report(self):
        self.paint(Painter((100, 100, 900, 900), stop_after=11, fail=RuntimeError("Engine weg")),
                   *[self.order(f"{i}.png", kante=64) for i in range(12)])
        sheet = Picture.read(grafiken.sheet(self.list, self.dir / "blatt.png").read_bytes())
        self.assertEqual((sheet.w, sheet.h), (1212, 912))  # elf Bilder: vier Spalten, drei Zeilen
        self.assertEqual(point(sheet, 5, 5), grafiken.GROUND)
        text = grafiken.report(self.list, RuntimeError("Engine weg"), True)
        self.assertIn("11 von 12", text)
        self.assertIn("12. 11.png – nicht gemalt", text)
        self.assertIn("Engine weg", text)
        self.assertNotIn("Übersicht", grafiken.report(self.list, None, False))
        self.assertIsNone(grafiken.sheet(self.orders(self.order()), self.dir / "leer.png"))

    def test_numbers_are_readable(self):
        shape = {0: "### #.# #.# #.# ###", 1: ".#. ##. .#. .#. ###", 4: "#.# #.# ### ..# ..#", 7: "### ..# ..# .#. .#."}
        for digit, rows in shape.items():
            pic = grafiken._label(digit, 1)
            got = ["".join("#" if point(pic, x + 1, y + 1)[0] else "." for x in range(3)) for y in range(5)]
            self.assertEqual(" ".join(got), rows)
        self.assertEqual(grafiken._label(12).w, 36)


class Tool(Folder):
    def agent(self, answer="yes", **kw):
        self.asked, self.given = [], []

        def paint(orders, style, ok, backup):
            self.given.append((orders, style))
            if not ok("Grafiken erstellen?", "eine"):
                return "Vom Nutzer abgelehnt.", None, []
            backup(*(o.target for o in orders))
            return "1 von 1 Grafiken", self.dir / "blatt.png", [{"name": "a.png"}]

        a = agent.Agent(lambda title, _text: self.asked.append(title) or answer, files=True, workspace=str(self.dir),
                        paint=True, **kw)
        a.graphics_fn = paint
        return a

    def test_only_with_files_and_an_image_model(self):
        names = lambda **kw: {t["function"]["name"] for t in agent.Agent(lambda *a: "no", **kw).tools}  # noqa: E731
        ws = {"workspace": str(self.dir)}
        self.assertIn("grafiken_erstellen", names(files=True, paint=True, **ws))
        for kw in ({"files": True}, {"paint": True}, {"files": True, "paint": True, "groups": {"media": False}}):
            self.assertNotIn("grafiken_erstellen", names(**kw, **ws))
        self.assertIn("grafiken_erstellen", self.agent().system_prompt())

    def test_pictures_and_cards_follow_the_result(self):
        a, events, stop = self.agent(vision=True), [], threading.Event()
        call = {"name": "grafiken_erstellen", "arguments": json.dumps({"stil": "flat", "grafiken": [self.order()]})}
        turns = iter([("", [{"id": "c1", "type": "function", "function": call}], ""), ("Fertig.", [], "")])
        messages = [{"role": "user", "content": "Mal etwas."}]
        with mock.patch.object(agent, "chat_turn", side_effect=lambda *x: next(turns)):
            agent.run_conversation("http://x", messages, {}, a, stop, lambda *e: events.append(e))
        self.assertEqual(messages[2]["_image_files"], [str(self.dir / "blatt.png")])
        self.assertEqual(messages[2]["_made"], [{"name": "a.png"}])
        kinds = [k for k, _ in events]
        self.assertLess(kinds.index("tool_result"), kinds.index("made"))  # Kärtchen stehen unter dem Werkzeug
        self.assertEqual((self.asked, self.given[0][1]), (["Grafiken erstellen?"], "flat"))
        self.assertEqual([e["pfad"] for e in a.checkpoint.entries], [str(self.dir / "a.png")])

    def test_refused(self):
        a = self.agent("no")
        self.assertEqual(a.execute("grafiken_erstellen", json.dumps({"stil": "", "grafiken": [self.order()]})),
                         "Vom Nutzer abgelehnt.")
        self.assertEqual(a.pop_made(), [])
        self.assertEqual(a.checkpoint.entries, [])

    def test_header(self):
        def detail(*items):
            return werkzeugtexte.describe_call("grafiken_erstellen", json.dumps({"grafiken": items}))[2]

        self.assertEqual(detail(self.order("grafik/held.png")), "grafik/held.png")
        self.assertRegex(detail(self.order("a.png"), self.order("b.png")), r"^2 \w+$")
        self.assertRegex(detail(self.order("a.png", haltungen=["x", "y"])), r"^3 \w+$")
        self.assertRegex(detail("kaputt"), r"^1 \w+$")


def gui_worker():
    """Der ganze Ablauf in der App mit nachgestelltem Sprach- und Bildmodell."""
    import tkinter as tk
    import antwort
    import context
    import dialogs
    import monhip
    import plattform
    import rechenstand

    root = tk.Tk()
    errors, report, log, sent = [], {}, [], []
    root.report_callback_exception = lambda *args: errors.append(repr(args[1]))
    app = monhip.App(root)
    root.geometry("1100x760")
    app.notify_done = lambda *a, **k: None
    dialogs.askyesno = lambda *a, **k: True
    plattform.recycle = shutil.rmtree  # „Rückgängig“ nie in den echten Papierkorb

    def ask_confirm(title, text, release=False):
        log.append("frage")
        report.setdefault("asked", [title, text])
        return "yes"

    app.ask_confirm = ask_confirm

    llm, running = app.server, [True]
    llm.is_running = llm.uses_gpu = lambda: running[0]
    llm.model, llm.vision, llm.n_ctx, llm.port = Path("Test.gguf"), True, 32768, 1
    llm.last = {"model": llm.model}

    def stop():
        log.append("llm.stop")
        running[0] = False

    def restart(_cancel, _last):
        time.sleep(0.2)
        log.append("llm.restart")
        running[0], llm.port = True, llm.port + 1

    def generate(text, w, h, count, seed, stop, on_progress=None, refs=None):
        log.append("malen")
        report["prompt"] = text
        if on_progress:
            on_progress(1, 8, None)
        while "endless" in text:
            if stop.wait(0.02):
                raise sdcpp.Cancelled("Abgebrochen.")
        return [painted(w, h, (w // 4, h // 8, 3 * w // 4, 7 * h // 8)).png()]

    llm.stop, llm.restart = stop, restart
    painter = app.images.server
    painter.ready_for = lambda key: False
    painter.start = lambda key, stop: log.append("bild.start")
    painter.stop = lambda: log.append("bild.stop")
    painter.generate = generate
    sdcpp.ready, sdcpp.free_vram_mib, sdcpp.need_vram_mib = (lambda key: True), (lambda: 1000), (lambda key: 12000)
    rechenstand.save = lambda server, chat, tokens: log.append("sichern") or 1
    rechenstand.restore = lambda server, chat: log.append("holen") or 1
    context.measure = lambda *a, **k: (500, [])
    antwort.chat_turn = lambda *a, **k: ("", [], "")

    def order(name, text="a knight", **kw):
        return {"datei": f"grafik/{name}", "art": "freigestellt", "beschreibung": text, **kw}

    def calling(*items):
        call = {"name": "grafiken_erstellen",
                "arguments": json.dumps({"stil": "flat, brave knight", "grafiken": items})}
        return "", [{"id": f"c{len(sent)}", "type": "function", "function": call}], ""

    def chat_turn(url, messages, _params, _tools, _stop, on_event):
        sent.append((url, [len(m.get("_image_files") or []) for m in messages]))
        on_event("usage", 5000)
        out = next(turns)()
        if out[0]:
            on_event("content", out[0])
        return out

    turns = iter([lambda: calling(order("a.png", kante=64), order("b.png", vorlage="grafik/a.png"),
                                  order("wand.png", art="textur", kante=64)),
                  lambda: ("Fertig.", [], ""), lambda: calling(order("c.png", "an endless road"))])
    agent.chat_turn = chat_turn

    def wait(ok):
        for _ in range(300):
            if ok():
                return
            yield
        errors.append("dauert zu lange")

    def cards():
        return [(c, files) for c, kind, files in app.view.bubbles if kind == "files" and c.winfo_exists()]

    def steps():
        folder = Path(os.environ["MONHIP_DATA"]) / "arbeit" / "grafik"
        assert Path(app.ws_var.get()) == folder.parent, app.ws_var.get()  # nie in den echten Arbeitsordner
        app.input.insert("1.0", "Mach ein Spiel")
        app._send_or_stop()
        yield from wait(lambda: app.busy)
        yield from wait(lambda: not app.busy)
        report["order"], tool = [x for x in log], app.history[2]
        report["files"] = {p.name: images.size(p) for p in sorted(folder.glob("*"))}
        report["tool"] = [tool["content"].splitlines()[0], len(tool["_images"]), [m["name"] for m in tool["_made"]]]
        report["urls"] = [url.rsplit(":", 1)[1] for url, _ in sent]
        report["seen"] = sent[1][1][-1]
        shown = cards()
        report["cards"] = [[f["name"] for f in files] for _, files in shown]
        report["thumbs"] = all(Path(f["thumb"]).is_file() and Path(f["path"]).samefile(folder / f["name"])
                               for _, files in shown for f in files)  # GitHubs Temp-Ordner: RUNNER~1 und runneradmin
        report["left"] = min(shown[0][0].coords(i)[0] for i in shown[0][0].find_all()) < 20
        report["status"] = [app.status_var.get(), app.images.busy, bool(app.kv_var.get())]
        app._render_history()
        yield
        report["again"] = [[f["name"] for f in files] for _, files in cards()]
        app._undo_fn(app.history[-1])()
        yield from wait(lambda: app.history[-1].get("_checkpoint_undone"))
        report["undone"] = folder.exists()

        log.clear()
        app.input.insert("1.0", "Noch eins")
        app._send_or_stop()
        yield from wait(lambda: "malen" in log)
        pressed = time.monotonic()
        app._send_or_stop()
        yield from wait(lambda: not app.busy)
        report["stop"] = [time.monotonic() - pressed < 1.5, app.history[-1]["content"]]
        yield from wait(lambda: "holen" in log)
        report["back"] = [[x for x in log if x != "frage"], llm.is_running(), (folder / "c.png").exists()]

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
class InTheChat(unittest.TestCase):
    def test_models_take_turns(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as data:
            (Path(data) / "config.json").write_text(json.dumps({
                "ui_language": "de", "agent_enabled": True, "agent_workspace": str(Path(data) / "arbeit")}),
                encoding="utf-8")
            result = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--gui-worker"], text=True,
                                    capture_output=True, timeout=90, encoding="utf-8",
                                    env={**os.environ, "MONHIP_DATA": data, "PYTHONDONTWRITEBYTECODE": "1",
                                         "PYTHONIOENCODING": "utf-8"})
        lines = [ln for ln in result.stdout.splitlines() if ln.startswith("REPORT ")]
        self.assertTrue(lines, result.stdout + result.stderr)
        report = json.loads(lines[-1][7:])
        self.assertEqual(report["errors"], [], result.stderr)
        swap = ["sichern", "llm.stop", "bild.start", "malen", "bild.stop", "llm.restart", "holen"]
        self.assertEqual(report["order"], ["frage", *swap[:3], "malen", "malen", *swap[3:]])
        self.assertEqual(report["asked"][0], "Grafiken erstellen?")
        for part in ("3 Grafiken", "wieder geladen", "Stil: flat", "b.png", "a knight"):
            self.assertIn(part, report["asked"][1])
        self.assertEqual(sorted(report["files"]), ["a.png", "b.png", "wand.png"])
        self.assertEqual(report["files"]["a.png"], report["files"]["b.png"])
        self.assertEqual(report["tool"], ["3 von 3 Grafiken gemalt und gespeichert:", 1,
                                          ["a.png", "b.png", "wand.png"]])
        self.assertEqual((report["urls"], report["seen"]), (["1", "2"], 1))  # danach auf dem neu gestarteten Server
        self.assertEqual(report["cards"], [["a.png", "b.png", "wand.png"]])
        self.assertEqual((report["again"], report["thumbs"], report["left"]), (report["cards"], True, True))
        self.assertIn("Test", report["status"][0])
        self.assertEqual(report["status"][1:], [False, True])
        self.assertFalse(report["undone"])  # „Rückgängig“ entfernt auch den neuen Ordner
        self.assertEqual(report["stop"], [True, agent.STOPPED])
        self.assertEqual(report["back"], [swap, True, False])
        self.assertIn("an endless road. Style: flat. ", report["prompt"])  # ohne die Figur der ersten Bestellung


if __name__ == "__main__":
    if sys.argv[1:] == ["--gui-worker"]:
        gui_worker()
    else:
        unittest.main()
