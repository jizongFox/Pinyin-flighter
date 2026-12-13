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
        self.han = torch.tensor(sorted(set(itertools.chain(*self.table.values()))), device=scorer.device)

    @torch.inference_mode()
    def predict(self, ctx: str, k: int = 5, first: int = 10, second: int = 5, *,
                deadline: float | None = None) -> list[str]:
        """What may come next after ctx, before any key ("联想"): the most likely next tokens of standard
        characters, and the best `second` of them each followed by its best 3; best k by log-prob.
        Evaluated in eval/predict_eval.py."""
        start = time.monotonic()
        kv, lp, _ = self.s.prefix(ctx)
        top = lp[self.han].topk(first)
        ids, s1 = self.han[top.indices].tolist(), top.values.tolist()
        out = [(self.s.tok.decode([t]), s) for t, s in zip(ids, s1)]
        n = min(second, len(ids))
        # The extension costs another forward pass. Reserve 4 ms for decoding and IPC.
        # A two-token log probability cannot beat its own first token.
        now = time.monotonic()
        if deadline is not None and deadline - now < max(0.012, now - start) + 0.004:
            n = 0
        if n:
            cache = DynamicCache(ddp_cache_data=[(kk.expand(n, -1, -1, -1), vv.expand(n, -1, -1, -1)) for kk, vv in kv],
                                 config=self.s.model.config)
            x = torch.tensor([[t] for t in ids[:n]], device=self.s.device)
            lp2 = torch.log_softmax(self.s.model(input_ids=x, cache=cache).logits[:, -1].float(), -1)[:, self.han]
            top2 = lp2.topk(3)
            for i in range(n):
                for t, s in zip(self.han[top2.indices[i]].tolist(), top2.values[i].tolist()):
                    out.append((self.s.tok.decode([ids[i], t]), s1[i] + s))
        seen: list[str] = []
        for text, _ in sorted(out, key=lambda c: -c[1]):
            if text not in seen:
                seen.append(text)
        return seen[:k]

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


class Hyp:
    """Text spelling a prefix of the pinyin: token ids after the context and their summed log-prob.
    Once run through the model: kv = its tokens' keys/values (layers, 2, heads, tokens, dim) and
    lp = log-probs of the token that may follow."""

    __slots__ = ("score", "toks", "parent", "kv", "lp")

    def __init__(self, score: float, toks: tuple[int, ...], parent: "Hyp | None"):
        self.score, self.toks, self.parent = score, toks, parent
        self.kv: torch.Tensor | None = None
        self.lp: torch.Tensor | None = None


class Lattice:
    """Incremental search for one context, for input typed one letter at a time.

    at[p] = the best `beam` hypotheses (distinct texts) spelling exactly the first p letters. at[p]
    depends only on those p letters, so a new letter only adds at[len], built from at[q] (q < len)
    and the tokens reading s[q:len]. A hypothesis is run through the model (one batched step for
    all that need it) only when a later position needs to know what may follow it; `pending()`
    does that for the newest position, so it can run after the reply, before the next key.
    """

    def __init__(self, gen: Generator, ctx: str, beam: int = 4):
        self.g, self.beam, self.ctx = gen, beam, ctx
        kv, lp, self.C = gen.s.prefix(ctx)
        self.ctx_kv = torch.stack([torch.stack([k, v]) for k, v in kv])  # (layers, 2, 1, heads, C, dim)
        root = Hyp(0.0, (), None)
        root.lp = lp
        root.kv = self.ctx_kv[:, :, 0, :, :0]
        self.s, self.at = "", [[root]]
        self.ids: dict[str, tuple[torch.Tensor, list[int]]] = {}
        self.texts: dict[tuple[int, ...], str] = {}
        self.forward_ms = 0.0

    def _ids(self, py: str):
        if py not in self.ids:
            lst = self.g.table.get(py, [])
            self.ids[py] = (torch.tensor(lst, dtype=torch.long, device=self.g.s.device), lst)
        return self.ids[py]

    def _text(self, toks: tuple[int, ...]) -> str:
        if toks not in self.texts:
            self.texts[toks] = self.g.s.tok.decode(list(toks))
        return self.texts[toks]

    @torch.inference_mode()
    def expand(self, hyps: list[Hyp]) -> None:
        """Run hyps (whose parents have been run) through the model in one batched step."""
        t = time.perf_counter()
        model, C, n = self.g.s.model, self.C, len(hyps)
        lens = [len(h.toks) - 1 for h in hyps]  # tokens before the last, kept by the parent
        L = max(lens)
        layers, _, _, heads, _, dim = self.ctx_kv.shape
        past = self.ctx_kv.new_zeros(layers, 2, n, heads, C + L, dim)
        past[:, :, :, :, :C] = self.ctx_kv
        mask = torch.zeros(n, 1, 1, C + L + 1, dtype=model.dtype, device=past.device)
        for i, (h, li) in enumerate(zip(hyps, lens)):  # right-aligned; the gap is masked out
            if li:
                past[:, :, i, :, C + L - li:] = h.parent.kv
            mask[i, 0, 0, C:C + L - li] = torch.finfo(model.dtype).min
        cache = DynamicCache(ddp_cache_data=[(past[l, 0], past[l, 1]) for l in range(layers)], config=model.config)
        x = torch.tensor([[h.toks[-1]] for h in hyps], device=past.device)
        pos = torch.tensor([[C + li] for li in lens], device=past.device)
        logits = model(input_ids=x, attention_mask={"full_attention": mask}, position_ids=pos,
                       cache=cache, use_cache=True).logits[:, -1].float()
        lp = torch.log_softmax(logits, -1)
        K = torch.stack([layer.keys for layer in cache.layers])  # (layers, n, heads, C+L+1, dim)
        V = torch.stack([layer.values for layer in cache.layers])
        for i, (h, li) in enumerate(zip(hyps, lens)):
            a = C + L - li
            h.kv = torch.stack([K[:, i, :, a:], V[:, i, :, a:]], 1)
            h.lp = lp[i]
        self.forward_ms += (time.perf_counter() - t) * 1000

    def _select(self, s: str, p: int) -> list[Hyp]:
        cand = []
        for q in range(max(0, p - self.g.maxlen), p):
            if not self.at[q]:
                continue
            ids, lst = self._ids(s[q:p])
            if not lst:
                continue
            rows = torch.stack([h.lp for h in self.at[q]])[:, ids].tolist()
            for h, row in zip(self.at[q], rows):
                cand += [(h.score + v, h, tid) for v, tid in zip(row, lst)]
        cand.sort(key=lambda c: -c[0])
        out, seen = [], set()
        for score, h, tid in cand:
            toks = h.toks + (tid,)
            text = self._text(toks)
            if text not in seen:  # another tokenization of the same text only wastes a place
                seen.add(text)
                out.append(Hyp(score, toks, h))
                if len(out) == self.beam:
                    break
        return out

    def update(self, s: str, until: float | None = None) -> bool:
        """Bring the lattice to input s (reusing the common prefix with the last input). False if
        time.monotonic() passed `until` first; what was done is kept for the next call."""
        keep = len(os.path.commonprefix([self.s, s]))
        del self.at[keep + 1:]
        self.s = s[:keep]
        for p in range(keep + 1, len(s) + 1):
            if until is not None and time.monotonic() > until:
                return False
            need = [h for q in range(max(0, p - self.g.maxlen), p) if self._ids(s[q:p])[1]
                    for h in self.at[q] if h.lp is None]
            if need:
                self.expand(need)
            self.at.append(self._select(s, p))
            self.s = s[:p]
        return True

    def results(self, k: int = 8) -> list[tuple[str, float]]:
        """Texts spelling the whole input, best first."""
        return [(self._text(h.toks), h.score) for h in sorted(self.at[-1], key=lambda h: -h.score)[:k]]

    def pending(self) -> None:
        """Run every hypothesis that a later letter may extend and has not been run yet through the
        model (e.g. while waiting for the next key), so the next key needs only a lookup."""
        n = len(self.s)
        need = [h for q in range(max(1, n - self.g.maxlen + 1), n + 1) for h in self.at[q] if h.lp is None]
        if need:
            self.expand(need)
