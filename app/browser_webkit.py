"""Der Browser unter Linux und macOS: pywebview mit WebKit, für jeden Tab ein eigenes Fenster. Läuft im Browser-Prozess
(browser_host.py), denn pywebview braucht den Hauptthread, den in Monhip schon Tk hat."""

import itertools
import json
import os
import sys
import threading
import time
import webbrowser
from pathlib import Path
from types import SimpleNamespace

import webview

import browser_bedienung

LOAD_WAIT = 20           # Sekunden, wie in pywebview
open_outside = webbrowser.open


class WebKit:
    def __init__(self, tabs):
        self.tabs = tabs
        webbrowser.open = self.from_link
        try:
            hook_gtk(self)
        except Exception as e:  # noqa: BLE001 – ohne geht es auch: Links öffnen Tabs, nur ohne eigene Skripte
            if tabs.proxy:
                tabs.send(event="direct")
                raise
            tabs.script = ""
            print(f"Browser: {type(e).__name__}: {e}", file=sys.stderr)

    def run(self):
        self.open()
        webview.start(self.tabs.control, private_mode=False, storage_path=self.tabs.options["storage"],
                      gui="gtk" if self.tabs.proxy else None)  # unter KDE nähme pywebview sonst Qt
        if not self.tabs.quitting:
            os._exit(0)  # der Nutzer hat das letzte Fenster geschlossen; control wartet noch auf stdin

    def quit(self):
        for tab in list(self.tabs.all.values()):
            tab.win.destroy()

    def open(self, url: str | None = None, opener=None):
        (w, h), (x, y) = self.tabs.options["size"], self.tabs.options["pos"]
        start = None if url else self.tabs.start_page()
        win = webview.create_window(
            "Monhip – Browser", url or (None if start else "about:blank"), html=start, width=w, height=h, x=x, y=y,
            text_select=True, zoomable=True)  # wie in jedem Browser: markieren, Strg+Mausrad
        tab = self.tabs.add(win, opener)
        win.events.loaded += lambda: self._loaded(tab)
        win.events.closed += lambda: self.tabs.gone(tab)
        return tab

    @staticmethod
    def _loaded(tab):
        url = title = ""
        try:
            url = tab.win.get_current_url() or ""
            title = tab.js("document.title") or ""
        except Exception:  # noqa: BLE001 – ein Ereignis darf den Browser nie beenden
            pass
        tab.loaded(url, title)

    def show(self, tab, before):
        """Das Fenster des gewählten Tabs an dieselbe Stelle, das bisherige weg"""
        if before and before is not tab:
            try:
                x, y, w, h = before.win.x, before.win.y, before.win.width, before.win.height
                tab.win.resize(w, h)
                tab.win.move(x, y)
            except Exception:  # noqa: BLE001 – dann legt es die Oberfläche hin
                pass
        tab.win.show()
        if before and before is not tab:
            before.win.hide()

    def seen(self, _win, _on: bool):
        """Was niemand sieht, zeichnet WebKitGTK von selbst nicht."""

    def acts(self, _seconds: float):
        """Ob ein neues Fenster gewollt war, entscheidet hier from_page."""

    def install(self):
        """Skripte bekommt ein Tab beim Öffnen."""

    def from_page(self, url: str, opener, asked: bool = True):
        """Neues Fenster, das eine Seite öffnen will (Link, window.open), als Tab. asked: Der Nutzer hat geklickt."""
        if url.startswith(("mailto:", "tel:")):
            open_outside(url)
        elif (asked or opener and opener.clicked()) and url.startswith(("http://", "https://")):
            full = len(self.tabs.all) >= self.tabs.options["limit"]
            # eigener Thread: aus dem Hauptthread (GTK) legt pywebview keine weiteren Fenster an
            threading.Thread(target=(opener or self.tabs.find(None)).go if full else self.open,
                             args=(url,) if full else (url, opener), daemon=True).start()

    def from_link(self, url: str, *_args, **_options):
        """Ersetzt webbrowser.open: So öffnet pywebview Links, ohne den Tab zu nennen."""
        self.from_page(url, self.tabs.acting())


def free_path(folder: Path, name: str) -> Path:
    """Gibt es die Datei schon, „name (1).zip“"""
    path = folder / name
    for n in itertools.count(1):
        if not path.exists():
            return path
        path = folder / f"{Path(name).stem} ({n}){Path(name).suffix}"


class ProxyWebKit:
    """Für pywebview anstelle des Moduls WebKit2: Jede Ansicht gehört zu einem Kontext, der nichts speichert und nur
    über den Proxy ins Netz geht."""

    def __init__(self, webkit, port: int):
        self.webkit, self.context = webkit, webkit.WebContext.new_ephemeral()
        self.context.get_website_data_manager().set_network_proxy_settings(
            webkit.NetworkProxyMode.CUSTOM, webkit.NetworkProxySettings.new(f"socks5://127.0.0.1:{port}", None))

    def __getattr__(self, name: str):
        return getattr(self.webkit, name)

    def WebView(self, user_content_manager=None, **_):  # noqa: N802
        if user_content_manager is None:  # pywebview 5: WebView().new_with_user_content_manager(…)
            return SimpleNamespace(new_with_user_content_manager=self.WebView)
        return self.webkit.WebView(web_context=self.context, user_content_manager=user_content_manager)


def hook_gtk(engine: WebKit):
    from webview.platforms import gtk
    from gi.repository import Gdk  # erst danach: pywebview legt die Fassung fest
    tabs, webkit, View = engine.tabs, gtk.webkit, gtk.BrowserView
    build, contexts, watched = View.__init__, [], []
    finish, connect = webkit.WebView.evaluate_javascript_finish, webkit.WebView.connect

    def finish_js(view, task):
        """Ohne Ergebnis, wenn die Seite gerade wechselt (etwa zur Fehlerseite): pywebview 5 wartete sonst für immer."""
        try:
            return finish(view, task)
        except gtk.glib.Error:
            return None

    def evaluate(window, view, code: str):
        """Wie evaluate_js von pywebview, nur ohne eval(): Das verbieten viele Seiten, und dann käme nie ein Ergebnis."""
        done, found = threading.Event(), []

        def finished(_view, task):
            try:
                value = finish_js(view, task)
                found.append(value.to_json(0) if value else None)
            finally:
                done.set()

        def start():
            view.evaluate_javascript(script=code, length=-1, world_name=None, source_uri=None, cancellable=None,
                                     callback=finished)

        if not window.events.loaded.wait(LOAD_WAIT):
            raise TimeoutError("Die Seite lädt nicht.")
        gtk.glib.idle_add(start)
        done.wait()
        return json.loads(found[0]) if found and found[0] else None

    def message_box(self, text):
        """alert() in neueren Fassungen von pywebview, sonst kommt es als script-dialog"""
        tab = tabs.of(self.pywebview_window)
        if not tab or tab.dialog("alert", str(text)) is None:
            show_message(self, text)

    def on_download(_context, job):
        """Ohne das legte WebKitGTK die Datei wortlos in den Ordner „Downloads“, auch wenn das Modell geklickt hat."""
        view = job.get_web_view()
        tab = next((tab for tab in list(tabs.all.values()) if view and tab.win.view is view), None)
        if not tabs.wanted(tab, job.get_request().get_uri() or ""):
            job.cancel()
            return
        file = None

        def decide(_job, name):
            nonlocal file
            from web import file_name
            folder = Path(tabs.options["downloads"])
            folder.mkdir(parents=True, exist_ok=True)
            path = free_path(folder, file_name(name))
            job.set_destination(path.as_uri())
            file = tabs.save(str(path), lambda: gtk.glib.idle_add(lambda: job.cancel()))
            return True

        def update(state: str, problem: str = ""):
            if file:
                answer = job.get_response()
                total = answer.get_content_length() if answer else 0
                file.update(state, job.get_received_data_length(), total, problem)

        def on_failed(_job, error):
            code = getattr(error, "code", 0)
            update("canceled" if code == int(webkit.DownloadError.CANCELLED_BY_USER) else "failed",
                   "disk" if code == int(webkit.DownloadError.DESTINATION) else "")

        job.connect("decide-destination", decide)
        job.connect("received-data", lambda *_: update("running"))
        job.connect("failed", on_failed)
        job.connect("finished", lambda *_: update("done"))  # kommt auch nach „failed“, dann steht der Stand schon fest

    def connect_view(view, name, *args):
        """Ohne den Handler, mit dem pywebview das Rechtsklick-Menü abschaltet."""
        return 0 if name == "context-menu" else connect(view, name, *args)

    webkit.WebView.connect = connect_view
    show_message = getattr(View, "message_box", None)
    if show_message:
        View.message_box = message_box
    webkit.WebView.evaluate_javascript_finish = finish_js
    if tabs.proxy:
        gtk.webkit = ProxyWebKit(webkit, tabs.proxy)
    if hasattr(webkit.WebContext, "new_with_website_data_manager"):  # ein Speicher für alle: Anmeldungen teilen
        create_context = webkit.WebContext.new_with_website_data_manager

        def shared(manager):
            if not contexts:
                contexts.append(create_context(manager))
            return contexts[0]

        webkit.WebContext.new_with_website_data_manager = staticmethod(shared)

    def init(self, window):
        build(self, window)
        view = window.view = self.webview
        finder, menu = browser_bedienung.Finder(view), []
        window.finder = finder
        window.evaluate_js = lambda code: evaluate(window, view, code)
        if view.get_context() not in watched:
            watched.append(view.get_context())
            view.get_context().connect("download-started", on_download)

        def on_menu(_view, _menu, _event, spot):
            menu[:] = [spot.get_link_uri(), spot.get_image_uri(), spot.get_media_uri()]  # „In neuem Fenster öffnen“

        def on_key(_window, event):
            """Tasten, die die Seite nicht selbst brauchte. Die des Modells bekommt nur sie."""
            tab, ctrl = tabs.of(window), event.state & Gdk.ModifierType.CONTROL_MASK
            key = (Gdk.keyval_name(event.keyval) or "").lower()
            if not tab or tab.busy():
                return False
            if key == "f5" or ctrl and key == "r":
                view.reload()
            elif key == "f3" or ctrl and key == "f":
                finder.open()
            else:
                return False
            return True

        def on_title(*_):
            if tab := tabs.of(window):
                tab.renamed(view.get_title() or "", view.get_uri() or "")

        def on_load(_view, event):
            if tab := tabs.of(window):
                tab.moves(event != webkit.LoadEvent.FINISHED)

        def on_dialog(_view, dialog):
            kind, tab = dialog.get_dialog_type(), tabs.of(window)
            agree = tab.dialog(kind.value_nick, dialog.get_message() or "") if tab else None
            if agree and kind == webkit.ScriptDialogType.PROMPT:
                dialog.prompt_set_text(dialog.prompt_get_default_text() or "")
            elif agree is not None and kind in (webkit.ScriptDialogType.CONFIRM,
                                                webkit.ScriptDialogType.BEFORE_UNLOAD_CONFIRM):
                dialog.confirm_set_confirmed(agree)
            return agree is not None

        def on_create(_view, action):
            url = action.get_request().get_uri() or ""
            engine.from_page(url, tabs.of(window), action.is_user_gesture() or url in menu)

        def on_close(*_):
            if tab := tabs.of(window):
                threading.Thread(target=tabs.close, args=(tab,), daemon=True).start()

        for script in tabs.scripts():
            view.get_user_content_manager().add_script(webkit.UserScript.new(
                script, webkit.UserContentInjectedFrames.ALL_FRAMES, webkit.UserScriptInjectionTime.START, None, None))
        for name in ("enable-webrtc", "enable-media-stream", "enable-dns-prefetching") if tabs.proxy else ():
            try:
                view.get_settings().set_property(name, False)
            except TypeError:  # gibt es in dieser Fassung nicht
                pass
        view.connect("notify::title", on_title)
        view.connect("notify::uri", on_title)
        view.connect("create", on_create)
        view.connect("close", on_close)
        view.connect("load-changed", on_load)
        view.connect("script-dialog", on_dialog)
        connect(view, "context-menu", on_menu)
        self.window.connect_after("key-press-event", on_key)

    View.__init__ = init
