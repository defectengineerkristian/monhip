"""Tests für app/vorlesetext.py: deutscher Text, wie man ihn vorliest, und die Sprache eines Satzes –
python -m unittest discover -s progress/tests -p test_vorlesetext.py"""

import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "app"))

import hoerbuchtext
import vorlesetext as v


class Spoken(unittest.TestCase):
    def check(self, pairs: dict):
        for text, expected in pairs.items():
            with self.subTest(text=text):
                self.assertEqual(v.spoken(text), expected)

    def test_numbers(self):
        for n, expected in {0: "null", 1: "eins", 16: "sechzehn", 21: "einundzwanzig", 100: "einhundert",
                            101: "einhunderteins", 999: "neunhundertneunundneunzig", 1000: "tausend",
                            21001: "einundzwanzigtausend eins", 1_000_000: "eine Million",
                            2_500_000_000: "zwei Milliarden fünfhundert Millionen"}.items():
            with self.subTest(n=n):
                self.assertEqual(v.number(n), expected)
        for n, expected in {1: "erste", 3: "dritte", 7: "siebte", 8: "achte", 12: "zwölfte", 20: "zwanzigste",
                            101: "einhunderterste"}.items():
            with self.subTest(ordinal=n):
                self.assertEqual(v.ordinal(n), expected)
        self.check({
            "Es waren 1.000.000 Menschen und 12345 Dateien.":
                "Es waren eine Million Menschen und zwölftausend dreihundertfünfundvierzig Dateien.",
            "Die Zahl 3,14 und −5": "Die Zahl drei Komma eins vier und minus fünf",
            "Friedrich regierte von 1740 bis 1786.":
                "Friedrich regierte von siebzehnhundertvierzig bis siebzehnhundertsechsundachtzig.",
            "Ruf an unter 0151 23456789.":
                "Ruf an unter null eins fünf eins zwei drei vier fünf sechs sieben acht neun.",
            "1 Datei und 1 Topf, Schritt 1": "eine Datei und ein Topf, Schritt eins"})

    def test_money_and_units(self):
        self.check({
            "Das kostet 1.249,50 €, rund 15 % mehr.":
                "Das kostet tausend zweihundertneunundvierzig Euro fünfzig, rund fünfzehn Prozent mehr.",
            "0,99 €, 5,– €, $5, 1 Mio. €": "neunundneunzig Cent, fünf Euro, fünf Dollar, eine Million Euro",
            "2 TB, 16 GB RAM, 50 MB/s": "zwei Terabyte, sechzehn Gigabyte Ramm, fünfzig Megabyte pro Sekunde",
            "20 °C, 25 m², 1 h, 2 h": "zwanzig Grad Celsius, fünfundzwanzig Quadratmeter, eine Stunde, zwei Stunden",
            "7,5 l/100 km bei 100 km/h":
                "sieben Komma fünf Liter auf hundert Kilometer bei einhundert Kilometer pro Stunde",
            "Nimm 1/2 TL Salz, 1/2 Ei, 3/4 l Milch und 2 1/2 Tassen Mehl.":
                "Nimm einen halben Teelöffel Salz, ein halbes Ei, drei Viertel Liter Milch und zweieinhalb Tassen "
                "Mehl.",
            "½ TL Salz, nach 1/2 h": "ein halber Teelöffel Salz, nach einer halben Stunde"})

    def test_dates_and_times(self):
        self.check({
            "Am 3. Januar 2027 um 18:45 Uhr.": "Am dritten Januar zweitausend siebenundzwanzig um achtzehn Uhr "
                                               "fünfundvierzig.",
            "Vom 1.–3. Mai bis zum 2027-01-15.": "Vom ersten bis dritten Mai bis zum fünfzehnten Januar zweitausend "
                                                "siebenundzwanzig.",
            "Am 3.1. geht es los.": "Am dritten Januar geht es los.",
            "9:00–17:30 Uhr, Mo–Fr": "neun Uhr bis siebzehn Uhr dreißig, Montag bis Freitag",
            "Im 21. Jahrhundert, der 2. Platz, zum 1. Mal":
                "Im einundzwanzigsten Jahrhundert, der zweite Platz, zum ersten Mal",
            "Es sind 5. Das ist viel.": "Es sind fünf. Das ist viel.",
            "Die Laufzeit ist 3:45 min, das Verhältnis 16:9, das Spiel endete 3:2.":
                "Die Laufzeit ist drei Minuten fünfundvierzig, das Verhältnis sechzehn zu neun, das Spiel endete drei "
                "zu zwei.",
            "Die Chance ist 1:1000.": "Die Chance ist eins zu tausend.",
            "Beispiel 14:30, das Heimspiel 2:10": "Beispiel vierzehn Uhr dreißig, das Heimspiel zwei zu zehn"})

    def test_other_ways_to_write_dates(self):
        self.check({
            "vom 1.–3. Mai, vom 30. – 2. Juni": "vom ersten bis dritten Mai, vom dreißigsten bis zweiten Juni",
            "am 5.1.2027 und am 24.12.26": "am fünften Januar zweitausend siebenundzwanzig und am vierundzwanzigsten "
                                           "Dezember sechsundzwanzig",
            "am 3. Jan. 2027 um 18.45 Uhr": "am dritten Januar zweitausend siebenundzwanzig um achtzehn Uhr "
                                            "fünfundvierzig"})

    def test_roman_numerals(self):
        self.check({
            "Ludwig XIV. regierte lange, Elisabeth II. auch. Das war Heinrich VIII.":
                "Ludwig der Vierzehnte regierte lange, Elisabeth die Zweite auch. Das war Heinrich der Achte.",
            "Kapitel IV, Faust I, Typ II und III": "Kapitel vier, Faust eins, Typ zwei und drei",
            "Modell X und Größe XL": "Modell Iks und Größe Iks-Ell"})

    def test_versions_and_files(self):
        self.check({
            "Python 3.13 und v0.2.0": "Python drei Punkt dreizehn und null Punkt zwei Punkt null",
            "Version 2.0.1, ab Windows 10/11": "Version zwei Punkt null Punkt eins, ab Windows zehn und elf",
            "Öffne 10.0.0.1.": "Öffne zehn Punkt null Punkt null Punkt eins.",
            "config.json, setup.py, heise.de":
                "config Punkt Jason, setup Punkt Peh-Ypsilon, heise Punkt Deh-Eh"})

    def test_abbreviations_and_capitals(self):
        self.check({
            "z. B. bzw. d. h. ca. 3": "zum Beispiel beziehungsweise das heißt circa drei",
            "Die GPU, PCs und LKWs der GmbH": "Die Geh-Peh-Uh, Peh-Zehs und Ell-Kah-Wehs der Geh-Emm-Beh-Hah",
            "WLAN, TÜV, USB-C und MP3": "Weh-Lann, Tüff, Uh-Ess-Beh-Zeh und Emm-Peh drei",
            "I/O, IPv6 und ChatGPT": "Ih-Oh, Ih-Peh-Vau sechs und Chat-Geh-Peh-Teh",
            "Abb. 4 und Tab. 2": "Abbildung vier und Tabelle zwei",
            "Arbeit vs. Freizeit, Miete etc.": "Arbeit versus Freizeit, Miete et cetera.",
            "am 1. und 2. Mai, der 1., 2. und 3. Platz":
                "am ersten und zweiten Mai, der erste, zweite und dritte Platz",
            "im sog. Archiv, der sog. Mond": "im sogenannten Archiv, der sogenannte Mond",
            "Eva Kern, geb. Lang, geb. am 3. Mai": "Eva Kern, geborene Lang, geboren am dritten Mai",
            "Das ist NICHT egal, NIE vergessen, WICHTIG!": "Das ist nicht egal, nie vergessen, wichtig!",
            "KAPITEL EINS DER START": "kapitel eins der start",
            "§ 12 Abs. 3 BGB, Dr. Müller, Hauptstr. 5":
                "Paragraf zwölf Absatz drei Beh-Geh-Beh, Doktor Müller, Hauptstraße fünf"})

    def test_signs(self):
        self.check({
            "Klick auf „Update“ – danach neu starten": "Klick auf Update, danach neu starten",
            "5 + 3 = 8, a & b, ≈5 GB": "fünf plus drei gleich acht, a und b, ungefähr fünf Gigabyte",
            "45 Tokens/s, in km/h, aber und/oder":
                "fünfundvierzig Tokens pro Sekunde, in Kilometer pro Stunde, aber und oder",
            "10 / 2, 5+3, 8+, √16 ≠ 5": "zehn geteilt durch zwei, fünf plus drei, acht plus, Wurzel aus sechzehn "
                                        "ungleich fünf",
            "Alle Nutzer:innen und Lehrer·in": "Alle Nutzer innen und Lehrer in",
            "alle 1–2 Wochen, von 1 bis 10, Kapitel 1–3":
                "alle ein bis zwei Wochen, von eins bis zehn, Kapitel eins bis drei",
            "Ein 1-Liter-Topf, die 3-2-1-Regel": "Ein Ein-Liter-Topf, die drei-zwei-eins-Regel",
            "Ober-/Unterhitze mit Honig/Zucker": "Ober- und Unterhitze mit Honig, Zucker",
            "Drücke Windows + I": "Drücke Windows plus Ih",
            "start.bat und Setup.exe": "start Punkt Beh-Ah-Teh und Setup Punkt Eh-Iks-Eh",
            "3² + 2³, 10⁻³ und 2¹⁰, siehe unten¹":
                "drei hoch zwei plus zwei hoch drei, zehn hoch minus drei und zwei hoch zehn, siehe unten",
            "DE12 3456 7890 1234 5678 90": "Deh-Eh eins zwei drei vier fünf sechs sieben acht neun null eins zwei drei "
                                           "vier fünf sechs sieben acht neun null",
            "10–20, 5 - 3, 3x täglich, 1920x1080":
                "zehn bis zwanzig, fünf minus drei, dreimal täglich, neunzehnhundertzwanzig mal tausend achtzig"})

    def test_rare_signs(self):
        self.check({
            "C++ mit v3.1 und v2": "Zeh plus plus mit drei Punkt eins und zwei",
            "Ruf an: 0221 123456 oder +49 221 123456.":
                "Ruf an: null zwei zwei eins eins zwei drei vier fünf sechs oder plus vier neun zwei zwei eins eins "
                "zwei drei vier fünf sechs.",
            "bei +5 °C, mit ±3 mm": "bei plus fünf Grad Celsius, mit plus minus drei Millimeter",
            "ab ≥ 5 GB, bei ≤ 3 m, ∞": "ab mindestens fünf Gigabyte, bei höchstens drei Meter, unendlich",
            "Anteil > 90 %, in < 5 min": "Anteil mehr als neunzig Prozent, in weniger als fünf Minuten",
            "5 × 3, 2^8, 20 m^2, 5 ± 0,1": "fünf mal drei, zwei hoch acht, zwanzig Quadratmeter, fünf plus minus null "
                                           "Komma eins",
            "Preis pro m², in GB, je kWh, in A": "Preis pro Quadratmeter, in Gigabyte, je Kilowattstunde, in Ah",
            "Wie viele m² und wie viele km/h?": "Wie viele Quadratmeter und wie viele Kilometer pro Stunde?",
            "für $5 bis $10, $5-$10": "für fünf bis zehn Dollar, fünf bis zehn Dollar",
            "max@web.de --help": "max ät web Punkt Deh-Eh help",
            "in $ und % und °": "in Dollar und Prozent und Grad",
            "Ende.. Neu": "Ende. Neu"})

    def test_formulas_without_latex(self):
        self.check({
            "y = 2x + 3, 3x täglich": "Ypsilon gleich zwei Iks plus drei, dreimal täglich",
            "a² + b² = c²": "Ah hoch zwei plus Beh hoch zwei gleich Zeh hoch zwei",
            "3! = 6, toll!": "drei Fakultät gleich sechs, toll!",
            "F = m·a, x ≤ 5, y ≥ 3, r > 2, t < 1":
                "Eff gleich Emm mal Ah, Iks kleiner gleich fünf, Ypsilon größer gleich drei, Err größer als zwei, Teh "
                "kleiner als eins",
            "f'(x) = 2x - 3": "Eff Strich von Iks gleich zwei Iks minus drei",
            "von a nach b, die x-Achse, (λ) und µ": "von a nach b, die x-Achse, (Lambda) und Mü",
            "∏ n, das Integral ∫ x, n ∈ N": "Produkt n, das Integral x, n aus N"})

    def test_formulas_in_latex(self):
        for tex, signs, expected in (
                (r"Es gilt $E = mc^2$.", "Es gilt E = m c².", "Es gilt Eh gleich Emm Zeh hoch zwei."),
                (r"\( x = \frac{-b \pm \sqrt{b^2 - 4ac}}{2a} \)", "x = minus b ± √b² minus 4 a c ÷ 2 a",
                 "Iks gleich minus Beh plus minus Wurzel aus Beh hoch zwei minus vier Ah Zeh geteilt durch zwei Ah"),
                (r"$$A = \pi \cdot r^2 \approx 78{,}54\,\text{cm}^2$$", "A = π × r² ≈ 78,54 cm²",
                 "Ah gleich Pi mal Err hoch zwei ungefähr achtundsiebzig Komma fünf vier Quadratzentimeter"),
                (r"\[ \frac{1}{2} + \frac{5}{7} \neq 10^{-3} \]", "1/2 plus 5 ÷ 7 ≠ 10⁻³",
                 "einhalb plus fünf geteilt durch sieben ungleich zehn hoch minus drei"),
                (r"\alpha = 45^\circ \leq x_1", "α = 45° ≤ x 1",
                 "Alpha gleich fünfundvierzig Grad höchstens Iks eins"),
                (r"Die Summe $\sum_{i=1}^{n} i$", "Die Summe ∑ ⌊i = 1⌋n, i",
                 "Die Summe von Ih gleich eins bis Enn, Ih"),
                (r"wobei $m$ und $f(x)$", "wobei m und f(x)", "wobei Emm und Eff von Iks")):
            with self.subTest(tex=tex):
                found = v.formulas(tex)
                self.assertEqual(" ".join(found.replace(v._LONE, "").split()), signs)
                self.assertEqual(v.spoken(found), expected)
        for text in ("von $20 bis $30, also 5$ und 10$", r"in C:\temp\pi\text", "Das kostet 5 $.", "ganz normal"):
            self.assertEqual(v.formulas(text), text)

    def test_signs_in_english(self):
        for text, expected in {
                "We need x ≤ 5, y ≥ 3 and < 20 % – about ≈ 7.":
                    "We need x at most 5, y at least 3 and less than 20 %, about about 7.",
                "a² + 2³ = 10⁻³ × 5 ÷ 2":
                    "a squared plus 2 cubed equals 10 to the power of minus 3 times 5 divided by 2",
                "x ≠ y, 5 ± 2, √16, 10–20, ∞": "x not equal to y, 5 plus or minus 2, square root of 16, 10 to 20, "
                                               "infinity",
                "2^8 > 2 — well-known": "2 to the power of 8 more than 2, well-known",
                "3! = 6, great!": "3 factorial equals 6, great!",
                "∏ n, the ∫ x, n ∈ N, so—yes, it is π.": "product n, the integral x, n in N, so-yes, it is Pi.",
                v.formulas(r"$f(x) = \pi x$, $\sum_{i=1}^{n} i$"):
                    "f of x equals Pi x, sum from i equals 1 to n, i"}.items():
            with self.subTest(text=text):
                self.assertEqual(v.spoken(text, "en"), expected)

    def test_more_abbreviations(self):
        self.check({
            "u. a. Obst, v. a. Äpfel, z. T. reif, i. d. R. süß u. Ä.":
                "unter anderem Obst, vor allem Äpfel, zum Teil reif, in der Regel süß und Ähnliches.",
            "s. o., s. u., m. E. gut, u. U. nicht, o. Ä.":
                "siehe oben, siehe unten, meines Erachtens gut, unter Umständen nicht, oder Ähnliches.",
            "44 v. Chr. bis 50 n. Chr., Fuchs e. V.":
                "vierundvierzig vor Christus bis fünfzig nach Christus, Fuchs eingetragener Verein.",
            "vgl. S. 5, Nr. 3, Kap. 2, Art. 1, Bd. 4, §§ 3 und 4":
                "vergleiche Seite fünf, Nummer drei, Kapitel zwei, Artikel eins, Band vier, Paragrafen drei und vier",
            "ggf. mind. 2, max. 9, min. 3, evtl. inkl. Salz zzgl. Versand":
                "gegebenenfalls mindestens zwei, maximal neun, mindestens drei, eventuell inklusive Salz zuzüglich "
                "Versand",
            "Prof. Kern, Hr. Lang, Fr. Kurz, Hauptstr. 5, Str. 7, Tel. 5":
                "Professor Kern, Herr Lang, Frau Kurz, Hauptstraße fünf, Straße sieben, Telefon fünf",
            "bspw. zzt. im 19. Jh. usw.": "beispielsweise zurzeit im neunzehnten Jahrhundert und so weiter.",
            "3 Mrd. Jahre, tägl. ggü. Köln, o. g. Werke u. v. m.":
                "drei Milliarden Jahre, täglich gegenüber Köln, oben genannte Werke und vieles mehr."})

    def test_ordinary_text_stays_as_it_is(self):
        for text in ("Der Zug fährt heute leider nicht.", "Öffne die Einstellungen; klicke dann auf Speichern!",
                     "Was meinst du: Ja oder nein?", "Ich komme mit dem Python-Skript zurecht."):
            self.assertEqual(v.spoken(text), text)

    def test_english_keeps_its_numbers(self):
        self.assertEqual(v.spoken("It’s “only” 5 GB, e.g. on   May 3.", "en"), "It's only 5 GB, e.g. on May 3.")

    def test_everything_gets_through_quickly(self):
        """Kein Zeichen bringt die Regeln zum Absturz, kein Text lässt sie hängen."""
        start = time.monotonic()
        for text in ("1" * 400, "1." * 200, "1 " * 200, "A" * 400, "A B " * 100, "9:" * 200, "1/2 " * 100, "-" * 400,
                     "".join(map(chr, range(0x20, 0x2100))), "0", "", " ", "²", "1.", "€", "10^" * 50):
            self.assertIsInstance(v.spoken(text), str)
            self.assertIsInstance(v.spoken(text, "en"), str)
        self.assertLess(time.monotonic() - start, 5)

    def test_audiobooks_use_the_same_abbreviations(self):
        self.assertIs(hoerbuchtext.ABBREVIATIONS, v.ABBREVIATIONS)


class Language(unittest.TestCase):
    def test_small_words_tell_the_language(self):
        for text, expected in {"Was ist in der Box?": "de", "Hello! How can I help you?": "en",
                               "Here is the answer.": "en", "Der Befehl heißt git push.": "de",
                               "Öffne Port 8080.": "de", "Das ist the best.": "de", "Sure, no problem!": "en",
                               "Okay!": "?", "42": "?", "": "?"}.items():
            with self.subTest(text=text):
                self.assertEqual(v.language_of(text, "?"), expected)


if __name__ == "__main__":
    unittest.main()
