# Monhip – Fortschritt

Was in welcher Version neu ist, neueste zuerst. Neues kommt oben unter „Seit vX“ (bis zum nächsten Release).

## Grundsatz
- **Linux:** Jede Neuerung gibt es auch für Linux. Systemabhängiges gehört nach `app/plattform.py` bzw. in einen
  Linux-Zweig; braucht Linux ein Systempaket, steht es in der Paketliste der README und im Paket. Geht etwas unter
  Linux nicht oder anders, steht das hier.
- **Tests:** Neue Funktionen bekommen Tests, die auf Windows und Linux laufen (bei jedem Push auf GitHub).
- **Kurz halten:** Je Neuerung ein Stichpunkt mit Datum (TT.MM.JJJJ), höchstens zwei Zeilen – was neu ist, nicht wie
  es gebaut ist. Keine Messwerte, Namen, Pfade oder Hardware-Angaben.
- **Commits** sagen in einer Zeile, was sich geändert hat (z. B. „Update-Dialog: Hinweis zu „Nein danke“ entfernt“).
  **Release-Texte** nennen die Neuerungen kurz, in wenigen Sätzen.
- **Ordner im Repository:** `Monhip.pyw`, `app/`, `README.md`, `installer/` (nur `Monhip-Setup.exe` und
  `monhip_<Version>_all.deb`) und `progress/` (diese Datei, `tests/`, `tools/`). Die Quellen der Installer bleiben
  auf dem Entwicklungsrechner.

## Seit v0.2.0
- 02.01.2027: Ein Klick auf die Kontextanzeige unter der Eingabe bietet „Jetzt komprimieren“ an: Das Modell arbeitet
  danach mit einer Zusammenfassung weiter, zu lesen bleibt alles. Im Teamwork gilt es für deine eigene KI.
- 02.01.2027: Einstellungen → „Werkzeuge“ ist schlichter: ein Knopf für die Standard-Werkzeuge, einer für die von der
  KI geschriebenen. Dort steht, wann und von welcher KI jedes entwickelt wurde.
- 02.01.2027: Im Chat leuchtet jede Werkzeug-Zeile unter der Maus für sich auf, und bei bearbeiteten Nachrichten steht
  die Zahl zwischen den Pfeilen auf gleicher Höhe.
- 02.01.2027: „Vorlesen“ hat zehn neue Stimmen, die Deutsch und Englisch sprechen (Supertonic 3, ohne Grafikspeicher).
  In den Einstellungen unter „Sprache“ suchst du dir mit „Anhören“ eine aus.
- 02.01.2027: Deutsche Antworten liest keine englische Stimme mehr vor. Zahlen, Preise, Uhrzeiten, Abkürzungen und
  Formeln spricht Monhip jetzt richtig aus, auch mit den bisherigen deutschen Stimmen.
- 02.01.2027: Hörbücher: Auf PCs ohne NVIDIA-Grafikkarte lädt Monhip jetzt das Programm, das auf jedem Prozessor
  läuft. Das bisherige stürzte ohne AVX-512 ab.
- 02.01.2027: Im Chat bestellt das Modell Grafiken für Spiele und Webseiten beim Bildmodell: freigestellte Figuren in
  mehreren Haltungen, nahtlose Texturen, endlose Hintergründe. Das Umladen der Modelle übernimmt Monhip.

## v0.2.0
- 02.01.2027: Beim Diktieren steht der Text jetzt schon im Nachrichtenfeld, während du sprichst. Graue Wörter können
  sich noch ändern, „Senden“ wartet auf die letzten.

## v0.1.9
- 01.01.2027: „Browser startet …“ liegt unter Windows nicht mehr über der Seite, wenn du eine neue Adresse oder einen
  neuen Tab öffnest oder den Browser wieder aufklappst.
- 01.01.2027: Die Breite des Browsers in der Seitenleiste stellst du jetzt selbst ein: Zieh die Kante zum Chat mit der
  Maus. Monhip merkt sie sich, ein Doppelklick auf die Kante stellt die übliche Breite wieder her.
- 01.01.2027: Ist im Fenster wenig Platz, macht sich der Browser jetzt von selbst schmaler, damit der Chat lesbar
  bleibt. Seine Hinweise werden nicht mehr abgeschnitten.
- 01.01.2027: Im schmalen Chat bleiben Modellauswahl und Knöpfe jetzt an ihrem Platz. Lange Titel und Modellnamen enden
  mit „…“, ganz stehen sie dann im Hinweis unter der Maus.
- 01.01.2027: Markierte Einträge in den Listen der Seitenleisten haben jetzt runde Ecken, zum Beispiel in der Chatliste.

## v0.1.8
- 01.01.2027: Diktate und Aufnahmen schreibt jetzt Cohere Transcribe 2 Nano ab statt Whisper, ohne „ähm“ und ohne
  Grafikspeicher, auch unter Linux und macOS. Das Modell lädst du beim ersten Diktat einmal herunter.
- 01.01.2027: Bei Stille erfindet die Spracherkennung keinen Text mehr, und in langen Aufnahmen gehen keine Sätze mehr
  verloren. Alte Whisper-Dateien löschst du in den Einstellungen unter „Sprache“.
- 01.01.2027: Unter Windows läuft der Browser in der Seitenleiste jetzt mit Firefox statt mit Edge. Firefox muss dafür
  installiert sein, dein eigenes Profil bleibt unberührt. In Monhip meldest du dich auf Websites einmal neu an.
- 01.01.2027: Auch sonst benutzt Monhip kein Edge mehr: Selbst gebaute Webseiten sieht sich die KI in Firefox, Chrome,
  Chromium oder Brave an.
- 01.01.2027: Der Browser speichert Downloads im Ordner „Downloads“ und zeigt ihren Stand. Strg+F sucht auf der Seite, F5
  lädt sie neu, und die rechte Maustaste öffnet ein Menü.
- 01.01.2027: Unter Linux liest und bedient die KI auch Seiten, die fremde Skripte verbieten, etwa GitHub.
- 01.01.2027: Links aus Antworten und Quellen öffnen im Browser der Seitenleiste, mit „Suchen über Tor“ also über Tor.
- 01.01.2027: Die KI liest jetzt auch Webseiten, deren Adresse Umlaute oder Leerzeichen enthält.
- 01.01.2027: Unerwartete Fehler stehen in einem Fehlerprotokoll, zu finden in den Einstellungen unter „Erweitert“. Es
  bleibt auf deinem PC.
- 01.01.2027: Startest du Monhip ein zweites Mal, kommt das offene Fenster nach vorn. Zwei Fenster überschrieben sich
  vorher gegenseitig die Einstellungen.
- 01.01.2027: Suchst du über Tor, geht jetzt auch der Browser in der Seitenleiste über Tor, und die KI bedient ihn wie
  sonst. Unter macOS kann er das nicht, dort benutzt sie ihn dann weiterhin nicht.
- 01.01.2027: Über Tor hat der Browser ein eigenes Profil und vergisst Anmeldungen und Cookies am Ende. Er sucht mit
  DuckDuckGo, das ihn anders als die Suche im Hintergrund meist nicht sperrt.
- 01.01.2027: Kommt der Browser einmal nicht bei Tor an, bleibt er zu, statt direkt ins Netz zu gehen. Startet Tor noch,
  warten Suche und Seiten darauf.
- 01.01.2027: Die Vorschau selbst gebauter Webseiten konnte mit Tor über WebRTC direkt ins Netz gehen. Das ist behoben.
- 01.01.2027: Mit offenem Browser schließt Monhip jetzt ohne Wartezeit, und eine Anmeldung kurz davor geht nicht mehr
  verloren. Unter Linux bleibt ein Tab benutzbar, wenn sich eine Seite nicht laden lässt.
- 01.01.2027: Die KI öffnet Webseiten im Browser der Seitenleiste statt in deinem eigenen, auch selbst gebaute. Deinen
  eigenen Browser nimmt sie nur, wenn du es verlangst.
- 01.01.2027: Modelle mit Bildverständnis sehen dort Bilder der Seite und bedienen sie mit Maus und Tastatur, etwa Spiele
  und Karten. Passwörter und Captchas bleiben bei dir. Unter macOS gibt es das nicht.
- 01.01.2027: Meldungsfenster einer Seite halten die KI nicht mehr auf, und bei Seiten auf diesem PC erfährt sie
  JavaScript-Fehler und fehlende Dateien. Dort fragt Monhip vor dem Klicken nur einmal je Antwort.
- 01.01.2027: Über Tor erreicht der Browser jetzt auch Seiten auf diesem PC, aber nur die, die du oder die KI dort öffnest.
- 01.01.2027: Bevor die KI klickt und tippt, zeigt die Rückfrage alle Schritte statt nur der ersten zwölf.
- 01.01.2027: Tabs, die gerade niemand sieht, ruhen und belasten die Grafikkarte nicht mehr.

## v0.1.7
- 01.01.2027: Die KI arbeitet ohne Höchstzahl an Schritten weiter, bis sie fertig ist oder du „Stopp“ drückst. Wird der
  Kontext dabei knapp, fasst Monhip ihre früheren Schritte zusammen, und sie macht danach weiter.
- 01.01.2027: Auch sehr lange Antworten bleiben flüssig, und der Chat wird währenddessen gespeichert. Was du aufklappst,
  bleibt beim Lesen stehen, während die Antwort weiterläuft.
- 01.01.2027: Um das Nachrichtenfeld herum ist wieder Platz, es ist so breit wie der Chat. Im schmalen Fenster ordnet
  sich auch die Kopfzeile wieder passend an.
- 01.01.2027: Im Browser kann die KI jetzt auch eine Seite zurückgehen. Schließt sie einen Tab, geht es sofort in einem
  anderen weiter.
- 01.01.2027: Suchst du über Tor, sagen dir Startseite und KI, dass sie den Browser dann nicht benutzt. Außerdem ist sie
  angewiesen, Webseiten nicht mit Befehlen an Tor vorbei abzurufen.

## v0.1.6
- 31.12.2026: Ist etwas unklar, fragt die KI mitten in der Arbeit nach – mit fertigen Antworten zum Anklicken oder mit
  einer eigenen Antwort in der Eingabe.
- 31.12.2026: Die KI sieht sich Webseiten, die sie baut, in PC- und Handybreite an, samt JavaScript-Fehlern und fehlenden
  Dateien. Dafür muss Edge, Chrome, Chromium, Brave oder Firefox installiert sein.
- 31.12.2026: „Bauen und prüfen“ zeigt der KI Compiler- und Typfehler mit ihren Codestellen. Stürzt ein Python-Programm
  ab, sieht sie auch die Werte der Variablen (ohne solche, die nach Kennwort oder Schlüssel heißen).
- 31.12.2026: Die KI kann sich eigene Werkzeuge schreiben. Du siehst den Code und gibst sie frei; danach stehen sie in
  jedem neuen Chat bereit, bis du sie in den Einstellungen unter „Werkzeuge“ löschst.
- 31.12.2026: Neben „Senden“ steht die Denkstufe jetzt in einem kleinen Kästchen. Ein Klick darauf öffnet den neuen
  Regler, der alle Stufen des Modells mit Namen zeigt.
- 31.12.2026: Der Browser hat Tabs, und auch die KI öffnet, wechselt und schließt sie. Unter Linux ist jeder Tab ein
  eigenes Fenster; umgeschaltet wird in Monhip.
- 31.12.2026: Cookie-Meldungen lehnt der Browser von selbst ab (abschaltbar in den Einstellungen unter „Werkzeuge“).
  Verlangt eine Seite Zustimmung oder ein Abo, bleibt die Meldung stehen.
- 31.12.2026: Die Eingabe ist nur noch eine Zeile hoch und wächst mit dem Text; bei langen Texten kommt ein Scrollbalken.
- 31.12.2026: Das Mikrofon zum Diktieren steht jetzt rund neben „Senden“. Der Gesprächsmodus ist entfernt.

## v0.1.5
- 30.12.2026: Der Experimentelle Modus („Modell wachsen lassen“) ist wieder entfernt. Dort gewachsene Modelle bleiben
  als Dateien liegen, lassen sich aber nicht mehr laden.
- 30.12.2026: Kleine Fehler behoben: Fette Einzelbuchstaben in einer Zeile verschmelzen nicht mehr, der Rechner
  verkraftet reine Kommentare, und Adressen von Suchtreffern bleiben auch mit Sonderzeichen immer richtig.

## v0.1.4
- 29.12.2026: Eine Sprechblase haben nur noch die eigenen Nachrichten, Antworten stehen als schlichter Text im Chat.
- 29.12.2026: Ruhigere Oberfläche: kein farbiger Rand um angeklickte Eingabefelder, „Neuer Chat“ grau wie die übrigen
  Einträge, keine Kurzbeschreibungen mehr unter Experten- und experimentellem Modus.

## v0.1.3
- 28.12.2026: „Experimenteller Modus“ unter dem Experten-Modus: Ein Modell wächst durch Mutation und Auslese an
  Aufgaben – oder zerfällt ohne Auslese. Du siehst zu und kannst das Ergebnis im Chat ausprobieren.
- 25.12.2026: „Raum erstellen“ und „Modell freigeben“ haben das Häkchen „Auch ohne VPN erreichbar“. Der Knopf links in
  der Leiste bleibt, um es später zu ändern.

## v0.1.2
- 24.12.2026: Text in gesendeten Nachrichten lässt sich mit der Maus markieren und kopieren, und in den Antworten ist
  Markiertes wieder farbig zu sehen – auch über mehrere Nachrichten hinweg.
- 24.12.2026: Die Zeile oben nennt nach dem Laden den Kontext nicht mehr; er steht schon unter der Eingabe.
- 24.12.2026: Ist das installierte llama.cpp zu alt für ein Modell, sagt Monhip das und sucht auf Wunsch gleich nach
  einer neueren Version.
- 25.12.2026: Große Modelle mit großem Bildteil füllen nicht mehr den ganzen Arbeitsspeicher: Passt der Bildteil nicht
  mehr mit auf die Grafikkarte, rechnet er im Arbeitsspeicher.
- 25.12.2026: Unter Windows belegen geladene Modelle weniger Arbeitsspeicher: Was schon auf der Grafikkarte liegt,
  bleibt nicht mehr zusätzlich darin (unter Linux war das schon so).
- 25.12.2026: Teamwork und Rechenstation gehen auch ohne VPN: „Ohne VPN erreichbar machen“ verbindet die Rechner direkt
  und verschlüsselt übers Internet; von unterwegs koppelt man sich mit einem Kopplungscode.
- 25.12.2026: Das Modell kann Programme (EXE, DLL und andere) untersuchen und in Quelltext zurückübersetzen, ohne sie
  zu starten. Den Decompiler lädt Monhip beim ersten Mal nach Rückfrage.
- 25.12.2026: „Stopp“ wirkt mit einer Rechenstation auch dann sofort, wenn ihr Modell gerade noch liest.

## v0.1.1
- 24.12.2026: Neues dunkles Design „Mint“ (Einstellungen → Darstellung): fast schwarzes Blaugrau mit Mintgrün.
- 24.12.2026: Klickt man in den Chat, erscheint kein farbiger Rahmen mehr darum.
- 24.12.2026: Die Kontextanzeige unter der Eingabe ist wieder ganz zu sehen; sie war unten abgeschnitten.
- 24.12.2026: Über den Antworten steht kein Name mehr, und das Modell stellt sich nicht mehr als „Monhip“ vor.
- 24.12.2026: Regler „Denken“ neben dem Senden-Knopf (statt in den Einstellungen): Er bietet die Denkstufen an, die das
  geladene Modell wirklich kennt.

## v0.1.0
- 22.12.2026: Um den runden Senden-Knopf erscheint kein Kasten mehr, nur noch der Kreis.

## v0.0.9
- 22.12.2026: „Denken“ (Einstellungen → Modelle: aus, kurz, normal, unbegrenzt) begrenzt, wie lange das Modell
  überlegt. „Jetzt antworten“ beendet es sofort – auch im Teamwork und mit einer Rechenstation.
- 22.12.2026: Monhip liest lange Texte schneller ein und schreibt schon bekannten Text und Code schneller. Passende
  Startoptionen wählt es beim Laden selbst; eigene Extra-Argumente gehen vor.
- 22.12.2026: Das Modell liest Werkzeuge, Anweisungen und Verlauf schon vor der nächsten Nachricht ein und merkt sich
  den Anfang über einen Neustart hinweg – auch die erste Antwort beginnt fast sofort.
- 22.12.2026: Zu lange Antworten enden mit einem Hinweis statt wortlos, und ein dabei abgeschnittener Werkzeugaufruf
  macht den Chat nicht mehr unbrauchbar. Neue Installationen erlauben längere Antworten.
- 22.12.2026: Beim Herunterladen schlägt Monhip das Modell vor, das zum Arbeitsspeicher passt; neu dabei ist eine
  kleinere Fassung von Qwen4.
- 22.12.2026: Handyfotos kommen beim Modell und bei „Bild bearbeiten“ aufrecht an. Vorschauen, Einfügen und
  Bildschirmfotos gehen schneller; mehr PDFs und UTF-16-Textdateien sind lesbar.
- 22.12.2026: Räume und Rechenstationen bleiben im Heimnetz auffindbar, auch wenn ein anderer PC verschwindet. Die
  Fernarbeit fasst lange Verläufe zusammen und beachtet „Denken“.
- 22.12.2026: „Stopp“ wirkt auch beim Bearbeiten mehrerer Bilder, große Ordner im Experten-Modus halten das Fenster
  nicht mehr an, und Rechenstände belegen höchstens ein Viertel des freien Platzes.
- 22.12.2026: Englische Oberfläche: Zahlen und Rückfragen sind durchgehend englisch, und das Modell antwortet ohne
  eigene Anweisung in der Sprache des Nutzers.
- 22.12.2026: Code aufgeräumt: kürzere Kommentare, verständlichere Dateinamen, kurze README.
- 21.12.2026: Auf AMD-Karten beugt Monhip falschen Farben und Mosaikmustern in Bildern vor. Hilft das nicht, gibt es
  unter Einstellungen → Medien den „Rechenmodus für Bilder“ (kompatibel, aber langsamer).

## v0.0.8
- 20.12.2026: Ohne eigene Wahl richtet sich das Design beim Start nach dem System (hell → „Day“, dunkel → „Night“).
  Was du unter Einstellungen → Darstellung wählst, gilt ab dann fest.
- 20.12.2026: Der Windows-Installer sieht jetzt aus wie Monhip: Karten, runde Knöpfe und Häkchen in „Night“ und „Day“.
  Schon Vorhandenes hat einen grünen Haken, und Pflichtteile bleiben im dunklen Design lesbar.

## v0.0.7
- 20.12.2026: Zwei Designs in Grau/Orange: „Night“ (bisher „Dunkel“) und das neue, helle „Day“ mit gedämpftem Grau
  statt Weiß. „Windows-Standard“ und „AI-Native“ entfallen; wer sie nutzte, bekommt „Day“. Der Installer passt dazu.
- 20.12.2026: Neue Chatansicht: Antworten stehen auf Karten mit Knöpfen darunter, die Eingabe ist ein großes Feld mit
  rundem Senden-Knopf, und die Linien sind ruhiger.

## v0.0.6
- 20.12.2026: Neue Programmier-Helfer: Tests laufen mit kurzer Auswertung (nur Fehlschläge mit Codestelle), jedes
  Python-Projekt bekommt auf Wunsch eine eigene Umgebung, und selbst gestartete Webserver lassen sich prüfen.
- 20.12.2026: Der Agent ändert mehrere Stellen einer Datei in einem Schritt und kann den PC ansehen (Programme,
  Autostart, was ihn bremst) sowie Fehler und Abstürze im Systemprotokoll finden. Linux: Paket python3-venv.
- 20.12.2026: Neue Werkzeuggruppe „Geräte“: Der Agent sieht angeschlossene USB- und Bluetooth-Geräte, serielle
  Anschlüsse, Laufwerke, Kamera und Drucker und spricht mit Arduino, ESP32 & Co. (Linux: Gruppe dialout nötig).
- 20.12.2026: Der Agent bemerkt Syntaxfehler (Python, JSON, TOML, XML) gleich beim Schreiben und kann sich den Aufbau
  von Quelltext zeigen lassen (Klassen und Funktionen mit Zeilen), statt ganze Dateien zu lesen.
- 20.12.2026: Der Agent ruft unabhängige Werkzeuge in einem Schritt auf und liest mehrere Dateien bzw. Webseiten
  gleichzeitig – das spart ganze Runden.
- 20.12.2026: Bei langen Befehlsausgaben sieht der Agent Anfang und Ende (dort stehen die Fehler). Git-Werkzeuge
  kommen nur mit, wenn ein Repository freigegeben ist, und die Beschreibungen sind kürzer – das spart Kontext.

## v0.0.5
- 20.12.2026: Unter Einstellungen → Darstellung gibt es das optionale Design „AI-Native (experimentell)“ mit
  Antwortkarten, kompakter Eingabe und Tippanzeige. Animationen lassen sich reduzieren.
- 19.12.2026: Der Agent ändert Textdateien, ohne ihre Zeichenkodierung oder Zeilenenden umzustellen – Umlaute in alten
  CSV-Dateien und PowerShell-Skripten bleiben lesbar (auch im Teamwork-Projektordner).
- 19.12.2026: Die Suche in Dateien ist beim zweiten Mal viel schneller und findet Text jetzt auch in großen PDFs.
- 19.12.2026: Mit vielen eingeschalteten Werkzeugen läuft der Agent seltener in „Kontextfenster voll“.
- 18.12.2026: Der Experten-Modus hat in der Chat-Leiste eine eigene Unterkategorie (wie Teamwork und Rechenstation unter
  Netzwerk): „Neuer Experten-Chat“ und die Liste der Experten-Chats statt des Häkchens unter der Eingabe.
- 18.12.2026: Lange Chats werden im Hintergrund gespeichert – die Oberfläche stockt dabei nicht mehr.
- 18.12.2026: Lange Agenten-Läufe sind schneller – ältere Werkzeug-Ergebnisse werden so gekürzt, dass das Modell den
  Verlauf nicht mehr bei fast jedem Schritt neu einlesen muss.
