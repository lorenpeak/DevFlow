from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import threading
from pathlib import Path

from coding_engine.utils.processes import stop_tree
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
                output(f"$ {command}")
                if not command.strip():
                    output(f"verification command {index} is empty")
                    findings.append(self._finding(index, "FAILED", None))
                    return self._failed_result(index, "is empty", findings)
                try:
                    process = subprocess.Popen(
                        self._approved_args(command) if self.restricted else command,
                        shell=not self.restricted,
                        cwd=context.path,
                        env={**os.environ, "PYTHONUNBUFFERED": "1"},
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
                try:
                    assert process.stdout is not None
                    with process.stdout:
                        for line in process.stdout:
                            output(line)
                    code = process.wait()
                finally:
                    watchdog.cancel()
                    stop_tree(process)
                output("result: timed out" if timed_out.is_set() else f"exit_code: {code}")
                if timed_out.is_set():
                    findings.append(self._finding(index, "FAILED", None, timed_out=True))
                    return self._failed_result(index, f"timed out after {self.timeout_seconds:g}s", findings)
                findings.append(self._finding(index, "PASSED" if code == 0 else "FAILED", code))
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
                   "npm test", "npm run test", "npm run build", "npm run lint",
                   "pnpm test", "pnpm run build", "cargo test", "go test ./..."}
        base = " ".join(args)
        if base.endswith(" -q") and "pytest" in base:
            base = base[:-3]
        if base not in allowed or any(" " in arg for arg in args):
            raise ValueError("验收命令不在允许列表中，请使用项目标准测试或构建命令")
        if os.name == "nt" and args[0] == "python3":
            args[0] = "python"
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
