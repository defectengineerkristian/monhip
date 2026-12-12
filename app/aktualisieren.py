"""Manuelle Updates (Einstellungen → Erweitert): die neueste Fassung auf GitHub suchen und einspielen – je nachdem,
wie Monhip installiert ist (install_kind):

- „setup“ – Windows mit dem Installer (installation.json im Programmordner): Monhip-Setup.exe der neuen Fassung laden
  und starten; er bringt alles auf den neuen Stand.
- „deb“ – Linux-Paket (Programm unter /opt/monhip): das neue .deb laden. Installieren braucht Administratorrechte –
  über pkexec (Passwortabfrage des Systems), sonst mit dem angezeigten Befehl.
- „git“ – ein Klon des Repositorys: git pull.
- „files“ – sonst (z. B. macOS oder ein entpackter Ordner): app/ und Monhip.pyw durch die aus dem .deb des Releases
  ersetzen. Die alten bleiben als app.vorher daneben; Chats, Modelle und Einstellungen werden nicht angefasst.

Geladen wird nur, was GitHub mit einer SHA-256-Prüfsumme im Release ausweist (downloads.download prüft sie).
"""

import io
import re
import shutil
import subprocess
import tarfile
from pathlib import Path

import downloads
import plattform

REPO = "defectengineerkristian/monhip"
LATEST_URL = f"https://api.github.com/repos/{REPO}/releases/latest"
RELEASES_PAGE = f"https://github.com/{REPO}/releases"
KEEP_NAME = "app.vorher"   # die bisherigen Programmdateien („files“)


class UpdateError(RuntimeError):
    pass


def parse_version(text) -> tuple[int, ...]:
    """„v0.0.3“ → (0, 0, 3); Unlesbares → ()."""
    m = re.search(r"(\d+(?:\.\d+)*)", str(text or ""))
    return tuple(int(x) for x in m.group(1).split(".")) if m else ()


def newer(remote: str, local: str) -> bool:
    r, loc = parse_version(remote), parse_version(local)
    return bool(r) and r > loc


def install_kind(code_dir: Path | None = None) -> str:
    """Wie ist Monhip installiert? „setup“, „deb“, „git“ oder „files“ (siehe oben)."""
    code_dir = Path(code_dir or plattform.CODE_DIR)
    if (code_dir / ".git").exists():
        return "git"
    if plattform.WINDOWS and (code_dir / "installation.json").is_file():
        return "setup"
    if plattform.LINUX and code_dir.as_posix().startswith("/opt/monhip"):
        return "deb"
    return "files"


def latest(timeout: float = 20) -> dict:
    """Neuestes Release auf GitHub → {"version", "tag", "page", "notes", "assets": {Name: {"url", "sha256", "size"}}}."""
    try:
        data = downloads.get_json(LATEST_URL, timeout)
    except OSError as e:
        raise UpdateError(f"GitHub ist gerade nicht erreichbar ({e}).") from None
    if not isinstance(data, dict) or not data.get("tag_name"):
        raise UpdateError("Auf GitHub gibt es noch keine veröffentlichte Fassung.")
    assets = {}
    for a in data.get("assets") or []:
        if isinstance(a, dict) and a.get("name") and a.get("browser_download_url"):
            assets[str(a["name"])] = {"url": str(a["browser_download_url"]), "sha256": downloads.asset_sha256(a),
                                      "size": int(a.get("size") or 0)}
    tag = str(data["tag_name"])
    return {"version": ".".join(map(str, parse_version(tag))) or tag, "tag": tag,
            "page": str(data.get("html_url") or RELEASES_PAGE), "notes": str(data.get("body") or "")[:4000],
            "assets": assets}


def asset_for(info: dict, kind: str) -> tuple[str, dict]:
    """Welche Datei des Releases für diese Installationsart: der Installer (Windows) oder das .deb (alles andere)."""
    if kind == "setup":
        names = ["Monhip-Setup.exe"]
    else:
        names = [n for n in info["assets"] if re.fullmatch(r"monhip_[\w.~+-]+_all\.deb", n)]
    for name in names:
        a = info["assets"].get(name)
        if a:
            if not a.get("sha256"):  # ohne Prüfsumme nichts ausführen bzw. einspielen
                raise UpdateError(f"Für „{name}“ nennt GitHub keine Prüfsumme – das Update wird nicht eingespielt.")
            return name, a
    raise UpdateError("Im Release fehlt die passende Datei für diese Installation.")


def fetch(asset: dict, dest: Path, progress, cancel) -> Path:
    """Datei des Releases laden (mit Prüfsumme) – erst als .part, dann umbenannt."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    try:
        downloads.download(asset["url"], part, progress, cancel, total=asset.get("size") or 0, sha256=asset["sha256"])
        if cancel.is_set():
            raise UpdateError("Abgebrochen.")
        part.replace(dest)
    finally:
        part.unlink(missing_ok=True)
    return dest


def _deb_data(deb: Path) -> tarfile.TarFile:
    """data.tar.* aus dem .deb (ar-Archiv) öffnen."""
    raw = deb.read_bytes()
    if not raw.startswith(b"!<arch>\n"):
        raise UpdateError("Das ist kein Debian-Paket.")
    pos = 8
    while pos + 60 <= len(raw):
        header = raw[pos:pos + 60]
        name = header[:16].decode("ascii", "replace").strip().rstrip("/")
        size = int(header[48:58].decode("ascii").strip() or 0)
        body = raw[pos + 60:pos + 60 + size]
        if name.startswith("data.tar"):
            return tarfile.open(fileobj=io.BytesIO(body), mode="r:*")
        pos += 60 + size + (size % 2)
    raise UpdateError("Im Paket fehlen die Programmdateien.")


def apply_files(deb: Path, code_dir: Path | None = None) -> str:
    """„files“: app/ und Monhip.pyw aus dem .deb einspielen. Erst neben das Programm entpacken (app.neu), dann tauschen
    – geht etwas schief, bleibt der alte Stand. → Hinweis für die Anzeige."""
    code_dir = Path(code_dir or plattform.CODE_DIR)
    stage = code_dir / "app.neu"
    shutil.rmtree(stage, ignore_errors=True)
    stage.mkdir()
    launcher = None
    with _deb_data(deb) as tf:
        for m in tf.getmembers():
            name = m.name.lstrip("./")
            if not m.isfile() or not name.startswith("opt/monhip/"):
                continue
            rel = Path(name[len("opt/monhip/"):])
            if rel == Path("Monhip.pyw"):
                launcher = tf.extractfile(m).read()
            elif rel.parts and rel.parts[0] == "app" and ".." not in rel.parts:
                target = stage.joinpath(*rel.parts[1:])
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(tf.extractfile(m).read())
    if not (stage / "monhip.py").is_file():
        shutil.rmtree(stage, ignore_errors=True)
        raise UpdateError("Im Paket fehlen die Programmdateien.")
    app, keep = code_dir / "app", code_dir / KEEP_NAME
    shutil.rmtree(keep, ignore_errors=True)
    app.rename(keep)
    try:
        stage.rename(app)
    except OSError:
        keep.rename(app)  # alter Stand zurück
        raise
    if launcher:
        (code_dir / "Monhip.pyw").write_bytes(launcher)
    return f"Die bisherigen Programmdateien liegen als „{KEEP_NAME}“ daneben."


def git_pull(code_dir: Path | None = None) -> str:
    """„git“: neuesten Stand holen (nur vorwärts – eigene Änderungen werden nie überschrieben)."""
    code_dir = Path(code_dir or plattform.CODE_DIR)
    git = shutil.which("git")
    if not git:
        raise UpdateError("Git ist nicht installiert.")
    r = subprocess.run([git, "-C", str(code_dir), "pull", "--ff-only"], capture_output=True, text=True, timeout=300,
                       creationflags=plattform.NO_WINDOW)
    if r.returncode:
        raise UpdateError((r.stderr or r.stdout).strip()[-600:] or "git pull ist fehlgeschlagen.")
    return (r.stdout or "").strip()[-600:]


def deb_command(deb: Path) -> list[str] | None:
    """„deb“: so wird das Paket mit grafischer Passwortabfrage installiert (pkexec) – None, wenn das hier nicht geht."""
    pkexec, apt = shutil.which("pkexec"), shutil.which("apt-get")
    return [pkexec, apt, "install", "-y", str(deb)] if pkexec and apt else None


def install_deb(deb: Path) -> str:
    cmd = deb_command(deb)
    if not cmd:
        raise UpdateError("pkexec fehlt")
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
    if r.returncode:
        raise UpdateError((r.stderr or r.stdout).strip()[-600:] or f"Installation fehlgeschlagen (Code {r.returncode}).")
    return (r.stdout or "").strip()[-300:]


def startup_state(cfg: dict, version: str) -> tuple[bool, bool]:
    """Frage beim Start (config.json: update_prompt, update_seen_version) → (fragen?, cfg geändert?).
    „Nein danke“ setzt update_prompt auf False – dann bleibt Monhip still, bis es aktualisiert wurde. Das zeigt die
    Versionsnummer: Ist sie seit dem letzten Start eine andere (egal ob über Einstellungen → Erweitert, apt, git pull
    oder den Installer), ist die Frage wieder an."""
    changed = False
    seen = str(cfg.get("update_seen_version") or "")
    if seen != version:
        if seen and not cfg.get("update_prompt", True):  # aktualisiert seit dem „Nein danke“
            cfg["update_prompt"] = True
        cfg["update_seen_version"] = version
        changed = True
    return bool(cfg.get("update_prompt", True)), changed


def notes_text(notes: str, lines: int = 8, limit: int = 600) -> str:
    """Die ersten Zeilen der Versionshinweise (Markdown) als schlichter Text für die Frage beim Start."""
    out = []
    for line in str(notes or "").splitlines():
        line = re.sub(r"^[#>\s]+", "", line).strip()
        line = re.sub(r"^[-*]\s+", "• ", line).replace("**", "")
        if line:
            out.append(line)
        if len(out) >= lines:
            break
    text = "\n".join(out)
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"
