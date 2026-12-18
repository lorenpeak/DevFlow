"""Select standard commands and working directories without accepting shell fragments."""
import re
from pathlib import Path

MANIFESTS = {
    "npm": ("package.json",),
    "python": ("pyproject.toml", "requirements.txt", "pytest.ini", "setup.py"),
    "go": ("go.mod",),
    "cargo": ("Cargo.toml",),
}
COMMANDS = {"npm": "npm run build", "python": "python3 -m pytest", "go": "go test ./...", "cargo": "cargo test"}


def working_dir(root: Path, command: str) -> Path:
    language = command.split()[0] if command.strip() else ""
    language = {"node": "npm", "pnpm": "npm", "python3": "python", "pytest": "python"}.get(language, language)
    folder = "frontend" if language == "npm" else "backend"
    child = root / folder
    if child.resolve() == root.resolve() / folder and any((child / f).is_file() for f in MANIFESTS.get(language, ())):
        return child
    return root


def mentions(text: str, pattern: str) -> bool:
    return bool(re.search(r"(?<![a-z0-9_])(?:" + pattern + r")(?![a-z0-9_])", text, re.I))


def commands_for(text: str, root: Path | None, npm: bool) -> list[str]:
    detected = {"npm": npm, "python": mentions(text, "python3?|fastapi|django|flask|pytest"),
                "go": mentions(text, "go|golang|gin"), "cargo": mentions(text, "rust|cargo")}
    found = [key for key, files in MANIFESTS.items()
             if root and any((working_dir(root, COMMANDS[key]) / f).is_file() for f in files)]
    stacks = found or [k for k, v in detected.items() if v]
    if not stacks and mentions(text, "java|spring|maven|gradle"):
        return []  # No approved Java test command yet.
    return [COMMANDS[k] for k in stacks or ["python"]]
