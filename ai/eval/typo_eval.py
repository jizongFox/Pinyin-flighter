"""Compare typo-correction settings on real typos, synthetic typos and clean input.

usage: typo_eval.py <socket of a running aipinyin_server> [variant ...]

Each variant appends Rime patch lines to the installed rime_ice.custom.yaml in a private copy of
eval/rime_ai (no user data), then runs every item as "context \t pinyin" with the AI layer off
(no server) and on. Reports: first candidate correct, target within the first 5.
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

EVAL = Path(__file__).resolve().parent
DATA = EVAL.parent / "data"

A = ["translator/enable_correction: true"]
B = ["speller/algebra/+:",  # rime-ice's commented-out transposition rules
     "  - derive/([qjx])ia$/$1ai/",
     "  - derive/([wrtypsdfghklzcbnm])an$/$1na/",
     "  - derive/([wrpsdfghklzcbnm])en$/$1ne/",
     "  - derive/([qypjlxbnm])in$/$1ni/",
     "  - derive/([qrtysdghjklzxc])un$/$1nu/",
     "  - derive/([qtpdjlxbnm])ian$/$1ain/"]
C_RULES = ["  - derive/^([zcs])h/$1/",          # zh ch sh typed as z c s
           "  - derive/^([zcs])([^h])/$1h$2/",  # z c s typed as zh ch sh
           "  - derive/([aei])ng$/$1n/",        # -ng typed as -n
           "  - derive/([aei])n$/$1ng/"]        # -n typed as -ng
C = ["speller/algebra/+:"] + C_RULES
VARIANTS = {
    "base": [],
    "A": A,
    "B": B,
    "C": C,
    "A+B": A + B,
    "A+B+C": A + B + C_RULES,
}


def make_dir(name: str, lines: list[str]) -> Path:
    src, dst = EVAL / "rime_ai", EVAL / f"rime_typo_{name}"
    shutil.rmtree(dst, ignore_errors=True)
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("*.userdb", "build", "*.gram"))
    os.link(next(src.glob("*.gram")), dst / next(src.glob("*.gram")).name)
    with (dst / "rime_ice.custom.yaml").open("a", encoding="utf-8") as f:
        for l in lines:
            f.write("  " + l + "\n")
    return dst


def run(user_dir: Path, items: list[dict], sock: str) -> list[list[str]]:
    env = dict(os.environ, AIPINYIN_SOCKET=sock)
    lines = "".join(f"{x['ctx']}\t{x['py']}\n" for x in items)
    out = subprocess.run([str(EVAL / "rime_topk"), str(user_dir), "rime_ice", "5"], input=lines,
                         capture_output=True, text=True, check=True, env=env).stdout
    return [l.split("\t")[1:] for l in out.splitlines()]


def main() -> None:
    sock = sys.argv[1]
    names = sys.argv[2:] or list(VARIANTS)
    load = lambda f: [json.loads(l) for l in (DATA / f).open(encoding="utf-8")]
    real = load("typo_real.jsonl")
    sets = {
        "real typo, 1 edit": [x for x in real if x["kind"] != "two edits"],
        "real typo, 2 edits": [x for x in real if x["kind"] == "two edits"],
        "synthetic typo": load("typo_synth.jsonl"),
        "clean hard": [x for x in load("eval.jsonl") if x["id"] % 2 and x["kind"] == "hard"],
        "clean general": [x for x in load("eval.jsonl") if x["id"] % 2 and x["kind"] == "general"],
    }
    allitems = [x for s in sets.values() for x in s]
    print(f"{'variant':8s} {'AI':3s} " + " ".join(f"{k:>20s}" for k in sets) + "      (top1 / top5)")
    results = {}
    for name in names:
        d = make_dir(name, VARIANTS[name])
        for ai, s in (("off", "/nonexistent.sock"), ("on", sock)):
            got = run(d, allitems, s)
            i, row = 0, []
            for k, items in sets.items():
                g = got[i:i + len(items)]
                i += len(items)
                top1 = sum(c[:1] == [x["target"]] for x, c in zip(items, g)) / len(items)
                top5 = sum(x["target"] in c[:5] for x, c in zip(items, g)) / len(items)
                row.append(f"{top1:6.1%} / {top5:6.1%}")
                results[(name, ai, k)] = (top1, top5)
            print(f"{name:8s} {ai:3s} " + " ".join(f"{r:>20s}" for r in row), flush=True)
    print("n per set: " + ", ".join(f"{k} {len(v)}" for k, v in sets.items()))


if __name__ == "__main__":
    main()
