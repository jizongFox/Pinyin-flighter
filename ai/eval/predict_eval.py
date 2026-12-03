"""Next-word prediction ("联想"): after a commit, before any key, can the LM offer what comes next?

usage: predict_eval.py [model dir] [--k 5]

Items: the general set of eval.jsonl (a commit from the typing history and the text before it).
Candidates: the LM's most likely next tokens after the context (standard simplified characters
only), alone or followed by a second token. A candidate hits when it is the whole next commit
("exact") or its beginning ("prefix": pick it, then type the rest). Keystrokes saved: the pinyin
letters of the longest hitting candidate in the first k, minus one key to pick it.
"""

import argparse
import itertools
import json
import statistics
import sys
import time
from pathlib import Path

import torch
from transformers import DynamicCache

EVAL = Path(__file__).resolve().parent
DATA = EVAL.parent / "data"
sys.path.insert(0, str(EVAL.parent / "server"))
from generator import Generator  # noqa: E402
from scorer import Scorer  # noqa: E402


@torch.inference_mode()
def predict(scorer: Scorer, han: torch.Tensor, ctx: str, first: int, second: int) -> list[tuple[str, float]]:
    """Single tokens (the best `first`), and each of the best `second` followed by its best 3."""
    kv, lp, _ = scorer.prefix(ctx)
    lp1 = lp[han]
    top1 = lp1.topk(first)
    ids1, s1 = han[top1.indices].tolist(), top1.values.tolist()
    out = [(scorer.tok.decode([t]), s) for t, s in zip(ids1, s1)]
    if second:
        n = min(second, len(ids1))
        cache = DynamicCache(ddp_cache_data=[(k.expand(n, -1, -1, -1), v.expand(n, -1, -1, -1)) for k, v in kv],
                             config=scorer.model.config)
        x = torch.tensor([[t] for t in ids1[:n]], device=scorer.device)
        lp2 = torch.log_softmax(scorer.model(input_ids=x, cache=cache).logits[:, -1].float(), -1)[:, han]
        top2 = lp2.topk(3)
        for i in range(n):
            for t, s in zip(han[top2.indices[i]].tolist(), top2.values[i].tolist()):
                out.append((scorer.tok.decode([ids1[i], t]), s1[i] + s))
    seen, uniq = set(), []
    for text, s in sorted(out, key=lambda c: -c[1]):
        if text not in seen:
            seen.add(text)
            uniq.append((text, s))
    return uniq


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("model", nargs="?", default=str(EVAL.parent / "models/Qwen3-1.7B-Base"))
    p.add_argument("--k", type=int, default=5)
    args = p.parse_args()

    items = [json.loads(l) for l in (DATA / "eval.jsonl").open(encoding="utf-8")]
    items = [x for x in items if x["kind"] == "general" and x["ctx"]]
    scorer = Scorer(args.model)
    gen = Generator(scorer)
    han = torch.tensor(sorted(set(itertools.chain(*gen.table.values()))), device=scorer.device)
    predict(scorer, han, "预热", 10, 5)

    variants = {"single tokens": (10, 0), "single + two-token": (10, 5)}
    res = {v: [] for v in variants}
    ms = []
    for x in items:
        for v, (a, b) in variants.items():
            scorer.prefixes.clear()  # a new context after every commit
            torch.cuda.synchronize()
            t = time.perf_counter()
            res[v].append(predict(scorer, han, x["ctx"], a, b))
            torch.cuda.synchronize()
            if v == "single + two-token":
                ms.append((time.perf_counter() - t) * 1000)

    test = [i for i, x in enumerate(items) if x["id"] % 2]
    letters = sum(len(x["py"]) for x in (items[i] for i in test))
    print(f"general set, test half: {len(test)} commits (median {statistics.median(len(items[i]['target']) for i in test)} "
          f"chars), {letters} pinyin letters")
    print(f"{'':22s}{'exact@1':>9s}{'exact@k':>9s}{'prefix2+@k':>12s}{'prefix@k':>10s}{'keys saved':>12s}   (k={args.k})")
    for v in variants:
        e1 = ek = p2 = p1 = saved = 0
        for i in test:
            x, cands = items[i], [c for c, _ in res[v][i][:args.k]]
            e1 += cands[:1] == [x["target"]]
            ek += x["target"] in cands
            hits = [c for c in cands if x["target"].startswith(c)]
            p1 += bool(hits)
            p2 += any(len(c) >= 2 for c in hits)
            if hits:
                n = max(map(len, hits))
                saved += max(0, sum(map(len, x["syl"][:n])) - 1)
        m = len(test)
        print(f"{v:22s}{e1 / m:9.1%}{ek / m:9.1%}{p2 / m:12.1%}{p1 / m:10.1%}{saved / letters:12.1%}")
    print(f"time per prediction (new context, single + two-token): median {statistics.median(ms):.0f} ms, "
          f"p95 {sorted(ms)[int(len(ms) * .95)]:.0f} ms")


if __name__ == "__main__":
    main()
