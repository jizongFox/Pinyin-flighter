"""Build an evaluation set from the old fcitx5 pinyin typing history.

Input : ai/data/user_history.txt  (dump of ~/.local/share/fcitx5/pinyin/user.history,
        one commit per line, words separated by spaces, newest first)
Output: ai/data/eval.jsonl, one item per line:
        {"id", "kind": "hard"|"general", "ctx", "py", "syl", "target", "wrong"?}

- "hard": a run of consecutive commits with the same pinyin but different text. The user
  committed a wrong homophone, deleted it and retyped; the last one is the target.
- "general": random other commits.
- ctx: up to CTX_CHARS of preceding text, with the deleted wrong commits removed.
"""

import json
import random
import re
from pathlib import Path

from pypinyin import Style, lazy_pinyin

DATA = Path(__file__).resolve().parent.parent / "data"
CTX_CHARS = 32
N_GENERAL = 2000
SEED = 0
HAN = re.compile(r"^[\u4e00-\u9fff]+$")


def main() -> None:
    lines = (DATA / "user_history.txt").read_text(encoding="utf-8").splitlines()
    texts = ["".join(l.split()) for l in reversed(lines)]  # chronological
    texts = [t for t in texts if HAN.match(t)]
    sylls = [lazy_pinyin(t, style=Style.NORMAL) for t in texts]

    hard, general = [], []
    clean = ""  # text stream without the deleted commits
    i = 0
    while i < len(texts):
        j = i
        while j + 1 < len(texts) and sylls[j + 1] == sylls[i] and texts[j + 1] != texts[j]:
            j += 1
        item = {"ctx": clean[-CTX_CHARS:], "py": "".join(sylls[j]), "syl": sylls[j], "target": texts[j]}
        if j > i:
            hard.append({"kind": "hard", **item, "wrong": texts[i]})
        else:
            general.append({"kind": "general", **item})
        clean += texts[j]
        i = j + 1

    random.Random(SEED).shuffle(general)
    out = hard + general[:N_GENERAL]
    for n, x in enumerate(out):
        x["id"] = n
    with (DATA / "eval.jsonl").open("w", encoding="utf-8") as f:
        for x in out:
            f.write(json.dumps(x, ensure_ascii=False) + "\n")
    print(f"commits={len(texts)} hard={len(hard)} general_sampled={min(N_GENERAL, len(general))}/{len(general)}")


if __name__ == "__main__":
    main()
