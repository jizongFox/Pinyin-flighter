# aipinyin：用本地语言模型结合上文重排 Rime 候选、纠正错字

建在 Rime 层（`../install.sh`）之上的可选层。打字时，Rime 照常给出候选，然后：

- **重排**：前 10 个候选里能拼出整段拼音的汉字候选，连同**你刚才上屏的文字**交给本机的小语言模型，按“接在上文后面哪个最通顺”重新排序。
- **纠错**：对输入做一处修改（漏、多、按错相邻键、颠倒一个字母）得到的、能切成标准音节的拼音，用 Rime 自己的翻译器查出首选，和原候选一起交给模型打分；把握大时放第 1 位，有可能时放第 2 位，后面标出纠正后的拼音，如 `最后〔zuihou〕`。

```
按键 → fcitx5 → fcitx5-rime → librime（雾凇拼音 + 万象语法模型）
                                  │ 过滤器链末尾、去重之前：lua_filter@*aipinyin
                                  ▼
                      rime/aipinyin.lua ── aipinyin_client.so（C，Unix socket，硬超时 80ms）
                          │ 纠错：生成变体 → Component.Translator 查首选（≤15 ms）
                          │  AIP3 \t 截止时间 \t 输入 \t 上文 \t {排名 \t 扣分 \t 纠正拼音 \t 候选} ...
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

## 错字纠正

**数据**（`eval/typo_dataset.py`）：同一份打字历史里，紧挨着的两次上屏文字不同、拼音只差 1–2 个字母的 665 对（前一次的拼音近似当时敲出的错键）。差 1 个字母的 312 对中：漏字母 96、按到不相邻的键 64、多字母 49、相邻键 36、前后鼻音 31、平翘舌 21、颠倒 14。另按此比例往普通样本里注入一处错误，得到 1431 条人造错字。

**先试了 Rime 现成的办法**（`eval/typo_eval.py`，开着 AI 层，报告集首选正确率）：

| 方案 | 真实错字（差 1 字母） | 人造错字 | 正确·难题 | 正确·普通 |
|---|---|---|---|---|
| 不纠错 | 1.3% | 12.6% | 59.0% | 92.6% |
| A：`translator/enable_correction` | 4.2% | 18.7% | 57.4% | 91.8% |
| B：雾凇注释掉的颠倒规则 | 1.3% | 4.7% | 59.0% | 92.6% |
| C：模糊音（-n/-ng、z/zh 等，双向） | 16.0% | 8.5% | 54.8% | 90.9% |

全局规则会让所有输入都变得更模糊，而正确输入的量是错字的约 140 倍，所以三者都**没有采用**；C 叠加下面的 D 也比单用 D 差（按频率加权的首选正确率 89.4% 对 91.1%）。

**本层的做法（D）**：只在模型结合上文认为“改过更合理”时才给出纠错。调参（`eval/tune_correction.py`）：以 0 扣分跑一遍，服务把每个原候选和纠错候选的模型分数记进日志，再离线扫描扣分，同时看错字救回多少、正确输入误纠多少（验证集与报告集合并逐条对比）。最终两档：

| 设置 | 含义 |
|---|---|
| `correction_penalty: 8` | 扣 8 分后仍排进前两位 → 显示在第 2 位 |
| `correction_first_margin: 4` | 扣 8+4=12 分后仍胜过所有原候选 → 显示在第 1 位 |

在 312 对真实错字 / 2000 条普通输入 / 376 条难题上（全部编号）：错字首选 +60、前两位 +162；普通输入首选 −2、前两位 −5；难题首选 0、前两位 −1。“前后鼻音/平翘舌少扣一半分”多救 18 对错字但多误纠 5 条正确输入，按频率是净亏，没有采用（`correction_penalty_fuzzy` 可自行设置）。只改一个字母，差 2 个字母的错字救不了。

端到端（真实 librime + Lua + 服务，报告集）：

| | 真实错字（差 1 字母）首选（前两位） | 人造错字 | 正确·难题 | 正确·普通 |
|---|---|---|---|---|
| 纯 Rime | 0.7%（2.1%） | 12.0%（16.2%） | 45.7% | 92.4% |
| **本层** | **22.8%（53.1%）** | **39.2%（65.9%）** | **59.0%** | **92.6%** |

每条输入最慢那一键（含纠错）：中位 19 ms、p95 26 ms、最大 40 ms。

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

安装时：编译 Lua 模块 → 写入并启动 `~/.config/systemd/user/aipinyin.service` → 把 `aipinyin.yaml`、`lua/aipinyin.lua`、`lua/aipinyin_client.so` **原子替换**进 Rime 目录（fcitx5 可能正映射着旧的 `.so`，原地覆盖会让它崩溃）→ 重启 fcitx5，由 fcitx5-rime 重新部署 → 等到部署结果比新配置新、且挂上了过滤器。
Rime 层的 `rime_ice.custom.yaml` 以 `__include: aipinyin:/patch?` 可选引用 `aipinyin.yaml`，文件不在就不起作用。

## 日志

用 [loguru](https://github.com/Delgan/loguru) 记录，两路：

- `journalctl --user -u aipinyin`：服务启动、模型加载/卸载、慢请求、每 50 次上屏的汇总；**不含文字**。
- `~/.local/state/aipinyin/decisions.jsonl`：每行一个 JSON，目录 700、文件 600，20 MB 轮转、保留 14 天、旧文件 gzip。后台线程写入，不拖慢回复。记录类型：
  - `decision`：输入、上文、候选（Rime 排名、扣分、纠正后的拼音、模型分数）、最终顺序、纠错候选领先多少分、是否改了首选、是否命中缓存、耗时、离截止时间还剩多少（为负说明客户端已放弃、用了 Rime 原顺序）。打字时每个按键一条。
  - `commit`：敲的键、上屏的字，以及它在最近一次决策里 AI 排第几、Rime 排第几、是不是纠错候选（由 Lua 在上屏时用一个只发不收、限时 20 ms 的消息告诉服务）。
  - `skipped`（过期 / 模型加载中）、`service`、`error`。

查看：

```bash
ai/.venv/bin/python ai/tools/show_log.py            # 最近 30 条 + 汇总
ai/.venv/bin/python ai/tools/show_log.py --summary-only --all   # 含已轮转的日志
```

汇总里最关键的一行：“AI 改了首选时，你上屏的是 AI 的首选还是 Rime 原来的首选”。

不想记录文字：在 `systemd/aipinyin.service.in` 的 `ExecStart` 末尾加 `--no-log-text` 后重新运行 `ai/install.sh`，日志里就只剩长度、排名和耗时。

可调参数在 `rime/aipinyin.yaml`（候选数、上文字数、超时、上文清空时间、纠错开关与两档扣分），服务参数见 `server/aipinyin_server.py --help`（模型、β、空闲释放时间）。改完重新运行 `ai/install.sh`。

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
| `eval/` | 测试集构建（`build_dataset.py`、`typo_dataset.py`）、离线评估（`rerank_eval.py`、`analyze.py`）、错字方案对比（`typo_eval.py`）与调参（`tune_correction.py`）、端到端评估（`e2e_eval.py`）、Rime 命令行驱动（`rime_topk.c`） |
| `tests/` | 服务测试、线上 fcitx5 测试、健康检查 |
| `data/`（权限 700，不入库） | 本机打字历史的导出与评估结果，由 `eval/build_dataset.py`、`eval/typo_dataset.py` 生成 |
| `legacy/` | 之前的原型与残留配置存档 |

## 测试

```bash
.venv/bin/python tests/test_server.py                     # 协议、截止时间、纠错扣分与领先分、日志、空闲释放（32 项）
eval/setup_rime.sh                                         # 准备干净的测试用 Rime 目录
.venv/bin/python eval/e2e_eval.py /run/user/$(id -u)/aipinyin.sock   # 真实 librime+Lua+服务，含错字集
/usr/bin/python3 tests/live_fcitx_test.py                  # 通过正在运行的 fcitx5，读屏幕候选框（6 个场景，含错字）
```

`live_fcitx_test.py` 会真的上屏“量化交易”“年轻人是国家的”“今天”，Rime 会记住它们的词频。`e2e_eval.py` 会把很多请求发给服务，建议对一个单独启动的测试服务运行（`server/aipinyin_server.py --socket … --log-dir …`），以免写进正式日志。
