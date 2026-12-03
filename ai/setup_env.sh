#!/usr/bin/env bash
# Prepare ai/.venv (pinned by requirements.lock.txt) and the pinned model. Safe to re-run.
set -euo pipefail
AI="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MODEL_REPO="Qwen/Qwen3-1.7B-Base"
MODEL_REV="ea980cb0a6c2ae4b936e82123acc929f1cec04c1"
MODEL_SHA256="6df85b39330e5a425ee36253d0f894e4387e4f0a15b9c53cb467d668e6b3a841"
MODEL_DIR="$AI/models/Qwen3-1.7B-Base"

command -v uv >/dev/null || { echo "需要 uv（https://docs.astral.sh/uv/）" >&2; exit 1; }
[[ -x $AI/.venv/bin/python ]] || uv venv -q --python 3.12 "$AI/.venv"
uv pip sync -q --python "$AI/.venv/bin/python" \
  --index-url https://pypi.org/simple --extra-index-url https://download.pytorch.org/whl/cu128 \
  "$AI/requirements.lock.txt"

if ! echo "$MODEL_SHA256  $MODEL_DIR/model.safetensors" | sha256sum -c --status 2>/dev/null; then
  "$AI/.venv/bin/hf" download "$MODEL_REPO" --revision "$MODEL_REV" --local-dir "$MODEL_DIR" --exclude '*.md' >/dev/null
  echo "$MODEL_SHA256  $MODEL_DIR/model.safetensors" | sha256sum -c --status ||
    { echo "模型校验失败：$MODEL_DIR/model.safetensors" >&2; exit 1; }
fi
