"""Base adapter contract and normalized HookEvent."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

_WRITE_TOOLS = frozenset(
    {
        "write_file",
        "write_to_file",
        "edit_file",
        "delete_file",
        "move_file",
        "replace_file_content",
        "multi_replace_file_content",
        "Write",
        "Edit",
        "MultiEdit",
        "NotebookEdit",
        "notebook_edit",
        "apply_patch",
    }
)


@dataclass(frozen=True)
class HookEvent:
    app: str
    lifecycle: str
    agent_name: str
    tool_name: str
    target_paths: list[str] = field(default_factory=list)
    command: str = ""
    is_write: bool = False
    raw: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "app": self.app,
            "lifecycle": self.lifecycle,
            "agent_name": self.agent_name,
            "tool_name": self.tool_name,
            "target_paths": self.target_paths,
            "command": self.command,
            "is_write": self.is_write,
        }


def is_write_tool(tool_name: str) -> bool:
    return tool_name in _WRITE_TOOLS


def hook_runner_prefix(python_cmd: str) -> str:
    """Return 'pilot' when bare CLI runner is requested, else '<python_cmd> -m pilot.cli'."""
    if python_cmd.strip() == "pilot":
        return "pilot"
    return f"{python_cmd} -m pilot.cli"


class AppAdapter(ABC):
    name: str = "base"

    @abstractmethod
    def detect(self, home_dir: Path, project_root: Path) -> bool:
        raise NotImplementedError

    @abstractmethod
    def normalize_hook(self, payload: dict[str, Any]) -> HookEvent:
        raise NotImplementedError

    @abstractmethod
    def build_config_files(
        self, python_cmd: str, project_root: Path
    ) -> dict[Path, str]:
        """Return {relative_or_target_path: file_content} to copy during install."""
        raise NotImplementedError


def get_adapter(app_name: str) -> AppAdapter:
    from pilot.adapters.agy import AgyAdapter
    from pilot.adapters.claude import ClaudeAdapter
    from pilot.adapters.codex import CodexAdapter
    from pilot.adapters.generic import GenericAdapter

    registry: dict[str, AppAdapter] = {
        "claude": ClaudeAdapter(),
        "codex": CodexAdapter(),
        "agy": AgyAdapter(),
        "generic": GenericAdapter(),
    }
    key = app_name.lower()
    if key not in registry:
        raise ValueError(f"Unsupported app adapter: {app_name}")
    return registry[key]
