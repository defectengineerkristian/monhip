"""Galerie der erzeugten Bilder: PNGs in bilder/, Einträge in bilder/bilder.json (neueste zuerst), Vorschauen in
bilder/.vorschau/. Maßgeblich sind die PNGs: fehlt eine, verschwindet ihr Eintrag; eine neue ohne Eintrag kommt
dazu (Beschreibung aus „parameters“)."""

import json
import re
import shutil
import struct
import threading
import zlib
from datetime import datetime
from pathlib import Path

import images
import plattform

DIR = plattform.DATA_DIR / "bilder"
META_MAX = 1024 * 1024  # so viel wird vor den Bilddaten höchstens gelesen und entpackt
CHUNKS_MAX = 256        # … in höchstens so vielen Blöcken
BESIDE = {"model3d": ".glb", "video": ".webm"}  # Vorlagebild bzw. erstes Bild als PNG, das Eigentliche daneben


def _inflate(data: bytes, limit: int) -> bytes:
    """zlib entpacken, aber höchstens limit Bytes – eine präparierte PNG brächte Monhip sonst beim Start zum Absturz."""
    if limit <= 0:  # max_length 0 hieße bei zlib „ohne Grenze“
        return b""
    return zlib.decompressobj().decompress(data, limit)


def png_text(path: Path, limit: int = 64 * 1024) -> dict[str, str]:
    """Textfelder (tEXt, zTXt, iTXt) vor den Bilddaten – höchstens META_MAX Bytes in CHUNKS_MAX Blöcken, je Feld
    höchstens limit Bytes."""
    out: dict[str, str] = {}
    budget = META_MAX
    try:
        with open(path, "rb") as f:
            if f.read(8) != b"\x89PNG\r\n\x1a\n":
                return out
            for _ in range(CHUNKS_MAX):
                head = f.read(8)
                if len(head) < 8:
                    break
                size, kind = struct.unpack(">I4s", head)
                if kind in (b"IDAT", b"IEND") or size > limit or size > budget:
                    break
                budget -= size
                data = f.read(size)
                f.read(4)  # Prüfsumme
                try:
                    if kind == b"tEXt":
                        key, _, value = data.partition(b"\0")
                        out[key.decode("latin-1")] = value.decode("latin-1")
                    elif kind == b"zTXt":
                        key, _, rest = data.partition(b"\0")
                        value = _inflate(rest[1:], min(limit, budget))
                        budget -= len(value)
                        out[key.decode("latin-1")] = value.decode("latin-1")
                    elif kind == b"iTXt":
                        key, _, rest = data.partition(b"\0")
                        compressed, rest = rest[0], rest[2:]
                        _lang, _, rest = rest.partition(b"\0")
                        _tkey, _, value = rest.partition(b"\0")
                        value = _inflate(value, min(limit, budget)) if compressed else value
                        budget -= len(value) if compressed else 0
                        out[key.decode("latin-1")] = value.decode("utf-8", "replace")
                except (ValueError, zlib.error, IndexError):
                    continue
    except OSError:
        pass
    return out


def parse_parameters(text: str) -> dict:
    """A1111-Erzeugungsdaten („Beschreibung\\nNegative prompt: …\\nSteps: 4, …, Seed: 42, Size: 1024x1024“)."""
    lines = (text or "").strip().split("\n")
    prompt, rest = [], []
    for i, line in enumerate(lines):
        if line.startswith(("Negative prompt:", "Steps:")):
            rest = lines[i:]
            break
        prompt.append(line)
    info: dict = {"prompt": "\n".join(prompt).strip()}
    tail = " ".join(rest)
    m = re.search(r"\bSeed: (-?\d+)", tail)
    if m:
        info["seed"] = int(m.group(1))
    m = re.search(r"\bSize: (\d+)x(\d+)", tail)
    if m:
        info["width"], info["height"] = int(m.group(1)), int(m.group(2))
    return info


class Gallery:
    """Die Bilder in folder, items neueste zuerst. Gesperrt: fertige Bilder kommen aus einem Hintergrund-Thread."""

    def __init__(self, folder: Path | None = None):
        self.dir = Path(folder or DIR)
        self.index = self.dir / "bilder.json"
        self.thumbs = self.dir / ".vorschau"
        self.items: list[dict] = []
        self._lock = threading.RLock()
        self.load()

    # ------------------------------------------------------------ Lesen / Schreiben

    def load(self):
        with self._lock:
            try:
                saved = json.loads(self.index.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                saved = []
            items, known = [], set()
            for e in saved if isinstance(saved, list) else []:
                name = e.get("file") if isinstance(e, dict) else None
                # nur ein Dateiname in diesem Ordner (Löschen trifft nie etwas daneben)
                if (isinstance(name, str) and name == Path(name).name and name.lower().endswith(".png")
                        and name.lower() not in known and (self.dir / name).is_file()):
                    items.append(e)
                    known.add(name.lower())
            added = False
            for p in sorted(self.dir.glob("*.png")) if self.dir.is_dir() else []:
                if p.name.lower() in known:
                    continue
                info = parse_parameters(png_text(p).get("parameters", ""))
                if "width" not in info:
                    try:
                        info["width"], info["height"] = images.size(p)
                    except (OSError, ValueError):
                        pass
                created = datetime.fromtimestamp(p.stat().st_mtime).isoformat(timespec="seconds")
                for kind, ext in BESIDE.items():
                    if p.with_suffix(ext).is_file():
                        info[kind] = p.with_suffix(ext).name
                items.append({"file": p.name, "created": created, **info})
                added = True
            items.sort(key=lambda e: str(e.get("created", "")), reverse=True)
            self.items = items
            if added:
                self.save()

    def save(self):
        with self._lock:
            plattform.write_file(self.index, json.dumps(self.items, indent=1, ensure_ascii=False))

    # ------------------------------------------------------------ Bilder

    def path(self, item: dict) -> Path:
        return self.dir / item["file"]

    def thumb(self, item: dict) -> Path:
        return self.thumbs / item["file"]

    def add(self, png: bytes, info: dict) -> dict:
        """Neues Bild speichern und vorn einreihen; info: prompt, width, height, seed, model, seconds …"""
        return self._add(png, info)

    def _add(self, png: bytes, info: dict, kind: str = "", place=None) -> dict:
        """kind (BESIDE): dazu legt place(Ziel) die Datei daneben unter demselben Namen an."""
        with self._lock:
            self.dir.mkdir(parents=True, exist_ok=True)
            now = datetime.now()
            base = now.strftime("%Y-%m-%d %H-%M-%S")
            name, n = base, 2
            while any((self.dir / (name + ext)).exists() for ext in (".png", BESIDE.get(kind, ".png"))):
                name, n = f"{base} ({n})", n + 1
            item = {"file": f"{name}.png", "created": now.isoformat(timespec="seconds"), **info}
            if kind:
                item[kind] = name + BESIDE[kind]
                place(self.dir / item[kind])
            self.path(item).write_bytes(png)
            self.items.insert(0, item)
            self.save()
            return item

    def add_model(self, png: bytes, glb: Path, info: dict) -> dict:
        """Neues 3D-Modell: das Vorlagebild als Eintrag, die GLB-Datei daneben."""
        return self._add(png, info, "model3d", lambda target: shutil.move(str(glb), str(target)))

    def add_video(self, poster: bytes, video: bytes, info: dict) -> dict:
        """Neues Video: das erste Bild (PNG) als Eintrag, die WebM-Datei daneben."""
        return self._add(poster, info, "video", lambda target: target.write_bytes(video))

    def _beside(self, item: dict, kind: str) -> Path | None:
        name = item.get(kind)
        if not isinstance(name, str) or name != Path(name).name or not name.lower().endswith(BESIDE[kind]):
            return None  # nur ein Dateiname in diesem Ordner
        path = self.dir / name
        return path if path.is_file() else None

    def model_path(self, item: dict) -> Path | None:
        """GLB-Datei eines 3D-Modells (None bei einem Bild oder wenn sie fehlt)."""
        return self._beside(item, "model3d")

    def video_path(self, item: dict) -> Path | None:
        """WebM-Datei eines Videos (None bei einem Bild oder wenn sie fehlt)."""
        return self._beside(item, "video")

    def snapshot(self) -> list[dict]:
        """Kopie der Einträge – zum Durchgehen, während ein Thread Bilder hinzufügt."""
        with self._lock:
            return list(self.items)

    def find(self, name: str) -> dict | None:
        with self._lock:
            return next((e for e in self.items if e["file"] == name), None)

    def remove(self, item: dict):
        """Bild (samt GLB bzw. WebM) in den Papierkorb, Vorschau löschen, Eintrag entfernen."""
        with self._lock:
            for extra in (self.model_path(item), self.video_path(item)):
                if extra:
                    plattform.recycle(extra)
            p = self.path(item)
            if p.exists():
                plattform.recycle(p)
            self.thumb(item).unlink(missing_ok=True)
            self.items = [e for e in self.items if e["file"] != item["file"]]
            self.save()
