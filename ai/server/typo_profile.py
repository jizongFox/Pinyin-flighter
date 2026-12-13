"""Local, opt-in one-edit preferences. Never store whole inputs or words."""

import json
import re
from collections import defaultdict


def signature(keys, variant):
    if not variant or not re.fullmatch('[a-z]+', keys) or not re.fullmatch('[a-z]+', variant):
        return None
    i = next((i for i, (a, b) in enumerate(zip(keys, variant)) if a != b), min(len(keys), len(variant)))
    a, b = keys[i:], variant[i:]
    if a and a[1:] == b:
        return '-' + a[0]
    if b and b[1:] == a:
        return '+' + b[0]
    if a and b and a[1:] == b[1:]:
        return a[0] + '>' + b[0]
    if len(a) >= 2 and a[1::-1] + a[2:] == b:
        return '~' + a[:2]
    return None


def learn(samples, manual=()):
    evidence = defaultdict(set)
    for sample in samples:
        if sample.source == 'correction':
            edit = signature(sample.keys, sample.correction)
            if edit:
                evidence[edit].add(sample.keys)
    # A manual revision can corroborate a chosen edit, never introduce one alone.
    for keys, corrected in manual:
        edit = signature(keys, corrected)
        if edit in evidence:
            evidence[edit].add(keys)
    return frozenset(edit for edit, keys in evidence.items() if len(keys) >= 2)


def load_profile(path):
    edits = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(edits, list) or not all(isinstance(e, str) and re.fullmatch(
            r'[+-][a-z]|[a-z]>[a-z]|~[a-z]{2}', e) for e in edits):
        raise ValueError('invalid correction profile')
    return frozenset(edits)


def adjusted_penalty(profile, keys, variant, penalty):
    if profile and variant and penalty > 0 and signature(keys, variant) in profile:
        return max(0.0, penalty - 0.75)
    return penalty
