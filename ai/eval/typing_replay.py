"""Aggregate prefix suggestions, repeated phrases and possible manual edits locally."""

import argparse
import os
from collections import Counter, deque
from datetime import datetime, timedelta
from pathlib import Path

from usage_eval import load_window
from usage_replay import attribute, build_menu
from typo_profile import signature


def sequences(rows):
    """Only adjacent single-context requests leading to a known ordinary commit."""
    samples = {s.time: s for s in attribute(rows)[0] if s.source == 'rime'}
    prediction = None
    history = deque(maxlen=64)
    beta = 3.0
    for t, row in rows:
        event = row['event']
        if event == 'decision' and row.get('used') and isinstance(row.get('input'), str):
            history.append((t, row))
            continue
        if event == 'commit' and t in samples and history:
            s = samples[t]
            if (history[-1][1]['input'] == s.keys and t - history[0][0] <= timedelta(seconds=5)
                    and all(d.get('ctx') == s.context for _, d in history)):
                words = ()
                if prediction:
                    when, p = prediction
                    if s.context and p.get('ctx') == s.context and t - when <= timedelta(seconds=5):
                        words = p['cands'][:3]
                yield s, list(history), words, beta
        if event == 'service' and row.get('what') == 'start':
            beta = row.get('beta', 3.0)
        history.clear()
        prediction = (t, row) if event == 'prediction' and row.get('used') else None


def manual_edit(sample, history):
    # A one-letter difference also occurs during normal typing. Require a divergent
    # branch, then the exact selected word under the corrected spelling in that pool.
    if not sample.context or any(d.get('personalized') for _, d in history):
        return None
    for t, d in reversed(history[:-1]):
        keys = d['input']
        if len(keys) < 4 or sample.keys.startswith(keys) or sample.time - t > timedelta(seconds=4):
            continue
        if not signature(keys, sample.keys):
            return None
        if any(c['text'] == sample.target and c.get('note') == sample.keys for c in d['cands']):
            return keys, sample.keys
        return None


def opportunities(rows):
    from completion import spelling
    counts, terms = Counter(), Counter()
    recent, previous = set(), None
    for s, history, words, beta in sequences(rows):
        if (not previous or s.session != previous.session or s.time - previous.time > timedelta(seconds=300)
                or not s.context.endswith(previous.target)):
            recent.clear()
        previous = s
        counts['普通上屏'] += 1
        if manual_edit(s, history):
            counts['有候选佐证的手改'] += 1
        if not all(s.keys.startswith(d['input']) for _, d in history):
            continue
        # Repeated long words are a proxy, not a subject classifier. Count only prior uses.
        term = (s.keys, s.target)
        if len(s.keys) >= 4:
            prefix = s.keys[:4]
            matches = [pair for pair in recent if pair[0].startswith(prefix)]
            if len(matches) == 1:
                d = next((d for _, d in history if d['input'] == prefix), None)
                menu = build_menu(d, beta) if d else None
                if menu and not any(c and c.text == matches[0][1] for c in menu[:3]):
                    counts['连续上文长词可提示'] += 1
                    if s.target == matches[0][1]:
                        counts['连续上文长词命中'] += 1
                        counts['连续上文长词最多省字母'] += len(s.keys) - 4
        if len(s.keys) >= 3:
            prefix = s.keys[:3]
            known = [pair for pair, n in terms.items() if n >= 2 and pair[0].startswith(prefix)]
            if len(known) == 1:
                d = next((d for _, d in history if d['input'] == prefix), None)
                menu = build_menu(d, beta) if d else None
                if menu and not any(c and c.text == known[0][1] for c in menu[:3]):
                    counts['长词可提示'] += 1
                    counts['长词提前命中'] += known[0] == term
        if len(s.target) >= 3 and len(s.keys) >= 6:
            if terms[term] >= 2:
                counts['重复长词'] += 1
                counts['重复长词非首位'] += s.baseline > 0
            terms[term] += 1
            recent.add(term)
        if not words:
            continue
        counts['连续输入'] += 1
        offered = False
        for _, d in history:
            prefix = d['input']
            if len(prefix) not in (2, 3):
                continue
            word = next((w for w in words if (py := spelling(w)).startswith(prefix)
                         and len(py) >= len(prefix) + 2), None)
            menu = build_menu(d, beta)
            if not word or not menu or len(menu) < 2 or any(c and c.text == word for c in menu[:3]):
                continue
            if not offered:
                counts['可提示'] += 1
                offered = True
            if prefix == s.keys and s.baseline == 2 and word != s.target:
                counts['已选第三项后移'] += 1
            if word == s.target and len(s.keys) > len(prefix):
                counts['提前命中'] += 1
                counts['最多省字母'] += len(s.keys) - len(prefix)
                break
    return counts


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--days', type=int, default=7)
    args = parser.parse_args()
    end = datetime.now()
    path = Path(os.getenv('XDG_STATE_HOME', Path.home() / '.local/state')) / 'aipinyin'
    rows, quality = load_window(path, end - timedelta(days=args.days), end)
    print(dict(opportunities(rows)), dict(quality))
