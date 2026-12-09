# terminal-coding-agent

一个跑在终端里的 Python coding agent：用自然语言描述问题，模型自己在本仓库里搜索、读文件、改代码、跑测试，直到验收通过。

交互界面用 Rich 显示工具进度、执行确认和模型回复。在普通终端中，回复会逐步出现，完成后显示排版好的正文和代码。重定向输出时会保留纯文本流。

一次审查的工具记录示例：

```text
你 ❯ /review agent_tools.py
  01  Glob  **/agent_tools.py
      ✓ 完成
  02  ReadFile  agent_tools.py
      ✓ 已读取 198 行
```

输入 `/help` 查看内置命令和项目命令，输入 `/context` 查看当前上下文占用。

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
               [--max-rounds N] [--command-timeout 秒]
               [--context-budget N] [--trace-context] [--mcp-config FILE | --mcp-time]
```

| 参数 | 说明 |
|---|---|
| `--workspace` | 目标仓库，默认当前目录。所有文件工具的根，`Bash` 的工作目录 |
| `--test-command` | 验收命令。不传则用 `python -m unittest discover -v` |
| `--max-rounds` | 主助手每次最多运行几轮，默认 24。达到上限显示进度和测试状态，输入“继续”接着做 |
| `--command-timeout` | Bash 和测试的时限，默认 600 秒。运行中显示最新输出，Ctrl+C 可取消 |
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
| `/diff` | 查看最近一次任务通过 EditFile 和 WriteFile 产生的差异 |
| `/undo` | 撤回这些编辑，保留编辑前的本地内容和 Git 暂存区。先检查全部文件，有冲突就列出路径 |
| `/exit` | 结束会话 |

“继续”沿用未完成任务的编辑记录。发送新任务后，记录切换到新任务。用 `--resume` 恢复会话后也能查看或撤回最近一次任务的编辑。撤回后需要重新验收。Bash、测试、外部工具和独立草稿中的改动需要分别核对。

## 模块结构

```
main.py             对话主循环：流式接收、批执行、验收状态机
execution.py        批执行与验收状态：同批拒绝即取消、改文件后置位 needs_test
agent_tools.py      工具定义（SPECS）与工作区边界、Bash 执行、测试验收
context_window.py   请求裁剪：预算估算、分级取舍、Recall 原文回查
compaction.py       模型写的增量交接摘要
sessions.py         会话快照、文件锁、中断标注与恢复
task_changes.py     单次任务的编辑记录，支撑 /diff 与 /undo
memory.py           跨会话偏好（SQLite），只注入请求不落会话
model_config.py     API key 解析：环境变量 → macOS 钥匙串
model_wait.py       等待模型时的进度提示
terminal_ui.py      Rich 界面：工具进度、确认卡片、上下文取舍表
log_view.py         折叠测试日志里的成功项，原文留在本地
tool_search.py      MCP 工具说明按需加载
mcp_tools.py        读取配置，发现各服务的工具，按名称把请求发回对应服务
agent_hooks.py      PreToolUse / PostToolUse 回调、只读模式、事件记录
write_policy.py     按路径 glob 控制写入：deny > ask > allow
explorer.py         只读探查助手：单项调查、并行调查、仓库导览
draft_worktree.py   在独立 Git 工作树里试做修改
project_skills.py   发现 skills/<名称>/SKILL.md 并生成简介
slash_commands.py   内置命令与 commands/ 下的项目命令
demo_context.py     真实模型跑一遍上下文裁剪的演示脚本
bench_efficiency.py 真实模型跑四组输入量对照实验
evals/              评测：bugfix 端到端修复、issue_triage 分级
```

一次请求的完整链路：

```text
用户输入
   │
   ▼
main.chat ──► slash_commands 解析 /命令 与 commands/*.md 项目命令
   │
   ▼
run_turn ──► context_window.build_window   按预算裁剪历史（原文 / 节选 / 摘要 + Recall 编号）
   │        └► compaction.Summary          超阈值时由小模型写交接摘要
   ▼
模型（流式）──► stream_reply                拼装同一条回复里的多个 tool_calls
   │
   ▼
execution.execute_batch ──► agent_hooks.PreToolUse（只读模式 / 写入规则 / 评测保护）
   │
   ├─► agent_tools.Workspace        Glob / Grep / ReadFile / WriteFile / EditFile / Bash / run_tests
   ├─► tool_search + mcp_tools      SearchMCP 与外部 MCP 服务
   ├─► explorer.Explore             只读子助手，单项或并行，各自独立对话
   └─► draft_worktree.DraftChange   在独立 Git 工作树里试做修改
   │
   ▼
Verification.record ──► 改过文件就置位 needs_test，不重跑 run_tests 结束不了这一轮
   │
   ▼
sessions.Session.save              每个工具结果落盘一次，中断后据此恢复
```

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

## Hook 与只读审查

运行 `uv run --locked main.py --read-only --trace-hooks`，可以先输入 `/review main.py` 查看工具事件。再要求 Agent 用 EditFile 修改某个文件，可以看到执行前的拦截。两个参数独立，单用 `--trace-hooks` 也能观察普通会话。

`PreToolUse` 在分派前触发，只读回调允许 Glob、Grep、ReadFile、Recall、SearchMCP 和 Explore。拒绝后会话记录保存拒绝原因，同批后续调用标记为取消。每条工具结果保存之后触发 `PostToolUse`。开启追踪时，SessionStart、SessionEnd 和工具事件会追加到启动时显示的 JSONL 文件。只读设置作用于本次启动的模型工具，恢复会话时按需再次传入。要增加规则，在 `Hooks.before_tool` 注册接收调用并返回拒绝原因的 Python 函数；记录事件用 `observers`。

## 按路径控制写入权限

在项目目录运行 `uv run --locked main.py --write-rules write-rules.json --trace-hooks`。示例配置允许直接写入 `src/**`，写 `tests/**` 或任意 `test_*.py` 前显示完整操作并询问，拒绝写入 `release/**`。每次确认只对应一次调用。

规则路径相对于 `--workspace`，按大小写不敏感的 glob 匹配。优先级为 `deny > ask > allow`，未命中时使用 `default`（缺省为 `ask`）。例如 `src/test_math.py` 同时符合允许和询问规则，实际会询问。`--read-only` 在这些规则之前生效。路径策略作用于 EditFile 和 WriteFile；通过 Bash、测试进程或 MCP 服务发生的写入由各自的执行环境控制。

## 新会话的仓库导览

运行 CLI 后先等待输入。收到会话的第一条有效任务时，`--sub-model` 指定的子助手会先查看目录，按需读 README、配置、源码入口或测试，并写一份带文件路径的简短导览。主模型从导览开始工作。问到某行原文或当前值时，它再直接读对应文件核实。空行、`/help` 和 `/exit` 不触发导览。导览期间可按 Ctrl+C 跳过；已有导览的会话恢复时直接复用，尚未接收任务的空会话仍会在首条任务时触发。

## 让子 Agent 查代码

直接描述目标，例如“帮我追一下从输入一条指令到调用模型的完整路径”。主模型会选择直接查文件，或将多步调查交给 Explore。助手在独立对话里搜索源码，只把简短报告交回主会话。Explore 随 CLI 提供，在没有 `commands/` 的工作区也能使用。

主模型默认使用 `sensenova-6.8-flash`，助手默认使用 `sensenova-6.8-flash-lite`。通过 `--model 名称 --sub-model 名称` 可分别指定。助手可搜索、读取文件及回查自己的工具结果，每次委派最多请求模型 5 轮，最后一轮整理已取得的证据和未核实的部分。调查失败会把原因交回主模型。适合需要翻多个文件才能回答的独立问题；已知文件和行号时主模型直接读更省一次交接。

### 同时查两个独立问题

例如“长期偏好怎样进入下一次模型请求？会话中断后怎样恢复工具结果？分别指出入口和测试。”这两个问题可各自沿源码取证，主模型会根据现有证据决定分工。并行时，终端会标出每一路正在用的工具、单路耗时和整批耗时。项目模板 `/explore` 和 `/parallel` 可用于显式指定分工、对比运行过程。

主 Agent 用一次 Explore 传入 `{"tasks":["追踪长期偏好的读写及测试","追踪会话恢复及测试"]}`。每路都有自己的对话记录；等待一路模型回复时，其他路可以继续请求模型。只读工具和 Hook 仍在 CLI 主线程执行。最多同时调查三个问题，结果按派发顺序交回。如果一路模型请求失败，报告会同时列出失败原因和其他路已经查到的证据。有前后依赖的步骤仍然依次执行，例如先定位失败用例，再根据失败原因调查实现。

## 让助手在 Git 工作树里试做修改

用普通模式打开一个已有提交的 Git 仓库，直接说“在独立目录里试做这个修复，跑已有测试，把差异给我”。主 Agent 可以调用 `DraftChange`。每次调用从当时的 `HEAD` 创建一棵独立工作树，由 `--sub-model` 指定的助手编辑。未提交的本地修改留在原目录。

助手使用已有的文件工具，写入规则和测试确认作用于草稿目录。最后一次编辑之后测试通过，程序即交回工作树路径、基准提交和差异预览。退出、测试失败或拒绝执行后，已经创建的工作树也会保留。用 `git worktree list` 找到目录，用 `git -C <目录> diff HEAD` 查看完整改动。此步骤交付的是未提交的草稿，合并由用户另行决定。当前每次委派处理一项修改，并行调查仍走 Explore。

## 工具返回后等待模型

工具返回码为 0 表示本次工具调用成功。终端接下来显示 `[模型] 正在请求回复…`，长时间无可见输出时每 15 秒显示已等待时间。主程序设置 60 秒网络读写超时，单次流式请求最多等待 180 秒。中断前已写入会话的工具结果可继续使用。在当前提示符输入“继续审查”；如已退出，用启动时打印的 `--resume ID` 恢复，再输入“继续审查”。

## 项目命令

在目标工作区的 `commands/` 下创建 Markdown 文件，文件名就是命令名。例如 `commands/review.md` 对应 `/review main.py`。启动时收集名称，可以用 `/help` 查看。调用时读取正文，把 `$ARGUMENTS` 换成命令名后面的整段文字，再按普通用户任务发送并保存到会话。带占位符的命令需要参数；没有占位符时，附加参数会放在正文末尾。

编辑已有模板会在下次调用时生效，新增文件后重启。内置命令优先。项目命令沿用普通对话的工具权限。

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

## 评测

两套评测，回答两个不同的问题。判定都独立于模型的自述。

| 评测 | 回答什么 | 判定方式 |
|---|---|---|
| [evals/bugfix](evals/bugfix/README.md) | 给一段有 bug 的代码，一次修对的概率是多少 | 评测脚本自己重跑仓库自带的测试，并核对测试文件没被改动 |
| [evals/issue_triage](evals/issue_triage/README.md) | 把 issue 判成缺陷还是功能请求、定几级，准不准 | 与维护者打的标签逐题对照 |

修 bug 评测用的是真实主循环：30 个冻结夹具（easy 10 / medium 8 / hard 12），每个是一段小仓库、一份只描述现象的缺陷报告和一份参考修复。三组对照——完整 Agent、关掉验收闸门、连测试文件都不给模型看——用来分别量出产品表现、闸门的贡献，以及"照着测试改"这条捷径占多少便宜。

| 方案 | pass@1 | 说明 |
|---|---:|---|
| gate | 30/30 | 完整 Agent，测试可见 |
| nogate | 30/30 | 关掉验收闸门；模型 30 次里有 29 次自己就跑了测试 |
| hidden | 28/30 | 工作区里只有源码；12 条自己补了测试 |

结论有两点：验收闸门在这批夹具上没有额外贡献，它的价值是兜底；测试可见时模型有一部分是照着测试修的，所以前两组的 100% 不等于修 bug 能力 100%。hidden 组失败的两条分别是漏掉边界输入、改了返回类型而没看调用方。

```bash
.venv/bin/python evals/bugfix/run.py --check       # 只核对夹具，不需要密钥
.venv/bin/python evals/bugfix/run.py --modes gate nogate
.venv/bin/python evals/bugfix/score.py --errors     # 从已存结果复算，不需要密钥
```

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
- CLI 使用商汤兼容接口。主模型和探查助手可在启动时分别指定，上下文摘要仍使用原先的轻量模型。
- 工具执行是串行的；改成并行后，"后续调用一定没执行"这个推断会失效，需要按调用粒度记录状态。
- `estimate` 是启发式估算，预算接近上限时仍可能被厂商判定超长。
- 不做强沙箱：`Bash` 以当前用户权限运行，隔离需要容器或独立执行环境。

## 备注

仓库里的 `Coding Agent 面试复习笔记.md` 是这个项目的设计复盘，按"面试被追问"的顺序整理了上述取舍和对应测试位置，可与代码对照阅读。
