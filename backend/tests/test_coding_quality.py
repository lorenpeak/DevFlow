"""Offline checks for failure triage, prompts, and real command acceptance."""
import json
import os
import shutil

import pytest

from coding_engine.core.config import settings
from coding_engine.executors.cli import _without_prompt_echo
from coding_engine.executors.codex import CodexExecutor
from coding_engine.planners.simple import SimplePlanner
from coding_engine.reviewers.command import CommandReviewer
from coding_engine.schemas.task import CodingTask, ReviewContext
from coding_engine.services.acceptance import with_project_tests
from coding_engine.services.diagnostics import diagnose
from coding_engine.services.preflight import inspect_environment
from coding_engine.services.project_context import BEGIN, END
from coding_engine.services.task_context import task_memory
from coding_engine.utils.processes import verification_env


def feature():
    return CodingTask(task_id="feature", order_index=2, title="实现核心功能：限流", description="按设备限流",
                      verification_commands=["npm run build"])


@pytest.mark.parametrize(("text", "code", "retryable"), [
    ("You’ve hit your usage limit", "quota", False),
    ("invalid_api_key sk-not-a-real-credential", "authentication", False),
    ("sh: tsc: not found", "dependencies", False),
    ("command not found: tsc", "dependencies", False),
    ("'tsc' 不是内部或外部命令", "dependencies", False),
    ("npm error code EPERM", "permission", False),
    ("Claude command not found: claude", "tool_missing", False),
    ("fetch failed ENOTFOUND registry.npmjs.org", "network", False),
    ("status 429", "rate_limit", False),
    ("execution timed out after 60s", "timeout", True),
])
def test_deterministic_failure_codes(text, code, retryable):
    result = diagnose(text, "execution", "codex", 1)
    assert result["code"] == code and result["retryable"] is retryable
    assert result["exit_code"] == 1 and "sk-not-a-real" not in str(result)


def test_code_error_and_telemetry_do_not_suppress_retry():
    assert not diagnose("Cannot find module './local' or its corresponding type declarations", "verification", "codex")
    assert not diagnose("2026-01-01 WARN codex_analytics::client: error sending request\nbad edit", "execution", "codex")
    assert not diagnose("test('You’ve hit your usage limit')", "verification", "codex")


def test_preflight_no_install_or_unnecessary_network(tmp_path, monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda name: name)
    probes = []
    monkeypatch.setattr("coding_engine.services.preflight.registry_accessible", lambda: probes.append(True))
    (tmp_path / "package.json").write_text('{"devDependencies":{"typescript":"*"}}', encoding="utf8")
    (tmp_path / "package-lock.json").write_text("{}", encoding="utf8")
    modules = tmp_path / "node_modules"
    result = inspect_environment(tmp_path, "codex", [], probe_network=True)
    assert "npm ci --include=dev" in str(result) and not result["ready"]
    assert not modules.exists() and probes == [True]
    (modules / "typescript").mkdir(parents=True)
    (modules / "typescript/package.json").touch()
    assert not inspect_environment(tmp_path, None, [])["ready"]
    (modules / ".bin").mkdir()
    (modules / ".bin" / ("tsc.cmd" if os.name == "nt" else "tsc")).touch()
    assert inspect_environment(tmp_path, None, [], probe_network=True)["ready"]
    assert probes == [True]


def test_filter_echo_environment_and_reasoning(monkeypatch):
    monkeypatch.setattr(settings, "codex_reasoning_effort", "medium")
    cmd = CodexExecutor().build_command(feature())
    assert cmd[-3:-1] == ["-c", 'model_reasoning_effort="medium"']
    prompt = cmd[-1]
    output = list(_without_prompt_echo(["user\n", *prompt.splitlines(True), "real output\n"], prompt))
    assert output == ["user\n", "[已省略重复的任务输入]\n", "real output\n"]
    assert list(_without_prompt_echo(["unrelated\n"], prompt)) == ["unrelated\n"]
    for name in ("OPENAI_API_KEY", "DEEPSEEK_API_KEY", "LANGSMITH_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.setenv(name, "private")
        assert name not in verification_env()


def test_context_finds_relevant_section_and_keeps_local_constraints():
    memory = ("本地约定：保留已有代码\n" + BEGIN + "\n# DevFlow · v1\n## 需求摘要\n"
              '{"mvp_features":[{"name":"限流"}]}\n\n## 已确认的 PRD（以正文为准）\n'
              + ("普通功能说明\n" * 1500) + "### 限流\n按设备计算免费次数\n"
              "## 接口文档\n" + "GET /unused\n" * 1500 + "### 限流\nHTTP 429\n## 开发提示词\n使用模拟服务\n" + END)
    selected = task_memory(memory, feature(), 3000)
    assert len(selected) <= 3000
    assert all(piece in selected for piece in ("memory.md", "保留已有代码", "免费次数", "HTTP 429", "使用模拟服务"))
    assert task_memory("short", feature(), 3000) == "short"


def test_planner_balances_features_and_keeps_final_review():
    names = ["场景选择", "描述", "参考文案", "风格", "生成接口", "复制", "换一批", "限流"]
    summary = {"mvp_features": [{"name": name} for name in names]}
    requirement = "# DevFlow · React\n## 需求摘要\n" + json.dumps(summary) + "\n\n## 已确认的 PRD\n"
    plan = SimplePlanner().plan(run_id="a", command="create", path=".", requirement=requirement,
                                update_mode=None, audit_report=None, strategy_name="skeleton-first",
                                strategy_text="", max_tasks=6)
    assert len(plan.tasks) == 6 and plan.tasks[-1].title.startswith("执行聚焦验证")
    assert [t.title.split("：")[1].split("、") for t in plan.tasks[1:-1]] == [names[i:i+2] for i in range(0, 8, 2)]
    assert all("API" in " ".join(t.acceptance_criteria) for t in plan.tasks[1:-1])


def test_strict_command_selection_without_changing_original_plan(tmp_path):
    task = feature()
    prepared = with_project_tests(task, tmp_path, final=True)
    assert task.verification_commands == ["npm run build"]
    assert prepared.verification_commands == ["npm run build", "node --test tests/devflow-02.test.mjs", "node --test"]
    assert CommandReviewer._approved_args(prepared.verification_commands[1])[-1] == "tests/devflow-02.test.mjs"
    for bad in ("node --test ../x.test.mjs", "node --test tests/devflow-02.test.mjs && npm start",
                "node --test --import=anything", "node --test tests/other.test.mjs"):
        with pytest.raises(ValueError):
            CommandReviewer._approved_args(bad)
    (tmp_path / "package.json").write_text('{"scripts":{"test":"vitest run"}}', encoding="utf8")
    assert with_project_tests(task, tmp_path, final=False).verification_commands == ["npm run build", "npm test"]


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node")
def test_zero_passing_tests_is_not_a_pass(tmp_path):
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "devflow-02.test.mjs").write_text(
        "import test from 'node:test'; test.skip('not implemented', () => {});", encoding="utf8")
    task = feature().model_copy(update={"verification_commands": ["node --test tests/devflow-02.test.mjs"]})
    result = CommandReviewer(restricted=True).recheck(task, ReviewContext(run_id="a", path=str(tmp_path)))
    assert result.status == "FAILED" and "没有实际通过" in result.summary
