#!/usr/bin/env bash
# 撤销 install.sh 做的所有改动，恢复到安装前的状态。Rime 学到的用户词频会先打包备份到 state/。
# 可重复运行。
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

[[ $EUID -ne 0 ]] || die "请用普通用户运行"
[[ -f $SNAPSHOT && -f $PREEXISTING ]] || die "没有找到安装记录（$SNAPSHOT），无法安全卸载"
source "$SNAPSHOT"

# 0. AI 层建在 Rime 层之上，先卸掉（后台服务不在 Rime 目录里，必须单独停）
if [[ -f $HERE/ai/state/installed ]]; then
  "$HERE/ai/uninstall.sh"
fi

# 1. 输入法列表恢复成安装前的样子（移除 Rime，找回安装前就有的输入法）
if fcitx_running; then
  log "恢复输入法列表（移除 Rime，找回安装前的输入法）"
  fcitx_edit_group restore "$IM" "$STATE/profile.orig"
else
  warn "fcitx5 没有在运行，直接用安装前的备份覆盖 $PROFILE"
  cp -p "$STATE/profile.orig" "$PROFILE"
fi

# 2. 卸载插件包（只有当它是由 install.sh 装上的）
if [[ $FCITX5_RIME_PREINSTALLED == 0 ]] && pkg_installed; then
  log "卸载 $PKG（需要管理员密码）"
  run_apt remove -y "$PKG"
fi

# 3. 重启 fcitx5，让 Rime 引擎退出并写完用户数据，再动文件
if fcitx_running; then
  log "重启 fcitx5"
  if [[ $FCITX5_RIME_PREINSTALLED == 0 ]]; then
    fcitx_restart absent "$IM"
  else
    fcitx_call Restart >/dev/null 2>&1 || true; sleep 3
  fi
fi

# 4. 备份 Rime 学到的用户数据
mapfile -t userdata < <(cd "$RIME_DIR" 2>/dev/null && ls -d -- *.userdb *.userdb.txt user.yaml installation.yaml sync 2>/dev/null || true)
if ((${#userdata[@]})); then
  backup="$STATE/rime-userdata-$(date +%Y%m%d-%H%M%S).tar.gz"
  tar -czf "$backup" -C "$RIME_DIR" -- "${userdata[@]}"
  log "Rime 用户数据已备份到 $backup"
fi

# 5. 删除安装后才出现在 Rime 目录里的一切，安装前就有的保持不动
if [[ -d $RIME_DIR ]]; then
  if [[ $RIME_DIR_PREEXISTED == 0 ]]; then
    log "删除 $RIME_DIR"
    rm -rf -- "$RIME_DIR"
  else
    log "清理 $RIME_DIR（保留安装前就有的：$(paste -sd' ' "$PREEXISTING")）"
    while IFS= read -r name; do
      grep -qxF "$name" "$PREEXISTING" || rm -rf -- "${RIME_DIR:?}/$name"
    done < <(find "$RIME_DIR" -mindepth 1 -maxdepth 1 -printf '%f\n')
  fi
fi
if [[ $RIME_CONF_PREEXISTED == 0 ]]; then rm -f -- "$RIME_CONF"; fi

rm -f "$SNAPSHOT" "$PREEXISTING" "$STATE/installed" "$STATE/deploy.log"
log "卸载完成。安装前的输入法列表备份在 $STATE/profile.orig（一般用不上）。"
