"""Discover skill descriptions. The model reads skill bodies with ReadFile."""
import re

import yaml

import terminal_ui as ui


def read_description(path):
    with path.open(encoding="utf-8") as stream:
        if stream.readline().strip() != "---":
            raise ValueError("缺少 YAML 文件头")
        header = []
        for line in stream:
            if line.strip() == "---":
                break
            header.append(line)
        else:
            raise ValueError("文件头缺少结束标记")
    data = yaml.safe_load("".join(header))
    name = path.parent.name
    if not isinstance(data, dict) or data.get("name") != name or not re.fullmatch(r"[a-z0-9-]+", name):
        raise ValueError("name 须与文件夹同名，仅用小写字母、数字和连字符")
    description = data.get("description")
    if not isinstance(description, str) or not description.strip():
        raise ValueError("缺少 description")
    return " ".join(description.split())


def discover_skills(workspace):
    catalog = []
    for path in sorted(workspace.root.glob("skills/*/SKILL.md")):
        rel = path.relative_to(workspace.root)
        try:
            file = workspace.path(rel)
            if not file.is_file():
                raise ValueError("需要普通文件")
            description = read_description(file)
        except (ValueError, OSError, yaml.YAMLError) as exc:
            ui.status("技能", f"已跳过 {rel}：{exc}", tone="warning")
            continue
        catalog.append(f"{rel} — {description}")
    return "\n".join(catalog)


def skill_prompt(catalog):
    if not catalog:
        return ""
    return ("工作区技能目录。任务与描述匹配时，先用 ReadFile 读取对应 SKILL.md，"
            "再按正文使用本轮可用的工具。\n" + catalog)
