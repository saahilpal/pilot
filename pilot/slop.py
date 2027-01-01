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


def _is_abstractmethod(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    for dec in node.decorator_list:
        if isinstance(dec, ast.Name) and dec.id == "abstractmethod":
            return True
        if isinstance(dec, ast.Attribute) and dec.attr == "abstractmethod":
            return True
    return False


def _is_empty_or_none_stmt(stmt: ast.stmt) -> bool:
    if isinstance(stmt, ast.Pass):
        return True
    if (
        isinstance(stmt, ast.Expr)
        and isinstance(stmt.value, ast.Constant)
        and stmt.value.value is Ellipsis
    ):
        return True
    if isinstance(stmt, ast.Return) and (
        stmt.value is None
        or (isinstance(stmt.value, ast.Constant) and stmt.value.value is None)
    ):
        return True
    return False


def _is_not_implemented_raise(stmt: ast.stmt) -> bool:
    if not isinstance(stmt, ast.Raise) or stmt.exc is None:
        return False
    exc = stmt.exc
    if isinstance(exc, ast.Name) and exc.id == "NotImplementedError":
        return True
    if (
        isinstance(exc, ast.Call)
        and isinstance(exc.func, ast.Name)
        and exc.func.id == "NotImplementedError"
    ):
        return True
    return False


def _is_broad_except(node: ast.ExceptHandler) -> bool:
    if node.type is None:
        return True
    if isinstance(node.type, ast.Name):
        return node.type.id in {"Exception", "BaseException"}
    if isinstance(node.type, ast.Tuple):
        return any(
            isinstance(elt, ast.Name) and elt.id in {"Exception", "BaseException"}
            for elt in node.type.elts
        )
    return False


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
                if _is_abstractmethod(node):
                    continue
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
                    if _is_empty_or_none_stmt(stmt) or _is_not_implemented_raise(stmt):
                        findings.append(
                            {
                                "file": rel,
                                "line": node.lineno,
                                "kind": "stub_function",
                                "detail": f"Stub function '{node.name}'",
                            }
                        )
            elif isinstance(node, ast.ExceptHandler):
                is_broad = _is_broad_except(node)
                is_empty = len(node.body) == 1 and _is_empty_or_none_stmt(node.body[0])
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


def _has_unjustified_skip(decorators: list[ast.expr]) -> bool:
    for dec in decorators:
        if isinstance(dec, ast.Attribute) and dec.attr == "skip":
            return True
        if isinstance(dec, ast.Name) and dec.id == "skip":
            return True
        if isinstance(dec, ast.Call):
            is_skip = (
                isinstance(dec.func, ast.Attribute) and dec.func.attr == "skip"
            ) or (isinstance(dec.func, ast.Name) and dec.func.id == "skip")
            if is_skip:
                has_reason = any(
                    isinstance(arg, ast.Constant)
                    and isinstance(arg.value, str)
                    and bool(arg.value.strip())
                    for arg in dec.args
                ) or any(
                    kw.arg == "reason"
                    and isinstance(kw.value, ast.Constant)
                    and isinstance(kw.value.value, str)
                    and bool(kw.value.value.strip())
                    for kw in dec.keywords
                )
                if not has_reason:
                    return True
    return False


def scan_test_gaming(repo_root: Path) -> list[dict[str, Any]]:
    """Scan tests/ for empty test methods, bare assert True / assertTrue(True), or @unittest.skip without reason."""
    tests_dir = repo_root / "tests"
    if not tests_dir.is_dir():
        return []
    root_res = repo_root.resolve()
    findings: list[dict[str, Any]] = []
    for path in sorted(tests_dir.rglob("*.py")):
        if any(part in _IGNORE_DIRS for part in path.parts):
            continue
        try:
            rel = path.resolve().relative_to(root_res).as_posix()
        except ValueError:
            rel = path.name
        src = path.read_text(encoding="utf-8", errors="replace")
        try:
            tree = ast.parse(src, filename=str(path))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                if _has_unjustified_skip(node.decorator_list):
                    findings.append(
                        {
                            "file": rel,
                            "line": node.lineno,
                            "kind": "unjustified_skip",
                            "detail": f"@unittest.skip without reason on '{node.name}'",
                        }
                    )
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if not node.name.startswith("test_"):
                    continue
                if _has_unjustified_skip(node.decorator_list):
                    findings.append(
                        {
                            "file": rel,
                            "line": node.lineno,
                            "kind": "unjustified_skip",
                            "detail": f"@unittest.skip without reason on '{node.name}'",
                        }
                    )
                body = node.body
                if (
                    body
                    and isinstance(body[0], ast.Expr)
                    and isinstance(body[0].value, ast.Constant)
                    and isinstance(body[0].value.value, str)
                ):
                    body = body[1:]
                if len(body) == 1 and (
                    isinstance(body[0], ast.Pass)
                    or (
                        isinstance(body[0], ast.Expr)
                        and isinstance(body[0].value, ast.Constant)
                        and body[0].value.value is Ellipsis
                    )
                ):
                    findings.append(
                        {
                            "file": rel,
                            "line": node.lineno,
                            "kind": "empty_test",
                            "detail": f"Empty test '{node.name}'",
                        }
                    )
                for sub in ast.walk(node):
                    if (
                        isinstance(sub, ast.Assert)
                        and isinstance(sub.test, ast.Constant)
                        and sub.test.value is True
                    ):
                        findings.append(
                            {
                                "file": rel,
                                "line": sub.lineno,
                                "kind": "trivial_assert",
                                "detail": "Bare 'assert True'",
                            }
                        )
                    elif (
                        isinstance(sub, ast.Expr)
                        and isinstance(sub.value, ast.Call)
                        and isinstance(sub.value.func, ast.Attribute)
                        and isinstance(sub.value.func.value, ast.Name)
                        and sub.value.func.value.id == "self"
                        and sub.value.func.attr == "assertTrue"
                        and len(sub.value.args) == 1
                        and isinstance(sub.value.args[0], ast.Constant)
                        and sub.value.args[0].value is True
                    ):
                        findings.append(
                            {
                                "file": rel,
                                "line": sub.lineno,
                                "kind": "trivial_assert",
                                "detail": "Trivial 'self.assertTrue(True)'",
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
