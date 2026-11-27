"""Per-task view of the full MCP registry. Discovery never executes a server tool."""
import json
import re

from context_window import estimate


class MCPView:
    def __init__(self, schemas, mode="auto"):
        self.catalog = {item["function"]["name"]: item for item in schemas}
        self.deferred = bool(schemas) and (mode == "search" or (mode == "auto" and estimate(schemas) > 600))
        self.selected = []
        # A small directory lets the model select exact names in a single call.
        names = ", ".join(self.catalog)
        hint = names if len(names) <= 600 else "可按用途搜索，或用空 query 分页浏览名称。"
        self.search_schema = {"type": "function", "function": {
            "name": "SearchMCP", "description": (
                "查找并加载外部工具。query 可填逗号分隔的完整工具名或关键词。"
                "每次最多加载三个，替换之前的选择，下一轮即可调用。空 query 只列目录。目录：" + hint),
            "parameters": {"type": "object", "properties": {
                "query": {"type": "string"}, "page": {"type": "integer", "minimum": 1}},
                "required": ["query"], "additionalProperties": False},
        }}

    def schemas(self):
        if self.deferred:
            return [self.search_schema, *(self.catalog[name] for name in self.selected)]
        return list(self.catalog.values())

    def search(self, arguments):
        try:
            args = json.loads(arguments)
            if not isinstance(args, dict) or set(args) - {"query", "page"}:
                raise ValueError("需要 query，可选 page")
            query = args.get("query")
            page = args.get("page", 1)
            if not isinstance(query, str) or type(page) is not int or page < 1:
                raise ValueError("query 应为文本，page 应为正整数")
            query = query.strip().lower()
            terms = re.findall(r"[\w-]+", query)
            ranked = []
            for name, schema in self.catalog.items():
                lower = name.lower()
                description = schema["function"].get("description", "").lower()
                score = sum(100 if term == lower else 8 if term in lower else 1 if term in description else 0
                            for term in terms)
                if score or not query:
                    ranked.append((-score, name))
            ranked.sort()
            size = 3 if query else 12
            start = (page - 1) * size
            names = [name for _, name in ranked[start:start + size]]
            if not names:
                raise ValueError("本页没有匹配工具。可换关键词，或用空 query 从第 1 页查看目录。")
            if query:
                self.selected = names
            label = "下一轮可调用" if query else "目录（用完整工具名搜索以加载）"
            output = f"{label}：" + ", ".join(names)
            if start + size < len(ranked):
                output += f"。更多结果见第 {page + 1} 页。"
            return {"returncode": 0, "output": output}
        except (ValueError, TypeError) as exc:
            return {"returncode": 1, "output": str(exc)}
