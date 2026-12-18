"""Read-only project checks. No package installation, project scripts or model calls."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import socket

from coding_engine.core.config import settings


def read_package(target: Path) -> dict:
    path = target / "package.json"
    if not path.is_file() or path.resolve() != path or path.stat().st_size > 2_000_000:
        return {}
    try:
        data = json.loads(path.read_text("utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def registry_accessible() -> bool:
    # Only the public registry, with no data or credentials from the project.
    try:
        with socket.create_connection(("registry.npmjs.org", 443), timeout=2):
            return True
    except OSError:
        return False


def inspect_environment(target: Path, executor: str | None, commands: list[str], *,
                        probe_network: bool = False) -> dict:
    checks = []

    def add(code: str, status: str, text: str) -> None:
        checks.append({"code": code, "status": status, "message": text})

    def tool(name: str, command: str) -> None:
        ok = bool(shutil.which(command))
        add(name, "ok" if ok else "error", f"{name} 可用" if ok else f"未找到 {name}，请检查后端 PATH。")

    if executor:
        tool(executor, settings.codex_command if executor == "codex" else settings.claude_command)
    from coding_engine.services.project import working_dir
    target = working_dir(target, "npm")
    package = read_package(target)
    if (target / "package.json").exists() and not package:
        add("manifest", "error", "无法解析项目 package.json，请检查文件内容和路径。")
    node = bool(package) or any(c.startswith(("npm ", "node ", "pnpm ")) for c in commands)
    if node:
        tool("node", "node")
        if package or any(c.startswith("npm ") for c in commands):
            tool("npm", "npm")
        if any(c.startswith("pnpm ") for c in commands):
            tool("pnpm", "pnpm")
        expected = set()
        for name in ("dependencies", "devDependencies"):
            deps = package.get(name)
            if isinstance(deps, dict):
                expected.update(k for k in deps if isinstance(k, str) and not any(
                    part in ("", ".", "..") for part in k.split("/")) and not set(k) & set("\\:"))
        modules = target / "node_modules"
        missing = sorted(k for k in expected if not (modules / k / "package.json").is_file())
        if "typescript" in expected and not (modules / ".bin" / ("tsc.cmd" if os.name == "nt" else "tsc")).is_file():
            missing.append("tsc")
        if missing:
            # Hoisted dependencies, linked packages and alternative package managers
            # need not have a conventional root node_modules layout.
            other_layout = package.get("workspaces") or any(
                (target / f).is_file() for f in ("pnpm-lock.yaml", "yarn.lock", ".pnp.cjs", "bun.lock")
            )
            if other_layout:
                add("dependencies", "warning", f"根目录未找到 {', '.join(missing[:5])}，请核对工作区依赖布局。")
            else:
                cmd = "npm ci --include=dev" if (target / "package-lock.json").is_file() else "npm install --include=dev"
                add("dependencies", "error", f"缺少 {', '.join(missing[:5])} 等依赖。请在可信目录执行 {cmd}，然后复验。")
        elif expected:
            add("dependencies", "ok", f"已找到 {len(expected)} 项直接依赖")
        elif not package:
            add("dependencies", "warning", "项目尚未生成，骨架完成后会再检查依赖。")
        if probe_network and (missing or not package):
            ok = registry_accessible()
            add("network", "ok" if ok else "warning",
                "本机可连接 npm 公共源，执行器沙箱权限可能不同。" if ok else
                "本机未连通 npm 公共源，请核对可用镜像或离线缓存。")
        elif expected and not missing:
            add("network", "ok", "已有本地依赖，跳过联网探测")
    for name in ("cargo", "go", "pytest", "python", "python3"):
        if any(c.split()[:1] == [name] for c in commands):
            tool(name, "python" if name == "python3" and os.name == "nt" else name)
    return {"ready": not any(c["status"] == "error" for c in checks), "checks": checks}
