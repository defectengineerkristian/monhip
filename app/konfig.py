"""Konfiguration: Datenordner, config.json, Modellordner und die Voreinstellungen (DEFAULTS). Wird nach
i18n.initialize importiert (DEFAULTS enthält die Oberflächensprache). Tests setzen APP_DIR, CONFIG_FILE und
MODEL_DIR hier um – deshalb lesen alle Module sie als konfig.X."""

from i18n import get_language, resolve_language

import json
from pathlib import Path

import hoerbuch
import plattform
import sdcpp
import spracherkennung as speech

APP_DIR = plattform.DATA_DIR  # Daten neben dem Programm, unter Linux installiert im Benutzerordner
CONFIG_FILE = APP_DIR / "config.json"
MODEL_DIR = APP_DIR / "modelle"  # wird immer durchsucht, Ziel für Downloads

DEFAULTS = {
    "ui_language": get_language(),
    "folders": [],                 # weitere Modellordner
    "extra_models": [],
    "server_exe": "",
    "ctx": 16384,                  # Kontext in Tokens (Einstellungen → Modelle)
    "ngl": "auto",
    "temperature": 0.7,
    "max_tokens": 4096,
    # gegen Denkschleifen (Qwen wiederholt sonst endlos Sätze im Denkprozess; von Qwen empfohlen, beim Programmieren
    # eher 0)
    "presence_penalty": 1.5,
    "extra_args": "",
    "vision": True,                # mmproj neben dem Modell mitladen
    "image_tokens": 2048,
    "system_prompt": "Du bist ein hilfreicher Assistent. Antworte auf Deutsch.",
    "think_titles": True,
    "notify_done": True,  # Benachrichtigung, wenn etwas fertig ist und Monhip im Hintergrund liegt
    "auto_compress": True,         # ältere Unterhaltung zusammenfassen, wenn der Kontext knapp wird
    "kv_save": True,               # Rechenstand langer Chats speichern (rechenstand.py)
    "agent_enabled": False,        # Dateien & Ordner
    "agent_commands": True,        # PowerShell & Python
    "git_enabled": False,          # Git & GitHub (nur zusammen mit Dateien & Ordner)
    "tool_groups": {},             # Werkzeuggruppen (agent.TOOL_GROUPS): Name → an/aus, fehlend = an
    "agent_workspace": str(plattform.desktop_dir() / "Agent-Arbeitsordner"),
    "agent_folders": [],
    "agent_confirm": True,
    "web_enabled": True,
    "web_via_browser": True,  # mit eingerichtetem Browser geht das Modell nur über ihn ins Netz
    "web_route": "direct",         # Suchen über: direct (DuckDuckGo direkt) | tor (über Tor, web.use_tor)
    "memory_enabled": True,
    "reminders_enabled": True,
    "screenshots_enabled": False,
    "control_enabled": False,       # Programme bedienen (steuerung.py) – aus, bis der Nutzer es einschaltet
    "speech_model": speech.DEFAULT_MODEL,
    "speech_language": "de",
    "tts_voice": "",  # Stimme fürs Vorlesen; leer = passend zur Oberfläche
    "tts_speed": "normal",         # slow | normal | fast
    "tts_auto": False,             # jede Antwort gleich vorlesen (im Gesprächsmodus immer)
    "audiobook_voice": hoerbuch.DEFAULT_VOICE,  # Stimme für hoerbuch_erstellen (hoerbuch.VOICES)
    "last_model": "",
    "theme": "",                   # selbst gewähltes Design (themes.THEMES); leer = wie das System
    "reduce_motion": False,
    # Teamwork
    "mode": "chat",
    "room_name": "",
    "room_ai": "",
    "room_mode": "limited",  # Erlaubnis der eigenen KI im Teamwork: all | limited | strict
    "client_id": "",               # Kennung dieser Installation (Wiederbeitritt nach Neustart)
    # Rechenstation: Freigabe dieses PCs, gekoppelte Geräte und genutzte PCs (mit Schlüssel – config.json nie
    # weitergeben)
    "freigabe": {},
    "freigabe_geraete": {},
    "rechenstationen": [],
    # Medien – Bilder und Videos (bilder.py, sdcpp.py, videos.py)
    "image_model": sdcpp.DEFAULT_MODEL,
    "image_format": "square",      # bilder.FORMATS
    "image_count": 1,
    "image_unload": "ask",         # Sprachmodell für Bilder und Videos entladen: ask (nachfragen) | auto
    "video_model": sdcpp.DEFAULT_VIDEO_MODEL,
    "video_format": "landscape",   # sdcpp.VIDEO_MODELS[…]["sizes"]: landscape | portrait
    "video_seconds": 3,            # Länge in Sekunden (sdcpp.video_lengths)
    # Updates: beim Start fragen? „Nein danke“ → False bis zur nächsten Version (update_seen_version)
    "update_prompt": True,
    "update_seen_version": "",
    "upscale_model": "photo",      # hochskalieren.UPSCALERS: photo | art
    "upscale_factor": 4,           # hochskalieren.FACTORS
}


def load_config() -> dict:
    cfg = json.loads(json.dumps(DEFAULTS))  # tiefe Kopie
    try:
        cfg.update(json.loads(CONFIG_FILE.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        pass
    cfg["ui_language"] = resolve_language(cfg.get("ui_language"))
    # Alte Einträge aus der Zeit mit LM Studio verwerfen
    if ".lmstudio" in cfg["server_exe"].lower():
        cfg["server_exe"] = ""
    cfg["folders"] = [f for f in cfg["folders"] if ".lmstudio" not in f.lower() and not same_path(f, MODEL_DIR)]
    cfg["extra_models"] = [f for f in cfg["extra_models"] if ".lmstudio" not in f.lower()]
    cfg.pop("show_thinking", None)
    cfg.pop("room_tools", None)  # veraltet (bis 28.10.2026): die KI im Raum hat immer alle Werkzeuge (room_mode)
    if cfg.get("room_mode") not in ("all", "limited", "strict"):
        cfg["room_mode"] = DEFAULTS["room_mode"]
    try:  # „auto“ (bis 27.10.2026 Standard) gibt es nicht mehr → Standardwert
        cfg["ctx"] = int(cfg["ctx"])
    except (TypeError, ValueError):
        cfg["ctx"] = DEFAULTS["ctx"]
    return cfg


def same_path(a, b) -> bool:
    return Path(a) == Path(b)  # unter Windows ohne Groß-/Kleinschreibung, / und \ gleich
