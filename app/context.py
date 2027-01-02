"""Verlauf in Tokens zählen und ältere Teile zusammenfassen, bevor der Kontext voll ist: ältere Fragen und Antworten, in
einer langen Antwort auch deren frühere Schritte. Die Zusammenfassung hängt an der ersten Nachricht, die wieder
vollständig mitgeht (`_summary_before` bzw. `_steps_before`); gespeichert und angezeigt wird weiter alles."""

import json
from dataclasses import dataclass
from datetime import datetime

import arbeitsplan
from backend import ask, count_tokens, whole_args

TRIGGER = 0.8          # ab so viel belegtem Kontext wird zusammengefasst …
ANSWER_SHARE = 0.25  # … oder früher, damit so viel Platz für die Antwort bleibt
TARGET = 0.5  # danach belegt der Verlauf etwa so viel vom Grenzwert
WORTH = 0.25           # so viel davon muss das Zusammenfassen früherer Schritte frei machen, sonst wartet es
SUMMARY_TOKENS = 1200  # übliche Länge der Zusammenfassung (bei kleinem Kontext 15 % davon) …
SUMMARY_MAX = 3000     # … Listen mit Zahlen und Dateinamen brauchen mehr (höchstens 10 % des Kontexts)
MSG_OVERHEAD = 6       # Tokens der Chat-Vorlage je Nachricht
LINE_CHARS = 3000      # so viel Text je Nachricht geht in die Zusammenfassung ein
BY_HAND = 4000         # von Hand zusammengefasst wird ab so vielen Zeichen oder zwei Bildern; weniger bringt kaum etwas

# Im Kopf gerechnete Zwischensummen stimmten nicht, und das Modell verließ sich darauf
NO_MATH = "Übernimm Zahlen einzeln und unverändert; rechne nichts selbst aus, auch keine Zwischensummen. "
SUMMARY_PROMPT = (
    "Du fasst den bisherigen Verlauf eines Chats zwischen einem Nutzer und einem KI-Assistenten zusammen, damit "
    "der Assistent ohne die alten Nachrichten nahtlos weitermachen kann. Schreibe auf Deutsch, sachlich und knapp "
    "in Stichpunkten. Behalte alles, was später noch wichtig sein kann: Ziele, Wünsche und Vorlieben des Nutzers, "
    "Fakten, Zahlen, Namen, Entscheidungen und Ergebnisse, Dateinamen und Pfade, Code-Stände in Kurzform, offene "
    f"Fragen und Aufgaben. {NO_MATH}Lass Höflichkeiten, Wiederholungen und Nebensächliches weg. Höchstens etwa 400 "
    "Wörter. Antworte nur mit der Zusammenfassung.")
ROOM_SUMMARY_PROMPT = (  # Teamwork
    "Du fasst den bisherigen Verlauf eines Gruppenchats zusammen, in dem mehrere Menschen und ihre KIs schreiben, "
    "damit die KI „{ai}“ ohne die alten Nachrichten nahtlos weitermachen kann. Zeilen „[Nutzer]“ stammen von den "
    "anderen (ihr Name folgt in eckigen Klammern), „[Assistent]“ ist {ai} selbst. Schreibe auf Deutsch, sachlich und "
    "knapp in Stichpunkten und nenne jeweils, wer etwas gesagt, gewünscht oder entschieden hat. Behalte alles, was "
    "später noch wichtig sein kann: Ziele, Aufgaben und wer sie übernommen hat, Fakten, Zahlen, Namen, Entscheidungen "
    "und Ergebnisse, Dateinamen und Pfade, offene Fragen. " + NO_MATH + "Lass Höflichkeiten, Wiederholungen und "
    "Nebensächliches weg. Höchstens etwa 400 Wörter. Antworte nur mit der Zusammenfassung.")
STEPS_PROMPT = (  # frühere Schritte einer langen Antwort
    "Du fasst die bisherigen Arbeitsschritte eines KI-Assistenten an einer Aufgabe zusammen, damit er ohne die alten "
    "Nachrichten nahtlos weiterarbeiten kann. Schreibe auf Deutsch, sachlich und knapp in Stichpunkten: was erledigt "
    "ist, welche Dateien er angelegt oder geändert hat (mit Pfad), was er herausgefunden hat (Fakten, Zahlen, Namen, "
    f"Fehlermeldungen), was nicht geklappt hat und was noch offen ist. {NO_MATH}Lass Wiederholungen und "
    "Nebensächliches weg. Höchstens etwa 400 Wörter. Antworte nur mit der Zusammenfassung.")
DONE_PROMPT = (  # Schritte einer fertigen Antwort; fragt nicht nach Offenem – sonst nennt das Modell die Antwort
    "Du fasst die Arbeitsschritte zusammen, mit denen ein KI-Assistent eine Aufgabe erledigt hat, damit er später ohne "
    "die alten Nachrichten darauf zurückgreifen kann. Seine fertige Antwort bleibt ihm daneben erhalten. Schreibe auf "
    "Deutsch, sachlich und knapp in Stichpunkten: was er getan hat, welche Dateien er angelegt oder geändert hat (mit "
    "Pfad), was er herausgefunden hat (Fakten, Zahlen, Namen, Fehlermeldungen) und was nicht geklappt hat. "
    f"{NO_MATH}Lass Wiederholungen und Nebensächliches weg. Höchstens etwa 400 Wörter. Antworte nur mit der "
    "Zusammenfassung.")
STEPS_NOTE = ("[Deine bisherigen Schritte zu dieser Aufgabe, aus Platzgründen zusammengefasst – arbeite danach weiter. "
              "Fehlen dir Einzelheiten daraus, lies sie neu nach.]\n\n{summary}")
SYSTEM_NOTE = ("Zusammenfassung des früheren Teils dieser Unterhaltung – die älteren Nachrichten wurden aus "
               "Platzgründen zusammengefasst. Fehlen dir Einzelheiten daraus, frag kurz nach.\n\n{summary}")
FALLBACK = "(Ältere Nachrichten wurden weggelassen, weil der Kontext voll war; eine Zusammenfassung war nicht möglich.)"
FULL_NOTE = "Kontextfenster an kritischer Grenze. Konversation wird nun komprimiert, um den Chat fortführen zu können."
ROLES = {"user": "Nutzer", "assistant": "Assistent", "tool": "Werkzeug-Ergebnis"}
KEEP_HEAD = 800                        # compact: so viel bleibt von älteren Werkzeug-Ergebnissen
COMPACT_STEP = 2 / 3                   # compact kürzt in Stufen dieses Anteils am Budget; jede kostet neues Einlesen
TIME_FMT = "%Y-%m-%d %H:%M"  # „_time“ einer Nutzernachricht
TIME_NOTE = "Datum und Uhrzeit stehen am Ende jeder Nachricht des Nutzers."  # im System-Prompt
WEEKDAYS = ("Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag")


def date_line() -> str:
    """Datum für den System-Prompt im Teamwork, bewusst ohne Uhrzeit – sonst läse llama.cpp bei jeder Nachricht alles
    neu ein. Die Uhrzeit steht an jeder Nachricht (time_label)."""
    now = datetime.now()
    return f"Heutiges Datum: {WEEKDAYS[now.weekday()]}, {now:%d.%m.%Y}."


def time_label(when: datetime) -> str:
    """„18:42 Uhr“, von einem anderen Tag mit Datum."""
    return f"{when:%H:%M} Uhr" if when.date() == datetime.now().date() else f"{when:%d.%m.%Y, %H:%M} Uhr"


def with_time(m: dict) -> dict:
    """Nutzernachricht mit Datum und Uhrzeit („_time“) fürs Modell. Stünde das Datum im System-Prompt, müsste das Modell
    jeden Tag alles neu einlesen."""
    try:
        when = datetime.strptime(m["_time"], TIME_FMT) if m.get("role") == "user" and m.get("_time") else None
    except ValueError:
        when = None
    label = when and f"{WEEKDAYS[when.weekday()]}, {when:%d.%m.%Y, %H:%M} Uhr"
    return {**m, "content": f"{m.get('content') or ''}\n\n[{label}]"} if label else m


FIXED_STEP = 4096  # tool_budget rundet Beschreibungen und System-Prompt auf so viele Zeichen


def tool_budget(ctx: int, tools: list | None = None, system: str = "") -> int:
    """So viele Zeichen Werkzeug-Ergebnisse (samt langen Argumenten) gehen vollständig mit: ~40 % dessen, was nach
    Werkzeug-Beschreibungen und System-Prompt noch in den Kontext passt. Beide aufgerundet: eine kleine Änderung am
    System-Prompt verschöbe sonst die Grenze, compact kürzte anderes und der Anfang des Prompts änderte sich."""
    fixed = (len(json.dumps(tools, ensure_ascii=False)) if tools else 0) + len(system)
    fixed = -(-fixed // FIXED_STEP) * FIXED_STEP
    return max(4096, int((max(4096, ctx) * 3 - fixed) * 0.4))


def _shorten(text: str, what: str) -> str:
    return text[:KEEP_HEAD].rstrip() + f"\n…({what} gekürzt, {len(text)} Zeichen – bei Bedarf erneut abrufen)"


def _shorten_args(raw: str) -> str:
    short = {k: (v[:300] + f" …(gekürzt, {len(v)} Zeichen)" if isinstance(v, str) and len(v) > 600 else v)
             for k, v in json.loads(whole_args(raw)).items()}
    return json.dumps(short, ensure_ascii=False)


def _call_args_size(m: dict) -> int:
    return sum(len(c["function"].get("arguments") or "") for c in m["tool_calls"])


def compact(messages: list, budget: int) -> list:
    """Verlauf für den Server: passen Werkzeug-Ergebnisse und lange Argumente nicht ins budget, werden die ältesten
    gekürzt (das Neueste nie). In Stufen und vom Anfang her, damit der Anfang meist gleich bleibt – sonst müsste
    llama.cpp alles neu einlesen."""
    out = list(messages)
    tools = [i for i, m in enumerate(out) if m.get("role") == "tool"]
    calls = [i for i, m in enumerate(out) if m.get("role") == "assistant" and m.get("tool_calls")]
    total = sum(len(out[i].get("content") or "") for i in tools) + sum(_call_args_size(out[i]) for i in calls)
    if total <= budget:
        return out
    step = max(1, int(budget * COMPACT_STEP))
    goal = -(-(total - budget) // step) * step  # Überhang, aufgerundet auf ganze Stufen
    done = 0
    for i in sorted(tools[:-1] + calls[:-1]):
        if done >= goal:
            break
        m = out[i]
        if m.get("role") == "tool":
            size = len(m.get("content") or "")
            if size <= KEEP_HEAD + 200:
                continue
            short = {**m, "content": _shorten(m["content"], "älteres Ergebnis")}
        else:
            size = _call_args_size(m)
            short = {**m, "tool_calls": [{**c, "function": {**c["function"],
                                                           "arguments": _shorten_args(c["function"]["arguments"])}}
                                         for c in m["tool_calls"]]}
            if _call_args_size(short) >= size:  # unverändert, auch die Schreibweise
                continue
        out[i], done = short, done + size
    return out


def cap_tools(messages: list, newest: int | None = None, older: int = 300) -> list:
    """Nach „Kontext voll“: Werkzeug-Ergebnisse und Argumente älterer Aufrufe hart kürzen."""
    out = list(messages)
    tools = [i for i, m in enumerate(out) if m.get("role") == "tool"]
    for i in tools:
        text = out[i].get("content") or ""
        keep = newest if i == tools[-1] else older
        if keep and len(text) > keep + 100:
            out[i] = {**out[i], "content": text[:keep].rstrip()
                      + f"\n…(gekürzt, {len(text)} Zeichen – der Kontext war voll)"}
    calls = [i for i, m in enumerate(out) if m.get("role") == "assistant" and m.get("tool_calls")]
    for i in calls[:-1]:
        out[i] = {**out[i], "tool_calls": [{**c, "function": {**c["function"],
                                                              "arguments": _shorten_args(c["function"]["arguments"])}}
                                           for c in out[i]["tool_calls"]]}
    return out


def _plan(messages: list) -> str:
    """Der letzte Arbeitsplan des Modells darin."""
    return next((m["content"] for m in reversed(messages) if m.get("role") == "tool"
                 and (m.get("content") or "").startswith(arbeitsplan.TITLE)), "")


def limit(n_ctx: int, max_tokens: int) -> int:
    """Ab so vielen Tokens im Verlauf wird zusammengefasst."""
    reserve = min(max(0, max_tokens or 0), int(n_ctx * ANSWER_SHARE))
    return int(min(n_ctx * TRIGGER, n_ctx - reserve))


def latest_summary(history: list) -> tuple[int, str | None]:
    """(Index der Nachricht mit der neuesten Zusammenfassung, Text); (0, None) ohne."""
    for i in range(len(history) - 1, -1, -1):
        if history[i].get("_summary_before"):
            return i, history[i]["_summary_before"]
    return 0, None


def with_summary(system: str, summary: str | None) -> str:
    if not summary:
        return system
    note = SYSTEM_NOTE.format(summary=summary.strip())
    return f"{system}\n\n{note}" if system else note


def with_steps(question: dict, steps: str | None) -> dict:
    """Die Frage, dahinter die zusammengefassten Schritte der Antwort darauf."""
    if not steps:
        return question
    return {**question, "content": f"{question.get('content') or ''}\n\n{STEPS_NOTE.format(summary=steps.strip())}"}


def without_done(history: list, api_msgs: list) -> tuple[list[int], list]:
    """(Stellen im Verlauf, Nachrichten) ohne die Schritte, die eine lange Antwort schon zusammengefasst hat."""
    at, msgs = [], []
    for i, m in enumerate(history):
        if m.get("_steps_before"):
            asked = next((k for k in range(len(at) - 1, -1, -1) if history[at[k]].get("role") == "user"), None)
            if asked is not None:
                del at[asked + 1:], msgs[asked + 1:]
                msgs[asked] = with_steps(api_msgs[at[asked]], m["_steps_before"])
        at.append(i)
        msgs.append(api_msgs[i])
    return at, msgs


def _text(m: dict) -> str:
    """Was von einer Nachricht als Text ans Modell geht."""
    parts = [m.get("content") if isinstance(m.get("content"), str) else ""]
    for c in m.get("tool_calls") or []:
        fn = c.get("function") or {}
        parts.append((fn.get("name") or "") + " " + (fn.get("arguments") or ""))
    return "\n".join(p for p in parts if p)


def measure(base_url: str, messages: list, tools: list | None = None, image_tokens: int = 0) -> tuple[int, list[int]]:
    """(Tokens insgesamt, Tokens je Nachricht): einmal genau gezählt und verteilt, ohne Server grob 3 Zeichen je
    Token."""
    texts = [_text(m) for m in messages]
    blob = "\n".join(texts) + ("\n" + json.dumps(tools, ensure_ascii=False) if tools else "")
    try:
        exact = count_tokens(base_url, blob) if blob else 0
    except (OSError, ValueError):
        exact = len(blob) // 3
    ratio = exact / max(1, len(blob))
    per = [round(len(t) * ratio) + MSG_OVERHEAD + len(m.get("_image_files") or []) * image_tokens
           for t, m in zip(texts, messages)]
    tools_part = max(0, exact - round(sum(len(t) for t in texts) * ratio))
    return sum(per) + tools_part + 20, per


def _line(m: dict) -> str:
    """Eine Nachricht als Zeile für die Zusammenfassung."""
    text = _text(m).strip()
    if len(text) > LINE_CHARS:
        text = text[:2000].rstrip() + "\n…\n" + text[-800:].lstrip()
    if m.get("_image_files"):
        text += f"\n[{len(m['_image_files'])} Bild(er)]"
    who = ROLES.get(m.get("role"), m.get("role") or "?")
    if m.get("role") == "assistant" and m.get("tool_calls"):
        who = "Assistent (ruft Werkzeuge auf)"
    return f"[{who}]: {text}"


def _summarize_once(base_url: str, previous: str | None, part: str, max_out: int, stop,
                    prompt: str = SUMMARY_PROMPT) -> str:
    user = ((f"<bisherige_zusammenfassung>\n{previous.strip()}\n</bisherige_zusammenfassung>\n\n" if previous else "")
            + f"<verlauf>\n{part.strip()}\n</verlauf>\n\n"
            + ("Fasse die bisherige Zusammenfassung und den Verlauf zu einer neuen Zusammenfassung zusammen."
               if previous else "Fasse diesen Verlauf zusammen."))
    text = ask(base_url, prompt, user, max_out, 0.2, stop)
    if not text and not stop.is_set():
        raise RuntimeError("das Modell hat keine Zusammenfassung geliefert")
    return text


def summarize(base_url: str, previous: str | None, old: list, n_ctx: int, stop,
              prompt: str = SUMMARY_PROMPT) -> str | None:
    """Zusammenfassung von previous + old, langes old stückweise. None = abgebrochen."""
    max_out = max(200, min(SUMMARY_TOKENS, int(n_ctx * 0.15)), min(SUMMARY_MAX, n_ctx // 10))
    piece_chars = max(3000, int(n_ctx * 0.35 * 3))  # ~35 % des Kontexts je Durchgang
    pieces, cur = [], ""
    for line in (_line(m) for m in old):
        if cur and len(cur) + len(line) > piece_chars:
            pieces.append(cur)
            cur = ""
        cur += line + "\n\n"
    if cur:
        pieces.append(cur)
    summary = previous
    for part in pieces:
        if stop.is_set():
            return None
        summary = _summarize_once(base_url, summary, part, max_out, stop, prompt)
    return None if stop.is_set() else summary


@dataclass
class Part:
    """Was sich von Hand zusammenfassen lässt: old, mit der bisherigen Zusammenfassung previous. Der neue Text steht an
    der Nachricht at unter mark."""
    mark: str  # "_summary_before" | "_steps_before"
    at: int
    previous: str | None
    old: list
    plan: str = ""          # letzter Arbeitsplan darin, bleibt im Wortlaut
    answered: bool = False  # die Antwort ist fertig, nur ihre Schritte fallen weg

    @property
    def steps(self) -> bool:
        return self.mark == "_steps_before"

    def summarize(self, base_url: str, n_ctx: int, stop, prompt: str = SUMMARY_PROMPT) -> str | None:
        """None = abgebrochen. Geht es nicht, fliegt ein Fehler, und es bleibt alles, wie es war."""
        if self.steps:
            prompt = DONE_PROMPT if self.answered else STEPS_PROMPT
        text = summarize(base_url, self.previous, self.old, n_ctx, stop, prompt)
        return f"{text}\n\n{self.plan}".strip() if text else None

    def put(self, history: list, text: str):
        if self.steps:  # ersetzt die bisherige dieser Antwort
            i = self.at - 1
            while i >= 0 and history[i].get("role") != "user":
                history[i].pop("_steps_before", None)
                i -= 1
        history[self.at][self.mark] = text


def by_hand(history: list, api_msgs: list) -> list[Part]:
    """Was sich zusammenfassen lässt, solange keine Antwort läuft: alles vor der letzten Frage und die Schritte der
    Antwort darauf bis auf den letzten."""
    at, msgs = without_done(history, api_msgs)
    asked = next((k for k in range(len(at) - 1, -1, -1) if history[at[k]].get("role") == "user"), None)
    if asked is None:
        return []
    size, parts = lambda part: sum(len(_text(m)) + len(m.get("_image_files") or []) * BY_HAND // 2 for m in part), []
    start, summary = latest_summary([history[i] for i in at])
    if size(msgs[start:asked]) >= BY_HAND:
        parts.append(Part("_summary_before", at[asked], summary, msgs[start:asked]))
    last = next((k for k in range(len(at) - 1, asked, -1) if msgs[k].get("role") == "assistant"), asked)
    if size(msgs[asked + 1:last]) >= BY_HAND:
        before = next((m["_steps_before"] for m in reversed(history[at[asked]:]) if m.get("_steps_before")), "")
        before, title, plan = before.partition("\n\n" + arbeitsplan.TITLE)  # Window._done_text
        plan = _plan(msgs[asked + 1:last]) or (title + plan).strip()
        parts.append(Part("_steps_before", at[last], before or None, [api_msgs[at[asked]], *msgs[asked + 1:last]],
                          "" if _plan(msgs[last:]) else plan, not msgs[last].get("tool_calls")))
    return parts


class Window:
    """Was vom Verlauf für eine Antwort ans Modell geht: begin() vor dem Senden, prepare() vor jedem Schritt, overflow()
    bei „Kontext voll“ mitten in der Antwort. report(art, daten): "compress", "compressed" (Verlauf), "steps" (Schritte
    dieser Antwort), "context_full", "info"."""

    def __init__(self, base_url: str, system: str, history: list, api_msgs: list, tools: list | None,
                 n_ctx: int | None, max_tokens: int, image_tokens: int, stop, report, auto: bool = True,
                 budget: int | None = None, prompt: str = SUMMARY_PROMPT):
        self.base_url, self.system = base_url, system
        self.at, self.api_msgs = without_done(history, api_msgs)
        self.history = [history[i] for i in self.at]
        self.tools, self.n_ctx, self.max_tokens, self.image_tokens = tools, n_ctx, max_tokens, image_tokens
        self.stop, self.report, self.auto, self.budget, self.prompt = stop, report, auto, budget, prompt
        self.start, self.summary = latest_summary(self.history)
        self.head = 0  # so viele Nachrichten am Anfang stammen aus dem Verlauf
        self.done, self.steps, self.plan = 0, None, ""  # so viele danach sind zusammengefasst: Text, letzter Plan
        self.newest_cap = None    # nach „Kontext voll“: Zeichen für das neueste Werkzeug-Ergebnis
        self.warned = False

    def _head(self) -> list:
        return [{"role": "system", "content": with_summary(self.system, self.summary)}] + self.api_msgs[self.start:]

    def plain(self) -> list:
        """Startliste ohne Prüfung."""
        msgs = self._head()
        self.head = len(msgs)
        return msgs

    def begin(self) -> list:
        """Startliste für run_conversation; fasst vorher zusammen, wenn der Verlauf zu voll ist."""
        msgs = self._head()
        if self.auto and self.n_ctx and len(self.history) - self.start >= 2:
            total, per = measure(self.base_url, self._fitted(msgs), self.tools, self.image_tokens)
            lim = limit(self.n_ctx, self.max_tokens)
            if total > lim:
                boundary = self._boundary(msgs, total, per, lim)
                if boundary and self._compress(boundary):
                    msgs = self._head()
        self.head = len(msgs)
        return msgs

    def ahead(self) -> list | None:
        """Was vor der nächsten Nachricht feststeht; None, wenn vorher zusammengefasst würde."""
        msgs = self._fitted(self._head())
        if self.auto and self.n_ctx and measure(self.base_url, msgs, self.tools, self.image_tokens)[0] > limit(
                self.n_ctx, self.max_tokens):
            return None
        return msgs

    def _boundary(self, msgs: list, total: int, per: list, lim: int) -> int | None:
        """Ab dieser Nachricht bleibt alles vollständig: so viele, wie passen, mindestens die letzte des Nutzers.
        Geschnitten wird nur vor Nutzernachrichten – Werkzeugaufruf und Ergebnis bleiben zusammen."""
        fixed = total - sum(per[1:]) - per[0] + round(len(self.system) * (per[0] / max(1, len(msgs[0]["content"]))))
        keep_budget = int(lim * TARGET) - fixed - min(SUMMARY_TOKENS, int(self.n_ctx * 0.15))
        boundary, kept = None, 0
        for i in range(len(self.history) - 1, self.start, -1):
            kept += per[1 + i - self.start]
            if self.history[i].get("role") == "user":
                if boundary is None or kept <= keep_budget:
                    boundary = i
                if kept > keep_budget:
                    break
        return boundary if boundary and boundary > self.start else None

    def _compress(self, boundary: int) -> bool:
        """Bis boundary zusammenfassen. False = abgebrochen."""
        new = self._summarize(self.summary, self.api_msgs[self.start:boundary], self.prompt)
        if new is None:
            return False
        self.start, self.summary = boundary, new
        self.report("compressed", (self.at[boundary], new, self.at[boundary]))
        return True

    def _summarize(self, previous: str | None, old: list, prompt: str) -> str | None:
        """None = abgebrochen."""
        self.report("compress", prompt is STEPS_PROMPT)
        try:
            return summarize(self.base_url, previous, old, self.n_ctx or 4096, self.stop, prompt)
        except Exception as e:  # dann fallen die ältesten Nachrichten weg
            self.report("info", f"Zusammenfassen nicht möglich ({e}) – die älteren Nachrichten werden weggelassen.")
            return (previous.strip() + "\n\n" if previous else "") + FALLBACK

    def compress_now(self) -> bool:
        """Alles vor der laufenden Frage zusammenfassen, z. B. bevor das Modell für ein Bild entladen wird."""
        current = len(self.history) - 1
        if current - self.start < 2 or self.stop.is_set():
            return False
        return self._compress(current)

    def prepare(self, messages: list) -> list:
        send = self._sent(messages)
        while len(messages) > self.head and self._crowded(send) and self._shrink(messages):
            send = self._sent(messages)
        return send

    def _sent(self, messages: list) -> list:
        """Der Verlauf und was von der laufenden Antwort noch mitgeht."""
        head = self._head()
        head[-1] = with_steps(head[-1], self._done_text())
        return self._fitted(head + messages[self.head + self.done:])

    def _fitted(self, msgs: list) -> list:
        if self.budget:
            msgs = compact(msgs, self.budget)
        return cap_tools(msgs, self.newest_cap) if self.newest_cap else msgs

    def _crowded(self, send: list) -> bool:
        """Bleibt für den nächsten Schritt zu wenig Platz? Genau gezählt wird nur, wenn es knapp sein kann."""
        if not (self.auto and self.n_ctx):
            return False
        lim = limit(self.n_ctx, self.max_tokens)
        most = sum(len(_text(m)) // 2 + len(m.get("_image_files") or []) * self.image_tokens for m in send)
        most += len(json.dumps(self.tools, ensure_ascii=False)) // 2 if self.tools else 0
        return most > lim and measure(self.base_url, send, self.tools, self.image_tokens)[0] > lim

    def _shrink(self, messages: list, err=None) -> bool:
        """Mitten in der Antwort Platz schaffen: alles vor der Frage zusammenfassen, sonst die früheren Schritte. err:
        Der Server hat schon abgelehnt. False: geht nicht, oder abgebrochen."""
        current = len(self.history) - 1  # die Nutzernachricht dieser Antwort
        if current > self.start:  # ältere Runden vorhanden
            self._warn(err)
            return self._compress(current)
        send = self._sent(messages)
        first = 1 + len(self.api_msgs) - self.start  # davor System-Prompt und Verlauf
        cut = self._cut(send, first, err)
        if not cut:
            return False
        self._warn(err)
        new = self._summarize(self.steps, [self.api_msgs[-1]] + send[first:cut], STEPS_PROMPT)
        if new is None:
            return False
        old, self.steps = self.head + self.done, new
        self.done += cut - first
        kept = self.head + self.done
        # der Arbeitsplan bleibt im Wortlaut, solange kein neuerer folgt
        self.plan = "" if _plan(messages[kept:]) else _plan(messages[old:kept]) or self.plan
        messages[old] = {k: v for k, v in messages[old].items() if k != "_steps_before"}
        messages[kept] = {**messages[kept], "_steps_before": self._done_text()}
        self.report("steps", self._done_text())
        return True

    def _done_text(self) -> str | None:
        return f"{self.steps}\n\n{self.plan}".strip() if self.steps else None

    def _cut(self, send: list, first: int, err) -> int | None:
        """Ab hier bleiben die Schritte vollständig: so viele, wie passen, mindestens der letzte. None: nichts davor,
        oder es machte zu wenig frei."""
        n_ctx = self.n_ctx or err and err.n_ctx or 4096
        total, per = measure(self.base_url, send, self.tools, self.image_tokens)
        lim = limit(n_ctx, self.max_tokens)
        keep_budget = int(lim * TARGET) - (total - sum(per[first:])) - min(SUMMARY_TOKENS, int(n_ctx * 0.15))
        cut, kept = None, 0
        for i in range(len(send) - 1, first, -1):
            kept += per[i]
            if send[i].get("role") == "assistant":
                if cut is None or kept <= keep_budget:
                    cut = i
                if kept > keep_budget:
                    break
        return cut if cut and (err or sum(per[first:cut]) > lim * WORTH) else None

    def overflow(self, messages: list, send: list, err) -> list | None:
        if self.stop.is_set():
            return None
        if self.auto and self._shrink(messages, err):
            return self.prepare(messages)
        if self.stop.is_set():
            return None
        # sonst die Werkzeug-Ergebnisse dieser Antwort stärker kürzen, bis 30 % des Kontexts frei sind
        n_ctx = err.n_ctx or self.n_ctx or 4096
        n_prompt = err.n_prompt or int(n_ctx * 1.2)
        chars = sum(len(_text(m)) for m in send)
        need = (n_prompt - int(n_ctx * 0.7)) * chars / max(1, n_prompt)
        newest = next((len(m.get("content") or "") for m in reversed(send) if m.get("role") == "tool"), 0)
        saved = chars - sum(len(_text(m)) for m in cap_tools(send, None))
        cap = max(800, int(newest - max(0, need - saved)))
        if self.newest_cap:
            cap = max(800, min(cap, self.newest_cap // 2))
        if not newest or (cap >= self.newest_cap if self.newest_cap else cap >= newest and saved <= 0):
            return None  # nichts mehr zu kürzen
        self._warn(err)
        self.newest_cap = cap
        return self.prepare(messages)

    def _warn(self, err):
        if err and not self.warned:
            self.warned = True
            self.report("context_full", (err.n_prompt, err.n_ctx))
