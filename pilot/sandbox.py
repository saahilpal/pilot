"""OS-level command sandboxing (macOS Seatbelt sandbox-exec, Linux bwrap, clean-env fallback)."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from pilot.security import build_clean_env


def detect_sandbox_backend() -> str | None:
    """Return the available OS sandbox backend ('sandbox-exec', 'bwrap', or None)."""
    if sys.platform == "darwin" and shutil.which("sandbox-exec"):
        return "sandbox-exec"
    if sys.platform.startswith("linux") and shutil.which("bwrap"):
        return "bwrap"
    return None


def _seatbelt_profile(resolved_root: Path, *, allow_network: bool) -> str:
    """Build a macOS Seatbelt profile allowing reads, restricting writes to project_root and /dev."""
    escaped_root = str(resolved_root).replace("\\", "\\\\").replace('"', '\\"')
    parts = [
        "(version 1)",
        "(allow default)",
        '(deny file-write* (subpath "/"))',
        f'(allow file-write* (subpath "{escaped_root}") (subpath "/dev"))',
    ]
    if not allow_network:
        parts.append("(deny network*)")
    return " ".join(parts)


def run_sandboxed(
    project_root: Path,
    cmd: list[str],
    *,
    allow_network: bool = False,
) -> dict[str, Any]:
    """Run a command inside an OS sandbox when available, with a secret-stripped environment."""
    if not cmd:
        raise ValueError("cmd must be non-empty")
    resolved_root = project_root.resolve()
    backend = detect_sandbox_backend()

    if backend == "sandbox-exec":
        profile = _seatbelt_profile(resolved_root, allow_network=allow_network)
        exec_cmd = ["sandbox-exec", "-p", profile, *cmd]
    elif backend == "bwrap":
        exec_cmd = [
            "bwrap",
            "--ro-bind",
            "/",
            "/",
            "--bind",
            str(resolved_root),
            str(resolved_root),
            "--dev",
            "/dev",
            "--proc",
            "/proc",
        ]
        if not allow_network:
            exec_cmd.append("--unshare-net")
        exec_cmd.extend(["--", *cmd])
    else:
        exec_cmd = list(cmd)

    proc = subprocess.run(
        exec_cmd,
        cwd=str(resolved_root),
        capture_output=True,
        text=True,
        env=build_clean_env(),
        check=False,
    )
    return {
        "ok": proc.returncode == 0,
        "returncode": proc.returncode,
        "backend": backend,
        "allow_network": allow_network,
        "stdout": proc.stdout,
        "stderr": proc.stderr,
    }


def handle_sandbox_command(
    root: Path,
    cmd: list[str],
    *,
    allow_network: bool,
    as_json: bool,
) -> int:
    """Execute `pilot sandbox` CLI subcommand and emit result."""
    from pilot.handlers import emit

    cmd_args = list(cmd[1:] if cmd and cmd[0] == "--" else cmd)
    if not cmd_args:
        emit(
            "sandbox",
            False,
            None,
            "No command specified after `pilot sandbox`",
            as_json=as_json,
        )
        return 1
    res = run_sandboxed(root, cmd_args, allow_network=allow_network)
    err = (
        None
        if res["ok"]
        else (res["stderr"].strip() or f"Exited with {res['returncode']}")
    )
    emit("sandbox", bool(res["ok"]), res, err, as_json=as_json)
    return 0 if res["ok"] else (int(res["returncode"]) or 1)
