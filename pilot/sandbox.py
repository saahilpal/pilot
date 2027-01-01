"""OS-level command sandboxing (macOS Seatbelt sandbox-exec, Linux bwrap, clean-env fallback)."""

from __future__ import annotations

import os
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
    """Build a macOS Seatbelt profile allowing reads except sensitive dotdirs, restricting writes to project_root."""
    escaped_root = str(resolved_root).replace("\\", "\\\\").replace('"', '\\"')
    escaped_hooks = (
        str(resolved_root / ".git" / "hooks").replace("\\", "\\\\").replace('"', '\\"')
    )
    home = Path.home().resolve()
    sensitive_reads = " ".join(
        f'(subpath "{str(home / d).replace(chr(92), chr(92) * 2).replace(chr(34), chr(92) + chr(34))}")'
        for d in (
            ".ssh",
            ".aws",
            ".gnupg",
            ".kube",
            ".docker",
            ".npmrc",
            ".pypirc",
            ".git-credentials",
        )
    )
    parts = [
        "(version 1)",
        "(allow default)",
        '(deny file-write* (subpath "/"))',
        f'(allow file-write* (subpath "{escaped_root}") (subpath "/dev"))',
        f'(deny file-write* (subpath "{escaped_hooks}"))',
        f"(deny file-read* {sensitive_reads})",
    ]
    if not allow_network:
        parts.append("(deny network*)")
    return " ".join(parts)


def run_sandboxed(
    project_root: Path,
    cmd: list[str],
    *,
    allow_network: bool = False,
    require_sandbox: bool = False,
) -> dict[str, Any]:
    """Run a command inside an OS sandbox when available, with a secret-stripped environment."""
    if not cmd:
        raise ValueError("cmd must be non-empty")
    resolved_root = project_root.resolve()
    backend = detect_sandbox_backend()
    if require_sandbox and backend is None:
        raise RuntimeError("No OS sandbox backend available.")

    already_sandboxed = (
        not require_sandbox
        and backend is not None
        and os.environ.get("PILOT_SANDBOXED") in ("1", backend)
    )
    child_env = build_clean_env()

    if already_sandboxed:
        exec_cmd = list(cmd)
    elif backend == "sandbox-exec":
        profile = _seatbelt_profile(resolved_root, allow_network=allow_network)
        exec_cmd = ["sandbox-exec", "-p", profile, *cmd]
        child_env["PILOT_SANDBOXED"] = backend
    elif backend == "bwrap":
        exec_cmd = [
            "bwrap",
            "--ro-bind",
            "/",
            "/",
            "--bind",
            str(resolved_root),
            str(resolved_root),
        ]
        hooks_dir = resolved_root / ".git" / "hooks"
        if hooks_dir.exists():
            exec_cmd.extend(["--ro-bind", str(hooks_dir), str(hooks_dir)])
        exec_cmd.extend(
            [
                "--dev",
                "/dev",
                "--proc",
                "/proc",
            ]
        )
        if not allow_network:
            exec_cmd.append("--unshare-net")
        exec_cmd.extend(["--", *cmd])
        child_env["PILOT_SANDBOXED"] = backend
    else:
        exec_cmd = list(cmd)

    proc = subprocess.run(
        exec_cmd,
        cwd=str(resolved_root),
        capture_output=True,
        text=True,
        env=child_env,
        check=False,
    )
    result: dict[str, Any] = {
        "ok": proc.returncode == 0,
        "returncode": proc.returncode,
        "backend": backend,
        "sandboxed": backend is not None,
        "allow_network": allow_network,
        "stdout": proc.stdout,
        "stderr": proc.stderr,
    }
    if backend is None:
        result["warning"] = (
            "No OS sandbox backend detected; running with clean env only."
        )
    return result


def handle_sandbox_command(
    root: Path,
    cmd: list[str],
    *,
    allow_network: bool,
    require_sandbox: bool = False,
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
    try:
        res = run_sandboxed(
            root,
            cmd_args,
            allow_network=allow_network,
            require_sandbox=require_sandbox,
        )
    except RuntimeError as exc:
        emit("sandbox", False, None, str(exc), as_json=as_json)
        return 1
    err = (
        None
        if res["ok"]
        else (res["stderr"].strip() or f"Exited with {res['returncode']}")
    )
    emit("sandbox", bool(res["ok"]), res, err, as_json=as_json)
    return 0 if res["ok"] else (int(res["returncode"]) or 1)
