"""Bild der Seite, Maus und Tastatur im Browser der Seitenleiste (läuft im Browser-Prozess, browser_host.py): unter
Windows in Firefox, unter Linux über GTK. Wirkt auch in einem verdeckten oder minimierten Fenster und lässt Mauszeiger
und Fokus des Nutzers in Ruhe."""

import sys
import threading
import time

WAIT = 20     # Sekunden, die ein Bild oder eine Eingabe höchstens dauern darf
PRESS = 0.05  # so lange bleibt eine Taste unten: Spiele fragen sie oft nur einmal je Bild ab
NOTCH = 100   # Pixel je Raste des Mausrads
CHUNK = 100   # so viele Zeichen Text auf einmal

# Taste (Name aus steuerung.parse) → key und code im Browser, Name unter GTK
KEYS = {"enter": ("Enter", "Enter", "Return"), "esc": ("Escape", "Escape", "Escape"), "tab": ("Tab", "Tab", "Tab"),
        "space": (" ", "Space", "space"), "backspace": ("Backspace", "Backspace", "BackSpace"),
        "delete": ("Delete", "Delete", "Delete"), "insert": ("Insert", "Insert", "Insert"),
        "home": ("Home", "Home", "Home"), "end": ("End", "End", "End"), "pageup": ("PageUp", "PageUp", "Page_Up"),
        "pagedown": ("PageDown", "PageDown", "Page_Down"), "left": ("ArrowLeft", "ArrowLeft", "Left"),
        "up": ("ArrowUp", "ArrowUp", "Up"), "right": ("ArrowRight", "ArrowRight", "Right"),
        "down": ("ArrowDown", "ArrowDown", "Down"), "shift": ("Shift", "ShiftLeft", "Shift_L"),
        "ctrl": ("Control", "ControlLeft", "Control_L"), "alt": ("Alt", "AltLeft", "Alt_L"),
        "capslock": ("CapsLock", "CapsLock", "Caps_Lock"), "+": ("+", "Equal", "plus"), "-": ("-", "Minus", "minus"),
        ",": (",", "Comma", "comma"), ".": (".", "Period", "period"),
        **{f"f{n}": (f"F{n}", f"F{n}", f"F{n}") for n in range(1, 25)},
        **{c: (c, f"Key{c.upper()}", c) for c in "abcdefghijklmnopqrstuvwxyz"},
        **{c: (c, f"Digit{c}", c) for c in "0123456789"}}


def hand(win):
    return Firefox(win) if sys.platform == "win32" else Gtk(win)


class Firefox:
    """Windows: Firefox erzeugt die Ereignisse selbst (browser_firefox.Page)."""
    BUTTONS = {"left": (0, 1), "middle": (1, 4), "right": (2, 2)}  # Nummer und Bit im Browser

    def __init__(self, win):
        self.win = win

    def picture(self, path: str, width: float, height: float, full: bool):
        """Der sichtbare Teil oder die ganze Seite bis zu dieser Höhe."""
        self.win.do("picture", path, [0, 0, width, height] if full else None)

    def click(self, x: float, y: float, button: str, count: int):
        number, bit = self.BUTTONS[button]
        self.win.mouse(x, y, ("mousemove", 0, 0, 0))
        for n in range(1, count + 1):
            self.win.mouse(x, y, ("mousedown", number, bit, n))
            time.sleep(PRESS)
            self.win.mouse(x, y, ("mouseup", number, 0, n), *[("contextmenu", 2, 0, 1)] * (button == "right"))

    def scroll(self, x: float, y: float, notches: int):
        self.win.mouse(x, y, ("wheel", notches * NOTCH))

    @staticmethod
    def _key(name: str, held, char: str = "") -> dict:
        """held: Umschalttasten, die mit dieser Taste unten sind; char: das Zeichen, wenn es keine eigene Taste ist"""
        key, code, _gtk = KEYS.get(name, (char, "", ""))
        if char:
            key = char
        elif "shift" in held and len(key) == 1:
            key = key.upper()
        return {"key": key, "code": code, "printable": name not in KEYS or len(KEYS[name][0]) == 1,
                "location": int(code.endswith("Left") and key != "ArrowLeft"),
                **{f"{other}Key": True for other in ("shift", "ctrl", "alt") if other in held}}

    def keys(self, names: list[str], down: bool):
        """Tasten zusammen drücken (down) bzw. wieder loslassen."""
        held, events = set() if down else set(names), []
        for name in names if down else reversed(names):
            held = held | {name} if down else held - {name}
            events.append(("keydown" if down else "keyup", self._key(name, held)))
        self.win.keys(events)

    def text(self, text: str):
        special = {"\n": "enter", "\t": "tab"}
        for start in range(0, len(text), CHUNK):
            keys = [self._key(special.get(char, char.lower()), {"shift"} if char != char.lower() else (),
                              "" if char in special else char) for char in text[start:start + CHUNK]]
            self.win.keys([(kind, key) for key in keys for kind in ("keydown", "keyup")])

    def focus(self):
        self.win.do("focus")

    def find(self):
        """Das Suchfeld von Firefox, wie wenn der Nutzer auf der Seite Strg+F drückt."""
        self.win.do("find")

    def answer(self, agree: bool, text: str = ""):
        """Ein Meldungsfenster der Seite mit OK oder Abbrechen schließen; text: Eingabe bei einer Frage danach."""
        self.win.answer(agree, text)


class Finder:
    """Linux: Strg+F öffnet oben rechts über der Seite ein Suchfeld – Enter geht zur nächsten Stelle, Esc schließt."""

    def __init__(self, view):
        from gi.repository import Gtk, WebKit2
        self.view, self.finder = view, view.get_find_controller()
        self.options = int(WebKit2.FindOptions.CASE_INSENSITIVE | WebKit2.FindOptions.WRAP_AROUND)
        self.entry = Gtk.SearchEntry(width_chars=30, visible=True)
        self.box = Gtk.Popover(relative_to=view, modal=False, position=Gtk.PositionType.BOTTOM)
        self.box.add(self.entry)
        for name, react in (("search-changed", self.search), ("activate", lambda _: self.finder.search_next()),
                            ("next-match", lambda _: self.finder.search_next()),
                            ("previous-match", lambda _: self.finder.search_previous()),
                            ("stop-search", self.close)):
            self.entry.connect(name, react)
        self.finder.connect("found-text", lambda *_: self.mark(True))
        self.finder.connect("failed-to-find-text", lambda *_: self.mark(False))

    def open(self):
        from gi.repository import Gdk
        spot = Gdk.Rectangle()
        spot.x, spot.y, spot.width, spot.height = max(0, self.view.get_allocated_width() - 170), 0, 1, 1
        self.box.set_pointing_to(spot)
        self.box.popup()
        self.entry.grab_focus()  # markiert, was vom letzten Mal dort steht
        self.search(self.entry)

    def search(self, entry):
        if text := entry.get_text():
            self.finder.search(text, self.options, 10000)
        else:
            self.finder.search_finish()
            self.mark(True)

    def mark(self, found: bool):
        style = self.entry.get_style_context()
        style.remove_class("error") if found else style.add_class("error")

    def close(self, *_):
        self.finder.search_finish()
        self.box.popdown()
        self.view.grab_focus()


class Gtk:
    """Linux: dieselben Ereignisse, die GTK von Maus und Tastatur bekäme"""

    def __init__(self, win):
        self.view, self.finder = win.view, win.finder  # setzt browser_host.hook_gtk

    def _run(self, start):
        """start(finish) im Hauptthread von GTK ausführen und auf finish(error) warten."""
        from gi.repository import GLib
        done, problem = threading.Event(), []

        def finish(error: Exception | None = None):
            problem.append(error)
            done.set()

        def begin():
            try:
                start(finish)
            except Exception as e:  # noqa: BLE001 – wird unten gemeldet
                finish(e)
            return False

        GLib.idle_add(begin)
        if not done.wait(WAIT):
            raise TimeoutError("Die Seite antwortet nicht.")
        if problem[0]:
            raise problem[0]

    def focus(self):
        """Die Seite hat ihr eigenes Fenster."""

    def find(self):
        self._run(lambda finish: finish(self.finder.open()))

    def picture(self, path: str, width: float, height: float, full: bool):
        import cairo
        from gi.repository import WebKit2

        def taken(view, task, finish):
            try:
                shot = view.get_snapshot_finish(task)
                scale = shot.get_device_scale()
                rows = min(shot.get_height(), round(height * view.get_zoom_level() * scale[1]))
                if rows < shot.get_height():  # nur der obere Teil einer langen Seite
                    part = cairo.ImageSurface(cairo.FORMAT_RGB24, shot.get_width(), rows)
                    part.set_device_scale(*scale)
                    context = cairo.Context(part)
                    context.set_source_surface(shot, 0, 0)
                    context.paint()
                    shot = part
                shot.write_to_png(path)
                finish()
            except Exception as e:  # noqa: BLE001
                finish(e)

        region = WebKit2.SnapshotRegion.FULL_DOCUMENT if full else WebKit2.SnapshotRegion.VISIBLE
        self._run(lambda finish: self.view.get_snapshot(region, WebKit2.SnapshotOptions.NONE, None, taken, finish))

    def _send(self, part: str, kind: str, **fields):
        """Ein Ereignis an die Ansicht; part ist sein Feld in Gdk.Event."""
        from gi.repository import Gdk

        def start(finish):
            view, seat = self.view, self.view.get_display().get_default_seat()
            event = Gdk.Event.new(getattr(Gdk.EventType, kind))
            data, device = getattr(event, part), seat.get_keyboard() if part == "key" else seat.get_pointer()
            data.window, data.time = view.get_window(), Gdk.CURRENT_TIME
            if part != "key":
                zoom = view.get_zoom_level()
                fields["x"], fields["y"] = fields["x"] * zoom, fields["y"] * zoom
                data.x_root, data.y_root = view.get_window().get_root_coords(round(fields["x"]), round(fields["y"]))
            for name, value in fields.items():
                setattr(data, name, value)
            event.set_device(device)
            event.set_source_device(device)
            view.event(event)
            finish()

        self._run(start)

    def click(self, x: float, y: float, button: str, count: int):
        from gi.repository import Gdk
        number = {"left": 1, "middle": 2, "right": 3}[button]
        held = getattr(Gdk.ModifierType, f"BUTTON{number}_MASK")
        self._send("motion", "MOTION_NOTIFY", x=x, y=y)
        for _ in range(count):
            self._send("button", "BUTTON_PRESS", x=x, y=y, button=number)
            time.sleep(PRESS)
            self._send("button", "BUTTON_RELEASE", x=x, y=y, button=number, state=held)

    def scroll(self, x: float, y: float, notches: int):
        from gi.repository import Gdk
        direction = Gdk.ScrollDirection.DOWN if notches > 0 else Gdk.ScrollDirection.UP
        for _ in range(round(abs(notches) * NOTCH / 40)):  # WebKitGTK scrollt je Raste 40 Pixel
            self._send("scroll", "SCROLL", x=x, y=y, direction=direction)

    def _key(self, value: int, down: bool, state):
        from gi.repository import Gdk
        found, entries = Gdk.Keymap.get_for_display(self.view.get_display()).get_entries_for_keyval(value)
        place = {"hardware_keycode": entries[0].keycode, "group": entries[0].group} if found and entries else {}
        self._send("key", "KEY_PRESS" if down else "KEY_RELEASE", keyval=value, state=state, **place)

    def keys(self, names: list[str], down: bool):
        from gi.repository import Gdk
        bits = {"shift": Gdk.ModifierType.SHIFT_MASK, "ctrl": Gdk.ModifierType.CONTROL_MASK,
                "alt": Gdk.ModifierType.MOD1_MASK}
        none = Gdk.ModifierType(0)
        for i, name in enumerate(names) if down else reversed(list(enumerate(names))):
            state = none  # die Umschalttasten, die mit dieser Taste unten sind
            for other in names[:i]:
                state |= bits.get(other, none)
            value = Gdk.keyval_from_name(KEYS[name][2])
            self._key(Gdk.keyval_to_upper(value) if "shift" in names[:i] else value, down, state)

    def text(self, text: str):
        from gi.repository import Gdk
        special = {"\n": "Return", "\t": "Tab"}
        for char in text:
            value = Gdk.keyval_from_name(special[char]) if char in special else Gdk.unicode_to_keyval(ord(char))
            state = Gdk.ModifierType.SHIFT_MASK if char != char.lower() else Gdk.ModifierType(0)
            self._key(value, True, state)
            self._key(value, False, state)
