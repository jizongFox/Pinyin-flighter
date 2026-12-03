# 第三方组件

本仓库自己的代码以 MIT 许可发布（见 [LICENSE](LICENSE)）。下面这些不是本仓库写的，保留各自的许可证。

## 随仓库附带

| 文件 | 来源 | 许可证 |
|---|---|---|
| `ai/rime/third_party/lua5.4/{lua,luaconf,lauxlib,lualib}.h` | Lua 5.4.8（https://www.lua.org/ftp/lua-5.4.8.tar.gz，sha256 `4f18ddae…29ae`），未修改 | MIT，见 `lua.h` 末尾 |
| `ai/eval/rime_api.h` | librime 1.16.1（https://github.com/rime/librime，tag `1.16.1`），未修改 | BSD-3-Clause，见文件头 |

## 由脚本下载（不在仓库中，均校验 sha256 或固定版本）

| 内容 | 来源 | 许可证 |
|---|---|---|
| 雾凇拼音 2026.06.30 | https://github.com/iDvel/rime-ice | GPL-3.0 |
| 万象语法模型 `wanxiang-lts-zh-hans.gram` | https://github.com/amzxyz/rime-wanxiang-data | 见其仓库 |
| Qwen3-1.7B-Base（提交 `ea980cb`） | https://huggingface.co/Qwen/Qwen3-1.7B-Base | Apache-2.0 |
| Python 依赖 | `ai/requirements.lock.txt` | 各自的许可证 |
