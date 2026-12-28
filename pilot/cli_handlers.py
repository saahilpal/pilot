"""Thin re-export facade for Pilot CLI handlers (`pilot.handlers`)."""

from __future__ import annotations

from pilot import handlers as _handlers

_handle_eval = _handlers._handle_eval
_handle_hook = _handlers._handle_hook
_handle_memory = _handlers._handle_memory
_handle_skills = _handlers._handle_skills
_handle_slop = _handlers._handle_slop
_run_install = _handlers._run_install
auto_checkpoint = _handlers.auto_checkpoint
default_skill_dirs = _handlers.default_skill_dirs
dispatch_secondary_command = _handlers.dispatch_secondary_command
emit = _handlers.emit
handle_writer = _handlers.handle_writer
run_doctor = _handlers.run_doctor

__all__ = [
    "_handle_eval",
    "_handle_hook",
    "_handle_memory",
    "_handle_skills",
    "_handle_slop",
    "_run_install",
    "auto_checkpoint",
    "default_skill_dirs",
    "dispatch_secondary_command",
    "emit",
    "handle_writer",
    "run_doctor",
]
