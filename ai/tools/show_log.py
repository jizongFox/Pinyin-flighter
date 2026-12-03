"""Show the aipinyin decision log.

usage: show_log.py [-n 30] [--summary-only] [--all] [--log-dir DIR]

Prints the last N records (decisions, commits, skipped requests, service events) and a summary.
The key number: when the AI changed the first candidate, which one did you actually commit?
"""

import argparse
import gzip
import json
import os
import statistics
from collections import Counter
from pathlib import Path


def records(log_dir: Path, include_rotated: bool):
    files = sorted(log_dir.glob("decisions*.jsonl*"), key=lambda p: p.stat().st_mtime)
    if not include_rotated:
        files = [p for p in files if p.name == "decisions.jsonl"]
    for p in files:
        opener = gzip.open if p.suffix == ".gz" else open
        with opener(p, "rt", encoding="utf-8") as f:
            for line in f:
                try:
                    yield json.loads(line)
                except ValueError:
                    pass


def show(r: dict) -> str:
    t = r["time"][11:23]
    ev = r["event"]
    if ev == "decision":
        cands = r["cands"]
        parts = []
        for k, i in enumerate(r["order"]):
            c = cands[i]
            lm = "" if c["lm"] is None else f" {c['lm']:.1f}"
            parts.append(f"{c['text']}(r{c['rime_rank']}{lm})")
        flags = [s for s, on in (("CHANGED", r["changed"]), ("cache", r["cache"]), ("too late", not r["used"])) if on]
        ctx = r["ctx"] if isinstance(r["ctx"], int) else "…" + r["ctx"][-12:]
        return f"{t} decide  [{ctx}]  {'  '.join(parts)}  {r['ms']:.0f}ms {' '.join(flags)}"
    if ev == "commit":
        d = r["decision"]
        how = "no AI decision" if d is None else (
            f"AI #{d['ai_pos'] + 1}, Rime #{d['rime_rank'] + 1}" + ("  (AI changed the first)" if d["changed"] else ""))
        return f"{t} commit  {r['keys']} → {r['text']}   {how}"
    if ev == "skipped":
        return f"{t} skipped ({r['reason']})"
    rest = {k: v for k, v in r.items() if k not in ("time", "event")}
    return f"{t} {ev}  {rest}"


def summary(rs: list[dict]) -> str:
    ev = Counter(r["event"] for r in rs)
    dec = [r for r in rs if r["event"] == "decision"]
    com = [r for r in rs if r["event"] == "commit"]
    lines = [f"records: {dict(ev)}"]
    if dec:
        ms = sorted(r["ms"] for r in dec if not r["cache"])
        lines.append(f"decisions: {len(dec)} | AI changed the first candidate {sum(r['changed'] for r in dec) / len(dec):.1%}"
                     f" | cache hits {sum(r['cache'] for r in dec) / len(dec):.1%}"
                     f" | answered too late {sum(not r['used'] for r in dec)}"
                     + (f" | model time median {statistics.median(ms):.0f}ms p95 {ms[int(len(ms) * .95)]:.0f}ms" if ms else ""))
    skipped = Counter(r["reason"] for r in rs if r["event"] == "skipped")
    if skipped:
        lines.append(f"skipped: {dict(skipped)}")
    matched = [r["decision"] for r in com if r["decision"]]
    if com:
        lines.append(f"commits: {len(com)} | with an AI decision {len(matched)}")
    changed = [d for d in matched if d["changed"]]
    if changed:
        lines.append(f"when AI changed the first candidate ({len(changed)}x): you took AI's first "
                     f"{sum(d['ai_first'] for d in changed) / len(changed):.1%}, Rime's original first "
                     f"{sum(d['rime_first'] for d in changed) / len(changed):.1%}")
    return "\n".join(lines)


def main() -> None:
    state = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state"))
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("-n", type=int, default=30, help="how many recent records to print")
    p.add_argument("--summary-only", action="store_true")
    p.add_argument("--all", action="store_true", help="include rotated (compressed) logs")
    p.add_argument("--log-dir", type=Path, default=state / "aipinyin")
    args = p.parse_args()
    rs = list(records(args.log_dir, args.all))
    if not args.summary_only:
        for r in rs[-args.n:]:
            print(show(r))
        print()
    print(summary(rs))


if __name__ == "__main__":
    main()
