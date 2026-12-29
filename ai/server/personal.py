"""A small personal addition to the model (LoRA), trained on this machine on what the user has typed.

usage: personal.py --dir DIR [--log-dir DIR] [--import FILE] [--now]

Collects new text from the decision log into DIR/typed.jsonl (kept when the log is deleted). Once a week, while
nobody uses the computer, trains DIR/adapter.safetensors on it. The model's own weights are never changed, and
the server turns the addition on for predictions only: it makes the ranking of candidates worse.

Exit status 75: a training is due but not now (someone is there, or the GPU is full); try again later.
Prints counts, never text. Everything in DIR is private: mode 0600, and git ignores ai/state/.
"""

import argparse
import fcntl
import gzip
import json
import math
import os
import random
import subprocess
import sys
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

AI = Path(__file__).resolve().parent.parent
MODEL = AI / "models/Qwen3-1.7B-Base"
LATER = 75  # EX_TEMPFAIL

LAYERS = ("mlp.down_proj",)  # as good as five places per layer, and a prediction takes 2 ms longer instead of 8
RANK, SCALE, RATE = 16, 2.0, 2e-4
WINDOW = 220            # characters per piece of text; pieces overlap by half
MAX_CHARS = 300_000     # the most recent text only: about 8 minutes of training
EXAM_CHARS = 3000       # the newest text is not trained on, but used to compare the new addition with the current one
EXAM_WORDS = 600
SHOWN = 7               # predictions the user can see
PAUSE_S = 120           # a new line in the text after this long without typing
WEEK_S = 7 * 86400 - 3600
AWAY_S = 600
FREE_MIB = 6000


# --- using it (the server) ---------------------------------------------------------------

class Personal:
    """The addition to each layer. Inside `with personal.on():` the model answers with it, outside without."""

    def __init__(self, model, tensors):
        self.parts = []
        for name, layer in layers(model):
            self.parts.append((layer, tensors[name + ".a"], tensors[name + ".b"]))

    @contextmanager
    def on(self):
        try:
            for layer, a, b in self.parts:
                layer.forward = added(layer, a, b)
            yield
        finally:
            for layer, _, _ in self.parts:
                layer.__dict__.pop("forward", None)


def layers(model):
    for i, block in enumerate(model.model.layers):
        for name in LAYERS:
            yield f"{i}.{name}", block.get_submodule(name)


def added(layer, a, b):
    from torch.nn.functional import linear

    def forward(x):
        y = linear(x, layer.weight, layer.bias)
        return y + (x.to(a.dtype) @ a @ b).to(y.dtype)
    return forward


def load(path: Path, model, base: str) -> Personal:
    from safetensors import safe_open
    weight = next(model.parameters())
    with safe_open(path, "pt", device=str(weight.device)) as f:
        if (f.metadata() or {}).get("base") != base or set(f.keys()) != {f"{n}.{p}" for n, _ in layers(model) for p in "ab"}:
            raise ValueError("made for another model or version")
        return Personal(model, {k: f.get_tensor(k).to(weight.dtype) for k in f.keys()})


# --- the text ----------------------------------------------------------------------------

def private(path: Path, mode: str = "a"):
    return open(os.open(path, os.O_CREAT | os.O_WRONLY | (os.O_APPEND if mode == "a" else os.O_TRUNC), 0o600), mode, encoding="utf-8")


def typed(store: Path) -> list[dict]:
    if not store.exists():
        return []
    with store.open(encoding="utf-8") as lines:
        return [json.loads(line) for line in lines]


def collect(store: Path, log_dir: Path) -> int:
    """Append what was committed since the last call. -> number of commits added"""
    old = typed(store)
    after = old[-1]["time"] if old else ""
    new = {}
    for path in sorted(log_dir.glob("decisions*.jsonl*")):
        with (gzip.open if path.suffix == ".gz" else open)(path, "rt", encoding="utf-8", errors="replace") as lines:
            for line in lines:
                if '"commit"' not in line:
                    continue
                try:
                    r = json.loads(line)
                    if r["event"] == "commit" and r["time"] > after and isinstance(r["text"], str) and r["text"].strip():
                        new[line] = {"time": r["time"], "text": r["text"]}
                except (ValueError, KeyError, TypeError):
                    continue
    with private(store) as out:
        for r in sorted(new.values(), key=lambda r: r["time"]):
            out.write(json.dumps(r, ensure_ascii=False) + "\n")
    return len(new)


def import_history(store: Path, path: Path) -> int:
    """Put the history of another input method before everything else: one commit per line, newest first
    (fcitx5 pinyin's user.history as text). -> number of characters"""
    old = [r for r in typed(store) if r["time"]]
    text = "".join("".join(line.split()) for line in reversed(path.read_text(encoding="utf-8").splitlines()))
    with private(store, "w") as out:
        for r in [{"time": "", "text": text}, *old]:
            out.write(json.dumps(r, ensure_ascii=False) + "\n")
    return len(text)


def stream(commits: list[dict]) -> tuple[str, list[int]]:
    """(everything typed as one text, where each commit ends)"""
    parts, ends, length, before = [], [], 0, None
    for r in commits:
        when = datetime.fromisoformat(r["time"]).timestamp() if r["time"] else 0.0
        part = ("\n" if before is not None and when - before > PAUSE_S else "") + r["text"]
        parts.append(part)
        length += len(part)
        ends.append(length)
        before = when
    return "".join(parts), ends


# --- training ----------------------------------------------------------------------------

def train(scorer, text: str, stop=lambda: False, rest_s: float = 0.0):
    """One pass over the text: more passes learn it by heart and predict new text worse. -> tensors, or None if stopped"""
    import torch
    model, device = scorer.model, scorer.device
    model.requires_grad_(False)
    torch.manual_seed(0)
    tensors = {}
    for name, layer in layers(model):
        tensors[name + ".a"] = (torch.randn(layer.in_features, RANK, device=device) * SCALE * 0.1 / math.sqrt(RANK)).requires_grad_()
        tensors[name + ".b"] = torch.zeros(RANK, layer.out_features, device=device, requires_grad=True)
    # a carries the scale, so its steps are scaled with it to train like the usual a, b and separate scale
    optimizer = torch.optim.AdamW([{"params": [t for n, t in tensors.items() if n.endswith(".a")], "rate": RATE * SCALE},
                                   {"params": [t for n, t in tensors.items() if n.endswith(".b")], "rate": RATE}], weight_decay=0.01)
    pieces = [text[i:i + WINDOW] for i in range(0, max(1, len(text) - WINDOW), WINDOW // 2)]
    random.Random(1).shuffle(pieces)
    steps = max(1, len(pieces) // 8)
    with Personal(model, tensors).on():
        for step in range(steps):
            if stop():
                return None
            for group in optimizer.param_groups:
                group["lr"] = group["rate"] * min(1, (step + 1) / 20) * (1 - step / (4 * steps))
            batch = pieces[8 * step:8 * step + 8]
            for i in range(0, len(batch), 2):
                x, mask = scorer._batch([scorer.ids(p) for p in batch[i:i + 2]])
                logits = model(input_ids=x, attention_mask=mask).logits[:, :-1].float()
                loss = torch.nn.functional.cross_entropy(logits.transpose(1, 2), x[:, 1:], reduction="none")
                (loss * mask[:, 1:]).sum().div(mask[:, 1:].sum() * math.ceil(len(batch) / 2)).backward()
                time.sleep(rest_s)
            torch.nn.utils.clip_grad_norm_(tensors.values(), 1.0)
            optimizer.step()
            optimizer.zero_grad(set_to_none=True)
    return {n: t.detach().to(next(model.parameters()).dtype) for n, t in tensors.items()}


def exam(scorer, personal, text: str, ends: list[int]) -> int:
    """After how many of these commits does the text go on with one of the words shown?"""
    right = 0
    for end in ends:
        scorer.prefixes.clear()
        with personal.on() if personal else nothing():
            words = scorer.generator.predict(text[max(0, end - 32):end], k=SHOWN)
        right += any(text.startswith(w, end) for w in words)
    scorer.prefixes.clear()
    return right


@contextmanager
def nothing():
    yield


def away_s(log_dir: Path) -> float:
    """Seconds since the keyboard or mouse was used (GNOME), else since the input method was."""
    try:
        out = subprocess.run(["busctl", "--user", "call", "org.gnome.Mutter.IdleMonitor", "/org/gnome/Mutter/IdleMonitor/Core",
                              "org.gnome.Mutter.IdleMonitor", "GetIdletime"], capture_output=True, text=True, timeout=5, check=True).stdout
        return int(out.split()[1]) / 1000
    except (OSError, subprocess.SubprocessError, IndexError, ValueError):
        try:
            return time.time() - (log_dir / "decisions.jsonl").stat().st_mtime
        except OSError:
            return math.inf


def free_mib() -> int:
    out = subprocess.run(["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits"], capture_output=True, text=True, check=True).stdout
    return int(out.split()[0])


def renew(folder: Path, model: Path, stop, rest_s: float) -> dict | None:
    """Train on everything but the newest text, compare on that, and install the new addition if it is better."""
    sys.path.insert(0, str(AI / "server"))
    from generator import Generator
    from safetensors.torch import save_file
    from scorer import Scorer
    text, ends = stream(typed(folder / "typed.jsonl"))
    cut = len(text) - EXAM_CHARS
    marks = [e for e in ends if cut < e < len(text) and "\u3400" <= text[e] <= "\u9fff"]
    if cut < 10 * WINDOW or not marks:
        return {"result": "not enough text yet", "characters": len(text)}
    scorer = Scorer(str(model))
    scorer.generator = Generator(scorer)
    started = time.time()
    tensors = train(scorer, text[max(0, cut - MAX_CHARS):cut], stop, rest_s)
    if tensors is None:
        return None
    seconds = time.time() - started
    marks = sorted(random.Random(2).sample(marks, min(EXAM_WORDS, len(marks))))
    current_file = folder / "adapter.safetensors"
    try:
        current = load(current_file, scorer.model, model.name)
    except (OSError, ValueError):
        current = None
    new, old = exam(scorer, Personal(scorer.model, tensors), text, marks), exam(scorer, current, text, marks)
    if new > old:
        draft = folder / "adapter.new"
        save_file({n: t.contiguous().cpu() for n, t in tensors.items()}, draft, metadata={"base": model.name})
        draft.chmod(0o600)
        draft.replace(current_file)
    return {"result": "installed" if new > old else "kept the current one", "characters": cut, "seconds": round(seconds),
            "right": f"{new}/{len(marks)}", "right_before": f"{old}/{len(marks)}"}


def main() -> int:
    os.umask(0o077)
    state = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state"))
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--dir", type=Path, default=AI / "state/personal")
    p.add_argument("--log-dir", type=Path, default=state / "aipinyin")
    p.add_argument("--model", type=Path, default=MODEL)
    p.add_argument("--import", dest="history", type=Path, help="first add the history of another input method")
    p.add_argument("--now", action="store_true", help="train now, even if it is not due or someone is using the computer")
    args = p.parse_args()
    args.dir.mkdir(parents=True, exist_ok=True)
    lock = private(args.dir / "lock")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("already running")
        return 0
    if args.history:
        print(f"imported {import_history(args.dir / 'typed.jsonl', args.history)} characters")
    print(f"collected {collect(args.dir / 'typed.jsonl', args.log_dir)} new commits")
    last = args.dir / "last.json"
    if not args.now:
        if last.exists() and time.time() - last.stat().st_mtime < WEEK_S:
            return 0
        if away_s(args.log_dir) < AWAY_S or free_mib() < FREE_MIB:
            print("a training is due; waiting until nobody is there and the GPU has room")
            return LATER
    result = renew(args.dir, args.model, lambda: not args.now and away_s(args.log_dir) < 30, 0.01 if args.now else 0.0)
    if result is None:
        print("stopped: someone is using the computer again")
        return LATER
    with private(last, "w") as out:
        json.dump({"time": datetime.now().isoformat(timespec="seconds"), **result}, out)
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
