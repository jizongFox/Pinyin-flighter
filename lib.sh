# Shared settings and helpers for install.sh / uninstall.sh. Sourced, not executed.

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CACHE="$HERE/cache"
STATE="$HERE/state"
SNAPSHOT="$STATE/snapshot.env"           # what existed before the first install
PREEXISTING="$STATE/rime-dir-preexisting.txt"

RIME_DIR="$HOME/.local/share/fcitx5/rime"
RIME_CONF="$HOME/.config/fcitx5/conf/rime.conf"
PROFILE="$HOME/.config/fcitx5/profile"
SHARED_DATA_DIR="/usr/share/rime-data"
PKG="fcitx5-rime"
IM="rime"

RIME_ICE_VERSION="2026.06.30"
RIME_ICE_URL="https://github.com/iDvel/rime-ice/releases/download/$RIME_ICE_VERSION/full.zip"
RIME_ICE_SHA256="675d23b070be00e1b800f9a6db033ef98f4493cd5b568ed8aa3b3541769c46ac"
RIME_ICE_ZIP="$CACHE/rime-ice-$RIME_ICE_VERSION-full.zip"

GRAM_NAME="wanxiang-lts-zh-hans.gram"
GRAM_URL="https://github.com/amzxyz/rime-wanxiang-data/releases/download/LTS/$GRAM_NAME"
GRAM_SHA256="e9ddd501b7d536bc5ea1346f8f900ae49a719a05be349e0a17cb27e717143ca5"

PY=/usr/bin/python3

log() { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m注意:\033[0m %s\n' "$*" >&2; }
die() { printf '\033[1;31m错误:\033[0m %s\n' "$*" >&2; exit 1; }

# Replace <dst> with a copy of <src> atomically (copy next to it, then rename). A running process
# that has the old file mapped (fcitx5 with aipinyin_client.so, librime with the grammar model)
# keeps its copy; overwriting in place would corrupt the mapping and crash it.
install_file() {  # <src> <dst>
  local tmp
  tmp="$(dirname "$2")/.$(basename "$2").tmp.$$"
  cp -f "$1" "$tmp" && mv -f "$tmp" "$2"
}

pkg_installed() {
  dpkg-query -W -f='${Status}' "$PKG" 2>/dev/null | grep -q 'install ok installed'
}

# Run an apt command as root. Without a terminal to ask for the password, print it for the user instead.
run_apt() {
  if sudo -n true 2>/dev/null || [[ -t 0 ]]; then
    sudo apt-get "$@"
  else
    warn "需要管理员密码。请在终端里执行：sudo apt-get $*"
    warn "执行完后重新运行 $(basename "$0")"
    exit 3
  fi
}

# --- fcitx5 over D-Bus ------------------------------------------------------

fcitx_call() {
  busctl --user --json=short call org.fcitx.Fcitx5 /controller org.fcitx.Fcitx.Controller1 "$@"
}

fcitx_running() {
  busctl --user status org.fcitx.Fcitx5 >/dev/null 2>&1
}

fcitx_has_im() {  # is <im> loaded and available
  fcitx_call AvailableInputMethods 2>/dev/null |
    "$PY" -c 'import json,sys; sys.exit(0 if any(i[0]==sys.argv[1] for i in json.load(sys.stdin)["data"][0]) else 1)' "$1"
}

fcitx_group_has_im() {  # is <im> in the current input method group
  local group
  group=$(fcitx_call CurrentInputMethodGroup | "$PY" -c 'import json,sys; print(json.load(sys.stdin)["data"][0])')
  fcitx_call InputMethodGroupInfo s "$group" |
    "$PY" -c 'import json,sys; sys.exit(0 if any(i[0]==sys.argv[1] for i in json.load(sys.stdin)["data"][1]) else 1)' "$1"
}

# Restart fcitx5 in place (it re-execs itself, keeping its original session environment),
# then wait until <im> is available (expect=present) or gone (expect=absent).
fcitx_restart() {
  local expect=$1 im=$2
  # fcitx5 may exit before replying, so a D-Bus error here is expected
  fcitx_call Restart >/dev/null 2>&1 || true
  sleep 1
  for _ in $(seq 1 60); do
    if fcitx_running; then
      if [[ $expect == present ]] && fcitx_has_im "$im"; then return 0; fi
      if [[ $expect == absent ]] && ! fcitx_has_im "$im"; then return 0; fi
    fi
    sleep 0.5
  done
  die "fcitx5 重启后 30 秒内没有达到预期状态（$im $expect）"
}

# add:     put <im> right after the keyboard layout (so it becomes the default IM).
# restore: drop <im> and bring back the item list saved in <orig_profile>; items added since stay at the end.
# fcitx5 saves the profile itself.
fcitx_edit_group() {
  local op=$1 im=$2 orig=${3:-} group json
  local -a args
  group=$(fcitx_call CurrentInputMethodGroup | "$PY" -c 'import json,sys; print(json.load(sys.stdin)["data"][0])')
  json=$(fcitx_call InputMethodGroupInfo s "$group")
  mapfile -d '' args < <("$PY" - "$op" "$im" "$json" "$group" "$orig" <<'EOF'
import configparser, json, sys
op, im, raw, group, orig = sys.argv[1:]
layout, items = json.loads(raw)["data"]
items = [i for i in items if i[0] != im]
if op == "add":
    pos = 1 if items and items[0][0].startswith("keyboard-") else 0
    items.insert(pos, [im, ""])
elif op == "restore":
    cp = configparser.ConfigParser(interpolation=None, strict=False)
    cp.optionxform = str
    cp.read(orig, encoding="utf-8")
    gidx = next(s.split("/")[1] for s in cp.sections()
                if s.count("/") == 1 and s.startswith("Groups/") and cp[s].get("Name") == group)
    old = [[cp[s]["Name"], cp[s].get("Layout", "")]
           for s in sorted((s for s in cp.sections() if s.startswith(f"Groups/{gidx}/Items/")),
                           key=lambda s: int(s.rsplit("/", 1)[1]))]
    names = {n for n, _ in old}
    items = [i for i in old if i[0] != im] + [i for i in items if i[0] not in names]
out = [layout, str(len(items))] + [x for pair in items for x in pair]
sys.stdout.write("\0".join(out) + "\0")
EOF
  )
  fcitx_call SetInputMethodGroupInfo 'ssa(ss)' "$group" "${args[@]}" >/dev/null
}
