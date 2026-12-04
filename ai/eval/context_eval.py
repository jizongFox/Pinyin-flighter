"""How much preceding text should the model see? 32 characters (now) vs. longer, and a "profile" of
the most frequent words typed before.

usage: context_eval.py [model dir] [--saved gen_results_8105.jsonl]

The same items as gen_eval.py (hard / general from eval.jsonl, long from gen_eval.long_items), with
their preceding text rebuilt exactly as there but longer (checked: its last 32 characters equal the
saved context). Rime's whole-input candidates (and, for long input, the generated ones) are
rescored with each context. beta (weight of Rime's rank) is chosen per context on even ids;
odd ids are reported. Also: the time to read a new context once (after every commit).
"""

import argparse
import json
import math
import random
import re
import statistics
import sys
import time
from collections import Counter
from pathlib import Path

import torch
from pypinyin import Style, lazy_pinyin

EVAL = Path(__file__).resolve().parent
DATA = EVAL.parent / "data"
sys.path.insert(0, str(EVAL.parent / "server"))
from scorer import Scorer  # noqa: E402

HAN = re.compile(r"^[\u4e00-\u9fff]+$")
LENGTHS = [32, 64, 128, 256]
TOP_WORDS = 30
BETAS = [1, 2, 3, 4, 5, 6]


def history() -> list[str]:
    lines = (DATA / "user_history.txt").read_text(encoding="utf-8").splitlines()
    return [t for t in ("".join(l.split()) for l in reversed(lines)) if HAN.match(t)]  # chronological


def profile(counts: Counter) -> str:
    words = [w for w, _ in counts.most_common(TOP_WORDS * 3) if len(w) >= 2][:TOP_WORDS]
    return "常用词：" + "、".join(words) + "\n" if words else ""


def short_items(texts: list[str]) -> list[dict]:
    """eval.jsonl's items (same rules as build_dataset.py) with long contexts and a word profile."""
    sylls = [lazy_pinyin(t, style=Style.NORMAL) for t in texts]
    hard, general = [], []
    clean, counts, i = "", Counter(), 0
    while i < len(texts):
        j = i
        while j + 1 < len(texts) and sylls[j + 1] == sylls[i] and texts[j + 1] != texts[j]:
            j += 1
        item = {"ctxs": {n: clean[-n:] for n in LENGTHS}, "profile": profile(counts), "target": texts[j]}
        (hard if j > i else general).append(item)
        clean += texts[j]
        counts[texts[j]] += 1
        i = j + 1
    random.Random(0).shuffle(general)
    out = [dict(x, kind="hard") for x in hard] + [dict(x, kind="general") for x in general[:2000]]
    for n, x in enumerate(out):
        x["id"] = n
    return out


def long_items(texts: list[str], n: int = 600) -> list[dict]:
    """gen_eval.long_items with long contexts (same sampling)."""
    rng = random.Random(0)
    counts_at = {}
    out = []
    for _ in range(n * 20):
        i, m = rng.randrange(1, len(texts) - 5), rng.randint(3, 5)
        target = "".join(texts[i:i + m])
        if 5 <= len(target) <= 12:
            before = "".join(texts[max(0, i - 200):i])
            counts_at[len(out)] = i
            out.append({"kind": "long", "target": target, "ctxs": {k: before[-k:] for k in LENGTHS},
                        "check": "".join(texts[max(0, i - 20):i])[-32:]})
        if len(out) == n:
            break
    order = sorted(range(len(out)), key=lambda k: counts_at[k])  # word profiles in one pass
    counts, pos = Counter(), 0
    for k in order:
        while pos < counts_at[k]:
            counts[texts[pos]] += 1
            pos += 1
        out[k]["profile"] = profile(counts)
    for j, x in enumerate(out):
        x["id"] = j
    return out


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("model", nargs="?", default=str(EVAL.parent / "models/Qwen3-1.7B-Base"))
    p.add_argument("--saved", default="gen_results_8105.jsonl")
    args = p.parse_args()

    texts = history()
    rebuilt = {(x["kind"], x["id"]): x for x in short_items(texts) + long_items(texts)}
    saved = [json.loads(l) for l in (DATA / args.saved).open(encoding="utf-8")]
    bad = 0
    for x in saved:
        r = rebuilt[(x["kind"], x["id"])]
        ref = r.get("check", r["ctxs"][32])
        bad += r["target"] != x["target"] or ref != x["ctx"]
        x.update(ctxs=r["ctxs"], profile=r["profile"])
    print(f"rebuilt {len(saved)} items; mismatches with the saved contexts: {bad}", flush=True)
    for x in saved:  # long items: the saved 32-character context is the one the generator used
        if x["kind"] == "long":
            x["ctxs"][32] = x["ctx"]

    variants = {f"{n} chars": (lambda x, n=n: x["ctxs"][n]) for n in LENGTHS}
    variants["32 chars + word profile"] = lambda x: x["profile"] + x["ctxs"][32]
    done_file = DATA / "context_results.json"  # scores per variant, so a crash loses at most one
    done = json.loads(done_file.read_text(encoding="utf-8")) if done_file.exists() else {}
    scorer = Scorer(args.model)
    scorer.score("预热", ["你好", "世界"])
    for name, ctx_of in variants.items():
        if name in done:
            for x, sc in zip(saved, done[name]["scores"]):
                x[name] = sc
            print(f"  {name}: from {done_file.name}; reading a new context {done[name]['ms']}", flush=True)
            continue
        ms = []
        for n, x in enumerate(saved):
            texts_ = [c for c, _ in x["own"]] + list(x.get("extra", []))
            if not texts_:
                x[name] = {}
                continue
            ctx = ctx_of(x)
            scorer.prefixes.clear()
            torch.cuda.synchronize()
            t = time.perf_counter()
            scorer.prefix(ctx)  # read once (as after a commit); the candidates reuse it
            torch.cuda.synchronize()
            ms.append((time.perf_counter() - t) * 1000)
            x[name] = dict(zip(texts_, scorer.score(ctx, texts_)))
        timing = f"median {statistics.median(ms):.1f} ms, p95 {sorted(ms)[int(len(ms) * .95)]:.1f} ms"
        print(f"  {name}: reading a new context {timing}", flush=True)
        done[name] = {"ms": timing, "scores": [x[name] for x in saved]}
        done_file.write_text(json.dumps(done, ensure_ascii=False), encoding="utf-8")

    def ranked(x, name, beta):
        lm = x[name]
        own = [(lm[c] - beta * math.log1p(r), c) for c, r in x["own"]]
        gen = sorted(((lm[c] - beta * math.log1p(10) - 2, c) for c in x.get("extra", []) if c in lm), reverse=True)[:2]
        return [c for _, c in sorted(own + gen, reverse=True)] + [c for c in x["rime"] if c not in lm]

    def acc(sub, name, beta, k):
        return sum(x["target"] in ranked(x, name, beta)[:k] for x in sub) / len(sub) if sub else float("nan")

    kinds = {"hard": 1, "general": 1, "long": 3}
    weights = {"general": 0.976, "hard": 0.009, "long": 0.015}
    print("\ntest half (odd ids): hard / general first choice correct, long: correct in the first 3"
          "  (beta chosen on even ids)")
    print(f"{'context':28s}{'beta':>6s}{'hard':>9s}{'general':>9s}{'long':>9s}")
    for name in variants:
        dev = lambda k: [x for x in saved if x["kind"] == k and x["id"] % 2 == 0]
        beta = max(BETAS, key=lambda b: sum(w * acc(dev(k), name, b, kinds[k]) for k, w in weights.items()))
        cells = [acc([x for x in saved if x["kind"] == k and x["id"] % 2], name, beta, kinds[k]) for k in kinds]
        print(f"{name:28s}{beta:6g}" + "".join(f"{c:9.1%}" for c in cells))


if __name__ == "__main__":
    main()
