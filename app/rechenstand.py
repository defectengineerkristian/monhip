"""Rechenstand auf der Platte: Nach Neustart oder Modellwechsel geht ein langer Chat weiter, ohne dass das Modell den
Verlauf neu einliest (llama-server --slot-save-path, /slots/0?action=save|restore, samt der „context checkpoints“
hybrider Modelle). Ebenso je Modell und Denkstufe der Anfang, den alle Chats gemeinsam haben: Werkzeuge und
Anweisungen (start_id).

Der Chat im Hauptfenster läuft fest auf Platz SLOT. Gespeichert wird beim Verlassen eines langen Chats, geladen beim
Öffnen bzw. nach dem Modellladen – nur bei gleichem Modell und Kontext. Je Chat <id>.bin und <id>.json, zusammen
höchstens MAX_BYTES (älteste fallen weg). Alles hier blockiert – im Hintergrund aufrufen."""

import hashlib
import json
import re
import shutil
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

import plattform

DIR = plattform.DATA_DIR / "rechenstand"
SLOT = 0
MIN_TOKENS = 4000          # weniger liest das Modell auch so in wenigen Sekunden neu ein
START_SECONDS = 5          # dauert das Einlesen des Anfangs länger, wird er gespeichert
MAX_BYTES = 30 * 2 ** 30   # alle gespeicherten Stände zusammen
START = "anfang-"          # so beginnt der Name eines gemeinsamen Anfangs
_ID = re.compile(r"^[A-Za-z0-9_-]{1,80}$")


def files(chat_id: str) -> tuple[Path, Path]:
    return DIR / f"{chat_id}.bin", DIR / f"{chat_id}.json"


def _read(meta: Path) -> dict:
    try:
        info = json.loads(meta.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return info if isinstance(info, dict) else {}


def signature(last: dict | None) -> dict:
    """Womit der Server gestartet wurde – ein Stand passt nur zu genau dieser Modelldatei und diesem Kontext und nicht,
    wenn die Vorhersage durch das Modell (MTP) dazukommt oder wegfällt."""
    if not last:
        return {}
    try:
        st = Path(last["model"]).stat()
        version = f"{st.st_size}-{int(st.st_mtime)}"
    except OSError:
        version = ""
    out = {"model": str(last["model"]), "version": version, "ctx": int(last.get("ctx") or 0),
           "mmproj": str(last.get("mmproj") or ""), "extra": str(last.get("extra") or ""),
           "mtp": any("draft-mtp" in part for part in last.get("fast") or [])}
    if last.get("lora"):  # gewachsenes Modell (Experimenteller Modus)
        out["grown"] = str(last["lora"])
    return out


def start_id(server, level: str = "") -> str:
    """level: Denkstufe, wenn sie im Prompt steht und nicht die Vorgabe ist."""
    key = json.dumps(signature(server.last), sort_keys=True) + level
    return START + hashlib.sha1(key.encode()).hexdigest()[:12]


def _fits(info: dict, server) -> bool:
    """Passt ein gespeicherter Stand zum laufenden Modell?"""
    wanted = signature(server.last)
    return all(info.get(k) == v for k, v in wanted.items()) and info.get("grown") == wanted.get("grown")


def _slot_action(base_url: str, auth_headers: dict, action: str, chat_id: str, timeout: float = 120) -> dict:
    import backend  # erst hier: backend importiert viel, die Tests brauchen es nicht
    req = urllib.request.Request(f"{base_url}/slots/{SLOT}?action={action}",
                                 data=json.dumps({"filename": f"{chat_id}.bin"}).encode("utf-8"), method="POST",
                                 headers={**auth_headers, "Content-Type": "application/json"})
    with backend._local.open(req, timeout=timeout) as r:
        return json.loads(r.read() or b"{}")


def save(server, chat_id: str, tokens: int) -> int:
    """Stand von Platz SLOT als Rechenstand des Chats speichern, wenn er lang genug ist; hält der Platz deutlich weniger
    als tokens, wird nichts behalten. → gespeicherte Tokens (0 = nichts)."""
    import backend
    if not _ID.match(chat_id or "") or tokens < MIN_TOKENS or not server.is_running() or not server.last:
        return 0
    DIR.mkdir(parents=True, exist_ok=True)
    try:
        res = _slot_action(server.base_url, backend._auth(), "save", chat_id)
    except (OSError, ValueError, urllib.error.URLError):
        erase(chat_id)
        return 0
    n = int(res.get("n_saved") or 0)
    if n < tokens // 2:  # auf dem Platz lag nicht (mehr) dieser Chat
        erase(chat_id)
        return 0
    mark = signature(server.last)
    if chat_id.startswith(START):  # Anfänge dieses Modells von früheren Einstellungen; die anderer Denkstufen bleiben
        for meta in DIR.glob(START + "*.json"):
            info = _read(meta)
            same = info.get("model") == mark["model"] and ("grown" in info) == ("grown" in mark)
            if meta.stem != chat_id and same and not _fits(info, server):
                erase(meta.stem)
    files(chat_id)[1].write_text(json.dumps({**mark, "tokens": n,
                                             "saved": datetime.now().isoformat(timespec="seconds")}),
                                 encoding="utf-8")
    prune()
    return n


def restore(server, chat_id: str) -> int:
    """Gespeicherten Stand des Chats auf Platz SLOT laden, wenn er zum laufenden Modell passt. → wiederhergestellte
    Tokens (0 = keiner, passt nicht oder Fehler; ein unlesbarer Stand wird gelöscht)."""
    import backend
    if not _ID.match(chat_id or "") or not server.is_running() or not server.last:
        return 0
    data, meta = files(chat_id)
    if not data.is_file() or not meta.is_file():
        return 0
    info = _read(meta)
    if not info:
        erase(chat_id)
        return 0
    if not _fits(info, server):
        return 0  # anderes Modell oder anderer Kontext – bleibt liegen
    try:
        res = _slot_action(server.base_url, backend._auth(), "restore", chat_id)
    except urllib.error.HTTPError:
        erase(chat_id)  # z. B. von einer anderen llama.cpp-Fassung – nicht mehr lesbar
        return 0
    except (OSError, ValueError, urllib.error.URLError):
        return 0
    data.touch()  # zuletzt benutzt: fällt beim Aufräumen später weg
    return int(res.get("n_restored") or 0)


def erase(chat_id: str):
    if _ID.match(chat_id or ""):
        for f in files(chat_id):
            f.unlink(missing_ok=True)


def prune(max_bytes: int = MAX_BYTES):
    """Höchstens max_bytes und ein Viertel des freien Platzes behalten (die zuletzt benutzten); halbe Paare (nur .bin
    oder nur .json) wegräumen."""
    if not DIR.is_dir():
        return
    states = []
    for data in DIR.glob("*.bin"):
        meta = data.with_suffix(".json")
        if not meta.is_file():
            data.unlink(missing_ok=True)
            continue
        try:
            st = data.stat()
        except OSError:
            continue
        states.append((st.st_mtime, st.st_size, data.stem))
    for meta in DIR.glob("*.json"):
        if not meta.with_suffix(".bin").is_file():
            meta.unlink(missing_ok=True)
    total = sum(size for _, size, _ in states)
    max_bytes = min(max_bytes, (shutil.disk_usage(DIR).free + total) // 4)
    for _, size, chat_id in sorted(states):
        if total <= max_bytes:
            break
        erase(chat_id)
        total -= size
