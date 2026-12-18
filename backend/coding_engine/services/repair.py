"""Actionable, bounded failure evidence for retries."""
import hashlib
import re
from coding_engine.utils.redaction import redact_text


def repair_evidence(log: str, previous: str | None):
    lines = [line.strip() for line in log.splitlines() if re.search(
        r"AssertionError|assert |error TS\d+|SyntaxError|TypeError|Expected:|Received:|^FAILED |没有通过的测试", line, re.I)]
    if not lines:
        return None
    text = redact_text("\n".join(lines[-5:]))[:600]
    digest = hashlib.sha256(text.encode()).hexdigest()
    repeated = digest == previous
    code, action = "test_failure", "对照验收标准和实际结果，修复实现并保留断言"
    if re.search("没有通过的测试", text):
        code, action = "empty_suite", "检查测试发现路径和跳过条件，补充有效用例"
    elif re.search("SyntaxError|error TS", text, re.I):
        code, action = "compile", "定位首个编译错误，核对类型和依赖"
    elif re.search(r"\b[245]\d\d\b.*\b[245]\d\d\b", text):
        code, action = "contract", "核对接口文档、状态码与请求参数"
    return {"kind": "repair", "code": code, "signature": digest, "evidence": text,
            "repeated": repeated, "message": "连续两次出现相同错误，停止自动重试。" if repeated else action,
            "stage": "verification", "retryable": not repeated}
