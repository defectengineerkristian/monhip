"""Tests für den Experimentellen Modus: Gene und GGUF-Dateien (app/erbgut.py), Mischen, Auslese und Server
(app/wachstum.py) sowie das Laden gewachsener Modelle – ohne Modell und ohne Grafikkarte:
python -m unittest discover -s progress/tests -p test_wachstum.py"""

import json
import math
import random
import struct
import sys
import tempfile
import threading
import unittest
import zlib
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "app"))

import backend
import erbgut
import rechenstand
import startoptionen
import wachstum

WIDTH, WORDS, LAYERS = 32, 20, 10


def text(value: str) -> bytes:
    raw = value.encode()
    return struct.pack("<Q", len(raw)) + raw


def tiny_model(path: Path, arch: str = "mini", place: str = "ffn_down.weight", cells: int = 0, **more) -> Path:
    """Kleine GGUF-Datei mit allem, was Gene brauchen; cells: Größe des Arbeitsgedächtnisses rekurrenter Schichten,
    more: weitere Angaben zum Aufbau."""
    rng, meta = random.Random(3), b""
    entries = [("general.architecture", arch), (f"{arch}.embedding_length", WIDTH), (f"{arch}.block_count", LAYERS),
               ("tokenizer.ggml.tokens", ["a", "bc"])]
    entries += [(f"{arch}.ssm.state_size", cells), (f"{arch}.ssm.inner_size", 1024)] if cells else []
    entries += [(f"{arch}.{key}", value) for key, value in more.items()]
    for key, value in entries:
        meta += text(key)
        if isinstance(value, str):
            meta += struct.pack("<I", 8) + text(value)
        elif isinstance(value, int):
            meta += struct.pack("<II", 4, value)
        else:
            meta += struct.pack("<IIQ", 9, 8, len(value)) + b"".join(map(text, value))
    shapes = {f"blk.{i}.{place}": (WIDTH * 2, WIDTH) for i in range(LAYERS)}
    shapes |= {"output_norm.weight": (WIDTH,), "output.weight": (WIDTH, WORDS)}
    shapes |= {f"blk.{i}.ssm_conv1d.weight": (4, 8) for i in range(LAYERS)} if cells else {}
    head, data = b"", b""
    for name, shape in shapes.items():
        head += text(name) + struct.pack(f"<I{len(shape)}QIQ", len(shape), *shape, 0, len(data))
        data += struct.pack(f"<{math.prod(shape)}f", *(rng.gauss(0, 1) for _ in range(math.prod(shape))))
    head = b"GGUF" + struct.pack("<IQQ", 3, len(shapes), len(entries)) + meta + head
    path.write_bytes(head + b"\0" * (-len(head) % 32) + data)
    return path


def values(path: Path) -> dict[str, tuple[tuple, list[float]]]:
    """Alle Tensoren einer GGUF-Datei aus Kommazahlen."""
    raw, out = path.read_bytes(), {}
    for name, (shape, kind, offset) in erbgut.read_head(path)[1].items():
        out[name] = shape, erbgut.unpack(kind, raw[offset:offset + math.prod(shape) * 4])
    return out


class TempFolder(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.model = tiny_model(self.dir / "mini.gguf")
        patch = mock.patch.object(wachstum, "DIR", self.dir / "kulturen")
        patch.start()
        self.addCleanup(patch.stop)


class NumberFormats(unittest.TestCase):
    """Zahlenformate der Modelle: von Hand gepackte Blöcke ergeben die erwarteten Werte."""

    def setUp(self):
        self.rng = random.Random(5)

    def check(self, kind, raw, expected):
        found = erbgut.unpack(kind, raw * 2)  # zwei Blöcke hintereinander
        self.assertEqual(len(found), 2 * len(expected))
        for a, b in zip(found, expected * 2):
            self.assertAlmostEqual(a, b, places=5)

    def test_plain_numbers(self):
        numbers = [0.5, -2.0, 1.25, 0.0]
        self.check(0, struct.pack("<4f", *numbers), numbers)
        self.check(1, struct.pack("<4e", *numbers), numbers)
        self.check(30, b"".join(struct.pack("<f", x)[2:] for x in numbers), numbers)

    def test_blocks_with_one_scale(self):
        q = [self.rng.randrange(-128, 128) for _ in range(32)]
        self.check(8, struct.pack("<e32b", 0.25, *q), [0.25 * x for x in q])
        q = [self.rng.randrange(16) for _ in range(32)]
        self.check(2, struct.pack("<e", 0.5) + bytes(q[i] | q[i + 16] << 4 for i in range(16)),
                   [0.5 * (x - 8) for x in q])

    def test_four_and_five_bits(self):
        for kind, bits in ((12, 4), (13, 5)):
            scales, lows = ([self.rng.randrange(64) for _ in range(8)] for _ in range(2))
            q = [self.rng.randrange(1 << bits) for _ in range(256)]
            packed = bytes(scales[i] | scales[i + 4] >> 4 << 6 for i in range(4)) \
                + bytes(lows[i] | lows[i + 4] >> 4 << 6 for i in range(4)) \
                + bytes(scales[i + 4] & 15 | (lows[i + 4] & 15) << 4 for i in range(4))
            high = bytes(sum((q[32 * part + i] >> 4) << part for part in range(8)) for i in range(32))
            low = b"".join(bytes(q[64 * pair + i] & 15 | (q[64 * pair + 32 + i] & 15) << 4 for i in range(32))
                           for pair in range(4))
            self.check(kind, struct.pack("<2e", 0.5, 0.25) + packed + (high if bits == 5 else b"") + low,
                       [0.5 * scales[i // 32] * x - 0.25 * lows[i // 32] for i, x in enumerate(q)])

    def test_six_bits(self):
        scales = [self.rng.randrange(-128, 128) for _ in range(16)]
        q = [self.rng.randrange(64) for _ in range(256)]
        low = high = b""
        for half in (q[:128], q[128:]):
            low += bytes(half[i] & 15 | (half[i + 64] & 15) << 4 for i in range(64))
            high += bytes(sum((half[32 * part + i] >> 4) << 2 * part for part in range(4)) for i in range(32))
        self.check(14, low + high + struct.pack("<16be", *scales, 0.125),
                   [0.125 * scales[i // 16] * (x - 32) for i, x in enumerate(q)])


class Genes(TempFolder):
    def test_reads_the_file_head(self):
        meta, tensors = erbgut.read_head(self.model)
        self.assertEqual((meta["general.architecture"], meta["mini.block_count"]), ("mini", LAYERS))
        self.assertEqual(tensors["output.weight"][:2], ((WIDTH, WORDS), 0))
        (self.dir / "kaputt.gguf").write_bytes(b"GGUF\x03")
        with self.assertRaisesRegex(ValueError, "kaputt.gguf ist keine lesbare GGUF-Datei"):
            erbgut.read_head(self.dir / "kaputt.gguf")

    def test_other_architectures_are_named(self):
        with self.assertRaisesRegex(ValueError, "„seltsam“"):
            erbgut.Blueprint(tiny_model(self.dir / "s.gguf", "seltsam", "irgendwas.weight"))

    def test_same_seed_gives_the_same_gene(self):
        plan = erbgut.Blueprint(self.model, [1, 2, 3])
        self.assertEqual(plan.adapter([(42, 0.5)]), erbgut.Blueprint(self.model, [1, 2, 3]).adapter([(42, 0.5)]))
        self.assertNotEqual(plan.adapter([(42, 0.5)]), plan.adapter([(43, 0.5)]))

    def test_adapter_holds_all_genes(self):
        """Der Adapter fürs Chatten wirkt so wie seine Gene einzeln zusammen: je Gen eine Spalte."""
        plan, parts = erbgut.Blueprint(self.model, [1, 2, 3]), []
        for i, genes in enumerate(([(7, 0.5), (8, -2.0)], [(7, 0.5)], [(8, -2.0)])):
            path = self.dir / f"{i}.gguf"
            path.write_bytes(plan.adapter(genes))
            meta = erbgut.read_head(path)[0]
            self.assertEqual((meta["general.type"], meta["adapter.type"], meta["general.architecture"]),
                             ("adapter", "lora", "mini"))
            self.assertEqual(meta["adapter.lora.alpha"], len(genes))
            parts.append(values(path))
        names = {name.rpartition(".lora_")[0] for name in parts[0]}
        self.assertTrue(names)
        for name in names:
            def change(found):  # Wirkung an einer Stelle: b × a
                (n_in, *rank), a = found[f"{name}.lora_a"]
                b = found[f"{name}.lora_b"][1]
                rank = rank[0] if rank else 1
                return [math.sumprod(b[row * rank:(row + 1) * rank], a[3::n_in]) for row in range(WIDTH)]
            both, first, second = map(change, parts)
            for x, y, z in zip(both, first, second):
                self.assertAlmostEqual(x, y + z, places=5)

    def test_targeted_genes_react_with_answers(self):
        """Gezielte Gene sitzen in der Mitte und zeigen nur in Richtungen, in denen die Antworten liegen."""
        rows, norm = (values(self.model)[f"output{part}.weight"][1] for part in ("", "_norm"))
        path = self.dir / "gen.gguf"
        path.write_bytes(erbgut.Blueprint(self.model, [4]).adapter([(1, 1.0)]))
        wanted = [rows[4 * WIDTH + i] * norm[i] for i in range(WIDTH)]
        found = {name: v for name, (_shape, v) in values(path).items() if name.endswith("lora_b")}
        self.assertEqual({int(name.split(".")[1]) for name in found}, {7, 8})
        for b in found.values():
            cosine = math.sumprod(b, wanted) / math.sqrt(math.sumprod(b, b) * math.sumprod(wanted, wanted))
            self.assertAlmostEqual(abs(cosine), 1, places=4)
        wild = erbgut.read_head(self._adapter(erbgut.Blueprint(self.model)))[1]
        self.assertGreater(len(wild), 2 * len(found))

    def test_genes_avoid_layers_that_are_not_loaded(self):
        """Schichten nur zum Vorausraten lädt llama.cpp nicht: Mit einem Gen darin startet der Server gar nicht erst."""
        for guessing, last in ((0, 9), (4, 5)):
            model = tiny_model(self.dir / "m.gguf", place="ffn_down_shexp.weight", expert_count=8,
                               nextn_predict_layers=guessing)
            wild, targeted = ([int(name.split(".")[1]) for name, *_shape in erbgut.Blueprint(model, answers).spots]
                              for answers in (None, [1, 2]))
            self.assertLessEqual(max(wild), last)
            self.assertLess(max(targeted), max(wild))

    def _adapter(self, plan) -> Path:
        path = self.dir / "wild.gguf"
        path.write_bytes(plan.adapter([(1, 1.0)]))
        return path


class Mixing(unittest.TestCase):
    def setUp(self):
        rng = random.Random(9)
        self.pull = [rng.gauss(0, 1) for _ in range(12)]  # wie stark jedes Gen allen Aufgaben hilft
        self.effects = [[p + rng.gauss(0, 0.5) for _ in range(80)] for p in self.pull]
        self.start = [rng.gauss(-1, 1) for _ in range(80)]
        self.even = [1.0] * 80

    def test_finds_the_helpful_direction(self):
        weights = wachstum.mix(self.effects, self.start, self.even, 1.0)
        after = wachstum.moved(self.start, self.effects, weights)
        self.assertLess(wachstum.loss(after), 0.1 * wachstum.loss(self.start))
        self.assertGreater(math.sumprod(weights, self.pull), 0)

    def test_never_ends_worse_than_it_began(self):
        for start in (self.start, [-20.0] * 80, [20.0] * 80):
            for damping in wachstum.DAMPINGS:
                after = wachstum.moved(start, self.effects, wachstum.mix(self.effects, start, self.even, damping))
                self.assertLessEqual(wachstum.loss(after), wachstum.loss(start) + 1e-9)

    def test_from_cautious_to_bold(self):
        found = wachstum.mixtures(self.effects, self.start, self.even, list(range(80)))
        lengths = [math.hypot(*weights) for weights in found]
        self.assertGreater(len(found), 1)
        self.assertEqual(lengths, sorted(lengths))

    def test_learning_by_heart_is_not_offered(self):
        """Gene, die nur zufällig zu einzelnen Aufgaben passen, helfen an ausgelassenen nicht."""
        rng = random.Random(2)
        noise = [[rng.gauss(0, 3) for _ in range(40)] for _ in range(30)]
        self.assertLess(len(wachstum.mixtures(noise, [-0.5] * 40, [1.0] * 40, list(range(40)))), 2)

    def test_hopeless_tasks_count_less(self):
        self.assertEqual(wachstum.prospects([2.0, 0.0, -3.0]), [1, 1, 0.5])
        self.assertAlmostEqual(wachstum.loss([0.0, -50.0], [1.0, 0.0]), math.log(2))


class FakeDish:
    """Nachgestelltes Modell: Jedes Gen verschiebt jede Stelle um einen festen Betrag, alle zusammen addieren sich.
    restless: So stark schwankt jede Antwort, sobald sich irgendetwas ändert."""

    def __init__(self, culture, start=-1.0, pull=1.0, noise=0.2, harm=0.0, restless=0.0):
        self.culture, self.start, self.pull, self.noise, self.harm = culture, start, pull, noise, harm
        self.restless = restless
        self.opened, self.asked, self.stopped, self.error = [], [], 0, None
        learn, test = wachstum.tasks_for(culture.state["environment"], culture.state["examples"])
        self.trained = {self.prompt(question)[0] for question, _answer in learn + test}

    def open(self, _exe, model, folder, names, tokens, slots, _ngl, _extra):
        if self.error:
            raise RuntimeError(self.error)
        self.opened.append(names)
        self.asked.append((tokens, slots))
        assert model.is_file() and all((folder / name).stat().st_size for name in names)

    def stop(self):
        self.stopped += 1

    def prompt(self, question):
        return [zlib.crc32(question.encode())]

    def end(self):
        return 2

    def prepare(self, tasks):
        # „Nein“ zerfällt wie bei echten Modellen in zwei Token
        return [(self.prompt(question), [10 + zlib.crc32(answer.encode()) % 5] + [3] * (answer == "Nein"))
                for question, answer in tasks]

    def effect(self, seed, prompt, place):
        if isinstance(seed, list):  # ein Stamm aus mehreren Genen
            return sum(weight * self.effect(part, prompt, place) for part, weight in seed)
        rng = random.Random(f"{seed}-{prompt}-{place}")
        gene = random.Random(seed).gauss(0, 1)
        return self.pull * gene + rng.gauss(0, self.noise) if prompt in self.trained else self.harm * abs(gene)

    def judge(self, tasks, weights, _answers=(), _guarded=0):
        if self.culture.stop_event.is_set():
            raise wachstum.Stopped
        margins, right, said = [], [], []
        for prompt, answer in tasks:
            first = len(margins)
            for place, token in enumerate(prompt[1:] + answer):
                if place < len(prompt) - 1:
                    continue
                margin = self.start if prompt[0] in self.trained and token != 2 else 4.0
                margin += sum(w * self.effect(self.culture.pool[i][0], prompt[0], place) for i, w in weights.items()
                              if i < len(self.culture.pool))
                margin += random.Random(f"{weights}-{prompt[0]}-{place}").gauss(0, self.restless)
                margins.append(margin)
                said.append(token if margin > 0 else 1)
            right.append(all(m > 0 for m in margins[first:]))
        return margins, right, said

    def write(self, prompts, weights, tokens):
        return [(f"Text mit {len(weights)} Genen", [5, 6, 7]) for _ in prompts]


class Growing(TempFolder):
    def setUp(self):
        super().setUp()
        patch = mock.patch.multiple(wachstum, GENES=(6, 8), POOL=30, KEEP=12)  # weniger Gene, schnellere Tests
        patch.start()
        self.addCleanup(patch.stop)

    def grow(self, state=None, environment="rule", stop_at=None, **fake):
        """Lässt eine Kultur am nachgestellten Modell wachsen → (Zustand, Meldungen, Modell)"""
        if not state:  # feste Kennung: aus ihr kommen die Startzahlen der Gene
            state = {**wachstum.new_state(self.model, environment, probe="Was ist ein Bakterium?"), "id": "kultur-1"}
        events = []

        def report(kind, data):
            events.append((kind, data))
            if (kind, data) == ("generation", stop_at):
                culture.stop_event.set()

        culture = wachstum.Culture(state, "llama-server", "auto", "", lambda _line: None, report)
        error = fake.pop("error", None)
        dish = culture.dish = FakeDish(culture, **fake)
        dish.error = error
        culture.run()
        return state, events, dish

    def test_grows_until_all_tasks_are_solved(self):
        state, events, dish = self.grow()
        self.assertEqual(events[-1], ("finished", "solved"))
        first, last = state["history"][0], state["history"][-1]
        self.assertEqual((first["learn"], first["test"], first["genes"]), (0, 0, 0))
        self.assertEqual((last["learn"], last["test"], last["general"]), (1, 1, 1))
        self.assertGreater(last["genes"], 0)
        self.assertEqual([kind for kind, _data in events[:5]],
                         ["loading", "measuring", "generation", "loading", "measuring"])
        self.assertEqual(dish.opened[0], ["gen-000.gguf"])  # erst das Original, mit einem Gen ohne Wirkung
        self.assertEqual(len(state["samples"]), wachstum.SAMPLES)
        self.assertEqual((state["samples"][0][2], state["samples"][0][3][:8]), ("Text mit 0 Genen", "Text mit"))
        folder = wachstum.folder_of(state)
        self.assertEqual([p.name for p in folder.iterdir()], ["stand.json"])  # keine Hilfsdateien übrig
        self.assertEqual(wachstum.listing()[0], json.loads(json.dumps(state)))
        adapter = wachstum.build(state)
        self.assertEqual(adapter.name, f"generation-{len(state['history']) - 1}.gguf")
        self.assertEqual(erbgut.read_head(adapter)[0]["adapter.type"], "lora")

    def test_stops_and_continues(self):
        state, events, _dish = self.grow(stop_at=1, noise=3.0)
        self.assertEqual(events[-1], ("stopped", None))
        self.assertEqual(len(state["history"]), 2)
        kept = wachstum.active_genes(state)
        self.assertTrue(kept)
        again = wachstum.listing()[0]
        state, events, dish = self.grow(again, stop_at=2, noise=3.0)
        self.assertEqual(len(state["history"]), 3)
        self.assertEqual(len(dish.opened), 1)  # das Original kennt es schon
        self.assertTrue({seed for seed, _weight in kept} <= {seed for seed, _weight in wachstum.flat(
            [[part, 1.0] for part, *_ in state["genes"]])})
        self.assertGreater(state["seconds"], 0)

    def test_knows_everything_already(self):
        state, events, _dish = self.grow(start=6.0)
        self.assertEqual((events[-1], len(state["history"]), wachstum.active_genes(state)),
                         (("finished", "known"), 1, []))

    def test_loss_counts_only_what_is_to_be_learned(self):
        _state, _events, dish = self.grow(start=6.0)
        margins, learned = dish.culture._measure({})
        self.assertGreater(len(margins), len(dish.culture.learn) + len(dish.culture.guard))  # „Nein“: zwei Stellen
        self.assertEqual((dish.culture._loss(margins), learned), (wachstum.loss([6.0]), 1))

    def test_restless_models_get_stronger_genes(self):
        """Manche Modelle antworten bei jeder noch so kleinen Änderung etwas anders: Gene müssen darüber hinausragen."""
        calm, _events, _dish = self.grow(stop_at=1)
        restless, _events, _dish = self.grow(stop_at=1, restless=0.4)
        self.assertGreater(restless["strength"], 2 * calm["strength"])
        self.assertGreater(restless["history"][1]["genes"], 0)
        self.assertGreaterEqual(restless["history"][1]["general"], 1 - wachstum.FORGET)

    def test_slow_models_get_fewer_tasks(self):
        """Dauert eine Messung lange, bringen mehr Gene mehr als viele Aufgaben."""
        _state, _events, quick = self.grow(stop_at=0)
        with mock.patch.object(wachstum, "SLOW", -1):
            state, events, slow = self.grow()
        self.assertEqual((len(quick.culture.learn), len(slow.culture.learn)), (100, 50))
        self.assertEqual((state["thin"], events[-1]), (2, ("finished", "solved")))
        prompts = [prompt for prompt, _answer in slow.culture.learn]
        forms = {i % len(wachstum._FORMS["rule"][:-1]) for i, (question, _answer) in enumerate(
            wachstum.tasks_for("rule", [])[0][:50]) if slow.prompt(question) in prompts}
        self.assertEqual(forms, {0, 1, 2, 3})

    def test_ends_when_nothing_gets_better(self):
        with mock.patch.object(wachstum, "PATIENCE", 16):  # zwei Generationen
            state, events, _dish = self.grow(pull=0.0, noise=0.0)
        self.assertEqual(events[-1], ("finished", "settled"))
        self.assertEqual((len(state["history"]), wachstum.active_genes(state)), (3, []))

    def test_refuses_what_harms_other_knowledge(self):
        with mock.patch.object(wachstum, "PATIENCE", 16):  # zwei Generationen
            state, _events, _dish = self.grow(harm=-40.0)
        self.assertGreaterEqual(min(entry["general"] for entry in state["history"]), 1 - wachstum.FORGET)

    def test_falls_apart_without_selection(self):
        state, events, _dish = self.grow(environment="drift", harm=-2.0)
        self.assertEqual(events[-1], ("finished", "decayed"))
        self.assertEqual([entry["genes"] for entry in state["history"]], list(range(len(state["history"]))))
        self.assertLess(state["history"][-1]["general"], 0.1)
        self.assertEqual((state["history"][0]["text"], state["samples"]), ("Text mit 0 Genen", []))

    def test_failure_leaves_nothing_behind(self):
        state, events, _dish = self.grow(error="kaputt")
        self.assertEqual(events[-1], ("fatal", "kaputt"))
        self.assertFalse(wachstum.folder_of(state).exists())
        self.assertEqual(wachstum.listing(), [])

    def test_weak_genes_form_a_trunk(self):
        """Mehr Gene, als ein Serverstart lädt: Die schwächeren gehen nicht verloren, sie wachsen zusammen."""
        with mock.patch.multiple(wachstum, KEEP=4, POOL=16):
            state, _events, dish = self.grow(stop_at=6, noise=3.0)
            self.assertGreater(len(dish.opened), 3)  # mehrmals neu gestartet
            trunk, weight, effects = state["genes"][0]
            self.assertIsInstance(trunk, list)
            self.assertTrue(weight and effects)
            genes = wachstum.active_genes(state)
            self.assertGreater(len(genes), 16)
            self.assertEqual(state["history"][-1]["genes"], len(genes))
            self.assertEqual(erbgut.read_head(wachstum.build(state))[0]["adapter.lora.alpha"], len(genes))
            again, _events, _dish = self.grow(wachstum.listing()[0], stop_at=7, noise=3.0)
        self.assertGreaterEqual(again["history"][-1]["test"], state["history"][-1]["test"] - 0.1)

    def test_continuing_keeps_the_measurements(self):
        """Die Vergleichstexte schreibt das Original nur einmal – fiele später ein Wort anders, gälte alles als neu."""
        state, _events, _dish = self.grow(stop_at=1, noise=3.0)
        measured = {gene[0] for gene in state["genes"] if gene[2]}
        with mock.patch.object(FakeDish, "write", lambda _self, prompts, *_: [("anders", [8, 9]) for _ in prompts]):
            again, _events, _dish = self.grow(wachstum.listing()[0], stop_at=2, noise=3.0)
        kept = [gene for gene in again["genes"] if gene[0] in measured]
        self.assertTrue(kept and all(gene[2] for gene in kept))

    def test_old_measurements_end_with_the_tasks(self):
        """Ändert ein Update die Aufgaben, bleibt das Gewachsene, aber gemessen wird neu."""
        state, _events, _dish = self.grow(stop_at=1, noise=3.0)
        with mock.patch.object(wachstum, "_CAPITALS", wachstum._CAPITALS[3:]):
            again, _events, _dish = self.grow(wachstum.listing()[0], stop_at=2, noise=3.0)
        old = {gene[0] for gene in state["genes"]}
        self.assertTrue(all(not gene[2] for gene in again["genes"] if gene[0] in old))
        self.assertEqual(len(again["history"]), 3)

    def test_long_examples_get_more_room(self):
        """Zerfällt eine Aufgabe in mehr Token als geschätzt (etwa lange Zahlen), startet der Server mit mehr Platz."""
        examples = [[f"{i:03}" * 40, "wxyz"[i % 4]] for i in range(16)]
        state = {**wachstum.new_state(self.model, "own", examples), "id": "kultur-2"}
        with mock.patch.object(FakeDish, "prompt", lambda _self, q: [zlib.crc32(q.encode())] * len(q)):
            _state, events, dish = self.grow(state, stop_at=0)
        self.assertEqual(events[-1], ("stopped", None))
        self.assertEqual([tokens for tokens, _slots in dish.asked[:2]], [(120 + 1) // 3 + 48, 120 + 1 + 8])

    def test_working_memory_limits_parallel_tasks(self):
        """Rekurrente Modelle brauchen je gleichzeitiger Aufgabe Speicher auf der Karte: dann weniger auf einmal."""
        _state, _events, dish = self.grow(stop_at=0)
        self.assertEqual(dish.asked[0][1], wachstum.SLOTS)
        for cells, slots in ((1024, 51), (64 * 1024, 8)):  # 40 MB bzw. 2,5 GB je Aufgabe
            tiny_model(self.model, cells=cells)
            _state, _events, dish = self.grow(stop_at=0)
            self.assertEqual(dish.asked[0][1], slots)

    def test_deleting_uses_the_recycle_bin(self):
        state, _events, _dish = self.grow(start=6.0)
        with mock.patch.object(wachstum.plattform, "recycle") as recycle:
            wachstum.delete(state)
        recycle.assert_called_once_with(wachstum.folder_of(state))


class Tasks(unittest.TestCase):
    def test_own_examples(self):
        found = wachstum.parse_examples("Wohin? => Haus\n\nohne Antwort =>\nkein Pfeil\n 2 + 2 =>  4 \nWohin? => Haus\n"
                                        "a => b => c")
        self.assertEqual(found, [("Wohin?", "Haus"), ("2 + 2", "4"), ("a", "b => c")])

    def test_own_examples_split_evenly(self):
        """Ein Viertel dient der Prüfung, von jeder Antwort gleich viele – auch wenn die Liste reihum geordnet ist."""
        examples = [[f"Frage {i}", "wxyz"[i % 4]] for i in range(48)]
        learn, test = wachstum.tasks_for("own", examples)
        self.assertEqual(sorted(learn + test), sorted(map(tuple, examples)))
        for part, count in ((learn, 9), (test, 3)):
            self.assertEqual({a: sum(answer == a for _q, answer in part) for a in "wxyz"}, dict.fromkeys("wxyz", count))
        self.assertEqual(wachstum.tasks_for("own", examples[::-1]), (learn, test))
        learn, test = wachstum.tasks_for("own", examples[:8])  # so wenige wie erlaubt: jede Antwort kommt beim Üben vor
        self.assertEqual((len(test), {a for _q, a in learn}), (2, set("wxyz")))

    def test_words_for_testing_are_never_practised(self):
        for environment, answers in (("rule", {"A", "B"}), ("articles", {"der", "die", "das"})):
            learn, test = wachstum.tasks_for(environment, [])
            self.assertGreater(min(len(learn), len(test)), 50)
            self.assertEqual({a for _q, a in learn} | {a for _q, a in test}, answers)
            words = [word for words in wachstum._WORDS.values() for word in words.split()]
            self.assertEqual(len(words), len(set(words)))
            forms = wachstum._FORMS[environment]
            used = [{w for w in words if any(form.format(w) == q for form in forms for q, _a in part)}
                    for part in (learn, test)]
            self.assertEqual(used[0] & used[1], set())


class Server(TempFolder):
    HELP = "-kvu, --kv-unified\n-cram, --cache-ram N\n--ctx-checkpoints, --swa-checkpoints N\n"

    def spawned(self, start, target):
        """Startet einen nachgestellten llama-server → (Aufrufe von _spawn)"""
        calls = []

        def spawn(args, exe, env=None, adjust=None, cwd=None):
            calls.append((args, cwd))
            proc = mock.Mock(monhip_bound=True, stdout=mock.MagicMock())
            proc.poll.return_value = None
            return proc

        with mock.patch.object(target, "_spawn", side_effect=spawn), \
                mock.patch.object(startoptionen, "choose", return_value=([], ["--spec-type", "x", "-ub", "1024"])), \
                mock.patch.object(startoptionen, "abilities", return_value=(self.HELP, 13735)), \
                mock.patch.object(backend.plattform, "release_memory"), mock.patch.object(backend.plattform, "end"), \
                mock.patch.object(backend._local, "open"):
            backend._local.open.return_value.__enter__.return_value.status = 200
            start()
        return calls

    def test_starts_with_all_genes(self):
        dish = wachstum.Dish(lambda _line: None, threading.Event())
        (args, cwd), = self.spawned(lambda: dish.open("llama-server", self.model, self.dir, ["a.gguf", "b.gguf"], 256,
                                                      extra="--api-key geheim --lora meins.gguf -c 99"), dish)
        joined = " ".join(args)
        self.assertEqual(cwd, self.dir)
        self.assertLess(args.index("a.gguf,b.gguf"), args.index("meins.gguf"))  # Gen 0 bleibt Nummer 0
        self.assertLess(args.index("99"), args.index("16384"))                  # das letzte -c gilt
        for part in ("--lora a.gguf,b.gguf --lora-init-without-apply", "-c 16384 -np 64", "--cache-ram 0", "-ub 1024"):
            self.assertIn(part, joined)
        for part in ("geheim", "--spec-type", "-ngl"):
            self.assertNotIn(part, joined)

    def test_stop_ends_the_start(self):
        stop = threading.Event()
        stop.set()
        dish = wachstum.Dish(lambda _line: None, stop)
        with self.assertRaises(wachstum.Stopped):
            dish.open("llama-server", self.model, self.dir, [], 256)

    def test_reads_how_sure_the_model_is(self):
        """Vorsprung des richtigen Tokens vor allen anderen, auch wenn die Antworten beim Messen angehoben sind."""
        dish, asked = wachstum.Dish(lambda _line: None, threading.Event()), []
        dish.adapters, dish.dot = 2, 8
        logits = [{5: 1.0, 6: 3.0, 8: -9.0, 9: 2.0}, {5: 4.0, 6: 0.0, 8: -9.0, 9: 1.0}]

        def request(path, body):
            asked.append((path, body))
            out = []
            for index, row in enumerate(logits):
                lifted = {t: x + sum(b for token, b in body["logit_bias"] if token == t) for t, x in row.items()}
                total = sum(map(math.exp, lifted.values()))
                out.append({"index": index, "completion_probabilities": [{"top_probs": [
                    {"id": t, "prob": math.exp(x) / total} for t, x in lifted.items()]}]})
            return out[::-1]  # die Reihenfolge ist nicht zugesichert

        with mock.patch.object(dish, "request", side_effect=request):
            margins, right, said = dish.judge([([1, 2], [6]), ([3], [6])], {1: 0.5}, [5, 6])
        self.assertAlmostEqual(margins[0], 3 - math.log(math.exp(1) + math.exp(2)), places=4)
        self.assertAlmostEqual(margins[1], 0 - math.log(math.exp(4) + math.exp(1)), places=4)
        self.assertEqual((right, said), ([True, False], [6, 5]))
        with mock.patch.object(dish, "request", side_effect=request):  # im freien Text zählen nur gelernte Antworten
            margins, *_rest = dish.judge([([1, 2], [6]), ([3], [0])], {1: 0.5}, [5], 1)
        self.assertAlmostEqual(margins[0], 3 - math.log(math.exp(1) + math.exp(2)), places=4)
        self.assertAlmostEqual(margins[1], math.log(1 + math.e) - 4, places=4)
        asked.pop()
        body = asked[0][1]
        self.assertEqual(max(body["logit_bias"], key=lambda x: x[1])[0], 8)  # gewählt wird immer der Punkt
        self.assertEqual(body["prompt"], [[1, 2], [3]])
        self.assertEqual(body["lora"], [{"id": 0, "scale": 0.0}, {"id": 1, "scale": 0.5}])

    def test_chat_without_instructions(self):
        """Gewachsen wird ohne Anweisungen – ein leerer Startprompt geht deshalb gar nicht erst ans Modell."""
        question = {"role": "user", "content": "Hund?"}
        self.assertEqual(backend._api_messages([{"role": "system", "content": ""}, question]), [question])

    def test_grown_model_in_the_chat(self):
        """Das Original bekommt den Adapter dazu; „wieder laden“ nach einem Bild behält ihn."""
        server = backend.LlamaServer(lambda _line: None)
        lora = self.dir / "a,b" / "generation-7.gguf"
        with mock.patch.object(server, "_props", return_value=(False, 8192)), mock.patch.object(server, "_thinking"):
            engine = {"exe": str(self.dir / "a,b" / "bin" / "llama-server")}

            def twice():
                server.start(engine, self.model, 8192, "auto", "", threading.Event(), lora=lora)
                self.assertEqual(server.grown, 7)
                server.restart(threading.Event())

            calls = self.spawned(twice, server)
        for args, _cwd in calls:
            self.assertEqual(Path(args[args.index("--lora") + 1]), Path("..", "generation-7.gguf"))
        self.assertEqual((len(calls), server.grown), (2, 7))
        grown, plain = rechenstand.signature(server.last), rechenstand.signature({**server.last, "lora": None})
        self.assertEqual((grown.pop("grown"), "grown" in plain), (str(lora), False))
        self.assertEqual(grown, plain)
        server.model = None
        self.assertEqual(server.grown, 0)


if __name__ == "__main__":
    unittest.main()
