# Rime 层：fcitx5 + 雾凇拼音 + 万象语法模型

`./install.sh` 在现有 fcitx5 上**加一个** Rime 输入法：已有的输入法、环境变量、系统设置都不动，可一键精确卸载。AI 层（`ai/`）建在它之上。

```
fcitx5 框架（不动）
 ├─ 英文键盘（不动）
 ├─ 已有的输入法（不动，例如 fcitx5 自带的“拼音”）
 └─ Rime  ← 新增：雾凇拼音 2026.06.30 + 万象 LTS 语法模型
```

## 安装 / 卸载

```bash
./install.sh     # 会要一次 sudo 密码（只用于 apt install fcitx5-rime）
./uninstall.sh   # 精确撤销；Rime 学到的词频先备份到 state/；若装了 AI 层会先卸掉它
```

两个脚本都可以重复运行。需要 Debian / Ubuntu 系（用 apt 安装 `fcitx5-rime`），在 Ubuntu 26.04（GNOME，Wayland）上测试。

## 改动了什么

| 改动 | 位置 | 卸载时 |
|---|---|---|
| 新装 1 个包 | `fcitx5-rime` | `apt remove`（仅当它是本脚本装的） |
| 方案、词库、模型 | `~/.local/share/fcitx5/rime/` | 删除安装后新增的一切，安装前就有的文件不动 |
| 输入法列表加一项 | `~/.config/fcitx5/profile`（经 fcitx5 D-Bus 修改） | 经 D-Bus 恢复成安装前的列表（`state/profile.orig`） |
| 一项 Rime 插件设置 | `~/.config/fcitx5/conf/rime.conf`（已存在则不写） | 删除（安装前就有的不动） |

安装前状态记录在 `state/snapshot.env` 和 `state/rime-dir-preexisting.txt`。下载缓存在 `cache/`，有 sha256 校验。安装时先在临时副本里检查部署，再重启 fcitx5、由 fcitx5-rime 部署；文件都是原子替换（fcitx5 可能正映射着旧的 `.so`，原地覆盖会让它崩溃）。

## 使用

- `Ctrl+,` 或左 `Shift`：在英文和 Rime 之间切换；正在打的字母按原样上屏（打 `shuru` 再按左 `Shift` 得到 `shuru`）
- `-` / `=` 翻页，`[` / `]` 以词定字，`Ctrl+Delete` 删掉/降权某个候选
- `F4` 方案菜单（简繁等），`v` 开头打符号，`rq` / `sj` 日期时间，`cC1+2` 计算器
- 选过的词会被记住，越用越准

## 定制

改 `rime/*.custom.yaml` 后重新运行 `./install.sh`，或者直接改 `~/.local/share/fcitx5/rime/` 下同名文件，再在顶栏菜单点“重新部署”。

- `rime/default.custom.yaml`：只留全拼；每页 7 个候选；中英切换交给 fcitx5 的左 Shift；方案菜单只留 F4（不抢 VS Code 的 Ctrl+\`）
- `rime/rime_ice.custom.yaml`：语法模型参数；以 `__include: aipinyin:/patch?` 可选引用 AI 层的配置

## 选型依据（58 句整句测试，首选正确数）

| 方案 | 结果 |
|---|---|
| 雾凇拼音，不加模型 | 48 |
| 雾凇 + 万象模型（官方参数） | 51 |
| **雾凇 + 万象模型（collocation_penalty −18）** | **52** |
| 万象拼音完整方案 | 52（错在更常见的句子上，且更复杂） |
