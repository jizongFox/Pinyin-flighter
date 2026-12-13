"""Paired real-librime comparison of generation display policies, using one test model at a time."""

import argparse
import json
import os
import signal
import socket
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from e2e_eval import DATA, run

AI = DATA.parent
sys.path.insert(0, str(AI / "tools"))
from show_log import records  # noqa: E402


def held_out(name):
    with (DATA / name).open(encoding="utf-8") as stream:
        return [x for line in stream if (x := json.loads(line))["id"] % 2]


def wait_ready(server, path):
    deadline = time.monotonic() + 90
    while server.poll() is None and time.monotonic() < deadline:
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
                client.settimeout(1)
                client.connect(path)
                client.sendall("AIP1\t量化交易\t0\t栋梁\t1\t动量\n".encode())
                with client.makefile("rb") as stream:
                    if stream.readline() == b"1 0\n":
                        return
        except OSError:
            pass
        time.sleep(.25)
    raise RuntimeError("测试服务未就绪")


def trial(policy, groups, root):
    path = str(root / f"{policy}.sock")
    log = root / policy
    with (root / f"{policy}.stderr").open("wb") as stderr:
        with subprocess.Popen([sys.executable, str(AI / "server/aipinyin_server.py"), "--socket", path,
                               "--log-dir", str(log), "--no-log-text", "--generation-policy", policy],
                              env=dict(os.environ, HF_HUB_OFFLINE="1"), stdout=stderr, stderr=stderr) as server:
            try:
                wait_ready(server, path)
                results = {}
                for kind, items in groups.items():
                    results[kind] = run("rime_ai", [f"{x['ctx']}\t{x['py']}" for x in items], path)
                    if len(results[kind]) != len(items):
                        raise RuntimeError(f"{kind} 的输出数与输入数不一致")
            finally:
                if server.poll() is None:
                    server.terminate()
                    try:
                        server.wait(timeout=30)
                    except subprocess.TimeoutExpired:
                        server.kill()
                        server.wait()
    events = list(records(log, include_rotated=True))
    requests = [r for r in events if r["event"] == "decision"]
    print(f"{policy}：{len(requests)} 次服务打分，"
          f"晚回复 {sum(not r['used'] for r in requests)}，错误 {sum(r['event'] == 'error' for r in events)}",
          flush=True)
    return results


def summarize(groups, base, trial_results):
    for name, items in groups.items():
        a, b = base[name], trial_results[name]
        print(f"  {name} n={len(items)}", end="")
        for k in (1, 2, 3, 5):
            pairs = [(x["target"] in old[0][:k], x["target"] in new[0][:k])
                     for x, old, new in zip(items, a, b)]
            old, new = map(sum, zip(*pairs))
            gain = sum(not before and after for before, after in pairs)
            loss = sum(before and not after for before, after in pairs)
            print(f" 前{k} {old}→{new} (+{gain}/−{loss})", end="")
        print("；每条输入最慢键中位/P95 ms ", end="")
        for result in (a, b):
            latency = sorted(ms for _, ms in result)
            print(f"{statistics.median(latency):.1f}/{latency[int(.95*(len(latency)-1))]:.1f} ", end="")
        print()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--policy", choices=("rime-second", "rime-second-and-short"), required=True)
    args = parser.parse_args()
    clean = held_out("eval.jsonl")
    groups = {k: [x for x in clean if x["kind"] == k] for k in ("hard", "general")}
    groups["long"] = [x for x in held_out("gen_results_8105.jsonl") if x["kind"] == "long"]
    groups["real typo"] = [x for x in held_out("typo_real.jsonl") if x["kind"] != "two edits"]
    groups["synthetic typo"] = held_out("typo_synth.jsonl")
    os.umask(0o077)
    # Run finally blocks on a foreground cancellation or harness timeout.
    def interrupted(_signum, _frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, interrupted)
    parent = "/tmp/opencode" if Path("/tmp/opencode").is_dir() else None
    with tempfile.TemporaryDirectory(prefix="aip-filter-", dir=parent) as directory:
        root = Path(directory)
        base = trial("off", groups, root)
        changed = trial(args.policy, groups, root)
        summarize(groups, base, changed)


if __name__ == "__main__":
    main()
