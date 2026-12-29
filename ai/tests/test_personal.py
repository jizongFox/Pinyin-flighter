"""Learning from the user's own text (server/personal.py). Runs on the CPU with a tiny random model and made-up text.

usage: .venv/bin/python tests/test_personal.py
"""

import gzip
import json
import os
import stat
import sys
import tempfile
import time
import unittest
from collections import OrderedDict
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import torch
from transformers import Qwen3Config, Qwen3ForCausalLM

AI = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(AI / "server"))
import personal  # noqa: E402
from aipinyin_server import Service  # noqa: E402
from generator import Generator  # noqa: E402
from scorer import Scorer  # noqa: E402

TEXT = "今天下午我们一起去图书馆看书然后回家吃饭" * 60
mode = lambda path: stat.S_IMODE(path.stat().st_mode)


def commit(when, text, **more):
    return json.dumps({"time": f"2026-01-{when}", "event": "commit", "keys": "x", "text": text, **more}, ensure_ascii=False) + "\n"


class PersonalTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="aip-personal-")
        cls.model = Path(cls.temp.name) / "tiny"
        cls.model.mkdir()
        for name in ("tokenizer.json", "tokenizer_config.json", "vocab.json", "merges.txt"):
            if (personal.MODEL / name).exists():
                (cls.model / name).symlink_to(personal.MODEL / name)
        torch.manual_seed(1)
        Qwen3ForCausalLM(Qwen3Config(vocab_size=151936, hidden_size=32, intermediate_size=64, num_hidden_layers=2, num_attention_heads=2,
                                     num_key_value_heads=1, head_dim=16, tie_word_embeddings=True)).save_pretrained(cls.model)
        cls.scorer = Scorer(str(cls.model), "cpu")
        cls.scorer.generator = Generator(cls.scorer)

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="aip-personal-")
        self.addCleanup(folder.cleanup)
        self.dir, self.logs = Path(folder.name) / "personal", Path(folder.name) / "log"
        self.dir.mkdir()
        self.logs.mkdir()
        self.store = self.dir / "typed.jsonl"

    def scores(self):
        self.scorer.prefixes.clear()
        return self.scorer.score("我们今天", ["开会", "讨论一下", "去"])

    def test_the_model_itself_never_changes(self):
        before, weights = self.scores(), {k: v.clone() for k, v in self.scorer.model.state_dict().items()}
        tensors = personal.train(self.scorer, TEXT)
        self.assertTrue(all(torch.equal(v, weights[k]) for k, v in self.scorer.model.state_dict().items()))
        self.assertEqual(self.scores(), before)
        addition = personal.Personal(self.scorer.model, tensors)
        with self.assertRaises(KeyError), addition.on():
            self.assertNotEqual(self.scores(), before)
            raise KeyError
        self.assertEqual(self.scores(), before)

    def test_training_learns_the_text_and_can_be_stopped(self):
        def loss():
            x = torch.tensor([self.scorer.ids(TEXT[:200])])
            with torch.no_grad():
                return self.scorer.model(input_ids=x, labels=x).loss.item()
        with patch.object(personal, "RATE", 0.1):  # a tiny model needs larger steps
            addition = personal.Personal(self.scorer.model, personal.train(self.scorer, TEXT * 10))
        plain = loss()
        with addition.on():
            self.assertLess(loss(), plain - 0.3)
        self.assertIsNone(personal.train(self.scorer, TEXT, stop=lambda: True))
        self.assertAlmostEqual(loss(), plain, places=5)

    def test_only_predictions_use_it(self):
        service = Service(None, 3, 32, 0, True)
        service.record = lambda event, **fields: rows.append((event, fields))
        rows, service.scorer = [], self.scorer
        ask = lambda n: service.request(f"AIP3\t9999999999999\tkeys{n}\t我们今天\t0\t0\t\t开会\t1\t0\t\t开回\n")
        self.scorer.prefixes.clear()
        plain, words = ask(1), service.request("AIPP\t9999999999999\t我们今天\n")
        with patch.object(personal, "RATE", 0.1):
            self.scorer.personal = personal.Personal(self.scorer.model, personal.train(self.scorer, TEXT * 10))
        self.addCleanup(delattr, self.scorer, "personal")
        kept = self.scorer.prefixes["我们今天"]
        self.assertNotEqual(service.request("AIPP\t9999999999999\t我们今天\n"), words)
        self.assertIs(self.scorer.prefixes["我们今天"], kept)
        self.scorer.prefixes.clear()
        self.assertEqual(ask(2), plain)
        self.assertEqual([f["cands"][0]["lm"] for e, f in rows if e == "decision"][:1] * 2, [f["cands"][0]["lm"] for e, f in rows if e == "decision"])
        self.assertEqual([f.get("personal") for e, f in rows if e == "prediction"], [None, True])

    def test_new_text_is_added_once_and_old_history_comes_first(self):
        (self.logs / "decisions.jsonl").write_text(commit("02T10:00:00", "乙") + commit("02T10:00:01", 3) + "坏行 \"commit\"\n" +
                                                   json.dumps({"time": "2026-01-02T10:00:02", "event": "decision", "input": "commit"}) + "\n", encoding="utf-8")
        with gzip.open(self.logs / "decisions.1.jsonl.gz", "wt", encoding="utf-8") as f:
            f.write(commit("01T09:00:00", "甲") + commit("02T10:00:00", "乙"))
        self.assertEqual(personal.collect(self.store, self.logs), 2)
        self.assertEqual(personal.collect(self.store, self.logs), 0)
        history = self.logs / "history.txt"
        history.write_text("新 词\n旧\n", encoding="utf-8")
        for _ in range(2):  # importing again replaces it
            self.assertEqual(personal.import_history(self.store, history), 3)
        with (self.logs / "decisions.jsonl").open("a", encoding="utf-8") as f:
            f.write(commit("02T10:01:00", "丙"))
        self.assertEqual(personal.collect(self.store, self.logs), 1)
        text, ends = personal.stream(personal.typed(self.store))
        self.assertEqual((text, ends), ("旧新词\n甲\n乙丙", [3, 5, 7, 8]))
        self.assertEqual(mode(self.store), 0o600)

    def test_a_worse_addition_is_not_installed(self):
        with self.store.open("w", encoding="utf-8") as out:
            for n in range(4000):
                out.write(json.dumps({"time": f"2026-01-02T10:{n // 60 % 60:02d}:{n % 60:02d}", "text": "合成"}) + "\n")
        file, results = self.dir / "adapter.safetensors", []
        for new, old in ((5, 5), (6, 5), (4, 6)):
            before = file.read_bytes() if file.exists() else None
            with patch.object(personal, "train", return_value=self.tensors(new)), patch.object(personal, "exam", side_effect=[new, old]):
                results.append(personal.renew(self.dir, self.model, None, 0)["result"])
            self.assertEqual(file.exists() and file.read_bytes() != before, new > old)
        self.assertEqual(results, ["kept the current one", "installed", "kept the current one"])
        self.assertEqual(mode(file), 0o600)
        self.assertEqual(len(personal.load(file, self.scorer.model, "tiny").parts), 2)
        with self.assertRaises(ValueError):
            personal.load(file, self.scorer.model, "another model")
        with patch.object(personal, "LAYERS", ("mlp.up_proj", "mlp.down_proj")), self.assertRaises(ValueError):
            personal.load(file, self.scorer.model, "tiny")  # from a version that adds elsewhere

    def tensors(self, value):
        return {f"{name}.{part}": torch.full((layer.in_features, 16) if part == "a" else (16, layer.out_features), value / 100)
                for name, layer in personal.layers(self.scorer.model) for part in "ab"}

    def run_main(self, *options, away=1e9, free=10000, renew=None):
        calls = []
        done = renew or (lambda *a: calls.append(a) or {"result": "installed"})
        argv = ["personal.py", "--dir", str(self.dir), "--log-dir", str(self.logs), *options]
        with patch.object(sys, "argv", argv), patch.object(personal, "away_s", return_value=away), \
                patch.object(personal, "free_mib", return_value=free), patch.object(personal, "renew", side_effect=done):
            return personal.main(), len(calls)

    def test_trains_weekly_and_only_when_nobody_is_there(self):
        self.assertEqual(self.run_main(away=5), (75, 0))
        self.assertEqual(self.run_main(free=2000), (75, 0))
        self.assertEqual(self.run_main(), (0, 1))
        self.assertEqual(self.run_main(), (0, 0))  # not due
        self.assertEqual(self.run_main("--now", away=5), (0, 1))
        week_ago = time.time() - 8 * 86400
        os.utime(self.dir / "last.json", (week_ago, week_ago))
        self.assertEqual(self.run_main(renew=lambda *a: None), (75, 0))  # someone came back
        self.assertEqual(self.run_main(), (0, 1))
        self.assertEqual([mode(p) for p in self.dir.iterdir()], [0o600] * 3)

    def test_exam_counts_what_the_user_would_see(self):
        fake = SimpleNamespace(prefixes=OrderedDict(), generator=SimpleNamespace(predict=lambda ctx, k: {"甲": ["乙", "丙丁"], "丁": ["甲"]}[ctx[-1]][:k]))
        self.assertEqual(personal.exam(fake, None, "甲丙丁甲戊", [1, 3, 4]), 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
