"""Protocol, decision log and idle-unload behaviour of aipinyin_server (needs the GPU and the model).

usage: .venv/bin/python tests/test_server.py
"""

import json
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

AI = Path(__file__).resolve().parent.parent


def send(path: str, line: str, reply: bool = True) -> str:
    s = socket.socket(socket.AF_UNIX)
    s.connect(path)
    s.sendall(line.encode() + b"\n")
    out = s.makefile(encoding="utf-8").readline().strip() if reply else ""
    s.close()
    return out


def gpu_mib(pid: int) -> int:
    out = subprocess.run(["nvidia-smi", "--query-compute-apps=pid,used_memory", "--format=csv,noheader,nounits"],
                         capture_output=True, text=True).stdout
    return sum(int(m) for p, m in (l.split(",") for l in out.splitlines() if l.strip()) if int(p) == pid)


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}")
    if not ok:
        sys.exit(1)


def wait_for(cond, timeout: float) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.2)
    return False


def log_records(log_dir: Path) -> list[dict]:
    f = log_dir / "decisions.jsonl"
    return [json.loads(l) for l in f.read_text(encoding="utf-8").splitlines()] if f.exists() else []


def find(log_dir: Path, pred) -> dict | None:
    return next((r for r in reversed(log_records(log_dir)) if pred(r)), None)


class Server:
    def __init__(self, *extra: str):
        tmp = Path(tempfile.mkdtemp(prefix="aipinyin-test-"))
        self.sock, self.log_dir = str(tmp / "s.sock"), tmp / "log"
        self.proc = subprocess.Popen([sys.executable, str(AI / "server/aipinyin_server.py"), "--socket", self.sock,
                                      "--log-dir", str(self.log_dir), *extra],
                                      stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT, text=True)
        t0 = time.time()
        check("server starts and listens", wait_for(lambda: Path(self.sock).exists(), 60))
        check("model loaded and warmed up",
              wait_for(lambda: send(self.sock, "AIP1\t量化交易\t0\t栋梁\t1\t动量") != "ERR loading", 60),
              f"ready after {time.time() - t0:.1f}s")

    def stop(self) -> int:
        self.proc.terminate()
        return self.proc.wait(timeout=30)


def main() -> None:
    srv = Server("--idle-unload-min", "0.05")
    sock, log_dir = srv.sock, srv.log_dir
    try:
        check("socket is private (0600)", oct(Path(sock).stat().st_mode & 0o777) == "0o600")
        check("context: 量化交易 -> 动量 first", send(sock, "AIP1\t我在研究量化交易的\t0\t栋梁\t1\t动量") == "1 0")
        check("context: 国家的 -> 栋梁 first", send(sock, "AIP1\t年轻人是国家的\t0\t栋梁\t1\t动量") == "0 1")
        r = send(sock, "AIP1\t今天我们去吃\t0\t饭\t1\t范\t2\t犯\t3\t泛")
        check("permutation of 4 candidates", sorted(map(int, r.split())) == [0, 1, 2, 3], r)
        check("bad request rejected", send(sock, "hello") == "ERR bad request")
        check("odd field count rejected", send(sock, "AIP1\tctx\t0\t栋梁\t1") == "ERR bad request")
        check("bad rank rejected", send(sock, "AIP1\tctx\tx\t栋梁\t1\t动量") == "ERR bad rank")
        now = time.monotonic() * 1000
        check("AIP2 before deadline answered", send(sock, f"AIP2\t{now + 5000:.0f}\t我在研究量化交易的\t0\t栋梁\t1\t动量") == "1 0")
        check("AIP2 past deadline skipped", send(sock, f"AIP2\t{now - 1:.0f}\t另一段上文\t0\t栋梁\t1\t动量") == "ERR late")
        check("AIP2 bad deadline rejected", send(sock, "AIP2\tsoon\tctx\t0\t栋梁\t1\t动量") == "ERR bad deadline")
        dl = time.monotonic() * 1000 + 5000
        check("AIP3 answered", send(sock, f"AIP3\t{dl:.0f}\tdongliang\t我在研究量化交易的\t0\t0\t\t栋梁\t1\t0\t\t动量") == "1 0")
        check("AIP3 penalty pushes a candidate down",
              send(sock, f"AIP3\t{dl:.0f}\tdongliang\t我在研究量化交易的\t0\t0\t\t栋梁\t1\t100\tdongliang\t动量")
              .partition("\t")[0] == "0 1")
        check("AIP3 wrong field count rejected",
              send(sock, f"AIP3\t{dl:.0f}\tdongliang\t上文\t0\t0\t栋梁\t1\t0\t\t动量") == "ERR bad request")
        r = send(sock, f"AIP3\t{dl:.0f}\tzuohou\t我们讨论到\t0\t0\t\t左后\t0\t4\tzuihou\t最后")
        order, _, margin = r.partition("\t")
        check("AIP3 correction can win with context, margin reported", order == "1 0" and float(margin) > 0, r)
        r = send(sock, f"AIP3\t{dl:.0f}\tzuihou\t我们讨论到\t0\t0\t\t最后\t1\t0\t\t之后\t0\t8\tzuohou\t左后")
        order, _, margin = r.partition("\t")
        check("AIP3 clean input: correction behind, negative margin", order.startswith("0") and float(margin) < 0, r)

        # AIP4: generation
        park = "今天天气很好，我们一起去公园"
        request = f"AIP4\t{dl:.0f}\tsanbu\t2\t2\t{park}\t0\t0\t\t三部"
        r = send(sock, request)
        f = r.split("\t")
        gens = dict(g.split(":")[::-1] for g in f[2].split()) if len(f) == 3 else {}
        check("AIP4 generates what Rime did not offer, sorted with it", f[0] == "0" and gens.get("散步") == "0"
              and 1 <= len(gens) <= 2 and sorted(map(int, gens.values())) in ([0], [0, 1], [0, 2]), r)
        check("cached AIP4 reply is identical", send(sock, request) == r)
        send(sock, "AIPC\tsanbu\t散步", reply=False)
        send(sock, "AIPC\tqita\t散步", reply=False)
        r = send(sock, f"AIP4\t{dl:.0f}\tsanbu\t2\t2\t{park}\t0\t0\t\t散步\t1\t0\t\t三部")
        check("AIP4 does not repeat Rime's candidates", r.split("\t")[0] == "0 1" and ":散步" not in r, r)
        r = send(sock, f"AIP4\t{time.monotonic() * 1000 + 40:.0f}\tsanbu\t2\t2\t我们去公园\t0\t0\t\t三部")
        check("AIP4 without time to generate: order only, \"late\"", r == "0\t\tlate", r)
        walk = "我们吃完晚饭以后去"  # typed letter by letter, with a wrong letter fixed on the way
        for k, s in enumerate(["sanb", "sanbe", "sanb", "sanbu"]):
            r = send(sock, f"AIP4\t{time.monotonic() * 1000 + 5000:.0f}\t{s}\t2\t2\t{walk}\t0\t0\t\t三部\t{k}\t0\t\t三")
        check("AIP4 incremental: same result after a wrong letter and backspace", "散步" in r.split("\t")[2], r)
        r = send(sock, f"AIP4\t{time.monotonic() * 1000 + 40:.0f}\tsanbuhuijia\t2\t2\t{walk}\t0\t0\t\t散步回家")
        r = send(sock, f"AIP4\t{time.monotonic() * 1000 + 5000:.0f}\tsanbuhuijiale\t2\t2\t{walk}\t0\t0\t\t散步回家了")
        check("AIP4 incremental: continues after a key that ran out of time", len(r.split("\t")) == 3
              and r.split("\t")[2] != "late", r)
        r = send(sock, f"AIPP\t{time.monotonic() * 1000 + 5000:.0f}\t我们明天下午开会")
        preds = r.split("\t")
        check("AIPP: up to 5 predictions, Chinese only", 1 <= len(preds) <= 5
              and all(p and all("\u4e00" <= ch <= "\u9fff" for ch in p) for p in preds), r)
        send(sock, f"AIPC\t\t{preds[0]}", reply=False)
        check("AIPP past deadline skipped", send(sock, f"AIPP\t{time.monotonic() * 1000 - 1:.0f}\t我们") == "ERR late")
        check("AIPP bad request rejected", send(sock, "AIPP\tsoon\t我们") == "ERR bad deadline"
              and send(sock, "AIPP\t1") == "ERR bad request")
        check("AIPP empty context: nothing", send(sock, f"AIPP\t{time.monotonic() * 1000 + 5000:.0f}\t") == "")
        wait_for(lambda: find(log_dir, lambda r: r["event"] == "commit" and (r["decision"] or {}).get("prediction")), 10)
        c = find(log_dir, lambda r: r["event"] == "commit" and (r["decision"] or {}).get("prediction"))
        check("commit of a prediction attributed", c is not None and c["text"] == preds[0] and c["decision"]["ai_pos"] == 0,
              json.dumps(c, ensure_ascii=False) if c else "")
        check("AIP4 bad penalty / max rejected", send(sock, f"AIP4\t{dl:.0f}\tsanbu\tx\t2\tctx\t0\t0\t\t三部") == "ERR bad penalty"
              and send(sock, f"AIP4\t{dl:.0f}\tsanbu\t2\t1.5\tctx\t0\t0\t\t三部") == "ERR bad penalty")
        wait_for(lambda: find(log_dir, lambda r: r["event"] == "commit" and r["text"] == "散步"), 10)
        c = find(log_dir, lambda r: r["event"] == "commit" and r["text"] == "散步" and r["keys"] == "sanbu")
        check("commit of a generated candidate attributed", c is not None and (c["decision"] or {}).get("generated"),
              json.dumps(c, ensure_ascii=False))
        d = find(log_dir, lambda r: r["event"] == "decision" and r.get("input") == "sanbu"
                 and [c["text"] for c in r["cands"]] == ["三部"] and "cands" in r.get("generated", {}))
        check("AIP4 decision logs the generated candidates", d is not None and "散步" in d["generated"]["cands"]
              and 0 in d["generated"]["shown"], json.dumps(d, ensure_ascii=False)[:200] if d else "")
        check("cached AIP4 record keeps exact candidate indices", d["cache"] and d["generated"]["ms"] == 0
              and d["generated"]["cands"][d["generated"]["shown_indices"][0]] == "散步")
        other = find(log_dir, lambda r: r["event"] == "commit" and r["keys"] == "qita")
        check("known input must match the commit keys", other is not None and other["decision"] is None)

        # decision log
        check("log dir is private (0700)", wait_for(lambda: (log_dir / "decisions.jsonl").exists(), 10)
              and oct(log_dir.stat().st_mode & 0o777) == "0o700")
        check("log file is private (0600)", oct((log_dir / "decisions.jsonl").stat().st_mode & 0o777) == "0o600")
        is_aip12 = lambda r: r["event"] == "decision" and r["ctx"] == "我在研究量化交易的" and r["input"] == ""
        wait_for(lambda: find(log_dir, is_aip12), 10)
        d = find(log_dir, is_aip12)
        check("decision logged with all fields", d is not None and d["order"] == [1, 0] and d["changed"]
              and [c["text"] for c in d["cands"]] == ["栋梁", "动量"] and d["cands"][1]["lm"] is not None
              and {"time", "ms", "slack_ms", "used", "cache"} <= d.keys(), json.dumps(d, ensure_ascii=False)[:120])
        send(sock, "AIP1\t我在研究量化交易的\t0\t栋梁\t1\t动量")  # the latest decision offering 动量
        send(sock, "AIPC\tdongliang\t动量", reply=False)
        wait_for(lambda: find(log_dir, lambda r: r["event"] == "commit" and r["text"] == "动量"), 10)
        c = find(log_dir, lambda r: r["event"] == "commit" and r["text"] == "动量")
        check("commit attributed to the decision", c is not None and c["text"] == "动量" and c["keys"] == "dongliang"
              and c["decision"]["ai_first"] and not c["decision"]["rime_first"], json.dumps(c, ensure_ascii=False))
        wait_for(lambda: find(log_dir, lambda r: r["event"] == "decision" and r.get("input") == "zuohou"), 10)
        d = find(log_dir, lambda r: r["event"] == "decision" and r.get("input") == "zuohou")
        check("AIP3 decision logs input, penalty and note", d is not None
              and [(c["text"], c["penalty"], c["note"]) for c in d["cands"]] == [("左后", 0.0, ""), ("最后", 4.0, "zuihou")],
              json.dumps(d, ensure_ascii=False)[:160] if d else "")
        check("late request logged as skipped",
              find(log_dir, lambda r: r["event"] == "skipped" and r["reason"] == "late") is not None)

        # idle unload
        used = gpu_mib(srv.proc.pid)
        check("model on GPU", used > 1000, f"{used} MiB")
        check("idle -> model unloaded", wait_for(lambda: gpu_mib(srv.proc.pid) < used - 1000, 30),
              f"{used} -> {gpu_mib(srv.proc.pid)} MiB")
        t = time.perf_counter()
        r = send(sock, "AIP1\t新的上文\t0\t栋梁\t1\t动量")
        check("unloaded: answers at once with ERR loading", r == "ERR loading",
              f"{r!r} in {(time.perf_counter() - t) * 1000:.1f} ms")
        check("unloaded: cached request still answered", send(sock, "AIP1\t年轻人是国家的\t0\t栋梁\t1\t动量") == "0 1")
        check("reloads on demand", wait_for(lambda: send(sock, "AIP1\t新的上文\t0\t栋梁\t1\t动量") != "ERR loading", 60),
              f"{time.perf_counter() - t:.2f}s")
        entries = "".join(f"\t{i}\t0\t\t{word}" for i, word in enumerate(
            "左后 左候 做后 坐后 左 左边 后 后面 以后 最好 右后 左右 左侧 最 最终 做 坐 候 昨天 之后".split()))
        for prefix in ('z', 'zu', 'zuo', 'zuoh', 'zuoho'):
            dl = time.monotonic() * 1000 + 80
            send(sock, f'AIP4\t{dl:.0f}\t{prefix}\t2\t2\t我们讨论到这里\t0\t0\t\t左')
        dl = time.monotonic() * 1000 + 80
        r = send(sock, f"AIP4\t{dl:.0f}\tzuohou\t2\t2\t我们讨论到这里{entries}\t0\t8\tzuihou\t最后")
        fields = r.split("\t")
        check("reload: 20 candidates plus correction and generation", len(fields) == 3 and fields[2] != 'late'
              and sorted(map(int, fields[0].split())) == list(range(21)) and bool(fields[1]), r)
        r = send(sock, f"AIPP\t{time.monotonic() * 1000 + 50:.0f}\t我们讨论到最后")
        check("reload: prediction", bool(r) and not r.startswith('ERR'), r)
    finally:
        code = srv.stop()
    check("stops cleanly and removes its socket", code == 0 and not Path(sock).exists(), f"exit {code}")
    check("service start/stop logged", find(log_dir, lambda r: r["event"] == "service" and r["what"] == "stop") is not None)

    # --no-log-text: lengths only
    with tempfile.TemporaryDirectory() as directory:
        profile = Path(directory) / 'profile.json'
        profile.write_text('["+g"]', encoding='utf-8')
        srv = Server("--no-log-text", "--correction-profile", str(profile))
    try:
        def correction(keys):
            dl = time.monotonic() * 1000 + 5000
            response = send(srv.sock, f'AIP3\t{dl:.0f}\t{keys}\t今天\t0\t0\t\t完善\t0\t8\twanshang\t晚上')
            return float(response.split('\t')[1])

        baseline = correction('wanshanh')
        boosted = correction('wanshan')
        check('profile: matching edit changes margin even with identical candidate text',
              abs(boosted - baseline - 0.75) < 0.02 and correction('wanshan') == boosted)
        send(srv.sock, "AIP1\t我在研究量化交易的\t0\t栋梁\t1\t动量")
        send(srv.sock, "AIPC\tdongliang\t动量\trime\t0", reply=False)
        wait_for(lambda: find(srv.log_dir, lambda r: r["event"] == "commit"), 10)
    finally:
        srv.stop()
    raw = (srv.log_dir / "decisions.jsonl").read_text(encoding="utf-8")
    check("--no-log-text: no text in the log", all(w not in raw for w in ("量化", "栋梁", "动量", "dongliang", "wanshan", "晚上", "+g")),
          f"{len(raw.splitlines())} records")
    commit = find(srv.log_dir, lambda r: r["event"] == "commit")
    check("--no-log-text retains source and index only", commit is not None
          and commit.get("selection") == {"source": "rime", "index": 0}
          and isinstance(commit["text"], int) and isinstance(commit["keys"], int))


if __name__ == "__main__":
    main()
