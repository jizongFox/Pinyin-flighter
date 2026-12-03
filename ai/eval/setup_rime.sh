#!/usr/bin/env bash
# Build rime_topk, rime_keys and two private Rime user dirs with exactly the installed configuration
# (same pinned rime-ice, grammar model and custom yaml as install.sh), without user learning data:
#   rime_user/  plain Rime
#   rime_ai/    plus the aipinyin layer (what ai/install.sh adds)
set -euo pipefail
EVAL="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$EVAL/../../lib.sh"

gcc -O2 -o "$EVAL/rime_topk" "$EVAL/rime_topk.c" /usr/lib/x86_64-linux-gnu/librime.so.1
gcc -O2 -o "$EVAL/rime_keys" "$EVAL/rime_keys.c" /usr/lib/x86_64-linux-gnu/librime.so.1
"$EVAL/../rime/build.sh" >/dev/null

for name in rime_user rime_ai; do
  dir="$EVAL/$name"
  rm -rf "$dir" && mkdir -p "$dir"
  unzip -oq "$RIME_ICE_ZIP" -d "$dir"
  ln -f "$CACHE/$GRAM_NAME" "$dir/$GRAM_NAME" 2>/dev/null || cp "$CACHE/$GRAM_NAME" "$dir/"
  cp "$HERE/rime/default.custom.yaml" "$HERE/rime/rime_ice.custom.yaml" "$dir/"
  if [[ $name == rime_ai ]]; then
    cp "$EVAL/../rime/aipinyin.yaml" "$dir/"
    cp "$EVAL/../rime/aipinyin.lua" "$EVAL/../rime/build/aipinyin_client.so" "$dir/lua/"
  fi
  echo "$name: $(echo nihao | "$EVAL/rime_topk" "$dir" rime_ice 3 2>/dev/null)"
done
