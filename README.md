# terminal-coding-agent

一个跑在终端里的 Python coding agent：用自然语言描述问题，模型自己在本仓库里搜索、读文件、改代码、跑测试，直到验收通过。

项目不依赖任何 agent 框架，只用了 OpenAI 兼容 SDK 加标准库。核心讨论点不在"能不能调工具"，而在三个容易被忽略的地方：**工具边界**、**上下文预算**、**中断恢复**。

```
你 > 修复 geometry.py 的周长计算，保留函数接口
[1] Glob {"pattern":"**/*.py"}
  返回码 0
[1] ReadFile {"path":"geometry.py"}
  返回码 0
[1] run_tests {}
执行目录 /path/to/repo
完整命令 '/usr/bin/python3 -m unittest discover -v'
允许此次执行？[y/N] y
  返回码 1
[2] EditFile {"path":"geometry.py","old":"return w + h","new":"return 2 * (w + h)"}
  返回码 0
[2] run_tests {}
  返回码 0
```

## 特性

| 能力 | 实现要点 |
|---|---|
| 仓库内搜索与读写 | `Glob` / `Grep` / `ReadFile` / `WriteFile` / `EditFile`，只接受相对路径，拦截 `..` 越界、符号链接、点文件、密钥后缀 |
| 命令执行需确认 | `Bash` 与 `run_tests` 执行前打印目录和完整命令，等用户输入 `y`；拒绝后同批后续调用一并取消 |
| 验收闭环 | 改过文件后旧测试结果失效，必须重新通过 `run_tests` 才算完成；默认 unittest 模式还会检查"确实跑了至少一条用例" |
| 上下文预算 | 每轮按 token 估算裁剪请求，原文/节选/摘要分级取舍，历史原文始终留在本地会话里，可通过 `Recall` 按编号回查 |
| 增量压缩 | 预算触到阈值时由小模型写交接摘要，长会话分块提交，任一块失败则整体不推进边界 |
| 会话恢复 | 每完成一个工具调用就落盘快照，中断后能区分"结果未知"与"未执行"，不盲目重放 |
| 长期偏好 | `/memory set user\|project` 存到 SQLite，只拼进请求、不写进会话记录，避免污染 `Recall` 编号 |

## 快速开始

需要 Python 3.14+（`pyproject.toml` 的下限；代码用到的 `Path.full_match` 本身要求 3.13 以上）。

```bash
git clone https://github.com/Arczotis/terminal-coding-agent.git
cd terminal-coding-agent
uv sync                 # 或 pip install -e .
```

配置 API key（商汤，OpenAI 兼容接口）：

```bash
export SENSENOVA_API_KEY=sk-xxx
```

macOS 上也可以交给钥匙串，程序在环境变量缺失时会自动读取：

```bash
security add-generic-password -s handwrite-agent.sensenova \
  -a SENSENOVA_API_KEY -w 'sk-xxx'
```

启动：

```bash
uv run main.py --workspace /path/to/your/repo
```

## 用法

```
python main.py [--workspace DIR] [--test-command CMD] [--resume ID]
               [--context-budget N] [--trace-context] [--mcp-config FILE | --mcp-time]
```

| 参数 | 说明 |
|---|---|
| `--workspace` | 目标仓库，默认当前目录。所有文件工具的根，`Bash` 的工作目录 |
| `--test-command` | 验收命令。不传则用 `python -m unittest discover -v` |
| `--resume ID` | 继续指定会话（启动时会打印 32 位 ID） |
| `--context-budget` | 单次请求的输入 token 预算，默认 16000，下限 2000 |
| `--mcp-config FILE` | 加载指定文件的所有 stdio MCP 服务 |
| `--mcp-time` | 启动时间 MCP 服务，自动发现查时钟和换算时区两个工具 |
| `--trace-context` | 每轮打印上下文取舍表：每条消息是"原文/首尾节选/摘要/仅存本地" |

会话内命令：

| 命令 | 作用 |
|---|---|
| `/skills` | 列出本次启动时发现的工作区技能和用途 |
| `/help` | 显示命令与能力说明 |
| `/context` | 查看历史条数、完整估算、本轮发送估算与预算 |
| `/compact [保留重点]` | 手动让模型整理交接摘要，可指定关注点 |
| `/memory` | 查看 `user` 与 `project` 两组偏好 |
| `/memory set user\|project 名称 内容` | 写入偏好（单组上限 900 字节） |
| `/memory forget user\|project 名称` | 删除单条偏好 |
| `/exit` | 结束会话 |

## 模块结构

```
main.py             对话主循环：流式接收、批执行、验收状态机
mcp_tools.py        读取配置，发现各服务的工具，按名称把请求发回对应服务
agent_tools.py      工具定义（SPECS）与工作区边界、Bash 执行、测试验收
context_window.py   请求裁剪：预算估算、分级取舍、Recall 原文回查
compaction.py       模型写的增量交接摘要
sessions.py         会话快照、文件锁、中断标注与恢复
memory.py           跨会话偏好（SQLite），只注入请求不落会话
model_config.py     API key 解析：环境变量 → macOS 钥匙串
demo_context.py     真实模型跑一遍上下文裁剪的演示脚本
```

请求链路很短：`main.run_turn` → `build_window` → 模型 → `execute_batch` → `Workspace.dispatch` → `SPECS` 里对应的方法。

## 三个设计取舍

### 1. 工具边界：Bash 与 run_tests 分开

模型很喜欢写 `cd /tmp && python -m unittest discover || true` —— 换了目录、可能一条用例都没跑到，`|| true` 还把失败吞掉。所以验收单独做成工具：固定在仓库根目录、跑项目配置的命令、默认模式还检查输出里的 `Ran N tests`。改完文件后 `Verification.needs_test` 置位，模型不重测就结束不了这一轮，`run_turn` 会塞一条提醒继续。

应用层只做"能访问什么"的约束（相对路径、符号链接、密钥后缀、1 MB 上限、`EditFile` 要求旧文本唯一匹配）。真正的隔离要靠独立执行环境，这一点 README 不装作已经解决。

### 2. 上下文：完整记录留在本地，发给模型的是裁剪结果

`build_window` 的取舍顺序是固定的：

1. system 与**最新的真实用户指令**必须原文保留（`TEST_REMINDER` 这种循环内部消息不算）；
2. 助手的一次工具调用和它后面所有工具结果视为不可分割的一组，按时间倒序填，最多占可用空间的 3/4；
3. 单条工具结果过长时，改成保留首尾的节选并附带 `recall_message` 编号；
4. 剩下的空间优先塞最近的被省略消息，每条压成一行摘要；
5. 还放不下就交给 `summary.compact()` 写交接摘要，摘要里保留 `#N` 编号供 `Recall` 回查。

`Recall` 是这条链路的兜底：模型看到一行摘要、想知道原始输出，就按编号取原文，一次 3000 字符，返回 `next_offset` 支持翻页。会话快照永远存完整记录，所以"模型上下文变小了"不等于"信息丢了"。

估算函数 `estimate` 是按 UTF-8 字节数除以 3 的本地启发式，只用来裁剪请求形状，不是厂商的 tokenizer —— 真值会因模型而异，预算留了余量。

### 3. 恢复：一次编辑生效了，程序却不知道

中断点最刁钻的位置是：文件已经改在新公式上，会话里却只有编辑请求、没有结果。

处理方式是**整批请求先落盘，然后串行执行，每完成一项就存一次结果**。恢复时：

| 会话里的状态 | 盘上能看见什么 | 恢复后的判断 |
|---|---|---|
| 有请求、无结果 | 文件是旧公式 | 该调用结果未知，先核对再决定 |
| 有请求、无结果 | 文件已是新公式 | 编辑可能已生效，禁止重放，提示用户核查 |
| 有结果、下一项无结果 | 编辑已完成 | 后续调用一定没执行（只有前一项结果存盘才会进入下一项） |

`restore` 会给缺失结果的调用补一条 `returncode=1` 的工具消息（"结果未保存，请先检查工作区"），同一批后续调用标为"未执行"，并把 `needs_test` 置位，避免改过的代码被当成已验证。

快照本身是原子写：临时文件 + `fsync` + `os.replace`。但这只能保证读的人拿到完整的一版；源码和快照是两份文件，一次替换无法把两边一起提交 —— 所以实现的目标是"避免盲目重放"，没有承诺任意 shell 命令只生效一次。

## 项目技能

把技能放到目标工作区的 `skills/<名称>/SKILL.md`。文件顶部用两行 `---` 围住 YAML，填写与目录同名的 `name` 和说明适用任务的 `description`，正文写具体做法。启动时扫描目录，每轮模型能看到简介，命中后通过已有的 ReadFile 取正文。新增技能后重启 Agent。

在本项目运行 `uv run --locked main.py --mcp-config mcp.json`，输入 `/skills` 查看目录，然后问“明天上海虹桥到杭州东，上午九点以后最早有二等座的高铁是哪一趟？”观察终端的 ReadFile 和后续查票调用。

## 接入 MCP 服务

在项目目录运行 `uv run --locked main.py --mcp-config mcp.json`。随附的配置同时启动时间和 12306 服务。查票示例使用 Node.js 的 `npx`，首次启动会下载指定版本的 npm 包。可以输入“用 12306 查明天上海虹桥到杭州东的一趟高铁，告诉我出发时间和二等座余票”。

新增本地标准输入输出（stdio）服务时，在 `mcp.json` 的 `mcpServers` 中增加一项，填写服务名、`command` 和 `args`，重新启动 Agent 即可。可选的 `env` 指定该进程的环境变量。`cwd` 相对于配置文件目录，默认就是该目录。命令写成 `${PYTHON}` 时使用 Agent 当前的 Python 解释器。

启动时 Agent 逐个获取服务的工具清单。比如模型选择 `mcp_rail_get-tickets`，Agent 就找到 rail 的连接，向它发送原名 `get-tickets` 和模型生成的参数。用户在终端能看到这次调用，会话记录里保留工具返回的原文。

### MCP 工具说明按需加载

使用 `--mcp-tools auto|search|full` 选择加载方式。默认 auto 在 MCP 工具定义合计超过本地估算 600 tokens 时启用搜索。运行 `uv run --locked main.py --mcp-config mcp.json --trace-context` 查看每轮公开的工具及工具说明大小。加 `--mcp-tools full` 可用同一道题对照原来的全量模式。

Agent 连接时仍在本地保存所有定义。搜索模式在模型的工具清单中加入 SearchMCP。名称目录较短时直接附在搜索说明里，超过 600 个字符时可以空查询分页浏览。模型可以指定完整名称，也可以按名称和用途里的关键词搜索。匹配结果最多三个，从下一次请求开始提供原始参数定义。再次命中会替换上次选择，每条新的用户任务从空选择开始。搜索本身只在本地执行。

一次真实的查票对照中，全量模式发了 3 次请求，按需模式发了 5 次。累加各轮输入的本地估算，分别为 13,810 和 11,739 tokens。这个数字包括对话历史和工具说明，额外搜索轮次会影响收益；它是单次实验记录。

## 演示与测试

运行 `uv run --locked main.py --mcp-time`，看到工具名称后输入“请用时间 MCP 换算今天上海 23:30 对应的东京日期和时间”。终端会打印模型选择的工具和参数。Agent 启动独立的时间服务，通过标准输入输出获取工具清单（`tools/list`），再把模型选中的调用发给服务（`tools/call`）。东京时间应为次日 00:30。

```bash
# 真实模型 + 临时工作区，跑一遍上下文裁剪（会打印取舍表和真实文件对比）
uv run demo_context.py --budget 4500
uv run demo_context.py --step          # 每轮按回车

# 单测
uv run python -m unittest discover -v
```

测试集中在边界条件上，不是覆盖率摆设：

- `test_sessions.py` — 在"保存编辑结果"处打断，构造真实的中断现场，验证三类标注与幂等恢复；
- `test_context_window.py` — 断言发出请求严格小于预算、工具调用与结果不拆散、`Recall` 翻页能拼回原文；
- `test_compaction.py` — 分块失败时不推进边界、保留旧摘要、手动侧重可重写历史；
- `test_workspace.py` — 越界路径、点文件、符号链接、重复创建、拒绝后整批取消、零用例不算验收；
- `test_mcp_tools.py` — 启动真实服务，验证工具发现、跨日换算和错误回传。
- `test_memory.py` — 作用域隔离与"记忆不进会话记录"。

## 已知限制

- 只在 macOS / Linux 验证（`fcntl` 文件锁），Windows 需换锁实现。
- 依赖商汤 `sensenova-6.8-flash-lite`，换模型要改 `compaction.MODEL` 与 `main.py` 里的 base URL。
- 工具执行是串行的；改成并行后，"后续调用一定没执行"这个推断会失效，需要按调用粒度记录状态。
- `estimate` 是启发式估算，预算接近上限时仍可能被厂商判定超长。
- 不做强沙箱：`Bash` 以当前用户权限运行，隔离需要容器或独立执行环境。

## 备注

仓库里的 `Coding Agent 面试复习笔记.md` 是这个项目的设计复盘，按"面试被追问"的顺序整理了上述取舍和对应测试位置，可与代码对照阅读。
