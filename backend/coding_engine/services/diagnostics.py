"""Return short actionable findings without piping a CLI transcript into reports or prompts."""
import re

from coding_engine.schemas.task import ExecutionResult, ReviewResult


def diagnose(text: str, stage: str, executor: str, exit_code: int | None = None) -> dict | None:
    # Match terminal errors rather than an old failure quoted in a repair prompt.
    tail = "\n".join(line for line in text[-6000:].splitlines()
                     if not re.search(r"\bWARN\s+codex_\w+::", line)).replace("’", "'").lower()
    tool = {"codex": "Codex", "claude": "Claude"}.get(executor, "执行器")
    source = tool if stage == "execution" else "验收"
    if stage == "execution" and re.search(
        r"hit your usage limit|usage[_ ]limit[_ ]reached|insufficient_quota|out of credits|"
        r"credit balance is too low|quota (?:has been )?exceeded|exceeded your current quota|"
        r"you.re out of extra usage|you.ve hit your limit", tail,
    ):
        code, message, retry = "quota", f"{tool} 可用额度已用尽。请确认额度恢复后再继续，已有代码可以先复验。", False
    elif stage == "execution" and re.search(
        r"not logged in|please (?:log|sign) in|authentication failed|invalid_api_key|"
        r"(?:error|status:?)\s*401\b|unauthorized|invalid authentication credentials", tail,
    ):
        code, message, retry = "authentication", f"{tool} 身份验证失败。请检查本机 CLI 的登录状态。", False
    elif re.search(r"\b(?:eacces|eperm)\b|permission denied|access is denied|operation not permitted|拒绝访问", tail):
        code, message, retry = "permission", f"{source} 访问受限。请检查项目目录、包缓存和沙箱权限。", False
    elif re.search(r"\b(?:tsc|vite|vitest|jest|react-scripts)['\"]?\s*:?\s*(?:is not recognized|not found|不是内部|command not found)|"
                   r"command not found: (?:tsc|vite|vitest|jest|react-scripts)\b|cannot find package |"
                   r"cannot find module ['\"](?:[a-z0-9@_-]+['\"]|[^'\"]*node_modules[/\\])|no module named pytest|"
                   r"missing script:|npm (?:error|err!) code enotcached", tail):
        code, message, retry = "dependencies", "构建工具、依赖或脚本缺失。请检查依赖安装情况，补齐开发依赖后复验。", False
    elif re.search(r"(?:command not found:|could not start command:|\[winerror 2\])", tail):
        code, message, retry = "tool_missing", f"{source} 所需命令不可用。请检查安装位置和后端进程的 PATH。", False
    elif re.search(r"execution timed out|result: timed out|timed out after", tail):
        code, message, retry = "timeout", f"{source} 超时。请检查命令是否进入交互或监听模式。", True
    elif re.search(r"rate limit|too many requests|(?:status|error):?\s*429\b", tail):
        code, message, retry = "rate_limit", f"{source} 请求过于频繁。请稍后从当前任务恢复。", False
    elif re.search(r"eai_again|econn(?:refused|reset)|enetunreach|enotfound|etimedout|"
                   r"stream disconnected|network is unreachable|failed to connect|waiting for network|"
                   r"error sending request|connection failed|fetcherror:", tail):
        code, message, retry = "network", f"{source} 网络连接失败。请检查代理、服务连接或依赖源后继续。", False
    else:
        return None
    return {"kind": "diagnostic", "code": code, "stage": stage, "retryable": retry,
            "message": message, "exit_code": exit_code}


def explain_failure(result: ExecutionResult, review: ReviewResult, verification: str, executor: str) -> dict | None:
    if review.status == "PASSED":
        return None
    if result.success:
        finding = diagnose(verification + "\n" + review.summary, "verification", executor,
                           review.findings[-1].get("exit_code") if review.findings else None)
    else:
        finding = diagnose("\n".join((result.stdout, result.stderr, result.error_message or "", result.summary)),
                           "execution", executor, result.exit_code)
    if finding:
        review.findings.append(finding)
        review.summary = finding["message"] + (" 验收命令未执行。" if not result.success else "")
    elif not result.success and result.exit_code is not None:
        review.summary = f"执行器退出码 {result.exit_code}，未执行验收命令。请查看本次执行日志。"
    return finding
