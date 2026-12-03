"""Can the LM generate candidates directly from the pinyin (instead of only reordering Rime's)?

usage: gen_eval.py [model dir] [--beam 4] [--total 32] [--only SET] [--ids even|odd] [--out FILE] [--saved]

Pinyin-constrained beam search (server/generator.py). Compared on the same items with
  Rime alone              Rime's first candidate
  rerank                  the current layer: LM - beta*log(1+rank) over Rime's covering candidates
  generate                the beam's best
  rerank + generated      Rime's covering candidates and the generated ones together; a generated
                          candidate Rime did not offer pays a penalty (chosen on even ids)
Sets: clean hard / general (short, from eval.jsonl) and "long": 3-5 consecutive commits from the
typing history joined into 5-12 characters, with the text before them as context.
"""

import argparse
import json
import os
import math
import random
import statistics
import subprocess
import sys
import time
from pathlib import Path

import torch
from pypinyin import lazy_pinyin

EVAL = Path(__file__).resolve().parent
DATA = EVAL.parent / "data"
sys.path.insert(0, str(EVAL.parent / "server"))
from generator import HAN, Generator, readings  # noqa: E402
from scorer import Scorer  # noqa: E402

BETA = 3.0


def long_items(n: int) -> list[dict]:
    lines = (DATA / "user_history.txt").read_text(encoding="utf-8").splitlines()
    texts = [t for t in ("".join(l.split()) for l in reversed(lines)) if HAN.match(t)]
    rng = random.Random(0)
    out = []
    for _ in range(n * 20):
        i, m = rng.randrange(1, len(texts) - 5), rng.randint(3, 5)
        target = "".join(texts[i:i + m])
        if 5 <= len(target) <= 12:
            ctx = "".join(texts[max(0, i - 20):i])[-32:]
            out.append({"kind": "long", "ctx": ctx, "target": target, "py": "".join(lazy_pinyin(target))})
        if len(out) == n:
            break
    for j, x in enumerate(out):
        x["id"] = j
    return out


def rime(inputs: list[str]) -> dict[str, list[str]]:
    out = subprocess.run([str(EVAL / "rime_topk"), str(EVAL / "rime_user"), "rime_ice", "10"],
                         input="\n".join(inputs) + "\n", capture_output=True, text=True, check=True,
                         env=dict(os.environ, AIPINYIN_SOCKET="/nonexistent.sock")).stdout
    return {f[0]: f[1:] for f in (l.split("\t") for l in out.splitlines())}


def covers(cand: str, s: str) -> bool:
    """Can cand be read as exactly the letters of s?"""
    if not HAN.match(cand):
        return False
    ends = {0}
    for ch in cand:
        ends = {e + len(r) for e in ends for r in readings(ch) if s.startswith(r, e)}
        if not ends:
            return False
    return len(s) in ends


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("model", nargs="?", default=str(EVAL.parent / "models/Qwen3-1.7B-Base"))
    p.add_argument("--beam", type=int, default=4, help="hypotheses kept per position in the pinyin")
    p.add_argument("--total", type=int, default=32, help="hypotheses kept in all")
    p.add_argument("--limit", type=int, default=0)
    p.add_argument("--only", choices=["hard", "general", "long"], help="one set only")
    p.add_argument("--ids", choices=["even", "odd", "all"], default="all", help="even = tuning half")
    p.add_argument("--out", default="gen_results.jsonl", help="results file in data/")
    p.add_argument("--saved", action="store_true", help="analyse the results file from an earlier run")
    args = p.parse_args()
    sets = {"clean hard": "hard", "clean general": "general", "long (5-12 chars)": "long"}
    saved = DATA / args.out

    if args.saved:
        items = [json.loads(l) for l in saved.open(encoding="utf-8")]
    else:
        items = [json.loads(l) for l in (DATA / "eval.jsonl").open(encoding="utf-8")] + long_items(600)
        items = [x for x in items if (not args.only or x["kind"] == args.only)
                 and (args.ids == "all" or x["id"] % 2 == (args.ids == "odd"))]
        if args.limit:
            items = random.Random(0).sample(items, min(args.limit, len(items)))
        top = rime(sorted({x["py"] for x in items}))

        scorer = Scorer(args.model)
        t = time.perf_counter()
        gen = Generator(scorer, args.beam, args.total)
        print(f"token table: {sum(map(len, gen.table.values()))} entries, {len(gen.table)} pinyin strings, "
              f"built in {time.perf_counter() - t:.1f}s", flush=True)
        gen.generate("预热", "nihao")

        for n, x in enumerate(items):
            scorer.prefixes.clear()
            torch.cuda.synchronize()
            t = time.perf_counter()
            x["gen"] = gen.generate(x["ctx"], x["py"])
            torch.cuda.synchronize()
            x["ms"] = (time.perf_counter() - t) * 1000
            x["rime"] = top.get(x["py"], [])
            own = [(c, r) for r, c in enumerate(x["rime"]) if covers(c, x["py"])]
            extra = [g for g, _ in x["gen"] if g not in {c for c, _ in own}]
            x["own"], x["extra"] = own, extra
            texts = [c for c, _ in own] + extra
            x["lm"] = dict(zip(texts, scorer.score(x["ctx"], texts))) if texts else {}
            x["lm_target"] = scorer.score(x["ctx"], [x["target"]])[0]  # diagnostics only
            if n % 500 == 0:
                print(f"  {n}/{len(items)}", flush=True)
        with saved.open("w", encoding="utf-8") as f:
            for x in items:
                f.write(json.dumps(x, ensure_ascii=False) + "\n")
    lat = [x["ms"] for x in items]

    def pick(x, gamma):
        best, bs = (x["rime"][:1] or [None])[0], -math.inf
        for c, r in x["own"]:
            s = x["lm"][c] - BETA * math.log1p(r)
            if s > bs:
                best, bs = c, s
        for c in x["extra"]:
            s = x["lm"][c] - BETA * math.log1p(10) - gamma
            if s > bs:
                best, bs = c, s
        return best

    def acc(sub, f):
        return sum(f(x) for x in sub) / len(sub) if sub else float("nan")

    def search_error(x):
        """The beam's best scores below the target under the same (canonical tokenization) LM score."""
        gens = [g for g, _ in x["gen"]]
        if x["target"] in gens[:1]:
            return False
        best = x["lm"].get(gens[0], -math.inf) if gens else -math.inf
        return x["lm_target"] > best

    dev = [x for x in items if x["id"] % 2 == 0]
    test = [x for x in items if x["id"] % 2] or dev
    gammas = [0, 2, 4, 6, 8, 12, math.inf]
    weights = {"general": 0.976, "hard": 0.009, "long": 0.015}
    g_best = max(gammas, key=lambda g: sum(w * acc([x for x in dev if x["kind"] == k], lambda x: pick(x, g) == x["target"])
                                           for k, w in weights.items() if any(x["kind"] == k for x in dev)))
    rows = {
        "Rime alone": lambda x: x["rime"][:1] == [x["target"]],
        "rerank (current)": lambda x: pick(x, math.inf) == x["target"],
        "generate, best": lambda x: bool(x["gen"]) and x["gen"][0][0] == x["target"],
        "generate, in top 8": lambda x: x["target"] in [g for g, _ in x["gen"]],
        "Rime, in top 10": lambda x: x["target"] in x["rime"],
        f"rerank + generated (penalty {g_best:g})": lambda x: pick(x, g_best) == x["target"],
        "  search error (generate, best)": lambda x: "lm_target" in x and search_error(x),
    }
    def shown(x, n, g):
        """The list on screen (as the layer shows it): Rime's covering candidates and the best n
        generated ones Rime did not offer (scored as if ranked 10th, minus penalty g) sorted
        together by score, then Rime's other candidates."""
        own = [(x["lm"][c] - BETA * math.log1p(r), 1, c) for c, r in x["own"]]
        gen = sorted(((x["lm"][c] - BETA * math.log1p(10) - g, 0, c) for c in x["extra"]), reverse=True)[:n]
        joint = [c for _, _, c in sorted(own + gen, reverse=True)]
        return joint + [c for c in x["rime"] if c not in joint]

    def weighted(sub, f):
        return sum(w * acc([x for x in sub if x["kind"] == k], f) for k, w in weights.items()
                   if any(x["kind"] == k for x in sub))

    def top(k, n, g):
        return lambda x: x["target"] in shown(x, n, g)[:k]

    print("\nshown together with Rime's candidates (penalty tuned on even ids: weighted first + first two + "
          "first three); correct within the first 1 / 2 / 3 / 5")
    print(f"{'':34s}" + "".join(f"{k:>32s}" for k in sets))
    def cell(kind, n, g):
        sub = [x for x in test if x["kind"] == kind]
        return " / ".join(f"{acc(sub, top(k, n, g)):.1%}" for k in (1, 2, 3, 5))

    for n in (0, 1, 2, 3):
        g = max((0, 2, 4, 6, 8, 12), key=lambda g: sum(weighted(dev, top(k, n, g)) for k in (1, 2, 3))) if n else 0
        label = f"generated: up to {n}" + (f", penalty {g:g}" if n else "")
        print(f"{label:34s}" + "".join(f"{cell(v, n, g):>32s}" for v in sets.values()))

    half = "test (odd ids)" if test is not dev else "tuning half (even ids)"
    print(f"\n{half}, first candidate correct; beam {args.beam} per position, {args.total} in all")
    print(f"{'':34s}" + "".join(f"{k:>20s}" for k in sets))
    for label, f in rows.items():
        print(f"{label:34s}" + "".join(f"{acc([x for x in test if x['kind'] == v], f):20.1%}" for v in sets.values()))
    for v in sets.values():
        ls = sorted(l for l, x in zip(lat, items) if x["kind"] == v)
        if ls:
            print(f"generation time, {v:8s}: median {statistics.median(ls):.0f} ms, p95 {ls[int(len(ls) * .95)]:.0f} ms")


if __name__ == "__main__":
    main()
