"""End-to-end check of the aipinyin layer through real librime + librime-lua + the Lua filter.

usage: e2e_eval.py <socket of a running aipinyin_server>

Runs the held-out half (odd ids) of ai/data/eval.jsonl, each as "context \t pinyin", through
  plain   : rime_user/ (no AI layer)
  ai      : rime_ai/ talking to the running server
  no-srv  : rime_ai/ with no server listening      -> must equal plain
  hung    : rime_ai/ with a server that never answers -> must equal plain, bounded delay
and reports first-candidate accuracy and per-query latency.
"""

import json
import os
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

EVAL = Path(__file__).resolve().parent
DATA = EVAL.parent / "data"


def run(user_dir: str, lines: list[str], sock: str | None) -> list[tuple[list[str], float]]:
    """Candidates and the slowest single keystroke (ms) for each line, typed key by key."""
    env = dict(os.environ, RIME_TOPK_TIMING="1", RIME_TOPK_PERKEY="1")
    env.pop("AIPINYIN_SOCKET", None)
    if sock:
        env["AIPINYIN_SOCKET"] = sock
    out = subprocess.run([str(EVAL / "rime_topk"), str(EVAL / user_dir), "rime_ice", "10"],
                         input="\n".join(lines) + "\n", capture_output=True, text=True, check=True, env=env).stdout
    res = []
    for l in out.splitlines():
        f = l.split("\t")
        res.append((f[1:-1], float(f[-1][1:])))
    return res


def hung_server(path: str) -> None:
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(path)
    srv.listen(64)
    conns = []
    while True:
        c, _ = srv.accept()
        conns.append(c)  # accept, read nothing, never reply


def main() -> None:
    sock = sys.argv[1]
    items = [json.loads(l) for l in (DATA / "eval.jsonl").open(encoding="utf-8")]
    items = [x for x in items if x["id"] % 2 == 1]
    lines = [f"{x['ctx']}\t{x['py']}" for x in items]

    tmp = tempfile.mkdtemp(prefix="aipinyin-")
    hung = f"{tmp}/hung.sock"
    threading.Thread(target=hung_server, args=(hung,), daemon=True).start()

    runs = {
        "plain": run("rime_user", lines, None),
        "ai": run("rime_ai", lines, sock),
        "no-srv": run("rime_ai", lines, f"{tmp}/absent.sock"),
        "hung": run("rime_ai", lines[::10], hung),
    }
    print(f"{'':8s} {'hard':>7s} {'general':>8s}  {'slowest key per query: median / p95 / max (ms)':>48s}")
    for name, res in runs.items():
        sub = items[::10] if name == "hung" else items
        acc = {}
        for k in ("hard", "general"):
            hits = [r[0][:1] == [x["target"]] for x, r in zip(sub, res) if x["kind"] == k]
            acc[k] = f"{statistics.mean(hits):.1%}" if hits else "n/a"
        lat = sorted(r[1] for r in res)
        print(f"{name:8s} {acc['hard']:>7s} {acc['general']:>8s}  "
              f"{statistics.median(lat):18.1f} / {lat[int(len(lat) * .95)]:5.1f} / {lat[-1]:6.1f}"
              + ("   (every 10th item)" if name == "hung" else ""))

    plain = [r[0] for r in runs["plain"]]
    print("no-srv identical to plain:", [r[0] for r in runs["no-srv"]] == plain)
    print("hung   identical to plain:", [r[0] for r in runs["hung"]] == plain[::10])
    changed = sum(a[0] != b[0] for a, b in zip(runs["ai"], runs["plain"]))
    print(f"ai changed the candidate order for {changed}/{len(items)} queries")

    # typos (held-out half): what the filter actually shows, first and first two
    typo = {}
    for f in ("typo_real.jsonl", "typo_synth.jsonl"):
        for x in (json.loads(l) for l in (DATA / f).open(encoding="utf-8")):
            if x["id"] % 2 == 1 and x["kind"] != "two edits":
                typo.setdefault("real typo, 1 edit" if f == "typo_real.jsonl" else "synthetic typo", []).append(x)
    print(f"\n{'':8s}" + "".join(f"{k:>26s}" for k in typo) + "     first (first two)")
    for name, d, s in (("plain", "rime_user", None), ("ai", "rime_ai", sock)):
        cells = []
        for k, v in typo.items():
            res = run(d, [f"{x['ctx']}\t{x['py']}" for x in v], s)
            t1 = sum(r[0][:1] == [x["target"]] for x, r in zip(v, res)) / len(v)
            t2 = sum(x["target"] in r[0][:2] for x, r in zip(v, res)) / len(v)
            cells.append(f"{t1:.1%} ({t2:.1%})")
        print(f"{name:8s}" + "".join(f"{c:>26s}" for c in cells))


if __name__ == "__main__":
    main()
