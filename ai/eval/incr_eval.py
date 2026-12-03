"""Incremental generation (server/generator.py Lattice) on the items of gen_eval.py, typed one letter
at a time as the IME sends them (from generate_min_len letters on).

usage: incr_eval.py [--beam 4] [--min-len 4] [--limit N] [--saved gen_results_8105.jsonl]

Per key: the time before the reply (update the lattice to the new input, may run hypotheses that a
new position needs) and after it (run the newest position's hypotheses, while waiting for the next
key). Accuracy as in gen_eval.py: the generated texts sorted together with Rime's candidates (up to
2, penalty 2), against the full-input beam search results saved by gen_eval.py.
Check: a hypothesis's incremental score equals the log-prob of its tokens in one plain forward pass.
"""

import argparse
import json
import math
import random
import statistics
import sys
import time
from pathlib import Path

import torch

EVAL = Path(__file__).resolve().parent
DATA = EVAL.parent / "data"
sys.path.insert(0, str(EVAL.parent / "server"))
from generator import Generator, Lattice  # noqa: E402
from scorer import Scorer  # noqa: E402

BETA, GEN_RANK, PENALTY, SHOW = 3.0, 10, 2.0, 2


def shown(x, extra, lm):
    own = [(lm[c] - BETA * math.log1p(r), 1, c) for c, r in x["own"]]
    gen = sorted(((lm[c] - BETA * math.log1p(GEN_RANK) - PENALTY, 0, c) for c in extra), reverse=True)[:SHOW]
    joint = [c for _, _, c in sorted(own + gen, reverse=True)]
    return joint + [c for c in x["rime"] if c not in joint]


@torch.inference_mode()
def plain_logprob(scorer: Scorer, ctx: str, toks: tuple[int, ...]) -> float:
    pre = scorer.ids(ctx or "\n")
    x = torch.tensor([pre + list(toks)], device=scorer.device)
    lp = torch.log_softmax(scorer.model(input_ids=x).logits[0, len(pre) - 1:-1].float(), -1)
    return lp.gather(-1, torch.tensor(toks, device=scorer.device)[:, None]).sum().item()


def pct(xs, q):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(len(xs) * q))]


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("model", nargs="?", default=str(EVAL.parent / "models/Qwen3-1.7B-Base"))
    p.add_argument("--beam", type=int, default=4)
    p.add_argument("--min-len", type=int, default=4)
    p.add_argument("--limit", type=int, default=0)
    p.add_argument("--saved", default="gen_results_8105.jsonl", help="gen_eval.py results in data/")
    args = p.parse_args()

    items = [json.loads(l) for l in (DATA / args.saved).open(encoding="utf-8")]
    if args.limit:
        items = random.Random(0).sample(items, min(args.limit, len(items)))
    scorer = Scorer(args.model)
    gen = Generator(scorer)
    Lattice(gen, "预热", args.beam).update("nihaoshijie")

    reply, after, first, worst, checks, fwd_in_reply = [], [], [], [], [], []
    for n, x in enumerate(items):
        scorer.prefixes.clear()
        s, lat, item_worst = x["py"], None, 0.0
        for k in range(min(args.min_len, len(s)), len(s) + 1):
            torch.cuda.synchronize()
            t = time.perf_counter()
            if lat is None:
                lat = Lattice(gen, x["ctx"], args.beam)
            f0 = lat.forward_ms
            lat.update(s[:k])
            res = lat.results()
            torch.cuda.synchronize()
            t1 = time.perf_counter()
            if k > min(args.min_len, len(s)):
                fwd_in_reply.append(lat.forward_ms - f0)
            lat.pending()
            torch.cuda.synchronize()
            t2 = time.perf_counter()
            ms = (t1 - t) * 1000
            (first if k == min(args.min_len, len(s)) else reply).append(ms)
            after.append((t2 - t1) * 1000)
            item_worst = max(item_worst, ms)
        worst.append(item_worst)
        x["igen"] = res
        if n < 30 and lat.at[-1]:
            h = max(lat.at[-1], key=lambda h: h.score)
            checks.append(abs(h.score - plain_logprob(scorer, x["ctx"], h.toks)))
        own = {c for c, _ in x["own"]}
        x["iextra"] = [g for g, _ in res if g not in own]
        new = [g for g in x["iextra"] if g not in x["lm"]]
        if new:
            x["lm"].update(zip(new, scorer.score(x["ctx"], new)))
        if n % 500 == 0:
            print(f"  {n}/{len(items)}", flush=True)

    print(f"\ncheck: |incremental score - plain forward| over {len(checks)} items: "
          f"median {statistics.median(checks):.3f}, max {max(checks):.3f}")
    print(f"keys after the first that ran the model before replying: "
          f"{sum(f > 0 for f in fwd_in_reply)} of {len(fwd_in_reply)}")
    test = [x for x in items if x["id"] % 2]
    print(f"\ntest (odd ids); beam {args.beam} per position; first / first 2 / first 3 / first 5 correct")
    for kind in ("hard", "general", "long"):
        sub = [x for x in test if x["kind"] == kind]
        row = lambda f: " / ".join(f"{sum(x['target'] in f(x)[:k] for x in sub) / len(sub):.1%}" for k in (1, 2, 3, 5))
        print(f"  {kind:8s} n={len(sub):4d}")
        print(f"    no generation         {row(lambda x: shown(x, [], x['lm']))}")
        print(f"    full-input search     {row(lambda x: shown(x, x['extra'], x['lm']))}")
        print(f"    incremental           {row(lambda x: shown(x, x['iextra'], x['lm']))}")
        print(f"    generated best: full {sum(bool(x['gen']) and x['gen'][0][0] == x['target'] for x in sub) / len(sub):.1%}, "
              f"incremental {sum(bool(x['igen']) and x['igen'][0][0] == x['target'] for x in sub) / len(sub):.1%}")
    print("\nms per key            median    p95    max")
    for label, xs in (("before reply", reply), ("first key (new)", first), ("after reply", after),
                      ("worst per input", worst)):
        print(f"  {label:18s} {statistics.median(xs):7.1f} {pct(xs, .95):6.1f} {max(xs):6.1f}")


if __name__ == "__main__":
    main()
