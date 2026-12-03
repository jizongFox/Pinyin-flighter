"""Does a local LM, given the preceding text, pick Rime's candidates better than Rime alone?

usage: rerank_eval.py <model_dir> [<model_dir> ...]

For each item of ai/data/eval.jsonl:
  1. Rime (installed config, no user data) lists its top K candidates for the pinyin.
  2. Keep candidates whose characters can be read as exactly the typed syllables.
  3. score = log P(candidate | ctx) under the LM  +  beta * -log(1 + Rime rank)
Beta is tuned on the even ids (dev) and reported on the odd ids (test).
"""

import json
import math
import statistics
import subprocess
import sys
import time
from functools import lru_cache
from pathlib import Path

import torch
from pypinyin import Style, pinyin

EVAL = Path(__file__).resolve().parent
DATA = EVAL.parent / "data"
sys.path.insert(0, str(EVAL.parent / "server"))
from scorer import Scorer  # noqa: E402
K = 10
BETAS = [0, 0.5, 1, 1.5, 2, 3, 4, 6]


def rime_candidates(pys: list[str]) -> dict[str, list[str]]:
    out = subprocess.run([str(EVAL / "rime_topk"), str(EVAL / "rime_user"), "rime_ice", str(K)],
                         input="\n".join(pys) + "\n", capture_output=True, text=True, check=True).stdout
    return {f[0]: f[1:] for f in (l.split("\t") for l in out.splitlines())}


@lru_cache(maxsize=None)
def readings(ch: str) -> frozenset[str]:
    return frozenset(pinyin(ch, style=Style.NORMAL, heteronym=True)[0])


def covers(cand: str, syl: list[str]) -> bool:
    return len(cand) == len(syl) and all("\u4e00" <= c <= "\u9fff" and s in readings(c) for c, s in zip(cand, syl))


def evaluate(items: list[dict], scorer: Scorer, use_ctx: bool) -> tuple[dict, list[float]]:
    lat = []
    for x in items:
        if not x["cands"]:
            x["lm"] = []
            continue
        torch.cuda.synchronize()
        t = time.perf_counter()
        x["lm"] = scorer.score(x["ctx"] if use_ctx else "", [c for c, _ in x["cands"]])
        torch.cuda.synchronize()
        lat.append((time.perf_counter() - t) * 1000)

    def pick(x: dict, beta: float) -> str:
        if not x["cands"]:
            return x["rime"][0] if x["rime"] else ""
        best = max(range(len(x["cands"])), key=lambda i: x["lm"][i] - beta * math.log1p(x["cands"][i][1]))
        return x["cands"][best][0]

    def acc(sub: list[dict], beta: float) -> float:
        return sum(pick(x, beta) == x["target"] for x in sub) / len(sub)

    dev = [x for x in items if x["id"] % 2 == 0]
    beta = max(BETAS, key=lambda b: acc(dev, b))
    res = {"beta": beta}
    for kind in ("hard", "general"):
        test = [x for x in items if x["id"] % 2 == 1 and x["kind"] == kind]
        res[kind] = acc(test, beta)
    return res, lat


def main() -> None:
    items = [json.loads(l) for l in (DATA / "eval.jsonl").open(encoding="utf-8")]
    rime = rime_candidates(sorted({x["py"] for x in items}))
    for x in items:
        x["rime"] = rime.get(x["py"], [])
        x["cands"] = [(c, r) for r, c in enumerate(x["rime"]) if covers(c, x["syl"])]

    print(f"{'':28s} {'hard(test)':>10s} {'general(test)':>13s}")
    for kind_label, f in (("Rime 首选", lambda x: x["rime"][:1] == [x["target"]]),
                          (f"上限: 正确答案在前{K}个候选里", lambda x: x["target"] in [c for c, _ in x["cands"]])):
        r = {k: statistics.mean(f(x) for x in items if x["id"] % 2 == 1 and x["kind"] == k) for k in ("hard", "general")}
        print(f"{kind_label:28s} {r['hard']:10.1%} {r['general']:13.1%}")

    for path in sys.argv[1:]:
        scorer = Scorer(path)
        scorer.score("预热", ["一下", "以下"])
        name = Path(path).name
        for use_ctx in (False, True):
            res, lat = evaluate(items, scorer, use_ctx)
            label = f"{name} {'带上文' if use_ctx else '无上文'} β={res['beta']}"
            print(f"{label:28s} {res['hard']:10.1%} {res['general']:13.1%}   "
                  f"延迟 中位 {statistics.median(lat):.1f}ms p95 {sorted(lat)[int(len(lat) * .95)]:.1f}ms")
            if use_ctx:
                with (DATA / f"results_{name}.jsonl").open("w", encoding="utf-8") as f:
                    for x in items:
                        f.write(json.dumps({k: x[k] for k in ("id", "kind", "ctx", "py", "target", "rime", "cands", "lm")},
                                           ensure_ascii=False) + "\n")
        del scorer
        torch.cuda.empty_cache()


if __name__ == "__main__":
    main()
