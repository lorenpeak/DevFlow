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
