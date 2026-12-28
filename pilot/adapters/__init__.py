"""Host-app adapters for Claude Code, Codex CLI, and agy."""

from pilot.adapters.agy import AgyAdapter
from pilot.adapters.base import AppAdapter, HookEvent, get_adapter
from pilot.adapters.claude import ClaudeAdapter
from pilot.adapters.codex import CodexAdapter
from pilot.adapters.generic import GenericAdapter

__all__ = [
    "AgyAdapter",
    "AppAdapter",
    "ClaudeAdapter",
    "CodexAdapter",
    "GenericAdapter",
    "HookEvent",
    "get_adapter",
]
