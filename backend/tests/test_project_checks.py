import json
import shutil
import pytest
from coding_engine.planners.simple import SimplePlanner
from coding_engine.reviewers.command import CommandReviewer
from coding_engine.reviewers.counts import parse_count
from coding_engine.schemas.task import CodingTask, ReviewContext
from coding_engine.services.project import working_dir


@pytest.mark.parametrize("text,expected", [
    ("使用React开发", ["npm run build"]),
    ("React + FastAPI", ["npm run build", "python3 -m pytest"]),
    ("Vue与Django", ["npm run build", "python3 -m pytest"]),
    ("使用Go + Gin", ["go test ./..."]),
    ("Rust", ["cargo test"]),
])
def test_stacks(tmp_path, text, expected):
    plan = SimplePlanner().plan(run_id="r", command="create", path=str(tmp_path),
        requirement="# DevFlow · demo\n"+text, update_mode=None, audit_report=None,
        strategy_name="skeleton-first", strategy_text="", max_tasks=5)
    assert plan.tasks[-1].verification_commands == expected


@pytest.mark.parametrize("line,count", [("Tests: 1 skipped, 1 total", 0),
    ("Tests  3 passed (3)", 3), ("=== 2 skipped in 0.10s ===", 0), ("done", None)])
def test_counts(line, count):
    assert parse_count(line) == count


@pytest.mark.skipif(not shutil.which("npm"), reason="npm needed")
@pytest.mark.parametrize("skip", [True, False])
def test_nested_npm(tmp_path, skip):
    frontend = tmp_path / "frontend"
    frontend.mkdir()
    (frontend / "package.json").write_text(json.dumps({"scripts":{"test":"node --test"}}))
    (frontend / "demo.test.mjs").write_text("import test from 'node:test'; test" +
        (".skip" if skip else "") + "('case',()=>{})")
    backend = tmp_path / "backend"
    backend.mkdir()
    (backend / "requirements.txt").touch()
    assert working_dir(tmp_path, "python -m pytest") == backend
    t = CodingTask(task_id="a", title="a", order_index=1, description="a", verification_commands=["npm test"])
    r = CommandReviewer(restricted=True).recheck(t, ReviewContext(run_id="a", path=str(tmp_path)))
    assert r.status == ("FAILED" if skip else "PASSED")


def test_levels():
    from coding_engine.reviewers.counts import grade
    assert grade("PASSED", []) == "BASIC_ONLY"
    check = {"kind": "verification_command", "command": "npm run build"}
    assert grade("PASSED", [check]) == "BUILD_ONLY"
    assert grade("PASSED", [dict(check, passed_tests=1)]) == "VERIFIED"
    assert grade("FAILED", [check]) == "FAILED"


@pytest.mark.parametrize("line,expected", [("? package [no test files]", "FAILED"),
                                           ("--- PASS: TestLogin (0.00s)", "PASSED")])
def test_go_summary(monkeypatch, tmp_path, line, expected):
    from io import StringIO
    from types import SimpleNamespace

    def fake(args, **kwargs):
        assert args[1:] == ["test", "-v", "./..."]
        return SimpleNamespace(stdout=StringIO(line), wait=lambda: 0)

    monkeypatch.setattr("coding_engine.reviewers.command.subprocess.Popen", fake)
    monkeypatch.setattr("coding_engine.reviewers.command.stop_tree", lambda *_: None)
    task = CodingTask(task_id="go", order_index=1, title="Go", description="", verification_commands=["go test ./..."])
    result = CommandReviewer(restricted=True).recheck(task, ReviewContext(run_id="run", path=str(tmp_path)))
    assert result.status == expected
