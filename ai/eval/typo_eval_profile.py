"""Evaluate repeated one-edit preferences chronologically, optionally export local rules."""

import argparse
import json
import math
import os
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

from usage_eval import load_window
from usage_replay import attribute, build_menu
from typo_profile import adjusted_penalty, learn


def replay(sample, decision, beta, profile):
    raw = decision['cands']
    cands = [dict(c, penalty=adjusted_penalty(profile, sample.keys, c.get('note'), c.get('penalty', 0)))
             for c in raw]
    if all(a.get('penalty', 0) == b['penalty'] for a, b in zip(raw, cands)):
        return sample.menu
    scores = [c['lm'] - beta * math.log1p(c['rime_rank']) - c['penalty'] for c in cands]
    own = [scores[i] for i, c in enumerate(cands) if not c.get('note')]
    cor = [scores[i] for i, c in enumerate(cands) if c.get('note')]
    # Logged scores are rounded. Preserve the exact order within each group.
    order = list(decision['order'])
    boosted = {i for i, c in enumerate(cands) if c['penalty'] != raw[i].get('penalty', 0)}
    for pos, i in enumerate(order):
        if i in boosted:
            while pos and order[pos - 1] not in boosted and scores[i] > scores[order[pos - 1]]:
                order[pos - 1], order[pos] = i, order[pos - 1]
                pos -= 1
    return build_menu(dict(decision, cands=cands, order=order, margin=round(max(cor) - max(own), 2)), beta)


def evaluate(rows, include_manual=False):
    records = []
    attribute(rows, on_sample=lambda s, d, b: records.append((s, d, b)))
    records = [(s, d, b) for s, d, b in records if not d.get('personalized')]
    split = len(records) * 7 // 10
    edits = []
    if include_manual:
        from typing_replay import manual_edit, sequences
        edits = [(s.time, edit) for s, history, _, _ in sequences(rows) if (edit := manual_edit(s, history))]
    prior = [edit for t, edit in edits if split and t < records[split][0].time]
    profile = learn((s for s, _, _ in records[:split]), prior)
    if include_manual:
        print(f'训练段手改佐证 {len(prior)} 条，全量 {len(edits)} 条')
    counts = Counter()
    for sample, decision, beta in records[split:]:
        menu = replay(sample, decision, beta, profile)
        counts['验证'] += 1
        counts['纠错上屏'] += sample.source == 'correction'
        counts['调整打分'] += menu is not sample.menu
        for i, label in enumerate(('首选变化', '第二项变化')):
            old = sample.menu[i] if i < len(sample.menu) else None
            new = menu[i] if i < len(menu) else None
            counts[label] += (old and old.text) != (new and new.text)
        pos = next((i for i, c in enumerate(menu) if c and c.text == sample.target), math.inf)
        counts['已选词提前'] += pos < sample.baseline
        counts['已选词后移或消失'] += pos > sample.baseline
    print(f'训练 {split} 条，得到 {len(profile)} 条模式。后 30% 按时间验证（分数有舍入）', dict(counts))
    return learn((s for s, _, _ in records), (edit for _, edit in edits))


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--log-dir', type=Path, default=Path(os.getenv('XDG_STATE_HOME', Path.home() / '.local/state')) / 'aipinyin')
    p.add_argument('--days', type=int, default=14)
    p.add_argument('--include-manual', action='store_true', help='corroborate selected corrections with likely manual edits')
    p.add_argument('--output', type=Path, help='new private JSON file, never overwrite')
    args = p.parse_args()
    now = datetime.now()
    rows, quality = load_window(args.log_dir, now - timedelta(days=args.days), now)
    edits = evaluate(rows, args.include_manual)
    print(f'全量可用模式 {len(edits)} 条，读取质量', dict(quality))
    if args.output:
        if not edits:
            p.error('没有足够的可用纠错记录')
        os.umask(0o077)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open('x', encoding='utf-8') as f:
            f.write(json.dumps(sorted(edits)) + '\n')
