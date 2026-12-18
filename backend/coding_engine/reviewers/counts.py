"""Parse explicit test summaries only. Unknown output cannot establish coverage."""
import re


def parse_count(line: str) -> int | None:
    line = re.sub(r"\x1b\[[0-9;]*m", "", line).strip()
    match = re.fullmatch(r"(?:#|ℹ)\s+pass\s+(\d+)", line)
    if match:
        return int(match[1])
    if line.startswith(("Tests:", "Tests ", "Tests  ")) or re.search(r"\bin \d+(?:\.\d+)?s(?:\s*=+)?$", line):
        match = re.search(r"(\d+) (?:passed|pass)\b", line)
        if match:
            return int(match[1])
        if re.search(r"\d+ (?:skipped|pending|todo|deselected|total)|no tests ran", line, re.I):
            return 0
    return None


def grade(status: str, findings: list[dict]) -> str:
    if status != "PASSED":
        return "FAILED" if status == "FAILED" else "NOT_RUN"
    if any(f.get("kind") == "inherited" for f in findings):
        return "INHERITED"
    checks = [f for f in findings if f.get("kind") == "verification_command"]
    if any((f.get("passed_tests") or 0) > 0 for f in checks):
        return "VERIFIED"
    if checks:
        return "BUILD_ONLY" if all(f.get("command", "").endswith("run build") for f in checks) else "COMMAND_ONLY"
    return "BASIC_ONLY"
