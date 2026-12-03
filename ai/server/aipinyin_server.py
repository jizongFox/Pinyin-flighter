"""aipinyin daemon: reorders Rime candidates with a local LM that sees the preceding text.

Protocol (one request per connection, UTF-8, tab-separated, newline-terminated):
  request : AIP2 \t <deadline_ms> \t <context> \t <rank_1> \t <cand_1> \t <rank_2> \t <cand_2> ...
            AIP1 \t <context> \t ...        (same without a deadline; health checks and tests)
  reply   : indices into the candidate list, best first, space-separated, e.g. "1 0 2"
            or "ERR <reason>"
rank_i is the candidate's position in Rime's list (0 = Rime's first choice).
deadline_ms is CLOCK_MONOTONIC in ms; a request read after its deadline is skipped ("ERR late"),
so requests the client has already given up on never delay newer ones.
Logs only counts, shapes and timings, never the text.
"""

import argparse
import asyncio
import gc
import logging
import os
import signal
import sys
import time
from collections import OrderedDict
from pathlib import Path

import torch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from scorer import Scorer  # noqa: E402

AI = Path(__file__).resolve().parent.parent
log = logging.getLogger("aipinyin")


class Service:
    """Answers requests; frees the GPU after idle_s without requests and reloads on demand."""

    def __init__(self, load, beta: float, ctx_chars: int, idle_s: float, cache_size: int = 4096):
        self.load, self.beta, self.ctx_chars, self.idle_s = load, beta, ctx_chars, idle_s
        self.scorer: Scorer | None = None
        self.loading: asyncio.Future | None = None
        self.last_used = time.monotonic()
        self.cache: OrderedDict[str, str] = OrderedDict()
        self.cache_size = cache_size
        self.n = self.hits = self.late = 0
        self.ms = 0.0

    def ensure_loaded(self) -> None:
        """Start loading the model in a worker thread if it is not loaded or loading."""
        if self.scorer is None and self.loading is None:
            self.loading = asyncio.get_running_loop().run_in_executor(None, self.load)
            self.loading.add_done_callback(self._loaded)

    def _loaded(self, fut: asyncio.Future) -> None:
        self.loading = None
        if fut.exception() is None:
            self.scorer = fut.result()
        else:
            log.error("loading the model failed: %s", fut.exception())

    async def unload_when_idle(self) -> None:
        while self.idle_s > 0:
            await asyncio.sleep(min(60, self.idle_s))
            if self.scorer is not None and time.monotonic() - self.last_used > self.idle_s:
                self.scorer = None
                gc.collect()
                torch.cuda.empty_cache()
                log.info("idle for %.0f min, model unloaded", self.idle_s / 60)

    def answer(self, line: str) -> str:
        self.last_used = time.monotonic()
        f = line.rstrip("\n").split("\t")
        if f[0] == "AIP2" and len(f) > 1:
            try:
                deadline = float(f[1])
            except ValueError:
                return "ERR bad deadline"
            if time.monotonic() * 1000 > deadline:
                self.late += 1
                if self.late % 50 == 1:
                    log.info("skipped %d late requests so far", self.late)
                return "ERR late"
            f = ["AIP1"] + f[2:]
        if len(f) < 4 or f[0] != "AIP1" or len(f) % 2:
            return "ERR bad request"
        ctx = f[1][-self.ctx_chars:]
        try:
            ranks = [int(r) for r in f[2::2]]
        except ValueError:
            return "ERR bad rank"
        cands = f[3::2]
        key = "\t".join([ctx] + f[2:])
        if key in self.cache:
            self.cache.move_to_end(key)
            self.hits += 1
            return self.cache[key]
        if self.scorer is None:
            self.ensure_loaded()
            return "ERR loading"
        t = time.perf_counter()
        warm = ctx in self.scorer.prefixes
        reply = " ".join(map(str, self.scorer.order(ctx, cands, ranks, self.beta)))
        ms = (time.perf_counter() - t) * 1000
        self.ms += ms
        self.n += 1
        if ms > 50:
            log.info("slow request %.0fms: %d candidates, %d context chars, context %s",
                     ms, len(cands), len(ctx), "cached" if warm else "new")
        self.cache[key] = reply
        if len(self.cache) > self.cache_size:
            self.cache.popitem(last=False)
        if self.n % 500 == 0:
            log.info("requests scored=%d cache_hits=%d late=%d avg=%.1fms",
                     self.n, self.hits, self.late, self.ms / self.n)
        return reply

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            line = await asyncio.wait_for(reader.readline(), timeout=1.0)
            if line:
                try:
                    reply = self.answer(line.decode("utf-8", "replace"))
                except Exception as e:  # keep serving; the client falls back to Rime's order
                    log.exception("scoring failed")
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
        log.info("model %s on %s loaded in %.1fs", Path(args.model).name, device, time.perf_counter() - t)
        return scorer

    service = Service(load, args.beta, args.context_chars, args.idle_unload_min * 60)
    service.ensure_loaded()
    idle_task = asyncio.create_task(service.unload_when_idle())
    sock = Path(args.socket)
    sock.unlink(missing_ok=True)
    old = os.umask(0o177)
    server = await asyncio.start_unix_server(service.handle, path=str(sock))
    os.umask(old)
    log.info("listening on %s", sock)

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for s in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(s, stop.set)
    async with server:
        await stop.wait()
    idle_task.cancel()
    sock.unlink(missing_ok=True)
    log.info("stopped")


def main() -> None:
    runtime = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--socket", default=os.environ.get("AIPINYIN_SOCKET", f"{runtime}/aipinyin.sock"))
    p.add_argument("--model", default=str(AI / "models" / "Qwen3-1.7B-Base"))
    p.add_argument("--beta", type=float, default=3.0, help="weight of Rime's own ranking (tuned in eval)")
    p.add_argument("--context-chars", type=int, default=32)
    p.add_argument("--idle-unload-min", type=float, default=30,
                   help="free the GPU after this many idle minutes (0 = never); reloads on the next request")
    p.add_argument("--cpu", action="store_true")
    args = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    asyncio.run(serve(args))


if __name__ == "__main__":
    main()
