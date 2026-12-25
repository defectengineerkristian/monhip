"""Optionen, mit denen llama-server auf diesem Rechner schneller arbeitet – je nach Engine, Modell und Speicher. Was der
Nutzer unter „Extra-Argumente“ selbst angibt, bleibt unangetastet; verwendet wird nur, was --help der installierten
Fassung nennt (eine unbekannte Option beendet den Server)."""

import functools
import re
import shlex
import subprocess
from pathlib import Path

import plattform

MARGIN_MIB = 1024          # so viel Grafikspeicher bleibt frei (wie llama.cpp)
SLOTS_MIB = 256            # für mehrere Chats braucht llama-server so viel mehr, als llama-fit-params nennt
IMAGE_BUFFER = 1.35        # Bildverständnis samt Puffern, gemessen an der Größe seiner Datei
STEP_BYTES = 10            # so viel Grafikspeicher kostet ein Rechenschritt je Token Kontext und Token im Schritt
MTP_TOKENS = 2             # so viele Tokens sagt die Schicht im Modell höchstens voraus (mehr rechnet öfter umsonst)
CACHE_RAM_MIB = 8192       # Vorgabe von llama.cpp für den Zwischenspeicher früherer Chats
SYSTEM_MIB = 6144          # Arbeitsspeicher, der dem System und anderen Programmen bleibt
TENSOR_NAMES = 32 << 20    # so weit vorn in einer GGUF-Datei stehen die Namen ihrer Tensoren
MMPROJ_COUNTED = 9251      # ab diesem Build rechnet --fit das Bildverständnis selbst mit ein

_PLACEMENT = {"-ngl", "--gpu-layers", "--n-gpu-layers", "-ot", "--override-tensor", "-cmoe", "--cpu-moe", "-ncmoe",
              "--n-cpu-moe", "-ncffn", "--n-cpu-ffn", "-fit", "--fit", "-dev", "--device", "-ts", "--tensor-split",
              "-sm", "--split-mode", "-nkvo", "--no-kv-offload"}
_BATCH = {"-ub", "--ubatch-size", "-b", "--batch-size"}
_RELIEF = {"--mmproj-offload", "--no-mmproj-offload", "-mmdev", "--mmproj-device", "--op-offload", "--no-op-offload"}
_DRAFT = ("--spec-", "--draft", "-md", "--model-draft", "-hfd", "--mtp")
_EXPERTS = re.compile(rb"\.expert_count\x04\0\0\0(?!\0\0\0\0)")  # Eintrag in der GGUF-Datei: uint32, nicht 0
_failed: dict[tuple[str, str], int] = {}  # (Engine, Modell) → gescheiterte Starts


def split(extra: str) -> list[str]:
    """Die Extra-Argumente des Nutzers als Liste."""
    return shlex.split(extra, posix=not plattform.WINDOWS)


def _ask(exe, *args, timeout: float = 60) -> str:
    try:
        r = subprocess.run([str(exe), *args], capture_output=True, encoding="utf-8", errors="replace", timeout=timeout,
                           stdin=subprocess.DEVNULL, env=plattform.program_env(exe), cwd=str(Path(exe).parent),
                           creationflags=plattform.NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return ""
    return r.stdout + r.stderr


@functools.lru_cache(maxsize=8)
def _abilities(exe: str, _changed: float) -> tuple[str, int]:
    version = re.search(r"(?:build |version: )(\d+)\b(?!\.)", _ask(exe, "--version"))
    return _ask(exe, "--help"), int(version.group(1)) if version else 0


def abilities(exe) -> tuple[str, int]:
    """(Text von --help, Build-Nummer) der Engine; („“, 0), wenn sie nicht antwortet."""
    try:
        return _abilities(str(exe), Path(exe).stat().st_mtime)
    except OSError:
        return "", 0


def _knows(text: str, word: str) -> bool:
    return bool(re.search(rf"(?<![\w-]){re.escape(word)}(?![\w-])", text))


def traits(parts: list[Path]) -> tuple[bool, bool]:
    """(Bringt eine Schicht mit, die die nächsten Tokens vorhersagt (MTP); besteht aus vielen Experten (MoE))"""
    ahead = experts = False
    try:
        for part in parts:
            with open(part, "rb") as f:
                head = f.read(TENSOR_NAMES)
            ahead, experts = ahead or b".nextn." in head, experts or bool(_EXPERTS.search(head))
    except OSError:
        pass
    return ahead, experts


def step_size(ctx: int, free: int) -> int:
    """Tokens je Rechenschritt beim Einlesen; 0 = Vorgabe von llama.cpp. Große Schritte lesen schneller, ihr Puffer
    verdrängt bei langem Kontext aber Schichten von der Karte – dann schreibt das Modell langsamer."""
    step = 2048 if ctx <= 32768 else 1024
    return step if ctx * step * STEP_BYTES / 2 ** 20 <= free / 5 else 0


def _free_mib(exe) -> int:
    """Freier Grafikspeicher aller Karten in MiB; 0 ohne Grafikkarte."""
    return sum(map(int, re.findall(r"\(\d+ MiB, (\d+) MiB free\)", _ask(exe, "--list-devices"))))


def _plan(exe, model: Path, ctx: int, *args: str) -> str:
    """Ausgabe von llama-fit-params, das Kontext und Puffer genau mitrechnet; „“, wenn es fehlt."""
    tool = Path(exe).with_name(plattform.exe("llama-fit-params"))
    return _ask(tool, "-m", str(model), "-c", str(ctx), *args) if tool.is_file() else ""


def is_split(exe, model: Path, size: int, ctx: int, free: int, reserve: int) -> bool:
    """Passt das Modell nur zum Teil auf die Grafikkarte? size = Gewichte in Bytes; free, reserve in MiB."""
    if not free:
        return False
    if size / 2 ** 20 > free - reserve:
        return True
    placed = re.search(r"^-c \d+ .*$", _plan(exe, model, ctx, "-fitt", str(reserve)), re.M)
    return bool(placed) and not re.search(r"-ngl (-1|all|auto)\s*$", placed.group())


def demand(exe, model: Path, ctx: int, step: int, layers: int = 999) -> int:
    """Grafikspeicher in MiB, wenn so viele Schichten auf der Karte liegen, ihre Experten aber im Arbeitsspeicher;
    0: unbekannt."""
    out = _plan(exe, model, ctx, *(["-ub", str(step)] if step else []), "-ngl", str(layers), "-cmoe", "-fitp", "on")
    rows = re.findall(r"^(?!Host )\S+ (\d+) (\d+) (\d+)\s*$", out, re.M)
    return sum(int(mib) for row in rows for mib in row)


def relief(exe, model: Path, ctx: int, step: int, free: int, image: int) -> list[str]:
    """Manche Modelle mit Experten legen riesige Puffer an, sobald nicht alle ihre Schichten auf die Karte passen – der
    Speicher läuft über. Davor weicht das Bildverständnis (image) in den Arbeitsspeicher aus, notfalls auch das Rechnen
    mit den Experten. Alles in MiB."""
    need, room = demand(exe, model, ctx, step), free - MARGIN_MIB - SLOTS_MIB
    if not need or need + image * IMAGE_BUFFER <= room or demand(exe, model, ctx, step, 0) <= free:
        return []
    return (["--no-mmproj-offload"] if image else []) + (["--no-op-offload"] if need > room else [])


def _mib(path: Path | None) -> int:
    try:
        return path.stat().st_size // 2 ** 20 if path else 0
    except OSError:
        return 0


def cache_ram(size: int, on_card: int, ram: int) -> int:
    """MiB für den Zwischenspeicher früherer Chats: die Hälfte dessen, was neben Modell und System übrig bleibt."""
    left = ram // 2 ** 20 - max(0, size // 2 ** 20 - on_card) - SYSTEM_MIB
    return max(512, min(CACHE_RAM_MIB, left // 2))


def choose(exe, parts: list[Path], size: int, ctx: int, ngl: str, extra: str,
           mmproj: Path | None = None) -> tuple[list[str], list[str]]:
    """(Optionen zum Speicher, Optionen fürs Tempo). Tempo: größere Schritte beim Einlesen, wenn das Modell nicht ganz auf
    die Karte passt, und Vorhersage von Tokens – aus dem bisherigen Text und durch eine Schicht im Modell (MTP)."""
    text, build = abilities(exe)
    own = {part.split("=", 1)[0] for part in split(extra)}
    free, image, (ahead, experts) = _free_mib(exe), _mib(mmproj), traits(parts)
    reserve = MARGIN_MIB + (image if build < MMPROJ_COUNTED else 0)
    automatic = _knows(text, "-fitt") and ngl.strip().lower() in ("", "auto") and not own & _PLACEMENT
    partly = not plattform.MAC and (is_split(exe, parts[0], size, ctx, free, reserve) if automatic else
                                    size / 2 ** 20 > free)
    step = step_size(ctx, free) if automatic and partly and not own & _BATCH else 0
    basic, steps = [], ["-ub", str(step)] if step else []
    if automatic and partly and experts and not own & _RELIEF:
        basic = [option for option in relief(exe, parts[0], ctx, step, free, image) if _knows(text, option)]
        if "--no-mmproj-offload" in basic:
            reserve, size = MARGIN_MIB, size + image * 2 ** 20
    if _knows(text, "-fitt") and not own & {"-fitt", "--fit-target"}:
        basic += ["-fitt", str(reserve)]
    ram = plattform.memory()[0]
    if ram and _knows(text, "--cache-ram") and not own & {"-cram", "--cache-ram"}:
        limit = cache_ram(size, max(0, free - reserve), ram)
        if limit < CACHE_RAM_MIB:
            basic += ["--cache-ram", str(limit)]
    kinds = []
    if not any(part.startswith(_DRAFT) for part in own):
        # Liegen Experten im Arbeitsspeicher, braucht jedes Token andere: Vorhersagen prüfen dauert dort länger als rechnen
        if ahead and _knows(text, "draft-mtp") and not (experts and not plattform.MAC and (partly or not free)):
            kinds.append(["draft-mtp"])
        if _knows(text, "ngram-mod"):
            kinds = [k + ["ngram-mod"] for k in kinds] + [["ngram-mod"]]
    limit = ["--spec-draft-n-max", str(MTP_TOKENS)] if _knows(text, "--spec-draft-n-max") else []
    tries = [steps + ["--spec-type", ",".join(k)] + (limit if "draft-mtp" in k else []) for k in kinds]
    tries += [[]] if tries else [steps, []]
    return basic, tries[min(_failed.get((str(exe), str(parts[0])), 0), len(tries) - 1)]


def failed(exe, model: Path):
    """Mit den Optionen fürs Tempo startet dieses Modell nicht – choose() gibt bis zum Neustart von Monhip weniger davon."""
    key = str(exe), str(model)
    _failed[key] = _failed.get(key, 0) + 1
