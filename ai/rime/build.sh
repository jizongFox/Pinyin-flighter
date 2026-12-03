#!/usr/bin/env bash
# Build the Lua C module against the system Lua 5.4 that librime-lua uses.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
mkdir -p build
gcc -O2 -Wall -Wextra -shared -fPIC -Ithird_party/lua5.4 \
  -o build/aipinyin_client.so aipinyin_client.c /usr/lib/x86_64-linux-gnu/liblua5.4.so.0
echo "built $(pwd)/build/aipinyin_client.so"
