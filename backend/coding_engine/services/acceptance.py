"""Derive additional checks from the project without weakening the frozen plan."""
from pathlib import Path

from coding_engine.schemas.task import CodingTask
from coding_engine.services.preflight import read_package


def with_project_tests(task: CodingTask, target: Path, *, final: bool, recheck: bool = False) -> CodingTask:
    checks = list(task.verification_commands)
    if ("npm run build" not in checks or {"npm test", "npm run test", "node --test"}.intersection(checks)
            or any(c.startswith("node --test ") for c in checks)):
        return task
    from coding_engine.services.project import working_dir
    target = working_dir(target, "npm")
    package = read_package(target)
    scripts = package.get("scripts") or {}
    if not isinstance(scripts, dict):
        scripts = {}
    native = target / "tests"
    existing = native.is_dir() and native.resolve() == native and any(
        f.is_file() and f.suffix in {".js", ".mjs", ".cjs"} for f in native.glob("*.test.*")
    )
    # A scaffold can legitimately have no tests. A feature needs an observable
    # result. Projects without a test script can use Node's built-in runner.
    feature = not task.title.startswith(("搭建项目骨架", "分析目标项目", "执行聚焦验证"))
    test_path = f"tests/devflow-{task.order_index:02d}.test.mjs"
    test_script = scripts.get("test")
    scripted = isinstance(test_script, str) and test_script.strip() and "no test specified" not in test_script
    if scripted:
        checks.append("npm test")
    elif (target / test_path).is_file() or feature:
        checks.append(f"node --test {test_path}")
    if (existing or final and feature and not recheck) and not scripted:
        if final or len(checks) == 1:
            checks.append("node --test")
    return task.model_copy(update={"verification_commands": checks})


def project_prompt(task: CodingTask) -> str:
    test = next((c for c in task.verification_commands if c.startswith("node --test tests/")), "")
    if not test:
        return ""
    return (
        f"补充 {test.split()[-1]}，使用 node:test 验证本任务真实实现的正常和异常路径。"
        "如有外部接口，使用模拟请求覆盖错误处理，不提交密钥。测试应调用生产代码，不能复制实现或仅检查源码文本。"
    )
