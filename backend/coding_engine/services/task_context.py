"""Task-specific excerpts from the versioned delivery pack, with pointers to the full text."""
import json
import re

from coding_engine.schemas.task import CodingTask
from coding_engine.services.project_context import BEGIN, END
from coding_engine.utils.redaction import redact_text
from coding_engine.utils.text import truncate_text


def _terms(task: CodingTask) -> set[str]:
    names = re.findall(r"“([^”]{2,60})”", task.description)
    text = " ".join([task.title.split("：", 1)[-1], *names])
    if names and task.title == "按需求完成最小代码修改":
        # Generic update titles are shared by unrelated runs. Query the feature names alone.
        text = " ".join(names)
    elif len(text) < 8:
        text += " " + task.description[:180]
    terms = set(re.findall(r"[a-zA-Z0-9_/-]{3,}|[\u4e00-\u9fff]{2,}", text.lower()))
    for word in tuple(terms):
        if "\u4e00" <= word[0] <= "\u9fff":
            terms.update(word[i:i + 2] for i in range(len(word) - 1))
    return terms - {"实现", "任务", "功能", "需求", "完成", "核心", "项目", "验证", "验收"}


def _score(line: str, terms: set[str]) -> int:
    line = line.lower()
    return sum(min(15, len(w) ** 2) for w in terms if w in line)


def _excerpt(body: str, start: int, terms: set[str], budget: int) -> str:
    if len(body) <= budget:
        return body
    # Rank small blocks, not entire chapters. Keep their original order and line numbers.
    chunks, title, current = [], "", []
    def flush():
        if current:
            n = current[0][0]
            content = "\n".join(x for _, x in current).strip()
            if content:
                score = _score(content, terms) + 2 * _score(title, terms)
                if re.search("技术规格|通用约定|项目范围|安全约束", title):
                    score += 12
                chunks.append((score, n, f"[L{n} {title[:70]}]\n{content}"))
            current.clear()

    for n, line in enumerate(body.splitlines(), start):
        heading = line.startswith(("# ", "## ", "### ")) and "提示词正文" not in line
        if heading or sum(len(s) for _, s in current) + len(line) > 750:
            flush()
        if heading:
            title = line.lstrip("# ").strip()
        current.append((n, line))
    flush()
    chosen = []
    for _, n, chunk in sorted(chunks, key=lambda x: (-x[0], x[1])):
        if budget < 110:
            break
        piece = truncate_text(chunk, min(960, budget))
        chosen.append((n, piece))
        budget -= len(piece) + 2
    return "\n\n".join(v for _, v in sorted(chosen))


def task_memory(memory: str, task: CodingTask, limit: int) -> str:
    if len(memory) <= limit or BEGIN not in memory or END not in memory:
        return memory
    prefix, _, rest = memory.partition(BEGIN)
    pack, _, suffix = rest.partition(END)
    terms = _terms(task)
    intro = ("当前任务相关摘录。完整约束与接口定义保存在 .coding-agent/memory.md，"
             "缺少细节时按章节或行号查阅。保留已有实现，不改动 .coding-agent 下的文件。")
    local = (prefix.strip() + "\n" + suffix.strip()).strip()
    parts = [intro]
    if local:
        parts.append("本地约定\n" + truncate_text(redact_text(local), max(100, limit // 5)))
    sections = re.split(r"(?m)^## (需求摘要|已确认的 PRD（以正文为准）|接口文档|开发提示词)\n", pack)
    available = max(0, limit - sum(map(len, parts)) - 280)
    if len(sections) != 9:
        parts.append(_excerpt(pack, prefix.count("\n") + 1, terms, available))
    else:
        parts.append(sections[0].strip()[:160])
        for i, weight in zip((1, 3, 5, 7), (18, 30, 24, 28)):
            label, body = sections[i:i + 2]
            line = memory[:memory.find("## " + label + "\n")].count("\n") + 2
            budget = int(available * weight / 100)
            if i == 1:
                try:
                    summary = json.loads(body)
                    keys = ("product_name", "product_goal", "technical_constraints", "out_of_scope")
                    concise = {k: summary[k] for k in keys if k in summary}
                    features = sorted(summary["mvp_features"], key=lambda f: -_score(str(f), terms))
                    concise["mvp_features"] = features[:3]
                    excerpt = truncate_text(json.dumps(concise, ensure_ascii=False), budget)
                except (KeyError, ValueError, TypeError):
                    excerpt = _excerpt(body, line, terms, budget)
            else:
                excerpt = _excerpt(body, line, terms, budget)
            parts.append(f"## {label}\n{excerpt}")
    return truncate_text("\n\n".join(parts), limit)
