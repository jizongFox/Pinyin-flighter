"""联想 end to end: real librime (eval/rime_ai, the installed configuration) + the Lua + a test server.

usage: .venv/bin/python tests/test_predict.py
Types key sequences with eval/rime_keys and checks what each key does while predictions show.
"""

import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

AI = Path(__file__).resolve().parent.parent
EVAL = AI / "eval"
failed = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global failed
    failed += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}")


def run(script: list[str], sock: str, rime_dir: Path = EVAL / "rime_ai") -> list[list[dict]]:
    """Per script line, per key group: {group, handled, commit, cands, ms}."""
    out = subprocess.run([str(EVAL / "rime_keys"), str(rime_dir), "rime_ice"], input="\n".join(script) + "\n",
                         capture_output=True, text=True, check=True, env=dict(os.environ, AIPINYIN_SOCKET=sock)).stdout
    res = []
    for block in out.strip("\n").split("\n\n"):
        rows = []
        for line in block.splitlines():
            group, *fields = line.split("\t")
            row = dict(f.split("=", 1) for f in fields)
            row["group"], row["cands"] = group, [c for c in row["cands"].split("|") if c]
            row["ms"] = float(row["ms"])
            rows.append(row)
        res.append(rows)
    return res


def main() -> None:
    subprocess.run([str(EVAL / "setup_rime.sh")], check=True, capture_output=True)
    tmp = Path(tempfile.mkdtemp(prefix="aip_predict_", dir="/tmp/opencode" if Path("/tmp/opencode").is_dir() else None))
    sock = str(tmp / "aip.sock")
    srv = subprocess.Popen([str(AI / ".venv/bin/python"), str(AI / "server/aipinyin_server.py"), "--socket", sock,
                            "--log-dir", str(tmp / "log")], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    try:
        for line in srv.stderr:
            if "loaded in" in line:
                break
        lines = [
            "kaihui {space} 1 {space}",    # 0 commit with space; pick with 1; space picks the first
            "kaihui {space} {Escape} wo",  # 1 Escape closes; letters start new input
            "kaihui {space} {BackSpace}",  # 2
            "kaihui {space} {comma}",      # 3
            "kaihui {space} 0",            # 4
            "kaihui {space} 1 1 1 1",      # 5 at most three picks in a row
            "kaihui {comma}",              # 6 committed with punctuation: no prediction
            "kaihui 1 {Return}",           # 7 committed with a digit
            "kaihui {space} {Shift_L}",    # 8
            "kaihui {space} {space} {space} {space} {space}",  # 9 space picks, three in a row, then a space
        ]
        # a context of its own per line: what a line commits is appended to its context only
        script = [f"第{i + 1}件事，我们明天\t{keys}" for i, keys in enumerate(lines)]
        r = run(script, sock)
        space = r[0][1]
        check("space commits, predictions show", space["commit"] == "开会" and len(space["cands"]) >= 3,
              f"{space['cands']} {space['ms']:.0f} ms")
        pick = r[0][2]
        check("1 commits the first prediction and predicts again", pick["handled"] == "1"
              and pick["commit"] == space["cands"][0] and pick["cands"] and pick["cands"] != space["cands"],
              f"{pick['commit']} -> {pick['cands']}")
        check("space while predictions show: commits the first", r[0][3]["handled"] == "1"
              and r[0][3]["commit"] == pick["cands"][0], f"{r[0][3]['commit']} -> {r[0][3]['cands']}")
        spaces = r[9]
        check("space again and again: three predictions in a row, then a real space",
              all(g["handled"] == "1" and g["commit"] == prev["cands"][0] for prev, g in zip(spaces[1:4], spaces[2:5]))
              and not spaces[4]["cands"] and spaces[5]["handled"] == "0" and not spaces[5]["commit"],
              " / ".join(f"{g['commit']}:{len(g['cands'])}" for g in spaces[1:]))
        check("Escape: closes them, consumed", r[1][2]["handled"] == "1" and not r[1][2]["cands"])
        check("letters after Escape: new input as usual", r[1][3]["handled"] == "11" and "我" in r[1][3]["cands"])
        check("BackSpace: passes through, closes them", r[2][2]["handled"] == "0" and not r[2][2]["cands"])
        check("punctuation: committed as usual, closes them", r[3][2]["commit"] == "，" and not r[3][2]["cands"])
        check("0: passes through, closes them", r[4][2]["handled"] == "0" and not r[4][2]["cands"])
        chain = r[5]
        check("three picks in a row (each the first prediction), then no more predictions",
              all(g["handled"] == "1" and g["commit"] == prev["cands"][0] for prev, g in zip(chain[1:4], chain[2:5]))
              and chain[3]["cands"] and not chain[4]["cands"] and chain[5]["handled"] == "0",
              " / ".join(f"{g['commit']}:{len(g['cands'])}" for g in chain[1:]))
        check("commit with punctuation: no predictions", r[6][1]["commit"] == "开会，" and not r[6][1]["cands"])
        check("commit with a digit: predictions show; Enter passes through",
              r[7][1]["commit"] == "开会" and r[7][1]["cands"] and r[7][2]["handled"] == "0" and not r[7][2]["cands"])
        check("Shift closes them", not r[8][2]["cands"])
        worst = max(g["ms"] for g in (r[0][1], r[0][2], r[1][1], r[7][1]))
        check("committing with a prediction stays fast", worst < 100, f"slowest {worst:.0f} ms")

        nospace = tmp / "rime_nospace"  # the same with predict_space_selects: false
        shutil.copytree(EVAL / "rime_ai", nospace, symlinks=True)
        yaml = nospace / "aipinyin.yaml"
        yaml.write_text(yaml.read_text(encoding="utf-8").replace("predict_space_selects: true", "predict_space_selects: false"),
                        encoding="utf-8")
        off = run(script[:1], sock, nospace)
        check("predict_space_selects: false: space passes through, closes them", off[0][1]["cands"]
              and off[0][3]["handled"] == "0" and not off[0][3]["cands"] and not off[0][3]["commit"])

        limited = tmp / "rime_three"
        shutil.copytree(EVAL / "rime_ai", limited, symlinks=True)
        yaml = limited / "aipinyin.yaml"
        yaml.write_text(yaml.read_text(encoding="utf-8").replace("predict_max_candidates: 5", "predict_max_candidates: 3"),
                        encoding="utf-8")
        keys = ["我们明天\tkaihui {space} 1 {space}", "稍后见，我们明天\tkaihui {space} 4"]
        three, outside = run(keys, sock, limited)
        check("prediction limit: three menu positions; space and 1 still select the first",
              len(three[1]["cands"]) == len(three[2]["cands"]) == 3
              and three[2]["commit"] == three[1]["cands"][0] and three[3]["commit"] == three[2]["cands"][0])
        check("prediction limit: digit 4 is passed through", len(outside[1]["cands"]) == 3
              and outside[2]["handled"] == "0" and not outside[2]["commit"] and not outside[2]["cands"])

        for script_line, expected in [
            ("\tnijuedemzy {space}", "你觉得怎么样"),
            ("\tnjdmzy {space}", "你觉得怎么样"),
            ("你觉得\tmzy 2", "怎么样"),
            ("你觉得\tzmy {space}", "怎么样"),
            ("例会定在\tmzy {space}", "每周一"),
            ("他从不\tmzy {space}", "满足于"),
        ]:
            [result] = run([script_line], sock)
            check(f"initials: {script_line!r} -> {expected}", result[-1]['commit'] == expected,
                  str(result[0]['cands'][:3]))

        plain = run(script, str(tmp / "missing.sock"))
        check("no server: no predictions, keys behave as in plain Rime",
              all(not g["cands"] for rows in plain for g in rows if g["commit"] and g["group"] != "kaihui")
              and plain[0][3]["handled"] == "0", "")
    finally:
        srv.terminate()
        srv.wait(timeout=30)
    print("all passed" if not failed else f"{failed} failed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
