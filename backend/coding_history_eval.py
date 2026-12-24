"""Offline paired check of evidence reaching the executor's context, not model quality."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from coding_engine.db.base import Base
from coding_engine.models.run import Run
from coding_engine.models.task import Task
from coding_engine.planners.simple import SimplePlanner
from coding_engine.services.retrieval import compose, history

# Feature query, earlier task title and planned scope. Last case is a negative control.
CASES = [
    ("用户登录", "用户登录校验", "src/auth.py"),
    ("站内搜索", "站内搜索分页", "src/search.py"),
    ("invoice", "发票导出", "src/invoice.py"),
    ("checkout", "结账确认", "src/checkout.py"),
    ("theme", "消息通知", "src/notify.py"),
]


def _case(db, root, index, name, title, path):
    brief = json.dumps({"mvp_features": [{"name": name}]}, ensure_ascii=False)
    memory = "# DevFlow · demo\n## 需求摘要\n" + brief + "\n\n## 已确认的 PRD（以正文为准）\n" + name
    (root / "feature.py").write_text("# " + name, encoding="utf8")
    config = dict(session_id=name, source_revision="v1", command="update", path=str(root),
                  strategy_name="skeleton-first", max_tasks=6, executor_type="codex")
    old, current = (Run(id=f"{k}-{index:04d}", **config) for k in ("old", "new"))
    db.add_all([old, current])
    db.flush()
    db.add(Task(id=f"noise-{index}", run_id=old.id, title="按需求完成最小代码修改", description="", scope=["src/nav.py"],
                order_index=2, status="PASSED", attempts=1, executor_type="codex"))
    db.add(Task(id="past-" + name, run_id=old.id, title=title, description="", scope=[path],
                order_index=1, status="PASSED", attempts=1, executor_type="codex",
                review_findings=[{"kind": "verification_command", "status": "PASSED", "exit_code": 0,
                                  "passed_tests": 1, "requirement_ids": ["REQ-001"]}]))
    db.flush()
    plan = SimplePlanner().plan(run_id=current.id, command="update", path=str(root),
                                requirement=memory, update_mode="requirement", audit_report=None,
                                strategy_name="skeleton-first", strategy_text="", max_tasks=6)
    result = {"feature": name, "expect_history": name != "theme"}
    for mode, prior in (("without", []), ("with", history(db, current))):
        text, meta = compose(memory, plan.tasks[1], root, prior, 10000, 8000)
        result[mode] = {"evidence": "REQ-001" in text and path in text,
                        "history_refs": [r for r in meta["sources"] if r.startswith("历史 ")],
                        "source_hit": "feature.py:L1" in meta["sources"],
                        "estimated_tokens": meta["estimated_tokens"]}
    return result


def benchmark():
    engine = create_engine("sqlite://")
    try:
        Base.metadata.create_all(engine)
        with TemporaryDirectory() as folder, Session(engine) as db:
            cases = [_case(db, Path(folder), i, *case) for i, case in enumerate(CASES)]
    finally:
        engine.dispose()
    return {"metric": "historical evidence in context", "cases": cases}


if __name__ == "__main__":
    print(json.dumps(benchmark(), ensure_ascii=False, indent=2))
