from types import SimpleNamespace
from coding_engine.services.retrieval import compose, estimate, history, rank
from coding_engine.schemas.task import CodingTask


def test_balanced_sources_and_privacy(tmp_path):
    (tmp_path / "a.ts").write_text("login()\nlogin(2)\nlogin api_key='private'\n")
    (tmp_path / "b.py").write_text("def login_user(): pass")
    for folder in [".coding-agent", "node_modules", ".git"]:
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "x.py").write_text("login forbidden")
    (tmp_path / "secret.py").write_text("login credential")
    hits = rank(tmp_path, {"login"}, [("历史 run/2","login feature")])
    assert len(hits) == 3
    assert len([r for r, _ in hits if r.startswith("a.ts")]) == 1
    assert "private" not in str(hits) and "forbidden" not in str(hits)


def test_chinese_budget_and_off(tmp_path):
    task = CodingTask(task_id="x",order_index=2,title="登录接口",description="用户登录")
    (tmp_path / "user.py").write_text("# 用户登录处理", encoding="utf8")
    for enabled in [True, False]:
        result, meta = compose("约束" * 3000, task, tmp_path, [], 2000, 1024, enabled)
        assert len(result) <= 2000 and estimate(result) <= 1024
        assert bool(meta["sources"]) == enabled
        assert ("user.py:L1" in result) == enabled
    assert estimate("abc中文") == 3


def test_history_bound_to_revision():
    run = SimpleNamespace(session_id="abc", source_revision=None, id="new")
    assert history(None, run) == []
    run.source_revision = "sha"
    class Session:
        def scalars(self, stmt):
            sql = str(stmt.compile(compile_kwargs={"literal_binds":True}))
            assert "runs.session_id = 'abc'" in sql and "runs.source_revision = 'sha'" in sql
            assert "runs.id != 'new'" in sql and "tasks.status = 'PASSED'" in sql
            return []
    assert history(Session(), run) == []


def test_history_sqlite_filters_old_runs_and_limits_disclosure():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from coding_engine.db.base import Base
    from coding_engine.models.run import Run
    from coding_engine.models.task import Task

    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        runs = []
        for rid, sid, revision in (("current", "session", "v1"), ("past", "session", "v1"),
                                   ("stale", "session", "v0"), ("other", "other", "v1")):
            runs.append(Run(id=rid, session_id=sid, source_revision=revision, command="update", path=".",
                            strategy_name="skeleton-first", max_tasks=6, executor_type="codex"))
        db.add_all(runs)
        db.flush()
        passed = dict(kind="verification_command", status="PASSED", exit_code=0, passed_tests=1,
                      requirement_ids=["REQ-001", "private detail"])
        for rid in ("current", "past", "stale", "other", "past", "past"):
            order = db.query(Task).count() + 1
            db.add(Task(id=str(order), run_id=rid, order_index=order, status="FAILED" if order == 5 else "PASSED",
                        attempts=0 if order == 6 else 1, executor_type="codex", title="修改接口",
                        scope=["backend/login.py", "../private.py", "secrets.py", "C:/private", ".env"],
                        description="private text", review_summary="private log",
                        review_findings=[passed, dict(passed, passed_tests=0, requirement_ids=["REQ-002"]),
                                         dict(passed, status="FAILED", requirement_ids=["REQ-003"])]))
        db.commit()
        prior = history(db, runs[0])
        assert prior == [("历史 past/2", "修改接口 · 通过 REQ-001 · 计划范围 backend/login.py")]
    engine.dispose()


def test_history_on_off_same_code_and_budget():
    from coding_history_eval import benchmark

    cases = benchmark()["cases"]
    assert len(cases) == 5
    for case in cases:
        off, on = case["without"], case["with"]
        assert off["source_hit"] and on["source_hit"]
        assert not off["history_refs"] and not off["evidence"]
        assert len(on["history_refs"]) == int(case["expect_history"])
        assert on["evidence"] == case["expect_history"]
        assert on["estimated_tokens"] <= 8000
