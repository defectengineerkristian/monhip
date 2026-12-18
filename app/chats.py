"""Chats als JSON-Dateien in chats/ des Datenordners (plattform.DATA_DIR)."""

from i18n import tr

import atexit
import json
import re
import secrets
import shutil
import threading
from datetime import datetime, timedelta
from pathlib import Path

import plattform

CHAT_DIR = plattform.DATA_DIR / "chats"
IMAGE_DIR = CHAT_DIR / "bilder"  # angehängte Bilder: bilder/<chat-id>/<datei> (+ <datei>.vorschau.png)


def new_chat() -> dict:
    now = datetime.now().isoformat(timespec="seconds")
    return {"id": datetime.now().strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(2),
            "title": tr('Neuer Chat'), "created": now, "updated": now, "messages": []}


def make_title(text: str, limit: int = 38) -> str:
    line = " ".join(text.split())
    return line if len(line) <= limit else line[:limit - 1].rstrip() + "…"


def _file(chat_id: str) -> Path:
    return CHAT_DIR / f"{chat_id}.json"


# Speichern im Hintergrund (save_soon): ein langer Chat braucht beim Schreiben spürbar Zeit, die Oberfläche soll dabei
# nicht stocken. Je Chat wartet höchstens ein Stand (der neueste); geschrieben wird nur unter _write_lock, sodass
# save, load, delete und flush nie mit dem Schreib-Thread durcheinanderkommen.
_pending: dict[str, tuple[dict, object]] = {}  # Chat-ID → (Kopie zum Schreiben, on_error)
_pending_lock = threading.Lock()
_wake = threading.Event()
_write_lock = threading.Lock()
_writer: threading.Thread | None = None
_writing: tuple[str, dict] | None = None  # (Chat-ID, Stand), der gerade geschrieben wird


def _copy(value):
    """Kopie der Listen und Dicts (Texte werden geteilt): der Aufrufer darf den Chat gleich weiter ändern."""
    if isinstance(value, dict):
        return {k: _copy(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_copy(v) for v in value]
    return value


def _snapshot(chat: dict, touch: bool) -> dict:
    if touch:
        chat["updated"] = datetime.now().isoformat(timespec="seconds")
    # Nachrichten zuletzt: die Chatliste liest nur den Dateianfang (_meta)
    data = {k: _copy(v) for k, v in chat.items() if k != "messages"}
    data["messages"] = _copy(chat.get("messages", []))
    return data


def _write(data: dict):
    CHAT_DIR.mkdir(exist_ok=True)
    tmp = _file(data["id"]).with_suffix(".tmp")
    # Stückweise (iterencode) statt json.dumps: ab Python 3.13 hielte json.dumps die Oberfläche für die ganze Dauer an
    # (C-Encoder, auch mit indent) – so kommt der Tk-Thread zwischendurch dran. Die Datei ist dieselbe.
    text = "".join(json.JSONEncoder(indent=1, ensure_ascii=False).iterencode(data))
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(_file(data["id"]))


def _write_pending(chat_id: str):
    """Den wartenden Stand von chat_id schreiben (Aufrufer hält _write_lock); Fehler gehen an dessen on_error (darf
    chats nicht aufrufen)."""
    global _writing
    with _pending_lock:
        item = _pending.pop(chat_id, None)
        if item is None:
            return
        _writing = (chat_id, item[0])  # bis die Datei da ist, zeigt list_all diesen Stand
    data, on_error = item
    try:
        _write(data)
    except Exception as e:  # z. B. Platte voll – der Schreib-Thread läuft weiter
        if on_error:
            on_error(e)
    finally:
        with _pending_lock:
            _writing = None


def _writer_loop():
    while True:
        _wake.wait()
        with _write_lock:
            with _pending_lock:
                chat_id = next(iter(_pending), None)
                if chat_id is None:
                    _wake.clear()
                    continue
            _write_pending(chat_id)


def _start_writer():
    global _writer
    with _pending_lock:
        if _writer is None:
            _writer = threading.Thread(target=_writer_loop, name="monhip-chats", daemon=True)
            _writer.start()


def save_soon(chat: dict, touch: bool = True, on_error=None):
    """Wie save, geschrieben wird aber im Hintergrund. Die Kopie entsteht sofort; list_all, load, exists und delete
    sehen den neuen Stand gleich. on_error(fehler) kommt aus dem Schreib-Thread."""
    data = _snapshot(chat, touch)
    with _pending_lock:
        _pending.pop(data["id"], None)  # neu einreihen: der älteste wartende Chat wird zuerst geschrieben
        _pending[data["id"]] = (data, on_error)
    _start_writer()
    _wake.set()


def save(chat: dict, touch: bool = True):
    """Sofort schreiben (Fehler als OSError). touch=False (z.B. beim Umbenennen): Zeitstempel und damit die Sortierung
    bleiben gleich."""
    data = _snapshot(chat, touch)
    with _write_lock:
        with _pending_lock:
            _pending.pop(data["id"], None)  # ein noch wartender Stand ist älter
        _write(data)


def flush(chat_id: str | None = None):
    """Wartende Stände jetzt schreiben (einen Chat oder alle, z. B. beim Beenden). Für einen Chat, der weder wartet
    noch gerade geschrieben wird, sofort zurück – ein anderer, langer Chat hält dann nicht auf."""
    with _pending_lock:
        if chat_id is not None and chat_id not in _pending and not (_writing and _writing[0] == chat_id):
            return
    with _write_lock:
        with _pending_lock:
            ids = [chat_id] if chat_id is not None else list(_pending)
        for cid in ids:
            _write_pending(cid)


atexit.register(flush)  # der Schreib-Thread endet mit dem Programm – was noch wartet, nicht verlieren


def load(chat_id: str) -> dict | None:
    flush(chat_id)
    try:
        return json.loads(_file(chat_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def delete(chat_id: str):
    with _write_lock:
        with _pending_lock:
            _pending.pop(chat_id, None)
        _file(chat_id).unlink(missing_ok=True)
    shutil.rmtree(IMAGE_DIR / chat_id, ignore_errors=True)


def store_image(chat_id: str, src: Path, thumb: Path | None = None) -> str:
    """Kopiert ein angehängtes Bild (samt Vorschau) zum Chat, damit es auch ohne Original ans Modell geht. → Pfad
    relativ zu IMAGE_DIR."""
    folder = IMAGE_DIR / chat_id
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{secrets.token_hex(3)}-{src.name}"
    shutil.copy2(src, target)
    if thumb and thumb.is_file():
        shutil.copy2(thumb, thumb_path(target))
    return f"{chat_id}/{target.name}"


def image_path(rel: str) -> Path:
    return IMAGE_DIR / rel


def thumb_path(image: Path) -> Path:
    return image.with_name(image.name + ".vorschau.png")


def exists(chat_id: str) -> bool:
    with _pending_lock:
        if chat_id in _pending or (_writing and _writing[0] == chat_id):
            return True
    return _file(chat_id).is_file()


_index: dict[str, tuple] = {}  # Datei → ((mtime, größe), Eintrag): nur geänderte Chats neu lesen
_HEAD = re.compile(r'"(id|title|updated)": ("(?:[^"\\]|\\.)*")')


def _meta(f: Path) -> dict:
    """id/title/updated stehen am Dateianfang (vor den Nachrichten) – meist reichen die ersten 2 KB."""
    with open(f, "rb") as fh:
        head = fh.read(2048).decode("utf-8", "ignore").split('"messages"')[0]
    found = {k: json.loads(v) for k, v in _HEAD.findall(head)}
    expert = '"experte":' in head  # Experten-Chat (Experten-Modus)
    if "id" not in found or "updated" not in found:
        c = json.loads(f.read_text(encoding="utf-8"))
        found = {k: c.get(k, "") for k in ("id", "title", "updated")}
        expert = bool(c.get("experte"))
    return {"id": found["id"], "title": found.get("title") or "Chat", "updated": found.get("updated", ""),
            "expert": expert}


def _unwritten() -> dict[str, dict]:
    """Stände, die noch nicht in ihrer Datei stehen (wartend oder gerade im Schreiben) → {Chat-ID: Eintrag}."""
    with _pending_lock:
        items = [(cid, d) for cid, (d, _e) in _pending.items()]
        if _writing and _writing[0] not in _pending:  # ein wartender Stand ist neuer
            items.append(_writing)
    return {cid: {"id": cid, "title": d.get("title") or "Chat", "updated": d.get("updated", ""),
                  "expert": bool(d.get("experte"))} for cid, d in items}


def list_all() -> list[dict]:
    """Alle Chats (id, title, updated), neueste zuerst."""
    waiting = _unwritten()  # vor dem Lesen der Dateien: was danach fertig geschrieben wird, steht dann in der Datei
    out, seen = [], set()
    for f in CHAT_DIR.glob("*.json") if CHAT_DIR.is_dir() else []:
        try:
            st = f.stat()
            stamp = (st.st_mtime_ns, st.st_size)
            cached = _index.get(f.name)
            if not cached or cached[0] != stamp:
                cached = _index[f.name] = (stamp, _meta(f))
        except (OSError, ValueError, KeyError, TypeError):
            continue
        seen.add(f.name)
        out.append(cached[1])
    for gone in set(_index) - seen:
        del _index[gone]
    # noch nicht geschrieben: schon mit neuem Titel und Zeitstempel zeigen
    out = [c for c in out if c["id"] not in waiting] + list(waiting.values())
    return sorted(out, key=lambda c: c["updated"], reverse=True)


def group_label(updated: str) -> str:
    try:
        day = datetime.fromisoformat(updated).date()
    except ValueError:
        return tr('Älter')
    today = datetime.now().date()
    if day == today:
        return tr('Heute')
    if day == today - timedelta(days=1):
        return tr('Gestern')
    if day > today - timedelta(days=7):
        return tr('Letzte 7 Tage')
    if day > today - timedelta(days=30):
        return tr('Letzte 30 Tage')
    return tr('Älter')
