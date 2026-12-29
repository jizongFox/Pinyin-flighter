#!/usr/bin/env bash
# 撤销 ai/install.sh：停掉并删除后台服务，移除 Rime 过滤器，让 Rime 恢复原顺序。
#   --purge  同时删除 ai/.venv 和 ai/models（约 10 GB，重装时需重新下载），以及个人训练保存的文字和结果
# 可重复运行。
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/../lib.sh"
AI="$HERE/ai"
UNIT="aipinyin.service"
UNIT_FILE="$HOME/.config/systemd/user/$UNIT"

[[ $EUID -ne 0 ]] || die "请用普通用户运行"

"$AI/personal.sh" disable ${1:+"$1"}

log "停止并删除后台服务 $UNIT"
systemctl --user disable --now "$UNIT" >/dev/null 2>&1 || true
rm -f "$UNIT_FILE"
systemctl --user daemon-reload

log "移除 Rime 过滤器"
rm -f "$RIME_DIR/aipinyin.yaml" "$RIME_DIR/lua/aipinyin.lua" "$RIME_DIR/lua/aipinyin_client.so"

if fcitx_running && fcitx_has_im "$IM"; then
  log "重启 fcitx5，由 fcitx5-rime 重新部署"
  touch "$RIME_DIR/rime_ice.custom.yaml"  # 让 fcitx5-rime 一定重新部署
  fcitx_restart present "$IM"
  schema="$RIME_DIR/build/rime_ice.schema.yaml"
  removed() { [[ -f $schema && ! $schema -ot $RIME_DIR/rime_ice.custom.yaml ]] && ! grep -q 'lua_filter@\*aipinyin' "$schema"; }
  for _ in $(seq 1 240); do removed && break; sleep 0.5; done
  removed || warn "部署结果里仍有过滤器，请在顶栏菜单里点“重新部署”"
fi

if [[ ${1:-} == --purge ]]; then
  log "删除 Python 环境和模型"
  rm -rf "$AI/.venv" "$AI/models"
fi
rm -f "$AI/state/installed"
log "AI 层已卸载，Rime 恢复原顺序。"
