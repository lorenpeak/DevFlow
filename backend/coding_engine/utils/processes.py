"""Cross-platform process-tree timeouts for the actual tools, never the orchestrator."""
import os
from pathlib import Path
import signal
import subprocess


def stop_tree(process: subprocess.Popen) -> None:
    if process.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run([str(Path(os.environ["SystemRoot"]) / "System32/taskkill.exe"),
                            "/T", "/F", "/PID", str(process.pid)],
                           capture_output=True, check=True, timeout=5)
        else:
            os.killpg(process.pid, signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        process.kill()
