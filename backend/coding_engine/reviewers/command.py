from __future__ import annotations

import os
import re
import shlex
import shutil
from coding_engine.services.project import working_dir
from coding_engine.services.traceability import passing_ids
from coding_engine.reviewers.counts import parse_count
import subprocess
import threading
from pathlib import Path

from coding_engine.utils.processes import stop_tree
from coding_engine.utils.processes import verification_env
from coding_engine.utils.redaction import redact_text

from coding_engine.core.config import settings
from coding_engine.domain.enums import ReviewStatus
from coding_engine.reviewers.base import Reviewer
from coding_engine.reviewers.basic import BasicReviewer
from coding_engine.schemas.task import CodingTask, ExecutionResult, ReviewContext, ReviewResult


class CommandReviewer(Reviewer):
    """Run a task's configured verification commands after the basic check passes."""

    def __init__(self, timeout_seconds: float | None = None, *, restricted: bool = False):
        self.restricted = restricted
        self.timeout_seconds = timeout_seconds if timeout_seconds is not None else settings.verification_timeout_seconds
        if self.timeout_seconds <= 0:
            raise ValueError("verification command timeout must be greater than zero")
        self.basic_reviewer = BasicReviewer()

    def review(self, task: CodingTask, result: ExecutionResult, context: ReviewContext) -> ReviewResult:
        basic_review = self.basic_reviewer.review(task, result, context)
        if basic_review.status != ReviewStatus.PASSED.value:
            if not task.verification_commands:
                return ReviewResult(
                    status=basic_review.status,
                    summary=f"未配置命令验收，仅基础检查：{basic_review.summary}",
                    findings=basic_review.findings,
                )
            return basic_review

        if not task.verification_commands:
            return ReviewResult(
                status=ReviewStatus.PASSED.value,
                summary="未配置命令验收，仅基础检查。",
                findings=[{"kind": "basic_check", "status": ReviewStatus.PASSED.value}],
            )

        return self._run_commands(task, context)

    def recheck(self, task: CodingTask, context: ReviewContext) -> ReviewResult:
        """Execute real commands only, independently of any previous CLI exit code."""
        if not self.restricted or not task.verification_commands:
            raise ValueError("独立复验需要至少一条允许的验收命令")
        for command in task.verification_commands:
            self._approved_args(command)
        return self._run_commands(task, context)

    def _run_commands(self, task: CodingTask, context: ReviewContext) -> ReviewResult:
        task_dir = self._task_dir(task, context)
        task_dir.mkdir(parents=True, exist_ok=True)
        log_path = task_dir / "verification.log"
        findings: list[dict] = []

        with log_path.open("w", encoding="utf-8", errors="replace") as log_file:
            def output(line: str) -> None:
                line = redact_text(line.rstrip("\r\n"))
                log_file.write(line + "\n")
                log_file.flush()
                if context.on_output:
                    context.on_output(line)

            for index, command in enumerate(task.verification_commands, start=1):
                cwd = working_dir(Path(context.path), command)
                if cwd != Path(context.path):
                    output(f"cwd: {cwd.name}")
                output(f"$ {command}")
                if not command.strip():
                    output(f"verification command {index} is empty")
                    findings.append(self._finding(index, "FAILED", None))
                    return self._failed_result(index, "is empty", findings)
                try:
                    process = subprocess.Popen(
                        self._approved_args(command) if self.restricted else command,
                        shell=not self.restricted,
                        cwd=cwd,
                        env=verification_env() if self.restricted else {**os.environ, "PYTHONUNBUFFERED": "1"},
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        start_new_session=True,
                    )
                except (OSError, ValueError) as exc:
                    output(f"could not start command: {exc}")
                    findings.append(self._finding(index, "FAILED", None))
                    return self._failed_result(index, "could not be started", findings)

                timed_out = threading.Event()

                def expire(proc=process, flag=timed_out) -> None:
                    flag.set()
                    stop_tree(proc)

                watchdog = threading.Timer(self.timeout_seconds, expire)
                watchdog.start()
                normalized = " ".join(command.split())
                go_test = self.restricted and normalized == "go test ./..."
                test = go_test or normalized.startswith(("node --test", "npm test", "npm run test", "pnpm test",
                                                         "pytest", "python -m pytest", "python3 -m pytest"))
                ids = set()
                passed_tests = 0 if go_test else None
                try:
                    assert process.stdout is not None
                    with process.stdout:
                        for line in process.stdout:
                            output(line)
                            if test:
                                ids.update(passing_ids(line))
                                if go_test:
                                    passed_tests += int(line.startswith("--- PASS: "))
                                    continue
                                count = parse_count(line)
                                if count is not None:
                                    passed_tests = count if passed_tests is None else min(count, passed_tests)
                    code = process.wait()
                finally:
                    watchdog.cancel()
                    stop_tree(process)
                output("result: timed out" if timed_out.is_set() else f"exit_code: {code}")
                if timed_out.is_set():
                    findings.append(self._finding(index, "FAILED", None, timed_out=True))
                    return self._failed_result(index, f"timed out after {self.timeout_seconds:g}s", findings)
                if code == 0 and passed_tests == 0:
                    output("没有通过的测试，请检查测试发现规则和跳过标记。")
                    findings.append(self._finding(index, "FAILED", code))
                    return self._failed_result(index, "没有实际通过的测试", findings)
                findings.append(self._finding(index, "PASSED" if code == 0 else "FAILED", code))
                findings[-1].update(command=redact_text(command), passed_tests=passed_tests,
                                    requirement_ids=sorted(ids), cwd=str(cwd.relative_to(context.path)))
                if code != 0:
                    return self._failed_result(index, f"exited with code {code}", findings)

        return ReviewResult(
            status=ReviewStatus.PASSED.value,
            summary=f"命令验收通过：已执行 {len(task.verification_commands)} 条验证命令。",
            findings=findings,
        )

    @staticmethod
    def _approved_args(command: str) -> list[str]:
        # Never pass model-proposed shell fragments to a shell via the web API.
        args = shlex.split(command)
        allowed = {"python -m pytest", "python3 -m pytest", "pytest",
                   "npm test", "npm run test", "npm run build", "npm run lint", "npm run typecheck", "node --test",
                   "pnpm test", "pnpm run build", "cargo test", "go test ./..."}
        base = " ".join(args)
        if base.endswith(" -q") and "pytest" in base:
            base = base[:-3]
        targeted = re.fullmatch(r"node --test tests/devflow-[0-9]{2}\.test\.mjs", base)
        if (base not in allowed and not targeted) or any(" " in arg for arg in args):
            raise ValueError("验收命令不在允许列表中，请使用项目标准测试或构建命令")
        if os.name == "nt" and args[0] == "python3":
            args[0] = "python"
        if base == "go test ./...":
            args.insert(2, "-v")
        if "pytest" in args and "-q" not in args:
            args.append("-v")
        args[0] = shutil.which(args[0]) or args[0]
        return args

    @staticmethod
    def _task_dir(task: CodingTask, context: ReviewContext) -> Path:
        if context.task_dir:
            return Path(context.task_dir)
        return Path(context.path) / ".coding-agent" / "runs" / context.run_id / "tasks" / task.task_id

    @staticmethod
    def _finding(
        index: int,
        status: str,
        exit_code: int | None,
        *,
        timed_out: bool = False,
    ) -> dict:
        return {
            "kind": "verification_command",
            "index": index,
            "status": status,
            "exit_code": exit_code,
            "timed_out": timed_out,
            "artifact": "verification.log",
        }

    @staticmethod
    def _failed_result(index: int, reason: str, findings: list[dict]) -> ReviewResult:
        return ReviewResult(
            status=ReviewStatus.FAILED.value,
            summary=f"命令验收失败：第 {index} 条验证命令 {reason}。详见任务产物 verification.log。",
            findings=findings,
        )
