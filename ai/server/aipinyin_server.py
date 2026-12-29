"""aipinyin daemon: reorders Rime candidates with a local LM that sees the preceding text.

Protocol (one message per connection, UTF-8, tab-separated, newline-terminated):
  rerank : AIP4 \t <deadline_ms> \t <input> \t <gen penalty> \t <gen max> \t <context> \t {<rank> \t <penalty> \t <note> \t <cand>} ...
           AIP3 \t <deadline_ms> \t <input> \t <context> \t {<rank> \t <penalty> \t <note> \t <cand>} ...
           AIP2 \t <deadline_ms> \t <context> \t {<rank> \t <cand>} ...
           AIP1 \t <context> \t {<rank> \t <cand>} ...      (no deadline; health checks and tests)
     reply: indices into the candidate list, best first, space-separated, e.g. "1 0 2"; for AIP3 with
            both kinds of candidate, followed by \t <margin>: best correction's score minus best
            own candidate's score (penalties applied); or "ERR <reason>".
            AIP4 also generates text for the input with the LM (generator.py) in the time left before
            the deadline, incrementally: the search state per context is kept between keys and
            extended by the new letters; after replying, the newest hypotheses are run through the
            model so that the next key needs only a lookup. The best <gen max> generated texts Rime did not offer are scored like Rime's
            own candidates (as if ranked 10th, minus <gen penalty>) and sorted together with them.
            The reply always has three fields: <order> \t <margin or empty> \t <gen>, gen = space-
            separated "<position>:<text>", position counted in that joint list of Rime's own
            candidates and the generated ones (0 = first); or "late" (no time to generate); or empty
   trace : AIPT \t <temporary request id> \t <AIP3/AIP4/AIPP/AIPY request> (opt-in; same reply)
   commit : AIPC \t <keys typed> \t <committed text> [\t <selected source> \t <selected index>
                                                      [\t <request id or empty>]]
            With the request-id field present, there is no heuristic fallback. No reply.
  predict: AIPP \t <deadline_ms> \t <context>   ("联想", after a commit, before any key)
     reply: up to 7 texts that may come next, tab-separated (may be empty); or "ERR <reason>"
rank is the candidate's position in Rime's list (0 = Rime's first choice). penalty is subtracted from
the score (a typo correction pays one); note says where a candidate came from (the corrected pinyin
for a correction, empty otherwise); input is what was typed. All three only feed scoring and the log.
deadline_ms is CLOCK_MONOTONIC in ms; a request read after its deadline is skipped ("ERR late"),
so requests the client has already given up on never delay newer ones.

Logging (loguru):
  stderr (journal)           service events, slow requests, periodic summaries; never text
  <log-dir>/decisions.jsonl  one JSON object per decision / commit / skipped request, mode 0600,
                             rotated at 20 MB, kept 14 days; --no-log-text keeps only lengths
"""

import argparse
import asyncio
import gc
import json
import math
import os
import re
import signal
import socket
import subprocess
import sys
import time
from collections import OrderedDict, deque
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

import torch
from loguru import logger

sys.path.insert(0, str(Path(__file__).resolve().parent))
from generator import Generator, Lattice  # noqa: E402
import personal  # noqa: E402
from completion import spelling  # noqa: E402
from generation_policy import GEN_RANK, POLICIES, joint_generated  # noqa: E402
from scorer import Scorer  # noqa: E402
from typo_profile import adjusted_penalty, load_profile  # noqa: E402

AI = Path(__file__).resolve().parent.parent
MATCH_WINDOW_S = 30  # a commit is attributed to a decision made at most this long before
GEN_RESERVE_S = 0.035  # time left after generating (a step may overrun ~10 ms), for scoring and replying
GEN_MIN_S = 0.01      # do not start generating with less time than this
GEN_BEAM = 4          # generation hypotheses kept per position in the pinyin
GEN_LATTICES = 4      # contexts (windows) whose generation state is kept
TRACE_ID = re.compile(r"[0-9a-f-]{36}:[1-9][0-9]{0,9}\Z")


def rime_first_of(ranks: list[int], notes: list[str]) -> int:
    """Index of Rime's own first choice: the best-ranked candidate that is not a correction."""
    own = [i for i in range(len(ranks)) if not notes[i]] or list(range(len(ranks)))
    return min(own, key=lambda i: ranks[i])


def setup_logging(log_dir: Path, rotation: str = "20 MB", retention: str = "14 days") -> None:
    logger.remove()
    logger.add(sys.stderr, level="INFO", format="{level} {message}",
               filter=lambda r: "record" not in r["extra"])
    log_dir.mkdir(parents=True, exist_ok=True)
    log_dir.chmod(0o700)
    logger.add(log_dir / "decisions.jsonl", format="{message}", level="INFO", enqueue=True,
               filter=lambda r: "record" in r["extra"], rotation=rotation, retention=retention,
               compression="gz")


class DialogueReader:
    """Asks server/dialogue.py which conversation is on screen. It is never waited for: only an answer to the
    latest question counts, and it has to be there already."""

    def __init__(self, loop: asyncio.AbstractEventLoop):
        self.loop = loop
        self.sock, child = socket.socketpair(type=socket.SOCK_SEQPACKET)
        self.sock.setblocking(False)
        self.question, self.asked_at, self.answer = 0, 0.0, {}
        with child:
            self.proc = subprocess.Popen(["/usr/bin/python3", "-B", str(AI / "server/dialogue.py"), str(child.fileno())],
                                         pass_fds=(child.fileno(),))
        loop.add_reader(self.sock, self.receive)

    def ask(self) -> None:
        if time.monotonic() - self.asked_at < 0.5:
            return
        self.question, self.asked_at = self.question + 1, time.monotonic()
        try:
            self.sock.send(str(self.question).encode())
        except OSError:
            pass  # busy or gone: its last answer no longer counts

    def receive(self) -> None:
        try:
            self.answer = json.loads(self.sock.recv(8192) or "null") or {}
        except (OSError, ValueError):
            self.answer = {}
        if not self.answer:
            logger.warning("the dialogue reader stopped; predictions go on without it")
            self.loop.remove_reader(self.sock)

    def current(self) -> dict:
        return self.answer if self.answer.get("question") == self.question else {"status": "pending"}

    def close(self) -> None:
        self.loop.remove_reader(self.sock)
        self.sock.close()
        self.proc.terminate()
        self.proc.wait()


class Service:
    """Answers requests, logs every decision, frees the GPU when idle and reloads on demand."""

    def __init__(self, load, beta: float, ctx_chars: int, idle_s: float, log_text: bool,
                 cache_size: int = 4096, generation_policy: str = "off", correction_profile=frozenset()):
        self.load, self.beta, self.ctx_chars, self.idle_s = load, beta, ctx_chars, idle_s
        self.log_text = log_text
        self.dialogue: DialogueReader | None = None
        self.typed: deque[tuple[float, str | None, str]] = deque(maxlen=64)  # (when, conversation, text) of commits
        self.offered: tuple[float, list[str], bool] | None = None  # the last prediction: when, words, used the dialogue
        self.refresh = None  # called about once a minute with the loaded scorer
        self.scorer: Scorer | None = None
        self.loading: asyncio.Future | None = None
        self.last_used = time.monotonic()
        self.cache: OrderedDict[str, tuple[str, list[float], dict | None]] = OrderedDict()
        self.cache_size = cache_size
        self.generation_policy = generation_policy
        self.correction_profile = correction_profile
        self.recent: deque[dict] = deque(maxlen=64)  # decisions, for attributing commits
        self.lattices: OrderedDict[str, Lattice] = OrderedDict()  # incremental generation, per context
        self.last_lattice: Lattice | None = None
        self.pending_timer: asyncio.TimerHandle | None = None
        self.n = self.hits = self.late = self.missed = 0
        self.ms = 0.0
        self.commits = {"matched": 0, "unmatched": 0, "ai_first": 0, "rime_first": 0, "changed": 0, "predicted": 0}

    # --- logging -------------------------------------------------------------------------

    def text(self, s: str) -> str | int:
        return s if self.log_text else len(s)

    def record(self, event: str, **fields) -> None:
        rec = {"time": datetime.now().isoformat(timespec="milliseconds"), "event": event, **fields}
        logger.bind(record=True).info(json.dumps(rec, ensure_ascii=False))

    # --- model lifecycle -----------------------------------------------------------------

    def ensure_loaded(self) -> None:
        """Start loading the model in a worker thread if it is not loaded or loading."""
        if self.scorer is None and self.loading is None:
            self.loading = asyncio.get_running_loop().run_in_executor(None, self.load)
            self.loading.add_done_callback(self._loaded)

    def _loaded(self, fut: asyncio.Future) -> None:
        self.loading = None
        if fut.exception() is None:
            self.scorer = fut.result()
            self.record("service", what="model loaded")
        else:
            logger.error("loading the model failed: {}", fut.exception())
            self.record("service", what="model load failed", error=str(fut.exception()))

    async def unload_when_idle(self) -> None:
        while self.idle_s > 0:
            await asyncio.sleep(min(60, self.idle_s))
            if self.scorer is not None and time.monotonic() - self.last_used > self.idle_s:
                self.scorer = None
                self.lattices.clear()
                self.last_lattice = None
                gc.collect()
                torch.cuda.empty_cache()
                logger.info("idle for {:.0f} min, model unloaded", self.idle_s / 60)
                self.record("service", what="model unloaded (idle)")
            elif self.scorer is not None and self.refresh:
                self.refresh(self.scorer)

    # --- requests ------------------------------------------------------------------------

    @staticmethod
    def parse(line: str):
        """-> (deadline or None, input, context, [(rank, penalty, note, cand)], (g1, g2) or None)
        or an "ERR ..." string."""
        f = line.rstrip("\n").split("\t")
        head, deadline, inp, gen = f[0], None, "", None
        if head in ("AIP2", "AIP3", "AIP4"):
            if len(f) < 2:
                return "ERR bad request"
            try:
                deadline = float(f[1])
            except ValueError:
                return "ERR bad deadline"
            f = f[2:]
            if head in ("AIP3", "AIP4"):
                if not f:
                    return "ERR bad request"
                inp, f = f[0], f[1:]
            if head == "AIP4":
                if len(f) < 2:
                    return "ERR bad request"
                try:
                    gen = (float(f[0]), int(f[1]))
                except ValueError:
                    return "ERR bad penalty"
                f = f[2:]
        elif head == "AIP1":
            f = f[1:]
        else:
            return "ERR bad request"
        width = 4 if head in ("AIP3", "AIP4") else 2
        if len(f) < 1 + width or (len(f) - 1) % width:
            return "ERR bad request"
        ctx, rest = f[0], f[1:]
        try:
            if width == 2:
                entries = [(int(rest[i]), 0.0, "", rest[i + 1]) for i in range(0, len(rest), 2)]
            else:
                entries = [(int(rest[i]), float(rest[i + 1]), rest[i + 2], rest[i + 3]) for i in range(0, len(rest), 4)]
        except ValueError:
            return "ERR bad rank"
        return deadline, inp, ctx, entries, gen

    def answer(self, line: str, trace: str | None = None) -> str:
        self.last_used = time.monotonic()
        parsed = self.parse(line)
        if isinstance(parsed, str):
            return parsed
        deadline, inp, ctx, entries, gen = parsed
        if self.dialogue:
            self.dialogue.ask()  # answered by the time this word is committed
        if self.correction_profile:
            entries = [(r, adjusted_penalty(self.correction_profile, inp, note, p), note, c)
                       for r, p, note, c in entries]
        ctx = ctx[-self.ctx_chars:]
        ranks = [e[0] for e in entries]
        penalties = [e[1] for e in entries]
        cands = [e[3] for e in entries]

        if deadline is not None and time.monotonic() * 1000 > deadline:
            self.late += 1
            self.record("skipped", reason="late", late_by_ms=round(time.monotonic() * 1000 - deadline, 1),
                        input=self.text(inp), ctx=self.text(ctx), cands=[self.text(c) for c in cands])
            if self.late % 50 == 1:
                logger.info("skipped {} late requests so far", self.late)
            return "ERR late"

        key = "\t".join(([f"G{gen[0]:g},{gen[1]:g}", inp] if gen else []) + [ctx]
                        + [f"{r}\t{p}\t{note}\t{c}" for r, p, note, c in entries])
        cached = key in self.cache
        gen_log = None
        if cached:
            self.cache.move_to_end(key)
            self.hits += 1
            reply, lm, gen_log = self.cache[key]
            if gen_log is not None:
                gen_log = dict(gen_log, ms=0.0)
            ms = 0.0
        else:
            if self.scorer is None:
                self.ensure_loaded()
                self.record("skipped", reason="model loading", input=self.text(inp), ctx=self.text(ctx),
                            cands=[self.text(c) for c in cands])
                return "ERR loading"
            t = time.perf_counter()
            warm = ctx in self.scorer.prefixes
            extra, gen_status, gen_ms = [], "", 0.0
            if gen:
                extra, gen_status, gen_ms = self.generated(inp, ctx, cands, deadline)
            # Generated candidates are scored with the others, as if Rime had ranked them 10th.
            order, lm = self.scorer.ranked(ctx, cands + extra, ranks + [GEN_RANK] * len(extra), self.beta,
                                           penalties + [0.0] * len(extra))
            order = [i for i in order if i < len(cands)]
            reply = " ".join(map(str, order))
            own = [i for i, e in enumerate(entries) if not e[2]]
            cor = [i for i, e in enumerate(entries) if e[2]]
            s = [lm[i] - self.beta * math.log1p(ranks[i]) - penalties[i] for i in range(len(entries))]
            margin = f"{max(s[i] for i in cor) - max(s[i] for i in own):.2f}" if own and cor else ""
            if gen:
                if extra:  # the best few generated ones, sorted together with Rime's own candidates
                    penalty, most = gen
                    shown = joint_generated([s[i] for i in own], lm[len(cands):], self.beta, penalty,
                                            most, len(inp.replace("'", "")), self.generation_policy)
                    gen_status = " ".join(f"{p}:{extra[i]}" for p, i in shown)
                    gen_log = {"cands": [self.text(c) for c in extra], "lm": [round(x, 2) for x in lm[len(cands):]],
                               "shown": [p for p, _ in shown], "shown_indices": [i for _, i in shown],
                               "penalty": penalty, "ms": round(gen_ms, 1)}
                else:
                    gen_log = {"status": gen_status or "nothing new", "ms": round(gen_ms, 1)}
                reply += f"\t{margin}\t{gen_status}"
            elif margin:
                reply += f"\t{margin}"
            lm = lm[:len(cands)]
            ms = (time.perf_counter() - t) * 1000
            self.ms += ms
            self.n += 1
            if ms - gen_ms > 50:  # generation has its own time limit
                logger.info("slow request {:.0f}ms ({:.0f}ms generating): {} candidates, {} context chars, context {}",
                            ms, gen_ms, len(cands), len(ctx), "cached" if warm else "new")
            if not reply.endswith("\tlate"):  # out of time this once; may make it next time
                self.cache[key] = (reply, lm, gen_log)
                if len(self.cache) > self.cache_size:
                    self.cache.popitem(last=False)
            if self.n % 500 == 0:
                logger.info("requests scored={} cache_hits={} late={} missed={} avg={:.1f}ms",
                            self.n, self.hits, self.late, self.missed, self.ms / self.n)

        fields = reply.split("\t")
        order = [int(i) for i in fields[0].split()]
        gens = {} if len(fields) < 3 or fields[2] == "late" else \
            {t: int(p) for p, _, t in (g.partition(":") for g in fields[2].split())}
        slack = None if deadline is None else round(deadline - time.monotonic() * 1000, 1)
        if slack is not None and slack < 0:
            self.missed += 1  # answered, but the client had already given up and kept Rime's order
        notes = [e[2] for e in entries]
        rime_first = rime_first_of(ranks, notes)
        self.recent.append({"t": time.monotonic(), "input": inp, "cands": cands, "ranks": ranks, "notes": notes,
                            "order": order, "used": slack is None or slack >= 0, "gens": gens, "trace": trace})
        self.record("decision", input=self.text(inp), ctx=self.text(ctx),
                    cands=[{"text": self.text(c), "rime_rank": r, "penalty": p, "note": self.text(n),
                            "lm": None if lm is None else round(lm[i], 2)}
                           for i, (r, p, n, c) in enumerate(entries)],
                    order=order, changed=order[0] != rime_first or 0 in gens.values(), cache=cached,
                    ms=round(ms, 1), margin=float(fields[1]) if len(fields) > 1 and fields[1] else None,
                     **({"generated": gen_log} if gen_log else {}),
                     **({"trace": trace} if trace else {}),
                     policy=self.generation_policy, generation_requested=gen is not None,
                     **({"personalized": True} if self.correction_profile else {}),
                     slack_ms=slack, used=slack is None or slack >= 0)
        return reply

    def generated(self, inp: str, ctx: str, cands: list[str], deadline: float | None) -> tuple[list[str], str, float]:
        """(generated texts Rime did not offer, "late" if out of time else "", ms spent)."""
        s = inp.replace("'", "")
        gen = getattr(self.scorer, "generator", None)
        if gen is None or not s.isascii() or not s.isalpha() or not s.islower():
            return [], "", 0.0
        until = None if deadline is None else deadline / 1000 - GEN_RESERVE_S
        if until is not None and until - time.monotonic() < GEN_MIN_S:
            return [], "late", 0.0
        t = time.perf_counter()
        lat = self.lattices.pop(ctx, None) or Lattice(gen, ctx, GEN_BEAM)
        self.lattices[ctx] = lat  # most recent last
        while len(self.lattices) > GEN_LATTICES:
            self.lattices.popitem(last=False)
        self.last_lattice = lat  # its newest position is run after the reply
        done = lat.update(s, until)  # unfinished work is kept for the next key
        ms = (time.perf_counter() - t) * 1000
        if not done:
            return [], "late", ms
        have = set(cands)
        return [g for g, _ in lat.results() if g not in have], "", ms

    def after_reply(self) -> None:
        """Between keys: run the newest hypotheses through the model, so the next key needs only a lookup."""
        self.pending_timer = None
        lat, self.last_lattice = self.last_lattice, None
        if lat is not None and self.scorer is not None:
            try:
                lat.pending()
            except Exception as e:
                logger.exception("generation after the reply failed")
                self.record("error", error=f"after reply: {type(e).__name__}: {e}")

    def predict(self, line: str, trace: str | None = None) -> str:
        """AIPP: what may come next after the context."""
        self.last_used = time.monotonic()
        f = line.rstrip("\n").split("\t")
        if len(f) != 3:
            return "ERR bad request"
        try:
            deadline = float(f[1])
        except ValueError:
            return "ERR bad deadline"
        ctx = f[2][-self.ctx_chars:]
        if time.monotonic() * 1000 > deadline:
            self.late += 1
            self.record("skipped", reason="late", what="predict", ctx=self.text(ctx))
            return "ERR late"
        gen = getattr(self.scorer, "generator", None)
        if gen is None:
            self.ensure_loaded()
            self.record("skipped", reason="model loading", what="predict", ctx=self.text(ctx))
            return "ERR loading"
        t = time.perf_counter()
        dialogue = self.dialogue.current() if self.dialogue else {}
        status = dialogue.get("status")
        draft = self.draft(dialogue, ctx) if status == "ready" else ""
        if draft:
            status, ctx = "matched", f"对方：{dialogue['reply']} 我：{draft}"
        elif status == "ready":
            status = "no_draft"
        try:
            with self.personally():
                cands = gen.predict(ctx, deadline=deadline / 1000) if ctx else []
            reply = '\t'.join(f'{word}:{spelling(word)}' for word in cands) if f[0] == 'AIPY' else '\t'.join(cands)
        except Exception:
            if not draft:
                raise
            self.record("error", error="prediction with dialogue failed")  # the exception may quote the reply
            return "ERR prediction"
        finally:
            if draft:
                self.scorer.prefixes.pop(ctx, None)
        ms = (time.perf_counter() - t) * 1000
        slack = round(deadline - time.monotonic() * 1000, 1)
        self.recent.append({"t": time.monotonic(), "cands": cands, "ranks": list(range(len(cands))),
                            "notes": [""] * len(cands), "order": list(range(len(cands))), "used": slack >= 0,
                            "gens": {}, "kind": "prediction", "trace": trace})
        self.offered = (time.monotonic(), cands, bool(draft)) if slack >= 0 else None
        logged = len if draft else self.text
        self.record("prediction", ctx=logged(ctx), cands=[logged(c) for c in cands], ms=round(ms, 1),
                    **({"dialogue": bool(draft), "dialogue_status": status} if self.dialogue else {}),
                    **({"conversation": dialogue["conversation"]} if draft else {}),
                    **({"personal": True} if getattr(self.scorer, "personal", None) else {}),
                    slack_ms=slack, used=slack >= 0, **({"trace": trace} if trace else {}))
        return reply

    @contextmanager
    def personally(self):
        """The model with the personal addition, if there is one. What it computes for a context is of no use to
        the ranking, which goes on without the addition, so it gets a store of its own."""
        addition = getattr(self.scorer, "personal", None)
        if addition is None:
            yield
            return
        shared, self.scorer.prefixes = self.scorer.prefixes, OrderedDict()
        try:
            with addition.on():
                yield
        finally:
            self.scorer.prefixes = shared

    def draft(self, dialogue: dict, ctx: str) -> str:
        """What was typed into this conversation since the last message was sent, if ctx ends with it."""
        words = [text for when, conversation, text in self.typed
                 if conversation == dialogue["conversation"] and when > dialogue["sent"]]
        last = self.typed[-1] if self.typed else None
        current = last and last[1] == dialogue["conversation"] and last[2] and ctx.endswith(last[2][-self.ctx_chars:])
        return "".join(words)[-self.ctx_chars:] if current else ""

    def commit(self, line: str) -> None:
        """Attribute a committed text to the latest decision that offered it."""
        f = line.rstrip("\n").split("\t")
        if len(f) not in (3, 5, 6):
            return
        keys, text = f[1], f[2]
        if self.dialogue:
            self.typed.append((time.time(), self.dialogue.current().get("conversation"), text))
        offered, self.offered = self.offered, None
        traced = len(f) == 6
        trace = f[5] if traced and TRACE_ID.fullmatch(f[5]) else None
        selection = None
        if len(f) >= 5 and f[3] in ("rime", "correction", "generated", "prediction", "completion"):
            try:
                position = int(f[4])
            except ValueError:
                position = -1
            if position >= 0:
                selection = {"source": f[3], "index": position}
        match = None
        now = time.monotonic()
        # Lua inserts completions after ranking. Never attribute them to a same-text Rime entry.
        completion = selection and selection['source'] == 'completion'
        recent = () if completion or (traced and (trace is None or selection is None)) else reversed(self.recent)
        for d in recent:
            if now - d["t"] > MATCH_WINDOW_S:
                break
            if traced and d.get("trace") != trace:
                continue
            if not traced and d.get("trace"):
                continue
            if (d.get("kind") == "prediction") != (keys == ""):
                continue  # a prediction is picked with nothing typed; anything typed went through a decision
            if d.get("input") and d["input"] != keys:
                continue  # AIP3/4 know the keys; AIP1/2 have no input field.
            if d["used"] and (text in d["cands"] or text in d["gens"]):
                if d.get("kind") == "prediction":
                    match = {"prediction": True, "ai_pos": d["cands"].index(text),
                             "age_ms": round((now - d["t"]) * 1000)}
                    break
                rime_first = rime_first_of(d["ranks"], d["notes"])
                if text in d["cands"]:
                    i = d["cands"].index(text)
                    taken = set(d["gens"].values())  # positions of generated candidates in the joint list
                    free = [p for p in range(len(d["order"]) + len(taken)) if p not in taken]
                    pos = free[d["order"].index(i)]
                    match = {"ai_pos": pos, "rime_rank": d["ranks"][i],
                             "ai_first": pos == 0, "rime_first": i == rime_first,
                             "correction": self.text(d["notes"][i]) or None}
                else:
                    pos = d["gens"][text]
                    match = {"ai_pos": pos, "rime_rank": None, "ai_first": pos == 0,
                             "rime_first": False, "generated": True}
                match.update(changed=d["order"][0] != rime_first or 0 in d["gens"].values(),
                             age_ms=round((now - d["t"]) * 1000))
                break
        if traced and match:
            source = ("prediction" if match.get("prediction") else "generated" if match.get("generated")
                      else "correction" if match.get("correction") else "rime")
            if selection["source"] != source:
                match = None
        c = self.commits
        if match and match.get("prediction"):
            c["predicted"] += 1
        elif match:
            c["matched"] += 1
            c["ai_first"] += match["ai_first"]
            c["rime_first"] += match["rime_first"]
            c["changed"] += match["changed"]
            if c["matched"] % 50 == 0:
                logger.info("commits with an AI decision: {} | picked AI first {:.1%} | Rime first would have been "
                            "{:.1%} | AI changed the first {:.1%}", c["matched"], c["ai_first"] / c["matched"],
                            c["rime_first"] / c["matched"], c["changed"] / c["matched"])
        else:
            c["unmatched"] += 1
        # Was this word, picked or typed, among those just predicted? A prediction with dialogue is logged without words.
        guess = None
        if offered and time.monotonic() - offered[0] < MATCH_WINDOW_S:
            words = offered[1]
            place = words.index(text) if text in words else next((i for i, w in enumerate(words) if text.startswith(w)), None)
            guess = {"place": place, "dialogue": offered[2]}
        self.record("commit", keys=self.text(keys), text=self.text(text), decision=match,
                    **({"predicted": guess} if guess else {}),
                    **({"selection": selection} if selection else {}),
                    **({"trace": trace, "attribution": "trace" if match else "unknown"} if traced else {}))

    def request(self, text: str) -> str:
        trace = None
        if text.startswith("AIPT\t"):
            trace, sep, text = text[5:].partition("\t")
            if not sep or not TRACE_ID.fullmatch(trace) or not text.startswith(("AIP3\t", "AIP4\t", "AIPP\t", "AIPY\t")):
                return "ERR bad request"
        return self.predict(text, trace) if text.startswith(("AIPP\t", "AIPY\t")) else self.answer(text, trace)

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            line = await asyncio.wait_for(reader.readline(), timeout=1.0)
            if line and self.pending_timer is not None:
                # New input takes priority. Lattice.update computes any missing states on demand.
                self.pending_timer.cancel()
                self.pending_timer = None
                self.last_lattice = None
            if line.startswith(b"AIPC\t"):
                self.commit(line.decode("utf-8", "replace"))
            elif line:
                request = line.decode("utf-8", "replace")
                try:
                    reply = self.request(request)
                except Exception as e:  # keep serving; the client falls back to Rime's order
                    logger.exception("scoring failed")
                    self.record("error", error=f"{type(e).__name__}: {e}")
                    reply = f"ERR {type(e).__name__}"
                writer.write(reply.encode() + b"\n")
                await writer.drain()
                writer.close()
                if self.last_lattice is not None and self.pending_timer is None:
                    # Give an immediate commit/prediction a chance to skip speculative GPU work.
                    self.pending_timer = asyncio.get_running_loop().call_later(0.004, self.after_reply)
        except (asyncio.TimeoutError, ConnectionError):
            pass
        finally:
            writer.close()


def warm_up(scorer: Scorer, beta: float, *, reload: bool = False) -> None:
    """Run the shapes typing produces (1-10 candidates of 1-4 tokens, short and long contexts)
    once, so CUDA loads its kernels now instead of during the first keystrokes."""
    words = ["的", "我们", "这个问题", "实验结果表明", "一下", "以下", "他们", "可以", "时间复杂度", "动量"]
    if reload:
        # CUDA kernels are already loaded in this process. Exercise each path once.
        ctx = "我们"
        scorer.order(ctx, words * 2, list(range(20)), beta)
        scorer.generator.predict(ctx)
        lat = Lattice(scorer.generator, ctx, GEN_BEAM)
        for prefix in ("n", "ni", "nih", "niha", "nihao"):
            lat.update(prefix)
            lat.pending()
        scorer.prefixes.clear()
        return
    for ctx in ("好", "我觉得这个方案还可以", "我觉得这个方案还可以但是需要再讨论一下细节然后我们再"):
        for n in range(1, len(words) + 1):
            for shift in range(4):  # different token lengths in the batch
                cands = words[shift:] + words[:shift]
                scorer.prefixes.clear()  # both the new-context and the cached-context paths
                scorer.order(ctx, cands[:n], list(range(n)), beta)
                scorer.order(ctx, cands[:n][::-1], list(range(n)), beta)
        gen = getattr(scorer, "generator", None)
        if gen:
            scorer.prefixes.clear()
            gen.predict(ctx)
        for s in ("nihao", "jintiantianqihenhao", "zhegefanganhaikeyidanshixuyaozaitaolunyixia") if gen else ():
            scorer.prefixes.clear()
            lat = Lattice(gen, ctx, GEN_BEAM)
            for k in range(1, len(s) + 1):  # typed letter by letter
                lat.update(s[:k])
                lat.pending()
    scorer.prefixes.clear()


async def serve(args: argparse.Namespace) -> None:
    device = "cuda" if torch.cuda.is_available() and not args.cpu else "cpu"
    torch.set_num_threads(min(4, os.cpu_count() or 1))

    warmed = False

    def use_personal(scorer: Scorer) -> None:
        """Load the personal addition if there is one that is not loaded yet."""
        try:
            changed = args.personal.stat().st_mtime_ns
            if changed != getattr(scorer, "personal_file", None):
                scorer.personal_file = changed
                scorer.personal = personal.load(args.personal, scorer.model, Path(args.model).name)
                logger.info("predictions use the personal addition")
        except FileNotFoundError:
            scorer.personal = scorer.personal_file = None
        except Exception as e:  # predictions go on without it
            scorer.personal = None
            logger.warning("the personal addition cannot be used: {}", type(e).__name__)

    def load() -> Scorer:
        nonlocal warmed
        t = time.perf_counter()
        scorer = Scorer(args.model, device)
        scorer.generator = Generator(scorer)  # for AIP4
        if args.personal:
            use_personal(scorer)
        warm_up(scorer, args.beta, reload=warmed and args.fast_reload and device == "cuda")
        warmed = True
        logger.info("model {} on {} loaded in {:.1f}s", Path(args.model).name, device, time.perf_counter() - t)
        return scorer

    service = Service(load, args.beta, args.context_chars, args.idle_unload_min * 60, args.log_text,
                      generation_policy=args.generation_policy,
                      correction_profile=load_profile(args.correction_profile) if args.correction_profile else frozenset())
    service.record("service", what="start", model=Path(args.model).name, beta=args.beta, log_text=args.log_text,
                   policy=args.generation_policy, idle_unload_min=args.idle_unload_min)
    if args.personal:
        service.refresh = use_personal
    service.ensure_loaded()
    idle_task = asyncio.create_task(service.unload_when_idle())
    sock = Path(args.socket)
    sock.unlink(missing_ok=True)
    server = await asyncio.start_unix_server(service.handle, path=str(sock))
    sock.chmod(0o600)
    logger.info("listening on {}; decision log in {}", sock, args.log_dir)
    if args.dialogue:
        service.dialogue = DialogueReader(asyncio.get_running_loop())

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for s in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(s, stop.set)
    async with server:
        await stop.wait()
    idle_task.cancel()
    if service.dialogue:
        service.dialogue.close()
    sock.unlink(missing_ok=True)
    service.record("service", what="stop", scored=service.n, cache_hits=service.hits, late=service.late,
                   missed=service.missed, commits=service.commits)
    logger.info("stopped")
    await logger.complete()


def main() -> None:
    os.umask(0o077)  # socket, log directory and log files are private to the user
    runtime = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    state = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state"))
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--socket", default=os.environ.get("AIPINYIN_SOCKET", f"{runtime}/aipinyin.sock"))
    p.add_argument("--model", default=str(AI / "models" / "Qwen3-1.7B-Base"))
    p.add_argument("--beta", type=float, default=3.0, help="weight of Rime's own ranking (tuned in eval)")
    p.add_argument("--context-chars", type=int, default=32)
    p.add_argument("--idle-unload-min", type=float, default=30,
                   help="free the GPU after this many idle minutes (0 = never); reloads on the next request")
    p.add_argument("--generation-policy", choices=POLICIES, default="off",
                   help="optional display filter for generated candidates; off keeps existing behavior")
    p.add_argument("--fast-reload", action=argparse.BooleanOptionalAction, default=True,
                   help="short CUDA warmup after idle unload in an already warmed process")
    p.add_argument("--correction-profile", type=Path, help="optional local edit preferences from typo_eval_profile.py")
    p.add_argument("--dialogue", action="store_true",
                   help="predict from the last reply too when an OpenCode conversation is on screen (terminal or Orca)")
    p.add_argument("--personal", type=Path, default=os.environ.get("AIPINYIN_PERSONAL") or None,
                   help="predict with this addition to the model, trained by personal.py (default: $AIPINYIN_PERSONAL)")
    p.add_argument("--log-dir", type=Path, default=state / "aipinyin")
    p.add_argument("--log-text", action=argparse.BooleanOptionalAction, default=True,
                   help="write context, candidates and committed text to the decision log (else only lengths)")
    p.add_argument("--cpu", action="store_true")
    args = p.parse_args()
    setup_logging(args.log_dir)
    asyncio.run(serve(args))


if __name__ == "__main__":
    main()
