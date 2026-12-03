# aipinyin：用本地语言模型结合上文重排 Rime 候选

建在 Rime 层（`../install.sh`）之上的可选层。打字时，Rime 照常给出候选；如果前 10 个候选里有两个以上能拼出整段拼音的汉字候选，就把**你刚才上屏的文字**和这些候选交给本机的小语言模型，按“接在上文后面哪个最通顺”重新排序。

```
按键 → fcitx5 → fcitx5-rime → librime（雾凇拼音 + 万象语法模型）
                                  │ 过滤器链末尾、去重之前：lua_filter@*aipinyin
                                  ▼
                      rime/aipinyin.lua ── aipinyin_client.so（C，Unix socket，硬超时 80ms）
                                  │  AIP2 \t 截止时间 \t 上文 \t 排名 \t 候选 ...
                                  ▼
          aipinyin.service（systemd 用户服务）→ server/aipinyin_server.py → Qwen3-1.7B-Base（GPU）
```

- 上文：每个 Rime 会话（即每个窗口）自己记录最近上屏的 32 个字，5 分钟不打字就清空。
- 排序：`模型 log P(候选 | 上文) − β·log(1 + Rime 排名)`，β=3，在测试集上调出。
- 任何问题（服务没启动、超时、模型在加载、出错）都保持 Rime 原顺序，不会卡住打字。
- 只处理普通拼音段，拆字反查、符号、数字等不动。
- 全部在本机，不联网；socket 权限 600；决策日志只在本机（见下）。
- 显存约 3.6 GB；空闲 30 分钟自动释放（剩约 280 MB），下次打字时后台重新加载（约 12 秒，期间按 Rime 原顺序）。

## 评估结果

测试集取自一位用户旧输入法（fcitx5 拼音）的真实打字历史（不在仓库中）：376 处“同一拼音紧接着上屏两种写法”（选错同音词后删掉重打）作为难题集，另随机 2000 条作普通集，每条带上文；一半调参，一半报告。指标是首选正确率。

| 方案 | 难题 | 普通 |
|---|---|---|
| Rime（雾凇 + 万象语法模型） | 45.7% | 92.4% |
| 上限：正确答案在前 10 个候选里 | 93.6% | 97.1% |
| Qwen3-1.7B，不给上文 | 46.3% | 92.6% |
| **Qwen3-1.7B，给上文（离线）** | **58.5%** | **92.7%** |
| **本层端到端（真实 librime + Lua + 服务）** | **59.0%** | **92.6%** |

不给上文时模型帮不上忙，提升来自上文。端到端时，每条输入里最慢那一键：中位 27 ms、p95 45 ms、最大 70 ms；服务未启动或不回应时，候选与纯 Rime 逐项相同。

## 安装 / 卸载 / 开关

```bash
ai/install.sh              # 需要先装好 Rime 层；首次会准备 Python 环境和模型（约 6 GB 下载）
ai/uninstall.sh            # 停服务、删过滤器，Rime 恢复原顺序；保留 .venv 和模型
ai/uninstall.sh --purge    # 同时删除 .venv 和 models（约 10 GB）
systemctl --user stop aipinyin     # 临时关闭（立刻回到 Rime 原顺序）
systemctl --user start aipinyin    # 再打开
journalctl --user -u aipinyin      # 服务日志
```

根目录的 `../uninstall.sh` 会先自动调用 `ai/uninstall.sh`。

安装时：编译 Lua 模块 → 写入并启动 `~/.config/systemd/user/aipinyin.service` → 把 `aipinyin.yaml`、`lua/aipinyin.lua`、`lua/aipinyin_client.so` **原子替换**进 Rime 目录（fcitx5 可能正映射着旧的 `.so`，原地覆盖会让它崩溃）→ 重启 fcitx5，由 fcitx5-rime 重新部署 → 检查部署结果里挂上了过滤器。
Rime 层的 `rime_ice.custom.yaml` 以 `__include: aipinyin:/patch?` 可选引用 `aipinyin.yaml`，文件不在就不起作用。

## 日志

用 [loguru](https://github.com/Delgan/loguru) 记录，两路：

- `journalctl --user -u aipinyin`：服务启动、模型加载/卸载、慢请求、每 50 次上屏的汇总；**不含文字**。
- `~/.local/state/aipinyin/decisions.jsonl`：每行一个 JSON，目录 700、文件 600，20 MB 轮转、保留 14 天、旧文件 gzip。后台线程写入，不拖慢回复。记录类型：
  - `decision`：上文、候选（Rime 排名、模型分数）、最终顺序、是否改了首选、是否命中缓存、耗时、离截止时间还剩多少（为负说明客户端已放弃、用了 Rime 原顺序）。打字时每个按键一条。
  - `commit`：敲的键、上屏的字，以及它在最近一次决策里 AI 排第几、Rime 排第几（由 Lua 在上屏时用一个只发不收、限时 20 ms 的消息告诉服务）。
  - `skipped`（过期 / 模型加载中）、`service`、`error`。

查看：

```bash
ai/.venv/bin/python ai/tools/show_log.py            # 最近 30 条 + 汇总
ai/.venv/bin/python ai/tools/show_log.py --summary-only --all   # 含已轮转的日志
```

汇总里最关键的一行：“AI 改了首选时，你上屏的是 AI 的首选还是 Rime 原来的首选”。

不想记录文字：在 `systemd/aipinyin.service.in` 的 `ExecStart` 末尾加 `--no-log-text` 后重新运行 `ai/install.sh`，日志里就只剩长度、排名和耗时。

可调参数在 `rime/aipinyin.yaml`（候选数、上文字数、超时、上文清空时间），服务参数见 `server/aipinyin_server.py --help`（模型、β、空闲释放时间）。

## 目录

| 路径 | 内容 |
|---|---|
| `server/scorer.py` | 打分：上文 KV 缓存，每个请求最多一次前向，单 token 候选直接查表 |
| `server/aipinyin_server.py` | 服务：协议、缓存、截止时间、空闲释放、预热、日志 |
| `tools/show_log.py` | 查看决策日志和汇总 |
| `rime/aipinyin.lua`、`rime/aipinyin_client.c`、`rime/aipinyin.yaml` | Rime 一侧 |
| `rime/third_party/lua5.4/` | Lua 5.4.8 头文件（lua.org，sha256 已校验，MIT） |
| `systemd/aipinyin.service.in` | 服务模板 |
| `setup_env.sh`、`requirements.lock.txt` | 固定版本的环境；模型固定到提交 `ea980cb`，权重 sha256 校验 |
| `eval/` | 测试集构建、离线评估、端到端评估、Rime 命令行驱动 |
| `tests/` | 服务测试、线上 fcitx5 测试、健康检查 |
| `data/`（权限 700，不入库） | 本机打字历史的导出与评估结果，由 `eval/build_dataset.py` 生成 |
| `legacy/` | 之前的原型与残留配置存档 |

## 测试

```bash
.venv/bin/python tests/test_server.py                     # 协议、截止时间、日志、空闲释放（27 项）
eval/setup_rime.sh                                         # 准备干净的测试用 Rime 目录
.venv/bin/python eval/e2e_eval.py /run/user/$(id -u)/aipinyin.sock   # 真实 librime+Lua+服务
/usr/bin/python3 tests/live_fcitx_test.py                  # 通过正在运行的 fcitx5，读屏幕候选框
```

`live_fcitx_test.py` 会真的上屏“量化交易”“年轻人是国家的”，Rime 会记住它们的词频。
