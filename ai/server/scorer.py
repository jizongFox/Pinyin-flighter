"""Score candidate continuations of a context with a causal LM.

Every request costs at most one forward pass. The context's key/value states are cached, so
while a word is being typed (same context, new candidates on every keystroke) only the
candidate tokens are computed, and single-token candidates need no forward pass at all.
"""

import math
from collections import OrderedDict

import torch
from transformers import AutoModelForCausalLM, AutoTokenizer, DynamicCache


class Scorer:
    def __init__(self, path: str, device: str = "cuda", prefix_cache_size: int = 8):
        self.device = device
        self.tok = AutoTokenizer.from_pretrained(path)
        dtype = torch.bfloat16 if device == "cuda" else torch.float32
        self.model = AutoModelForCausalLM.from_pretrained(path, dtype=dtype).to(device).eval()
        self.pad = self.tok.pad_token_id if self.tok.pad_token_id is not None else 0
        # context -> (per-layer (key, value), log-probs of the next token, context length)
        self.prefixes: OrderedDict[str, tuple] = OrderedDict()
        self.prefix_cache_size = prefix_cache_size

    def ids(self, text: str) -> list[int]:
        return self.tok(text, add_special_tokens=False).input_ids

    def _remember(self, ctx: str, cache: DynamicCache, next_logits: torch.Tensor, ctx_len: int) -> tuple:
        kv = [(layer.keys[:1, :, :ctx_len].clone(), layer.values[:1, :, :ctx_len].clone()) for layer in cache.layers]
        entry = (kv, torch.log_softmax(next_logits.float(), -1), ctx_len)
        self.prefixes[ctx] = entry
        if len(self.prefixes) > self.prefix_cache_size:
            self.prefixes.popitem(last=False)
        return entry

    def _batch(self, rows: list[list[int]]) -> tuple[torch.Tensor, torch.Tensor]:
        width = max(map(len, rows))
        x = torch.full((len(rows), width), self.pad, dtype=torch.long)
        mask = torch.zeros_like(x)
        for i, r in enumerate(rows):
            x[i, :len(r)] = torch.tensor(r)
            mask[i, :len(r)] = 1
        return x.to(self.device), mask.to(self.device)

    @torch.inference_mode()
    def prefix(self, ctx: str) -> tuple:
        """(per-layer (key, value), log-probs of the next token, length) for the context, cached."""
        entry = self.prefixes.get(ctx)
        if entry is not None:
            self.prefixes.move_to_end(ctx)
            return entry
        x = torch.tensor([self.ids(ctx or "\n")], device=self.device)
        cache = DynamicCache(config=self.model.config)
        out = self.model(input_ids=x, cache=cache, use_cache=True, logits_to_keep=1)
        return self._remember(ctx, cache, out.logits[0, -1], x.shape[1])

    @torch.inference_mode()
    def score(self, ctx: str, cands: list[str]) -> list[float]:
        """log P(cand | ctx) for each candidate, summed over the candidate's tokens."""
        toks = [self.ids(c) for c in cands]
        if ctx not in self.prefixes and max(map(len, toks)) > 1:
            return self._score_with_context(ctx, toks)
        # cached context, or single-token candidates: the context pass alone gives their probabilities
        kv, next_lp, ctx_len = self.prefix(ctx)
        scores = next_lp[torch.tensor([t[0] for t in toks], device=self.device)]
        if max(map(len, toks)) > 1:  # remaining tokens on top of the cached context
            x, mask = self._batch(toks)
            n = len(toks)
            cache = DynamicCache(ddp_cache_data=[(k.expand(n, -1, -1, -1), v.expand(n, -1, -1, -1)) for k, v in kv],
                                 config=self.model.config)
            full_mask = torch.cat([torch.ones(n, ctx_len, dtype=mask.dtype, device=self.device), mask], 1)
            logits = self.model(input_ids=x, attention_mask=full_mask, cache=cache).logits[:, :-1]
            lp = torch.log_softmax(logits.float(), -1).gather(-1, x[:, 1:, None]).squeeze(-1)
            scores = scores + (lp * mask[:, 1:]).sum(-1)
        return scores.tolist()

    def _score_with_context(self, ctx: str, toks: list[list[int]]) -> list[float]:
        """Context and candidates in one pass; the context part is kept for later keystrokes."""
        prefix = self.ids(ctx or "\n")
        n = len(prefix)
        x, mask = self._batch([prefix + t for t in toks])
        cache = DynamicCache(config=self.model.config)
        # Positions from the last context token on predict candidate tokens.
        logits = self.model(input_ids=x, attention_mask=mask, cache=cache, use_cache=True,
                            logits_to_keep=x.shape[1] - n + 1).logits
        self._remember(ctx, cache, logits[0, 0], n)
        lp = torch.log_softmax(logits[:, :-1].float(), -1).gather(-1, x[:, n:, None]).squeeze(-1)
        return (lp * mask[:, n:]).sum(-1).tolist()

    def ranked(self, ctx: str, cands: list[str], ranks: list[int], beta: float,
               penalties: list[float] | None = None) -> tuple[list[int], list[float]]:
        """(indices of cands best first, LM scores).

        score = LM log-prob - beta * log(1 + Rime rank) - penalty (e.g. the cost of a typo correction)."""
        lm = self.score(ctx, cands)
        pen = penalties or [0.0] * len(cands)
        return sorted(range(len(cands)), key=lambda i: -(lm[i] - beta * math.log1p(ranks[i]) - pen[i])), lm

    def order(self, ctx: str, cands: list[str], ranks: list[int], beta: float) -> list[int]:
        return self.ranked(ctx, cands, ranks, beta)[0]
