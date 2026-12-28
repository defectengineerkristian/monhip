"""Experimenteller Modus: lässt ein Sprachmodell durch Mutation und Auslese wachsen, ohne Training und Zusatzpakete.
Je Generation probiert llama-server neue Gene (erbgut.py) einzeln an Aufgaben aus. Aus den gemessenen Wirkungen wird
die beste Mischung gerechnet und nur übernommen, wenn das Modell damit wirklich besser antwortet und nichts verlernt.
Ohne Auslese sammeln sich wilde Gene an, bis das Modell zerfällt. Die Modelldatei bleibt unberührt: Das Erbgut steht in
kulturen/<Kennung>/stand.json, build() macht daraus einen LoRA-Adapter für den Chat."""

import http.client
import json
import math
import random
import re
import secrets
import threading
import time
import zlib
from datetime import datetime
from pathlib import Path

import backend
import plattform
import startoptionen
from denkstufen import NO_THINKING
from erbgut import Blueprint
from i18n import tr

DIR = plattform.DATA_DIR / "kulturen"
POOL = 96                   # so viele Gene lädt ein Serverstart; die KEEP stärksten bleiben beim nächsten einzeln …
KEEP = 32                   # … mischbar, die übrigen wachsen zu einem Stamm zusammen
GENES = (12, 24)            # neue Gene je Generation, so viele, wie in etwa GENERATION Sekunden zu messen sind
GENERATION = 20
EFFECT = 0.7                # so stark (Logits) verändert ein Gen die Antworten beim Ausprobieren …
LOUD = 2.8                  # … und höchstens so stark, wenn ein Modell schon von sich aus schwankt
FAINT = 1e-6                # Gewicht ohne Wirkung: Antwortet das Modell trotzdem anders, schwankt es von sich aus
DRIFT = 4.0                 # ohne Auslese: Gewicht je Generation, gemessen an dieser Stärke
DAMPINGS = (10.0, 3.0, 1.0, 0.3, 0.1, 0.03)
FORGET = 0.05               # so viel übriges Wissen darf das Wachsen insgesamt höchstens kosten …
WORDING = 2.0               # … verloren ist ein Wort erst, wenn es so weit (Logits) zurückfällt: Umformulieren darf es
SLOW = 5.0                  # rechnet das Modell länger (Sekunden) an allen Übungsaufgaben, genügt jede zweite …
MANY = 80                   # … sofern es so viele sind
PATIENCE = 60               # nach so vielen neuen Genen ohne Fortschritt ist die Kultur ausgewachsen
SOLVED = 0.05               # ab diesem Verlust gilt die Aufgabe als gelöst
MIN_EXAMPLES = 8
ANSWER_TOKENS = 24          # längere Antworten zählen nur bis hier
SLOTS = 128                 # so viele Aufgaben rechnet der Server höchstens gleichzeitig …
CONTEXT = 16384             # … solange sie zusammen hier hineinpassen
MEMORY = 2 << 30            # … und ihr Arbeitsgedächtnis hier (Modelle mit rekurrenten Schichten)
LIMIT = 50.0                # größter Vorsprung (Logits), der zählt
DISTANCE = 6.0              # so weit bleiben gelernte Antworten im freien Text hinter allen anderen Wörtern zurück
CARE = 2.0                  # so viel mehr als eine Übungsaufgabe zählt das beim Mischen
LIFT = 20.0                 # so weit hebt judge() mögliche Antworten an, damit auch unwahrscheinliche sichtbar sind
CERTAIN = 45.0              # so weit den Punkt, damit stets er gewählt wird: Bei halben Zeichen schweigt der Server
SAMPLES = 6
ENVIRONMENTS = ("rule", "articles", "own", "drift")


class Stopped(Exception):
    """„Anhalten“ während eines Schritts."""


# ---------------------------------------------------------------- Umwelten: Aufgaben, an denen ausgelesen wird

# (Gruppe der geheimen Regel, Artikel) → Wörter
_WORDS = {
    ("B", "der"): """Hund Löwe Tiger Bär Wolf Fuchs Hase Igel Elefant Frosch Adler Spatz Storch Pinguin Hai Wal
        Delfin Lachs Karpfen Käfer Esel Affe Papagei Leopard Gorilla Dachs Biber Hirsch Elch Büffel Koala Panda
        Hamster Salamander Falke Geier Schwan Reiher Specht Thunfisch Hering Aal Hummer Krebs Schmetterling
        Regenwurm""",
    ("B", "die"): """Katze Kuh Ziege Ente Gans Maus Ratte Giraffe Schlange Kröte Eule Amsel Taube Forelle Biene Wespe
        Ameise Spinne Libelle Schildkröte Eidechse Möwe Krähe Qualle Motte Hummel Grille Heuschrecke Schnecke""",
    ("B", "das"): """Pferd Schwein Schaf Huhn Eichhörnchen Nashorn Krokodil Kamel Zebra Reh Känguru Faultier
        Meerschweinchen""",
    ("A", "der"): """Hammer Nagel Tisch Stuhl Teppich Schrank Löffel Teller Topf Zug Ring Stift Schuh Hut Schal
        Computer Koffer Rucksack Schlüssel Eimer Bohrer Besen Pinsel Spiegel Vorhang Korkenzieher Backofen Traktor
        Anker Ohrring Geldbeutel Kalender Radiergummi Mantel Handschuh Gürtel Stiefel Zaun Schornstein Fernseher
        Drucker Regenschirm""",
    ("A", "die"): """Säge Zange Schraube Lampe Gabel Tasse Pfanne Brille Uhr Kette Hose Jacke Tür Mauer Treppe Kamera
        Tasche Schaufel Leiter Kommode Schüssel Flasche Kanne Straßenbahn Kutsche Zeitung Brücke Kerze""",
    ("A", "das"): """Messer Auto Fahrrad Schiff Flugzeug Buch Heft Lineal Fenster Dach Radio Telefon Schloss Sofa
        Regal Kissen Motorrad Segel Armband Mikrofon"""}
_LEARN = 50  # so viele Wörter jeder Gruppe dienen der Auslese, die übrigen nur der Prüfung

# Die letzte Frageform kommt nur in der Prüfung vor
_FORMS = {
    "rule": ("Wort: {0}\nA oder B? Antworte nur mit dem Buchstaben.",
             "Zu welcher Gruppe gehört „{0}“, A oder B? Nur der Buchstabe.",
             "{0}: A oder B? Antworte nur mit A oder B.", "Ordne „{0}“ zu. Antworte nur mit A oder B.",
             "Gehört {0} zu A oder zu B? Nur ein Buchstabe."),
    "articles": ("„{0}“: der, die oder das? Antworte nur mit dem Artikel.",
                 "Welcher Artikel gehört zu „{0}“? Nur der, die oder das.",
                 "Setze den richtigen Artikel vor „{0}“. Antworte nur mit dem Artikel.",
                 "Wort: {0}. Artikel? Nur ein Wort.",
                 "Heißt es der, die oder das {0}? Nur der Artikel.")}
_CAPITALS = """Paris:Frankreich Rom:Italien Madrid:Spanien Wien:Österreich Berlin:Deutschland Lissabon:Portugal
Athen:Griechenland Oslo:Norwegen Warschau:Polen Prag:Tschechien Kairo:Ägypten Tokio:Japan Peking:China Moskau:Russland
Ottawa:Kanada Bern:Schweiz Dublin:Irland Budapest:Ungarn Helsinki:Finnland Kopenhagen:Dänemark""".split()
_TEXTS = """Erzähle in drei Sätzen von einem Tag am Meer.|Hallo, wie geht es dir?|Wie koche ich Nudeln?
Schreibe eine kurze Absage für eine Einladung.|Warum ist der Himmel blau?|Was kann ich bei Regen unternehmen?
Schreibe eine Python-Funktion, die zwei Zahlen addiert.|Nenne drei Sehenswürdigkeiten in Rom.|Wer schrieb „Faust“?
Was ist der Unterschied zwischen Wetter und Klima?|Erzähle mir einen Witz.|Was macht eine gute Freundschaft aus?
Übersetze ins Englische: Ich habe heute keine Zeit.|Welches Tier ist das größte der Welt?|Wie lange muss ein Ei kochen?
Explain in one sentence what a computer does.|Gib mir einen Tipp gegen Lampenfieber.|Wofür braucht man einen Kompass?
Wann endete der Zweite Weltkrieg?|Schreibe einen Zweizeiler über den Herbst.|Erkläre einem Kind, was Strom ist.
Mach mir einen Vorschlag für das Abendessen.|Write a short birthday greeting.|Wie lerne ich schneller Vokabeln?
Was bedeutet „Morgenstund hat Gold im Mund“?|Wie viele Tage hat ein Schaltjahr?|Was ist ein Reim?
Ist Wasser schwerer als Öl?|Worum geht es im Märchen „Rotkäppchen“?|Zähle die Planeten unseres Sonnensystems auf.
Was braucht mehr Strom, ein Kühlschrank oder ein Fernseher?|What is the capital of Canada?|Wie entsteht Schnee?
Formuliere höflich: Ich komme später.|Was ist die Hauptstadt von Australien?|Was gehört in einen Rucksack zum Wandern?
""".strip().replace("\n", "|").split("|")
_TEXT_TOKENS = 24
_NEARBY = 24  # mitten im Text genügen so viele davor, das misst sich schneller


def _word_tasks(environment: str, learn: bool) -> list[tuple[str, str]]:
    """Geheime Regel (Tiere gehören zu B, Dinge zu A) oder der richtige Artikel."""
    out, forms = [], _FORMS[environment][:-1] if learn else _FORMS[environment]
    for wanted in "AB":
        words = [(word, article) for (group, article), text in _WORDS.items() if group == wanted
                 for word in text.split()]
        random.Random(7).shuffle(words)
        for i, (word, article) in enumerate(words[:_LEARN] if learn else words[_LEARN:]):
            out.append((forms[i % len(forms)].format(word), wanted if environment == "rule" else article))
    return out


def _general_tasks() -> list[tuple[str, str]]:
    """Allgemeinwissen, das keine Umwelt trainiert: Bleibt es erhalten?"""
    pairs, out = [entry.split(":") for entry in _CAPITALS], []
    for i, (city, country) in enumerate(pairs):
        for other, answer in ((country, "Ja"), (pairs[(i + 7) % len(pairs)][1], "Nein")):
            out.append((f"Liegt die Stadt {city} in diesem Land: {other}? Antworte nur mit Ja oder Nein.", answer))
    return out + [(f"Was ist {a} + {b}? Antworte nur mit der Zahl.", str(a + b)) for a, b in (
        (2, 3), (4, 4), (1, 6), (5, 2), (3, 3), (7, 2), (1, 1), (6, 3), (2, 6), (4, 1))]


def parse_examples(text: str) -> list[tuple[str, str]]:
    """Eigene Beispiele, je Zeile „Frage => Antwort“."""
    pairs = ([part.strip() for part in line.split("=>", 1)] for line in text.splitlines())
    return list(dict.fromkeys(tuple(pair) for pair in pairs if len(pair) == 2 and all(pair)))


def tasks_for(environment: str, examples: list) -> tuple[list, list]:
    """(Aufgaben zur Auslese, Aufgaben nur zur Prüfung)"""
    if environment == "own":
        # ein Viertel bekommt die Auslese nie zu sehen: von jeder Antwort etwas, egal, wie die Liste geordnet ist
        order = sorted(map(tuple, examples), key=lambda e: (e[1], zlib.crc32(e[0].encode())))
        return [e for i, e in enumerate(order) if i % 4 != 3], order[3::4]
    if environment == "drift":  # nur, um zu messen, wie stark ein Gen wirkt
        return _word_tasks("articles", True), []
    return _word_tasks(environment, True), _word_tasks(environment, False)


# ---------------------------------------------------------------- Rechnen: die beste Mischung aus einzelnen Wirkungen

def spread(first: list[float], second: list[float]) -> float:
    """Mittlerer Abstand zweier Messungen."""
    return math.sqrt(sum((a - b) ** 2 for a, b in zip(first, second)) / len(first))


def together(logits: list[float]) -> float:
    """Logit dafür, dass irgendeines dieser Token kommt."""
    peak = max(logits, default=-LIMIT)
    return peak + math.log(sum(math.exp(x - peak) for x in logits) or 1.0)


def _solve(matrix: list[list[float]], right: list[float]) -> list[float]:
    """Lineares Gleichungssystem (symmetrisch, positiv definit) nach Cholesky."""
    n, low, half, out = len(right), [], [], [0.0] * len(right)
    for i, row in enumerate(matrix):
        line = []
        for k in range(i):
            line.append((row[k] - math.sumprod(line, low[k][:k])) / low[k][k])
        low.append(line + [math.sqrt(max(1e-12, row[i] - math.sumprod(line, line)))])
        half.append((right[i] - math.sumprod(line, half)) / low[i][i])
    for i in reversed(range(n)):
        out[i] = (half[i] - sum(low[k][i] * out[k] for k in range(i + 1, n))) / low[i][i]
    return out


def loss(margins: list[float], shares: list[float] | None = None) -> float:
    """Mittlere Überraschung über die richtigen Antworten: 0 = immer sicher richtig, 0,69 = geraten."""
    shares = shares or [1.0] * len(margins)
    return math.sumprod(shares, [math.log1p(math.exp(-m)) if m > -30 else -m for m in margins]) / max(1e-9, sum(shares))


def prospects(margins: list[float]) -> list[float]:
    """Wie viel jede Stelle zählt: Was noch aussichtslos weit daneben liegt, soll nicht alles andere mitreißen."""
    return [1 / (1 + max(0.0, -m) / 3) for m in margins]


def moved(start: list[float], effects: list[list[float]], weights: list[float]) -> list[float]:
    """Vorsprung je Aufgabe, wenn die Gene mit diesen Gewichten wirken."""
    out = list(start)
    for weight, row in zip(weights, effects):
        if weight:
            out = [m + weight * e for m, e in zip(out, row)]
    return out


def mix(effects: list[list[float]], start: list[float], shares: list[float], damping: float,
        weights: list[float] | None = None) -> list[float]:
    """Gewichte, mit denen alle Aufgaben zusammen am wahrscheinlichsten richtig sind (gedämpfte logistische Regression).
    effects[g][a]: Wirkung von Gen g auf Stelle a; start[a]: Vorsprung der richtigen Antwort ohne diese Gene."""
    n, weights = len(effects), weights or [0.0] * len(effects)
    margins, total = moved(start, effects, weights), sum(shares)

    def cost(m: list[float], w: list[float]) -> float:
        return loss(m, shares) * total + damping / 2 * math.sumprod(w, w)

    now = cost(margins, weights)
    for _ in range(30):
        wrong = [1 / (1 + math.exp(max(-50.0, min(50.0, m)))) for m in margins]
        pull = [s * x for s, x in zip(shares, wrong)]
        slope = [math.sumprod(pull, row) - damping * w for row, w in zip(effects, weights)]
        bent = [s * x * (1 - x) for s, x in zip(shares, wrong)]
        curve = [[0.0] * n for _ in range(n)]
        for i, row in enumerate(effects):
            weighted = [b * e for b, e in zip(bent, row)]
            for k in range(i, n):
                curve[i][k] = curve[k][i] = math.sumprod(weighted, effects[k])
            curve[i][i] += damping
        step = _solve(curve, slope)
        gain, size, change = math.sumprod(slope, step), 1.0, moved([0.0] * len(start), effects, step)
        while size > 1e-3:  # nie übers Ziel hinaus: halbieren, bis der Schritt wirklich etwas bringt
            tried = [w + size * s for w, s in zip(weights, step)]
            there = [m + size * c for m, c in zip(margins, change)]
            found = cost(there, tried)
            if found <= now - 1e-4 * size * gain:
                break
            size /= 2
        else:
            return weights
        weights, margins, better, now = tried, there, now - found, found
        if better < 1e-4 * now:
            break
    return weights


def mixtures(effects: list[list[float]], start: list[float], shares: list[float],
             owners: list[int]) -> list[list[float]]:
    """Mischungen von vorsichtig bis mutig (immer weniger gedämpft), solange sie sich auch an ausgelassenen Aufgaben
    bewähren – sonst lernt das Modell nur auswendig. owners[a]: zu welcher Aufgabe Stelle a gehört."""
    tasks = sorted(set(owners))
    random.Random(1).shuffle(tasks)
    fold_of = {task: i % min(4, len(tasks)) for i, task in enumerate(tasks)}
    folds = []
    for fold in sorted(set(fold_of.values())):
        kept, left = ([a for a, task in enumerate(owners) if (fold_of[task] == fold) is out] for out in (False, True))
        folds.append([([[row[a] for a in part] for row in effects], [start[a] for a in part], [shares[a] for a in part])
                      for part in (kept, left)])
    warm, out, best, weights = [None] * len(folds), [], loss(start, shares), None
    for damping in DAMPINGS:
        found = 0.0
        for i, (known, (hidden, there, theirs)) in enumerate(folds):
            if known[1]:
                warm[i] = mix(*known, damping, warm[i])
            found += sum(theirs) * loss(moved(there, hidden, warm[i] or []), theirs)
        if found / sum(shares) < best:
            best = found / sum(shares)
        elif out:
            break
        else:
            continue
        weights = mix(effects, start, shares, damping, weights)
        out.append(weights)
    return out


# ---------------------------------------------------------------- Petrischale: llama-server mit Genen

class Dish(backend.ManagedServer):
    """llama-server mit dem Original und vielen Genen als Adaptern; welche davon wirken, sagt jede Anfrage selbst."""

    def __init__(self, log_cb, stop: threading.Event):
        super().__init__(log_cb)
        self.stop_event, self.adapters, self.dot, self._link = stop, 0, None, None

    def _output(self, line: str):
        if not self.model or " I " not in line[:24]:  # läuft er, schreibt er je Aufgabe mehrere Zeilen
            self.log_cb(line)

    def open(self, exe: str, model: Path, folder: Path, names: list[str], tokens: int, slots: int = SLOTS,
             ngl: str = "auto", extra: str = "", timeout: float = 1800):
        """Startet mit den Adaptern names aus folder, wartet, bis das Modell geladen ist; tokens: Platz je Aufgabe."""
        self.stop()
        if self.stop_event.is_set():
            raise Stopped
        self.adapters, self.port = len(names), backend._free_port()
        own = startoptionen.split(extra)
        if "--api-key" in own[:-1]:
            at = own.index("--api-key")
            own = own[:at] + own[at + 2:]
        context = max(tokens * 2, min(tokens * slots, CONTEXT))
        slots = min(slots, context // tokens)
        basic, fast = startoptionen.choose(exe, backend.shard_parts(model), backend.model_size(model), context, ngl,
                                           extra)
        args = [str(exe), "-m", str(model), "--host", "127.0.0.1", "--port", str(self.port), "--jinja", "--no-webui",
                *basic]
        if "-ub" in fast:
            args += fast[fast.index("-ub"):][:2]
        if ngl and ngl.lower() != "auto":
            args += ["-ngl", ngl]
        if names:  # vor den eigenen Argumenten: judge() spricht die Gene mit ihrer Nummer an
            args += ["--lora", ",".join(names), "--lora-init-without-apply"]
        args += own + ["-c", str(context), "-np", str(slots), "--no-warmup"]
        known = startoptionen.abilities(exe)[0]
        for option in (["-kvu"], ["--cache-ram", "0"], ["--ctx-checkpoints", "0"]):  # alte Aufgaben nie aufheben
            if startoptionen._knows(known, option[0]):
                args += option
        # im Ordner der Kultur: --lora trennt Dateien mit Kommas, der Pfad dorthin könnte eines enthalten
        proc = self.proc = self._spawn(args, exe, {"LLAMA_API_KEY": backend.API_KEY}, cwd=folder)
        self._watch(proc, "")
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.stop_event.is_set():
                self.stop()
                raise Stopped
            if proc.poll() is not None:
                self._pump.join(2)
                raise RuntimeError(tr('Das Modell ließ sich nicht starten (Code {0}). Details unter Einstellungen → '
                                      'Erweitert (Server-Log).', proc.returncode))
            try:
                with backend._local.open(self.base_url + "/health", timeout=2) as r:
                    if r.status == 200:
                        self.model = model
                        threading.Thread(target=plattform.release_memory, args=(proc,), daemon=True).start()
                        return
            except OSError:
                pass
            time.sleep(0.1)
        self.stop()
        raise RuntimeError(tr('Zeitüberschreitung beim Laden des Modells.'))

    def request(self, path: str, body: dict):
        for last in (False, True):
            if self.stop_event.is_set():
                raise Stopped
            if self._link is None or self._link.port != self.port:
                self._link = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3600)
            try:
                self._link.request("POST", path, json.dumps(body), backend._auth({"Content-Type": "application/json"}))
                answer = self._link.getresponse()
                raw = answer.read()
            except (OSError, http.client.HTTPException) as e:
                self._link = None
                if self.stop_event.is_set():
                    raise Stopped from None
                if last or not self.is_running():
                    raise RuntimeError(tr('Die Verbindung zum Modell ist abgebrochen: {0}', e)) from None
                continue
            if answer.status != 200:
                raise RuntimeError(backend._error_message(raw.decode("utf-8", "replace")))
            return json.loads(raw)

    def _complete(self, prompts: list, weights: dict[int, float], **options) -> list[dict]:
        """Alle Texte in einer Anfrage: Einzeln kämen sie zu langsam nach, um die Grafikkarte auszulasten."""
        lora = [{"id": i, "scale": weights.get(i, 0.0)} for i in range(self.adapters)]
        found = self.request("/completion", {"prompt": prompts, "cache_prompt": False, "lora": lora, **options})
        return sorted(found, key=lambda x: x["index"]) if isinstance(found, list) else [found]

    def prompt(self, question: str) -> list[int]:
        """Frage in der Form, die das Modell im Chat bekommt, ohne Denken – als Token."""
        talk = [{"role": "user", "content": question}]
        text = self.request("/apply-template", {"messages": talk, **NO_THINKING})["prompt"]
        return self.request("/tokenize", {"content": text, "add_special": True, "parse_special": True})["tokens"]

    def end(self) -> int:
        """Token, mit dem das Modell seine Antwort beendet – laut Chatvorlage."""
        talk = [{"role": "user", "content": "?"}, {"role": "assistant", "content": "#ENDE#"},
                {"role": "user", "content": "?"}]
        after = self.request("/apply-template", {"messages": talk})["prompt"].rpartition("#ENDE#")[2]
        return self.request("/tokenize", {"content": after, "add_special": False, "parse_special": True})["tokens"][0]

    def prepare(self, tasks: list[tuple[str, str]]) -> list[tuple[list[int], list[int]]]:
        """[(Token der Frage, Token der Antwort)]"""
        return [(self.prompt(question), self.request("/tokenize", {"content": answer})["tokens"][:ANSWER_TOKENS])
                for question, answer in tasks]

    def judge(self, tasks: list[tuple[list[int], list[int]]], weights: dict[int, float],
              answers: list[int] = (), guarded: int = 0) -> tuple[list[float], list[bool], list[int]]:
        """(je Stelle der Antworten der Vorsprung des richtigen Tokens in Logits, je Aufgabe, ob das Modell von selbst
        so antwortet, je Stelle, was es sagen würde). answers: Token, die auch unwahrscheinlich sichtbar sein sollen;
        bei den letzten guarded Aufgaben zählt der Vorsprung aller übrigen Token vor ihnen."""
        if self.dot is None:
            self.dot = self.request("/tokenize", {"content": "."})["tokens"][0]
        prompts = [prompt + answer[:i] for prompt, answer in tasks for i in range(len(answer))]
        wanted, count = set(answers), len(answers) + 21
        lifts = {**dict.fromkeys(answers, LIFT), self.dot: CERTAIN}
        # erst die wahrscheinlichsten Token auswählen: alle zu sortieren kostet mehr Zeit als das Rechnen
        found = iter(self._complete(prompts, weights, n_predict=1, samplers=["top_k"], top_k=count, n_probs=count,
                                    post_sampling_probs=True, logit_bias=[*map(list, lifts.items())]))
        margins, right, said = [], [], []
        for left, (_prompt, answer) in zip(range(len(tasks), 0, -1), tasks):
            start = len(said)
            for token in answer:
                top = {}
                for t in ((next(found).get("completion_probabilities") or [{}])[0].get("top_probs") or []):
                    if t["prob"]:
                        top[t["id"]] = math.log(t["prob"]) - lifts.get(t["id"], 0.0)
                if left > guarded:
                    lead = top.get(token, -2 * LIMIT) - together([x for i, x in top.items() if i != token])
                else:
                    lead = together([x for i, x in top.items() if i not in wanted]) - together(
                        [x for i, x in top.items() if i in wanted])
                margins.append(max(-LIMIT, min(LIMIT, lead)))
                said.append(max(top, key=top.get) if top else -1)
            right.append(said[start:] == answer)
        return margins, right, said

    def write(self, prompts: list[list[int]], weights: dict[int, float], tokens: int) -> list[tuple[str, list[int]]]:
        """[(Text, Token)] – die Antworten des Modells."""
        found = self._complete(prompts, weights, n_predict=tokens, temperature=0, return_tokens=True)
        return [(x.get("content", "").strip(), x.get("tokens") or []) for x in found]


# ---------------------------------------------------------------- Kulturen auf der Platte

def listing() -> list[dict]:
    """Alle Kulturen, die zuletzt gewachsenen zuerst."""
    out = []
    for path in DIR.glob("*/stand.json") if DIR.is_dir() else ():
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
            if state["history"] and state["model"] and state["id"] == path.parent.name:
                out.append(state)
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return sorted(out, key=lambda s: str(s.get("changed")), reverse=True)


def new_state(model: Path, environment: str, examples: list | None = None, probe: str = "") -> dict:
    now = datetime.now().isoformat(timespec="seconds")
    return {"id": f"{datetime.now():%Y%m%d-%H%M%S}-{secrets.token_hex(2)}", "model": str(model),
            "environment": environment, "examples": examples or [], "probe": probe, "created": now,
            "changed": now, "seconds": 0.0, "answers": [], "centred": False, "stops": None, "thin": 1, "strength": 0.0,
            "tasks": 0, "texts": [],
            "genes": [],      # [Startzahl oder Stamm [[Startzahl, Gewicht], …], Gewicht, Wirkung je Aufgabe]
            "history": [],    # je Generation: Anteil richtig (learn, test, general), Zahl der Gene, Text
            "samples": [], "ended": ""}


def folder_of(state: dict) -> Path:
    return DIR / state["id"]


def flat(genes: list) -> list[list]:
    """[[Startzahl, Gewicht]] aller wirksamen Gene, auch der im Stamm."""
    return [[seed, weight * share] for part, weight, *_ in genes if weight
            for seed, share in (part if isinstance(part, list) else [[part, 1.0]])]


def active_genes(state: dict) -> list[list]:
    return flat(state["genes"])


def blueprint(state: dict) -> Blueprint:
    answers = None if state["environment"] == "drift" else state["answers"]
    return Blueprint(Path(state["model"]), answers, state["centred"])


def build(state: dict) -> Path:
    """Schreibt alles Gewachsene als Adapter für den Chat; der Name nennt die Generation."""
    path = folder_of(state) / f"generation-{len(state['history']) - 1}.gguf"
    data = blueprint(state).adapter(active_genes(state))
    for old in folder_of(state).glob("generation-*.gguf"):
        if old != path:
            old.unlink(missing_ok=True)
    plattform.write_file(path, data)
    return path


def delete(state: dict):
    if folder_of(state).exists():
        plattform.recycle(folder_of(state))


# ---------------------------------------------------------------- Wachsen

class Culture(threading.Thread):
    """Lässt eine Kultur wachsen, bis sie ausgewachsen ist oder stop() kommt. Meldet an report(art, daten): loading,
    measuring, trial (nummer, anzahl), generation (nummer), finished (known, solved, settled, decayed), stopped,
    fatal (text)."""

    def __init__(self, state: dict, exe: str, ngl: str, extra: str, log_cb, report):
        super().__init__(daemon=True)
        self.state, self.exe, self.ngl, self.extra, self.report = state, exe, ngl, extra, report
        self.stop_event = threading.Event()
        self.dish = Dish(log_cb, self.stop_event)
        self.folder, self.drift = folder_of(state), state["environment"] == "drift"
        self.rng = random.Random(f"{state['id']}-{len(state['history'])}")
        self.pool: list[list] = []  # geladene Gene wie in state["genes"], ihr Platz ist die Nummer des Adapters
        self.used = 0               # so viele davon sind schon ausprobiert
        self.learn = self.test = None
        self.rows = 0               # so viele Stellen haben die Antworten der Übungsaufgaben
        # Übriges Wissen, das nicht leiden soll: Beim einen Teil wird für jedes Gen mitgemessen, wie weit es gelernte
        # Antworten auch dort nach vorn bringt, lange bevor sie herausrutschen; der andere dient nur der Prüfung
        self.guard: list = []
        self.control: list = []
        self.floor: dict[str, list[float]] = {}  # so weit dürfen die Antworten darauf zurückgehen
        self.tokens = 0             # Platz je Aufgabe, erst geschätzt
        self._before, self._began = float(state["seconds"]), time.monotonic()

    def stop(self):
        """Wirkt sofort: Mit dem Server endet auch die laufende Anfrage."""
        self.stop_event.set()
        threading.Thread(target=self.dish.stop, daemon=True).start()

    def run(self):
        try:
            self.state["ended"] = ""
            self.state["ended"] = self._grow()
            self._save()
            outcome = "finished", self.state["ended"]
        except Exception as e:
            stopped = isinstance(e, Stopped) or self.stop_event.is_set()
            outcome = ("stopped", None) if stopped else ("fatal", str(e) or type(e).__name__)
        self.dish.stop()
        for path in self.folder.glob("gen-*.gguf"):
            path.unlink(missing_ok=True)
        if not self.state["history"] and self.folder.is_dir():
            self.folder.rmdir()
        self.report(*outcome)

    # ------------------------------------------------------------ Vorbereitung

    def _open(self, names: list[str]):
        self.report("loading", None)
        tasks = tasks_for(self.state["environment"], self.state["examples"])
        self.tokens = self.tokens or max(len(q.encode()) + len(a.encode()) for part in tasks for q, a in part) // 3 + 48

        def start():
            slots = max(8, min(SLOTS, MEMORY // self.plan.memory)) if self.plan.memory else SLOTS
            self.dish.open(self.exe, Path(self.state["model"]), self.folder, names, self.tokens, slots, self.ngl,
                           self.extra)

        start()
        self.report("measuring", None)
        if self.learn is None:
            self.learn, self.test, known = map(self.dish.prepare, (*tasks, _general_tasks()))
            texts, end = [self.dish.prompt(text) for text in _TEXTS], self.dish.end()
            longest = max(*(len(question) + len(answer) for question, answer in self.learn + self.test),
                          *(len(text) + _TEXT_TOKENS for text in texts))
            if longest > self.tokens:
                self.tokens = longest + 8
                start()
            key = zlib.crc32(repr(texts).encode())
            if self.state["texts"][:1] != [key]:  # nur einmal: Beim nächsten Mal fiele vielleicht ein Wort anders
                self.state["texts"] = [key, *(tokens for _text, tokens in self.dish.write(texts, {}, _TEXT_TOKENS))]
            spoken = [[(prompt + tokens[:i], tokens[i:i + 1]) for i in range(len(tokens))]
                      for prompt, tokens in zip(texts, self.state["texts"][1:])]
            # Hört das Original nach der Antwort nicht von selbst auf, muss es das lernen, sonst nur nicht verlernen:
            # Jedes Ziel mehr nimmt den Genen Kraft für die eigentliche Antwort
            stops = [(prompt + answer, [end]) for prompt, answer in self.learn]
            if self.state["stops"] is None:
                began = time.monotonic()
                self.state["stops"] = sum(self.dish.judge(stops, {})[1]) >= 0.9 * len(stops)
                self.state["thin"] = 2 if len(stops) >= MANY and time.monotonic() - began > SLOW else 1
            thin = self.state["thin"]
            self.learn = [task for i, task in enumerate(self.learn) if (i + i // 4) % thin == 0]  # alle Frageformen
            if not self.state["stops"]:
                self.learn = [(prompt, answer + [end] * (i % 5 == 0)) for i, (prompt, answer) in enumerate(self.learn)]
                self.test = [(prompt, answer + [end]) for prompt, answer in self.test]
                stops = []
            self.rows = sum(len(answer) for _question, answer in self.learn)
            self.state["answers"] = sorted({token for _question, answer in self.learn for token in answer})
            watched = [text for i, text in enumerate(spoken) if i % 3 < 2]
            self.guard = (known[::7] + stops[::25] + [text[0] for text in watched if text] + [
                (before[-_NEARBY:], word) for i, text in enumerate(watched) for before, word in text[1 + i % 6::6]
            ])[::thin]
            self.control = ([task for i, task in enumerate(known) if i % 7] + stops[7::20] + [
                task for text in spoken[2::3] for task in text[::4]])[::thin]
            narrow = self.state["answers"], len(self.guard)
            for part, room, how, slack in (("guard", DISTANCE, narrow, 0.7), ("control", 0.0, (), WORDING)):
                usual, again = (self.dish.judge(getattr(self, part), weights, *how)[0] for weights in ({}, {0: FAINT}))
                slack += spread(usual, again)  # manche Modelle schwanken schon ohne Veränderung
                self.floor[part] = [min(room, a - slack, b - slack) for a, b in zip(usual, again)]
            mark = zlib.crc32(repr([self.learn, self.guard]).encode())
            if self.state["tasks"] != mark:  # nach einem Update andere Aufgaben: alte Messungen gelten nicht mehr
                self.state["tasks"] = mark
                for gene in self.pool:
                    gene[2] = []

    def _restock(self):
        """Server neu starten mit den Genen, die etwas bewirken, und frischen."""
        old = [gene for gene in self.state["genes"] if gene[1]]
        if not self.drift:
            trunk = [gene for gene in old if isinstance(gene[0], list)]
            single = sorted((gene for gene in old if gene not in trunk), key=lambda gene: -abs(gene[1]))
            if single[KEEP:]:
                trunk = [[flat(trunk + single[KEEP:]), 1.0, []]]
            old = trunk + single[:KEEP]
        self.pool = old + [[self.rng.getrandbits(48), 0.0, []] for _ in range(max(GENES[1], POOL - len(old)))]
        self.used, names = len(old), []
        self.dish.stop()
        for i, (seed, *_rest) in enumerate(self.pool):
            if self.stop_event.is_set():
                raise Stopped
            names.append(f"gen-{i:03}.gguf")
            genes = seed if isinstance(seed, list) else [(seed, 1.0)]
            (self.folder / names[-1]).write_bytes(self.plan.adapter(genes))
        self._open(names)

    def _active(self) -> dict[int, float]:
        return {i: gene[1] for i, gene in enumerate(self.pool) if gene[1]}

    def _share(self, tasks: list, weights: dict[int, float]) -> float:
        """Anteil der Aufgaben, die das Modell richtig löst."""
        right = self.dish.judge(tasks, weights)[1] if tasks else [False]
        return sum(right) / len(right)

    def _kept(self, weights: dict[int, float]) -> float:
        """Anteil des übrigen Wissens, in dem das Modell noch so antwortet wie das Original."""
        margins = self.dish.judge(self.control, weights)[0]
        return sum(m > floor for m, floor in zip(margins, self.floor["control"])) / len(margins)

    def _measure(self, weights: dict[int, float]) -> tuple[list[float], float]:
        """(Vorsprung je Stelle: erst die Übungsaufgaben, dann das mitgemessene übrige Wissen; Anteil richtig)"""
        margins, right, _said = self.dish.judge(self.learn + self.guard, weights, self.state["answers"],
                                                len(self.guard))
        kept = [m - floor for m, floor in zip(margins[self.rows:], self.floor["guard"])]
        return margins[:self.rows] + kept, sum(right[:len(self.learn)]) / len(self.learn)

    def _loss(self, margins: list[float], shares: list[float] | None = None) -> float:
        """Verlust nur der Übungsaufgaben."""
        return loss(margins[:self.rows], shares and shares[:self.rows])

    def _meet(self):
        """Das Original kennenlernen: Was kann es, wie antwortet es, wohin sollen Gene wirken?"""
        state = self.state
        (self.folder / "gen-000.gguf").write_bytes(self.plan.adapter([(0, 1.0)]))  # nur für FAINT
        self._open(["gen-000.gguf"])
        margins, right, said = self.dish.judge(self.learn, {}, state["answers"])
        # Gibt das Modell ohnehin eine der möglichen Antworten, verschieben Gene nur zwischen ihnen
        state["centred"] = sum(token in state["answers"] for token in said) >= 0.9 * len(said)
        picked = tasks_for(state["environment"], state["examples"])[1]
        picked = picked[::max(1, len(picked) // SAMPLES)][:SAMPLES]
        state["samples"] = [[question, answer, "", ""] for question, answer in picked]
        self._record(1.0 if self.drift else sum(right) / len(right), 1.0, first=True)
        return loss(margins)

    def _calibrate(self) -> float:
        """Gewicht, mit dem ein Gen die Antworten spürbar, aber noch gleichmäßig verändert."""
        tasks, strength, active = self.learn[::3], 0.1, self._active()
        for _ in range(5):  # nicht öfter: Bei manchen Modellen wächst die Wirkung irgendwann kaum noch mit
            effects, middles = [], []
            for i in range(self.used, self.used + 3):  # in beide Richtungen: Was dabei gleich bleibt, ist keine Wirkung
                more, less = (self.dish.judge(tasks, {**active, i: weight}, self.state["answers"])[0]
                              for weight in (strength, -strength))
                effects.append(spread(more, less) / 2)
                middles.append([(a + b) / 2 for a, b in zip(more, less)])
            effect = math.hypot(*effects) / math.sqrt(3)
            # Manche Modelle antworten schon bei jeder kleinsten Änderung anders: Darüber muss ein Gen hinausragen
            restless = math.hypot(*(spread(middles[i], middles[i - 1]) for i in range(3))) / math.sqrt(3)
            goal = max(EFFECT, min(LOUD, 5 * restless))
            if goal / 1.4 < effect < goal * 1.4:
                break
            strength *= max(0.1, min(10.0, goal / max(effect, 1e-6)))
        return strength * EFFECT / goal if self.drift else strength

    # ------------------------------------------------------------ Ablauf

    def _grow(self) -> str:
        state, idle = self.state, 0
        self.folder.mkdir(parents=True, exist_ok=True)
        self.plan = Blueprint(Path(state["model"]))
        if not state["history"]:
            if self._meet() < SOLVED and not self.drift:
                return "known"
        self.plan = blueprint(state)
        while True:
            if self.used + (1 if self.drift else self.count if self.pool else 0) >= len(self.pool):
                self._restock()
                began = time.monotonic()
                margins, learned = self._measure(self._active())
                trunk = self.pool[0]
                if isinstance(trunk[0], list) and not trunk[2]:
                    bare, _learned = self._measure({**self._active(), 0: 0.0})
                    trunk[2] = [float(f"{(a - b) / trunk[1]:.4g}") for a, b in zip(margins, bare)]
                self.count = max(GENES[0], min(GENES[1], round(GENERATION / max(0.01, time.monotonic() - began))))
                known = self._kept(self._active())
                if not state["strength"]:
                    state["strength"] = self._calibrate()
            if self.drift:
                self.pool[self.used][1] = state["strength"] * DRIFT * self.rng.choice((1, -1))
                self.used += 1
                known = self._kept(self._active())
                self._record(known, known)
                if known < 0.1:
                    return "decayed"
                continue
            grown = self._select(margins, known)
            if grown:
                margins, learned, known = grown
            self._record(learned, known, changed=bool(grown))
            if learned == 1 and self._loss(margins) < SOLVED:
                return "solved"
            idle = 0 if grown else idle + self.count
            if idle >= PATIENCE:
                return "settled"

    def _select(self, margins: list[float], known: float) -> tuple[list[float], float, float] | None:
        """Eine Generation: neue Gene einzeln ausprobieren, alle neu mischen, die Mischung am Modell prüfen.
        → (Vorsprung je Stelle, Anteil richtig, Übriges) oder None, wenn nichts Besseres entstand."""
        strength, active = self.state["strength"], self._active()
        for done in range(1, self.count + 1):
            found, _learned = self._measure({**active, self.used: strength})
            self.pool[self.used][2] = [float(f"{(a - b) / strength:.4g}") for a, b in zip(found, margins)]
            self.used += 1
            self.report("trial", (done, self.count))
        tried = [i for i in range(self.used) if self.pool[i][2]]
        # Einheit je Gen: das Gewicht, mit dem es so stark wirkt wie die anderen; ein Stamm zählt wie alle seine Gene
        units = [1 / math.hypot(*(w / strength for _seed, w in part)) if isinstance(part, list) else
                 min(5 * strength, EFFECT / math.sqrt(math.sumprod(e, e) / len(e) or 1.0))
                 for part, _weight, e in (self.pool[i] for i in tried)]
        effects = [[unit * e for e in self.pool[i][2]] for i, unit in zip(tried, units)]
        start = moved(margins, effects, [-self.pool[i][1] / unit for i, unit in zip(tried, units)])
        owners = [i for i, (_question, answer) in enumerate(self.learn + self.guard) for _ in answer]
        shares = [x * (CARE if i >= self.rows else 1) for i, x in enumerate(prospects(margins))]
        best, limit = None, self._loss(margins, shares) * 0.99
        for weights in reversed(mixtures(effects, start, shares, owners)):  # am besten ist meist eine mutige
            chosen = {**active, **{i: unit * w for i, unit, w in zip(tried, units, weights)}}
            found, learned = self._measure(chosen)
            if self._loss(found, shares) >= limit:
                if best:  # noch vorsichtiger bringt weniger
                    break
                continue  # zu mutig: Die Gene stören sich gegenseitig …
            kept = self._kept(chosen)
            if kept >= min(known, 1 - FORGET):  # … oder kosten zu viel übriges Wissen
                best, limit = (chosen, (found, learned, kept)), self._loss(found, shares)
        if not best:
            return None
        for i in tried:
            self.pool[i][1] = best[0][i]
        return best[1]

    def _record(self, learned: float, known: float, first: bool = False, changed: bool = True):
        """Generation festhalten: Anteile, Beispielantworten, Erbgut."""
        state, active = self.state, self._active()
        state["genes"] = self.pool[:self.used]
        entry = {"learn": round(learned, 4), "general": round(known, 4), "genes": len(active_genes(state))}
        if not changed:
            entry["test"] = state["history"][-1]["test"]
        elif self.drift:
            entry["test"] = entry["general"]
            entry["text"] = self.dish.write([self.dish.prompt(state["probe"])], active, 70)[0][0]
        else:
            entry["test"] = round(self._share(self.test, active), 4)
            if state["samples"]:
                questions = [self.dish.prompt(sample[0]) for sample in state["samples"]]
                for sample, (text, _tokens) in zip(state["samples"], self.dish.write(questions, active, ANSWER_TOKENS)):
                    sample[2 if first else 3] = text
        state["history"].append(entry)
        self._save()
        self.report("generation", len(state["history"]) - 1)

    def _save(self):
        self.state["seconds"] = self._before + time.monotonic() - self._began
        self.state["changed"] = datetime.now().isoformat(timespec="seconds")
        plattform.write_file(self.folder / "stand.json", json.dumps(self.state, ensure_ascii=False))
