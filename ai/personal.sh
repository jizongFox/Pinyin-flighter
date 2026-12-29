#!/usr/bin/env bash
# 让联想学习你自己打过的字（可选，默认不启用）。只在本机进行：保存的文字和训练结果都在 ai/state/personal/，
# 仅本人可读，不进 Git。候选排序和纠错不受影响。
#   enable [旧输入法历史.txt]  启用并立刻训练一次（约 3 分钟，需要 6 GB 空闲显存），以后每周在没人用电脑时重新训练
#   train                      现在就重新训练一次
#   disable [--purge]          停用；--purge 同时删除保存的文字和训练结果
# 可重复运行。
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/../lib.sh"
AI="$HERE/ai"
PERSONAL="$AI/state/personal"
UNITS="$HOME/.config/systemd/user"
DROPIN="$UNITS/aipinyin.service.d/85-personal.conf"

[[ $EUID -ne 0 ]] || die "请用普通用户运行"
train() {
  HF_HUB_OFFLINE=1 PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True "$AI/.venv/bin/python" "$AI/server/personal.py" --now "$@"
}

case "${1:-}" in
  enable)
    [[ -f $AI/state/installed ]] || die "请先安装 AI 层：$AI/install.sh"
    log "训练（用打过的字，约 3 分钟）"
    train ${2:+--import "$2"}
    log "设定每周训练，并让联想使用训练结果"
    mkdir -p "$(dirname "$DROPIN")"
    sed "s|@AI@|$AI|g" "$AI/systemd/aipinyin-train.service.in" > "$UNITS/aipinyin-train.service"
    cp "$AI/systemd/aipinyin-train.timer" "$UNITS/aipinyin-train.timer"
    printf '[Service]\nEnvironment="AIPINYIN_PERSONAL=%s"\n' "$PERSONAL/adapter.safetensors" > "$DROPIN"
    systemctl --user daemon-reload
    systemctl --user enable --now aipinyin-train.timer >/dev/null 2>&1
    systemctl --user restart aipinyin.service
    log "完成。上次训练的结果：$PERSONAL/last.json"
    ;;
  train)
    train  # 正在运行的服务会在一分钟内换用新结果
    ;;
  disable)
    log "停用"
    systemctl --user disable --now aipinyin-train.timer >/dev/null 2>&1 || true
    systemctl --user stop aipinyin-train.service >/dev/null 2>&1 || true
    rm -f "$UNITS/aipinyin-train.service" "$UNITS/aipinyin-train.timer" "$DROPIN"
    systemctl --user daemon-reload
    systemctl --user try-restart aipinyin.service
    if [[ ${2:-} == --purge ]]; then
      log "删除保存的文字和训练结果"
      rm -rf -- "$PERSONAL"
    fi
    ;;
  *) sed -n '2,8s/^# \{0,1\}//p' "${BASH_SOURCE[0]}"; exit 2 ;;
esac
