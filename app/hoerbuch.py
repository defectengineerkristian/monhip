"""Hörbücher mit Qwen3-TTS über audio.cpp, MP3 mit ffmpeg; den Text liefert hoerbuchtext.py. Programm nach
server/audiocpp-b<build>-<art>/ (Windows CUDA, Linux Vulkan; fehlende CUDA-Bibliotheken aus llama.cpp oder von NVIDIA),
Stimmen nach modelle/stimmen/Qwen3-TTS/. Fertige Kapitel bleiben – nach einem Abbruch geht es beim nächsten weiter."""

import os
import platform
import re
import shutil
import subprocess
import tempfile
import threading
import wave
import zipfile
from pathlib import Path

import downloads
import engines
import ffmpeg
import llamacpp
import plattform
from i18n import tr
from images import TEMP_DIR

SERVER_DIR = llamacpp.SERVER_DIR
MODEL_DIR = plattform.DATA_DIR / "modelle" / "stimmen" / "Qwen3-TTS"
RELEASES_URL = "https://api.github.com/repos/0xShug0/audio.cpp/releases?per_page=5"
NVIDIA_REDIST = "https://developer.download.nvidia.com/compute/cuda/redist/"
CUDA_REDIST = {13: "redistrib_13.4.3.json", 12: "redistrib_12.9.1.json"}  # cuFFT passend zur CUDA-Hauptversion
CUFFT_DLL = {13: "cufft64_12.dll", 12: "cufft64_11.dll"}
CUDA_DLLS = ("cudart64_{0}.dll", "cublas64_{0}.dll", "cublasLt64_{0}.dll")
HF_URL = "https://huggingface.co/audio-cpp/audio.cpp-gguf/resolve/main/{path}"
CLI_EXE = plattform.exe("audiocpp_cli")
_FOLDER_RE = re.compile(r"audiocpp-b(\d+)-(.+)$")     # server/audiocpp-b905-cuda13.3
NEED_MIB = 4500              # Grafikspeicher fürs Sprachmodell (gemessen gut 3,5 GB) samt Reserve
SEGMENT_CHARS = 1500  # Text je Abschnitt (eine WAV-Datei, Fortschritt in diesen Schritten)
PAUSE_SECONDS = 0.6          # Pause zwischen Abschnitten
SEED = 42  # gleicher Startwert für alle Abschnitte – die Stimme bleibt gleich
LICENSE = tr('Qwen3-TTS und audio.cpp: Apache-2.0 – die Hörbücher dürfen auch kommerziell genutzt werden.')

MODELS = {  # Variante → Datei im Repository audio-cpp/audio.cpp-gguf, Größe, SHA-256
    "voicedesign": ("Qwen3-TTS-12Hz-1.7B-VoiceDesign-GGUF/qwen3-tts-12hz-1.7b-voicedesign-q8_0.gguf", 2817000064,
                    "b86e03d1d2077bbaed157ab7a7fc646c3e309e69afa52c5e1c86b622b4715057"),
    "customvoice": ("Qwen3-TTS-12Hz-1.7B-CustomVoice-GGUF/qwen3-tts-12hz-1.7b-customvoice-q8_0.gguf", 2817055200,
                    "c8ac3f94b6e73f137c0e7ecc9270bc8faec7a476ff799b87e48844d1d0987ac3"),
}
_DESIGN = {
    "de": {"erzaehler": "Eine warme, ruhige männliche Erzählerstimme, mittleres Alter, deutscher Muttersprachler, wie "
                        "in einem professionellen Hörbuch.",
           "erzaehlerin": "Eine klare, freundliche weibliche Erzählerstimme, etwa 35 Jahre, deutsche Muttersprachlerin, "
                          "ruhig und lebendig wie in einem Hörbuch."},
    "en": {"erzaehler": "A warm, calm male narrator voice, middle-aged, native English speaker, like in a professional "
                        "audiobook.",
           "erzaehlerin": "A clear, friendly female narrator voice, about 35 years old, native English speaker, calm "
                          "and lively like in an audiobook."},
}
VOICES = {  # Hörbuch-Stimme → Beschriftung, Variante, Sprecher bzw. Beschreibung (_DESIGN)
    "erzaehler": {"label": tr('Erzähler – warm und ruhig (Stimme nach Beschreibung)'), "variant": "voicedesign"},
    "erzaehlerin": {"label": tr('Erzählerin – klar und freundlich (Stimme nach Beschreibung)'),
                    "variant": "voicedesign"},
    "aiden": {"label": tr('Aiden – fester Sprecher, männlich'), "variant": "customvoice", "speaker": "aiden"},
    "ryan": {"label": tr('Ryan – fester Sprecher, männlich'), "variant": "customvoice", "speaker": "ryan"},
    "eric": {"label": tr('Eric – fester Sprecher, männlich'), "variant": "customvoice", "speaker": "eric"},
    "dylan": {"label": tr('Dylan – fester Sprecher, männlich'), "variant": "customvoice", "speaker": "dylan"},
    "serena": {"label": tr('Serena – feste Sprecherin, weiblich'), "variant": "customvoice", "speaker": "serena"},
    "vivian": {"label": tr('Vivian – feste Sprecherin, weiblich'), "variant": "customvoice", "speaker": "vivian"},
}
DEFAULT_VOICE = "erzaehler"
LANGUAGES = {"de": "German", "en": "English"}


Cancelled = engines.Cancelled


def voice_key(name: str | None) -> str:
    return name if name in VOICES else DEFAULT_VOICE


# ---------------------------------------------------------------- Installiert?

def find_cli() -> Path | None:
    """audiocpp_cli – CUDA vor Vulkan vor Prozessor, neueste zuerst."""
    return engines.find_program(SERVER_DIR, _FOLDER_RE, CLI_EXE, usable=_complete)


def _complete(exe: Path, kind: str) -> bool:
    """Eine CUDA-Fassung taugt nur mit ihren Laufzeit-Bibliotheken daneben."""
    major = cuda_major(kind)
    return not major or all((exe.parent / name).is_file() for name in _cuda_names(major))


def cuda_major(kind: str) -> int | None:
    m = re.match(r"cuda(\d+)", kind or "")
    return int(m.group(1)) if m else None


def _cuda_names(major: int) -> list[str]:
    return [n.format(major) for n in CUDA_DLLS] + [CUFFT_DLL.get(major, "")] if plattform.WINDOWS else []


def backend_of(exe: Path) -> str:
    kind = engines.kind_of(exe, _FOLDER_RE)
    return next((name for name in ("cuda", "vulkan", "metal") if kind.startswith(name)), "cpu")


def model_path(voice: str) -> Path:
    return MODEL_DIR / Path(MODELS[VOICES[voice_key(voice)]["variant"]][0]).name


def ready(voice: str) -> bool:
    return bool(find_cli() and model_path(voice).is_file() and ffmpeg.find())


def describe(voice: str) -> str:
    """Stand für die Einstellungen."""
    exe = find_cli()
    text = engines.describe(exe, _FOLDER_RE, "audio.cpp", tr('Noch nicht eingerichtet.'),
                            lambda b: f"{int(b) // 10000}.{int(b) // 100 % 100}.{int(b) % 100}")
    if not exe:
        return text
    return (text + (tr(' · Modell vorhanden') if model_path(voice).is_file() else tr(' · Modell fehlt noch'))
            + ("" if ffmpeg.find() else tr(' · ffmpeg fehlt noch')))


# ---------------------------------------------------------------- Herunterladen

def _version(tag: str) -> int:
    nums = [int(x) for x in re.findall(r"\d+", tag)[:3]] + [0, 0, 0]
    return nums[0] * 10000 + nums[1] * 100 + nums[2]


def _pick(assets: dict, vendor: str, cuda) -> tuple[str, dict | None]:
    """Passende Fassung von audio.cpp: Windows CUDA, Linux Vulkan, macOS Metal (Intel: Prozessor); sonst Prozessor."""
    assets = {n: a for n, a in assets.items() if "-bin-" in n}  # „-lib-“ enthält nur die Bibliothek

    def first(ending):  # am liebsten „portable“: die andere Fassung stürzt auf Prozessoren ohne AVX-512 ab
        name, suffix = ending.split(".", 1)
        endings = (f"{name}-portable.{suffix}", ending)
        return next((assets[n] for end in endings for n in assets if n.endswith(end)), None)

    if plattform.MAC:
        apple = platform.machine().lower() == "arm64"
        kind, asset = ("metal", first("macos-arm64-metal.tar.gz")) if apple else ("cpu", first("macos-x64-cpu.tar.gz"))
    elif plattform.WINDOWS:
        versions = sorted(((int(m.group(1)), int(m.group(2))), n) for n in assets
                          if (m := re.search(r"windows-x64-cuda(\d+)\.(\d+)\.zip$", n)))
        usable = [v for v in versions if not cuda or v[0] <= tuple(cuda)[:2]] if vendor == "nvidia" else []
        if usable:
            (major, minor), name = usable[-1]
            return f"cuda{major}.{minor}", assets[name]
        kind, asset = "cpu", first("windows-x64-cpu.zip")
    elif platform.machine().lower() not in ("x86_64", "amd64"):
        return "", None
    else:
        kind, asset = "vulkan", first("ubuntu-x64-vulkan.tar.gz") if vendor in ("nvidia", "amd", "intel") else None
        if not asset:
            kind, asset = "cpu", first("ubuntu-x64-cpu.tar.gz")
    return (kind, asset) if asset else ("", None)


def _cuda_sources(major: int) -> tuple[list[Path], list[str]]:
    """cudart/cuBLAS derselben CUDA-Hauptversion aus llama.cpp → (gefundene, fehlende)."""
    found, missing = [], []
    for name in (pattern.format(major) for pattern in CUDA_DLLS):
        hits = sorted(SERVER_DIR.glob(f"llama-*/{name}"), reverse=True)
        found.append(hits[0]) if hits else missing.append(name)
    return found, missing


def _nvidia_archive(major: int, component: str) -> tuple[str, str, int, str]:
    """(Name, URL, Größe, SHA-256) eines NVIDIA-Archivs (Windows) aus dem redistrib-JSON."""
    info = downloads.get_json(NVIDIA_REDIST + CUDA_REDIST[major])[component]["windows-x86_64"]
    rel = info["relative_path"]
    return Path(rel).name, NVIDIA_REDIST + rel, int(info["size"]), info["sha256"]


def plan(voice: str) -> dict:
    """Was fürs Hörbuch fehlt (Netzwerk, im Thread)."""
    p = {"program": [], "nvidia": [], "copy": [], "ffmpeg": None, "ffmpeg_target": None, "target": None, "tag": "",
         "kind": "", "gpu": ""}
    if not find_cli():
        vendor, p["gpu"], cuda = llamacpp.detect_gpu()

        def pick(rel):
            kind, asset = _pick({a["name"]: a for a in rel.get("assets", [])}, vendor, cuda)
            return (rel["tag_name"], kind, asset) if asset and not rel.get("prerelease") else None

        p["tag"], kind, asset = engines.find_release(RELEASES_URL, "audio.cpp", pick)
        p.update(kind=kind, target=SERVER_DIR / f"audiocpp-b{_version(p['tag'])}-{kind}",
                 program=[downloads.asset_file(asset)])
        major = cuda_major(kind)
        if major and plattform.WINDOWS:
            p["copy"], missing = _cuda_sources(major)
            p["nvidia"].append(_nvidia_archive(major, "libcufft"))
            if missing:  # kein llama.cpp mit dieser CUDA-Version: Laufzeit von NVIDIA
                p["nvidia"] += [_nvidia_archive(major, "cuda_cudart"), _nvidia_archive(major, "libcublas")]
    if not ffmpeg.find():
        p["ffmpeg"], p["ffmpeg_target"] = ffmpeg.offer()
    path, size, sha = MODELS[VOICES[voice_key(voice)]["variant"]]
    dest = model_path(voice)
    p["weights"] = [] if dest.is_file() else [(dest.name, HF_URL.format(path=path), size, dest, sha)]
    p["size"] = engines.total_size(p) + sum(x[2] for x in p["nvidia"]) + (p["ffmpeg"][2] if p["ffmpeg"] else 0)
    return p


def install(p: dict, progress, cancel):
    total, done = p["size"], 0
    if p["program"]:
        SERVER_DIR.mkdir(parents=True, exist_ok=True)
        downloads.clean_leftovers(SERVER_DIR)
        done = downloads.install_zips(p["program"], p["target"], CLI_EXE, progress, cancel, done=done, total=total)
        try:
            for src in p["copy"]:
                shutil.copy2(src, p["target"] / src.name)
            for _name, url, _size, sha in p["nvidia"]:
                done = _install_nvidia(url, sha, p["target"], progress, cancel, done, total)
        except BaseException:
            shutil.rmtree(p["target"], ignore_errors=True)  # ohne Bibliotheken taugt diese Fassung nicht
            raise
        downloads.remove_older(p["target"], _FOLDER_RE)
    if p["ffmpeg"]:
        done = ffmpeg.install(p["ffmpeg"], p["ffmpeg_target"], progress, cancel, done, total)
    engines.install({**p, "program": []}, SERVER_DIR, CLI_EXE, _FOLDER_RE, progress, cancel, done)


def _install_nvidia(url: str, sha: str, target: Path, progress, cancel, done: int, total: int) -> int:
    """NVIDIA-Archiv laden (Prüfsumme) und nur seine DLLs (bin/…) neben audiocpp_cli legen."""
    TEMP_DIR.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix="nvidia-", suffix=".zip", dir=TEMP_DIR)
    os.close(fd)
    archive = Path(name)
    try:
        done = downloads.download(url, archive, progress, cancel, done, total, sha256=sha)
        with zipfile.ZipFile(archive) as z:
            for info in z.infolist():
                base = info.filename.rsplit("/", 1)[-1]
                if "/bin/" in info.filename and base.lower().endswith(".dll"):
                    with z.open(info) as src, open(target / base, "wb") as dst:
                        shutil.copyfileobj(src, dst)
    finally:
        archive.unlink(missing_ok=True)
    return done


# ---------------------------------------------------------------- Erzeugen

def segments(chapter: dict, max_chars: int = SEGMENT_CHARS) -> list[str]:
    """Kapitel → Abschnitte: Titel für sich, dann Absätze bis max_chars gebündelt (überlange an Satzenden geteilt)."""
    out = [chapter["title"].rstrip(".") + "."] if chapter.get("title") else []
    current = ""
    for p in chapter["paragraphs"]:
        pieces = [p] if len(p) <= max_chars else _split_sentences(p, max_chars)
        for piece in pieces:
            if current and len(current) + 1 + len(piece) > max_chars:
                out.append(current)
                current = ""
            current = f"{current}\n{piece}" if current else piece
    if current:
        out.append(current)
    return out


def _split_sentences(text: str, max_chars: int) -> list[str]:
    parts, current = [], ""
    for sentence in re.split(r"(?<=[.!?…])\s+", text):
        while len(sentence) > max_chars:  # ein Satz ohne Ende: an einem Leerzeichen kürzen
            cut = sentence.rfind(" ", 0, max_chars)
            cut = cut if cut > 0 else max_chars
            parts.append((current + " " + sentence[:cut]).strip())
            current, sentence = "", sentence[cut:].strip()
        if current and len(current) + 1 + len(sentence) > max_chars:
            parts.append(current)
            current = ""
        current = f"{current} {sentence}".strip()
    if current:
        parts.append(current)
    return parts


def file_name(number: int, title: str) -> str:
    """„03 – Die Reise.mp3“ – ohne Zeichen, die Windows in Dateinamen nicht erlaubt."""
    clean = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', " ", title or "").strip(" .")
    clean = re.sub(r"\s+", " ", clean)[:80].rstrip(" .")
    return f"{number:02d} – {clean}.mp3" if clean else f"{number:02d}.mp3"


def _write_silence(path: Path, seconds: float, rate: int = 24000):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x00" * int(rate * seconds))


def _wav_seconds(path: Path) -> float:
    try:
        with wave.open(str(path), "rb") as w:
            return w.getnframes() / float(w.getframerate() or 24000)
    except (OSError, wave.Error, EOFError):
        return 0.0


def voice_args(voice: str, language: str) -> list[str]:
    """Aufruf-Teil: feste Sprecher (CustomVoice) bzw. Stimme nach Beschreibung (VoiceDesign)."""
    v = VOICES[voice_key(voice)]
    if v["variant"] == "customvoice":
        return ["--task", "tts", "--speaker", v["speaker"], "--instruct",
                "Ruhig und erzählend, wie in einem Hörbuch." if language == "de" else "Calm narration, like an "
                                                                                     "audiobook."]
    design = _DESIGN.get(language, _DESIGN["en"])
    return ["--task", "vdes", "--instruct", design.get(voice_key(voice), design["erzaehler"])]


def render(book: dict, chosen: list[int], folder: Path, voice: str, language: str, stop: threading.Event,
           progress=None, log=None) -> dict:
    """Gewählte Kapitel als MP3 nach folder (blockiert). progress(erledigt, alle, Kapitel, Titel); vorhandene MP3s
    werden übersprungen. → {"files", "seconds", "skipped"}; Abbruch: Cancelled."""
    exe, model = find_cli(), model_path(voice)
    if not exe or not model.is_file() or not ffmpeg.find():
        raise RuntimeError(tr('Die Hörbuch-Stimme ist noch nicht eingerichtet (Einstellungen → Sprache).'))
    chapters = book["chapters"]
    folder.mkdir(parents=True, exist_ok=True)
    jobs = []
    for i in chosen:
        target = folder / file_name(i + 1, chapters[i]["title"])
        jobs.append((i, target, segments(chapters[i])))
    total = sum(len(s) for _, target, segs in jobs if not target.is_file() for s in segs) or 1
    done, files, skipped, seconds = 0, [], 0, 0.0
    TEMP_DIR.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="hoerbuch-", dir=TEMP_DIR))
    try:
        silence = work / "pause.wav"
        _write_silence(silence, PAUSE_SECONDS)
        for i, target, segs in jobs:
            if target.is_file():
                files.append(target)
                skipped += 1
                continue
            if stop.is_set():
                raise Cancelled(tr('Abgebrochen.'))
            title = chapters[i]["title"] or tr('Teil {0}', i + 1)
            src, out = work / f"k{i}", work / f"k{i}-wav"
            src.mkdir()
            out.mkdir()
            sizes = {}
            for n, text in enumerate(segs):
                (src / f"{n:04d}.txt").write_text(text, encoding="utf-8")
                sizes[f"{n:04d}"] = len(text)
            if progress:
                progress(done, total, i + 1, title)
            done = _speak(exe, model, voice, language, src, out, sizes, stop, done,
                          lambda d, t=title, nr=i + 1: progress(d, total, nr, t) if progress else None, log)
            wavs = [out / f"{n:04d}.wav" for n in range(len(segs))]
            seconds += sum(_wav_seconds(w) for w in wavs) + PAUSE_SECONDS * (len(wavs) - 1)
            _encode(wavs, silence, target, title, book.get("title") or "", i + 1, len(chapters), stop)
            shutil.rmtree(out, ignore_errors=True)  # je Stunde Hördauer etwa 170 MB
            files.append(target)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return {"files": files, "seconds": seconds, "skipped": skipped}


def _speak(exe: Path, model: Path, voice: str, language: str, src: Path, out: Path, sizes: dict, stop, done: int,
           on_progress, log) -> int:
    """Ein Kapitel: je Abschnitt aus src eine WAV nach out. → neuer Stand von done"""
    args = [str(exe), "--family", "qwen3_tts", "--model", str(model), "--backend", backend_of(exe),
            "--language", LANGUAGES.get(language, "auto"), "--seed", str(SEED), *voice_args(voice, language),
            "--batch-text-dir", str(src), "--out-dir", str(out)]
    tail: list[str] = []

    def errors(proc):
        for raw in proc.stderr:
            line = raw.decode("utf-8", "replace").strip()
            if line and "warmup complete" not in line:
                tail.append(line)
                del tail[:-8]

    def pump(proc):
        nonlocal done
        watcher = threading.Thread(target=errors, args=(proc,), daemon=True)
        watcher.start()
        for raw in proc.stdout:
            m = re.match(r"request_id=(\S+)", raw.decode("utf-8", "replace").strip())
            if m:
                done += sizes.get(m.group(1), 0)
                on_progress(done)
        watcher.join(5)

    code = engines.run(args, exe, stop, pump, log, stderr=subprocess.PIPE)
    if code != 0 or any(not (out / f"{k}.wav").is_file() for k in sizes):
        raise RuntimeError(tr('Die Stimme ist abgebrochen (Code {0}): {1}', code, engines.reason(tail)))
    return done


def _encode(wavs: list[Path], silence: Path, target: Path, title: str, album: str, track: int, tracks: int, stop):
    """WAVs mit Pausen → MP3 (mono, 96 kbit/s) mit Titel, Album, Tracknummer – über .part (keine halben Dateien)."""
    files = [f for wav in wavs for f in (silence, wav)][1:]
    part = target.with_name(target.name + ".part")
    tags = {"title": title, "album": album or title, "artist": "Monhip", "genre": "Hörbuch", "track": f"{track}/{tracks}"}
    try:
        ffmpeg.run([*ffmpeg.concat(files, wavs[0].parent / "liste.txt"), "-c:a", "libmp3lame", "-b:a", "96k", "-ac", "1",
                    *(arg for key, value in tags.items() for arg in ("-metadata", f"{key}={value}")),
                    "-f", "mp3", str(part)], timeout=3600, stop=stop)
        part.replace(target)
    except Cancelled:
        raise
    except (RuntimeError, OSError) as e:
        raise RuntimeError(tr('MP3 ließ sich nicht schreiben: {0}', e)) from None
    finally:
        part.unlink(missing_ok=True)
