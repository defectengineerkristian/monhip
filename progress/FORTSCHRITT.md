# Monhip – Fortschritt

Was in welcher Version neu ist, neueste zuerst. Neues kommt oben unter „Seit vX“ (bis zum nächsten Release).

## Grundsatz
- **Linux:** Jede Neuerung gibt es auch für Linux. Systemabhängiges gehört nach `app/plattform.py` bzw. in einen
  Linux-Zweig; braucht Linux ein Systempaket, steht es in der Paketliste der README und im Paket. Geht etwas unter
  Linux nicht oder anders, steht das hier.
- **Tests:** Neue Funktionen bekommen Tests, die auf Windows und Linux laufen (bei jedem Push auf GitHub).
- **Kurz halten:** Je Neuerung ein Stichpunkt mit Datum (TT.MM.JJJJ), höchstens zwei Zeilen – was neu ist, nicht wie
  es gebaut ist. Keine Messwerte, Namen, Pfade oder Hardware-Angaben.
- **Commits** heißen nur „Update - vX“. **Release-Texte** nennen die Neuerungen kurz, in wenigen Sätzen.
- **Ordner im Repository:** `Monhip.pyw`, `app/`, `README.md`, `installer/` (nur `Monhip-Setup.exe` und
  `monhip_<Version>_all.deb`) und `progress/` (diese Datei, `tests/`, `tools/`). Die Quellen der Installer bleiben
  auf dem Entwicklungsrechner.

## Seit v0.0.3
- 16.12.2026: Fenster vergrößern und verkleinern läuft deutlich flüssiger: verdeckte Bereiche werden ausgeblendet,
  der Chatverlauf wird erst nach dem Ziehen neu gesetzt; Monhip startet schneller.
- 16.12.2026: Große Galerien im Bereich Medien erscheinen sofort, ihre Vorschaubilder entstehen gebündelt und viel
  schneller.
- 16.12.2026: Auch Reiter, Scrollbalken und Fortschrittsbalken haben jetzt runde Ecken; der Umschalter
  Chat/Netzwerk/Medien gleitet ohne Ruckler.
- 16.12.2026: Kommentare im Code auf das Wesentliche gekürzt.
- 15.12.2026: Läuft kein Tor, bietet Monhip im Tor-Modus an, das offizielle Tor selbst zu laden und im Hintergrund zu
  starten (nur im Programm, nicht im Installer); es endet mit Monhip.
- 15.12.2026: Einstellung „Suchen über“: DuckDuckGo direkt oder über Tor (Tor Browser bzw. Tor-Dienst) – ohne
  erreichbaren Tor geht die KI dann gar nicht ins Internet.
- 15.12.2026: macOS (aus dem Quellcode, noch ungetestet): Downloads der Mac-Fassungen statt Linux, Papierkorb,
  Mitteilungen, Zwischenablage, Mikrofon, Rechtsklick, Netzwerk ansehen; unter Linux schließt die Aufnahme ihre Datei.
- 15.12.2026: Installer und „Modell herunterladen“ bieten zusätzlich Qwen4-35B-A3B ohne Ablehnungen an (AtomicChat).
- 12.12.2026: Bereich „Bilder“ heißt jetzt „Medien“ – mit den Abschnitten Bilder, Videos und 3D.
- 12.12.2026: Videos erstellen (Wan2.2 TI2V-5B) aus einer Beschreibung oder einem Startbild; sie laufen direkt
  in der Vorschau und stehen in der gemeinsamen Galerie.
- 12.12.2026: Videos verlängern – der nächste Teil geht vom letzten Bild aus weiter und wird angehängt.
- 12.12.2026: Im Teamwork kann die KI auf Wunsch kurze Videos erzeugen und teilen, auch ausgehend von einem
  geteilten Bild.
