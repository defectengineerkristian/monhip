"""Gene für den Experimentellen Modus (wachstum.py): liest GGUF-Dateien so weit wie nötig und schreibt Änderungen am
Modell als LoRA-Adapter für llama-server. Ein Gen verbindet in mehreren Schichten eine zufällige Wahrnehmung mit einer
Reaktion: „gezielt“ mit Wörtern, die als Antwort vorkommen (nur solche Gene wirken zusammen so, wie sie es einzeln tun),
oder „wild“ mit irgendetwas. Es steckt ganz in seiner Startzahl; dieselbe Zahl ergibt immer dasselbe Gen."""

import array
import functools
import math
import random
import re
import struct
from pathlib import Path

import backend
from i18n import tr

_PLACE = re.compile(r"^blk\.(\d+)\.([a-z_]+)\.weight$")
# Gewichte, die in den Datenstrom des Modells zurückschreiben – die erste Art, die es in genug Schichten gibt
_KINDS = (("ffn_down",), ("ffn_down_shexp",), ("attn_output", "ssm_out"))
# So tief im Modell (Anteil der Schichten) setzen Gene an. Gezielte wirken bei etwa zwei Dritteln am besten: Davor
# stören sie sich gegenseitig, dahinter steht die Antwort schon fest (gemessen mit Qwen3 8B). In Modellen aus vielen
# Experten liegt die beste Stelle weiter vorn (gemessen mit Qwen4 35B A3B)
_DEPTH = {"targeted": (0.66, 0.84), "experts": (0.45, 0.66), "wild": (0.1, 0.94)}
_NOISE = 1 << 20
_FIXED = {0: "B", 1: "b", 2: "H", 3: "h", 4: "I", 5: "i", 6: "f", 7: "?", 10: "Q", 11: "q", 12: "d"}
# Zahlenformate einer GGUF-Datei: Art → (Werte je Block, Bytes je Block): F32, F16, Q4_0, Q8_0, Q4_K, Q5_K, Q6_K, BF16
_BLOCKS = {0: (1, 4), 1: (1, 2), 2: (32, 18), 8: (32, 34), 12: (256, 144), 13: (256, 176), 14: (256, 210), 30: (1, 2)}


# ---------------------------------------------------------------- GGUF lesen

def read_head(path: Path) -> tuple[dict, dict[str, tuple]]:
    """(Angaben ohne lange Listen, {Tensor: (Form, Zahlenformat, Stelle in der Datei)})."""
    if not Path(path).is_file():
        raise ValueError(tr('Die Modelldatei gibt es nicht mehr: {0}', path))
    with open(path, "rb") as f:
        try:
            if f.read(4) == b"GGUF":
                return _parse(f)
        except (struct.error, KeyError, MemoryError, OverflowError):  # abgeschnitten oder beschädigt
            pass
    raise ValueError(tr('{0} ist keine lesbare GGUF-Datei.', Path(path).name))


def _parse(f) -> tuple[dict, dict[str, tuple]]:
    def read(kind: str):
        return struct.unpack("<" + kind, f.read(struct.calcsize("<" + kind)))[0]

    def text() -> str:
        return f.read(read("Q")).decode("utf-8", "replace")

    def value(kind: int):
        if kind == 8:
            return text()
        if kind != 9:
            return read(_FIXED[kind])
        item, count = read("I"), read("Q")
        if item in _FIXED:
            f.seek(count * struct.calcsize("<" + _FIXED[item]), 1)
        else:
            for _ in range(count):
                f.seek(read("Q"), 1)
        return None

    _version, count, entries, meta, tensors = read("I"), read("Q"), read("Q"), {}, {}
    for _ in range(entries):
        key = text()
        meta[key] = value(read("I"))
    for _ in range(count):
        name = text()
        shape = [read("Q") for _ in range(read("I"))]
        while len(shape) > 1 and shape[-1] == 1:
            shape.pop()
        tensors[name] = tuple(shape), read("I"), read("Q")
    start = f.tell()
    start += -start % int(meta.get("general.alignment") or 32)
    return meta, {name: (shape, kind, start + offset) for name, (shape, kind, offset) in tensors.items()}


def _halves(raw: bytes) -> tuple[float, ...]:
    return struct.unpack(f"<{len(raw) // 2}e", raw)


def unpack(kind: int, raw: bytes) -> list[float]:
    """Werte aus einem Zahlenformat der GGUF-Dateien (Aufbau wie in ggml-quants.c)."""
    if kind == 0:
        return list(struct.unpack(f"<{len(raw) // 4}f", raw))
    if kind == 1:
        return list(_halves(raw))
    if kind == 30:
        wide = b"".join(b"\0\0" + raw[i:i + 2] for i in range(0, len(raw), 2))
        return list(struct.unpack(f"<{len(raw) // 2}f", wide))
    out, size = [], _BLOCKS[kind][1]
    for pos in range(0, len(raw), size):
        block = raw[pos:pos + size]
        if kind == 8:
            scale, = _halves(block[:2])
            out += [scale * q for q in struct.unpack("<32b", block[2:])]
        elif kind == 2:
            scale, = _halves(block[:2])
            out += [scale * ((q & 15) - 8) for q in block[2:]] + [scale * ((q >> 4) - 8) for q in block[2:]]
        elif kind == 14:
            scale, = _halves(block[208:])
            scales = struct.unpack("<16b", block[192:208])
            for part in range(8):
                low = block[64 * (part // 4) + 32 * (part & 1):][:32]
                high = block[128 + 32 * (part // 4):][:32]
                by = [scale * s for s in scales[2 * part:2 * part + 2]]
                nibble, two = 4 * (part % 4 > 1), 2 * (part % 4)
                out += [by[i >> 4] * ((q >> nibble & 15 | (h >> two & 3) << 4) - 32)
                        for i, (q, h) in enumerate(zip(low, high))]
        else:
            scale, least = _halves(block[:4])
            a, b, c = block[4:8], block[8:12], block[12:16]
            scales = [x & 63 for x in a] + [x & 15 | y >> 2 & 48 for x, y in zip(c, a)]
            lows = [x & 63 for x in b] + [x >> 4 | y >> 2 & 48 for x, y in zip(c, b)]
            high = block[16:48] if kind == 13 else bytes(32)
            for part in range(8):
                by, low, nibble = scale * scales[part], least * lows[part], 4 * (part & 1)
                out += [by * ((q >> nibble & 15) + 16 * (h >> part & 1)) - low
                        for q, h in zip(block[-128 + 32 * (part // 2):][:32], high)]
    return out


# ---------------------------------------------------------------- Gene

@functools.lru_cache(maxsize=1)
def _noise() -> array.array:
    """Vorrat normalverteilter Zufallszahlen. Nur random() ergibt in jeder Python-Fassung dieselbe Folge."""
    draw, out = random.Random(20261228).random, array.array("f")
    for _ in range(_NOISE // 2):
        size, angle = math.sqrt(-2 * math.log(1 - draw())), math.tau * draw()
        out.append(size * math.cos(angle))
        out.append(size * math.sin(angle))
    return out


class Blueprint:
    """Bauplan: wo im Modell Gene ansetzen und wie aus einer Startzahl eines wird."""

    def __init__(self, model: Path, answers: list[int] | None = None, centred: bool = False):
        """answers: Token der möglichen Antworten für gezielte Gene, ohne sie wilde. centred: nur unter den Antworten
        verschieben, wenn das Modell ohnehin eine davon gibt."""
        self.meta, self.tensors = {}, {}
        for part in backend.shard_parts(Path(model)):
            meta, tensors = read_head(part)
            self.meta = {**meta, **self.meta}
            self.tensors.update({name: (part, *entry) for name, entry in tensors.items()})
        self.arch = str(self.meta.get("general.architecture") or "")
        # Arbeitsgedächtnis je Aufgabe in Bytes, wenn das Modell rekurrente Schichten hat (Mamba), sonst 0
        layers = sum(".ssm_conv1d." in name for name in self.tensors)
        cells, inner = (int(self.meta.get(f"{self.arch}.ssm.{key}") or 0) for key in ("state_size", "inner_size"))
        self.memory = 4 * layers * cells * inner
        self.spots = self._places("wild" if answers is None else
                                  "experts" if self.meta.get(f"{self.arch}.expert_count") else "targeted")
        self.centred = centred and len(answers or ()) > 1
        self.columns = self._directions(answers) if answers is not None else None

    def _places(self, kind: str) -> list[tuple[str, int, int]]:
        """[(Gewicht, Eingänge, Ausgänge)]"""
        width = self.meta.get(f"{self.arch}.embedding_length")
        layers, guessing = (int(self.meta.get(f"{self.arch}.{key}") or 0)
                            for key in ("block_count", "nextn_predict_layers"))
        layers -= guessing  # die letzten dienen manchmal nur zum Vorausraten, llama.cpp lädt sie gar nicht
        first, last = (min(layers - 1, round(share * layers)) for share in _DEPTH[kind])
        best = []
        for kinds in _KINDS:
            spots = []
            for name, (_part, shape, _kind, _offset) in self.tensors.items():
                m = _PLACE.match(name)
                if not m or m.group(2) not in kinds or len(shape) != 2 or shape[1] != width:
                    continue
                if first <= int(m.group(1)) <= last:
                    spots.append((int(m.group(1)), name, *shape))
            if len(spots) > max(2, (last - first) / 2):
                return [spot[1:] for spot in sorted(spots)]
            best = max(best, spots, key=len)
        if not best:
            raise ValueError(tr('Der Aufbau dieses Modells („{0}“) passt noch nicht zum Experimentellen Modus.',
                                self.arch or "?"))
        return [spot[1:] for spot in sorted(best)]

    def _row(self, name: str, index: int = 0) -> list[float]:
        part, shape, kind, offset = self.tensors[name]
        if kind not in _BLOCKS:
            raise ValueError(tr('Das Zahlenformat dieses Modells passt noch nicht zum Experimentellen Modus.'))
        values, size = _BLOCKS[kind]
        length = shape[0] // values * size
        with open(part, "rb") as f:
            f.seek(offset + index * length)
            return unpack(kind, f.read(length))

    def _directions(self, answers: list[int]) -> list[tuple[float, ...]]:
        """In welche Richtung der Datenstrom zeigen muss, damit eine Antwort wahrscheinlicher wird – je Stelle des
        Datenstroms ein Wert für jede Antwort."""
        head = "output.weight" if "output.weight" in self.tensors else "token_embd.weight"
        rows = [self._row(head, token) for token in answers]
        if "output_norm.weight" in self.tensors:
            norm = self._row("output_norm.weight")
            rows = [[x * n for x, n in zip(row, norm)] for row in rows]
        return list(zip(*rows))

    def gene(self, seed: int) -> list[tuple[array.array, array.array]]:
        """Je Stelle (Wahrnehmung, Reaktion)."""
        draw, noise, reaction, parts = random.Random(seed).random, _noise(), None, []
        if self.columns:
            shares = [draw() - 0.5 for _ in self.columns[0]]
            if self.centred:
                middle = sum(shares) / len(shares)
                shares = [s - middle for s in shares]
            reaction = [math.sumprod(shares, column) for column in self.columns]
            size = math.sqrt(math.sumprod(reaction, reaction) / len(reaction)) or 1.0
            reaction = [x / size for x in reaction]
        for _name, n_in, n_out in self.spots:
            at = int(draw() * (_NOISE - n_in))
            to = int(draw() * (_NOISE - n_out))
            back = reaction or noise[to:to + n_out]
            parts.append((noise[at:at + n_in], array.array("f", [x * n_in ** -0.5 for x in back])))
        return parts

    def adapter(self, genes: list[tuple[int, float]]) -> bytes:
        """LoRA-Adapter aus Genen [(Startzahl, Gewicht)]."""
        rank, parts = len(genes), [self.gene(seed) for seed, _ in genes]

        def text(s: str) -> bytes:
            raw = s.encode("utf-8")
            return struct.pack("<Q", len(raw)) + raw

        meta = [("general.architecture", 8, text(self.arch)), ("general.type", 8, text("adapter")),
                ("adapter.type", 8, text("lora")), ("adapter.lora.alpha", 6, struct.pack("<f", float(rank)))]
        info, data, offset = [], [], 0
        for i, (name, n_in, n_out) in enumerate(self.spots):
            a, b = array.array("f"), array.array("f", bytes(4 * n_out * rank))
            for k, (_seed, weight) in enumerate(genes):
                a.extend(parts[k][i][0])
                b[k::rank] = array.array("f", [weight * x for x in parts[k][i][1]])
            for suffix, shape, values in ((".lora_a", (n_in, rank), a), (".lora_b", (rank, n_out), b)):
                raw = values.tobytes()
                info.append(text(name + suffix) + struct.pack("<IQQIQ", 2, *shape, 0, offset))
                data.append(raw + b"\0" * (-len(raw) % 32))
                offset += len(data[-1])
        head = b"".join([b"GGUF", struct.pack("<IQQ", 3, len(info), len(meta)),
                         *(text(key) + struct.pack("<I", kind) + value for key, kind, value in meta), *info])
        return b"".join([head, b"\0" * (-len(head) % 32), *data])
