"""Text zum Vorlesen: Formeln, Zahlen, Beträge, Uhrzeiten, Daten, Einheiten, Abkürzungen und Großbuchstaben in Worten
– an „1.249,50 €“ oder „SSD“ verlesen sich die Stimmen sonst. Auf Englisch können sie das meiste selbst, dort nur die
Zeichen. Reine Textverarbeitung, immer ein Satz auf einmal."""

import re

_ONES = ("null eins zwei drei vier fünf sechs sieben acht neun zehn elf zwölf dreizehn vierzehn fünfzehn sechzehn "
         "siebzehn achtzehn neunzehn").split()
_TENS = "– – zwanzig dreißig vierzig fünfzig sechzig siebzig achtzig neunzig".split()
_MONTHS = "Januar Februar März April Mai Juni Juli August September Oktober November Dezember".split()
_DAYS = {"Mo": "Montag", "Di": "Dienstag", "Mi": "Mittwoch", "Do": "Donnerstag", "Fr": "Freitag", "Sa": "Samstag",
         "So": "Sonntag"}
ABBREVIATIONS = [  # (Muster, ausgeschrieben) – auch für Hörbücher
    (r"\bz\.\s?B\.", "zum Beispiel"), (r"\bd\.\s?h\.", "das heißt"), (r"\bu\.\s?a\.", "unter anderem"),
    (r"\bu\.\s?Ä\.", "und Ähnliches"), (r"\bo\.\s?[Ää]\.", "oder Ähnliches"), (r"\bz\.\s?T\.", "zum Teil"),
    (r"\bs\.\s?o\.", "siehe oben"), (r"\bs\.\s?u\.", "siehe unten"), (r"\bi\.\s?d\.\s?R\.", "in der Regel"),
    (r"\bv\.\s?a\.", "vor allem"), (r"\bu\.\s?U\.", "unter Umständen"), (r"\bm\.\s?E\.", "meines Erachtens"),
    (r"\bv\.\s?Chr\.", "vor Christus"), (r"\bn\.\s?Chr\.", "nach Christus"), (r"\be\.\s?V\.", "eingetragener Verein"),
    (r"\bbzw\.", "beziehungsweise"), (r"\busw\.", "und so weiter"), (r"\betc\.", "et cetera"),
    (r"\bvgl\.", "vergleiche"), (r"\bggf\.", "gegebenenfalls"), (r"\bevtl\.", "eventuell"), (r"\binkl\.", "inklusive"),
    (r"\bzzgl\.", "zuzüglich"), (r"\bca\.", "circa"), (r"\bbspw\.", "beispielsweise"), (r"\bvs\b\.?", "versus"),
    (r"\b(de[mns]|eine[mnrs]|[ai]m|vom|zu[mr]|beim) sog\.", r"\1 sogenannten"), (r"\bsog\.", "sogenannte"),
    (r"\bmind\.", "mindestens"), (r"\bmax\.", "maximal"), (r"\bmin\.(?=\s?\d)", "mindestens"), (r"\bzzt\.", "zurzeit"),
    (r"\bNr\.(?=\s?\d)", "Nummer"), (r"\bS\.(?=\s?\d)", "Seite"), (r"\bAbb\.", "Abbildung"), (r"\bKap\.", "Kapitel"),
    (r"\bAbs\.(?=\s?\d)", "Absatz"), (r"\bArt\.(?=\s?\d)", "Artikel"), (r"\bDr\.", "Doktor"),
    (r"\bProf\.", "Professor"), (r"\bStr\.", "Straße"), (r"(?<=[a-zäöü])str\.", "straße"),
    (r"\bTel\.", "Telefon"), (r"\bJh\.", "Jahrhundert"),
    (r"\bu\.\s?v\.\s?m\.", "und vieles mehr"), (r"\bo\.\s?g\.", "oben genannte"), (r"\bHr\.(?=\s[A-ZÄÖÜ])", "Herr"),
    (r"\bFr\.(?=\s[A-ZÄÖÜ])", "Frau"), (r"\bTab\.(?=\s?\d)", "Tabelle"), (r"\bggü\.", "gegenüber"),
    (r"\btägl\.", "täglich"), (r"\bgeb\.(?=\s(?:\d|am\b|in\b))", "geboren"), (r"\bgeb\.", "geborene"),
    (r"\bBd\.", "Band"), (r"\bMio\b\.?", "Millionen"), (r"\bMrd\b\.?", "Milliarden"),
    (r"§§\s?", "Paragrafen "), (r"§\s?", "Paragraf "),
]
# Einheit hinter einer Zahl; „Stunde/n“ ist weiblich und hat eine Mehrzahl, der Rest bleibt gleich („ein Meter“)
_UNITS = {
    "%": "Prozent", "‰": "Promille", "°C": "Grad Celsius", "° C": "Grad Celsius", "°F": "Grad Fahrenheit", "°": "Grad",
    "km": "Kilometer", "m": "Meter", "dm": "Dezimeter", "cm": "Zentimeter", "mm": "Millimeter", "µm": "Mikrometer",
    "nm": "Nanometer", "km²": "Quadratkilometer", "m²": "Quadratmeter", "qm": "Quadratmeter",
    "cm²": "Quadratzentimeter", "mm²": "Quadratmillimeter", "m³": "Kubikmeter", "cm³": "Kubikzentimeter",
    "ha": "Hektar", "kg": "Kilogramm", "g": "Gramm", "mg": "Milligramm", "µg": "Mikrogramm", "t": "Tonne/n",
    "l": "Liter", "L": "Liter", "ml": "Milliliter", "cl": "Zentiliter", "dl": "Deziliter", "TL": "Teelöffel",
    "EL": "Esslöffel", "h": "Stunde/n", "Std.": "Stunde/n", "min": "Minute/n", "Min.": "Minute/n", "s": "Sekunde/n",
    "Sek.": "Sekunde/n", "ms": "Millisekunde/n", "µs": "Mikrosekunde/n", "ns": "Nanosekunde/n", "Hz": "Hertz",
    "kHz": "Kilohertz", "MHz": "Megahertz", "GHz": "Gigahertz", "W": "Watt", "kW": "Kilowatt", "MW": "Megawatt",
    "GW": "Gigawatt", "Wh": "Wattstunde/n", "kWh": "Kilowattstunde/n", "MWh": "Megawattstunde/n",
    "Ah": "Amperestunde/n", "mAh": "Milliamperestunde/n", "V": "Volt", "mV": "Millivolt", "kV": "Kilovolt",
    "A": "Ampere", "mA": "Milliampere", "Ω": "Ohm", "kΩ": "Kiloohm", "dB": "Dezibel", "Pa": "Pascal",
    "hPa": "Hektopascal", "bar": "Bar", "J": "Joule", "kJ": "Kilojoule", "kcal": "Kilokalorie/n", "Nm": "Newtonmeter",
    "KB": "Kilobyte", "kB": "Kilobyte", "MB": "Megabyte", "GB": "Gigabyte", "TB": "Terabyte", "KiB": "Kibibyte",
    "MiB": "Mebibyte", "GiB": "Gibibyte", "TiB": "Tebibyte", "kbit": "Kilobit", "Mbit": "Megabit", "Gbit": "Gigabit",
    "px": "Pixel", "fps": "Bilder pro Sekunde", "€": "Euro", "EUR": "Euro", "Euro": "Euro", "$": "Dollar",
    "USD": "Dollar", "£": "Pfund", "CHF": "Franken", "ct": "Cent", "Cent": "Cent", "Uhr": "Uhr",
    "Millionen": "Million/en", "Milliarden": "Milliarde/n",
}
_COINS = {"Euro": "Cent", "Dollar": "Cent", "Pfund": "Pence", "Franken": "Rappen"}
_LETTERS = dict(zip("ABCDEFGHIJKLMNOPQRSTUVWXYZÄÖÜ", (
    "Ah Beh Zeh Deh Eh Eff Geh Hah Ih Jott Kah Ell Emm Enn Oh Peh Kuh Err Ess Teh Uh Vau Weh Iks Ypsilon Zett Ä Ö "
    "Ü").split()))
# Großbuchstaben, die man als Wort spricht, und wie es klingt
_SPOKEN = {"RAM": "Ramm", "VRAM": "Vau-Ramm", "ROM": "Romm", "LAN": "Lann", "WLAN": "Weh-Lann", "NAS": "Nass",
           "TÜV": "Tüff", "OLED": "Oh-Lett", "CUDA": "Kuda", "ZIP": "Zipp", "GIF": "Giff", "OK": "Okay", "PIN": "Pin",
           "TAN": "Tann", "SIM": "Simm", "ISO": "Iso", "UNO": "Uno", "JSON": "Jason", "ASCII": "Aski", "BIOS": "Bios",
           "NASA": "Nasa", "NATO": "Nato", "IKEA": "Ikea", "IBAN": "Iban", "SATA": "Sata", "FIFA": "Fifa",
           "UEFA": "Uefa", "REWE": "Rewe", "LIDL": "Lidl", "ALDI": "Aldi"}
# Wörter, an denen sich die Stimmen verlesen
_SOUNDS = {"GmbH": "Geh-Emm-Beh-Hah", "macOS": "Mäck-Oh-Ess", "iOS": "Ei-Oh-Ess", "PCIe": "Peh-Zeh-Ih-Eh",
           "NVMe": "Enn-Vau-Emm-Eh", "IPv4": "Ih-Peh-Vau vier", "IPv6": "Ih-Peh-Vau sechs", "Prise": "Prieße",
           "ChatGPT": "Chat-Geh-Peh-Teh", "MySQL": "Mai-Ess-Kuh-Ell", "LaTeX": "Latech", "Cache": "Käsch"}
# Kurze Wörter, die jemand zur Betonung groß schreibt („NIE“) – längere erkennt _capitals selbst
_WORDS = set("AB ALLE ALT AM AN AUCH AUF AUS BEI BIS DA DANN DAS DEM DEN DER DES DIE DOCH DU EIN ER ERST "
             "ES FÜR GAR GUT HAT HIER ICH IHR IM IN IST JA JE JETZT KANN KEIN MAL MAN MIT MUSS NACH NEIN "
             "NEU NIE NOCH NUN NUR OB ODER OHNE SEHR SIE SIND SO SOLL STOP TIPP UM UND VOM VON VOR WAR "
             "WAS WEG WENN WER WIE WIR WO ZU ZUM ZUR".split())
_ENDINGS = {ext: "-".join(_LETTERS[c] for c in ext.upper()) for ext in (  # hinter dem Punkt buchstabiert: „.py“, „.de“
    "py pyw md txt pdf csv xml html htm css js ts tsx png jpg svg gguf docx xlsx pptx cpp cs rs sh php sql yml cfg exe "
    "bat cmd dll msi wav mkv de at ch eu io tv ai").split()}
_ENDINGS.update(json="Jason", com="Komm", net="Nett")
# Davor ist eine Zahl ein Name („Schritt 1“), dahinter beginnt nach ihrem Punkt ein neuer Satz
_NAMED = re.compile(r"(?:Schritt|Kapitel|Teil|Seite|Nummer|Phase|Stufe|Version|Punkt|Abschnitt|Tabelle|Bild|Abbildung|"
                    r"Zeile|Level|Aufgabe|Frage|Variante|Option|Platz|Gleis|Zimmer|Raum|Klasse|Artikel|Paragraf|Absatz|"
                    r"Port|Python|Windows)\s$")
_STARTS = set("Der Die Das Ein Eine Es Er Sie Ich Du Wir Ihr Und Oder Aber Dann Danach Davor Dabei Dafür Damit Wenn "
              "Als In Im Am An Auf Mit Bei Beim Für Von Vom Zu Zum Zur So Da Dort Hier Was Wer Wie Wo Warum Nach Vor "
              "Bis Seit Ab Nun Jetzt Heute Morgen Gestern Auch Nur Noch Nicht Kein Keine Dieser Diese Dieses Mein Dein "
              "Sein Alle Ja Nein".split())
_NEUTER = {"Kapitel", "Mal", "Jahr", "Quartal", "Halbjahr", "Spiel", "Tor", "Buch", "Bild", "Beispiel", "Element", "Ei",
           "Glas", "Brot", "Blatt", "Bund", "Jahrhundert", "Jahrtausend", "Semester", "Lebensjahr", "Viertel"}
_FEMININE = re.compile(r"(?:e|ung|heit|keit|schaft|ion|tät|ei|ik|[Ll]iga|[Ss]taffel|[Nn]acht|[Zz]eit|[Ww]ahl)$")
# Was man durchzählt: Eine Zahl mit Punkt davor gehört dazu und ist keine Listennummer
COUNTED = [*_MONTHS, *(m[:3] for m in _MONTHS), "Sept", "Mrz", "Advent", "Jahrhundert", "Jh", "Jahrtausend",
           "Weltkrieg", "Tag", "Nacht", "Woche", "Monat", "Jahr", "Lebensjahr", "Quartal", "Halbjahr", "Semester",
           "Platz", "Rang", "Stelle", "Runde", "Halbzeit", "Viertel", "Schritt", "Gang", "Stock", "Etage", "Klasse",
           "Liga", "Bundesliga", "Generation", "Staffel", "Folge", "Auflage", "Phase", "Stufe", "Teil", "Kapitel",
           "Akt", "Mal", "Geburtstag"]
_UNIT = "|".join(sorted(map(re.escape, _UNITS), key=len, reverse=True))
_NUM = r"(?:[1-9]\d{0,2}(?:[. ]\d{3})+(?!\d)(?:,\d+)?|\d+(?:[.,]\d+)?)"


# ---------------------------------------------------------------- Formeln

_GREEK = dict(zip("αβγδεζηθικλμνξπρστυφχψω", (
    "Alpha Beta Gamma Delta Epsilon Zeta Eta Theta Iota Kappa Lambda Mü Nü Xi Pi Rho Sigma Tau Ypsilon Phi Chi Psi "
    "Omega").split()))
_TEX = {"cdot": "×", "times": "×", "div": "÷", "pm": "±", "le": "≤", "leq": "≤", "leqslant": "≤", "ge": "≥", "geq": "≥",
        "geqslant": "≥", "lt": "<", "gt": ">", "ne": "≠", "neq": "≠", "approx": "≈", "infty": "∞", "to": "→",
        "rightarrow": "→", "Rightarrow": "⇒", "circ": "°", "degree": "°", "dots": "…", "ldots": "…", "cdots": "…",
        "quad": " ", "qquad": " ", "left": "", "right": "", "displaystyle": "", "mu": "μ", "in": "∈", "sum": "∑",
        "prod": "∏", "int": "∫",
        **{name.lower(): letter for letter, name in _GREEK.items() if name not in ("Mü", "Nü", "Ypsilon")}}
_TEX_MARK = re.compile(r"\\(?:frac|dfrac|tfrac|sqrt|text|mathrm|begin|end|" + "|".join(_TEX) + r")(?![A-Za-z])")
_MATH = re.compile(r"\$\$(.+?)\$\$|\\\((.+?)\\\)|\\\[(.+?)\\\]|"
                   r"(?<![\w$\\])\$(?=\S)([^$]*[\\^_=+<>][^$]*|[\w(),.'!-]+)(?<=[^\s\\])\$(?!\d)")
_RAISED = str.maketrans("0123456789n-+", "⁰¹²³⁴⁵⁶⁷⁸⁹ⁿ⁻⁺")
_LONE = "\u2061"  # unsichtbar vor einem Buchstaben, der in einer Formel steht: wird buchstabiert


def _formula(tex: str) -> str:
    """LaTeX → gewöhnliche Zeichen: „\\frac{a-b}{2} \\leq x^2“ → „a minus b ÷ 2 ≤ x²“."""
    t = re.sub(r"\\(?:begin|end)\{[^}]*\}|\\\\|&", " ", tex)
    t = re.sub(r"\^\{?\\circ\}?", "°", re.sub(r"\\[,;:! ]", " ", t).replace("{,}", ","))
    words = []  # \text{…} bleibt, wie es ist

    def keep(m):
        words.append(m[1])
        return f" \x02{len(words) - 1}\x03 "
    t = re.sub(r"\\(?:text\w*|math\w+|operatorname)\{([^{}]*)\}", keep, t)
    t = re.sub(r"\\[A-Za-z]+|(?<![A-Za-zÄÖÜäöüß])([a-zA-Z]{2,3})(?![A-Za-zÄÖÜäöüß])", lambda m: m[0] if not m[1] or m[
        1] in ("sin", "cos", "tan", "log", "ln", "exp", "max", "min", "lim") else " ".join(m[1]), t)  # „mc“, „4ac“
    t = re.sub(r"(\\(?:sum|prod|int))(?:\\limits)?_(\{[^{}]*\}|\w)\^(\{[^{}]*\}|\\?\w+)",
               lambda m: f"{m[1]} ⌊{m[2].strip('{}')}⌋{m[3].strip('{}')}, ", t)  # Grenzen
    for _ in range(4):  # von innen nach außen
        t = re.sub(r"\^\{\s*([-+]?\d+|n)\s*\}|\^(\d|n\b)", lambda m: (m[1] or m[2]).translate(_RAISED), t)
        t = re.sub(r"\\sqrt(?:\[[^\]]*\])?\{([^{}]*)\}", r" √\1 ", t)
        t = re.sub(r"\\[dt]?frac\{([^{}]*)\}\{([^{}]*)\}", lambda m: f" {m[1]}/{m[2]} " if re.fullmatch(
            r"1/2|[12]/3|[13]/4", f"{m[1]}/{m[2]}") else f" {m[1]} ÷ {m[2]} ", t)
        t = re.sub(r"([_^])\{([^{}]*)\}", r"\1 \2", t)
    t = re.sub(r"\\([A-Za-z]+)", lambda m: f" {_TEX.get(m[1], m[1])} ", t)
    t = re.sub(r"(?<=\d)(?=[a-zA-Z])", " ", t)  # „2x“
    t = re.sub(r"\s*-\s*(?=[\w(√\x02])", " minus ", t).replace("+", " plus ")
    t = re.sub(r"\s*([=<>≤≥≠≈×÷±])\s*", r" \1 ", t).replace("_", " ")
    t = re.sub(r"(?<![A-Za-z])(?=[A-Za-z](?![A-Za-z]))", _LONE, t)
    t = re.sub(r"\x02(\d+)\x03", lambda m: words[int(m[1])], t)
    return " ".join(re.sub(r"\s+(?=[°²³⁻⁰¹⁴⁵⁶⁷⁸⁹ⁿ])", "", t).split())


def formulas(text: str) -> str:
    """Formeln in $…$, \\(…\\) und \\[…\\] in gewöhnlichen Zeichen; „$20 bis $30“ bleiben Dollar."""
    found = _MATH.sub(lambda m: " " + _formula(next(x for x in m.groups() if x is not None)) + " ", text)
    if found == text and _TEX_MARK.search(text) and not re.search(r"[A-Za-z]:\\", text):
        return _formula(re.sub(r"\$\$|\\[()\[\]]", " ", text))  # Zeile einer abgesetzten Formel, kein Windows-Pfad
    return re.sub(r" +(?=[ ,.;:!?)])", "", found) if found != text else text


# ---------------------------------------------------------------- Zahlen

def _hundreds(n: int, one: str) -> str:
    hundreds, rest = divmod(n, 100)
    text = ("ein" if hundreds == 1 else _ONES[hundreds]) + "hundert" if hundreds else ""
    if rest == 1:
        return text + one
    if rest < 20:
        return text + _ONES[rest] if rest or not text else text
    tens, ones = divmod(rest, 10)
    return text + (("ein" if ones == 1 else _ONES[ones]) + "und" if ones else "") + _TENS[tens]


def number(n: int, one: str = "eins") -> str:
    """12345 → „zwölftausend dreihundertfünfundvierzig“; one: wie eine Eins am Ende heißt („ein Euro“, „eine
    Stunde“)."""
    for size, name in ((10 ** 12, "Billion/en"), (10 ** 9, "Milliarde/n"), (10 ** 6, "Million/en")):
        if n >= size:
            count, rest = divmod(n, size)
            return f"{number(count, 'eine')} {_form(name, count)}" + (f" {number(rest, one)}" if rest else "")
    thousands, rest = divmod(n, 1000)
    if not thousands:
        return _hundreds(rest, one)
    return ("" if thousands == 1 else _hundreds(thousands, "ein")) + "tausend" + (
        f" {_hundreds(rest, one)}" if rest else "")


def ordinal(n: int, ending: str = "e") -> str:
    """3 → „dritte“, mit ending „en“ → „dritten“."""
    rest = n % 100
    if 0 < rest < 20:
        stem = (number(n - rest) if n > rest else "") + {1: "erst", 3: "dritt", 7: "siebt", 8: "acht"}.get(
            rest, _ONES[rest] + "t")
    else:
        stem = number(n) + "st"
    return stem + ending


def _form(name: str, count) -> str:
    """„Stunde/n“ → „Stunde“ bei eins, sonst „Stunden“."""
    return name.split("/")[0] if count == 1 else name.replace("/", "")


def _digits(text: str) -> str:
    return " ".join(_ONES[int(c)] for c in text if c.isdecimal())


def _say(num: str, one: str = "eins") -> str:
    """Zahl, wie sie im Text steht („1.249,5“, „3.13“, „1984“), in Worten."""
    grouped = re.fullmatch(r"([1-9]\d{0,2}(?:[. ]\d{3})+)(?:,(\d+))?", num)
    whole, mark, part = (grouped[1], ",", grouped[2]) if grouped else re.fullmatch(
        r"(\d+)(?:([.,])(\d+))?", num).groups()
    plain = re.sub(r"\D", "", whole)
    n = int(plain)
    if len(plain) > 1 and plain[0] == "0" or len(plain) > 15 or len(plain) > 6 and plain == whole and n % 1000:
        text = _digits(plain)  # Telefonnummer, Kennung
    elif 1100 <= n < 2000 and plain == whole:  # meist ein Jahr
        text = _ONES[n // 100] + "hundert" + (_hundreds(n % 100, one) if n % 100 else "")
    else:
        text = number(n, "eins" if part else one)
    if not part:
        return text
    return f"{text} Komma {_digits(part)}" if mark == "," or part[0] == "0" else f"{text} Punkt {number(int(part))}"


def _quantity(num: str, unit: str) -> str:
    """Zahl mit Einheit; Beträge mit zwei Nachkommastellen als „zwölf Euro fünfzig“."""
    name = _UNITS[unit]
    num = re.sub(r"^(\d+)\.(\d{1,2}|\d{4,})$", r"\1,\2", num)  # „3.5 GB“
    whole, _, cents = num.partition(",")
    if name in _COINS and len(cents) == 2:
        coins = f"{number(int(cents), 'ein')} {_COINS[name]}"
        if not int(re.sub(r"\D", "", whole)):
            return coins
        return f"{_say(whole, 'ein')} {name}" + (f" {number(int(cents))}" if int(cents) else "")
    return f"{_say(num, 'eine' if '/' in name else 'ein')} {_form(name, 1 if num == '1' else 2)}"


# ---------------------------------------------------------------- Regeln

def _with_unit(m: re.Match) -> str:
    per = m["per"]
    if per and per.startswith("100"):
        per = " auf hundert Kilometer"
    elif per:
        per = " pro " + (_form(_UNITS[per], 1) if per in _UNITS else per)
    return _quantity(m["n"], m["unit"]) + (per or "")


def _ordinal(before: str, n: str, noun: str = "") -> str:
    """Ordnungszahl mit der Endung, die das Wort davor verlangt: „am dritten“, „der dritte“, „dritter Januar“."""
    before = re.sub(r"(?:\d{1,3}\.(?:,| und| oder| bis) )+$", "", before)  # „am 1. und 2. Mai“
    words = re.findall(r"\w+", before.lower())[-2:]
    last = words[-1] if words else ""
    if last in ("am", "im", "vom", "zum", "zur", "beim", "ab", "seit", "dem", "den", "des", "einen", "einem", "einer",
                "jeden", "jedem", "diesem", "diesen", "ihrem", "ihren", "seinem", "seinen") \
            or last == "bis" and re.search(r"\b(?:vom|zum|am|im|ab|von)\b", before.lower()) \
            or last == "der" and words[0] in ("in", "an", "auf", "mit", "bei", "von", "nach", "zu", "aus", "seit",
                                              "vor"):
        ending = "en"
    elif last in ("der", "die", "das", "diese", "dieses", "jede", "jedes") or _FEMININE.search(noun):
        ending = "e"
    else:
        ending = "es" if noun in _NEUTER else "er"
    return ordinal(int(n), ending)


def _place(m: re.Match) -> str:
    """„3.“ vor einem Wort: Ordnungszahl – oder das Ende eines Satzes („Es sind 3. Das …“)."""
    before = m.string[:m.start()]
    if m[2] in _STARTS:
        return _ordinal(before, m[1]) + "." if re.search(r"\b(?:am|vom|zum|den|dem)\s$", before.lower()) else m[0]
    return m[0] if _NAMED.search(before) else _ordinal(before, m[1], m[2])


def _date(m: re.Match) -> str:
    day, month, year, before = m["d"], int(m["m"]), m["y"], m.string[:m.start()]
    if not (0 < int(day) < 32 and 0 < month < 13) or not year and not re.search(
            r"\b(?:am|vom|zum|ab|seit|bis|den|dem|der|und|stand:?)\s$", before.lower()):
        return m[0]  # ohne Jahr nur, wenn es wie ein Datum dasteht – sonst ist „3.1.“ eine Version
    return f"{_ordinal(before, day)} {_MONTHS[month - 1]}" + (f" {_say(year)}" if year else "")


def _clock(m: re.Match) -> str:
    """„18:45“ → „achtzehn Uhr fünfundvierzig“, „3:45 min“ → Dauer, „16:9“ und „Maßstab 1:10“ → „… zu …“."""
    first, second, third = int(m["h"]), m["m"], m["s"]
    if len(second) != 2 or first > 24 or int(second) > 59 or not m["unit"] and re.search(
            r"(?:verhältnis|maßstab|format|ergebnis|score|stand|(?<!bei)spiel|gewann|gewonnen|verloren|siegt)\w*\W+"
            r"(?:\w+\W+)?$", m.string[:m.start()], re.I):
        return f"{number(first)} zu {_say(second)}" + (f" zu {_say(third)}" if third else "")
    length = {"h": "Stunde/n", "m": "Minute/n", "M": "Minute/n", "S": "Stunde/n"}.get((m["unit"] or "").strip()[:1])
    parts = [f"{number(first, 'eine')} {_form(length, first)}" if length else f"{number(first, 'ein')} Uhr"]
    if int(second) or third:
        parts.append(number(int(second)))
    if third:
        parts.append(f"und {number(int(third), 'eine')} Sekunden")
    return " ".join(parts)


def _dotted(m: re.Match) -> str:
    """Version oder IP-Adresse; „1.000.000“ bleibt eine Zahl."""
    groups = m[1].split(".")
    if not m[0].startswith("v") and len(groups[0]) < 4 and all(len(g) == 3 for g in groups[1:]) and not (
            len(groups) == 4 and max(map(int, groups)) < 256 and any(map(int, groups[1:]))):
        return m[0]
    return " Punkt ".join(_say(g) for g in groups)


def _range(m: re.Match) -> str:
    """„10–20“ → „10 bis 20“, aber „5 - 3“ → „5 minus 3“."""
    first, last = (float(re.match(r"\d+(?:[.,]\d+)?", x)[0].replace(",", ".")) for x in (m[1], m[2]))
    return f"{m[1]} {'minus' if first > last and ' ' in m[0] else 'bis'} "


def _half(before: str, name: str, noun: str) -> str:
    """„1/2“ vor einer Einheit oder einem Wort: „ein halber Liter“, „nimm einen halben Liter“, „nach einer halben
    Stunde“."""
    dative = re.search(r"\b(?:mit|aus|nach|von|bei|in|seit|vor|zu)\s$", before)
    if "/" in name or not name and _FEMININE.search(noun):
        return "einer halben" if dative else "eine halbe"
    if dative:
        return "einem halben"
    if name.endswith(("gramm", "Pfund", "byte", "Prozent", "Grad", "Watt")) or noun in _NEUTER or noun.endswith("chen"):
        return "ein halbes"
    return "einen halben" if re.search(r"[^\s:]\s*$", before) else "ein halber"


def _roman(m: re.Match) -> str:
    """„Ludwig XIV.“ → „Ludwig der Vierzehnte“, „Kapitel IV“ → „Kapitel vier“."""
    values = [{"I": 1, "V": 5, "X": 10}[c] for c in m["n"]]
    n = sum(-a if a < b else a for a, b in zip(values, values[1:] + [0]))
    if not m["dot"] or _NAMED.search(m["name"] + " "):
        return f"{m['name']} {number(n)}{m['dot']}"
    article = "die" if m["name"].endswith(("a", "e", "eth", "et")) else "der"
    return f"{m['name']} {article} {ordinal(n).capitalize()}"


def _fraction(m: re.Match) -> str:
    whole, top, bottom, name, noun = m["n"], int(m["top"]), int(m["bottom"]), _UNITS.get(m["unit"], ""), m["noun"] or ""
    unit = " " + _form(name, 2 if whole else 1) if name else ""
    if bottom == 2 and top == 1:
        if whole or not (name or noun):
            return (number(int(whole), "ein") if whole else "") + "einhalb" + unit
        return _half(m.string[:m.start()].lower(), name, noun if not name else "") + unit
    if top < bottom and bottom in (3, 4, 8):
        name = {3: "Drittel", 4: "Viertel", 8: "Achtel"}[bottom]
        return (f"{number(int(whole))} " if whole else "") + f"{number(top, 'ein')} {name}" + unit
    if bottom == top + 1 and re.search(r"[A-ZÄÖÜ]\w+\s$", m.string[:m.start()]):  # „Windows 10/11“
        return f"{number(top)} und {number(bottom)}"
    return f"{whole or ''} {number(top)} {'von' if top < bottom else ''} {number(bottom)}" + unit


def _one_to(m: re.Match) -> str:
    """„1 bis 2 Wochen“ → „ein bis zwei Wochen“, aber „von 1 bis 10“ und „Kapitel 1 bis 3“."""
    before = m.string[:m.start()]
    return m[0] if before.lower().endswith("von ") or _NAMED.search(before) else "ein bis "


def _one(m: re.Match) -> str:
    """„1 Datei“ → „eine Datei“, „1 Topf“ → „ein Topf“, aber „Schritt 1 …“ → „eins“."""
    if re.search(r"[A-ZÄÖÜ]\w+\s$", m.string[:m.start()]):
        return "eins "
    return "eine " if _FEMININE.search(m[1]) else "ein "


def _letters(m: re.Match) -> str:
    """Buchstaben neben einem Rechenzeichen: „y = 4ac“ → „Ypsilon gleich vier Ah Zeh“."""
    return " ".join(_LETTERS.get(word.upper(), word) if len(word) == 1 else word for word in m[0].split(" "))


def _power(m: re.Match) -> str:
    """„10⁻³“ → „zehn hoch minus drei“; eine einzelne ¹ ist eine Fußnote."""
    return "" if m[0] == "¹" else " hoch " + "".join({"⁻": "minus ", "⁺": "plus "}.get(c) or str(
        "⁰¹²³⁴⁵⁶⁷⁸⁹ⁿ".index(c)).replace("10", "n") for c in m[0])


def _mixed(m: re.Match) -> str:
    """Buchstaben und Ziffern gemischt: „MP3“ → „Emm-Peh drei“, „1990er“ → „neunzehnhundertneunziger“."""
    if found := re.fullmatch(r"(\d+)(er|mal|fach|x)", m[0]):
        return _say(found[1], "ein") + {"x": "mal"}.get(found[2], found[2])
    return " ".join(_say(run) if run[0].isdecimal() else _spell(run) if run.isupper() or len(run) == 1 else run
                    for run in re.findall(r"\d+|[^\W\d_]+", m[0]))


def _spell(word: str) -> str:
    return _SPOKEN.get(word) or "-".join(_LETTERS.get(c, c) for c in word.upper())


def _capitals(m: re.Match) -> str:
    """Großbuchstaben: Abkürzungen buchstabieren, betonte Wörter („NIE“) und ganze Zeilen in Großschrift vorlesen."""
    word, before, after = m[1], m.string[:m.start()], m.string[m.end():]
    sounds = re.sub(r"SCH|CH|CK", "X", word)
    readable = re.search(r"[AEIOUÄÖÜ]", word) and (len(word) > 4 or word in _WORDS) and not re.match(
        r"(?!STR|SPR|SPL|PFL|PFR)[^AEIOUYÄÖÜ]{3}", sounds)
    loud = len(re.search(r"(?:\b[A-ZÄÖÜ]{2,} )*$", before)[0].split()) + len(
        re.match(r"(?: [A-ZÄÖÜ]{2,}\b)*", after)[0].split()) >= 2
    if word not in _SPOKEN and (readable or loud):
        return m[0].lower()
    return _spell(word) + m[2]


_RULES = [(re.compile(pattern), put) for pattern, put in (
    (r"\^([23])(?![\d.,]*\d)", lambda m: "²³"[int(m[1]) - 2]),  # „5 m^2“
    (r"(?<=[\w)])!(?= [=×÷])", " Fakultät"),
    (r"(?<=[=+-] )(\d+)(?=[a-z]\b)|\b(\d+)(?=[a-z] ?[=+-])", lambda m: m[0] + " "),  # „y = 2x + 3“
    (rf"\b([Pp]ro|[Jj]e|[Pp]er) ({_UNIT})(?![\w²³])|\b([Ii]n) ((?!in)\w{{2,}}[²³]?)(?!\w)", lambda m: m[0] if (
        m[2] or m[4]) not in _UNITS else f"{m[1] or m[3]} {_form(_UNITS[m[2] or m[4]], 1 if m[1] else 2)}"),
    (rf"(?<![\w/.{_LONE}])([ckdm]?m[²³])(?!\w)", lambda m: _UNITS.get(m[1]) or m[0]),  # „Preis je m²“
    (r"(?<=[a-zäöü])[:·](?=in(?:nen)?\b)", " "), (r"\bC\+\+", "Zeh plus plus"),
    (rf"\b({'|'.join(_SOUNDS)})\b", lambda m: _SOUNDS[m[1]]),
    (r"(?<![\w/])([A-Z])/([A-Z])(?![\w/])", lambda m: f"{_LETTERS[m[1]]}-{_LETTERS[m[2]]}"),
    (r"(?<=\d),[-–—]+(?=\s?€)", ""),  # „5,– €“
    (r"(?<![\w+.,])(\+|0)\d[\d /()-]{5,}\d(?!\d|[.,:]\d)", lambda m: ("plus " if m[1] == "+" else "") + _digits(m[0])),
    (r"(?<![\d.,])\d\d(?: \d{4}){3,}(?: \d\d?)?(?![\d.,]\d)|(?<![\w.,])\d{4}(?: \d{4}){2,}(?![\d.,]\d)",
     lambda m: " " + _digits(m[0])),  # IBAN, Kartennummer
    # Daten und Uhrzeiten, davor „bis“
    (r"\b(?P<y>\d{4})-(?P<m>\d\d)-(?P<d>\d\d)\b", _date), (r"(?<=\d)\.\s?[–-]\s?(?=\d{1,2}\.\s)", ". bis "),
    (r"(?<![\w.,:-])(\d+(?:[.,:]\d+)*\.?(?:\s?[%€°])?)\s?[–-]\s?(?=(\d+(?:,\d+)?))(?!\d+-\d)", _range),
    (r"(?<![\w.,:-])1 bis (?=\d+(?:,\d+)?\s?[A-Za-zÄÖÜäöü])", _one_to), (r"(?<![\w.,-])1-(?=[A-ZÄÖÜ])", "Ein-"),
    (r"\b(Mo|Di|Mi|Do|Fr|Sa|So)\.?\s?[–-]\s?(Mo|Di|Mi|Do|Fr|Sa|So)\b\.?",
     lambda m: f"{_DAYS[m[1]]} bis {_DAYS[m[2]]}"),
    (r"(?<![\w.])(?P<d>\d{1,2})\.\s?(?P<m>\d{1,2})\.\s?(?P<y>\d{4})(?!\d)", _date),
    (r"(?<![\w.])(?P<d>\d\d)\.(?P<m>\d\d)\.(?P<y>\d\d)(?![\d.])", _date),
    (r"(?<![\w.])(?P<d>\d{1,2})\.(?P<m>\d{1,2})\.(?P<y>)(?!\d)", _date),
    (r"(?<=\d\. )(Jan|Feb|Mrz|Apr|Jun|Jul|Aug|Sept?|Okt|Nov|Dez)\.",
     lambda m: next((x for x in _MONTHS if x.startswith(m[1][:3])), "März")),
    (r"(?<![\d:.,])(?P<h>\d{1,3}):(?P<m>\d{1,7})(?::(?P<s>\d\d))?"
     r"(?P<unit>\s?(?:Uhr|h|Stunden|Std\.|min|Min\.|Minuten)\b)?(?![\d:])", _clock),
    (r"(?<![\d:.,])(?P<h>\d{1,2})\.(?P<m>[0-5]\d)(?P<s>)(?P<unit>\s?Uhr)\b", _clock),
    (r"\bv?(\d+(?:\.\d+){2,})(?!\d|,\d)", _dotted), (r"\bv(\d+(?:\.\d+)?)\b", lambda m: _say(m[1])),
    (r"(?P<name>\b[A-ZÄÖÜ][a-zäöüß]+) (?P<n>X{0,3}(?:I[XV]|V?I{1,3})|(?:V|X{1,3}V?)(?=\.))(?P<dot>\.?)(?![\w-])",
     _roman), (r"(?P<name>\b(?:und|oder|bis)) (?P<n>X{0,2}(?:I[XV]|V?I{2,3}|VI))(?P<dot>)(?![\w.-])", _roman),
    # Mengen
    (r"(?:(?<=[\s(:])|^)[-–](?=\d)", "minus "), (r"(?:(?<=[\s(:])|^)\+(?=\d)", "plus "), (r"\s?±\s?", " plus minus "),
    (r"(?<=\d)\s/\s(?=\d)|\s?÷\s?", " geteilt durch "), (r"(?<=\d)\+(?!\+)", " plus "),
    (r"(?:\bWurzel )?√\s?", "Wurzel aus "), (r"(?<=[\d ][a-z]) [–-] (?=\d|[a-z]\b)", " minus "),
    (rf"([€$£])\s?({_NUM})\s?(?:[–-]|bis)\s?\1\s?(?=\d)", r"\2 bis \1"),
    (rf"([€$£])\s?({_NUM})", lambda m: _quantity(m[2], m[1])),
    (rf"(?<![\w/.,])(?:(?P<n>\d+)\s)?(?P<top>\d+)/(?P<bottom>\d+)(?![\w/])(?:\s?(?P<unit>{_UNIT})(?![\w²³]))?"
     r"(?=(?:\s(?P<noun>[A-ZÄÖÜ][a-zäöüß]+))?)", _fraction),
    (rf"(?<![\w.,/])(?P<n>{_NUM})[\s-]?(?P<unit>{_UNIT})(?:/(?P<per>100\s?km\b|[A-Za-zäöü]+[²³]?))?(?![\w²³])",
     _with_unit), (r"[⁻⁺]?[⁰¹²³⁴⁵⁶⁷⁸⁹ⁿ]+", _power),
    (r"(?<![\w.,])(\d{1,3})\.(?=\s+([^\W\d_]+))", _place),
    (r"(?<=\b[DdVvZz][eou][mnr] )(\d{1,3})\.(?=$|[,;)])", lambda m: _ordinal(m.string[:m.start()], m[1])),
    (r"(?<![\w.,-])1\s(?=([A-ZÄÖÜ][a-zäöüß]+))", _one), (r"(?<=\d)\s?[x×]\s?(?=\d)", " mal "),
    (rf"(?<![\w/])({_UNIT})/(h|s|min|kg|l|m²|m³)(?![\w/])",
     lambda m: f"{_form(_UNITS[m[1]], 2)} pro {_form(_UNITS[m[2]], 1)}"),
    (r"(?<=[a-zäöü])/(h|s|min)\b", lambda m: " pro " + _form(_UNITS[m[1]], 1)),
    (r"\b(?=\w*\d)(?=\w*[^\W\d_])\w+", _mixed), (_NUM, lambda m: _say(m[0])),
    # Buchstaben und Zeichen
    (r"-/(?=[A-ZÄÖÜ])", "- und "), (r"(?<=[a-zäöüß])/(?=[A-ZÄÖÜ][a-zäöü])", ", "), (r"\s\+\s", " plus "),
    (r"(?<=\w)\.([A-Za-zÄÖÜäöü]+)", lambda m: " Punkt " + _ENDINGS.get(m[1], m[1])),
    (r"(?<![\w])([A-ZÄÖÜ]{2,})(s?)(?![^\W_])", _capitals),
    (r"(?:(?<=\w )|(?<=-))([A-Z])(?![\w'])(?!\.\s?\w)", lambda m: _LETTERS[m[1]]),
    (r"(?<!\w)-{1,2}(?=\w)", ""), (r"\s[–—-]+\s", ", "), (r"\s*&\s*", " und "), (r"\s=\s", " gleich "),
    (r"≈\s?", "ungefähr "), (r"(?<=\b\w )≥\s?", "größer gleich "), (r"(?<=\b\w )≤\s?", "kleiner gleich "),
    (r"(?<=\b\w )>\s?", "größer als "), (r"(?<=\b\w )<\s?", "kleiner als "),
    (r"≥\s?", "mindestens "), (r"≤\s?", "höchstens "), (r">\s?", "mehr als "), (r"<\s?", "weniger als "),
    (rf"[{''.join(_GREEK)}]", lambda m: f" {_GREEK[m[0]]} "), (r"(?:\bSumme )?∑", " Summe "),
    (r"(?:\bProdukt )?∏", " Produkt "), (r"(?:\bIntegral )?∫", " Integral "), (r"\s?⌊", " von "),
    (r"\s?⌋\s?", " bis "), (r"∈", " aus "),
    (rf"{_LONE}?\b([a-zA-Z])('?)\({_LONE}?([a-zA-Z])\)",  # „f'(x)“
     lambda m: f"{_LETTERS[m[1].upper()]}{' Strich' * len(m[2])} von {_LETTERS[m[3].upper()]}"),
    (r"(?<!\w)µ(?!\w)", "Mü"),
    (r"\s?≠\s?", " ungleich "), (r"∞", " unendlich "), (r"(?<=\w)·(?=\w)", " mal "),
    (r"\s?×\s?", " mal "), (r"\^", " hoch "), (r"@", " ät "),
    (r"€", " Euro"), (r"\$", " Dollar"), (r"%", " Prozent"), (r"°", " Grad"), (r"[\\/_=+•·{}\[\]–—]", " "),
    (rf"{_LONE}([a-zA-Z])", lambda m: _LETTERS[m[1].upper()]),
    (r"(?<![\w'.])(?:[a-zA-Z] )+(?=(?:gleich|ungleich|plus|minus|mal|geteilt|hoch|größer|kleiner|ungefähr)\b)",
     _letters),
    (r"\b(?:gleich|plus|minus|mal|geteilt durch|Wurzel aus|als|hoch)(?: [a-zA-Z](?![\w']|\.\s?\w))+", _letters),
    (r"\s+(?=[,.;:!?)])", ""), (r"(?<=\()\s+", ""), (r"(?<!\.)\.\.(?!\.)", "."))]
_RULES_EN = [(re.compile(pattern), put) for pattern, put in (  # Zahlen, Einheiten und Beträge liest die Stimme selbst
    (r"(?<=[\w)])!(?= [=×÷])", " factorial"),
    (r"[⁻⁺][⁰¹²³⁴⁵⁶⁷⁸⁹ⁿ]+|[⁰¹²³⁴⁵⁶⁷⁸⁹ⁿ]{2,}|[⁰¹⁴⁵⁶⁷⁸⁹ⁿ]",
     lambda m: _power(m).replace("hoch", "to the power of")), (r"²", " squared"), (r"³", " cubed"),
    (r"\^", " to the power of "), (r"≤\s?", "at most "), (r"≥\s?", "at least "), (r"<\s?", "less than "),
    (r">\s?", "more than "), (r"\s?≠\s?", " not equal to "), (r"[≈~]\s?", "about "), (r"\s?[×·]\s?", " times "),
    (r"\s?÷\s?", " divided by "), (r"\s?±\s?", " plus or minus "), (r"√\s?", "square root of "), (r"∞", "infinity"),
    (rf"[{''.join(_GREEK)}]", lambda m: f" {_GREEK[m[0]]} "), (r"(?:\bsum )?∑", " sum "),
    (r"(?:\bproduct )?∏", " product "), (r"(?:\bintegral )?∫", " integral "), (r"\s?⌊", " from "),
    (r"\s?⌋\s?", " to "), (r"∈", " in "), (_LONE, ""), (r"\s=\s", " equals "), (r"\s\+\s", " plus "),
    (r"(?<=\d)\s?–\s?(?=\d)", " to "), (r"\b([a-zA-Z])\((\w)\)", r"\1 of \2"),
    (r"\s[–—-]+\s", ", "), (r"[–—]", "-"), (r"\s+(?=[,.;:!?)])", ""))]
_CHARS = str.maketrans({**dict.fromkeys("„“”»«\"", None), "‚": "'", "‘": "'", "’": "'", "−": "-", "‑": "-", "…": "...",
                        "½": " 1/2", "¼": " 1/4", "¾": " 3/4", "⅓": " 1/3", "⅔": " 2/3", "μ": "µ", "\xad": None,
                        **{chr(0x2080 + i): str(i) for i in range(10)}})


def spoken(text: str, language: str = "de") -> str:
    """Ein Satz, wie man ihn vorliest. Englisch bleibt, wie es ist – das lesen die Stimmen von selbst richtig."""
    text = re.sub(r"[\u2e80-\u9fff\uac00-\ud7af\uf900-\ufaff]+", " ", text).translate(_CHARS)  # ohne Chinesisch & Co.
    if language != "de":
        for pattern, put in _RULES_EN:
            text = pattern.sub(put, text)
        return " ".join(text.split())
    end = text.rstrip().endswith(".")
    for pattern, full in ABBREVIATIONS:
        text = re.sub(pattern, full, text)
    for pattern, put in _RULES:
        text = pattern.sub(put, text)
    text = " ".join(text.split())
    return text + "." if end and text[-1:].isalpha() else text  # „usw.“ am Ende


# ---------------------------------------------------------------- Sprache erkennen

_GERMAN = set("der die das und ist nicht mit sich ein eine einen einem auf für dem den des ich du sie es zu von im "
              "auch wie aber noch wir ihr kann hast hat habe haben bin sind oder wenn dann hier dir dich mir mich bei "
              "nach wird werden wurde zum zur als alles ganz klar gut sehr nur mehr muss immer jetzt schon kein keine "
              "diese dieser dieses mein dein deine bitte danke ja nein soll unter vor aus bis daran dafür dabei damit "
              "weil ob".split())
_ENGLISH = set("the and is not with of to that it for you he she are this your can have has my we what how be would do "
               "does from or if there here let i'm it's you're don't i all good very more yes no please thanks sure "
               "should could which these those they their by at on but into than then when who why where about just "
               "its it'll that's let's".split())


def language_of(text: str, otherwise: str = "de") -> str:
    """„de“ oder „en“ nach den häufigen kleinen Wörtern; otherwise, wenn der Text nichts verrät."""
    words = re.findall(r"[a-zäöüß']+", text.lower().replace("’", "'"))
    german = sum(w in _GERMAN for w in words) + bool(re.search("[äöüß]", text.lower()))
    english = sum(w in _ENGLISH for w in words)
    return otherwise if german == english else "de" if german > english else "en"
