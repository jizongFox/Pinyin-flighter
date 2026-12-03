#!/usr/bin/env bash
# 在 Rime 层（../install.sh）之上安装 AI 重排层：
#   Rime Lua 过滤器 → 本机 Unix socket → 本地语言模型服务（systemd 用户服务）
# 不需要 root，不联网（首次准备环境和模型除外）。可重复运行。
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/../lib.sh"
AI="$HERE/ai"
AI_STATE="$AI/state"
UNIT="aipinyin.service"
UNIT_FILE="$HOME/.config/systemd/user/$UNIT"
SOCK="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/aipinyin.sock"

[[ $EUID -ne 0 ]] || die "请用普通用户运行"
[[ -f $STATE/installed ]] || die "请先安装 Rime 层：$HERE/install.sh"
fcitx_running || die "fcitx5 没有在运行"
mkdir -p "$AI_STATE"

log "准备 Python 环境和模型（首次需下载约 6 GB）"
"$AI/setup_env.sh"

log "编译 Lua 客户端模块"
"$AI/rime/build.sh" >/dev/null

log "启动后台服务 $UNIT"
mkdir -p "$(dirname "$UNIT_FILE")"
sed "s|@AI@|$AI|g" "$AI/systemd/aipinyin.service.in" > "$UNIT_FILE"
systemctl --user daemon-reload
systemctl --user enable "$UNIT" >/dev/null 2>&1
systemctl --user restart "$UNIT"
for _ in $(seq 1 120); do
  reply=$("$AI/.venv/bin/python" "$AI/tests/ask.py" "$SOCK" 2>/dev/null || true)
  [[ $reply == "1 0" ]] && break
  sleep 1
done
[[ $reply == "1 0" ]] || die "后台服务没有正常应答（$reply），见 journalctl --user -u $UNIT"

log "放入 Rime 过滤器 → $RIME_DIR"
# 原子替换：fcitx5 可能正映射着旧的 aipinyin_client.so，原地覆盖会让它崩溃
install_file "$HERE/rime/rime_ice.custom.yaml" "$RIME_DIR/rime_ice.custom.yaml"  # 含对 aipinyin.yaml 的可选引用
install_file "$AI/rime/aipinyin.yaml" "$RIME_DIR/aipinyin.yaml"
install_file "$AI/rime/aipinyin.lua" "$RIME_DIR/lua/aipinyin.lua"
install_file "$AI/rime/build/aipinyin_client.so" "$RIME_DIR/lua/aipinyin_client.so"

log "重启 fcitx5，由 fcitx5-rime 重新部署"
fcitx_restart present "$IM"
schema="$RIME_DIR/build/rime_ice.schema.yaml"
# 部署完成 = 方案比刚放入的配置新，且挂上了过滤器（旧的部署结果也有过滤器，不能只看这一点）
deployed() { [[ -f $schema && ! $schema -ot $RIME_DIR/aipinyin.yaml && ! $schema -ot $RIME_DIR/rime_ice.custom.yaml ]] &&
             grep -q 'lua_filter@\*aipinyin' "$schema"; }
for _ in $(seq 1 240); do deployed && break; sleep 0.5; done
deployed || die "fcitx5-rime 没有在 2 分钟内部署好过滤器，检查 $RIME_DIR/build"

touch "$AI_STATE/installed"
log "完成。服务状态：systemctl --user status $UNIT；卸载：$AI/uninstall.sh"
