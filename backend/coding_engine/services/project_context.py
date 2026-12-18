"""Immutable inputs per run and one replaceable section in project memory."""
import hashlib
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from coding_engine.core.exceptions import ProjectValidationError

BEGIN = "<!-- devflow:begin -->"
END = "<!-- devflow:end -->"


def workspace_digest(target: Path) -> str | None:
    """A paused check applies to the verified sources only. Fail closed on unreadable trees."""
    ignored = {".git", ".coding-agent", ".venv", "venv", "node_modules", "dist", "build",
               ".npm-cache", "__pycache__", ".pytest_cache", ".next", "coverage", ".vite"}
    digest = hashlib.sha256()
    remaining = 256 * 1024 * 1024

    def fail(exc: OSError) -> None:
        raise exc

    try:
        for root, dirs, names in os.walk(target, onerror=fail):
            dirs[:] = sorted(d for d in dirs if d not in ignored)
            for name in dirs + sorted(names):
                path = Path(root) / name
                if path.is_symlink() or path.resolve() != path:
                    return None
                if not path.is_file():
                    continue
                remaining -= path.stat().st_size
                if remaining < 0:
                    return None
                digest.update(path.relative_to(target).as_posix().encode("utf8") + b"\x00")
                with path.open("rb") as stream:
                    digest.update(hashlib.file_digest(stream, "sha256").digest())
    except (OSError, RuntimeError, ValueError):
        return None
    return digest.hexdigest()


def bind_context(directory: Path, previous: str, requirement: str, trace: dict, sources: dict) -> str:
    manifest = {"run_id": directory.name, **trace, "documents": sources}
    (directory / "source.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf8")
    block = f"{BEGIN}\n{requirement.replace(BEGIN, '').replace(END, '')}\n{END}"
    before, marker, remainder = previous.partition(BEGIN)
    if marker:
        _, found, after = remainder.partition(END)
        if not found:
            raise ProjectValidationError("memory.md 缺少 DevFlow 结束标记，请核对项目约束")
        text = before + block + after
    else:
        text = previous + ("\n\n" if previous else "") + block + "\n"
    memory = directory.parents[1] / "memory.md"
    tmp = directory / "memory.tmp"
    tmp.write_text(text, encoding="utf8")
    tmp.replace(memory)
    (directory / "memory.md").write_text(text, encoding="utf8")
    return text


def seal_artifacts(directory: Path, trace: dict) -> dict:
    """Index the completed run by relative path and digest, including all retry attempts."""
    paths = [directory / name for name in (
        "metrics.json", "coverage.json", "source.json", "input.md", "memory.md", "plan.json", "events.jsonl", "report.md",
        "git_before.json", "git_after.json", "git_commit.json",
    )]
    for pattern in ("tasks/*/attempts.json", "tasks/*/preflight.json", "tasks/*/attempt-*/executor.log",
                    "tasks/*/attempt-*/verification.log", "tasks/*/attempt-*/reviewer.log"):
        paths.extend(directory.glob(pattern))

    files = {}
    for path in sorted(paths):
        if path.resolve() != path or not path.is_file():
            continue
        with path.open("rb") as stream:
            files[path.relative_to(directory).as_posix()] = hashlib.file_digest(stream, "sha256").hexdigest()
    manifest = {"run_id": directory.name, **trace, "sha256": files}
    with NamedTemporaryFile("w", dir=directory, encoding="utf-8", delete=False) as stream:
        json.dump(manifest, stream, ensure_ascii=False, indent=2)
    Path(stream.name).replace(directory / "artifacts.json")
    return manifest
