"""Frozen MVP features are the denominator. Command success alone is not proof."""
import json
import re
from pathlib import Path

from coding_engine.utils.redaction import redact_data


def features(requirement: str) -> dict[str, str]:
    raw = requirement.partition("## 需求摘要\n")[2].partition("\n\n## 已确认")[0]
    try:
        items = json.loads(raw)["mvp_features"]
    except (ValueError, TypeError, KeyError):
        items = []
    names = [item["name"].strip() for item in items if isinstance(item, dict)
             and isinstance(item.get("name"), str) and item["name"].strip()] if isinstance(items, list) else []
    if names:
        return {f"REQ-{i:03d}": name for i, name in enumerate(names, 1)}
    prd = requirement.partition("## 已确认的 PRD（以正文为准）\n")[2].partition("\n\n## 接口文档")[0]
    return dict(re.findall(r"(?m)^\s*(?:[-*]\s*)?(REQ-\d{3,})[：: ]+([^\n]+)", prd))


def linked(task, requirements):
    text = " ".join([task.title, task.description, *task.acceptance_criteria])
    return {k: v for k, v in requirements.items() if k in text or v in text}


def passing_ids(line: str) -> set[str]:
    line = re.sub(r"\x1b\[[0-9;]*m", "", line).strip()
    if re.search(r"#\s*(?:skip|todo)\b", line, re.I):
        return set()
    if not re.search(r"^(?:✔|✓|ok \d+\s+-|--- PASS:)|::\S+\s+PASSED\b", line):
        return set()
    return {f"REQ-{n}" for n in re.findall(r"(?i)REQ[-_](\d{3,})(?!\d)", line)}


def matrix(requirement, tasks):
    requirements = features(requirement or "")
    rows = []
    for key, name in requirements.items():
        evidence, matches = [], []
        for task in tasks:
            if not linked(task, {key: name}):
                continue
            matches.append(task.order_index)
            if task.status != "PASSED":
                continue
            for item in task.review_findings or []:
                if item.get("status") == "PASSED" and key in item.get("requirement_ids", []):
                    evidence.append(f"tasks/{task.id}/attempt-{task.attempts}/verification.log")
        rows.append({"id": key, "name": name, "tasks": matches, "evidence": sorted(set(evidence)),
                     "status": "VERIFIED" if evidence else "NO_EVIDENCE" if matches else "UNMAPPED"})
    return redact_data({"total": len(rows), "verified": sum(bool(r["evidence"]) for r in rows), "rows": rows})


def section(run, tasks, directory: Path):
    coverage = matrix(run.requirement, tasks)
    path = directory / "coverage.json"
    if path.resolve() == path.absolute():
        path.write_text(json.dumps(coverage, ensure_ascii=False, indent=2), encoding="utf8")
    if not coverage["total"]:
        return ["## 需求追踪", "", "无结构化功能清单或显式需求编号，覆盖率不可计算。", ""]
    lines = ["## 需求追踪", "", f"具名测试通过证据 {coverage['verified']}/{coverage['total']}。仅统计本次运行，沿用任务请查看原报告。", ""]
    for row in coverage["rows"]:
        evidence = "、".join(row["evidence"]) or "暂无对应测试记录"
        lines.append(f"- {row['id']} {row['name']} · 任务 {row['tasks']} · {row['status']} · {evidence}")
    return lines + [""]
