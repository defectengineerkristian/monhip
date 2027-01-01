"""Eigener llama.cpp: installierte Versionen in server/ finden, Grafikkarte erkennen und die passende Version von
GitHub laden."""

import platform
import re
from pathlib import Path

import downloads
import engines
import plattform
from i18n import tr

SERVER_DIR = plattform.DATA_DIR / "server"
RELEASES_URL = "https://api.github.com/repos/ggml-org/llama.cpp/releases?per_page=10"
# Ordnername = Name der Download-Datei (Linux-CPU und macOS: Art ergänzt, siehe _folder)
_FOLDER_RE = re.compile(r"llama-b(\d+)-bin-(?:win|ubuntu|macos)-(.+)-(?:x64|arm64)$")
SERVER_EXE = plattform.exe("llama-server")


# ---------------------------------------------------------------- Installierte Server

def find_llama_servers() -> list[dict]:
    """Alle server/*/llama-server(.exe): CUDA > ROCm > Vulkan > Sonstige > CPU, neueste zuerst; unter Linux zuletzt
    einer aus dem PATH. build 0: Fassung unbekannt (von Hand abgelegt, aus dem PATH)."""
    found = []
    for exe in SERVER_DIR.glob(f"*/{SERVER_EXE}") if SERVER_DIR.is_dir() else []:
        folder = exe.parent.name
        if folder.endswith((".part", ".alt")):
            continue
        m = _FOLDER_RE.match(folder)
        if m:
            build, kind, label = int(m.group(1)), m.group(2), f"b{m.group(1)} · {engines.kind_label(m.group(2))}"
        else:  # von Hand abgelegt
            build, kind, label = 0, folder.lower(), folder
        found.append(((engines.kind_rank(kind), -build), {"label": label, "exe": str(exe), "build": build}))
    system = None if plattform.WINDOWS else plattform.which("llama-server")
    if system:
        found.append(((9, 0), {"label": tr('llama-server (System: {0})', system), "exe": system,
                              "build": 0}))
    return [s for _, s in sorted(found, key=lambda x: x[0])]


# ---------------------------------------------------------------- Grafikkarte

def _linux_gpus() -> list[str]:
    """Namen aus lspci, ohne lspci wenigstens der Hersteller aus /sys/class/drm."""
    names = [line.split(": ", 1)[-1].strip() for line in plattform.output(["lspci"]).splitlines()
             if re.search(r"VGA compatible controller|3D controller|Display controller", line)]
    if not names:
        vendors = {"0x10de": "NVIDIA", "0x1002": "AMD", "0x8086": "Intel"}
        for f in sorted(Path("/sys/class/drm").glob("card*/device/vendor")):
            try:
                name = vendors.get(f.read_text().strip())
            except OSError:
                continue
            if name and name not in names:
                names.append(name)
    return names


def _mac_gpu() -> str:
    """Name der Grafik („Apple M2 Pro“, bei Intel-Macs etwa „AMD Radeon Pro 5500M“)."""
    out = plattform.output(["system_profiler", "SPDisplaysDataType"])
    names = [line.split(":", 1)[1].strip() for line in out.splitlines() if line.strip().startswith("Chipset Model:")]
    return names[0] if names else plattform.output(["sysctl", "-n", "machdep.cpu.brand_string"]).strip()


def _is_card(name: str) -> bool:
    """Eigene Grafikkarte? Karten heißen „Radeon RX 9070 XT“ oder „Radeon Pro W7900“, die Grafik im Prozessor
    „Radeon(TM) Graphics“, „Radeon 780M Graphics“ oder „Radeon RX Vega 11 Graphics“."""
    return bool(re.search(r"\b(RX|Pro|VII|R9700)\b", name, re.I)) and not name.lower().endswith("graphics")


def detect_gpu() -> tuple[str, str, tuple[int, int] | None]:
    """(Hersteller „nvidia“/„amd“/„intel“/„apple“/„“, Name, höchste vom NVIDIA-Treiber unterstützte CUDA-Version)."""
    if plattform.MAC:
        name = _mac_gpu()
        vendor = next((v for v, keys in (("apple", ("apple",)), ("amd", ("amd", "radeon")), ("intel", ("intel",)))
                       if any(k in name.lower() for k in keys)), "")
        return vendor, name or tr("unbekannt"), None
    if plattform.WINDOWS:
        names = [n.strip() for n in plattform.powershell(
            "(Get-CimInstance Win32_VideoController).Name").splitlines() if n.strip()]
    else:
        names = _linux_gpus()
    m = re.search(r"CUDA (?:UMD )?Version:\s*(\d+)\.(\d+)", plattform.output(["nvidia-smi"]))  # alte/neue Treiber
    cuda = (int(m.group(1)), int(m.group(2))) if m else None
    # NVIDIA vor AMD vor Intel, je Hersteller die eigene Karte zuerst: sie gewinnt gegen die Grafik im Prozessor
    for vendor, keys in (("nvidia", ("nvidia",)), ("amd", ("amd", "radeon")), ("intel", ("intel",))):
        for name in sorted(names, key=lambda n: not _is_card(n)):
            if any(k in name.lower() for k in keys):
                return vendor, name, cuda
    return "", (names[0] if names else tr("unbekannt")), cuda


# ---------------------------------------------------------------- Herunterladen

def _pick_assets(release: dict, vendor: str, cuda: tuple[int, int] | None,
                 linux: bool = not plattform.WINDOWS, mac: bool = plattform.MAC) -> tuple[str, list[dict]]:
    """CUDA (höchste vom Treiber unterstützte, samt cudart), sonst Vulkan, sonst CPU; macOS: Metal bzw. CPU."""
    arch = "arm64" if platform.machine().lower() in ("arm64", "aarch64") else "x64"
    tag = release["tag_name"]
    assets = {a["name"]: a for a in release.get("assets", [])}
    if mac:
        found = assets.get(f"llama-{tag}-bin-macos-{arch}.tar.gz") or assets.get(f"llama-{tag}-bin-macos-{arch}.zip")
        return ("Metal" if arch == "arm64" else "CPU", [found]) if found else ("", [])
    system, ext = ("ubuntu", ".tar.gz") if linux else ("win", ".zip")

    def main(kind):
        if linux and kind == "cpu":  # unter Linux heißt die CPU-Fassung nur „bin-ubuntu-x64“
            return assets.get(f"llama-{tag}-bin-ubuntu-{arch}{ext}")
        return assets.get(f"llama-{tag}-bin-{system}-{kind}-{arch}{ext}")

    if vendor == "nvidia":
        pat = re.compile(rf"llama-{re.escape(tag)}-bin-{system}-cuda-(\d+)\.(\d+)-{arch}{re.escape(ext)}$")
        versions = sorted((int(m.group(1)), int(m.group(2))) for n in assets if (m := pat.match(n)))
        usable = [v for v in versions if v <= cuda] if cuda else versions[:1]  # ohne nvidia-smi: älteste
        if usable:
            ver = "%d.%d" % usable[-1]
            runtime = assets.get(f"cudart-llama-{tag}-bin-ubuntu-cuda-{ver}-{arch}{ext}" if linux else
                                 f"cudart-llama-bin-win-cuda-{ver}-{arch}.zip")
            return f"CUDA {ver}", [main(f"cuda-{ver}")] + ([runtime] if runtime else [])
    if vendor and main("vulkan"):
        return "Vulkan", [main("vulkan")]
    if main("cpu"):
        return "CPU", [main("cpu")]
    return "", []


def plan() -> dict:
    """Neuestes passendes Release (Netzwerk, im Thread)."""
    vendor, gpu, cuda = detect_gpu()

    def pick(rel):
        kind, assets = _pick_assets(rel, vendor, cuda) if re.fullmatch(r"b\d+", rel.get("tag_name", "")) else ("", [])
        return (rel["tag_name"], kind, assets) if assets else None

    tag, kind, assets = engines.find_release(RELEASES_URL, "llama.cpp", pick, missing=tr(
        'Auf GitHub wurde keine passende llama.cpp-Version für diesen Mac gefunden – mit '
        'Homebrew geht es auch: brew install llama.cpp (Monhip findet llama-server dann selbst).')
        if plattform.MAC else "")
    target = SERVER_DIR / _folder(assets[0]["name"])
    p = {"tag": tag, "kind": kind, "gpu": gpu, "target": target, "weights": [],
         "program": [] if (target / SERVER_EXE).is_file() else [downloads.asset_file(a) for a in assets]}
    return {**p, "size": engines.total_size(p)}


def _folder(asset_name: str) -> str:
    """Ordner für eine Download-Datei: Name ohne Endung, bei Linux-CPU und macOS um die Art ergänzt (wie unter
    Windows), damit _FOLDER_RE sie erkennt."""
    name = asset_name.removesuffix(".zip").removesuffix(".tar.gz")
    name = re.sub(r"-bin-macos-arm64$", "-bin-macos-metal-arm64", name)
    name = re.sub(r"-bin-macos-x64$", "-bin-macos-cpu-x64", name)
    return re.sub(r"-bin-ubuntu-(x64|arm64)$", r"-bin-ubuntu-cpu-\1", name)


def install(p: dict, progress, cancel) -> Path:
    """→ llama-server"""
    engines.install(p, SERVER_DIR, SERVER_EXE, _FOLDER_RE, progress, cancel)
    return p["target"] / SERVER_EXE
