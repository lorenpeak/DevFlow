from __future__ import annotations

import shutil
import subprocess
import threading
from abc import abstractmethod
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path

from coding_engine.core.config import settings
from coding_engine.executors.base import CodingExecutor
from coding_engine.schemas.task import CodingTask, CompletedTaskContext, ExecutionContext, ExecutionResult, RetryFeedback
from coding_engine.utils.redaction import redact_data, redact_text
from coding_engine.utils.processes import stop_tree, verification_env

def _without_prompt_echo(lines: Iterable[str], prompt: str) -> Iterator[str]:
    """Skip the CLI's echoed input so it cannot masquerade as an execution error."""
    stream = iter(lines)
    expected = iter(prompt.splitlines())
    first = next(expected, None)
    for line in stream:
        if first and line.rstrip("\r\n") == first:
            yield "[已省略重复的任务输入]\n"
            for wanted in expected:
                echoed = next(stream, None)
                if echoed is None:
                    return
                if echoed.rstrip("\r\n") != wanted:
                    yield echoed
                    break
            first = None
        else:
            yield line


class StreamingCliExecutor(CodingExecutor):
    """Shared behavior for executors that drive an external coding CLI.

    Subclasses provide the concrete argv via build_command; prompt building,
    line-streamed logging, and process-group timeout handling are identical
    across CLIs and live here.
    """

    display_name = "CLI"

    def __init__(self, command: str, timeout_seconds: float | None = None):
        self.command = command
        self.timeout_seconds = timeout_seconds if timeout_seconds is not None else settings.executor_timeout_seconds
        if self.timeout_seconds <= 0:
            raise ValueError("executor timeout must be greater than zero")

    # 构建命令
    @abstractmethod
    def build_command(
        self,
        task: CodingTask,
        retry_feedback: RetryFeedback | None = None,
        *,
        completed_tasks: list[CompletedTaskContext] | None = None,
        project_memory: str = "",
    ) -> list[str]:
        raise NotImplementedError

    # 构建提示
    def build_prompt(
        self,
        task: CodingTask,
        retry_feedback: RetryFeedback | None = None,
        *,
        completed_tasks: list[CompletedTaskContext] | None = None,
        project_memory: str = "",
    ) -> str:
        verification = "\n".join(f"- {cmd}" for cmd in task.verification_commands)
        criteria = "\n".join(f"- {item}" for item in task.acceptance_criteria)
        scope = "\n".join(f"- {item}" for item in task.scope)
        retry_context = self._retry_context(retry_feedback)
        run_context = self._run_context(completed_tasks or [], project_memory)
        return (
            f"请完成以下编码任务。\n\n"
            f"标题：{task.title}\n\n"
            f"说明：{task.description}\n\n"
            f"范围：\n{scope or '- 未指定'}\n\n"
            f"验收标准：\n{criteria or '- 未指定'}\n\n"
            f"任务完成后由工作台执行以下验收命令，请确保项目已准备好相应测试和依赖。\n{verification or '仅基础检查'}\n\n"
            "保留已完成功能，在目标目录内增量修改。只完成本任务，不执行提交或发布。"
            "范围中的目录为规划建议，沿用现有目录结构。按需检索相关文件和约束，避免读取整份交付包。"
            "这是非交互任务，直接实现并简短总结，不启动常驻进程、浏览器或其他代理。"
            "涉及功能时请补充真实行为和失败分支测试，使用本地模拟服务，禁止调用付费接口。"
            "若指定 tests/devflow-XX.test.mjs，请用 node:test 在对应路径验证本次的真实业务逻辑。"
            "不重复运行工作台的耗时构建。遇到额度、网络、安装权限阻塞，明确报告，不要反复重试或扫描其他项目。\n\n"
            f"{run_context}"
            f"{retry_context}"
            f"禁止事项：不要做无关重构，不要自动提交 git commit。"
        )

    # 执行任务
    def execute(
        self,
        task: CodingTask,
        context: ExecutionContext,
        on_output: Callable[[str], None] | None = None,
    ) -> ExecutionResult:
        Path(context.task_dir).mkdir(parents=True, exist_ok=True)
        log_path = Path(context.task_dir) / "executor.log"
        command = self.build_command(
            task,
            context.retry_feedback,
            completed_tasks=context.completed_tasks,
            project_memory=context.project_memory,
        )
        # Full delivery packs routinely exceed the Windows command-line limit.
        # Both executors accept their prompt on standard input.
        prompt = command.pop()
        command[0] = shutil.which(command[0]) or command[0]
        if self.display_name == "Codex":
            command.append("-")
        try:
            process = subprocess.Popen(
                command,
                cwd=context.path,
                env=verification_env() if context.isolate_environment else None,
                text=True,
                stdin=subprocess.PIPE,
                encoding="utf-8", errors="replace",
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                bufsize=1,
                start_new_session=True,
            )
            timed_out = threading.Event()

            def _kill_on_timeout() -> None:
                timed_out.set()
                stop_tree(process)

            def send_prompt() -> None:
                assert process.stdin is not None
                try:
                    with process.stdin:
                        process.stdin.write(prompt + "\n")
                except OSError:
                    pass

            threading.Thread(target=send_prompt, daemon=True).start()
            watchdog = threading.Timer(self.timeout_seconds, _kill_on_timeout)
            watchdog.start()
            output_lines: list[str] = []
            try:
                with log_path.open("w", encoding="utf-8") as log_file:
                    log_file.write(f"$ {' '.join(command)}\n\n")
                    assert process.stdout is not None
                    lines = (_without_prompt_echo(process.stdout, prompt) if self.display_name == "Codex"
                             else process.stdout)
                    for line in lines:
                        line = redact_text(line)
                        output_lines.append(line)
                        log_file.write(line)
                        log_file.flush()
                        if on_output:
                            on_output(line.rstrip())
                    return_code = process.wait()
            finally:
                watchdog.cancel()
                stop_tree(process)
                if process.stdout:
                    process.stdout.close()

            stdout = "".join(output_lines)
            if timed_out.is_set():
                message = f"{self.display_name} execution timed out after {self.timeout_seconds:g}s"
                with log_path.open("a", encoding="utf-8") as log_file:
                    log_file.write(f"\n{message}\n")
                return ExecutionResult(
                    success=False,
                    summary=message,
                    exit_code=return_code,
                    stdout=stdout,
                    stderr="",
                    error_message=message,
                    log_path=str(log_path),
                )
            return ExecutionResult(
                success=return_code == 0,
                summary=(
                    f"{self.display_name} execution completed"
                    if return_code == 0
                    else f"{self.display_name} execution failed"
                ),
                exit_code=return_code,
                stdout=stdout,
                stderr="",
                error_message=None if return_code == 0 else stdout,
                log_path=str(log_path),
            )
        except FileNotFoundError as exc:
            message = f"{self.display_name} command not found: {self.command}"
            log_path.write_text(message, encoding="utf-8")
            return ExecutionResult(success=False, summary=message, error_message=str(exc), log_path=str(log_path))

    @staticmethod
    def _retry_context(retry_feedback: RetryFeedback | None) -> str:
        if retry_feedback is None:
            return ""

        lines = [
            f"这是对第 {retry_feedback.failed_attempt} 次失败尝试的修复。",
            f"失败摘要：{redact_text(retry_feedback.failure_summary)}",
        ]
        if retry_feedback.executor_log_path:
            lines.append(f"执行器日志：{retry_feedback.executor_log_path}")
        if retry_feedback.executor_log_excerpt:
            lines.append(f"执行器日志摘录：\n{redact_text(retry_feedback.executor_log_excerpt)}")
        if retry_feedback.verification_log_path:
            lines.append(f"验证日志：{retry_feedback.verification_log_path}")
        if retry_feedback.verification_log_excerpt:
            lines.append(f"验证日志摘录：\n{redact_text(retry_feedback.verification_log_excerpt)}")
        if retry_feedback.reviewer_log_path:
            lines.append(f"审查器日志：{retry_feedback.reviewer_log_path}")
        if retry_feedback.reviewer_log_excerpt:
            lines.append(f"审查器日志摘录：\n{redact_text(retry_feedback.reviewer_log_excerpt)}")
        if retry_feedback.review_findings:
            lines.append(f"上次审查发现：{redact_data(retry_feedback.review_findings)}")
        return "上次失败反馈：\n" + "\n".join(f"- {line}" for line in lines) + "\n\n"

    @staticmethod
    def _run_context(completed_tasks: list[CompletedTaskContext], project_memory: str) -> str:
        lines: list[str] = []
        if project_memory:
            lines.append(f"项目只读约定：\n{project_memory}")
        if completed_tasks:
            task_lines = []
            for completed in completed_tasks:
                files = ", ".join(completed.key_files) or "未记录"
                task_lines.append(f"- {completed.title}: {completed.summary}；关键文件：{files}")
            lines.append("本 Run 已完成任务：\n" + "\n".join(task_lines))
        return "\n\n".join(lines) + ("\n\n" if lines else "")
