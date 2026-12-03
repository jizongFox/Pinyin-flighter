# 历史遗留（只作参考，不参与构建）

AI 拼音相关的工作统一在本工作目录进行。以下是之前尝试的存档，2026-12-02 从别处收拢到这里。

## cloudpinyin-fake/（原 `~/workspace/agentics/doubao`，2026-09-18）

- fcitx5 插件原型 V0：冒充 fcitx5 自带的 `cloudpinyin` 模块，只返回写死的假候选，不联网。
- 当时的结论（见其 README）：
  - 自带拼音调用云拼音的接口只有“拼音字符串 + 回调”，**拿不到上文**；外部插件也无法往自带拼音的候选里插词。
  - fcitx5 不会自动加载 `~/.local` 下的插件 `.so`，需要 `FCITX_ADDON_DIRS` 并手动重启，用起来很别扭。
- 用户当天决定不再继续，已按 README 恢复系统；装到系统里的文件早已删除。
- 存档只保留源码和文档，`build/`、`install/` 是编译产物，未保留。

## aipinyin.conf（原 `~/.config/fcitx5/conf/aipinyin.conf`）

- 来自 2026-09-20 13:43 用 `apt install ./fcitx5-ai-pinyin_0.1.0_amd64.deb` 装的插件，13:47 在配置工具里生成，当天 21:54 被 `apt purge`。
- `.deb` 文件和源码在本机都已找不到（工作目录、OpenCode 记录与快照、Codex/Claude/Cursor/Gemini/VS Code 记录都查过）。
- `Model=` 为空，大概率从未真正调通豆包接口。
- 配置项设计（上文字数、候选数、超时、密钥来源）可作为新插件配置的参考。
