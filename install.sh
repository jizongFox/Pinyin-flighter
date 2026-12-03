#!/usr/bin/env bash
# 给 fcitx5 加一个 Rime 输入法（雾凇拼音 + 万象语法模型）。
# 不改动原有的“拼音”引擎、环境变量和系统设置；所有新增内容都记录在 state/ 里，uninstall.sh 据此精确撤销。
# 可重复运行。
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

[[ $EUID -ne 0 ]] || die "请用普通用户运行（需要 root 的那一步会自己调用 sudo）"
for c in curl unzip sha256sum busctl dpkg-query rime_deployer "$PY"; do
  command -v "$c" >/dev/null || die "缺少命令: $c"
done
fcitx_running || die "fcitx5 没有在运行"
mkdir -p "$CACHE" "$STATE"

# 1. 第一次运行时记录原状，之后不再覆盖
if [[ ! -f $SNAPSHOT ]]; then
  log "记录安装前的状态"
  {
    echo "FCITX5_RIME_PREINSTALLED=$(pkg_installed && echo 1 || echo 0)"
    echo "RIME_DIR_PREEXISTED=$([[ -d $RIME_DIR ]] && echo 1 || echo 0)"
    echo "RIME_CONF_PREEXISTED=$([[ -e $RIME_CONF ]] && echo 1 || echo 0)"
  } > "$SNAPSHOT.tmp"
  if [[ -d $RIME_DIR ]]; then
    find "$RIME_DIR" -mindepth 1 -maxdepth 1 -printf '%f\n' | sort > "$PREEXISTING"
  else
    : > "$PREEXISTING"
  fi
  cp -p "$PROFILE" "$STATE/profile.orig"
  mv "$SNAPSHOT.tmp" "$SNAPSHOT"
fi

# 2. 下载并校验
fetch() {  # <url> <dest> <sha256>
  if [[ ! -f $2 ]] || ! echo "$3  $2" | sha256sum -c --status; then
    log "下载 $(basename "$2")"
    curl -fL --retry 3 -o "$2.part" "$1"
    mv "$2.part" "$2"
  fi
  echo "$3  $2" | sha256sum -c --status ||
    die "$(basename "$2") 校验失败（上游文件可能已更新），请检查 lib.sh 里的版本和 sha256"
}
fetch "$RIME_ICE_URL" "$RIME_ICE_ZIP" "$RIME_ICE_SHA256"
fetch "$GRAM_URL" "$CACHE/$GRAM_NAME" "$GRAM_SHA256"

# 3. 不覆盖安装前就存在的任何文件
mapfile -t ours < <(
  unzip -Z1 "$RIME_ICE_ZIP" | cut -d/ -f1
  printf '%s\n' "$GRAM_NAME" default.custom.yaml rime_ice.custom.yaml
)
for name in $(printf '%s\n' "${ours[@]}" | sort -u); do
  if grep -qxF "$name" "$PREEXISTING"; then
    die "$RIME_DIR/$name 在安装前就存在，为避免覆盖已中止"
  fi
done

# 4. 放入 Rime 用户目录
log "放入雾凇拼音 $RIME_ICE_VERSION 和语法模型 → $RIME_DIR"
mkdir -p "$RIME_DIR"
unzip -oq "$RIME_ICE_ZIP" -d "$RIME_DIR"
ln -f "$CACHE/$GRAM_NAME" "$RIME_DIR/$GRAM_NAME" 2>/dev/null || install_file "$CACHE/$GRAM_NAME" "$RIME_DIR/$GRAM_NAME"
install_file "$HERE/rime/default.custom.yaml" "$RIME_DIR/default.custom.yaml"
install_file "$HERE/rime/rime_ice.custom.yaml" "$RIME_DIR/rime_ice.custom.yaml"

log "预先部署 Rime（编译词库，约 10 秒）"
rime_deployer --build "$RIME_DIR" "$SHARED_DATA_DIR" "$RIME_DIR/build" > "$STATE/deploy.log" 2>&1 ||
  die "Rime 部署失败，详见 $STATE/deploy.log"
[[ -f $RIME_DIR/build/rime_ice.schema.yaml && -f $RIME_DIR/build/rime_ice.table.bin ]] ||
  die "Rime 部署后缺少编译产物，详见 $STATE/deploy.log"

# 5. 安装 fcitx5 的 Rime 插件
if pkg_installed; then
  log "$PKG 已安装"
else
  log "安装 $PKG（需要管理员密码）"
  run_apt install -y "$PKG"
fi

# 6. 让 fcitx5 加载 Rime，并把它加到输入法列表（排在英文键盘之后，成为默认中文输入法）
if ! fcitx_has_im "$IM"; then
  log "重启 fcitx5 以加载 Rime"
  fcitx_restart present "$IM"
fi
if ! fcitx_group_has_im "$IM"; then
  log "把 Rime 加入输入法列表（原“拼音”保留）"
  fcitx_edit_group add "$IM"
fi
fcitx_group_has_im "$IM" || die "没能把 Rime 加入输入法列表"

touch "$STATE/installed"
log "完成。按 Ctrl+, 或左 Shift 切换到中文即为 Rime；原“拼音”可从顶栏输入法菜单选择。"
log "卸载：bash $HERE/uninstall.sh"
