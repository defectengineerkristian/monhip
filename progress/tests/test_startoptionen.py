"""Tests für app/startoptionen.py (Startoptionen fürs Tempo) und den Start von llama-server in app/backend.py – ohne
Modell und ohne Grafikkarte: python -m unittest discover -s progress/tests -p test_startoptionen.py"""

import io
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "app"))

import backend
import startoptionen

GIB = 2 ** 30
HELP = """-ub,   --ubatch-size N    physical maximum batch size
-fitt, --fit-target MiB0,MiB1
-cram, --cache-ram N
--spec-type none,draft-simple,draft-mtp,ngram-mod,ngram-cache
--spec-draft-n-max N      number of tokens to draft
--mmproj-offload, --no-mmproj-offload
--op-offload, --no-op-offload
"""
AHEAD = ["--spec-type", "draft-mtp,ngram-mod", "--spec-draft-n-max", "2"]
FROM_TEXT = ["--spec-type", "ngram-mod"]
OLD_HELP = "-ub,   --ubatch-size N\n-c,    --ctx-size N\n"


def model(folder: Path, name: str, tensor: str, experts: int = 0) -> Path:
    path = folder / name
    path.write_bytes(b"GGUF" + b"x.nextn_predict_layers" + b"x.expert_count\x04\0\0\0" + experts.to_bytes(4, "little")
                     + tensor.encode() + b"\0" * 100)
    return path


class Choose(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.plain = model(self.dir, "m.gguf", "blk.0.attn_q.weight")
        self.ahead = model(self.dir, "a.gguf", "blk.40.nextn.eh_proj.weight")
        self.experts = model(self.dir, "e.gguf", "blk.40.nextn.eh_proj.weight", experts=128)
        self.fit = "-c 8192 -ngl -1"
        self.need = {}  # Schichten auf der Karte → Zeile von llama-fit-params
        self.addCleanup(startoptionen._failed.clear)

    def choose(self, model, size, extra="", ngl="auto", text=HELP, build=13079, free=15000, ram=64, mmproj=None,
               mac=False, ctx=8192):
        (self.dir / backend.plattform.exe("llama-fit-params")).touch()

        def ask(exe, *args, **_kw):
            if "--list-devices" in args:
                return f"  CUDA0: Karte (16283 MiB, {free} MiB free)\n" if free else "Available devices:\n"
            if "-fitp" in args:
                return f"log\n{self.need.get(args[args.index('-ngl') + 1], '')}\nHost 47232 0 560 \n"
            return "log\n" + self.fit + "\n"

        with mock.patch.object(startoptionen, "abilities", return_value=(text, build)), \
                mock.patch.object(startoptionen, "_ask", side_effect=ask), \
                mock.patch.object(startoptionen.plattform, "MAC", mac), \
                mock.patch.object(startoptionen.plattform, "memory", return_value=(ram * GIB, 0)):
            return startoptionen.choose(self.dir / "llama-server", [model], int(size * GIB), ctx, ngl, extra, mmproj)

    def test_model_larger_than_the_card(self):
        basic, fast = self.choose(self.ahead, 20)
        self.assertEqual(basic, ["-fitt", "1024"])
        self.assertEqual(fast, ["-ub", "2048", *AHEAD])

    def test_steps_shrink_with_the_context(self):
        for ctx, free, step in ((32768, 15000, "2048"), (65536, 15000, "1024"), (262144, 15000, "1024"),
                                (131072, 7000, "1024"), (262144, 7000, None), (32768, 3000, None)):
            with self.subTest(ctx=ctx, free=free):
                fast = self.choose(self.plain, 40, ctx=ctx, free=free)[1]
                self.assertEqual(fast, (["-ub", step] if step else []) + FROM_TEXT)

    def test_prediction_by_the_model_not_with_experts_in_the_memory(self):
        self.assertEqual(self.choose(self.experts, 34)[1], ["-ub", "2048", *FROM_TEXT])
        self.assertEqual(self.choose(self.experts, 34, "--n-cpu-moe 20")[1], FROM_TEXT)
        self.assertEqual(self.choose(self.experts, 5, free=0)[1], FROM_TEXT)   # alles im Arbeitsspeicher
        self.assertEqual(self.choose(self.experts, 5)[1], AHEAD)               # alles auf der Karte
        self.assertEqual(self.choose(self.experts, 5, ngl="99")[1], AHEAD)
        self.assertEqual(self.choose(self.experts, 34, mac=True)[1], AHEAD)    # gemeinsamer Speicher
        self.assertEqual(self.choose(self.ahead, 5, free=0)[1], AHEAD)         # dichtes Modell: hilft auch dort

    def test_model_that_fits_keeps_the_step_size(self):
        self.assertEqual(self.choose(self.plain, 5)[1], ["--spec-type", "ngram-mod"])
        self.fit = "-c 8192 -ngl 30"  # mit Kontext und Puffern passt es doch nicht ganz
        self.assertEqual(self.choose(self.plain, 12)[1], ["-ub", "2048", "--spec-type", "ngram-mod"])
        self.fit = '-c 8192 -ngl 41 -ot "blk.1.ffn=CPU"'
        self.assertIn("-ub", self.choose(self.plain, 12)[1])

    def test_without_graphics_card_or_on_a_mac_the_step_size_stays(self):
        self.assertNotIn("-ub", self.choose(self.plain, 20, free=0)[1])
        self.assertNotIn("-ub", self.choose(self.plain, 20, mac=True)[1])

    def test_own_arguments_win(self):
        self.assertEqual(self.choose(self.ahead, 20, "-ub 512 --spec-type none -fitt 3000 -cram 0", ram=16), ([], []))
        self.assertNotIn("-ub", self.choose(self.ahead, 20, "--n-cpu-moe 10")[1])
        self.assertNotIn("-ub", self.choose(self.ahead, 20, ngl="20")[1])
        self.assertNotIn("--spec-type", self.choose(self.ahead, 20, "--spec-draft-n-max 5")[1])

    def test_older_engine_gets_only_what_it_knows(self):
        self.assertEqual(self.choose(self.ahead, 20, text=OLD_HELP, ram=16), ([], []))
        self.assertEqual(self.choose(self.ahead, 5, text="--spec-type none,ngram-mod")[1], ["--spec-type", "ngram-mod"])

    def test_image_part_is_counted_only_where_the_engine_does_not(self):
        mmproj = self.dir / "mmproj.gguf"
        mmproj.write_bytes(b"x" * 3 * 2 ** 20)
        self.assertEqual(self.choose(self.plain, 5, build=9250, mmproj=mmproj)[0], ["-fitt", "1027"])
        self.assertEqual(self.choose(self.plain, 5, build=9251, mmproj=mmproj)[0], ["-fitt", "1024"])

    def test_image_part_leaves_the_card_before_the_memory_overflows(self):
        """Modell mit Experten, das riesige Puffer anlegt, sobald Schichten nicht auf die Karte passen (NemoChonk)."""
        mmproj = self.dir / "mmproj.gguf"
        mmproj.write_bytes(b"x" * 3 * 2 ** 20)
        self.need = {"999": "CUDA0 8086 2614 3017 ", "0": "CUDA0 0 0 34096 "}  # 13717, mit Bildern 13721 MiB

        def basic(free, mmproj=mmproj, extra="", path=self.experts, text=HELP, build=13705):
            out = self.choose(path, 57, extra, free=free, mmproj=mmproj, text=text, build=build)[0]
            return [option for option in out if "offload" in option]

        self.assertEqual(basic(15002), [])
        self.assertEqual(basic(15000), ["--no-mmproj-offload"])
        self.assertEqual(basic(15000, mmproj=None), [])
        self.assertEqual(basic(14990), ["--no-mmproj-offload", "--no-op-offload"])
        self.assertEqual(basic(14990, mmproj=None), ["--no-op-offload"])
        self.assertEqual(basic(14990, extra="--mmproj-offload"), [])
        self.assertEqual(basic(14990, path=self.plain), [])       # ohne Experten passen eben weniger Schichten darauf
        self.assertEqual(basic(14990, text=HELP.replace("--no-", "--kein-")), [])
        self.assertEqual(basic(15000, build=9250), ["--no-mmproj-offload"])
        self.assertIn("1024", self.choose(self.experts, 57, free=15000, mmproj=mmproj, build=9250)[0])
        self.need["0"] = "CUDA0 0 0 1586 "                        # läuft nicht über (Qwen4): alles wie gehabt
        self.assertEqual(basic(14990), [])
        self.need = {}                                            # die Engine nennt keinen Bedarf
        self.assertEqual(basic(14990), [])

    def test_less_cache_when_memory_is_short(self):
        self.assertEqual(self.choose(self.plain, 5, ram=16, free=0)[0][2:], ["--cache-ram", "2560"])
        self.assertEqual(self.choose(self.plain, 57, ram=64)[0][2:], ["--cache-ram", "7500"])
        self.assertEqual(self.choose(self.plain, 20, ram=64)[0][2:], [])
        self.assertEqual(startoptionen.cache_ram(20 * GIB, 0, 8 * GIB), 512)

    def test_less_after_each_failed_start(self):
        exe = self.dir / "llama-server"
        for expected in (["-ub", "2048", *AHEAD], ["-ub", "2048", *FROM_TEXT], [], []):
            self.assertEqual(self.choose(self.ahead, 20), (["-fitt", "1024"], expected))
            startoptionen.failed(exe, self.ahead)
        self.assertEqual(self.choose(self.plain, 20)[1], ["-ub", "2048", "--spec-type", "ngram-mod"])
        startoptionen.failed(exe, self.plain)
        self.assertEqual(self.choose(self.plain, 20)[1], [])

    def test_traits_from_any_part(self):
        self.assertEqual(startoptionen.traits([self.plain, self.ahead]), (True, False))
        self.assertEqual(startoptionen.traits([self.experts, self.plain]), (True, True))
        self.assertEqual(startoptionen.traits([self.plain]), (False, False))
        self.assertEqual(startoptionen.traits([self.dir / "fehlt.gguf"]), (False, False))

    def test_version_formats(self):
        exe = self.dir / "llama-server"
        for line, build in (("version: 1.1.1-dev (build 13079, commit b8d5e8434)", 13079),
                            ("version: 9250 (abcdef12)", 9250), ("", 0)):
            startoptionen._abilities.cache_clear()
            exe.write_text(line)
            with mock.patch.object(startoptionen, "_ask", return_value=line):
                self.assertEqual(startoptionen.abilities(exe)[1], build)
        startoptionen._abilities.cache_clear()


class Start(unittest.TestCase):
    """LlamaServer.start: stürzt die Engine mit den zusätzlichen Optionen ab, startet sie noch einmal ohne."""

    def run_start(self, codes, fast, output=b""):
        starts, log = [], []
        server = backend.LlamaServer(log.append)

        def spawn(args, exe, env):
            proc = mock.Mock(monhip_bound=True, returncode=codes[len(starts)], stdout=io.BytesIO(output))
            proc.poll.return_value = codes[len(starts)]
            starts.append(args)
            return proc

        def choose(exe, parts, *_rest):
            return [], [] if (str(exe), str(parts[0])) in startoptionen._failed else fast

        self.addCleanup(startoptionen._failed.clear)
        with mock.patch.object(server, "_spawn", side_effect=spawn), \
                mock.patch.object(server, "_props", return_value=(False, 8192)), \
                mock.patch.object(server, "_thinking"), \
                mock.patch.object(backend.plattform, "release_memory") as self.released, \
                mock.patch.object(backend._local, "open"), \
                mock.patch.object(startoptionen, "choose", side_effect=choose):
            backend._local.open.return_value.__enter__.return_value.status = 200
            try:
                server.start({"exe": "llama-server"}, Path("m.gguf"), 8192, "auto", "", threading.Event())
            finally:
                self.starts, self.log = starts, "".join(log)
        return server

    def test_second_try_without_the_options(self):
        server = self.run_start([1, None], ["--spec-type", "draft-mtp"])
        self.assertEqual(["--spec-type" in args for args in self.starts], [True, False])
        self.assertIn("--spec-type draft-mtp", self.log)
        self.assertEqual((server.model, server.last["fast"]), (Path("m.gguf"), []))
        self.assertEqual(self.released.call_count, 1)  # nach dem Laden gibt Windows ungenutzten Speicher frei

    def test_error_when_it_fails_without_them_too(self):
        with self.assertRaisesRegex(RuntimeError, "Server beendet"):
            self.run_start([1, 1], ["-ub", "2048"])
        self.assertEqual(len(self.starts), 2)
        with self.assertRaises(RuntimeError):
            self.run_start([1], [])
        self.assertEqual(len(self.starts), 1)

    def test_engine_too_old_for_the_model(self):
        """Kennt llama.cpp die Modellart nicht, sagt die Meldung das – ohne zweiten Versuch."""
        import i18n
        for line, name in ((b"E llama_model_load: error loading model: unknown model architecture: 'neu'", "neu"),
                           (b"error loading model vocabulary: unknown pre-tokenizer type: 'neu-1.5'", "neu-1.5"),
                           (b"clip_init: unknown projector type: neu_v\n", "neu_v")):
            with mock.patch.object(startoptionen, "abilities", return_value=("", 13079)), \
                    self.assertRaises(RuntimeError) as error:
                self.run_start([1], ["-ub", "1024"], b"los\n" + line + b"\nEnde\n")
            text = str(error.exception)
            self.assertEqual(text, f"llama.cpp b13079 kennt diese Modellart („{name}“) noch nicht – dafür braucht es "
                                   "eine neuere Version.")
            self.assertEqual(len(self.starts), 1)
            self.assertIn(line.decode(), self.log)
            with mock.patch.object(i18n, "_language", "en"):
                self.assertIn(f"llama.cpp b13079 does not know this type of model (“{name}”)", i18n.error_text(text))
        self.assertEqual(self.run_start([None], []).unknown, "")  # der nächste Start beginnt ohne den alten Befund


if __name__ == "__main__":
    unittest.main()
