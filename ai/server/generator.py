"""Generate Chinese text for a pinyin string with the LM (pinyin-constrained beam search).

Starting after the context, each hypothesis is extended only with tokens made of Chinese characters
whose reading continues the typed pinyin exactly (all readings of polyphones, any syllable split).
The search is token-synchronous, but a hypothesis competes only with others that have consumed the
same amount of pinyin (fewer letters consumed = fewer log-probs summed = an unfairly high score):
at most `beam` per position in the pinyin, `total` in all. Evaluated in eval/gen_eval.py.
"""

import itertools
import math
import os
import re
import time
from functools import lru_cache
from pathlib import Path

import torch
from pypinyin import Style, pinyin
from transformers import DynamicCache

HAN = re.compile(r"^[\u4e00-\u9fff]+$")


@lru_cache(maxsize=None)
def readings(ch: str) -> tuple[str, ...]:
    return tuple(r for r in pinyin(ch, style=Style.NORMAL, heteronym=True)[0] if r.isascii() and r.isalpha())


RIME_CHARS = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "fcitx5/rime/cn_dicts/8105.dict.yaml"


def standard_chars(path: Path = RIME_CHARS) -> set[str] | None:
    """The 8105 characters of the Table of General Standard Chinese Characters, from rime-ice's
    dictionary installed by the Rime layer; None if it is not there."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    return {f[0] for f in (l.split("\t", 1) for l in lines) if len(f) == 2 and len(f[0]) == 1} or None


def simplified(text: str, chars: set[str] | None) -> bool:
    """Only standard simplified characters: no traditional or Japanese forms (they were ~5% of
    what the model generated, and none of the intended text in the eval). Without the 8105 list,
    the 6763 characters of GB2312 (which also has a few traditional ones, e.g. 後)."""
    if chars is not None:
        return all(c in chars for c in text)
    try:
        text.encode("gb2312")
        return True
    except UnicodeEncodeError:
        return False


def token_table(tok) -> dict[str, list[int]]:
    """pinyin string (no separators) -> ids of tokens made of Chinese characters that read so."""
    chars = standard_chars()
    table: dict[str, list[int]] = {}
    for tid in range(len(tok)):
        text = tok.decode([tid])
        if not HAN.match(text) or len(text) > 6 or not simplified(text, chars):
            continue
        for combo in itertools.islice(itertools.product(*(readings(c) for c in text)), 16):
            table.setdefault("".join(combo), []).append(tid)
    return table


class Generator:
    def __init__(self, scorer, beam: int = 4, total: int = 32):
        self.s, self.beam, self.total = scorer, beam, total
        self.table = token_table(scorer.tok)
        self.maxlen = max(map(len, self.table))

    def allowed(self, s: str) -> list[tuple[torch.Tensor, list[int]]]:
        """For each position in s: token ids that fit there, and where each one ends."""
        out = []
        for pos in range(len(s)):
            ids, ends = [], []
            for L in range(1, min(self.maxlen, len(s) - pos) + 1):
                for tid in self.table.get(s[pos:pos + L], ()):
                    ids.append(tid)
                    ends.append(pos + L)
            out.append((torch.tensor(ids, dtype=torch.long, device=self.s.device), ends))
        return out

    @torch.inference_mode()
    def generate(self, ctx: str, s: str, k: int = 8, until: float | None = None) -> list[tuple[str, float]] | None:
        """Up to k (text, log-prob) spelling exactly s, best first; None if time.monotonic() passed `until`."""
        allowed = self.allowed(s)
        kv, next_lp, _ = self.s.prefix(ctx)
        beams = [(0.0, 0, [])]  # (score, position in s, token ids)
        lp_rows = next_lp[None]
        cache = None
        finished: dict[str, float] = {}
        for _ in range(len(s)):
            if until is not None and time.monotonic() > until:
                return None
            cand = []
            for bi, (score, pos, toks) in enumerate(beams):
                ids, ends = allowed[pos]
                if len(ids) == 0:
                    continue
                lps = lp_rows[bi, ids].tolist()
                cand += [(score + lp, bi, tid, end) for lp, tid, end in zip(lps, ids.tolist(), ends)]
            if not cand:
                break
            cand.sort(key=lambda c: -c[0])
            worst_kept = sorted(finished.values(), reverse=True)[k - 1] if len(finished) >= k else -math.inf
            new, rows, at = [], [], [0] * len(s)
            for score, bi, tid, end in cand:
                if score <= worst_kept:
                    break  # scores only go down from here
                if end < len(s) and at[end] >= self.beam:
                    continue
                toks = beams[bi][2] + [tid]
                if end == len(s):
                    text = self.s.tok.decode(toks)
                    finished[text] = max(score, finished.get(text, -math.inf))
                else:
                    at[end] += 1
                    new.append((score, end, toks))
                    rows.append(bi)
                if len(new) >= self.total:
                    break
            if not new:
                break
            if cache is None:
                cache = DynamicCache(ddp_cache_data=[(kk.expand(len(rows), -1, -1, -1), vv.expand(len(rows), -1, -1, -1))
                                                     for kk, vv in kv], config=self.s.model.config)
            else:
                cache.reorder_cache(torch.tensor(rows, device=self.s.device))
            x = torch.tensor([[t[-1]] for _, _, t in new], device=self.s.device)
            logits = self.s.model(input_ids=x, cache=cache, use_cache=True).logits[:, -1].float()
            lp_rows = torch.log_softmax(logits, -1)
            beams = new
        return sorted(finished.items(), key=lambda kv_: -kv_[1])[:k]
