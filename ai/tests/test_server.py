"""Protocol and idle-unload behaviour of aipinyin_server (needs the GPU and the default model).

usage: .venv/bin/python tests/test_server.py
"""

import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

AI = Path(__file__).resolve().parent.parent


def ask(path: str, line: str) -> str:
    s = socket.socket(socket.AF_UNIX)
    s.connect(path)
    s.sendall(line.encode() + b"\n")
    reply = s.makefile(encoding="utf-8").readline().strip()
    s.close()
    return reply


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


def main() -> None:
    sock = f"{tempfile.mkdtemp(prefix='aipinyin-test-')}/s.sock"
    proc = subprocess.Popen([sys.executable, str(AI / "server/aipinyin_server.py"), "--socket", sock,
                             "--idle-unload-min", "0.05"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        t0 = time.time()
        check("server starts and listens", wait_for(lambda: Path(sock).exists(), 60))
        check("socket is private (0600)", oct(Path(sock).stat().st_mode & 0o777) == "0o600")
        check("model loaded and warmed up", wait_for(lambda: ask(sock, "AIP1\t量化交易\t0\t栋梁\t1\t动量") != "ERR loading", 60),
              f"ready after {time.time() - t0:.1f}s")

        check("context: 量化交易 -> 动量 first", ask(sock, "AIP1\t我在研究量化交易的\t0\t栋梁\t1\t动量") == "1 0")
        check("context: 国家的 -> 栋梁 first", ask(sock, "AIP1\t年轻人是国家的\t0\t栋梁\t1\t动量") == "0 1")
        r = ask(sock, "AIP1\t今天我们去吃\t0\t饭\t1\t范\t2\t犯\t3\t泛")
        check("permutation of 4 candidates", sorted(map(int, r.split())) == [0, 1, 2, 3], r)
        check("bad request rejected", ask(sock, "hello") == "ERR bad request")
        check("odd field count rejected", ask(sock, "AIP1\tctx\t0\t栋梁\t1") == "ERR bad request")
        check("bad rank rejected", ask(sock, "AIP1\tctx\tx\t栋梁\t1\t动量") == "ERR bad rank")
        now = time.monotonic() * 1000
        check("AIP2 before deadline answered", ask(sock, f"AIP2\t{now + 5000:.0f}\t我在研究量化交易的\t0\t栋梁\t1\t动量") == "1 0")
        check("AIP2 past deadline skipped", ask(sock, f"AIP2\t{now - 1:.0f}\t另一段上文\t0\t栋梁\t1\t动量") == "ERR late")
        check("AIP2 bad deadline rejected", ask(sock, "AIP2\tsoon\tctx\t0\t栋梁\t1\t动量") == "ERR bad deadline")

        used = gpu_mib(proc.pid)
        check("model on GPU", used > 1000, f"{used} MiB")
        check("idle -> model unloaded", wait_for(lambda: gpu_mib(proc.pid) < used - 1000, 30),
              f"{used} -> {gpu_mib(proc.pid)} MiB")
        t = time.perf_counter()
        r = ask(sock, "AIP1\t新的上文\t0\t栋梁\t1\t动量")
        check("unloaded: answers at once with ERR loading", r == "ERR loading",
              f"{r!r} in {(time.perf_counter() - t) * 1000:.1f} ms")
        check("unloaded: cached request still answered", ask(sock, "AIP1\t年轻人是国家的\t0\t栋梁\t1\t动量") == "0 1")
        check("reloads on demand", wait_for(lambda: ask(sock, "AIP1\t新的上文\t0\t栋梁\t1\t动量") != "ERR loading", 60))
    finally:
        proc.terminate()
        proc.wait(timeout=30)
    check("stops cleanly and removes its socket", proc.returncode == 0 and not Path(sock).exists(),
          f"exit {proc.returncode}")


if __name__ == "__main__":
    main()
