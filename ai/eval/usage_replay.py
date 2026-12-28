"""Replay candidate slots from decision logs. A slot is not a confirmed panel position."""

import math
import re
import sys
from collections import Counter, OrderedDict, defaultdict, deque
from dataclasses import dataclass
from datetime import datetime
from itertools import pairwise
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "server"))
from generation_policy import GEN_RANK, display_indices, keep_generated  # noqa: E402


CORRECTION_FLOOR = -12  # correction_min_margin in rime/aipinyin.yaml; logs before 2026-12-28 had none


@dataclass(frozen=True)
class Candidate:
    text: str
    source: str
    score: float


@dataclass(frozen=True)
class Sample:
    time: datetime
    session: int  # service lifetime, not an input window
    keys: str
    target: str
    source: str
    menu: tuple[Candidate | None, ...]
    baseline: int
    own: tuple[Candidate, ...]
    context: str
    correction: str


def build_menu(decision: dict, beta: float) -> tuple[Candidate | None, ...] | None:
    """Approximate Lua's insertion rules. None slots are unlogged Rime entries.

    Do not guess the identity of generated candidates at an ambiguous rounded-score tie.
    A legacy cache hit without generation metadata also cannot be safely replayed.
    """
    raw = decision.get("cands", [])
    order = decision.get("order", [])
    if (not isinstance(raw, list) or not raw or not isinstance(order, list)
            or any(not isinstance(i, int) for i in order) or sorted(order) != list(range(len(raw)))
            or any(not isinstance(c, dict) or not isinstance(c.get("text"), str) or not isinstance(c.get("note", ""), str)
                   or not isinstance(c.get("lm"), (int, float))
                   or not isinstance(c.get("rime_rank"), int) or not 0 <= c["rime_rank"] < 20
                   or not isinstance(c.get("penalty", 0), (int, float)) for c in raw)):
        return None
    generated = decision.get("generated") or {}
    if decision.get("cache") and not generated and decision.get("generation_requested") is not False:
        return None
    cands = [Candidate(c["text"], "correction" if c.get("note") else "rime",
                       c["lm"] - beta * math.log1p(c["rime_rank"]) - c.get("penalty", 0))
             for c in raw]
    own_indices = [i for i, c in enumerate(cands) if c.source == "rime"]
    if not own_indices:  # Lua uses the unknown first candidate's script in this case.
        return None
    own_indices.sort(key=lambda i: raw[i]["rime_rank"])
    slots = [raw[i]["rime_rank"] for i in own_indices]
    if len(set(slots)) != len(slots):
        return None
    menu = [None] * (slots[-1] + 1)
    if decision.get("ctx"):
        own_indices = [i for i in order if cands[i].source == "rime"]
    own = [cands[i] for i in own_indices]
    for slot, c in zip(slots, own):
        menu[slot] = c

    correction = None
    for pos, i in enumerate(order):
        if cands[i].source != "correction":
            continue
        margin = decision.get("margin")
        keys, note = decision.get("input", ""), raw[i]["note"]
        initials = (raw[i].get("penalty") == 0 and isinstance(keys, str)
                    and re.search(r"[bpmfdtnlgkhjqxrzcsyw]{3}$", keys)
                    and keys[:-3] == note[:-3] and edit_kind(keys, note) == "相邻交换")
        if initials and (not isinstance(margin, (int, float)) or margin < 3):
            break
        same_prefix = len(cands[i].text) > 3 and cands[i].text[:-3] == own[0].text[:-3]
        if pos == 0 and isinstance(margin, (int, float)) and margin > 4 and (not initials or same_prefix):
            at = slots[0]
        elif pos < 2 and (not isinstance(margin, (int, float)) or margin >= CORRECTION_FLOOR):
            at = slots[1] if len(slots) > 1 else slots[-1] + 1
        else:
            break
        correction = cands[i]
        menu.insert(at, correction)
        break

    positions = generated.get("shown", [])
    if (not isinstance(positions, list) or any(not isinstance(p, int) for p in positions)
            or positions != sorted(set(positions))):
        return None
    texts, scores = generated.get("cands", []), generated.get("lm", [])
    if (not isinstance(texts, list) or not isinstance(scores, list)
            or len(texts) != len(scores) or len(positions) > len(texts)
            or any(p < i or p - i > len(own) for i, p in enumerate(positions))
            or any(not isinstance(t, str) for t in texts)
            or any(not isinstance(s, (int, float)) for s in scores)):
        return None
    ranked = sorted(range(len(texts)), key=lambda i: -scores[i])
    # Newer logs can carry exact indices into the unrounded candidate ordering.
    indices = generated.get("shown_indices")
    if indices is None:
        boundary = ranked[:len(positions) + 1] if positions else []
        if any(scores[a] == scores[b] for a, b in pairwise(boundary)):
            return None
        indices = ranked[:len(positions)]
    if (not isinstance(indices, list) or len(indices) != len(positions)
            or any(not isinstance(i, int) or not 0 <= i < len(texts) for i in indices)
            or len(set(indices)) != len(indices)):
        return None

    def index_of(candidate):
        return next(i for i, item in enumerate(menu) if item is candidate)

    previous = None
    for seen, (pos, i) in enumerate(zip(positions, indices)):
        text = texts[i]
        if any(c and c.text == text for c in menu):
            continue
        before = pos - seen
        at = (index_of(own[before]) if before < len(own)
              else max(index_of(own[-1]), index_of(previous) if previous else -1) + 1)
        if correction is not None:
            at = max(at, index_of(correction) + 1)
        previous = Candidate(text, "generated", scores[i] - beta * math.log1p(GEN_RANK) - generated.get("penalty", 2))
        menu.insert(at, previous)
    return tuple(menu)


def attribute(rows, *, on_sample=None):
    """Prefer exact request IDs. For legacy logs, only try the unambiguous adjacent request."""
    latest = None
    service = 0
    beta = 3.0
    histories = Counter()
    traced = OrderedDict()
    counts = Counter()
    samples, predictions = [], []
    for time, row in rows:
        event = row["event"]
        if event == "service" and row.get("what") in ("start", "stop", "model unloaded (idle)"):
            latest = None
            histories.clear()
            traced.clear()
            if row["what"] in ("start", "stop"):
                service += 1
            if row["what"] == "start":
                beta = row.get("beta", 3.0)
        elif event in ("decision", "prediction", "skipped", "error"):
            latest = time, row
            if event == "decision" and isinstance(row.get("input"), str):
                histories[row["input"]] += 1
            if event in ("decision", "prediction") and isinstance(row.get("trace"), str):
                traced[row["trace"]] = latest
                if len(traced) > 64:
                    traced.popitem(last=False)
        elif event == "commit":
            request = latest
            if "trace" in row:
                request = traced.get(row["trace"]) if isinstance(row["trace"], str) else None
                outcome = (match_commit(time, row, request, histories, service, beta)
                           if request and row.get("attribution") == "trace" else "无可靠请求关联")
            else:
                outcome = match_commit(time, row, request, histories, service, beta)
            if isinstance(outcome, Sample):
                if on_sample is not None:
                    on_sample(outcome, request[1], beta)
                samples.append(outcome)
                counts[outcome.source] += 1
            elif isinstance(outcome, int):
                predictions.append((time, outcome))
                counts["prediction"] += 1
            else:
                counts[outcome] += 1
            latest = None
            histories.clear()
    return samples, predictions, counts


def match_commit(time, commit, latest, histories, service, beta):
    keys, target = commit.get("keys"), commit.get("text")
    if not isinstance(keys, str) or not isinstance(target, str):
        return "无文本"
    if latest is None or latest[1]["event"] not in ("decision", "prediction"):
        return "无相邻决策或请求跳过"
    when, decision = latest
    traced = "trace" in commit
    if not decision.get("used") or not 0 <= (time - when).total_seconds() <= (30 if traced else 5):
        return "超时或超过关联时限"
    if not traced and decision.get("trace"):
        return "上屏缺少请求标识"
    expected = commit.get("decision") or {}
    observed = commit.get("selection") or {}
    if not expected or not isinstance(expected.get("age_ms"), int):
        return "服务未归因"
    if abs((time - when).total_seconds() * 1000 - expected["age_ms"]) > 5:
        return "服务关联的是其他请求"
    if decision["event"] == "prediction":
        words = decision.get("cands", [])
        if keys == "" and expected.get("prediction") and words.count(target) == 1:
            position = words.index(target)
            if observed and observed.get("source") != "prediction":
                return "联想来源冲突"
            if position == expected.get("ai_pos"):
                return position
        return "联想来源不明"
    if not keys or decision.get("input") != keys or expected.get("prediction"):
        return "键串不一致"
    if not traced and histories[keys] > 1:
        return "同键存在多个未区分的请求"
    menu = build_menu(decision, beta)
    if menu is None:
        return "菜单或缓存无法重建"
    hits = [(i, c) for i, c in enumerate(menu) if c and c.text == target]
    source = "generated" if expected.get("generated") else "correction" if expected.get("correction") else "rime"
    if observed and observed.get("source") != source:
        return "直读来源与服务冲突"
    if len(hits) != 1 or hits[0][1].source != source:
        return "候选来源不唯一或冲突"
    pos, _ = hits[0]
    return Sample(time, service, keys, target, source, menu, pos,
                  tuple(c for c in menu if c and c.source == "rime"),
                  decision.get("ctx") or "", expected.get("correction") or "")


# Distances are log-score units. These fixed strategies are compared on the same menus.
FILTERS = (
    ("A0", "", 0), ("A1/2", "second", 2), ("A1/4", "second", 4), ("A1/6", "second", 6),
    ("A2/0", "rime2", 0), ("A2/2", "rime2", 2), ("A2/4", "rime2", 4), ("A2/8", "rime2", 8),
    ("A3/6", "short1", 6), ("A3/10", "short1", 10), ("A3/14", "short1", 14),
    ("A4", "shortcap", 1), ("组合", "rime-second-and-short", 0),
)


def filter_menu(sample, mode, limit):
    generated = [c for c in sample.menu if c and c.source == "generated"]
    scores, own, letters = [c.score for c in generated], [c.score for c in sample.own], len(sample.keys.replace("'", ""))
    kept = (display_indices(scores, own, letters, mode) if mode == "rime-second-and-short"
            else keep_generated(scores, own, letters, mode, limit))
    removed = {id(c) for i, c in enumerate(generated) if i not in kept}
    return tuple(c for c in sample.menu if id(c) not in removed)


def metrics(results):
    counts = Counter()
    for sample, menu in results:
        counts["n"] += 1
        counts["gen"] += sum(c is not None and c.source == "generated" for c in menu)
        counts["gen3"] += any(c and c.source == "generated" for c in menu[:3])
        first_generated = next((i for i, c in enumerate(menu) if c and c.source == "generated"), len(menu))
        counts["displaced"] += sum(c is not None and c.source == "rime" for c in menu[first_generated:])
        pos = next((i for i, c in enumerate(menu) if c and c.text == sample.target), math.inf)
        counts["gen_kept"] += sample.source == "generated" and pos < math.inf
        for k in (1, 2, 3, 5):
            counts[f"top{k}"] += pos < k
            counts[f"gain{k}"] += pos < k <= sample.baseline
            counts[f"loss{k}"] += sample.baseline < k <= pos
    return counts


def bigrams(text):
    return set(zip(text, text[1:]))


def edit_kind(keys, corrected):
    """Describe the correction selected; only length and edit type get reported."""
    if not isinstance(corrected, str) or keys == corrected:
        return "未知"
    if len(keys) != len(corrected):
        short, long = sorted((keys, corrected), key=len)
        i = next((i for i, (a, b) in enumerate(zip(short, long)) if a != b), len(short))
        if short != long[:i] + long[i+1:]:
            return "非单编辑"
        if i and ((long[i] == "g" and long[i-1] == "n") or (long[i] == "h" and long[i-1] in "zcs")):
            return "前后鼻音或平翘舌"
        return "漏键" if len(keys) < len(corrected) else "多键"
    diff = [i for i, (a, b) in enumerate(zip(keys, corrected)) if a != b]
    if len(diff) == 1:
        return "替换"
    if len(diff) == 2:
        a, b = diff
        if b == a+1 and keys[a] == corrected[b] and keys[b] == corrected[a]:
            return "相邻交换"
    return "非单编辑"


def memory_replay(samples, alpha, cap, days, local=False, alternatives_only=False, related=False):
    """Predict first, then update. 'local' is a service-lifetime proxy, not a window."""
    counts = {}
    examples = defaultdict(lambda: deque(maxlen=32))
    for s in samples:
        if s.source != "rime":
            continue
        key = (s.session if local else None, s.keys)

        def count_at(c):
            count, then = counts.get((key, c.text), (0, s.time))
            return count * 2 ** (-(s.time - then).total_seconds() / (days * 86400))

        history = Counter()
        if related:
            current = bigrams(s.context)
            for text, context in examples[key]:
                if overlap := current & context:
                    history[text] += len(overlap) / len(current | context)
        bonus = {c: min(cap, alpha * math.log1p(history[c.text] if related else count_at(c))) for c in s.own}
        ranking = s.own if len(set(bonus.values())) <= 1 else sorted(s.own, key=lambda c: -(c.score + bonus[c]))
        own = iter(ranking)
        # Replay only the Rime slots, with correction and generation fixed.
        menu = tuple(next(own) if c and c.source == "rime" else c for c in s.menu)
        yield s, menu
        if not alternatives_only or s.baseline != 0:
            chosen = s.menu[s.baseline]
            if related:
                examples[key].append((chosen.text, current))
            else:
                counts[key, chosen.text] = count_at(chosen) + 1, s.time
