<p align="center">
  <img src="docs/images/banner.png" alt="Pinyin-flighter：本地大模型加持的 Rime 拼音输入法" width="100%">
</p>

<p align="center">
  <img src="https://img.shields.io/badge/平台-Linux%20%2F%20fcitx5-2563eb" alt="Linux / fcitx5">
  <img src="https://img.shields.io/badge/引擎-Rime%20%2B%20雾凇拼音-7c3aed" alt="Rime + 雾凇拼音">
  <img src="https://img.shields.io/badge/模型-Qwen3--1.7B%20本机运行-16a34a" alt="Qwen3-1.7B 本机运行">
  <img src="https://img.shields.io/badge/网络-完全离线-0f766e" alt="完全离线">
  <img src="https://img.shields.io/badge/license-MIT-64748b" alt="MIT">
</p>

> **English.** Pinyin-flighter adds a small **local** language model (Qwen3-1.7B, on your own GPU) to the Rime pinyin input method on Linux (fcitx5). It reorders candidates using what you typed before, fixes one-letter typos, writes whole sentences that Rime's dictionary gets wrong, and predicts the next word after a commit — all offline, nothing you type leaves your machine. Every feature falls back to plain Rime within 80 ms if the model is slow or absent, and every parameter was tuned and measured on a real typing history. Install and uninstall are one command each and leave the rest of the system untouched.

## 为什么做这个

在 Linux 上打中文，常见的选择是 Rime：词库好、可定制，但它**不看上下文**——同一个 `dongliang`，前面写着“量化交易”还是“年轻人是国家的”，它给的首选都一样。主流输入法会看上下文、会纠错、会联想，但很多要把你打的字发到云端。

这个项目在 Rime 之上加一层**本机运行的小语言模型**：Rime 照常出候选，模型结合你刚才写的话来重排、补充。打的字不离开你的电脑；模型出任何问题，每个键最多等 80 ms 就退回 Rime 原样，不会卡住打字。

## 它能做什么

<p align="center">
  <img src="docs/images/demo.png" alt="四个功能：结合上文重排、错字纠正、整句生成、联想" width="100%">
</p>

- **结合上文重排**：同一个拼音，模型按“接在你刚写的话后面哪个最通顺”重新排序。
- **错字纠正**支持漏键、多键、邻键和换位。末尾三个简拼字母按反时也能结合上下文纠正，例如 `nijuedemzy` 可以得到 `你觉得怎么样〔nijuedezmy〕`。
- **整句生成**：模型按拼音直接写出 Rime 词库组不出来的整句，标 `〔AI〕`，和 Rime 的候选按同一个分数排序。逐键增量计算，每次按键回复前只要 0.2 ms。
- **联想**：上屏后预测下一词。空格选第 1 个，数字键选对应项。默认显示 7 个词；想让菜单更短，可在 `ai/rime/aipinyin.yaml` 设置 `predict_max_candidates: 3`。还有两个可选功能（见 [ai/README.md](ai/README.md)）：用你自己打过的字在本机训练，让联想更像你会说的话；在 OpenCode（终端或 Orca）里打字时，参考 AI 的上一条回复。

## 效果

在一位用户的真实打字历史上评测（数据不公开；每个参数在一半数据上调、在另一半上报告，方法见 [ai/README.md](ai/README.md)）：

| | 纯 Rime | 加 AI 层 |
|---|---|---|
| 同音词选错过的难题，首选正确 | 45.7% | **59.0%** |
| 普通输入，首选正确（不添乱） | 92.4% | 92.6% |
| 真实错字（差一个字母），正确词在前两位 | 2.1% | **53.1%** |
| 5–12 字的长句，正确句子在前三位 | 65.7% | **81.7%** |
| 上屏后，下一个词在前 5 个联想里 | — | 16.6% |
| 每条输入里最慢那一键（中位 / p95） | 0.7 / 0.9 ms | 26 / 39 ms |

我们也试过、并用数据**否掉**了一些看起来合理的做法：Rime 自带的纠错、雾凇的颠倒规则、全局模糊音都会让正确输入变差，得不偿失；按模型的最好一句直接替换首选不如 Rime 词库，所以生成的句子是“补充”而不是“取代”。

## 工作原理

```mermaid
flowchart LR
    K[按键] --> F[fcitx5]
    F --> R["fcitx5-rime / librime<br/>雾凇拼音 + 万象语法模型"]
    R -- 候选 --> L["Lua 层 aipinyin.lua<br/>重排 · 纠错 · 生成 · 联想"]
    L -- "Unix socket<br/>硬超时 80 ms" --> S["aipinyin 服务<br/>systemd 用户服务"]
    S --> M[("Qwen3-1.7B-Base<br/>本机 GPU")]
    S -- 打分 / 生成的文字 --> L
    L -- 排好的候选 --> F
```

- **Rime 在前，模型在后**：模型只对 Rime 的候选打分、补充；服务没开、超时、加载中、出错时，候选与纯 Rime 逐项相同（有测试保证）。
- **上文**：每个窗口记住最近上屏的 32 个字，模型按“接在后面是否通顺”打分；分数 = 模型对数概率 − 3·log(1 + Rime 排名)，兼顾 Rime 的词频。
- **整句生成**：按拼音位置做约束搜索，每个位置只保留“正好拼出前 p 个字母”的最好 4 段文字；敲一个字母只需在已算好的结果上查一步，模型计算放在回复之后、下一个键之前。
- **联想**：上屏后在输入末尾放一个空的 `prediction` 段，由 Lua 翻译器填上模型猜的词（与 librime-predict 同样的机制，但 Ubuntu 没有打包它）。

## 快速开始

需要：Debian / Ubuntu 系的 Linux 和 fcitx5（在 Ubuntu 26.04、GNOME、Wayland 上测试）；NVIDIA 显卡，约 4 GB 显存；约 10 GB 磁盘。

```bash
git clone https://github.com/jizongFox/Pinyin-flighter && cd Pinyin-flighter
./install.sh       # Rime 层：雾凇拼音 + 万象语法模型（只有 apt install fcitx5-rime 一步要 sudo）
ai/install.sh      # AI 层：首次建 Python 环境、下载模型（约 10 GB），之后不再联网
```

装好后按 `Ctrl+,` 或左 `Shift` 切到 Rime 即可。卸载：

```bash
./uninstall.sh            # 全部卸载，恢复安装前的输入法列表
ai/uninstall.sh           # 只卸 AI 层，Rime 恢复原样
ai/uninstall.sh --purge   # 同时删掉 Python 环境和模型
```

单独关掉某个功能：在 `ai/rime/aipinyin.yaml` 里把 `correction` / `generate` / `predict` 设成 `false`，再运行 `ai/install.sh`。临时关掉整个 AI 层：`systemctl --user stop aipinyin`。

## 隐私

- 模型、服务、日志都在本机；装好之后不联网。模型固定版本并校验 sha256。
- 只有当前用户能连服务（socket 权限 600）；决策日志在 `~/.local/state/aipinyin/`（目录 700），可用 `--no-log-text` 只记长度不记文字。
- 参考 AI 回复的联想默认关闭。开启后会读取 OpenCode 和 Orca 存在本机的会话记录：只读，回复内容不写进日志，也不联网。
- 用自己的文字训练默认关闭。开启后会在 `ai/state/personal/` 长期保存你打过的字和训练结果：仅本人可读，不进 Git，不联网；`ai/personal.sh disable --purge` 全部删除。
- 仓库里没有任何个人数据；评测用的打字历史只在作者本机。

## 已知问题

- 打长句时，第 2 位有时仍是一个没用的纠错候选（例如上图的“实验室家”）；按真实使用记录加了分数下限后，9 个字母以上的输入里已减少约三分之二。
- 短词后面有时会跟一两个凑数的 `〔AI〕` 候选。
- 联想弹出 0.3 秒后，按空格或 1–7 会选中联想词；这时要打空格或数字请先按 Esc（或设 `predict_space_selects: false` 让空格照常输入）。
- 需要 NVIDIA 显卡；CPU 上太慢。只支持全拼。

## 路线图

- [x] 结合上文重排、错字纠正、整句生成（逐键增量）、联想
- [x] 一键安装 / 精确卸载，所有功能都有端到端和线上 fcitx5 测试
- [ ] 修掉长句的无用纠错候选
- [ ] 用你自己的选择（本机决策日志）继续调参
- [ ] 更小、更快的模型；双拼

## 文档

- [ai/README.md](ai/README.md)：AI 层原理、评测、协议、日志、本地使用统计与候选实验
- [docs/rime-layer.md](docs/rime-layer.md)：Rime 层改了什么、怎么定制、选型依据
- [THIRD_PARTY.md](THIRD_PARTY.md)：第三方组件与许可证

## 致谢与许可证

建立在这些项目之上：[Rime / librime](https://github.com/rime/librime)、[librime-lua](https://github.com/hchunhui/librime-lua)、[雾凇拼音](https://github.com/iDvel/rime-ice)、[万象拼音语法模型](https://github.com/amzxyz/rime-wanxiang-data)、[fcitx5](https://github.com/fcitx/fcitx5)、[Qwen3](https://huggingface.co/Qwen/Qwen3-1.7B-Base)。

本仓库代码以 [MIT](LICENSE) 许可发布；安装时下载的雾凇拼音、语法模型、Qwen3 等保留各自的许可证，见 [THIRD_PARTY.md](THIRD_PARTY.md)。
