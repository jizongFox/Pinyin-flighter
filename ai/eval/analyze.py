"""Post-hoc decision rules on saved LM scores (no GPU needed).

usage: analyze.py <results_*.jsonl> [...]

Rules (all tuned on even ids, reported on odd ids):
  prior : argmax  lm - beta * log(1 + rime_rank)
  gate  : keep Rime's first candidate unless the LM prefers another covering candidate
          by more than tau nats (then take the LM's favourite under the prior rule)
"""

import json
import math
import sys

BETAS = [0, 0.5, 1, 1.5, 2, 3, 4, 6]
TAUS = [0, 0.5, 1, 1.5, 2, 3, 4, 5, 6, 8]


def prior_pick(x, beta):
    i = max(range(len(x["cands"])), key=lambda i: x["lm"][i] - beta * math.log1p(x["cands"][i][1]))
    return i


def pick(x, beta, tau):
    first = x["rime"][0] if x["rime"] else ""
    if not x["cands"]:
        return first
    best = prior_pick(x, beta)
    names = [c for c, _ in x["cands"]]
    if first not in names:
        return names[best]
    base = names.index(first)
    return names[best] if x["lm"][best] - x["lm"][base] > tau else first


def acc(items, beta, tau, kind=None):
    sub = [x for x in items if kind is None or x["kind"] == kind]
    return sum(pick(x, beta, tau) == x["target"] for x in sub) / len(sub)


def main():
    for path in sys.argv[1:]:
        items = [json.loads(l) for l in open(path, encoding="utf-8")]
        dev = [x for x in items if x["id"] % 2 == 0]
        test = [x for x in items if x["id"] % 2 == 1]
        print(f"== {path}")
        b0 = max(BETAS, key=lambda b: acc(dev, b, -1e9))
        print(f"  prior only  β={b0:<4} hard {acc(test, b0, -1e9, 'hard'):.1%}  general {acc(test, b0, -1e9, 'general'):.1%}")
        b, t = max(((b, t) for b in BETAS for t in TAUS), key=lambda bt: acc(dev, *bt))
        print(f"  gate        β={b:<4} τ={t:<4} hard {acc(test, b, t, 'hard'):.1%}  general {acc(test, b, t, 'general'):.1%}")
        print("  trade-off (β=%s): τ -> hard / general" % b)
        for t in TAUS:
            print(f"     τ={t:<4} {acc(test, b, t, 'hard'):6.1%} / {acc(test, b, t, 'general'):6.1%}")


if __name__ == "__main__":
    main()
