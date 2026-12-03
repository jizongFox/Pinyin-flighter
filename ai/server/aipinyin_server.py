"""aipinyin daemon: reorders Rime candidates with a local LM that sees the preceding text.

Protocol (one message per connection, UTF-8, tab-separated, newline-terminated):
  rerank : AIP3 \t <deadline_ms> \t <input> \t <context> \t {<rank> \t <penalty> \t <note> \t <cand>} ...
           AIP2 \t <deadline_ms> \t <context> \t {<rank> \t <cand>} ...
           AIP1 \t <context> \t {<rank> \t <cand>} ...      (no deadline; health checks and tests)
     reply: indices into the candidate list, best first, space-separated, e.g. "1 0 2"; for AIP3 with
            both kinds of candidate, followed by \t <margin>: best correction's score minus best
            own candidate's score (penalties applied); or "ERR <reason>"
  commit : AIPC \t <keys typed> \t <committed text>      (no reply; for the decision log)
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
import signal
import sys
import time
from collections import OrderedDict, deque
from datetime import datetime
from pathlib import Path

import torch
from loguru import logger

sys.path.insert(0, str(Path(__file__).resolve().parent))
from scorer import Scorer  # noqa: E402

AI = Path(__file__).resolve().parent.parent
MATCH_WINDOW_S = 30  # a commit is attributed to a decision made at most this long before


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


class Service:
    """Answers requests, logs every decision, frees the GPU when idle and reloads on demand."""

    def __init__(self, load, beta: float, ctx_chars: int, idle_s: float, log_text: bool,
                 cache_size: int = 4096):
        self.load, self.beta, self.ctx_chars, self.idle_s = load, beta, ctx_chars, idle_s
        self.log_text = log_text
        self.scorer: Scorer | None = None
        self.loading: asyncio.Future | None = None
        self.last_used = time.monotonic()
        self.cache: OrderedDict[str, tuple[str, list[float] | None]] = OrderedDict()
        self.cache_size = cache_size
        self.recent: deque[dict] = deque(maxlen=64)  # decisions, for attributing commits
        self.n = self.hits = self.late = self.missed = 0
        self.ms = 0.0
        self.commits = {"matched": 0, "unmatched": 0, "ai_first": 0, "rime_first": 0, "changed": 0}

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
                gc.collect()
                torch.cuda.empty_cache()
                logger.info("idle for {:.0f} min, model unloaded", self.idle_s / 60)
                self.record("service", what="model unloaded (idle)")

    # --- requests ------------------------------------------------------------------------

    @staticmethod
    def parse(line: str):
        """-> (deadline or None, input, context, [(rank, penalty, note, cand)]) or an "ERR ..." string."""
        f = line.rstrip("\n").split("\t")
        head, deadline, inp = f[0], None, ""
        if head in ("AIP2", "AIP3"):
            if len(f) < 2:
                return "ERR bad request"
            try:
                deadline = float(f[1])
            except ValueError:
                return "ERR bad deadline"
            f = f[2:]
            if head == "AIP3":
                if not f:
                    return "ERR bad request"
                inp, f = f[0], f[1:]
        elif head == "AIP1":
            f = f[1:]
        else:
            return "ERR bad request"
        width = 4 if head == "AIP3" else 2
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
        return deadline, inp, ctx, entries

    def answer(self, line: str) -> str:
        self.last_used = time.monotonic()
        parsed = self.parse(line)
        if isinstance(parsed, str):
            return parsed
        deadline, inp, ctx, entries = parsed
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

        key = "\t".join([ctx] + [f"{r}\t{p}\t{c}" for r, p, _, c in entries])
        cached = key in self.cache
        if cached:
            self.cache.move_to_end(key)
            self.hits += 1
            reply, lm = self.cache[key]
            ms = 0.0
        else:
            if self.scorer is None:
                self.ensure_loaded()
                self.record("skipped", reason="model loading", input=self.text(inp), ctx=self.text(ctx),
                            cands=[self.text(c) for c in cands])
                return "ERR loading"
            t = time.perf_counter()
            warm = ctx in self.scorer.prefixes
            order, lm = self.scorer.ranked(ctx, cands, ranks, self.beta, penalties)
            reply = " ".join(map(str, order))
            own = [i for i, e in enumerate(entries) if not e[2]]
            cor = [i for i, e in enumerate(entries) if e[2]]
            if own and cor:  # how far the best correction is ahead of (or behind) Rime's best
                s = [lm[i] - self.beta * math.log1p(ranks[i]) - penalties[i] for i in range(len(entries))]
                reply += f"\t{max(s[i] for i in cor) - max(s[i] for i in own):.2f}"
            ms = (time.perf_counter() - t) * 1000
            self.ms += ms
            self.n += 1
            if ms > 50:
                logger.info("slow request {:.0f}ms: {} candidates, {} context chars, context {}",
                            ms, len(cands), len(ctx), "cached" if warm else "new")
            self.cache[key] = (reply, lm)
            if len(self.cache) > self.cache_size:
                self.cache.popitem(last=False)
            if self.n % 500 == 0:
                logger.info("requests scored={} cache_hits={} late={} missed={} avg={:.1f}ms",
                            self.n, self.hits, self.late, self.missed, self.ms / self.n)

        order = [int(i) for i in reply.split("\t")[0].split()]
        slack = None if deadline is None else round(deadline - time.monotonic() * 1000, 1)
        if slack is not None and slack < 0:
            self.missed += 1  # answered, but the client had already given up and kept Rime's order
        notes = [e[2] for e in entries]
        rime_first = rime_first_of(ranks, notes)
        self.recent.append({"t": time.monotonic(), "cands": cands, "ranks": ranks, "notes": notes,
                            "order": order, "used": slack is None or slack >= 0})
        self.record("decision", input=self.text(inp), ctx=self.text(ctx),
                    cands=[{"text": self.text(c), "rime_rank": r, "penalty": p, "note": self.text(n),
                            "lm": None if lm is None else round(lm[i], 2)}
                           for i, (r, p, n, c) in enumerate(entries)],
                    order=order, changed=order[0] != rime_first, cache=cached, ms=round(ms, 1),
                    margin=float(reply.split("\t")[1]) if "\t" in reply else None,
                    slack_ms=slack, used=slack is None or slack >= 0)
        return reply

    def commit(self, line: str) -> None:
        """Attribute a committed text to the latest decision that offered it."""
        f = line.rstrip("\n").split("\t")
        if len(f) != 3:
            return
        keys, text = f[1], f[2]
        match = None
        now = time.monotonic()
        for d in reversed(self.recent):
            if now - d["t"] > MATCH_WINDOW_S:
                break
            if d["used"] and text in d["cands"]:
                i = d["cands"].index(text)
                rime_first = rime_first_of(d["ranks"], d["notes"])
                match = {"ai_pos": d["order"].index(i), "rime_rank": d["ranks"][i],
                         "ai_first": d["order"][0] == i, "rime_first": i == rime_first,
                         "changed": d["order"][0] != rime_first, "correction": self.text(d["notes"][i]) or None,
                         "age_ms": round((now - d["t"]) * 1000)}
                break
        c = self.commits
        if match:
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
        self.record("commit", keys=self.text(keys), text=self.text(text), decision=match)

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            line = await asyncio.wait_for(reader.readline(), timeout=1.0)
            if line.startswith(b"AIPC\t"):
                self.commit(line.decode("utf-8", "replace"))
            elif line:
                try:
                    reply = self.answer(line.decode("utf-8", "replace"))
                except Exception as e:  # keep serving; the client falls back to Rime's order
                    logger.exception("scoring failed")
                    self.record("error", error=f"{type(e).__name__}: {e}")
                    reply = f"ERR {type(e).__name__}"
                writer.write(reply.encode() + b"\n")
                await writer.drain()
        except (asyncio.TimeoutError, ConnectionError):
            pass
        finally:
            writer.close()


def warm_up(scorer: Scorer, beta: float) -> None:
    """Run the shapes typing produces (1-10 candidates of 1-4 tokens, short and long contexts)
    once, so CUDA loads its kernels now instead of during the first keystrokes."""
    words = ["的", "我们", "这个问题", "实验结果表明", "一下", "以下", "他们", "可以", "时间复杂度", "动量"]
    for ctx in ("好", "我觉得这个方案还可以", "我觉得这个方案还可以但是需要再讨论一下细节然后我们再"):
        for n in range(1, len(words) + 1):
            for shift in range(4):  # different token lengths in the batch
                cands = words[shift:] + words[:shift]
                scorer.prefixes.clear()  # both the new-context and the cached-context paths
                scorer.order(ctx, cands[:n], list(range(n)), beta)
                scorer.order(ctx, cands[:n][::-1], list(range(n)), beta)
    scorer.prefixes.clear()


async def serve(args: argparse.Namespace) -> None:
    device = "cuda" if torch.cuda.is_available() and not args.cpu else "cpu"
    torch.set_num_threads(min(4, os.cpu_count() or 1))

    def load() -> Scorer:
        t = time.perf_counter()
        scorer = Scorer(args.model, device)
        warm_up(scorer, args.beta)
        logger.info("model {} on {} loaded in {:.1f}s", Path(args.model).name, device, time.perf_counter() - t)
        return scorer

    service = Service(load, args.beta, args.context_chars, args.idle_unload_min * 60, args.log_text)
    service.record("service", what="start", model=Path(args.model).name, beta=args.beta, log_text=args.log_text)
    service.ensure_loaded()
    idle_task = asyncio.create_task(service.unload_when_idle())
    sock = Path(args.socket)
    sock.unlink(missing_ok=True)
    server = await asyncio.start_unix_server(service.handle, path=str(sock))
    sock.chmod(0o600)
    logger.info("listening on {}; decision log in {}", sock, args.log_dir)

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for s in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(s, stop.set)
    async with server:
        await stop.wait()
    idle_task.cancel()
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
    p.add_argument("--log-dir", type=Path, default=state / "aipinyin")
    p.add_argument("--log-text", action=argparse.BooleanOptionalAction, default=True,
                   help="write context, candidates and committed text to the decision log (else only lengths)")
    p.add_argument("--cpu", action="store_true")
    args = p.parse_args()
    setup_logging(args.log_dir)
    asyncio.run(serve(args))


if __name__ == "__main__":
    main()
