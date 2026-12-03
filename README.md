# fcitx5 + Rime（雾凇拼音 + 万象语法模型）

在现有 fcitx5 上**加一个** Rime 输入法，原来的“拼音”引擎、环境变量、系统设置都不动，可一键卸载。

```
fcitx5 框架（不动）
 ├─ 英文键盘（不动）
 ├─ Rime  ← 新增：雾凇拼音 2026.06.30 + 万象 LTS 语法模型
 └─ 拼音（原有，不动，云拼音照旧）
```

## 安装 / 卸载

```bash
./install.sh     # 会要一次 sudo 密码（只用于 apt install fcitx5-rime）
./uninstall.sh   # 精确撤销；Rime 学到的词频先备份到 state/；若装了 AI 层会先卸掉它
```

两个脚本都可以重复运行。

## 可选：AI 重排层（ai/）

在 Rime 之上用本机小语言模型结合上文重排候选、纠正打错一个字母的拼音、按拼音直接生成候选（试用，标〔AI〕）、上屏后联想下一个词，不需要 root、不联网。原理、评估结果和测试见 [ai/README.md](ai/README.md)。

```bash
ai/install.sh     # 安装（需要先装好本层）
ai/uninstall.sh   # 卸载，Rime 恢复原顺序
```

## 改动了什么

| 改动 | 位置 | 卸载时 |
|---|---|---|
| 新装 1 个包 | `fcitx5-rime` | `apt remove`（仅当它是本脚本装的） |
| 方案、词库、模型 | `~/.local/share/fcitx5/rime/` | 删除安装后新增的一切，安装前就有的（`kimpanel-theme/`）不动 |
| 输入法列表加一项 | `~/.config/fcitx5/profile`（经 fcitx5 D-Bus 修改） | 经 D-Bus 恢复成安装前的列表（`state/profile.orig`） |

安装前状态记录在 `state/snapshot.env` 和 `state/rime-dir-preexisting.txt`。
下载缓存在 `cache/`，有 sha256 校验。

## 使用

- `Ctrl+,` 或左 `Shift`：在英文和 Rime 之间切换（和以前一样，只是中文变成了 Rime）
- 原来的“拼音”：顶栏输入法菜单里选，或快速连按 `Ctrl+,`
- `-` / `=` 翻页，`[` / `]` 以词定字，`Ctrl+Delete` 删掉/降权某个候选
- `F4` 方案菜单（简繁等），`v` 开头打符号，`rq` / `sj` 日期时间，`cC1+2` 计算器
- 选过的词会被记住，越用越准

## 定制

改 `rime/*.custom.yaml` 后重新运行 `./install.sh`，或者直接改 `~/.local/share/fcitx5/rime/` 下同名文件，再在顶栏菜单点“重新部署”。

- `rime/default.custom.yaml`：只留全拼；每页 7 个候选；中英切换交给 fcitx5 的左 Shift；方案菜单只留 F4（不抢 VS Code 的 Ctrl+\`）
- `rime/rime_ice.custom.yaml`：语法模型参数

## 选型依据（58 句整句测试，首选正确数）

| 方案 | 结果 |
|---|---|
| 雾凇拼音，不加模型 | 48 |
| 雾凇 + 万象模型（官方参数） | 51 |
| **雾凇 + 万象模型（collocation_penalty −18）** | **52** |
| 万象拼音完整方案 | 52（错在更常见的句子上，且更复杂） |
