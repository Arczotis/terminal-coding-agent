"""发现配置里的 stdio MCP 服务，并把模型的调用路由回它所属的连接。

线程模型：主线程从头到尾是同步的，MCP 客户端是 asyncio 的。start_blocking_portal 把
事件循环放到后台线程，主线程用 portal.call 阻塞等结果，所以不存在并发，一次只跑一个
工具调用；某个服务卡住时，60 秒读超时是唯一的兜底。
"""
import hashlib
import json
import re
import sys
from contextlib import ExitStack, asynccontextmanager, closing, contextmanager
from datetime import timedelta
from pathlib import Path

# 三种断流异常：服务进程退出、连接被主动关闭、流读到 EOF。
from anyio import BrokenResourceError, ClosedResourceError, EndOfStream
# 后台线程里跑事件循环，主线程留一个同步入口。
from anyio.from_thread import start_blocking_portal
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
# 服务端返回的协议级错误，转成工具结果而不是抛栈。
from mcp.shared.exceptions import McpError

# 随项目附带的示例配置，--mcp-time 和不带配置时的兜底都指向它。
EXAMPLE_CONFIG = Path(__file__).with_name("mcp.json")


def load_servers(path, *, only=None):
    """读取配置，返回可直接启动的 {服务名: StdioServerParameters}。

    only 指定单个服务，用于 --mcp-time 这类只关心一个服务的场景。
    """
    path = Path(path).expanduser().resolve()  # 先绝对化：下面要拿 parent 当 cwd 基准
    config = json.loads(path.read_text(encoding="utf-8"))
    servers = config.get("mcpServers") if isinstance(config, dict) else None
    # 顶层不是对象、缺键、空对象走同一句报错，不去猜用户想写什么。
    if not isinstance(servers, dict) or not servers:
        raise ValueError("MCP 配置需要包含非空的 mcpServers 对象")
    if only is not None:
        if only not in servers:
            raise ValueError(f"配置中缺少 MCP 服务 {only}")
        servers = {only: servers[only]}
    result = {}
    for name, settings in servers.items():
        # 字段白名单：写错成 arg / environment 时立刻拒绝，否则会被静默忽略，
        # 表现出来只是"服务起不来"或"环境变量没生效"。空名字也拒绝，它会让别名变成 mcp__tool。
        if not name or not isinstance(settings, dict) or set(settings) - {"command", "args", "env", "cwd"}:
            raise ValueError(f"MCP 服务 {name!r} 支持 command、args、env、cwd")
        options = settings.copy()
        # 不把 venv 路径写死进配置，跟着运行 main.py 的解释器走。
        if options.get("command") == "${PYTHON}":
            options["command"] = sys.executable
        try:
            params = StdioServerParameters(**options)
        except ValueError as exc:
            # pydantic 的原始报错（args 不是 list[str]、env 不是 dict[str,str]）对用户没用。
            raise ValueError(f"MCP 服务 {name} 的命令、参数或环境变量格式错误") from exc
        # 挡住 "command": " " 这种拼写事故，否则会变成 create_subprocess 的诡异 OSError。
        if not params.command.strip():
            raise ValueError(f"MCP 服务 {name} 缺少启动命令")
        # cwd 相对配置文件解释，默认就是配置文件所在目录——npx 因此跑在项目根，
        # 而不是用户 shell 的当前目录。注意这是直接改模型属性，依赖 SDK 当前未加 frozen。
        params.cwd = (path.parent / (params.cwd or ".")).resolve()
        result[name] = params
    return result


@asynccontextmanager
async def server_session(params):
    """一个服务 = 一对 stdio 流 + 一个已握手的 ClientSession。"""
    async with stdio_client(params) as (reader, writer):
        # 读超时是唯一的挂死保护；超时抛 TimeoutError，它是 OSError 子类，
        # 正好被 dispatch 的异常列表接住。
        async with ClientSession(reader, writer, read_timeout_seconds=timedelta(seconds=60)) as session:
            # 不能省：跳过握手直接 list_tools，服务端会以未初始化拒绝。
            await session.initialize()
            yield session


def tool_alias(server, name):
    """拼一个符合 OpenAI 函数名规范（^[A-Za-z0-9_-]{1,64}$）的别名。"""
    raw = f"mcp_{server}_{name}"
    if len(raw) <= 64 and re.fullmatch(r"[A-Za-z0-9_-]+", raw):
        return raw
    # 53 = 64 - 1(下划线) - 10(摘要)。截断必然引入撞名风险，尾部摘要就是为此：
    # 同前缀的两个工具不会互相覆盖。截断后剩下的非法字符一并换成下划线。
    digest = hashlib.sha256(raw.encode()).hexdigest()[:10]
    return re.sub(r"[^A-Za-z0-9_-]", "_", raw[:53]) + "_" + digest


class MCPTools:
    """已连接的服务集合。names 是回程路由表，schemas 是去程广告，两者必须同步维护。"""

    def __init__(self, portal):
        self.portal = portal
        self.names = {}  # 别名 -> (连接, 服务端的原名)
        self.schemas = []  # 直接喂给模型的 function 定义

    @classmethod
    @contextmanager
    def connect(cls, servers):
        # start_blocking_portal 起后台线程 + 事件循环；ExitStack 负责逆序关闭已连上的会话。
        # ExitStack 本身不是上下文管理器，套一层 closing 才能在异常路径也执行 close()。
        # 某个服务起不来而抛错时，先连上的那些仍会被正常关闭，不留下孤儿进程。
        with start_blocking_portal() as portal, closing(ExitStack()) as stack:
            registry = cls(portal)
            for name, params in servers.items():
                try:
                    # wrap_async_context_manager 把 async with 变成 with，enter/exit 都投递到
                    # portal 线程执行——这是同步代码支配异步客户端的关键桥。
                    session = stack.enter_context(portal.wrap_async_context_manager(server_session(params)))
                    # 发现放在连接阶段而不是首次调用时：坏配置在启动期就暴露，
                    # 而不是聊到一半才发现服务没起来。
                    registry.discover(name, session)
                except Exception as exc:
                    # anyio 任务组失败会包成 ExceptionGroup，直接 str 出来是
                    # "unhandled errors in a TaskGroup"；剥到最内层才是真正的 FileNotFoundError: npx。
                    cause = exc
                    while isinstance(cause, BaseExceptionGroup):
                        cause = cause.exceptions[0]
                    # 失败即整体失败：多服务配置下只要一个起步失败，就不进对话。
                    raise ValueError(f"MCP 服务 {name} 启动或发现失败：{cause}") from exc
            yield registry

    def discover(self, server, session):
        page = self.portal.call(session.list_tools)
        while True:
            for tool in page.tools:
                alias = tool_alias(server, tool.name)
                if alias in self.names:
                    raise ValueError(f"重复的工具名称 {alias}")
                # 路由信息：调用时靠别名查回"哪个连接 + 服务端原名"。
                self.names[alias] = (session, tool.name)
                # MCP 的 inputSchema 与 OpenAI 的 parameters 同构，不用转换；
                # description 允许为 null，OpenAI 侧不接受，所以兜空串。
                self.schemas.append({"type": "function", "function": {
                    "name": alias, "description": tool.description or "", "parameters": tool.inputSchema,
                }})
            if not page.nextCursor:
                return
            # 工具多到一页装不下时继续拉。
            page = self.portal.call(session.list_tools, page.nextCursor)

    def dispatch(self, name, arguments):
        try:
            args = json.loads(arguments)  # 模型给的是 JSON 字符串
            # 模型偶尔给数组，**args 会静默变成空参数调用，这里直接拒。
            if not isinstance(args, dict):
                raise ValueError("MCP 工具参数必须是 JSON 对象")
            # KeyError 故意留给下面捕获：恢复老会话时工具名可能已不在配置里。
            session, original = self.names[name]
            # 发的是服务端原名，别名只存在于"模型 <-> 本进程"这一段。
            result = self.portal.call(session.call_tool, original, args)
            # 三级降级：文本块 -> 结构化返回 -> 明确报不支持（图片、音频目前吃掉不了）。
            parts = [block.text for block in result.content if block.type == "text"]
            if not parts and result.structuredContent is not None:
                parts.append(json.dumps(result.structuredContent, ensure_ascii=False))
            if not parts and result.content:
                raise ValueError("当前终端只支持文本和结构化工具结果")
            # isError 是工具级失败（例如缺参数），映射成非零返回码后，
            # execute_batch 会打印输出，模型也能看到失败并重试。
            return {"returncode": int(result.isError), "output": "\n".join(parts)}
        # 这一层保证工具调用永远返回结构，不把异常抛进主循环。
        except (ValueError, KeyError, McpError, BrokenResourceError, ClosedResourceError, EndOfStream, OSError) as exc:
            return {"returncode": 1, "output": f"MCP 调用失败：{exc}"}
