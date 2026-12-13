"""Tune typo correction from decision logs (exactly the candidates and scores Rime saw).

  tune_correction.py run <rime dir under eval/> <socket> <log dir> <out name> [--skip-ai]
      Runs every item ("context \t pinyin") through the Rime dir with correction penalties 0, so the
      server logs the model score of every real candidate and every correction; saves per item
      Rime's own list and the final decision to ai/data/<out name>.jsonl. --skip-ai reuses the
      decisions already in the log.
  tune_correction.py analyze <out name> [<out name> ...]
      For each penalty setting, recomputes what the Lua filter would show (same rules: own
      candidates reordered only with context; the best correction shown if it ranks within the
      first SHOW, or at #2 when Rime had no full Chinese candidate). Picks the setting on even ids
      by a frequency-weighted score, reports odd ids.
"""

import gzip
import json
import math
import os
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

EVAL = Path(__file__).resolve().parent
DATA = EVAL.parent / "data"
BETA, SHOW, CTX_CHARS = 3.0, 2, 32
PENALTIES = [2, 4, 6, 8, 10, 12, 15, 20]
# Share of commits in the typing history: typos (immediately retyped) are ~1.5%, homophone
# corrections ~0.9%, the rest is ordinary typing.
WEIGHTS = {"real 1 edit": 312, "real 2 edits": 353, "clean hard": 376, "clean general": 43795 - 665 - 376}


def sets() -> dict[str, list[dict]]:
    load = lambda f: [json.loads(l) for l in (DATA / f).open(encoding="utf-8")]
    real = load("typo_real.jsonl")
    return {
        "real 1 edit": [x for x in real if x["kind"] != "two edits"],
        "real 2 edits": [x for x in real if x["kind"] == "two edits"],
        "synthetic": load("typo_synth.jsonl"),
        "clean hard": [x for x in load("eval.jsonl") if x["kind"] == "hard"],
        "clean general": [x for x in load("eval.jsonl") if x["kind"] == "general"],
    }


def rime(user_dir: Path, items: list[dict], sock: str | None) -> list[list[str]]:
    env = dict(os.environ, AIPINYIN_SOCKET=sock or "/nonexistent.sock")
    lines = "".join(f"{x['ctx']}\t{x['py']}\n" for x in items)
    out = subprocess.run([str(EVAL / "rime_topk"), str(user_dir), "rime_ice", "10"], input=lines,
                         capture_output=True, text=True, check=True, env=env).stdout
    return [l.split("\t")[1:] for l in out.splitlines()]


def cmd_run(user_dir: Path, sock: str, log_dir: Path, out_name: str, skip_ai: bool) -> None:
    yaml = user_dir / "aipinyin.yaml"
    text = re.sub(r"correction_penalty(_fuzzy)?: \S+", lambda m: m.group(0).split(":")[0] + ": 0", yaml.read_text())
    yaml.write_text(text)
    groups = sets()
    items = [dict(x, set=k) for k, s in groups.items() for x in s]
    plain = rime(user_dir, items, None)
    since = "" if skip_ai else datetime.now().isoformat(timespec="milliseconds")
    if not skip_ai:
        rime(user_dir, items, sock)
        time.sleep(2)  # the server writes its log in the background
    decisions = {}
    # the log rotates at 20 MB: read the rotated (gzip) parts too, oldest first
    for p in sorted(log_dir.glob("decisions*.jsonl*"), key=lambda p: p.stat().st_mtime):
        with (gzip.open if p.suffix == ".gz" else open)(p, "rt", encoding="utf-8") as f:
            for line in f:
                r = json.loads(line)
                if r["event"] == "decision" and r.get("input") and r["time"] >= since:
                    decisions[(r["input"], r["ctx"])] = r
    with (DATA / f"{out_name}.jsonl").open("w", encoding="utf-8") as f:
        for x, p in zip(items, plain):
            dec = decisions.get((x["py"], x["ctx"][-CTX_CHARS:]))
            f.write(json.dumps({"set": x["set"], "id": x["id"], "ctx": x["ctx"], "py": x["py"], "target": x["target"],
                                "plain": p, "dec": dec}, ensure_ascii=False) + "\n")
    print(f"saved {len(items)} items, {sum(1 for x in items if decisions.get((x['py'], x['ctx'][-CTX_CHARS:])))} "
          f"with a decision -> {DATA / out_name}.jsonl")


def fuzzy(typed: str, variant: str) -> bool:
    """Does the variant only add or drop the h of zh/ch/sh or the g of -ng?"""
    a, b = (typed, variant) if len(typed) > len(variant) else (variant, typed)
    if len(a) != len(b) + 1:
        return False
    i = next((k for k in range(len(b)) if a[k] != b[k]), len(b))
    if a[:i] + a[i + 1:] != b:
        return False
    return (a[i] == "h" and i > 0 and a[i - 1] in "zcs") or (a[i] == "g" and i > 0 and a[i - 1] == "n")


def shown(x: dict, g: float, gf: float) -> list[str]:
    """First two candidates the filter would show with penalty g (gf for sound confusions)."""
    plain, dec = x["plain"], x["dec"]
    if dec is None:
        return plain[:2]
    cands = dec["cands"]
    own = [i for i, c in enumerate(cands) if not c["note"]]
    cor = [i for i, c in enumerate(cands) if c["note"]]
    pen = {i: (gf if fuzzy(x["py"], cands[i]["note"]) else g) for i in cor}
    score = {i: c["lm"] - BETA * math.log1p(c["rime_rank"]) - pen.get(i, 0) for i, c in enumerate(cands)}
    order = sorted(score, key=lambda i: -score[i])
    ctx = x["ctx"][-CTX_CHARS:]
    own_order = [i for i in order if i in own] if ctx and len(own) >= 2 else own
    out = list(plain)
    own_texts = {cands[i]["text"] for i in own}
    slots = [k for k, t in enumerate(plain) if t in own_texts]
    for k, i in zip(slots, own_order):
        out[k] = cands[i]["text"]
    if cor and g < 1e9:
        best = next(i for i in order if i in cor)
        above = sum(1 for i in order[:order.index(best)] if i in own)
        if not own:
            out.insert(min(1, len(out)), cands[best]["text"])
        elif above < SHOW:
            at = slots[above] if above < len(slots) else (slots[-1] + 1 if slots else 0)
            out.insert(at, cands[best]["text"])
    return out[:2]


def shown2(x: dict, g1: float, g2: float, sound: float, min_margin: float = -math.inf) -> list[str]:
    """Two-tier rule: a correction goes first if it still wins after penalty g1, else second if it
    still ranks in the first two after penalty g2 (sound confusions pay `sound` times the penalty)."""
    plain, dec = x["plain"], x["dec"]
    if dec is None:
        return plain[:2]
    cands = dec["cands"]
    own = [i for i, c in enumerate(cands) if not c["note"]]
    cor = [i for i, c in enumerate(cands) if c["note"]]
    base = {i: c["lm"] - BETA * math.log1p(c["rime_rank"]) for i, c in enumerate(cands)}
    factor = {i: (sound if fuzzy(x["py"], cands[i]["note"]) else 1.0) for i in cor}
    ctx = x["ctx"][-CTX_CHARS:]
    own_order = sorted(own, key=lambda i: -base[i]) if ctx and len(own) >= 2 else own
    out = list(plain)
    own_texts = {cands[i]["text"] for i in own}
    slots = [k for k, t in enumerate(plain) if t in own_texts]
    for k, i in zip(slots, own_order):
        out[k] = cands[i]["text"]
    if cor and min(g1, g2) < 1e9:
        # Mirror the Lua filter: the server orders everything with the showing penalty g2 and
        # reports margin = best correction - best own; first if margin > g1 - g2, else at #2 when
        # the correction ranks within the first SHOW.
        s2 = {i: base[i] - (g2 * factor[i] if i in factor else 0) for i in range(len(cands))}
        order = sorted(s2, key=lambda i: -s2[i])
        best = next(i for i in order if i in cor)
        pos = 1 + sum(1 for i in order[:order.index(best)] if i in own)
        margin = s2[best] - max((s2[i] for i in own), default=-1e18)
        text = cands[best]["text"]
        if not slots:
            out.insert(min(1, len(out)), text)
        elif pos == 1 and margin > g1 - g2:
            out.insert(slots[0], text)
        elif pos <= SHOW and round(margin, 2) >= min_margin:
            k = max(pos, 2) - 1
            out.insert(slots[k] if k < len(slots) else slots[-1] + 1, text)
    return out[:2]


def cmd_analyze2(names: list[str]) -> None:
    for name in names:
        items = [json.loads(l) for l in (DATA / f"{name}.jsonl").open(encoding="utf-8")]
        groups = {}
        for x in items:
            groups.setdefault(x["set"], []).append(x)
        tot = sum(WEIGHTS.values())

        def acc(sub, g1, g2, s, k):
            return sum(x["target"] in shown2(x, g1, g2, s)[:k] for x in sub) / len(sub)

        def weighted(par, g1, g2, s, k):
            return sum(w * acc([x for x in groups[kk] if x["id"] % 2 == par], g1, g2, s, k)
                       for kk, w in WEIGHTS.items()) / tot

        rows = []
        for s in (1.0, 0.5):
            g1 = max([6, 8, 10, 12, 15, 20, 1e9], key=lambda g: weighted(0, g, 1e9, s, 1))
            g2 = max([0, 2, 4, 6, 8, 10, 1e9], key=lambda g: weighted(0, g1, min(g, g1), s, 2))
            rows.append((f"first>{g1:g}, second>{min(g2, g1):g}, sound x{s:g}", g1, min(g2, g1), s))
        rows.append(("no correction", 1e9, 1e9, 1.0))
        print(f"\n### {name}, two-tier rule; test (odd ids): first correct (in the first two); chosen on dev")
        print(f"{'':36s}" + "".join(f"{k:>18s}" for k in groups) + f"{'weighted':>18s}")
        for label, g1, g2, s in rows:
            row = "".join(f"{acc([x for x in v if x['id'] % 2], g1, g2, s, 1):8.1%} ({acc([x for x in v if x['id'] % 2], g1, g2, s, 2):5.1%})"
                          for v in groups.values())
            print(f"{label:36s}{row}  {weighted(1, g1, g2, s, 1):6.2%} ({weighted(1, g1, g2, s, 2):6.2%})")


def cmd_paired(names: list[str]) -> None:
    """All ids, paired against no correction: items that changed from right to wrong and back."""
    grid = [(g1, g2) for g1 in (8, 10, 12, 15, 20, 1e9) for g2 in (2, 4, 6, 8, 10) if g2 <= g1]
    for name in names:
        items = [json.loads(l) for l in (DATA / f"{name}.jsonl").open(encoding="utf-8")]
        groups = {}
        for x in items:
            groups.setdefault(x["set"], []).append(x)
        ref = {id(x): shown2(x, 1e9, 1e9, 1.0) for x in items}
        print(f"\n### {name}: changes vs no correction, all ids. first: +gained/-lost   first two: +gained/-lost")
        print(f"{'first > / second >':20s}" + "".join(f"{k:>24s}" for k in groups))
        for sound in (1.0, 0.5):
            for g1, g2 in grid:
                cells = []
                for v in groups.values():
                    d = [0, 0, 0, 0]
                    for x in v:
                        new, old = shown2(x, g1, g2, sound), ref[id(x)]
                        a, b = x["target"] in new[:1], x["target"] in old[:1]
                        c, e = x["target"] in new[:2], x["target"] in old[:2]
                        d[0] += a and not b; d[1] += b and not a; d[2] += c and not e; d[3] += e and not c
                    cells.append(f"+{d[0]}/-{d[1]}  +{d[2]}/-{d[3]}  ")
                print(f"{g1:>6g} / {g2:<4g} s{sound:<4g}" + "".join(f"{c:>24s}" for c in cells))
        print("n: " + ", ".join(f"{k} {len(v)}" for k, v in groups.items()))


def cmd_analyze(names: list[str]) -> None:
    for name in names:
        items = [json.loads(l) for l in (DATA / f"{name}.jsonl").open(encoding="utf-8")]
        groups = {}
        for x in items:
            groups.setdefault(x["set"], []).append(x)
        settings = [("Rime alone", None, None), ("AI, no correction", 1e9, 1e9)]
        settings += [(f"pen {g}", g, g) for g in PENALTIES]
        settings += [(f"pen {g}, sound {g / 2:g}", g, g / 2) for g in PENALTIES]

        def acc(sub, g, gf, k):
            if g is None:
                return sum(x["target"] in x["plain"][:k] for x in sub) / len(sub)
            return sum(x["target"] in shown(x, g, gf)[:k] for x in sub) / len(sub)

        def weighted(par, g, gf):
            tot = sum(WEIGHTS.values())
            return sum(w * acc([x for x in groups[k] if x["id"] % 2 == par], g, gf, 1) for k, w in WEIGHTS.items()) / tot

        best = max(settings[1:], key=lambda s: weighted(0, s[1], s[2]))
        print(f"\n### {name}: test (odd ids), first candidate correct (first two)   chosen on dev: {best[0]}")
        print(f"{'':22s}" + "".join(f"{k:>18s}" for k in groups) + f"{'weighted':>11s}")
        for label, g, gf in settings:
            row = "".join(f"{acc([x for x in s if x['id'] % 2], g, gf, 1):8.1%} ({acc([x for x in s if x['id'] % 2], g, gf, 2):5.1%})"
                          for s in groups.values())
            mark = "  <-" if label == best[0] else ""
            print(f"{label:22s}{row}{weighted(1, g, gf):10.2%}{mark}")


def main() -> None:
    if sys.argv[1] == "run":
        cmd_run(EVAL / sys.argv[2], sys.argv[3], Path(sys.argv[4]), sys.argv[5], "--skip-ai" in sys.argv)
    elif sys.argv[1] == "analyze2":
        cmd_analyze2(sys.argv[2:])
    elif sys.argv[1] == "paired":
        cmd_paired(sys.argv[2:])
    else:
        cmd_analyze(sys.argv[2:])


if __name__ == "__main__":
    main()
