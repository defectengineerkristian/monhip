"""Arbeitsplan (Werkzeug plan_setzen): Das Modell notiert die Schritte einer längeren Aufgabe und hakt sie ab – so
behält auch ein kleines Modell den Faden. Der Plan steht nur im Verlauf."""

import json

from fehler import ToolError

MAX_STEPS, MAX_CHARS = 20, 200
TITLE = "Arbeitsplan ("
MARKS = {"offen": "☐", "in_arbeit": "▶", "erledigt": "☑"}
ALIASES = {"open": "offen", "pending": "offen", "todo": "offen", "in_progress": "in_arbeit", "in arbeit": "in_arbeit",
           "in-arbeit": "in_arbeit", "aktiv": "in_arbeit", "läuft": "in_arbeit", "done": "erledigt",
           "completed": "erledigt", "fertig": "erledigt", "erledigt": "erledigt"}


def normalize(schritte) -> list[dict]:
    """[{"text", "status"}] aus dem, was das Modell schickt – auch als JSON-Text oder als bloße Liste von Texten."""
    if isinstance(schritte, str):
        try:
            schritte = json.loads(schritte)
        except ValueError:
            schritte = [ln.strip(" -*\t") for ln in schritte.splitlines() if ln.strip(" -*\t")]
    if not isinstance(schritte, list) or not schritte:
        raise ToolError("schritte muss eine Liste mit mindestens einem Schritt sein.")
    if len(schritte) > MAX_STEPS:
        raise ToolError(f"Höchstens {MAX_STEPS} Schritte – fasse kleinere Schritte zusammen.")
    steps = []
    for s in schritte:
        text, status = (s.get("text"), s.get("status")) if isinstance(s, dict) else (s, "offen")
        text = " ".join(str(text or "").split())[:MAX_CHARS]
        status = str(status or "offen").strip().lower()
        if not text:
            raise ToolError("Jeder Schritt braucht einen Text.")
        if status not in MARKS:
            status = ALIASES.get(status)
            if not status:
                raise ToolError(f"Unbekannter Status bei „{text}“ – erlaubt: offen, in_arbeit, erledigt.")
        steps.append({"text": text, "status": status})
    if sum(s["status"] == "in_arbeit" for s in steps) > 1:
        raise ToolError("Nur ein Schritt darf in_arbeit sein – die anderen auf offen oder erledigt setzen.")
    return steps


def render(steps: list[dict]) -> str:
    done = sum(s["status"] == "erledigt" for s in steps)
    lines = [f"{TITLE}{done}/{len(steps)} erledigt):"]
    lines += [f"{MARKS[s['status']]} {i}. {s['text']}" for i, s in enumerate(steps, 1)]
    nxt = next((s for s in steps if s["status"] == "in_arbeit"), None) or next(
        (s for s in steps if s["status"] == "offen"), None)
    lines.append(f"Jetzt: {nxt['text']}" if nxt else "Alles erledigt – fasse dem Nutzer das Ergebnis zusammen.")
    return "\n".join(lines)


def current(steps) -> str:
    """Der Schritt in Arbeit (für die Kopfzeile im Chat)."""
    try:
        steps = normalize(steps)
    except ToolError:
        return ""
    return next((s["text"] for s in steps if s["status"] == "in_arbeit"), "")
