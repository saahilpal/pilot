"""Project-wide AI slop detector and safe deterministic cleaner."""

from __future__ import annotations

import ast
import hashlib
import re
from pathlib import Path
from typing import Any

_IGNORE_DIRS = frozenset(
    {
        ".git",
        ".agent",
        ".agents",
        ".synap",
        "__pycache__",
        "node_modules",
        ".venv",
        "venv",
        "dist",
        "build",
    }
)
_TODO_RE = re.compile(r"^\s*(?:#|//|/\*)\s*(?:TODO|FIXME|XXX|HACK)\b")
_AI_FILLER_RE = re.compile(
    r"\b(delve into|in today's fast-paced|seamless synergy|game-changer|revolutionize|tapestry)\b",
    re.IGNORECASE,
)
_JS_PLACEHOLDER_RE = re.compile(r"//\s*\.\.\.\s*(existing code|rest of)", re.IGNORECASE)


def _iter_target_files(root: Path, paths: list[Path] | None = None) -> list[Path]:
    if paths is not None:
        return [p for p in paths if p.is_file()]
    files: list[Path] = []
    for p in sorted(root.rglob("*")):
        if any(part in _IGNORE_DIRS for part in p.parts):
            continue
        if p.is_file() and p.suffix.lower() in {
            ".py",
            ".js",
            ".ts",
            ".mjs",
            ".cjs",
            ".md",
        }:
            files.append(p)
    return files


def _unused_imports_py(tree: ast.AST, path: Path) -> list[tuple[str, int]]:
    if path.name == "__init__.py":
        return []
    imported: dict[str, int] = {}
    used: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                name = alias.asname or alias.name.split(".")[0]
                imported[name] = node.lineno
        elif isinstance(node, ast.ImportFrom):
            if node.module == "__future__":
                continue
            for alias in node.names:
                name = alias.asname or alias.name
                imported[name] = node.lineno
        elif isinstance(node, ast.Name):
            used.add(node.id)
    return [(name, ln) for name, ln in imported.items() if name not in used]


def _scan_python(path: Path, rel: str, src: str) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    try:
        tree = ast.parse(src, filename=str(path))
    except SyntaxError:
        return findings

    for name, ln in _unused_imports_py(tree, path):
        findings.append(
            {
                "file": rel,
                "line": ln,
                "kind": "unused_import",
                "detail": f"Unused import '{name}'",
            }
        )

    lines = src.splitlines()
    is_test_or_cli = (
        path.name == "cli.py" or "tests" in path.parts or path.name.startswith("test_")
    )
    if not is_test_or_cli:
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                body = node.body
                if (
                    body
                    and isinstance(body[0], ast.Expr)
                    and isinstance(body[0].value, ast.Constant)
                    and isinstance(body[0].value.value, str)
                ):
                    body = body[1:]
                if len(body) == 1:
                    stmt = body[0]
                    is_pass = isinstance(stmt, ast.Pass)
                    is_ellipsis = (
                        isinstance(stmt, ast.Expr)
                        and isinstance(stmt.value, ast.Constant)
                        and stmt.value.value is Ellipsis
                    )
                    if is_pass or is_ellipsis:
                        findings.append(
                            {
                                "file": rel,
                                "line": node.lineno,
                                "kind": "stub_function",
                                "detail": f"Stub function '{node.name}'",
                            }
                        )
            elif isinstance(node, ast.ExceptHandler):
                is_broad = node.type is None or (
                    isinstance(node.type, ast.Name)
                    and node.type.id in {"Exception", "BaseException"}
                )
                is_empty = len(node.body) == 1 and (
                    isinstance(node.body[0], ast.Pass)
                    or (
                        isinstance(node.body[0], ast.Expr)
                        and isinstance(node.body[0].value, ast.Constant)
                        and node.body[0].value.value is Ellipsis
                    )
                )
                if node.type is None or (is_broad and is_empty):
                    findings.append(
                        {
                            "file": rel,
                            "line": node.lineno,
                            "kind": "silent_except",
                            "detail": "Broad or silent except block",
                        }
                    )
            elif (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "print"
            ):
                detail = (
                    lines[node.lineno - 1].strip()
                    if 1 <= node.lineno <= len(lines)
                    else "print(...)"
                )
                findings.append(
                    {
                        "file": rel,
                        "line": node.lineno,
                        "kind": "debug_print",
                        "detail": detail,
                    }
                )

    for idx, line in enumerate(lines, start=1):
        if not is_test_or_cli and _TODO_RE.search(line):
            findings.append(
                {
                    "file": rel,
                    "line": idx,
                    "kind": "todo_marker",
                    "detail": line.strip(),
                }
            )
    return findings


def scan_ai_slop(root: Path, paths: list[Path] | None = None) -> list[dict[str, Any]]:
    """Scan project files for AI slop: unused imports, stubs, silent excepts, markers, filler."""
    root_res = root.resolve()
    findings: list[dict[str, Any]] = []
    for path in _iter_target_files(root_res, paths=paths):
        try:
            rel = path.resolve().relative_to(root_res).as_posix()
        except ValueError:
            rel = path.name
        src = path.read_text(encoding="utf-8", errors="replace")
        ext = path.suffix.lower()

        if ext == ".py":
            findings.extend(_scan_python(path, rel, src))
        elif ext in {".js", ".ts", ".mjs", ".cjs"}:
            for idx, line in enumerate(src.splitlines(), start=1):
                if _TODO_RE.search(line):
                    findings.append(
                        {
                            "file": rel,
                            "line": idx,
                            "kind": "todo_marker",
                            "detail": line.strip(),
                        }
                    )
                if "console.log(" in line:
                    findings.append(
                        {
                            "file": rel,
                            "line": idx,
                            "kind": "debug_print",
                            "detail": line.strip(),
                        }
                    )
                if _JS_PLACEHOLDER_RE.search(line):
                    findings.append(
                        {
                            "file": rel,
                            "line": idx,
                            "kind": "placeholder_comment",
                            "detail": line.strip(),
                        }
                    )
        elif ext == ".md":
            if path.name == "SKILL.md" and "deslop" in path.parts:
                continue
            for idx, line in enumerate(src.splitlines(), start=1):
                m = _AI_FILLER_RE.search(line)
                if m:
                    findings.append(
                        {
                            "file": rel,
                            "line": idx,
                            "kind": "ai_filler_prose",
                            "detail": m.group(0),
                        }
                    )

    if paths is None:
        seen_bodies: dict[str, tuple[str, int, str]] = {}
        for path in _iter_target_files(root_res, paths=None):
            if (
                path.suffix.lower() != ".py"
                or "tests" in path.parts
                or path.name.startswith("test_")
            ):
                continue
            try:
                rel = path.resolve().relative_to(root_res).as_posix()
                tree = ast.parse(
                    path.read_text(encoding="utf-8", errors="replace"),
                    filename=str(path),
                )
            except (SyntaxError, ValueError):
                continue
            for node in ast.walk(tree):
                if (
                    isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and len(node.body) >= 2
                ):
                    body_dump = "".join(
                        ast.dump(s, include_attributes=False) for s in node.body
                    )
                    digest = hashlib.sha256(body_dump.encode("utf-8")).hexdigest()[:16]
                    if digest in seen_bodies:
                        first_rel, first_ln, first_name = seen_bodies[digest]
                        findings.append(
                            {
                                "file": rel,
                                "line": node.lineno,
                                "kind": "duplicate_function",
                                "detail": f"'{node.name}' duplicates '{first_name}' at {first_rel}:{first_ln}",
                            }
                        )
                    else:
                        seen_bodies[digest] = (rel, node.lineno, node.name)
    return findings


def remove_ai_slop_in_file(path: Path) -> dict[str, Any]:
    """Safely remove unambiguous AI slop (unused single-line imports, trailing spaces)."""
    if not path.is_file():
        raise FileNotFoundError(f"File not found: {path}")
    orig = path.read_text(encoding="utf-8")
    lines = orig.splitlines()
    removed_imports: list[str] = []

    if path.suffix.lower() == ".py" and path.name != "__init__.py":
        tree = ast.parse(orig, filename=str(path))
        unused = {ln: name for name, ln in _unused_imports_py(tree, path)}
        new_lines: list[str] = []
        for idx, line in enumerate(lines, start=1):
            if idx in unused:
                uname = re.escape(unused[idx])
                if re.match(rf"^\s*import\s+{uname}\s*$", line) or re.match(
                    rf"^\s*from\s+\S+\s+import\s+{uname}\s*$", line
                ):
                    removed_imports.append(unused[idx])
                    continue
            new_lines.append(line.rstrip())
        lines = new_lines
    else:
        lines = [ln.rstrip() for ln in lines]

    cleaned = "\n".join(lines).rstrip() + "\n"
    if path.suffix.lower() == ".py":
        ast.parse(cleaned, filename=str(path))

    changed = cleaned != orig
    if changed:
        path.write_text(cleaned, encoding="utf-8", newline="\n")
    return {"path": str(path), "changed": changed, "removed_imports": removed_imports}
