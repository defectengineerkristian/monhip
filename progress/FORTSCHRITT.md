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
