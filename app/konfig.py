"""Datenordner, config.json, Modellordner und Voreinstellungen (DEFAULTS); nach i18n.initialize importieren. Tests
setzen APP_DIR, CONFIG_FILE und MODEL_DIR um – deshalb lesen alle Module sie als konfig.X."""

import json
from pathlib import Path

import hoerbuch
import plattform
import sdcpp
from i18n import get_language, resolve_language

APP_DIR = plattform.DATA_DIR
CONFIG_FILE = APP_DIR / "config.json"
MODEL_DIR = APP_DIR / "modelle"  # wird immer durchsucht, Ziel für Downloads

SYSTEM_PROMPTS = {"de": "Du bist ein hilfreicher Assistent. Antworte auf Deutsch.",
                  "en": "You are a helpful assistant. Answer in the user's language."}
DEFAULTS = {
    "ui_language": get_language(),
    "folders": [],                 # weitere Modellordner
    "extra_models": [],
    "server_exe": "",
    "ctx": 16384,
    "ngl": "auto",
    "temperature": 0.7,
    "max_tokens": 8192,            # Denken und Antwort zusammen
    # gegen Denkschleifen bei Qwen
    "presence_penalty": 1.5,
    "think_levels": {},            # Denkregler: Stufen eines Modells → gewählte (denkstufen.chosen)
    "think_limit": "normal",       # bis v0.1.0: off | short | normal | none; gilt, solange nichts gewählt ist
    "extra_args": "",
    "vision": True,
    "image_tokens": 2048,
    "system_prompt": SYSTEM_PROMPTS[get_language()],
    "think_titles": True,
    "notify_done": True,
    "auto_compress": True,
    "kv_save": True,               # rechenstand.py
    "agent_enabled": False,        # Dateien & Ordner
    "agent_commands": True,
    "git_enabled": False,
    "tool_groups": {},             # werkzeugtexte.TOOL_GROUPS: Name → an/aus, fehlend = an
    "agent_workspace": str(plattform.desktop_dir() / "Agent-Arbeitsordner"),
    "agent_folders": [],
    "agent_confirm": True,
    "web_enabled": True,
    "web_via_browser": True,
    "web_decline_cookies": True,   # cookiehinweise.py
    "browser_width": 0,            # vom Nutzer gezogen (Pixel bei 100 %); 0: wie üblich (browserpanel)
    "web_route": "direct",         # direct | tor
    "memory_enabled": True,
    "reminders_enabled": True,
    "screenshots_enabled": False,
    "control_enabled": False,       # steuerung.py
    "speech_language": get_language(),
    "tts_speaker": "",             # sprachausgabe.VOICES; leer = voice_key wählt
    "tts_speed": "normal",         # slow | normal | fast
    "tts_auto": False,
    "audiobook_voice": hoerbuch.DEFAULT_VOICE,  # hoerbuch.VOICES
    "last_model": "",
    "theme": "",                   # themes.THEMES; leer = wie das System
    "reduce_motion": False,
    # Teamwork
    "mode": "chat",
    "room_name": "",
    "room_ai": "",
    "room_mode": "limited",  # all | limited | strict
    "client_id": "",               # Kennung dieser Installation
    # Rechenstation – mit Schlüsseln: config.json nie weitergeben
    "freigabe": {},
    "freigabe_geraete": {},
    "rechenstationen": [],
    # Medien
    "image_model": sdcpp.DEFAULT_MODEL,
    "image_format": "square",      # medien.FORMATS
    "image_count": 1,
    "image_unload": "ask",         # ask | auto: Sprachmodell für Bilder und Videos entladen
    "video_model": sdcpp.DEFAULT_VIDEO_MODEL,
    "video_format": "landscape",   # landscape | portrait
    "video_seconds": 3,
    # „Nein danke“ → False bis zur nächsten Version (update_seen_version)
    "update_prompt": True,
    "update_seen_version": "",
    "upscale_model": "photo",      # hochskalieren.UPSCALERS
    "upscale_factor": 4,           # hochskalieren.FACTORS
}


def load_config() -> dict:
    cfg = json.loads(json.dumps(DEFAULTS))  # tiefe Kopie
    try:
        cfg.update(json.loads(CONFIG_FILE.read_text(encoding="utf-8")))
    except OSError:
        pass
    except (TypeError, ValueError):  # z. B. ein Tippfehler von Hand: aufheben statt überschreiben
        try:
            CONFIG_FILE.replace(CONFIG_FILE.with_name("config.defekt.json"))
        except OSError:
            pass
    cfg["ui_language"] = resolve_language(cfg.get("ui_language"))
    if cfg["system_prompt"] in SYSTEM_PROMPTS.values():  # nicht geändert: folgt der Oberfläche
        cfg["system_prompt"] = SYSTEM_PROMPTS[cfg["ui_language"]]
    # Einträge aus der Zeit mit LM Studio
    if ".lmstudio" in cfg["server_exe"].lower():
        cfg["server_exe"] = ""
    cfg["folders"] = [f for f in cfg["folders"] if ".lmstudio" not in f.lower() and not same_path(f, MODEL_DIR)]
    cfg["extra_models"] = [f for f in cfg["extra_models"] if ".lmstudio" not in f.lower()]
    cfg.pop("show_thinking", None)
    cfg.pop("room_tools", None)
    cfg.pop("speech_model", None)
    voice = cfg.pop("tts_voice", "")  # bis v0.2.0 – meist stand darin nur die Vorgabe, oft in der falschen Sprache
    if voice not in ("de_DE-thorsten-medium", "en_US-amy-medium"):
        cfg["tts_speaker"] = cfg["tts_speaker"] or voice
    if cfg.get("room_mode") not in ("all", "limited", "strict"):
        cfg["room_mode"] = DEFAULTS["room_mode"]
    try:  # „auto“ gibt es nicht mehr
        cfg["ctx"] = int(cfg["ctx"])
    except (TypeError, ValueError):
        cfg["ctx"] = DEFAULTS["ctx"]
    return cfg


def same_path(a, b) -> bool:
    return Path(a) == Path(b)  # unter Windows ohne Groß-/Kleinschreibung
