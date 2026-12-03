"""Typo evaluation sets from the old fcitx5 pinyin typing history.

Input : ai/data/user_history.txt (see build_dataset.py), ai/data/eval.jsonl
Output: ai/data/typo_real.jsonl   real typos: a commit immediately replaced by a different text whose
                                   pinyin is 1-2 letters away (the first one's pinyin ~ the keys typed)
        ai/data/typo_synth.jsonl  general items with one injected typo, typo kinds weighted as observed
        each line: {"id", "ctx", "py" (typed, with the typo), "target", "clean_py", "kind"}
Prints only counts (no text).
"""

import json
import random
import re
from collections import Counter
from pathlib import Path

from pypinyin import Style, lazy_pinyin

DATA = Path(__file__).resolve().parent.parent / "data"
CTX_CHARS = 32
HAN = re.compile(r"^[\u4e00-\u9fff]+$")
ROWS = ["qwertyuiop", "asdfghjkl", "zxcvbnm"]
CONFUSIONS = {("z", "zh"), ("c", "ch"), ("s", "sh"), ("n", "l"), ("l", "n"), ("f", "h"), ("h", "f"), ("r", "l"), ("l", "r")}


def neighbours() -> dict[str, set[str]]:
    nb: dict[str, set[str]] = {c: set() for r in ROWS for c in r}
    for r, row in enumerate(ROWS):
        for i, c in enumerate(row):
            nb[c] |= {row[j] for j in (i - 1, i + 1) if 0 <= j < len(row)}
            for rr, offs in ((r - 1, (0, 1)), (r + 1, (-1, 0))):
                if 0 <= rr < len(ROWS):
                    nb[c] |= {ROWS[rr][i + o] for o in offs if 0 <= i + o < len(ROWS[rr])}
    return nb


NB = neighbours()


def osa(a: str, b: str) -> int:
    """Optimal string alignment distance (Levenshtein + adjacent transposition)."""
    d = [[0] * (len(b) + 1) for _ in range(len(a) + 1)]
    for i in range(len(a) + 1):
        d[i][0] = i
    for j in range(len(b) + 1):
        d[0][j] = j
    for i in range(1, len(a) + 1):
        for j in range(1, len(b) + 1):
            d[i][j] = min(d[i - 1][j] + 1, d[i][j - 1] + 1, d[i - 1][j - 1] + (a[i - 1] != b[j - 1]))
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                d[i][j] = min(d[i][j], d[i - 2][j - 2] + 1)
    return d[-1][-1]


def kind(typed: str, right: str) -> str:
    """Name the single edit that turns the correct pinyin into what was typed."""
    if osa(typed, right) != 1:
        return "two edits"
    if len(typed) == len(right):
        diff = [i for i in range(len(typed)) if typed[i] != right[i]]
        if len(diff) == 2:
            return "swapped letters"
        i = diff[0]
        if (right[i], typed[i]) in CONFUSIONS:
            return f"confusion {right[i]}->{typed[i]}"
        return "adjacent key" if typed[i] in NB.get(right[i], ()) else "other key"
    if len(typed) == len(right) + 1:  # an extra letter
        i = next((k for k in range(len(right)) if typed[k] != right[k]), len(right))
        x = typed[i]
        if x == "h" and i > 0 and typed[i - 1] in "zcs":
            return f"confusion {typed[i - 1]}->{typed[i - 1]}h"
        if x == "g" and i > 0 and typed[i - 1] == "n":
            return "confusion n->ng"
        if (i > 0 and typed[i - 1] == x) or (i + 1 < len(typed) and typed[i + 1] == x):
            return "doubled letter"
        near = (i > 0 and x in NB.get(typed[i - 1], ())) or (i + 1 < len(typed) and x in NB.get(typed[i + 1], ()))
        return "extra adjacent key" if near else "extra letter"
    i = next((k for k in range(len(typed)) if typed[k] != right[k]), len(typed))  # a missing letter
    x = right[i]
    if x == "h" and i > 0 and right[i - 1] in "zcs":
        return f"confusion {right[i - 1]}h->{right[i - 1]}"
    if x == "g" and i > 0 and right[i - 1] == "n":
        return "confusion ng->n"
    return "missing letter"


def inject(py: str, k: str, rng: random.Random) -> str | None:
    """Apply one typo of kind k to a correct pinyin string."""
    n = len(py)
    if k == "adjacent key":
        i = rng.randrange(n)
        return py[:i] + rng.choice(sorted(NB[py[i]])) + py[i + 1:]
    if k == "swapped letters":
        i = rng.randrange(n - 1)
        return None if py[i] == py[i + 1] else py[:i] + py[i + 1] + py[i] + py[i + 2:]
    if k == "missing letter":
        i = rng.randrange(n)
        return py[:i] + py[i + 1:]
    if k in ("doubled letter", "extra adjacent key"):
        i = rng.randrange(n)
        x = py[i] if k == "doubled letter" else rng.choice(sorted(NB[py[i]]))
        return py[:i + 1] + x + py[i + 1:]
    return None


def main() -> None:
    lines = (DATA / "user_history.txt").read_text(encoding="utf-8").splitlines()
    texts = [t for t in ("".join(l.split()) for l in reversed(lines)) if HAN.match(t)]
    pys = ["".join(lazy_pinyin(t, style=Style.NORMAL)) for t in texts]

    real, clean = [], ""
    i = 0
    while i < len(texts):
        j = i + 1
        if (j < len(texts) and texts[i] != texts[j] and pys[i] != pys[j]
                and min(len(pys[i]), len(pys[j])) >= 4 and 1 <= osa(pys[i], pys[j]) <= 2):
            real.append({"ctx": clean[-CTX_CHARS:], "py": pys[i], "target": texts[j], "clean_py": pys[j],
                         "kind": kind(pys[i], pys[j]), "source": "real"})
            clean += texts[j]  # the mistyped commit was deleted
            i = j + 1
            continue
        clean += texts[i]
        i += 1

    kinds = Counter(x["kind"] for x in real)
    print(f"real typo pairs: {len(real)}")
    for k, n in kinds.most_common():
        print(f"  {n:4d}  {k}")

    # synthetic: inject keyboard typos into general items, weighted like the real ones
    weights = {k: kinds.get(k, 0) + 1 for k in
               ("adjacent key", "swapped letters", "missing letter", "doubled letter", "extra adjacent key")}
    rng = random.Random(0)
    general = [json.loads(l) for l in (DATA / "eval.jsonl").open(encoding="utf-8")]
    general = [x for x in general if x["kind"] == "general" and len(x["py"]) >= 4]
    synth = []
    for x in general:
        k = rng.choices(list(weights), list(weights.values()))[0]
        typed = inject(x["py"], k, rng)
        if typed and typed != x["py"]:
            synth.append({"ctx": x["ctx"], "py": typed, "target": x["target"], "clean_py": x["py"], "kind": k,
                          "source": "synthetic"})
    print(f"synthetic typos: {len(synth)}  {dict(Counter(x['kind'] for x in synth))}")

    for name, items in (("typo_real", real), ("typo_synth", synth)):
        with (DATA / f"{name}.jsonl").open("w", encoding="utf-8") as f:
            for n, x in enumerate(items):
                f.write(json.dumps({"id": n, **x}, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
