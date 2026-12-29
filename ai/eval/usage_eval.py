"""Read local aipinyin logs and print aggregate, offline comparisons (no input text)."""

import argparse
import gzip
import json
import os
import re
import statistics
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path

from usage_replay import FILTERS, attribute, edit_kind, filter_menu, memory_replay, metrics


def load_window(directory, since, until):
    rows, quality = [], Counter()
    previous_files = set()
    for path in sorted(directory.glob("decisions*.jsonl*")):
        open_log = gzip.open if path.suffix == ".gz" else open
        file_rows = set()
        try:
            with open_log(path, "rt", encoding="utf-8", errors="replace") as stream:
                for line in stream:
                    try:
                        row = json.loads(line)
                        when = datetime.fromisoformat(row["time"])
                        if not isinstance(row["event"], str) or when.tzinfo is not None:
                            raise ValueError
                    except (TypeError, KeyError, ValueError):
                        quality["坏行或缺必要字段"] += 1
                        continue
                    if line in previous_files:
                        quality["跨文件重复"] += 1
                        continue
                    if since <= when < until:
                        file_rows.add(line)
                        rows.append((when, row))
        except (OSError, EOFError):
            quality["读取未完成的文件"] += 1
        previous_files.update(file_rows)
    rows.sort(key=lambda pair: pair[0])
    return rows, quality


def fraction(a, b):
    return f"{a}/{b} ({a/b:.1%})" if b else "n/a (0 条)"


def latencies(rows):
    ms = sorted(r["ms"] for r in rows if isinstance(r.get("ms"), (int, float)) and not r.get("cache"))
    if not ms:
        return "n/a"
    p95, p99 = (ms[int(p * (len(ms) - 1))] for p in (.95, .99))
    return f"{statistics.median(ms):.1f}/{p95:.1f}/{p99:.1f} ms (n={len(ms)})"


def size_group(n):
    return "1–3" if n <= 3 else "4–8" if n <= 8 else "9–15" if n <= 15 else "16+"


def overview(rows, samples, predictions, attribution):
    by_event = defaultdict(list)
    by_day = defaultdict(Counter)
    for time, row in rows:
        by_event[row["event"]].append(row)
        by_day[time.date()][row["event"]] += 1
    commits, decisions, forecasts = (by_event[e] for e in ("commit", "decision", "prediction"))
    old = [r["decision"] for r in commits if r.get("decision")]
    normal = [d for d in old if not d.get("prediction")]
    changed = [d for d in normal if d.get("changed")]
    picked = Counter(d["ai_pos"] + 1 for d in old if d.get("prediction") and isinstance(d.get("ai_pos"), int))
    fresh = sum(r.get("used") is True and bool(r.get("cands")) for r in forecasts)
    print(f"事件：打分 {len(decisions)}；上屏 {len(commits)}；联想 {len(forecasts)}；"
          f"跳过 {len(by_event['skipped'])}；服务事件 {len(by_event['service'])}；错误 {len(by_event['error'])}")
    print(f"打分非缓存中位/P95/P99：{latencies(decisions)}；晚回复 {sum(r.get('used') is False for r in decisions)}；"
          f"缓存命中 {sum(r.get('cache') is True for r in decisions)}")
    print(f"联想中位/P95/P99：{latencies(forecasts)}；晚回复 {sum(r.get('used') is False for r in forecasts)}")
    reasons = Counter(r["dialogue_status"] if re.fullmatch("[a-z_]{1,20}", str(r["dialogue_status"])) else "其他"
                      for r in forecasts if "dialogue_status" in r)
    if reasons:
        print("对话上下文：", dict(reasons))
    guesses = defaultdict(list)
    for r in commits:
        if isinstance(r.get("predicted"), dict):
            guesses["结合对话" if r["predicted"].get("dialogue") else "普通"].append(r["predicted"].get("place"))
    for kind, places in guesses.items():
        print(f"下一个词（选中或自己打出）在{kind}联想里：第 1 个 {fraction(places.count(0), len(places))}，"
              + "，".join(f"前 {k} 个 {fraction(sum(p is not None and p < k for p in places), len(places))}" for k in (3, 7)))
    skipped = Counter(r.get("reason") if r.get("reason") in ("late", "model loading") else "其他"
                      for r in by_event["skipped"])
    print(f"跳过原因：{dict(skipped)}")
    print(f"旧归因：普通 {len(normal)}，联想 {sum(d.get('prediction') is True for d in old)}，"
          f"未归因 {len(commits)-len(old)}；改首 {len(changed)}，"
          f"选 AI 首/原首 {sum(bool(d.get('ai_first')) for d in changed)}/{sum(bool(d.get('rime_first')) for d in changed)}；"
          f"纠错/生成 {sum(bool(d.get('correction')) for d in normal)}/{sum(bool(d.get('generated')) for d in normal)}")
    print(f"严格近似：候选上屏 {len(samples)}，联想 {len(predictions)}，"
          f"未知 {len(commits)-len(samples)-len(predictions)}。分项：{dict(attribution)}")
    observed = Counter(r["selection"]["source"] for r in commits if isinstance(r.get("selection"), dict)
                       and r["selection"].get("source") in ("rime", "correction", "generated", "prediction"))
    if observed:
        print(f"librime 单段上屏直接观测（无需决策缓存）：{dict(observed)}。")
    print(f"联想 5→3（按模型原始输出位置，非面板位置）：按时非空 {fresh}；"
          f"旧归因 {dict(sorted(picked.items()))}，严格 {dict(sorted(Counter(p+1 for _, p in predictions).items()))}；"
          f"会移除的已选项 {sum(p >= 3 for _, p in predictions)}。")
    sizes, word_sizes, ranks = defaultdict(Counter), defaultdict(Counter), Counter()
    for sample in samples:
        for group in (sizes[size_group(len(sample.keys))], word_sizes[len(sample.target)]):
            group["n"] += 1
            group["gen"] += any(c and c.source == "generated" for c in sample.menu)
            group["picked_gen"] += sample.source == "generated"
        ranks[sample.baseline + 1] += 1
    context = Counter()
    for r in decisions:
        context["有上文" if r.get("ctx") else "无上文"] += 1
    print("严格样本按键数（总/建议生成/选生成）：",
          "，".join(f"{k}={v['n']}/{v['gen']}/{v['picked_gen']}"
                   for k, v in sorted(sizes.items(), key=lambda item: int(item[0].split("–")[0].rstrip("+")))))
    print("严格样本字数→数量：", dict(sorted((n, v["n"]) for n, v in word_sizes.items())),
          "；推测上屏位置→数量：", dict(sorted(ranks.items())), "；打分上文：", dict(context))
    print("每日（打分/上屏/联想）：",
          "，".join(f"{day} {c['decision']}/{c['commit']}/{c['prediction']}" for day, c in sorted(by_day.items())))
    corrections = Counter((size_group(len(s.keys)), edit_kind(s.keys, s.correction))
                          for s in samples if s.source == "correction")
    print(f"严格可关联的纠错按键串长度/编辑类型：{dict(corrections)}。仅统计被选项，不能估计误纠率。")


def idle_runs(rows):
    """Gather request times from observable model loads to stop or end of data."""
    runs, run = [], None
    actual = Counter()
    pending = None
    for when, row in rows:
        event = row["event"]
        if event == "service":
            what = row.get("what")
            if what == "model loaded":
                actual["加载"] += 1
                if run is None:
                    run = [when, []]
                pending = None
            elif what == "model unloaded (idle)":
                actual["空闲释放"] += 1
                pending = "idle"
            elif what in ("start", "stop"):
                if run:
                    runs.append((*run, when, what == "start"))
                run = None
                pending = "startup" if what == "start" else None
        elif event in ("decision", "prediction", "skipped"):
            loading = event == "skipped" and row.get("reason") == "model loading"
            if loading:
                actual["释放后跳过" if pending == "idle" else "其他加载跳过"] += 1
            if run:
                needs_model = not row.get("cache") and not (event == "skipped" and not loading)
                run[1].append((when, needs_model, loading))
    if run:
        runs.append((*run, rows[-1][0], True))
    return runs, actual


def simulate_idle(runs, minutes):
    """Approximate elapsed-time policy; no inference, and no assumption that a commit is a request."""
    resident = 0.0
    cold = observed_loading_while_warm = 0
    for start, requests, end, _ in runs:
        previous, loaded = start, True
        cold_until_recovered = False
        for time, needs_model, loading in requests:
            gap = (time - previous).total_seconds() / 60
            if loaded:
                resident += min(minutes, gap)
                loaded = gap <= minutes
            if not loaded and needs_model:
                cold += 1
                loaded = True  # charge the first miss; ensuing observed loading events are grouped below
                cold_until_recovered = loading
            elif not loading:
                cold_until_recovered = False
            elif not cold_until_recovered:
                observed_loading_while_warm += 1
            previous = time
        if loaded:
            gap = min(minutes, (end - previous).total_seconds() / 60)
            resident += gap
    return resident, cold, observed_loading_while_warm


def longest_request_gap(runs):
    longest = 0.0
    for start, requests, end, _ in runs:
        timestamps = [start, *(t for t, _, _ in requests), end]
        longest = max(longest, max((b - a).total_seconds() / 60 for a, b in zip(timestamps, timestamps[1:])))
    return longest


def report_idle(rows, gpu_gib):
    runs, actual = idle_runs(rows)
    print(f"\n空闲策略模拟：{len(runs)} 段可见模型加载起点，尾部截断 {sum(r[-1] for r in runs)}；实际 {dict(actual)}")
    baseline = simulate_idle(runs, 30)
    longest = longest_request_gap(runs)
    for minutes in (30, 45, 60, 90):
        resident, cold, avoided = simulate_idle(runs, minutes)
        extra = resident - baseline[0]
        bound = max(0.0, min(minutes, longest) - 30)
        cost = f"，约 {extra * gpu_gib:.0f} GiB·分钟" if gpu_gib is not None else ""
        print(f"  {minutes} 分钟：模拟冷启动 {cold}（减少 {baseline[1]-cold}），"
              f"预计少跳过 {max(0, avoided-baseline[2])} 次请求，额外驻留 {extra:.0f} 分钟{cost}，"
              f"单段额外最长上界 {bound:.0f} 分钟")
    print("  模型只按日志可见请求续期，未模拟系统睡眠和约 1 分钟的轮询；冷启动次数是估计。")


def report_replay(samples):
    print("\n生成过滤（同一记录菜单，仅删除生成；前 3 指重建位置，不是面板）：")
    if not samples:
        print("  无可回放样本")
        return
    split = samples[int(.8 * len(samples))].time
    for label, selected in (("全段", samples), ("末 20%", [s for s in samples if s.time >= split])):
        print(f"  {label}：")
        for name, mode, limit in FILTERS:
            m = metrics((s, filter_menu(s, mode, limit)) for s in selected)
            print(f"    {name:5} n={m['n']} 生成项={m['gen']} 前3有生成={m['gen3']} 原候选后移={m['displaced']} "
                  f"已选生成保留={m['gen_kept']} 前1/2/3/5="
                  + "/".join(f"{m[f'top{k}']}(+{m[f'gain{k}']}/−{m[f'loss{k}']})" for k in (1, 2, 3, 5)))

    plain = [s for s in samples if s.source == "rime"]
    if not plain:
        print("\n个人词频：无可回放普通上屏")
        return
    past = set()
    repeat = opportunity = 0
    for s in plain:
        key = s.keys, s.target
        repeat += key in past
        opportunity += key in past and s.baseline != 0 and s.menu[0] is not None and s.menu[0].source == "rime"
        past.add(key)
    tune = plain[int(.6 * len(plain))].time
    test = plain[int(.8 * len(plain))].time
    print(f"\n个人词频：普通样本 {len(plain)}，已见同键同词 {repeat}，可提升首位的重复样本至多 {opportunity}。")
    options = [("基线", 0, 1, 7, False, False)]
    for alpha in (.25, .5, 1):
        options.extend((f"{name}/{alpha:g}", alpha, 1, 7, local, alts)
                       for name, local, alts in (("生命周期内", True, False),
                                                 ("跨生命周期", False, False), ("只记改选", False, True)))
    options.extend((f"会话内相关上文/{alpha:g}", alpha, 1, 7, True, False, True) for alpha in (.5, 1))
    development = []
    for option in options:
        name, *params = option
        dev = metrics((s, menu) for s, menu in memory_replay(samples, *params) if tune <= s.time < test)
        development.append((dev["gain1"] - dev["loss1"], option))
        print(f"  调参 {name:14} n={dev['n']} 首选 {dev['top1']}（+{dev['gain1']}/−{dev['loss1']}）")
    _, best = max(development, key=lambda choice: choice[0])  # baseline wins ties
    print(f"  调参选定：{best[0]}。以下留出结果供核对，不用来重新选参数。")
    for option in options:
        name, *params = option
        result = metrics((s, menu) for s, menu in memory_replay(samples, *params) if s.time >= test)
        print(f"  留出 {name:14} 首选 {fraction(result['top1'], result['n'])}"
              f"（+{result['gain1']}/−{result['loss1']}），"
              f"前3 {fraction(result['top3'], result['n'])}（+{result['gain3']}/−{result['loss3']}）。")
    print("  相关上文对照按同键历史的二字重叠加分，未调用模型；生命周期内不等于窗口内。"
          "先评估后学习，回放仅比较日志可重建的候选。")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    state = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state"))
    p.add_argument("--log-dir", type=Path, default=state / "aipinyin")
    date = p.add_mutually_exclusive_group()
    date.add_argument("--days", type=int, default=7)
    date.add_argument("--since", type=datetime.fromisoformat)
    p.add_argument("--until", type=datetime.fromisoformat)
    p.add_argument("--gpu-gib", type=float, help="用于估计显存驻留代价的实测进程 GiB")
    p.add_argument("--summary-only", action="store_true", help="只打印使用统计和空闲模拟，略过排序回放")
    args = p.parse_args()
    until = args.until or datetime.now()
    since = args.since or until - timedelta(days=args.days)
    if since.tzinfo is not None or until.tzinfo is not None or since >= until:
        p.error("需要不带时区的本地时间，且起点早于终点")
    rows, quality = load_window(args.log_dir, since, until)
    print(f"本地时间 [{since.isoformat()}, {until.isoformat()})；读取质量 {dict(quality)}")
    if not rows:
        print("没有可分析日志。")
        return
    print(f"实际事件 {rows[0][0].isoformat()} 至 {rows[-1][0].isoformat()}，共 {len(rows)} 条。")
    samples, predictions, attribution = attribute(rows)
    overview(rows, samples, predictions, attribution)
    report_idle(rows, args.gpu_gib)
    if not args.summary_only:
        report_replay(samples)


if __name__ == "__main__":
    main()
