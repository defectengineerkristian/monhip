"""3D-Modelle aus einem Bild mit trellis.cpp (TRELLIS.2 in C++/GGML): Programm von GitHub nach
server/trellis-<Version>-<Art>/, Modelle von Hugging Face nach modelle/3d/<Variante>/. Je Modell läuft trellis-cli
(Bild → GLB). Kein Paket für den Prozessor allein und keines für macOS."""

import platform
import re
import threading
from pathlib import Path

import downloads
import engines
import llamacpp
import plattform
from i18n import tr

SERVER_DIR = llamacpp.SERVER_DIR
MODEL_DIR = plattform.DATA_DIR / "modelle" / "3d"
RELEASES_URL = "https://api.github.com/repos/pwilkin/trellis.cpp/releases?per_page=10"
HF_URL = "https://huggingface.co/ilintar/trellis2-gguf/resolve/main/{path}"
CLI_EXE = plattform.exe("trellis-cli")
FILES = ("birefnet.gguf", "dinov3.gguf", "ss_flow.gguf", "ss_dec.gguf", "shape_flow_512.gguf", "shape_flow_1024.gguf",
         "shape_dec.gguf", "tex_flow_512.gguf", "tex_flow_1024.gguf", "tex_dec.gguf")
_FOLDER_RE = re.compile(r"trellis-([\d.]+)-(cuda12|cuda|vulkan)$")   # Ordner in server/: trellis-0.8.1-vulkan …
_TAG_RE = re.compile(r"v?(\d+(?:\.\d+)*)$")                          # Releases heißen „v0.8.1“
# Varianten der Modelldateien: gleiche Namen in Unterordnern des Repositorys
VARIANTS = {  # die erste ist der Standard (DEFAULT_VARIANT)
    "q8": {"name": "TRELLIS.2 (Q8)", "sub": "q8/", "gb": 9.5,
           "label": tr('TRELLIS.2 – nahezu volle Genauigkeit (9,5 GB)')},
    "f16": {"name": "TRELLIS.2", "sub": "", "gb": 16.5,
            "label": tr('TRELLIS.2 – volle Genauigkeit (16,5 GB)')},
    "q4": {"name": "TRELLIS.2 (Q4)", "sub": "q4/", "gb": 6.0,
           "label": tr('TRELLIS.2 – kleiner, etwas ungenauer (6 GB)')},
}
DEFAULT_VARIANT = "q8"
LICENSE = tr('TRELLIS.2 und BiRefNet: MIT-Lizenz · DINOv3 (Bildverständnis): DINOv3-Lizenz von Meta')
RESOLUTIONS = (1024, 512)  # Feinheit der Form: 1024 (ab 16 GB Grafikspeicher) bzw. 512 (schneller)
# Schritte von trellis-cli und ihr ungefährer Anteil an der Rechenzeit
STAGE_SHARE = {1: 0.03, 2: 0.02, 3: 0.12, 4: 0.38, 5: 0.08, 6: 0.30, 7: 0.07}
_STAGE_RE = re.compile(r"^\s*\[(\d)/\d\]")
_FLOW_RE = re.compile(r"\[flow\]\s+\[[#.]*\]\s*(\d+)/(\d+).*?(?:~(\d+)s left)?\s*$")


def stage_name(n: int) -> str:
    return {1: tr('Hintergrund entfernen'), 2: tr('Bild auswerten'), 3: tr('Grundform'), 4: tr('Form verfeinern'),
            5: tr('Oberfläche bilden'), 6: tr('Farben und Material'), 7: tr('Speichern')}.get(n, "")


Cancelled = engines.Cancelled


# ---------------------------------------------------------------- Installiert?

def variant_key(key: str | None) -> str:
    """Gültige Variante: die gewählte, sonst eine schon vollständig vorhandene, sonst der Standard."""
    if key in VARIANTS:
        return key
    return next((k for k in VARIANTS if model_ready(k)), DEFAULT_VARIANT)


def model_files(key: str) -> list[tuple[Path, str]]:
    """[(Zieldatei, URL)] der Modelldateien einer Variante."""
    v = VARIANTS[variant_key(key)]
    folder = MODEL_DIR / variant_key(key)
    return [(folder / name, HF_URL.format(path=v["sub"] + name)) for name in FILES]


def model_ready(key: str) -> bool:
    return key in VARIANTS and all(dest.is_file() for dest, _ in model_files(key))


def find_cli() -> Path | None:
    """trellis-cli(.exe) – CUDA vor Vulkan, neueste Version zuerst; unter Linux sonst der aus dem PATH."""
    return engines.find_program(SERVER_DIR, _FOLDER_RE, CLI_EXE,
                                order=lambda m: tuple(-int(x) for x in m.group(1).split(".")))


def ready(key: str) -> bool:
    return bool(find_cli() and model_ready(key))


def describe(key: str) -> str:
    """Kurzer Stand für Einstellungen und Kopfzeile: Programm und Modell."""
    key = variant_key(key)
    name = VARIANTS[key]["name"]
    return (engines.describe(find_cli(), _FOLDER_RE, "trellis.cpp", tr('3D-Engine noch nicht installiert'), str)
            + (tr(' · Modell {0}', name) if model_ready(key) else tr(' · Modell {0} fehlt noch', name)))


def missing_gb(key: str) -> float:
    """Ungefähr noch herunterzuladen (GB), ohne Netz geschätzt."""
    files = model_files(key)
    gone = sum(1 for dest, _ in files if not dest.is_file())
    return VARIANTS[variant_key(key)]["gb"] * gone / len(files) + (0.0 if find_cli() else 0.5)


# ---------------------------------------------------------------- Herunterladen

def compute_capability() -> tuple[int, int] | None:
    """Compute Capability der ersten NVIDIA-Karte (nvidia-smi), z. B. (8, 9) – unbekannt: None."""
    out = plattform.output(["nvidia-smi", "--query-gpu=compute_cap", "--format=csv,noheader"])
    m = re.search(r"(\d+)\.(\d+)", out)
    return (int(m.group(1)), int(m.group(2))) if m else None


def _pick(release: dict, vendor: str, cuda: tuple[int, int] | None, cc: tuple[int, int] | None,
          linux: bool = not plattform.WINDOWS, mac: bool = plattform.MAC) -> tuple[str, dict | None]:
    """Passendes Paket eines Releases → (Art, Asset): CUDA nur, wenn Treiber und Karte passen („cuda“ ab Turing,
    „cuda12“ für Pascal/Volta), sonst Vulkan. Nur Windows und Linux auf x64."""
    if mac or platform.machine().lower() not in ("amd64", "x86_64", "x64"):
        return "", None
    ending = "linux-x64.tar.gz" if linux else "windows-x64.zip"
    assets = {a.get("name"): a for a in release.get("assets", [])}
    if vendor == "nvidia" and cuda and cc:
        if cc >= (7, 5) and cuda >= (13, 0) and f"trellis-cuda-{ending}" in assets:
            return "cuda", assets[f"trellis-cuda-{ending}"]
        if (6, 0) <= cc < (7, 5) and cuda >= (12, 0) and f"trellis-cuda12-{ending}" in assets:
            return "cuda12", assets[f"trellis-cuda12-{ending}"]
    if f"trellis-vulkan-{ending}" in assets:
        return "vulkan", assets[f"trellis-vulkan-{ending}"]
    return "", None


def plan(key: str = DEFAULT_VARIANT, update: bool = True) -> dict:
    """Was fehlt (Netzwerk, im Thread): program, weights (fehlende Modelldateien), size. update=False: eine
    vorhandene 3D-Engine nicht aktualisieren."""
    key = variant_key(key)
    p = {"tag": "", "kind": "", "gpu": "", "target": None, "program": [], "variant": key}
    installed = bool(find_cli())
    if update or not installed:
        vendor, p["gpu"], cuda = llamacpp.detect_gpu()
        cc = compute_capability() if vendor == "nvidia" else None

        def pick(rel):
            m = _TAG_RE.match(rel.get("tag_name", ""))
            kind, asset = _pick(rel, vendor, cuda, cc) if m and not rel.get("prerelease") else ("", None)
            return (rel["tag_name"], m.group(1), kind, asset) if asset else None

        found = engines.find_release(RELEASES_URL, "trellis.cpp", pick, installed)
        if found:
            p["tag"], version, kind, asset = found
            p.update(kind=engines.kind_label(kind), target=SERVER_DIR / f"trellis-{version}-{kind}")
            if not (p["target"] / CLI_EXE).is_file():
                p["program"] = [downloads.asset_file(asset)]
    p["weights"] = engines.weights(model_files(key))
    p["size"] = engines.total_size(p)
    return p


def install(p: dict, progress, cancel):
    """Lädt, was plan() aufzählt: Programm nach server/trellis-<Version>-<Art>/, dann die Modelldateien."""
    engines.install(p, SERVER_DIR, CLI_EXE, _FOLDER_RE, progress, cancel)


# ---------------------------------------------------------------- Erzeugen

def parse_progress(line: str, state: dict) -> bool:
    """Zeile der Ausgabe von trellis-cli auswerten (stage 1–7, step/steps, eta). True, wenn sich etwas geändert hat."""
    m = _STAGE_RE.match(line)
    if m:
        state.update(stage=int(m.group(1)), step=0, steps=0, eta=None)
        return True
    m = _FLOW_RE.search(line)
    if m:
        state.update(step=int(m.group(1)), steps=int(m.group(2)), eta=int(m.group(3)) if m.group(3) else None)
        return True
    return False


def fraction(state: dict) -> float:
    """Ungefährer Anteil der erledigten Arbeit (0–1) aus parse_progress."""
    stage = state.get("stage") or 0
    done = sum(share for n, share in STAGE_SHARE.items() if n < stage)
    inner = state["step"] / state["steps"] if state.get("steps") else 0.0
    return min(1.0, done + STAGE_SHARE.get(stage, 0) * inner)


def generate(key: str, image: Path, out: Path, resolution: int, seed: int, stop: threading.Event,
             on_progress=None, log=None) -> Path:
    """Bild (PNG) → 3D-Modell (GLB) in out. Blockiert; on_progress(state) je neuem Stand, log(zeile) bekommt die
    Ausgabe, stop bricht ab. Hilfsdateien landen neben out – am besten ein eigener leerer Ordner."""
    exe, key = find_cli(), variant_key(key)
    if not exe or not model_ready(key):
        raise RuntimeError(tr('3D-Engine oder Modell fehlt – bitte unter Einstellungen → Medien herunterladen.'))
    args = [str(exe), "-i", str(image), "-o", str(out), "--models", str(MODEL_DIR / key),
            "--res", str(resolution if resolution in RESOLUTIONS else RESOLUTIONS[0]), "--seed", str(seed),
            "--require-gpu"]  # ohne Grafikkarte lieber gleich eine Meldung als stundenlanges Rechnen
    state, tail = {"stage": 0, "step": 0, "steps": 0, "eta": None}, []

    def pump(proc):
        for raw in proc.stdout:
            line = raw.decode("utf-8", "replace")
            if log:
                log(line)
            tail.append(line.strip())
            del tail[:-12]
            if parse_progress(line, state) and on_progress:
                on_progress(dict(state))

    code = engines.run(args, exe, stop, pump, log, cwd=out.parent)
    if code != 0 or not out.is_file():
        raise RuntimeError(tr('Das 3D-Modell ließ sich nicht erzeugen (Code {0}): {1}', code, engines.reason(tail)))
    return out
