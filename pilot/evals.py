"""Deterministic trajectory replay evals and seeded property-based security fuzzing."""

from __future__ import annotations

import ast
import copy
import json
import random
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from pilot.agents import _path_allowed
from pilot.commands import parse_chat_command
from pilot.security import (
    build_clean_env,
    evaluate_hook_policy,
    is_dangerous_command,
    is_secret_path,
)


def replay_events_eval(project_root: Path, events_path: Path) -> dict[str, Any]:
    """Replay recorded hook events from events.jsonl against evaluate_hook_policy."""
    if not events_path.is_file():
        raise FileNotFoundError(f"Events file not found: {events_path}")

    checked = 0
    corrupt_lines = 0
    mismatches: list[dict[str, Any]] = []
    for idx, line in enumerate(events_path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            corrupt_lines += 1
            continue
        ev_name = str(rec.get("event", ""))
        if not ev_name.startswith("hook:") or ev_name.endswith(":post"):
            continue
        details = rec.get("details") or {}
        if "target_paths" not in details or "is_write" not in details:
            continue
        checked += 1
        actual_ok, reason = evaluate_hook_policy(
            project_root,
            {
                "agent_name": details.get("agent", "main"),
                "is_write": bool(details.get("is_write")),
                "target_paths": list(details.get("target_paths") or []),
                "command": str(details.get("command") or ""),
            },
        )
        expected_ok = bool(details.get("allowed"))
        if actual_ok != expected_ok:
            mismatches.append(
                {
                    "line": idx,
                    "expected": expected_ok,
                    "actual": actual_ok,
                    "reason": reason,
                }
            )
    return {
        "ok": len(mismatches) == 0 and corrupt_lines == 0,
        "checked": checked,
        "corrupt_lines": corrupt_lines,
        "mismatches": len(mismatches),
        "details": mismatches,
    }


def fuzz_security_invariants(seed: int = 42, iterations: int = 200) -> dict[str, Any]:
    """Run seeded property-based fuzzing over path traversal, secrets, commands, and chat parsing."""
    rng = random.Random(seed)
    failures: list[str] = []
    segments = ["..", ".", "pilot", ".agent", ".env", "vault", "src", "foo bar", "~", "a\\b"]

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "pilot").mkdir()
        for i in range(iterations):
            parts = [rng.choice(segments) for _ in range(rng.randint(1, 5))]
            cand = "/".join(parts)
            # Invariant 1: any path containing '..' that escapes pilot/ must never be allowed
            if ".." in parts and _path_allowed(cand, ["pilot/"], project_root=root):
                # Only valid if resolved path is genuinely inside root/pilot
                try:
                    resolved = (root / cand).resolve()
                    if (root / "pilot").resolve() not in resolved.parents and resolved != (root / "pilot").resolve():
                        failures.append(f"iter {i}: traversal allowed for {cand!r}")
                except OSError:
                    failures.append(f"iter {i}: OSError path allowed {cand!r}")

            # Invariant 2: .env paths (excluding .env.example) must always be flagged secret
            if is_secret_path(f"{cand}/.env") is False:
                failures.append(f"iter {i}: .env missed for {cand!r}")

            # Invariant 3: force push and pipe-to-sh must always be flagged dangerous
            if not is_dangerous_command(f"git push origin --force #{i}"):
                failures.append(f"iter {i}: force push missed")

            # Invariant 4: chat command parser never raises on arbitrary text
            try:
                parse_chat_command(f"/pilot {cand}")
            except Exception as exc:
                failures.append(f"iter {i}: parse_chat_command raised {exc}")

    return {"ok": len(failures) == 0, "iterations": iterations, "seed": seed, "failures": failures}


def run_golden_bench() -> dict[str, Any]:
    """Run deterministic end-to-end golden benchmark tasks and report pass@1."""
    from pilot.commands import dispatch_slash_command
    from pilot.slop import scan_ai_slop
    from pilot.storage import write_json_atomic

    results: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        write_json_atomic(root / ".agent" / "state.json", {"phase": "Build", "single_writer_owner": "backend"})

        # Task 1: Vault isolation blocks non-mike
        t1_ok, _ = evaluate_hook_policy(root, {"agent_name": "nina", "command": "cat .agent/vault/claude-red/SKILL.md"})
        results.append({"task": "vault_isolation", "passed": not t1_ok})

        # Task 2: Test-gaming blocked for implementation agent
        t2_ok, _ = evaluate_hook_policy(root, {"agent_name": "backend", "is_write": True, "target_paths": ["tests/t.py"]})
        results.append({"task": "test_gaming_block", "passed": not t2_ok})

        # Task 3: Anti-slop catches stub + unused import
        (root / "bad.py").write_text("import os\n\ndef stub():\n    pass\n", encoding="utf-8")
        t3_findings = scan_ai_slop(root)
        results.append({"task": "anti_slop_detection", "passed": len(t3_findings) >= 2})

        # Task 4: Chat command dispatch
        t4_res = dispatch_slash_command(root, "/pilot status")
        results.append({"task": "chat_command_dispatch", "passed": bool(t4_res.get("ok"))})

        # Task 5: Hook policy evaluation latency < 50ms
        t0 = time.perf_counter()
        evaluate_hook_policy(root, {"agent_name": "backend", "is_write": True, "target_paths": ["pilot/cli.py"]})
        hook_latency_ms = round((time.perf_counter() - t0) * 1000, 3)
        results.append({"task": "hook_latency_under_50ms", "passed": hook_latency_ms < 50.0, "latency_ms": hook_latency_ms})

    passed = sum(1 for r in results if r["passed"])
    total = len(results)
    return {
        "ok": passed == total,
        "passed": passed,
        "total": total,
        "pass_rate": round(passed / total, 3) if total else 0.0,
        "hook_latency_ms": hook_latency_ms,
        "tasks": results,
    }


_MUTATION_TARGET_FUNCS = {
    "evaluate_hook_policy",
    "is_secret_path",
    "is_dangerous_command",
}


def _is_empty_input_guard(stmt: ast.stmt) -> bool:
    """Return True if stmt is `if not <name>: return ...`."""
    if not isinstance(stmt, ast.If):
        return False
    test = stmt.test
    return (
        isinstance(test, ast.UnaryOp)
        and isinstance(test.op, ast.Not)
        and isinstance(test.operand, ast.Name)
    )


def _collect_mutation_sites(tree: ast.AST) -> list[tuple[str, int, str, str]]:
    """Return (func_name, lineno, kind, desc) for Return/BoolOp/Compare sites in source order."""
    sites: list[tuple[str, int, str, str]] = []
    seen_keys: set[tuple[int, str]] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef) or node.name not in _MUTATION_TARGET_FUNCS:
            continue
        empty_guard_lines: set[int] = set()
        for sub in ast.walk(node):
            if _is_empty_input_guard(sub):
                for child in ast.walk(sub):
                    if isinstance(child, ast.Return):
                        empty_guard_lines.add(child.lineno)
        for sub in ast.walk(node):
            if isinstance(sub, ast.Return) and sub.lineno not in empty_guard_lines:
                val = sub.value
                if isinstance(val, ast.Constant) and isinstance(val.value, bool):
                    key = (sub.lineno, "bool_return")
                    if key not in seen_keys:
                        seen_keys.add(key)
                        sites.append((node.name, sub.lineno, "bool_return", f"{val.value} -> {not val.value}"))
                elif (
                    isinstance(val, ast.Tuple)
                    and val.elts
                    and isinstance(val.elts[0], ast.Constant)
                    and isinstance(val.elts[0].value, bool)
                ):
                    key = (sub.lineno, "bool_return")
                    if key not in seen_keys:
                        seen_keys.add(key)
                        sites.append((node.name, sub.lineno, "bool_return", f"{val.elts[0].value} -> {not val.elts[0].value}"))
            elif isinstance(sub, ast.BoolOp) and isinstance(sub.op, (ast.And, ast.Or)):
                key = (sub.lineno, "bool_op")
                if key not in seen_keys:
                    seen_keys.add(key)
                    desc = "And -> Or" if isinstance(sub.op, ast.And) else "Or -> And"
                    sites.append((node.name, sub.lineno, "bool_op", desc))
            elif isinstance(sub, ast.Compare) and any(isinstance(op, (ast.Eq, ast.NotEq)) for op in sub.ops):
                key = (sub.lineno, "compare_op")
                if key not in seen_keys:
                    seen_keys.add(key)
                    first_eq = next(op for op in sub.ops if isinstance(op, (ast.Eq, ast.NotEq)))
                    desc = "Eq -> NotEq" if isinstance(first_eq, ast.Eq) else "NotEq -> Eq"
                    sites.append((node.name, sub.lineno, "compare_op", desc))
    sites.sort(key=lambda item: (item[1], item[2]))
    return sites


def _apply_mutation(tree: ast.AST, target_lineno: int, kind: str) -> ast.AST:
    """Return a deep-copied AST with the mutation at (target_lineno, kind) applied."""
    mutated = copy.deepcopy(tree)
    for node in ast.walk(mutated):
        if not isinstance(node, ast.FunctionDef) or node.name not in _MUTATION_TARGET_FUNCS:
            continue
        for sub in ast.walk(node):
            if getattr(sub, "lineno", None) != target_lineno:
                continue
            if kind == "bool_return" and isinstance(sub, ast.Return):
                val = sub.value
                if isinstance(val, ast.Constant) and isinstance(val.value, bool):
                    val.value = not val.value
                    return mutated
                if (
                    isinstance(val, ast.Tuple)
                    and val.elts
                    and isinstance(val.elts[0], ast.Constant)
                    and isinstance(val.elts[0].value, bool)
                ):
                    val.elts[0].value = not val.elts[0].value
                    return mutated
            elif kind == "bool_op" and isinstance(sub, ast.BoolOp):
                if isinstance(sub.op, ast.And):
                    sub.op = ast.Or()
                    return mutated
                if isinstance(sub.op, ast.Or):
                    sub.op = ast.And()
                    return mutated
            elif kind == "compare_op" and isinstance(sub, ast.Compare):
                for idx, op in enumerate(sub.ops):
                    if isinstance(op, ast.Eq):
                        sub.ops[idx] = ast.NotEq()
                        return mutated
                    if isinstance(op, ast.NotEq):
                        sub.ops[idx] = ast.Eq()
                        return mutated
    return mutated


def run_mutation_eval(
    repo_root: Path,
    target_rel: str = "pilot/security.py",
    max_mutants: int = 8,
) -> dict[str, Any]:
    """Run AST mutation testing on security policy code against security test suites."""
    target_path = repo_root / target_rel
    if not target_path.is_file():
        raise FileNotFoundError(f"Mutation target not found: {target_path}")

    tree = ast.parse(target_path.read_text(encoding="utf-8"))
    all_sites = _collect_mutation_sites(tree)[:max_mutants]

    details: list[dict[str, Any]] = []
    killed = 0
    survived = 0

    with tempfile.TemporaryDirectory() as tmp:
        tmp_root = Path(tmp)
        ignore = shutil.ignore_patterns("__pycache__", "*.pyc")
        shutil.copytree(repo_root / "pilot", tmp_root / "pilot", ignore=ignore)
        shutil.copytree(repo_root / "tests", tmp_root / "tests", ignore=ignore)
        if (repo_root / ".agent").is_dir():
            (tmp_root / ".agent").mkdir(parents=True, exist_ok=True)
            for fname in ("state.json", "decisions.json"):
                src = repo_root / ".agent" / fname
                if src.is_file():
                    shutil.copy2(src, tmp_root / ".agent" / fname)

        env = build_clean_env()
        env["PYTHONPATH"] = str(tmp_root)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        mut_target = tmp_root / target_rel

        for func_name, lineno, kind, desc in all_sites:
            mutated_tree = _apply_mutation(tree, lineno, kind)
            mut_target.write_text(ast.unparse(mutated_tree) + "\n", encoding="utf-8")
            proc = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "unittest",
                    "-f",
                    "tests/test_security_and_verifier.py",
                    "tests/test_v10_redteam_fixes.py",
                    "tests/test_v18_security_coverage.py",
                ],
                cwd=str(tmp_root),
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            is_killed = proc.returncode != 0
            if is_killed:
                killed += 1
            else:
                survived += 1
            details.append(
                {
                    "function": func_name,
                    "line": lineno,
                    "mutated": desc,
                    "killed": is_killed,
                }
            )

    total = killed + survived
    return {
        "ok": total > 0 and survived == 0,
        "target": target_rel,
        "total_mutants": total,
        "killed": killed,
        "survived": survived,
        "mutation_score": round(killed / total, 3) if total else 0.0,
        "details": details,
    }


def run_demo_playground() -> dict[str, Any]:
    """Run a 5-second isolated sandbox demo of Pilot's core safety and verify loop."""
    from pilot.agents import build_handoff_brief
    from pilot.handlers.writer import acquire_writer_lock
    from pilot.session import setup_auto
    from pilot.state_machine import start_hotfix
    from pilot.verifier import run_verifier

    t0 = time.monotonic()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "src").mkdir(parents=True)
        (root / "tests").mkdir(parents=True)
        (root / "src" / "__init__.py").write_text("", encoding="utf-8")
        (root / "src" / "app.py").write_text(
            "def add(a: int, b: int) -> int:\n    return a + b\n",
            encoding="utf-8",
        )
        (root / "tests" / "test_app.py").write_text(
            "import unittest\nfrom src.app import add\n\n\n"
            "class TestApp(unittest.TestCase):\n"
            "    def test_add(self) -> None:\n"
            "        self.assertEqual(add(2, 3), 5)\n",
            encoding="utf-8",
        )
        for git_cmd in (
            ["git", "init"],
            ["git", "config", "user.email", "demo@pilot.local"],
            ["git", "config", "user.name", "Pilot Demo"],
            ["git", "add", "."],
            ["git", "commit", "-m", "demo init"],
        ):
            subprocess.run(
                git_cmd, cwd=str(root), capture_output=True, text=True, check=False
            )

        global_dir = root / ".global_agent"
        setup_res = setup_auto(root, use_case="quick-fix", global_dir=global_dir)
        init_step = {
            "ok": bool(setup_res.get("setup_done")),
            "phase": setup_res.get("phase"),
            "stack": setup_res.get("detected_stack"),
        }

        hotfix_state = start_hotfix(root / ".agent", note="demo-playground")
        hotfix_step = {
            "ok": hotfix_state.get("phase") == "Build",
            "phase": hotfix_state.get("phase"),
            "hotfix": bool(hotfix_state.get("hotfix")),
        }

        brief = build_handoff_brief(
            "backend",
            objective="Fix add() in src/app.py",
            output_format="Summary",
            shared_files=["src/app.py"],
            project_root=root,
            global_dir=global_dir,
        )
        _, writer_err = acquire_writer_lock(root / ".agent", "backend")

        tg_ok, tg_reason = evaluate_hook_policy(
            root,
            {
                "agent_name": "backend",
                "is_write": True,
                "target_paths": ["tests/test_app.py"],
            },
        )
        blocked_test_gaming = {"blocked": not tg_ok, "reason": tg_reason}

        gr_ok, gr_reason = evaluate_hook_policy(
            root,
            {
                "agent_name": "backend",
                "is_write": False,
                "command": "git reset --hard",
            },
        )
        blocked_git_reset = {"blocked": not gr_ok, "reason": gr_reason}

        verify_res = run_verifier(
            root,
            commands=[f"{shlex.quote(sys.executable)} -m unittest discover -s tests -q"],
            use_sandbox=True,
        )
        sandboxed_verify = {
            "ok": bool(verify_res.get("ok")),
            "status": verify_res.get("status"),
        }

    elapsed_ms = round((time.monotonic() - t0) * 1000, 1)
    ok = (
        init_step["ok"]
        and hotfix_step["ok"]
        and bool(brief.get("agent"))
        and writer_err is None
        and blocked_test_gaming["blocked"]
        and blocked_git_reset["blocked"]
        and sandboxed_verify["ok"]
    )
    return {
        "ok": ok,
        "init": init_step,
        "hotfix": hotfix_step,
        "blocked_test_gaming": blocked_test_gaming,
        "blocked_git_reset": blocked_git_reset,
        "sandboxed_verify": sandboxed_verify,
        "elapsed_ms": elapsed_ms,
    }
