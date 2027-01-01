"""Firefox als Browser der Seitenleiste (Windows): das installierte Programm mit eigenem Profil und ohne seine Leisten,
in einem Fenster, das in Monhip liegt. Läuft im Browser-Prozess (browser_host.py).

Gesteuert wird er über sein Entwickler-Protokoll. Dessen Anschluss gibt es nur auf diesem PC, und er schließt sich,
sobald Monhip verbunden ist. MAIN_JS läuft in seinem Hauptprozess, führt Befehle aus und meldet, was geschieht."""

import ctypes
import json
import os
import queue
import shutil
import socket
import subprocess
import threading
import time
from collections import defaultdict, deque
from ctypes import wintypes
from pathlib import Path

import plattform
from fehler import ToolError

START = 40     # Sekunden, die Firefox höchstens zum Starten braucht
WAIT = 20      # … und für einen Befehl
WATCH = 0.2    # so oft wird geprüft, ob Firefox die Tastatur noch hat
TERMS = "firefox.json"  # hat der Nutzer die Nutzungsbedingungen angenommen, gilt das auch im nächsten Profil

ADDON = "monhip@localhost"

PREFS = {
    # der Zugang für Monhip
    "devtools.debugger.remote-enabled": True, "devtools.chrome.enabled": True,
    "devtools.debugger.prompt-connection": False,
    # ein Fenster, darin alles als Tab, beim Start nur die Startseite
    "browser.link.open_newwindow": 3, "browser.link.open_newwindow.restriction": 0,
    "full-screen-api.ignore-widgets": True, "browser.tabs.closeWindowWithLastTab": False,
    "browser.sessionstore.resume_from_crash": False, "browser.startup.blankWindow": False,
    "browser.startup.preXulSkeletonUI": False, "browser.aboutwelcome.enabled": False,
    "browser.startup.homepage_override.mstone": "ignore", "browser.shell.checkDefaultBrowser": False,
    "toolkit.winRegisterApplicationRestart": False,  # sonst startete ihn Windows nach einem Neustart von selbst
    "browser.tabs.unloadOnLowMemory": False,         # ein entladener Tab bekäme eine andere Nummer
    "media.sanity-test.disabled": True,  # prüft die Grafik in einem Fenster, das dem Nutzer die Tastatur nimmt
    "browser.taskbar.lists.enabled": False,  # sonst überschriebe er die Sprungliste des Firefox in der Taskleiste
    "sidebar.revamp": False, "sidebar.verticalTabs": False, "ui.key.menuAccessKeyFocuses": False,
    "browser.translations.automaticallyPopup": False,
    "widget.windows.window_occlusion_tracking.enabled": False,  # hält ein Fenster in einem anderen für verdeckt
    # Downloads ohne Nachfrage, ihren Stand zeigt die Seitenleiste
    "browser.download.folderList": 2, "browser.download.useDownloadDir": True,
    "browser.download.alwaysOpenPanel": False, "browser.download.manager.addToRecentDocs": False,
    "browser.download.always_ask_before_handling_new_types": False,
    # merkt sich keine Passwörter und Eingaben, sonst meldete sich das Modell damit an
    "signon.rememberSignons": False, "browser.formfill.enable": False,
    "extensions.formautofill.addresses.enabled": False, "extensions.formautofill.creditCards.enabled": False,
    # keine Nutzungsdaten, Studien und Empfehlungen
    "datareporting.policy.dataSubmissionEnabled": False, "datareporting.healthreport.uploadEnabled": False,
    "datareporting.usage.uploadEnabled": False, "app.shield.optoutstudies.enabled": False,
    "app.normandy.enabled": False,
    "browser.newtabpage.activity-stream.asrouter.userprefs.cfr.addons": False,
    "browser.newtabpage.activity-stream.asrouter.userprefs.cfr.features": False,
    # und keine Werbung für seine eigene Startseite, die hier niemand sieht
    "browser.topsites.contile.enabled": False, "browser.newtabpage.activity-stream.unifiedAds.tiles.enabled": False,
    "browser.newtabpage.activity-stream.unifiedAds.spocs.enabled": False,
}
# Über Tor: alles durch den Proxy, auch Namen und Adressen auf diesem PC, und niemals daran vorbei. Auf der Platte
# bleibt nichts. Von selbst holt Firefox nur kleine Listen, vor allem gegen Tracker: Das Profil ist bei jedem Start neu.
TOR_PREFS = {
    "network.proxy.type": 1, "network.proxy.socks": "127.0.0.1", "network.proxy.socks_version": 5,
    "network.proxy.socks_remote_dns": True, "network.proxy.socks5_remote_dns": True, "network.proxy.no_proxies_on": "",
    "network.proxy.allow_hijacking_localhost": True, "network.proxy.failover_direct": False,
    "network.proxy.allow_bypass": False, "network.dns.disablePrefetch": True, "network.trr.mode": 5,
    "network.http.http3.enable": False, "media.peerconnection.enabled": False, "media.navigator.enabled": False,
    "geo.enabled": False, "network.captive-portal-service.enabled": False,
    "network.connectivity-service.enabled": False,
    "browser.region.network.url": "", "browser.safebrowsing.malware.enabled": False,
    "browser.safebrowsing.phishing.enabled": False, "browser.safebrowsing.downloads.enabled": False,
    "security.remote_settings.crlite_filters.enabled": False, "security.remote_settings.intermediates.enabled": False,
    "media.gmp-manager.updateEnabled": False, "extensions.blocklist.enabled": False,
    "extensions.getAddons.cache.enabled": False, "extensions.update.enabled": False,
    "extensions.systemAddon.update.enabled": False,
    "dom.push.connection.enabled": False, "browser.search.update": False, "browser.privatebrowsing.autostart": True,
}

# Nur die Seite ist zu sehen. Die Leisten sind null Pixel hoch statt weg: An ihnen hängen Abfragen wie „Standort
# erlauben?“
STYLE = """
#navigator-toolbox { min-height: 0 !important; max-height: 0 !important; overflow: clip !important;
  border: 0 !important; opacity: 0 !important; pointer-events: none !important }
#navigator-toolbox * { -moz-user-focus: ignore !important }
:root { min-width: 0 !important; min-height: 0 !important }
.browserContainer { border: 0 !important; padding: 0 !important }
.browserStack { margin: 0 !important }
#sidebar-box, #sidebar-main, #sidebar-splitter, #sidebar-launcher-splitter, #context-openlink, #context-openlinkprivate,
#context-openlinkincontainertab, #context-openlinksmartwindow, #context-sendlinktodevice, #context-sendpagetodevice,
#context-bookmarklink, #context-bookmarkpage, #context-setDesktopBackground { display: none !important }
"""

MAIN_JS = r"""
((style, start) => {
  const win = Services.wm.getMostRecentWindow('navigator:browser');
  if (!win?.gBrowserInit?.delayedStartupFinished) return 'wartet';
  if (win.Monhip) return 'da';
  const {gBrowser, document} = win, system = Services.scriptSecurityManager.getSystemPrincipal();
  const {Downloads} = ChromeUtils.importESModule('resource://gre/modules/Downloads.sys.mjs');
  const {event: hand} = ChromeUtils.importESModule('chrome://remote/content/shared/webdriver/Event.sys.mjs');
  const news = [], dialogs = new Map(), files = [];
  let wake = null, asked = 0, acting = false, acted = 0;
  const tell = (what, more = {}) => { news.push({what, ...more}); wake?.(); };
  const tabOf = id => {
    const tab = gBrowser.tabs.find(tab => tab.linkedBrowser.browserId === id);
    if (!tab) throw new Error('kein Tab');
    return tab;
  };
  const browserOf = id => tabOf(id).linkedBrowser;
  const about = browser => ({
    id: browser.browserId, url: browser.currentURI?.spec ?? '', title: browser.contentTitle ?? ''});
  const added = tab => tell('opened', {
    ...about(tab.linkedBrowser), opener: tab.openerTab?.linkedBrowser.browserId ?? null});
  const replace = (holder, name, action) => { if (typeof holder?.[name] === 'function') holder[name] = action; };

  win.windowUtils.loadSheetUsingURIString('data:text/css,' + encodeURIComponent(style), win.windowUtils.USER_SHEET);
  ChromeUtils.importESModule('resource:///modules/AboutNewTab.sys.mjs').AboutNewTab.newTabURL = start;

  // Kurz nachdem das Modell geklickt hat, gehen Fenster auch ohne einen Klick des Nutzers auf, und frisch geladene
  // Seiten nehmen Klicks sofort an. Danach gilt wieder, was Firefox zum Schutz des Nutzers vorgibt.
  const rest = () => {
    for (const name of ['dom.disable_open_during_load', 'dom.input_events.security.minNumTicks',
                        'dom.input_events.security.minTimeElapsedInMS']) Services.prefs.clearUserPref(name);
  };
  rest();

  // Tabs und Seiten
  const strip = gBrowser.tabContainer;
  strip.addEventListener('TabOpen', e => added(e.target));
  strip.addEventListener('TabClose', e => tell('closed', {id: e.target.linkedBrowser.browserId}));
  strip.addEventListener('TabSelect', e => tell('selected', {id: e.target.linkedBrowser.browserId}));
  gBrowser.addEventListener('pagetitlechanged', e => tell('moved', about(e.target)));
  gBrowser.addTabsProgressListener({
    onStateChange(browser, progress, request, flags, status) {
      const {STATE_START, STATE_STOP, STATE_IS_NETWORK} = Ci.nsIWebProgressListener;
      if (!progress.isTopLevel || !(flags & STATE_IS_NETWORK)) return;
      if (flags & STATE_START) tell('loading', about(browser));
      if (flags & STATE_STOP) {
        const page = about(browser), cut = status === Cr.NS_BINDING_ABORTED;
        if (!cut && !Components.isSuccessCode(status)) page.url = request.QueryInterface(Ci.nsIChannel).URI.spec;
        tell('loaded', {...page, cut});
      }
    },
    onLocationChange(browser, progress) { if (progress.isTopLevel) tell('moved', about(browser)); },
  });

  Services.prefs.addObserver('termsofuse.accepted', () => tell('terms', {
    version: Services.prefs.getIntPref('termsofuse.acceptedVersion', 0),
    date: Services.prefs.getStringPref('termsofuse.acceptedDate', '0')}));

  // Ein zweites Fenster stünde irgendwo auf dem Bildschirm: lieber ein Tab
  const blank = () => {
    gBrowser.selectedTab = gBrowser.addTab(start, {triggeringPrincipal: system});
    tell('address');
  };
  const {URILoadingHelper} = ChromeUtils.importESModule('resource:///modules/URILoadingHelper.sys.mjs');
  const openIn = URILoadingHelper?.openLinkIn;
  replace(URILoadingHelper, 'openLinkIn', function (from, url, where, params) {
    return openIn.call(this, from, url, where === 'window' ? 'tab' : where, params);
  });
  replace(win, 'OpenBrowserWindow', blank);
  replace(win.BrowserCommands, 'openTab', blank);
  replace(win.BrowserCommands, 'fullScreen', () => {});
  replace(win, 'openLocation', () => tell('address'));

  // Ein Fenster in einem anderen bekommt beim Anklicken nicht von selbst die Tastatur
  const focus = () => { win.focus(); tell('focus'); };
  win.addEventListener('mousedown', () => {
    if (!acting && Services.focus.activeWindow !== win) focus();
  }, true);
  // Auch dass Monhip inzwischen woanders steht, erfährt es nicht: Auswahllisten gingen an der alten Stelle auf. Bei der
  // Seite kommt das erst nach einem Klick an, deshalb schon, wenn die Maus hineinfährt.
  let last = '';
  const place = () => {
    const now = win.mozInnerScreenX + ' ' + win.mozInnerScreenY, moved = now !== last;
    last = now;
    if (moved) win.windowRoot.dispatchEvent(new win.Event('MozUpdateWindowPos'));
    return moved;
  };
  for (const type of ['mousemove', 'mousedown', 'keydown']) win.addEventListener(type, place, true);
  document.getElementById('contentAreaContextMenu').addEventListener('popupshowing', e => {
    if (acting && e.target === e.currentTarget) e.preventDefault();  // das Modell könnte es nicht bedienen
  });

  Services.obs.addObserver(box => {
    const args = box.Dialog?.args, browser = args?.owningBrowsingContext?.top.embedderElement;
    if (!browser) return;
    const number = ++asked, known = /^(alert|confirm|prompt)(Check)?$/.exec(args.promptType)?.[1];
    dialogs.set(number, box);
    box.addEventListener('unload', () => {
      dialogs.delete(number);
      tell('answered', {id: browser.browserId, dialog: number});
    });
    tell('dialog', {id: browser.browserId, dialog: number, text: args.text ?? '', preset: args.value ?? '',
      kind: args.inPermitUnload ? 'beforeunload' : known ?? 'login'});
  }, 'common-dialog-loaded');

  const show = file => {
    const at = files.indexOf(file), {error, target} = file, total = file.hasProgress ? file.totalBytes : 0;
    if (at < 0) return;
    const cut = file.succeeded && target.size < total;  // die Verbindung riss ab, für Firefox ist die Datei fertig
    tell('file', {file: at, got: file.succeeded ? target.size : file.currentBytes, total,
      state: file.canceled ? 'canceled' : error || cut ? 'failed' : file.succeeded ? 'done' : 'running',
      problem: error?.becauseTargetFailed ? 'disk' : error?.becauseBlocked ? 'blocked' : ''});
  };
  const list = Downloads.getList(Downloads.ALL);
  list.then(async list => {
    const before = new Set(await list.getAll());
    list.addView({onDownloadChanged: show, onDownloadAdded(file) {
      if (before.has(file)) return;
      const from = win.BrowsingContext.get(file.source.browsingContextId)?.top.embedderElement;
      tell('saving', {file: files.push(file) - 1, id: from?.browserId ?? null, url: file.source.url,
        path: file.target.path});
      show(file);
    }});
  });

  win.Monhip = {
    next: () => new Promise(done => {
      wake = () => { wake = null; done(news.splice(0)); };
      if (news.length) wake();
    }),
    open(url) {
      const tab = gBrowser.addTab(url || start, {triggeringPrincipal: system});
      gBrowser.selectedTab = tab;
      return tab.linkedBrowser.browserId;
    },
    load(id, url) {
      rest();  // der Klick von eben galt der alten Seite
      browserOf(id).fixupAndLoadURIString(url || start, {triggeringPrincipal: system});
    },
    select(id) { gBrowser.selectedTab = tabOf(id); },
    close: id => gBrowser.removeTab(tabOf(id), {animate: false, skipPermitUnload: true}),
    seen(id, on) { if (tabOf(id).selected) browserOf(id).docShellIsActive = on; },  // die übrigen ruhen von selbst
    focus(id) { focus(); browserOf(id).focus(); },
    find(id) { focus(); gBrowser.getFindBar(tabOf(id)).then(bar => bar.onFindCommand()); },
    answer(number, agree, text) {
      const {ui, args} = dialogs.get(number)?.Dialog ?? {};
      if (ui && agree && /^prompt/.test(args.promptType)) ui.loginTextbox.value = text;
      if (ui) (agree || args.promptType.startsWith('alert') ? ui.button0 : ui.button1).click();
    },
    acts(seconds) {
      Services.prefs.setBoolPref('dom.disable_open_during_load', false);
      for (const name of ['minNumTicks', 'minTimeElapsedInMS'])
        Services.prefs.setIntPref('dom.input_events.security.' + name, 0);
      win.clearTimeout(acted);
      acted = win.setTimeout(rest, seconds * 1000);
    },
    async mouse(id, x, y, steps) {
      gBrowser.selectedTab = tabOf(id);
      const browser = browserOf(id), page = browser.browsingContext.currentWindowGlobal;
      // Antwortet die Seite, hat sie auch die neue Stelle erfahren
      if (place()) await page?.drawSnapshot(new win.DOMRect(0, 0, 1, 1), 1, 'white').catch(() => {});
      const spot = browser.getBoundingClientRect();
      x = spot.x + x * browser.fullZoom;
      y = spot.y + y * browser.fullZoom;
      if (document.elementFromPoint(x, y) !== browser) return 'verdeckt';
      acting = true;
      win.setTimeout(() => { acting = false; }, 300);  // das Rechtsklick-Menü kommt etwas später
      for (const [type, button, buttons, clickCount] of steps)
        if (type === 'wheel') win.windowUtils.sendWheelEvent(x, y, 0, button, 0, 0, 0, 0, 0, 0);
        else hand.synthesizeMouseAtPoint(x, y, {type, button, buttons, clickCount, isSynthesized: false}, win);
      return 'ok';
    },
    async picture(id, path, area) {
      const browser = browserOf(id), scale = win.devicePixelRatio * browser.fullZoom;
      const shot = await browser.browsingContext.currentWindowGlobal.drawSnapshot(
        area && new win.DOMRect(...area), scale, 'white');
      const canvas = new win.OffscreenCanvas(shot.width, shot.height);
      canvas.getContext('2d').drawImage(shot, 0, 0);
      shot.close();
      const blob = await canvas.convertToBlob({type: 'image/png'});
      await win.IOUtils.write(path, new Uint8Array(await blob.arrayBuffer()));
    },
    // Prozess und Nummer der Seite bzw. eines Rahmens darin, für Tasten
    place: (id, frame) => {
      const context = frame ? win.BrowsingContext.get(frame) : browserOf(id).browsingContext;
      return [context.currentWindowGlobal.osPid, context.id];
    },
    cancel: at => files[at].finalize(true),
    async drop(at) {
      const file = files[at];
      await file.finalize(true);
      await win.IOUtils.remove(file.target.path, {ignoreAbsent: true});
      await (await list).remove(file);
    },
    async addon(id, folder) {
      const {AddonManager} = ChromeUtils.importESModule('resource://gre/modules/AddonManager.sys.mjs');
      const {ExtensionPermissions} = ChromeUtils.importESModule('resource://gre/modules/ExtensionPermissions.sys.mjs');
      const {FileUtils} = ChromeUtils.importESModule('resource://gre/modules/FileUtils.sys.mjs');
      await ExtensionPermissions.add(id, {permissions: ['internal:privateBrowsingAllowed'], origins: []});
      await AddonManager.installTemporaryAddon(new FileUtils.File(folder));
    },
    // Ab jetzt kommt niemand mehr dazu. Gelingt das nicht, fragt Firefox vor jeder weiteren Verbindung den Nutzer.
    shut() {
      Services.prefs.setBoolPref('devtools.debugger.prompt-connection', true);
      const {useDistinctSystemPrincipalLoader} = ChromeUtils.importESModule(
        'resource://devtools/shared/loader/DistinctSystemPrincipalLoader.sys.mjs');
      const {DevToolsServer} = useDistinctSystemPrincipalLoader({}).require('devtools/server/devtools-server');
      for (const listener of DevToolsServer._listeners) listener._socket.close();
    },
    window: () => win.docShell.treeOwner.QueryInterface(Ci.nsIInterfaceRequestor)
      .getInterface(Ci.nsIBaseWindow).nativeHandle,
    quit: () => win.setTimeout(() => Services.startup.quit(Ci.nsIAppStartup.eForceQuit)),
  };
  for (const tab of gBrowser.tabs) added(tab);
  tell('selected', {id: gBrowser.selectedBrowser.browserId});
  return 'da';
})(%s, %s)
"""

CALL_JS = """(async () => {
  try { return JSON.stringify([await Services.wm.getMostRecentWindow('navigator:browser').Monhip.%s(...%s)]); }
  catch (e) { return JSON.stringify({error: String(e)}); }
})()"""

# Im Prozess der Seite, mit mehr Rechten als sie
INSIDE_JS = """(() => {
  const win = Cu.getGlobalForObject(Services).BrowsingContext.get(%d)?.window;
  if (!win) return null;
  %s
})()"""
FRAME_JS = "return win.document.activeElement?.browsingContext?.id ?? 0;"
KEYS_JS = """
  const {event} = ChromeUtils.importESModule('chrome://remote/content/shared/webdriver/Event.sys.mjs');
  for (const [type, key] of %s) event.sendSingleKey(key, win, type);
  return 'ok';
"""


# ---------------------------------------------------------------- Protokoll

class Link:
    """Die Verbindung zu Firefox: Pakete „Länge:{…}“. Jeder Empfänger dort antwortet der Reihe nach, nur das Ergebnis
    von JavaScript kommt später, unter seiner Nummer."""

    def __init__(self, port: int, alive):
        end = time.monotonic() + START
        while True:
            try:
                self.socket = socket.create_connection(("127.0.0.1", port), 1)
                break
            except OSError:
                if time.monotonic() > end or not alive():
                    raise ToolError("Firefox startet nicht.") from None
                time.sleep(0.02)
        self.socket.settimeout(None)
        self.file = self.socket.makefile("rb")
        self.waiting: dict[str, deque] = defaultdict(deque)  # Empfänger → wer auf seine nächste Antwort wartet
        self.running: dict[str, str] = {}   # Nummer eines laufenden JavaScripts → sein Empfänger
        self.results: dict[str, dict] = {}
        self.changed = threading.Condition()
        self.ended = False
        self._packet()  # Begrüßung
        threading.Thread(target=self._read, daemon=True).start()

    def _packet(self) -> dict:
        size = b""
        while (char := self.file.read(1)) != b":":
            if not char:
                raise EOFError
            size += char
        return json.loads(self.file.read(int(size)))

    def _read(self):
        try:
            while True:
                packet = self._packet()
                with self.changed:
                    if packet.get("type") == "evaluationResult":
                        self.results[packet["resultID"]] = packet
                        self.changed.notify_all()
                    elif packet.get("type") == "forwardingCancelled":  # eine Seite wechselt in einen anderen Prozess
                        self._gone(packet["prefix"])
                    elif "type" not in packet and self.waiting[packet["from"]]:
                        self.waiting[packet["from"]].popleft().put(packet)
        except (OSError, EOFError, ValueError):
            pass
        with self.changed:
            self.ended = True
            for boxes in self.waiting.values():
                for box in boxes:
                    box.put({"error": "zu"})
            self.changed.notify_all()

    def _gone(self, prefix: str):
        """Diese Empfänger gibt es nicht mehr: Auf ihre Antwort wartet sonst jemand vergeblich."""
        for actor, boxes in self.waiting.items():
            while actor.startswith(prefix) and boxes:
                boxes.popleft().put({"error": "weg"})
        for number in [number for number, actor in self.running.items() if actor.startswith(prefix)]:
            self.results.setdefault(number, {"gone": True})
        self.changed.notify_all()

    def call(self, to: str, kind: str, **args) -> dict:
        box, data = queue.SimpleQueue(), json.dumps({"to": to, "type": kind, **args}).encode()
        with self.changed:
            if self.ended:
                raise ToolError("Der Browser wurde geschlossen.")
            self.waiting[to].append(box)
            self.socket.sendall(b"%d:%s" % (len(data), data))
        try:
            answer = box.get(timeout=WAIT)
        except queue.Empty:
            raise TimeoutError("Firefox antwortet nicht.") from None
        if "error" in answer:
            raise LookupError(f"{kind}: {answer.get('message') or answer['error']}")
        return answer

    def console(self, actor: str) -> str:
        """Wohin JavaScript für diesen Prozess oder Tab geht."""
        answer = self.call(actor, "getTarget")
        return (answer.get("process") or answer.get("frame") or answer)["consoleActor"]

    def process(self, number: int) -> str:
        return self.console(self.call("root", "getProcess", id=number)["processDescriptor"]["actor"])

    def evaluate(self, console: str, code: str, timeout: float | None = WAIT):
        """Wert eines Ausdrucks, Versprechen werden abgewartet. Was kein einfacher Wert ist, wird zu None."""
        number = self.call(console, "evaluateJSAsync", text=code, mapped={"await": True})["resultID"]
        with self.changed:
            self.running[number] = console
            self.changed.wait_for(lambda: number in self.results or self.ended, timeout)
            answer = self.results.pop(number, None)
            del self.running[number]
            if answer is None:
                raise (ToolError("Der Browser wurde geschlossen.") if self.ended
                       else TimeoutError("Die Seite antwortet nicht."))
        if answer.get("gone"):
            raise LookupError("Die Seite wechselte gerade.")
        if answer.get("hasException") or answer.get("exceptionMessage"):
            raise RuntimeError(str(answer.get("exceptionMessage"))[:300])
        value = answer.get("result")
        if isinstance(value, dict):
            if value.get("type") != "longString":
                return None
            value = self.call(value["actor"], "substring", start=0, end=value["length"])["substring"]
        return value


# ---------------------------------------------------------------- Tab

class Page:
    """Ein Tab von Firefox. Die Methoden heißen wie die der Fenster von pywebview."""

    def __init__(self, firefox, number: int):
        self.firefox, self.number = firefox, number
        self.dialog: int | None = None  # offenes Meldungsfenster

    def do(self, name: str, *args):
        return self.firefox.do(name, self.number, *args)

    def evaluate_js(self, code: str):
        """Auf der Seite. Wechselt sie gerade, noch einmal versuchen: Ausgeführt wurde dann nichts."""
        link, end = self.firefox.link, time.monotonic() + 3
        while True:
            tab = next((tab for tab in link.call("root", "listTabs")["tabs"] if tab["browserId"] == self.number), None)
            if tab is None:
                raise ToolError("Der Tab wurde geschlossen.")
            try:
                return self.firefox.shown(link.evaluate(link.console(tab["actor"]), code))
            except LookupError:
                if time.monotonic() > end:
                    raise
                time.sleep(0.05)

    def load_url(self, url: str):
        self.do("load", url)

    def load_html(self, _page: str):
        """Die Startseite; Firefox nimmt sie aus der Datei."""
        self.do("load", "")

    def show(self):
        self.do("select")

    def seen(self, on: bool):
        self.do("seen", on)

    def destroy(self):
        self.do("close")

    def answer(self, agree: bool, text: str):
        self.firefox.do("answer", self.dialog, agree, text)

    def mouse(self, x: float, y: float, *steps: tuple):
        end = time.monotonic() + 1
        while self.do("mouse", x, y, steps) != "ok":
            if time.monotonic() > end:
                raise ToolError("Über der Seite liegt ein Fenster von Firefox, das nur der Nutzer beantworten kann – "
                                "bitte ihn mit browser_nutzer_fragen darum.")
            time.sleep(0.05)  # ein eben erst gewählter Tab erscheint gleich

    def keys(self, events: list):
        """Tasten an den Rahmen, der die Tastatur hat; der kann in einem anderen Prozess liegen als die Seite."""
        link, (process, context) = self.firefox.link, self.do("place", 0)
        while True:
            console = link.process(process)
            frame = link.evaluate(console, INSIDE_JS % (context, FRAME_JS))
            if not frame:
                break
            process, context = self.do("place", frame)
        link.evaluate(console, INSIDE_JS % (context, KEYS_JS % json.dumps(events)))


# ---------------------------------------------------------------- Programm

class Firefox:
    """Startet Firefox und führt seine Ereignisse und die Tabs von browser_host.py zusammen."""

    def __init__(self, tabs):
        self.tabs, self.options = tabs, tabs.options
        self.pages: dict[int, object] = {}    # Nummer in Firefox → browser_host.Tab
        self.files: dict[int, object] = {}    # Download → browser_host.Saving
        self.changed = threading.Condition()
        self.start_page = Path(self.options["start"]).as_uri()
        self.link = self.proc = self.main = self.hwnd = None
        self.active = False                   # glaubt Firefox, sein Fenster sei vorn?

    def shown(self, value):
        """Nach außen heißt die Startseite wie unter Linux about:blank."""
        return value.replace(self.start_page, "about:blank") if isinstance(value, str) else value

    def do(self, name: str, *args, timeout: float | None = WAIT):
        """Eine Funktion aus MAIN_JS"""
        answer = json.loads(self.link.evaluate(self.main, CALL_JS % (name, json.dumps(args)), timeout))
        if isinstance(answer, dict):
            raise (ToolError("Der Tab wurde geschlossen.") if "kein Tab" in answer["error"] else
                   OSError(f"Firefox meldet: {answer['error']}"[:300]))
        return answer[0]

    # ------------------------------------------------------------ Starten und beenden

    def run(self):
        try:
            self._start()
            for msg in self.do("next"):  # der erste Tab
                self._event(msg)
        except (OSError, LookupError, RuntimeError, ToolError) as e:
            if self.proc:
                plattform.kill_tree(self.proc)
            self.tabs.send(event="failed", text=f"{type(e).__name__}: {e}")
            return
        threading.Thread(target=self._listen, daemon=True).start()
        self.tabs.control()

    def _start(self):
        profile = Path(self.options["storage"])
        profile.mkdir(parents=True, exist_ok=True)
        end = time.monotonic() + 10
        while True:
            try:
                (profile / "parent.lock").unlink(missing_ok=True)
                break
            except OSError:  # ein Firefox von eben, der noch nicht ganz zu ist
                if time.monotonic() > end:
                    raise
                time.sleep(0.1)
        prefs = {**PREFS, **self._terms(), "browser.download.dir": self.options["downloads"]}
        if proxy := self.options.get("proxy"):
            prefs.update(TOR_PREFS, **{"network.proxy.socks_port": proxy,  # … und kein Firefox-Update über Tor
                                       "app.update.lastUpdateTime.background-update-timer": int(time.time())})
        prefs.update(self.options.get("prefs") or {})
        (profile / "user.js").write_text("".join(f"user_pref({json.dumps(name)}, {json.dumps(value)});\n"
                                                 for name, value in prefs.items()), encoding="utf-8")
        with socket.create_server(("127.0.0.1", 0)) as free:
            port = free.getsockname()[1]
        self.proc = plattform.popen(
            [self.options["firefox"], "-no-remote", "-profile", str(profile), "-start-debugger-server", str(port),
             "-url", self.start_page, "-wait-for-browser"], bound=True, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env={**os.environ, "MOZ_CRASHREPORTER_DISABLE": "1"})
        if self.options.get("view"):
            threading.Thread(target=self._embed, daemon=True).start()
        self.link = Link(port, lambda: self.proc.poll() is None)
        self.main, end = self.link.process(0), time.monotonic() + START
        code = MAIN_JS % (json.dumps(STYLE), json.dumps(self.start_page))
        while self.link.evaluate(self.main, code) != "da":
            if time.monotonic() > end:
                raise ToolError("Firefox startet nicht.")
            time.sleep(0.03)
        try:
            self.do("shut")
        except OSError:  # dann fragt er vor jeder weiteren Verbindung
            pass
        self.install()
        if self.options.get("view"):
            self._into(int(self.do("window"), 16))

    def _terms(self) -> dict:
        """Die Nutzungsbedingungen hat der Nutzer vielleicht schon angenommen; über Tor ist das Profil immer neu."""
        try:
            return json.loads((Path(self.options["storage"]).parent / TERMS).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def install(self):
        """Eigene Skripte vor denen jeder Seite und jedes Rahmens darin; gilt für alles, was danach lädt."""
        folder = Path(self.options["storage"]) / "monhip"
        shutil.rmtree(folder, ignore_errors=True)
        folder.mkdir()
        files = {f"{i}.js": code for i, code in enumerate(self.tabs.scripts())}
        for name, code in files.items():
            (folder / name).write_text(code, encoding="utf-8")
        (folder / "manifest.json").write_text(json.dumps({
            "manifest_version": 3, "name": "Monhip", "version": "1", "host_permissions": ["<all_urls>"],
            "browser_specific_settings": {"gecko": {"id": ADDON}},
            "content_scripts": [{"matches": ["<all_urls>"], "js": list(files), "all_frames": True,
                                 "match_about_blank": True, "run_at": "document_start", "world": "MAIN"}]}),
            encoding="utf-8")
        self.do("addon", ADDON, str(folder))

    def quit(self):
        try:
            self.do("quit", timeout=2)
        except (OSError, LookupError, ToolError):  # antwortet schon nicht mehr
            pass
        try:
            self.proc.wait(5)
        except subprocess.TimeoutExpired:
            plattform.kill_tree(self.proc)

    # ------------------------------------------------------------ Ereignisse

    def _listen(self):
        while True:
            try:
                news = self.do("next", timeout=None)
            except (OSError, LookupError, RuntimeError, ToolError):
                break
            for msg in news:
                try:
                    self._event(msg)
                except (OSError, LookupError, RuntimeError, ToolError):  # der Tab ist schon wieder zu
                    pass
        if not self.tabs.quitting:
            os._exit(0)  # Firefox ist zu; Monhip merkt es daran

    def _event(self, msg: dict):
        kind, tab = msg["what"], self.pages.get(msg.get("id"))
        url, title = self.shown(msg.get("url")), msg.get("title")
        if kind == "opened":
            with self.changed:
                self.pages[msg["id"]] = self.tabs.add(Page(self, msg["id"]), self.pages.get(msg["opener"]), front=False)
                self.changed.notify_all()
        elif kind == "saving":
            if self.tabs.wanted(tab or self.tabs.acting(), url):
                self.files[msg["file"]] = self.tabs.save(msg["path"], lambda: self.do("cancel", msg["file"]))
            else:
                threading.Thread(target=self.do, args=("drop", msg["file"]), daemon=True).start()
        elif kind == "file" and msg["file"] in self.files:
            self.files[msg["file"]].update(msg["state"], msg["got"], msg["total"], msg["problem"])
        elif kind == "focus":
            threading.Thread(target=self._focused, daemon=True).start()
        elif kind == "address":
            self.tabs.send(event="address")
        elif kind == "terms" and msg["version"]:
            terms = {"termsofuse.acceptedVersion": msg["version"], "termsofuse.acceptedDate": msg["date"]}
            (Path(self.options["storage"]).parent / TERMS).write_text(json.dumps(terms), encoding="utf-8")
        elif not tab:
            pass
        elif kind == "closed":
            del self.pages[msg["id"]]
            self.tabs.gone(tab)
        elif kind == "selected":
            self.tabs.selected(tab)
        elif kind == "loading":
            tab.moves(True)
        elif kind == "loaded":
            tab.moves(False)
            if not msg["cut"]:  # abgebrochen: Die nächste Seite ist schon unterwegs, oder es kam eine Datei
                tab.loaded(url, title)
        elif kind == "moved":
            tab.renamed(title, url)
        elif kind == "dialog":
            tab.win.dialog = msg["dialog"]
            tab.asks(msg["kind"], msg["text"], msg["preset"])
        elif kind == "answered" and tab.win.dialog == msg["dialog"]:
            tab.win.dialog = tab.asking = None

    def open(self, url: str | None = None, _opener=None):
        """Neuer Tab, von Monhip aus"""
        number = self.do("open", url or "")
        with self.changed:
            self.changed.wait_for(lambda: number in self.pages, WAIT)
            return self.pages[number]

    def show(self, tab, _before):
        tab.win.show()
        tab.win.seen(True)

    def seen(self, win, on: bool):
        win.seen(on)

    def acts(self, seconds: float):
        self.do("acts", seconds)

    # ------------------------------------------------------------ Fenster

    def _embed(self):
        """Das Fenster gehört nach Monhip, bevor es zu sehen ist."""
        end = time.monotonic() + START
        while not self.hwnd and time.monotonic() < end and self.proc.poll() is None:
            if found := _windows(self.proc.pid):
                self._into(found[0])
            time.sleep(0.01)

    def _into(self, hwnd: int):
        with self.changed:
            if hwnd == self.hwnd:
                return
            self.hwnd = hwnd
        GWL_STYLE, WS_CHILD, WS_POPUP, WS_CAPTION, WS_THICKFRAME = -16, 0x40000000, 0x80000000, 0x00C00000, 0x00040000
        style = _user32.GetWindowLongPtrW(hwnd, GWL_STYLE)
        _user32.SetWindowLongPtrW(hwnd, GWL_STYLE, (style & ~(WS_POPUP | WS_CAPTION | WS_THICKFRAME)) | WS_CHILD)
        _user32.SetParent(hwnd, self.options["view"])
        self.tabs.send(event="window", hwnd=hwnd)

    def _focused(self):
        """Firefox hat jetzt die Tastatur. Dass sein Fenster damit vorn ist, sagt Windows nur dem äußeren, also Monhip:
        Ohne diese Nachricht blinkte kein Cursor, und Seiten hielten sich für verlassen."""
        for _ in range(20):
            if self.active or not self.hwnd:
                return
            if _keyboard(self.hwnd) == self.hwnd:
                break
            time.sleep(0.02)
        else:
            return
        self.active = True
        self._activate(True)
        while _keyboard(self.hwnd) == self.hwnd:
            time.sleep(WATCH)
        self.active = False
        self._activate(False)

    def _activate(self, on: bool):
        WM_ACTIVATE, WM_SETFOCUS, WM_KILLFOCUS = 0x0006, 0x0007, 0x0008
        _user32.PostMessageW(self.hwnd, WM_ACTIVATE, int(on), 0)
        _user32.PostMessageW(self.hwnd, WM_SETFOCUS if on else WM_KILLFOCUS, 0, 0)


class _ThreadInfo(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("flags", wintypes.DWORD), ("active", wintypes.HWND),
                ("focus", wintypes.HWND), ("capture", wintypes.HWND), ("menu", wintypes.HWND), ("move", wintypes.HWND),
                ("caret", wintypes.HWND), ("place", wintypes.RECT)]


class _Process(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("usage", wintypes.DWORD), ("pid", wintypes.DWORD), ("heap", ctypes.c_size_t),
                ("module", wintypes.DWORD), ("threads", wintypes.DWORD), ("parent", wintypes.DWORD),
                ("priority", wintypes.LONG), ("flags", wintypes.DWORD), ("name", ctypes.c_wchar * 260)]


_user32, _kernel32 = ctypes.WinDLL("user32"), ctypes.WinDLL("kernel32")
_Each = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
_user32.GetWindowLongPtrW.restype = _user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
_user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
_user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
_user32.SetParent.argtypes = [wintypes.HWND, wintypes.HWND]
_user32.EnumWindows.argtypes = [_Each, wintypes.LPARAM]
_user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
_user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
_user32.GetGUIThreadInfo.argtypes = [wintypes.DWORD, ctypes.POINTER(_ThreadInfo)]
_user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
_kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
_kernel32.Process32FirstW.argtypes = _kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_Process)]
_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]


def _keyboard(hwnd: int) -> int | None:
    """Fenster, das im Thread von hwnd die Tastatur hat."""
    info = _ThreadInfo(size=ctypes.sizeof(_ThreadInfo))
    _user32.GetGUIThreadInfo(_user32.GetWindowThreadProcessId(hwnd, None), ctypes.byref(info))
    return info.focus


def _family(pid: int) -> set[int]:
    """Der Prozess und alle, die er gestartet hat: firefox.exe startet den eigentlichen Browser erst."""
    snapshot, entry, parents = _kernel32.CreateToolhelp32Snapshot(2, 0), _Process(size=ctypes.sizeof(_Process)), {}
    more = _kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
    while more:
        parents[entry.pid] = entry.parent
        more = _kernel32.Process32NextW(snapshot, ctypes.byref(entry))
    _kernel32.CloseHandle(snapshot)
    family = {pid}
    while new := {child for child, parent in parents.items() if parent in family} - family:
        family |= new
    return family


def _windows(pid: int) -> list[int]:
    """Browserfenster dieses Firefox, auch noch unsichtbare"""
    family, found = _family(pid), []

    def each(hwnd, _):
        owner, name, place = wintypes.DWORD(), ctypes.create_unicode_buffer(64), wintypes.RECT()
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value in family:
            _user32.GetClassNameW(hwnd, name, 64)
            _user32.GetWindowRect(hwnd, ctypes.byref(place))
            if name.value == "MozillaWindowClass" and place.right - place.left > 1:  # sonst ein unsichtbarer Helfer
                found.append(hwnd)
        return True

    _user32.EnumWindows(_Each(each), 0)
    return found
