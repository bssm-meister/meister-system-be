#!/usr/bin/env python3
"""
BE/scripts/sast_domain_check.py

Zero-dependency Python AST-based domain SAST scanner for meister-backend.
Complements ruff (--select S), bandit, and semgrep with FastAPI / asyncmy /
BSSM-specific security invariant checks.
"""

from __future__ import annotations

import argparse
import ast
import io
import json
import re
import sys
import tokenize
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Optional


Severity = Literal["ERROR", "WARNING"]

DEFAULT_EXCLUDES = (
    "tests",
    "scripts",
    "__pycache__",
    ".venv",
    "venv",
    "node_modules",
)

HTTP_METHODS = frozenset({"get", "post", "put", "patch", "delete", "api_route"})

AUTH_EXACT_NAMES = frozenset(
    {
        "get_current_user",
        "get_current_user_with_query_token",
        "require_roles",
        "require_student",
        "require_teacher",
        "require_admin",
        "require_staff",
    }
)
AUTH_PREFIXES = ("require_", "get_current_")

AUTH_ALLOWLIST_BY_FILE: dict[str, frozenset[str]] = {
    "main.py": frozenset({"/health", "/health/ready", "/uploads/{file_path:path}"}),
    "auth.py": frozenset({"/login", "/refresh", "/send-otp", "/verify-otp", "/forgot-password", "/register"}),
    "uploads.py": frozenset({"/{file_path:path}", "/uploads/{file_path:path}"}),
}

IDOR_PATH_RE = re.compile(
    r"\{(?:student_?id|submission_?id|plan_?id|volunteer_?id|point_?id|user_?uuid)\}",
    re.IGNORECASE,
)
STUDENT_AUTHZ_CALLS = frozenset(
    {
        "authorize_student_access",
        "authorize_submission_access",
        "authorize_file_ownership",
        "authorize_point_mutation",
    }
)

SAFE_SQL_FRAGMENTS = frozenset(
    {
        "placeholders",
        "format_placeholders",
        "in_placeholders",
        "where_sql",
        "where_clause",
        "order_clause",
        "order_sql",
        "sort_clause",
        "filter_sql",
        "hier_sql",
        "set_clause",
        "join_sql",
        "sub_query",
        "merit_query",
        "sys_query",
        "base_query",
        "count_query",
        "paged_query",
        "query_parts",
        "conditions",
        "clauses",
        "limit_clause",
    }
)

ERROR_RESPONSE_CALLS = frozenset({"error_response", "JSONResponse", "HTTPException", "SrFormat", "AppException"})

FORBIDDEN_OS_CALLS = frozenset(
    {"remove", "unlink", "makedirs", "mkdir", "rmdir", "rename", "replace"}
)
FORBIDDEN_SHUTIL_CALLS = frozenset({"rmtree", "copy", "copy2", "copyfile", "move"})
FORBIDDEN_PATHLIB_METHODS = frozenset(
    {"write_bytes", "write_text", "read_bytes", "read_text", "unlink"}
)

NOSEC_RE = re.compile(r"#\s*nosec-domain\s*:\s*([^\n#]+)", re.IGNORECASE)

RULE_METADATA: dict[str, dict[str, Any]] = {
    "BSSM-AUTH-001": {
        "name": "MissingAuthDependency",
        "severity": "ERROR",
        "cwe": "CWE-306",
        "short": "FastAPI route handler missing authentication/RBAC Depends()",
    },
    "BSSM-IDOR-002": {
        "name": "MissingStudentAuthorization",
        "severity": "ERROR",
        "cwe": "CWE-639",
        "short": "Student-scoped route missing authorize_student_access() check",
    },
    "BSSM-SQLI-003": {
        "name": "DynamicAsyncmySQL",
        "severity": "ERROR",
        "cwe": "CWE-89",
        "short": "Dynamic SQL string construction passed to .execute()/.executemany()",
    },
    "BSSM-ERR-004": {
        "name": "ExceptionDetailExposure",
        "severity": "WARNING",
        "cwe": "CWE-209",
        "short": "Raw exception details or traceback exposed in client response",
    },
    "BSSM-FILE-005": {
        "name": "DirectRouterFileIO",
        "severity": "ERROR",
        "cwe": "CWE-22",
        "short": "Direct filesystem I/O in router bypassing core/storage.py",
    },
    "BSSM-TLS-006": {
        "name": "InsecureTLSOrDeserialization",
        "severity": "ERROR",
        "cwe": "CWE-295",
        "short": "Disabled TLS verification or unsafe eval/exec/deserialization",
    },
}


@dataclass(frozen=True)
class Finding:
    """Single domain SAST violation."""

    rule_id: str
    severity: Severity
    cwe: str
    file: str
    line: int
    col: int
    message: str
    symbol: Optional[str] = None


@dataclass(frozen=True)
class RouterInfo:
    """Metadata extracted from a module-level APIRouter(...) assignment."""

    prefix: str
    has_auth_dep: bool
    is_admin_only: bool


def parse_suppressions(source: str) -> dict[int, set[str]]:
    """Parse `# nosec-domain: <rule1, rule2 | all>` comments keyed by 1-based line."""
    suppressions: dict[int, set[str]] = {}
    try:
        tokens = tokenize.generate_tokens(io.StringIO(source).readline)
        for tok_type, tok_str, start, _, _ in tokens:
            if tok_type != tokenize.COMMENT:
                continue
            match = NOSEC_RE.search(tok_str)
            if not match:
                continue
            raw_rules = match.group(1).strip()
            rules = {
                part.strip().upper()
                for part in re.split(r"[,\s]+", raw_rules)
                if part.strip()
            }
            if rules:
                suppressions.setdefault(start[0], set()).update(rules)
    except tokenize.TokenError:
        pass
    return suppressions


def is_suppressed(
    suppressions: dict[int, set[str]],
    rule_id: str,
    lines: list[int],
) -> bool:
    """Check whether rule_id (or ALL) is suppressed on any of the given lines."""
    target = rule_id.upper()
    for line in lines:
        line_rules = suppressions.get(line)
        if line_rules and ("ALL" in line_rules or target in line_rules):
            return True
    return False


def get_call_name(node: ast.AST) -> Optional[str]:
    """Return dotted or leaf name for a Name/Attribute AST node."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        parent = get_call_name(node.value)
        return f"{parent}.{node.attr}" if parent else node.attr
    return None


def get_leaf_name(node: ast.AST) -> Optional[str]:
    """Return rightmost identifier for Name, Attribute, or Call."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Call):
        return get_leaf_name(node.func)
    return None


def get_str_constant(node: Optional[ast.AST]) -> Optional[str]:
    """Return string literal value if node is a str Constant."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def get_kwarg(call: ast.Call, name: str) -> Optional[ast.AST]:
    """Return keyword argument value node by name."""
    for kw in call.keywords:
        if kw.arg == name:
            return kw.value
    return None


def is_false_constant(node: Optional[ast.AST]) -> bool:
    """Return True if node is literal False."""
    return isinstance(node, ast.Constant) and node.value is False


def is_true_constant(node: Optional[ast.AST]) -> bool:
    """Return True if node is literal True."""
    return isinstance(node, ast.Constant) and node.value is True


def is_auth_dependency_name(name: Optional[str]) -> bool:
    """Return True if dependency callable matches recognized auth/RBAC symbols."""
    if not name:
        return False
    if name in AUTH_EXACT_NAMES:
        return True
    return any(name.startswith(prefix) for prefix in AUTH_PREFIXES)


def is_admin_only_dependency(dep_expr: ast.AST) -> bool:
    """Return True if Depends(...) restricts access solely to admin role."""
    leaf = get_leaf_name(dep_expr)
    if leaf == "require_admin":
        return True
    if isinstance(dep_expr, ast.Call) and get_leaf_name(dep_expr.func) == "require_roles":
        if not dep_expr.args:
            return False
        for arg in dep_expr.args:
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                if arg.value.strip().lower() != "admin":
                    return False
            elif isinstance(arg, ast.Attribute) and arg.attr.upper() == "ADMIN":
                continue
            else:
                return False
        return True
    return False


def inspect_depends_expr(node: ast.AST) -> tuple[bool, bool]:
    """
    Inspect an expression (parameter annotation, default, or dependencies=[...])
    for Depends(...) with an auth dependency.
    Returns (has_auth_dep, is_admin_only).
    """
    has_auth = False
    admin_only = False
    for sub in ast.walk(node):
        if not isinstance(sub, ast.Call):
            continue
        if get_leaf_name(sub.func) != "Depends":
            continue
        if not sub.args:
            continue
        dep_target = sub.args[0]
        dep_name = get_leaf_name(dep_target)
        if is_auth_dependency_name(dep_name):
            has_auth = True
            if is_admin_only_dependency(dep_target):
                admin_only = True
    return has_auth, admin_only


def collect_routers(tree: ast.Module) -> dict[str, RouterInfo]:
    """Collect module-level APIRouter(...) assignments."""
    routers: dict[str, RouterInfo] = {}
    for stmt in tree.body:
        target_name: Optional[str] = None
        value: Optional[ast.AST] = None
        if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
            target_name = stmt.targets[0].id
            value = stmt.value
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name) and stmt.value is not None:
            target_name = stmt.target.id
            value = stmt.value

        if not target_name or not isinstance(value, ast.Call):
            continue
        if get_leaf_name(value.func) != "APIRouter":
            continue

        prefix = get_str_constant(get_kwarg(value, "prefix")) or ""
        deps_node = get_kwarg(value, "dependencies")
        has_auth = False
        admin_only = False
        if deps_node is not None:
            has_auth, admin_only = inspect_depends_expr(deps_node)
        routers[target_name] = RouterInfo(
            prefix=prefix,
            has_auth_dep=has_auth,
            is_admin_only=admin_only,
        )
    return routers


def extract_route_decorators(
    fn: ast.FunctionDef | ast.AsyncFunctionDef,
    routers: dict[str, RouterInfo],
) -> list[tuple[str, str, ast.Call]]:
    """
    Extract FastAPI route decorators on a function.
    Returns list of (router_var_name, route_path, decorator_call_node).
    """
    matches: list[tuple[str, str, ast.Call]] = []
    for dec in fn.decorator_list:
        if not isinstance(dec, ast.Call) or not isinstance(dec.func, ast.Attribute):
            continue
        if dec.func.attr not in HTTP_METHODS:
            continue
        if not isinstance(dec.func.value, ast.Name):
            continue
        router_var = dec.func.value.id
        if router_var not in routers and router_var != "app" and not router_var.endswith("router"):
            continue
        route_path = ""
        if dec.args:
            route_path = get_str_constant(dec.args[0]) or ""
        else:
            route_path = get_str_constant(get_kwarg(dec, "path")) or ""
        matches.append((router_var, route_path, dec))
    return matches


def build_module_call_graph(tree: ast.Module) -> dict[str, set[str]]:
    """Build intra-module function call graph: top-level func_name -> called leaf names."""
    graph: dict[str, set[str]] = {}
    for stmt in tree.body:
        if not isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        called: set[str] = set()
        for node in ast.walk(stmt):
            if isinstance(node, ast.Call):
                leaf = get_leaf_name(node.func)
                if leaf:
                    called.add(leaf)
        graph[stmt.name] = called
    return graph


def collect_reachable_calls(start_fn: str, graph: dict[str, set[str]]) -> set[str]:
    """DFS over intra-module call graph to gather all reachable call names."""
    visited_fns: set[str] = set()
    reachable_calls: set[str] = set()
    stack = [start_fn]
    while stack:
        current = stack.pop()
        if current in visited_fns:
            continue
        visited_fns.add(current)
        calls = graph.get(current, set())
        reachable_calls.update(calls)
        for callee in calls:
            if callee in graph and callee not in visited_fns:
                stack.append(callee)
    return reachable_calls


def check_endpoint_auth_and_idor(
    tree: ast.Module,
    rel_path: str,
    file_name: str,
    suppressions: dict[int, set[str]],
) -> tuple[list[Finding], int]:
    """Run BSSM-AUTH-001 and BSSM-IDOR-002 on FastAPI route handlers."""
    findings: list[Finding] = []
    suppressed_count = 0
    routers = collect_routers(tree)
    call_graph = build_module_call_graph(tree)
    allowlisted_paths = AUTH_ALLOWLIST_BY_FILE.get(file_name, frozenset())

    for stmt in tree.body:
        if not isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        route_decs = extract_route_decorators(stmt, routers)
        if not route_decs:
            continue

        handler_lines = [stmt.lineno, *(dec.lineno for _, _, dec in route_decs)]

        # Inspect function signature parameters (defaults and Annotated annotations)
        fn_has_auth = False
        fn_admin_only = False
        all_args = [*stmt.args.posonlyargs, *stmt.args.args, *stmt.args.kwonlyargs]
        all_defaults: list[Optional[ast.expr]] = [
            *([None] * (len(stmt.args.posonlyargs) + len(stmt.args.args) - len(stmt.args.defaults))),
            *stmt.args.defaults,
            *stmt.args.kw_defaults,
        ]
        for arg, default in zip(all_args, all_defaults):
            for candidate in (default, arg.annotation):
                if candidate is None:
                    continue
                has_a, is_adm = inspect_depends_expr(candidate)
                fn_has_auth = fn_has_auth or has_a
                fn_admin_only = fn_admin_only or is_adm

        # Inspect each decorator for router-level and decorator-level dependencies
        any_route_has_auth = fn_has_auth
        any_admin_only = fn_admin_only
        is_allowlisted_auth = False
        student_paths: list[tuple[str, str]] = []

        for router_var, route_path, dec in route_decs:
            router_info = routers.get(router_var, RouterInfo(prefix="", has_auth_dep=False, is_admin_only=False))
            combined_path = f"{router_info.prefix}{route_path}"
            if route_path in allowlisted_paths or combined_path in allowlisted_paths:
                is_allowlisted_auth = True

            dec_deps = get_kwarg(dec, "dependencies")
            dec_has_auth, dec_admin_only = (
                inspect_depends_expr(dec_deps) if dec_deps is not None else (False, False)
            )
            if router_info.has_auth_dep or dec_has_auth:
                any_route_has_auth = True
            if router_info.is_admin_only or dec_admin_only or router_var == "admin_router":
                any_admin_only = True

            if IDOR_PATH_RE.search(route_path) or IDOR_PATH_RE.search(combined_path):
                is_admin_path = (
                    combined_path.startswith("/api/admin")
                    or combined_path.startswith("/admin")
                    or "/roster/" in combined_path
                )
                if not is_admin_path:
                    student_paths.append((router_var, combined_path or route_path))

        # Rule 1: BSSM-AUTH-001
        if not any_route_has_auth and not is_allowlisted_auth:
            if is_suppressed(suppressions, "BSSM-AUTH-001", handler_lines):
                suppressed_count += 1
            else:
                findings.append(
                    Finding(
                        rule_id="BSSM-AUTH-001",
                        severity="ERROR",
                        cwe="CWE-306",
                        file=rel_path,
                        line=stmt.lineno,
                        col=stmt.col_offset + 1,
                        message=(
                            f"Route handler '{stmt.name}' has no recognized auth/RBAC "
                            f"Depends(...) (e.g. get_current_user, require_roles)."
                        ),
                        symbol=stmt.name,
                    )
                )

        # Rule 2: BSSM-IDOR-002
        if student_paths and not any_admin_only:
            reachable = collect_reachable_calls(stmt.name, call_graph)
            if not (reachable & STUDENT_AUTHZ_CALLS):
                if is_suppressed(suppressions, "BSSM-IDOR-002", handler_lines):
                    suppressed_count += 1
                else:
                    target_path = student_paths[0][1]
                    findings.append(
                        Finding(
                            rule_id="BSSM-IDOR-002",
                            severity="ERROR",
                            cwe="CWE-639",
                            file=rel_path,
                            line=stmt.lineno,
                            col=stmt.col_offset + 1,
                            message=(
                                f"Student-scoped route '{stmt.name}' ({target_path}) does not call "
                                f"authorize_student_access() or authorize_submission_access()."
                            ),
                            symbol=stmt.name,
                        )
                    )

    return findings, suppressed_count


def is_safe_sql_fragment_name(name: str) -> bool:
    """Return True if identifier matches the safe SQL fragment allowlist."""
    lower = name.lower()
    if lower in SAFE_SQL_FRAGMENTS:
        return True
    return any(lower.endswith(f"_{frag}") for frag in SAFE_SQL_FRAGMENTS)


def is_pure_placeholder_join(expr: ast.AST) -> bool:
    """Return True for `', '.join(['%s'] * ...)` or `', '.join('%s' for ...)`."""
    if not isinstance(expr, ast.Call) or not isinstance(expr.func, ast.Attribute):
        return False
    if expr.func.attr != "join":
        return False
    sep = get_str_constant(expr.func.value)
    if sep is None or sep.strip() not in {",", ""}:
        return False
    if len(expr.args) != 1:
        return False
    arg = expr.args[0]
    if isinstance(arg, ast.BinOp) and isinstance(arg.op, ast.Mult):
        for side in (arg.left, arg.right):
            if isinstance(side, ast.List) and len(side.elts) == 1 and get_str_constant(side.elts[0]) == "%s":
                return True
    if isinstance(arg, (ast.GeneratorExp, ast.ListComp)):
        if get_str_constant(arg.elt) == "%s":
            return True
    return False


def is_safe_sql_expr(
    expr: ast.AST,
    local_assigns: Optional[dict[str, list[tuple[int, ast.expr]]]] = None,
    use_line: int = 0,
) -> bool:
    """Return True if an interpolated SQL fragment expression is in the safe allowlist."""
    if isinstance(expr, ast.Name):
        if is_safe_sql_fragment_name(expr.id):
            return True
        if local_assigns is not None:
            resolved = resolve_local_expr(local_assigns, expr.id, use_line)
            if resolved is not None and is_pure_placeholder_join(resolved):
                return True
        return False
    if is_pure_placeholder_join(expr):
        return True
    return False


def flatten_add_operands(expr: ast.AST) -> list[ast.AST]:
    """Flatten nested `a + b + c` BinOp(Add) chains."""
    if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Add):
        return [*flatten_add_operands(expr.left), *flatten_add_operands(expr.right)]
    return [expr]


def classify_sql_expr(
    expr: ast.AST,
    strict_sql: bool,
    local_assigns: Optional[dict[str, list[tuple[int, ast.expr]]]] = None,
    use_line: int = 0,
) -> Optional[tuple[Severity, str]]:
    """
    Classify a SQL query AST expression.
    Returns (severity, reason) if suspicious, else None.
    """
    if isinstance(expr, ast.JoinedStr):
        interpolations = [v.value for v in expr.values if isinstance(v, ast.FormattedValue)]
        if not interpolations:
            return None
        unsafe = [val for val in interpolations if not is_safe_sql_expr(val, local_assigns, use_line)]
        if unsafe:
            return ("ERROR", "f-string interpolation with unallowlisted expression in SQL query")
        if strict_sql:
            return ("WARNING", "f-string SQL composition using allowlisted fragment (--strict-sql)")
        return None

    if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Mod):
        return ("ERROR", "printf-style '%' string formatting in SQL query")

    if isinstance(expr, ast.Call) and isinstance(expr.func, ast.Attribute) and expr.func.attr == "format":
        return ("ERROR", ".format() string formatting in SQL query")

    if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Add):
        operands = flatten_add_operands(expr)
        unsafe_ops = [
            op
            for op in operands
            if get_str_constant(op) is None and not is_safe_sql_expr(op, local_assigns, use_line)
        ]
        if unsafe_ops:
            return ("ERROR", "string concatenation (+) with dynamic expression in SQL query")
        if strict_sql and any(get_str_constant(op) is None for op in operands):
            return ("WARNING", "string concatenation (+) with allowlisted fragment (--strict-sql)")
        return None

    return None


def resolve_local_expr(
    assigns: dict[str, list[tuple[int, ast.expr]]],
    var_name: str,
    before_line: int,
) -> Optional[ast.expr]:
    """Return the latest assigned AST expression for var_name at or before before_line."""
    history = assigns.get(var_name)
    if not history:
        return None
    latest: Optional[ast.expr] = None
    for line, expr in history:
        if line <= before_line:
            latest = expr
        else:
            break
    return latest


def collect_local_string_assigns(
    fn: ast.FunctionDef | ast.AsyncFunctionDef,
) -> dict[str, list[tuple[int, ast.expr]]]:
    """Collect ordered local variable assignment expressions inside a function body."""
    raw_events: list[tuple[int, str, str, ast.expr]] = []
    for node in ast.walk(fn):
        if isinstance(node, ast.Assign):
            if len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                raw_events.append((node.lineno, node.targets[0].id, "assign", node.value))
        elif isinstance(node, ast.AnnAssign):
            if isinstance(node.target, ast.Name) and node.value is not None:
                raw_events.append((node.lineno, node.target.id, "assign", node.value))
        elif isinstance(node, ast.AugAssign):
            if isinstance(node.target, ast.Name) and isinstance(node.op, ast.Add):
                raw_events.append((node.lineno, node.target.id, "aug_add", node.value))

    raw_events.sort(key=lambda item: item[0])
    assigns: dict[str, list[tuple[int, ast.expr]]] = {}
    for lineno, name, kind, value in raw_events:
        history = assigns.setdefault(name, [])
        if kind == "aug_add" and history:
            prev_expr = history[-1][1]
            history.append((lineno, ast.BinOp(left=prev_expr, op=ast.Add(), right=value)))
        else:
            history.append((lineno, value))
    return assigns


def check_sqli_in_tree(
    tree: ast.Module,
    rel_path: str,
    suppressions: dict[int, set[str]],
    strict_sql: bool,
) -> tuple[list[Finding], int]:
    """Run BSSM-SQLI-003 across all functions and module-level execute calls."""
    findings: list[Finding] = []
    suppressed_count = 0

    def inspect_scope(
        scope_node: ast.AST,
        local_assigns: dict[str, list[tuple[int, ast.expr]]],
    ) -> None:
        nonlocal suppressed_count
        for node in ast.walk(scope_node):
            if scope_node is tree and isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if not isinstance(node, ast.Call):
                continue
            if not isinstance(node.func, ast.Attribute):
                continue
            if node.func.attr not in {"execute", "executemany"}:
                continue

            sql_arg = node.args[0] if node.args else get_kwarg(node, "query")
            if sql_arg is None:
                continue

            target_expr = sql_arg
            if isinstance(sql_arg, ast.Name):
                resolved = resolve_local_expr(local_assigns, sql_arg.id, node.lineno)
                if resolved is not None:
                    target_expr = resolved

            result = classify_sql_expr(target_expr, strict_sql, local_assigns, node.lineno)
            if not result:
                continue
            severity, reason = result
            if is_suppressed(suppressions, "BSSM-SQLI-003", [node.lineno]):
                suppressed_count += 1
                continue
            findings.append(
                Finding(
                    rule_id="BSSM-SQLI-003",
                    severity=severity,
                    cwe="CWE-89",
                    file=rel_path,
                    line=node.lineno,
                    col=node.col_offset + 1,
                    message=f"Potential SQL injection in .{node.func.attr}(): {reason}.",
                    symbol=node.func.attr,
                )
            )

    for stmt in tree.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            inspect_scope(stmt, collect_local_string_assigns(stmt))
        else:
            inspect_scope(stmt, {})

    return findings, suppressed_count


def expr_exposes_exception(expr: ast.AST, exc_name: str) -> bool:
    """Return True if expr exposes `exc_name` via str/repr/f-string or traceback.format_exc()."""
    for node in ast.walk(expr):
        if isinstance(node, ast.Call):
            fn_name = get_call_name(node.func)
            if fn_name in {"str", "repr"} and node.args:
                if isinstance(node.args[0], ast.Name) and node.args[0].id == exc_name:
                    return True
            if fn_name == "traceback.format_exc":
                return True
        elif isinstance(node, ast.FormattedValue):
            for inner in ast.walk(node.value):
                if isinstance(inner, ast.Name) and inner.id == exc_name:
                    return True
    return False


def check_exception_exposure(
    tree: ast.Module,
    rel_path: str,
    file_name: str,
    suppressions: dict[int, set[str]],
) -> tuple[list[Finding], int]:
    """Run BSSM-ERR-004 across router/main exception handlers."""
    findings: list[Finding] = []
    suppressed_count = 0

    for stmt in ast.walk(tree):
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if file_name == "main.py" and stmt.name == "http_exception_handler":
                continue

        if not isinstance(stmt, ast.ExceptHandler) or not stmt.name:
            continue

        exc_var = stmt.name
        for node in stmt.body:
            for sub in ast.walk(node):
                if not isinstance(sub, ast.Call):
                    continue
                if get_leaf_name(sub.func) not in ERROR_RESPONSE_CALLS:
                    continue
                args_to_check = [*sub.args, *(kw.value for kw in sub.keywords)]
                if not any(expr_exposes_exception(arg, exc_var) for arg in args_to_check):
                    continue
                if is_suppressed(suppressions, "BSSM-ERR-004", [sub.lineno]):
                    suppressed_count += 1
                    continue
                findings.append(
                    Finding(
                        rule_id="BSSM-ERR-004",
                        severity="WARNING",
                        cwe="CWE-209",
                        file=rel_path,
                        line=sub.lineno,
                        col=sub.col_offset + 1,
                        message=(
                            f"Raw exception '{exc_var}' or traceback passed to "
                            f"{get_leaf_name(sub.func)}()."
                        ),
                        symbol=get_leaf_name(sub.func),
                    )
                )

    # Deduplicate in case nested function walk and module walk visit same ExceptHandler
    seen: set[tuple[str, int, int, str]] = set()
    unique_findings: list[Finding] = []
    for f in findings:
        key = (f.file, f.line, f.col, f.rule_id)
        if key not in seen:
            seen.add(key)
            unique_findings.append(f)

    return unique_findings, suppressed_count


def check_direct_router_file_io(
    tree: ast.Module,
    rel_path: str,
    suppressions: dict[int, set[str]],
) -> tuple[list[Finding], int]:
    """Run BSSM-FILE-005 on routers/*.py."""
    findings: list[Finding] = []
    suppressed_count = 0

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        reason: Optional[str] = None
        symbol: Optional[str] = None

        if isinstance(node.func, ast.Name) and node.func.id == "open":
            reason = "Direct open() call in router; delegate file I/O to core/storage.py"
            symbol = "open"
        elif isinstance(node.func, ast.Attribute):
            call_name = get_call_name(node.func)
            attr = node.func.attr
            if isinstance(node.func.value, ast.Name):
                owner = node.func.value.id
                if owner == "os" and attr in FORBIDDEN_OS_CALLS:
                    reason = f"Direct {call_name}() call in router; delegate file operations to core/storage.py"
                    symbol = call_name
                elif owner == "shutil" and attr in FORBIDDEN_SHUTIL_CALLS:
                    reason = f"Direct {call_name}() call in router; delegate file operations to core/storage.py"
                    symbol = call_name
            if reason is None and attr in FORBIDDEN_PATHLIB_METHODS:
                reason = f"Direct .{attr}() Path I/O call in router; delegate to core/storage.py"
                symbol = attr

        if not reason:
            continue
        if is_suppressed(suppressions, "BSSM-FILE-005", [node.lineno]):
            suppressed_count += 1
            continue
        findings.append(
            Finding(
                rule_id="BSSM-FILE-005",
                severity="ERROR",
                cwe="CWE-22",
                file=rel_path,
                line=node.lineno,
                col=node.col_offset + 1,
                message=reason,
                symbol=symbol,
            )
        )

    return findings, suppressed_count


def check_tls_and_deserialization(
    tree: ast.Module,
    rel_path: str,
    suppressions: dict[int, set[str]],
) -> tuple[list[Finding], int]:
    """Run BSSM-TLS-006 across all scanned Python files."""
    findings: list[Finding] = []
    suppressed_count = 0

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue

        reason: Optional[str] = None
        cwe = "CWE-295"
        symbol = get_call_name(node.func) or get_leaf_name(node.func)

        # 1. verify=False
        if is_false_constant(get_kwarg(node, "verify")):
            reason = "TLS certificate verification disabled (verify=False)"
            cwe = "CWE-295"

        # 2. pickle.load / pickle.loads
        elif symbol in {"pickle.load", "pickle.loads"}:
            reason = f"Unsafe pickle deserialization via {symbol}()"
            cwe = "CWE-502"

        # 3. yaml.load without SafeLoader / CSafeLoader
        elif symbol == "yaml.load":
            loader = get_kwarg(node, "Loader")
            loader_leaf = get_leaf_name(loader) if loader is not None else None
            if loader_leaf not in {"SafeLoader", "CSafeLoader"}:
                reason = "Unsafe yaml.load() without Loader=yaml.SafeLoader/CSafeLoader"
                cwe = "CWE-502"

        # 4. eval / exec
        elif isinstance(node.func, ast.Name) and node.func.id in {"eval", "exec"}:
            reason = f"Dynamic code execution via {node.func.id}()"
            cwe = "CWE-94"

        # 5. subprocess.*(..., shell=True)
        elif symbol and symbol.startswith("subprocess.") and is_true_constant(get_kwarg(node, "shell")):
            reason = f"Shell injection risk in {symbol}(..., shell=True)"
            cwe = "CWE-78"

        if not reason:
            continue
        if is_suppressed(suppressions, "BSSM-TLS-006", [node.lineno]):
            suppressed_count += 1
            continue
        findings.append(
            Finding(
                rule_id="BSSM-TLS-006",
                severity="ERROR",
                cwe=cwe,
                file=rel_path,
                line=node.lineno,
                col=node.col_offset + 1,
                message=reason,
                symbol=symbol,
            )
        )

    return findings, suppressed_count


def should_exclude(path: Path, root: Path, excludes: tuple[str, ...]) -> bool:
    """Return True if any path segment matches an excluded directory/name."""
    try:
        rel_parts = path.relative_to(root).parts
    except ValueError:
        rel_parts = path.parts
    return any(part in excludes for part in rel_parts)


def collect_python_files(targets: list[Path], excludes: tuple[str, ...]) -> list[tuple[Path, Path]]:
    """Collect (file_path, scan_root) tuples for all target paths."""
    collected: list[tuple[Path, Path]] = []
    seen: set[Path] = set()
    for target in targets:
        resolved = target.resolve()
        if resolved.is_file() and resolved.suffix == ".py":
            if resolved not in seen:
                seen.add(resolved)
                collected.append((resolved, resolved.parent))
        elif resolved.is_dir():
            for py_file in sorted(resolved.rglob("*.py")):
                if should_exclude(py_file, resolved, excludes):
                    continue
                if py_file not in seen:
                    seen.add(py_file)
                    collected.append((py_file, resolved))
    return collected


def scan_file(
    file_path: Path,
    scan_root: Path,
    strict_sql: bool,
) -> tuple[list[Finding], int]:
    """Parse and run applicable domain rules on a single Python file."""
    source = file_path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(file_path))
    suppressions = parse_suppressions(source)

    try:
        rel_path = file_path.relative_to(scan_root).as_posix()
    except ValueError:
        rel_path = file_path.as_posix()

    is_router = "routers" in file_path.parts
    is_main = file_path.name == "main.py"

    findings: list[Finding] = []
    suppressed = 0

    if is_router or is_main:
        f1, s1 = check_endpoint_auth_and_idor(tree, rel_path, file_path.name, suppressions)
        f4, s4 = check_exception_exposure(tree, rel_path, file_path.name, suppressions)
        findings.extend(f1)
        findings.extend(f4)
        suppressed += s1 + s4

    if is_router:
        f5, s5 = check_direct_router_file_io(tree, rel_path, suppressions)
        findings.extend(f5)
        suppressed += s5

    f3, s3 = check_sqli_in_tree(tree, rel_path, suppressions, strict_sql)
    f6, s6 = check_tls_and_deserialization(tree, rel_path, suppressions)
    findings.extend(f3)
    findings.extend(f6)
    suppressed += s3 + s6

    return findings, suppressed


def format_text(findings: list[Finding], files_scanned: int, suppressed_count: int) -> str:
    """Format scan results as human-readable text."""
    lines = [
        f"[{f.severity}] {f.rule_id} ({f.cwe}) {f.file}:{f.line}:{f.col} - {f.message}"
        for f in findings
    ]
    errors = sum(1 for f in findings if f.severity == "ERROR")
    warnings = sum(1 for f in findings if f.severity == "WARNING")
    status_label = "FAIL" if errors > 0 else "PASS"
    if lines:
        lines.append("")
    lines.append(
        f"Summary: {files_scanned} files scanned | {errors} ERROR(s), "
        f"{warnings} WARNING(s), {suppressed_count} suppressed | {status_label}"
    )
    return "\n".join(lines)


def format_json(findings: list[Finding], files_scanned: int, suppressed_count: int) -> str:
    """Format scan results as structured JSON."""
    payload = {
        "tool": "bssm-domain-sast",
        "version": "1.0.0",
        "summary": {
            "files_scanned": files_scanned,
            "errors": sum(1 for f in findings if f.severity == "ERROR"),
            "warnings": sum(1 for f in findings if f.severity == "WARNING"),
            "suppressed": suppressed_count,
        },
        "findings": [
            {
                "rule_id": f.rule_id,
                "severity": f.severity,
                "cwe": f.cwe,
                "file": f.file,
                "line": f.line,
                "col": f.col,
                "message": f.message,
                "symbol": f.symbol,
            }
            for f in findings
        ],
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)


def format_sarif(findings: list[Finding]) -> str:
    """Format scan results as SARIF 2.1.0 JSON."""
    rules = [
        {
            "id": rule_id,
            "name": meta["name"],
            "shortDescription": {"text": meta["short"]},
            "defaultConfiguration": {
                "level": "error" if meta["severity"] == "ERROR" else "warning"
            },
            "properties": {
                "tags": ["security", meta["cwe"]],
            },
        }
        for rule_id, meta in RULE_METADATA.items()
    ]
    results = [
        {
            "ruleId": f.rule_id,
            "level": "error" if f.severity == "ERROR" else "warning",
            "message": {"text": f.message},
            "locations": [
                {
                    "physicalLocation": {
                        "artifactLocation": {"uri": f.file},
                        "region": {
                            "startLine": f.line,
                            "startColumn": f.col,
                        },
                    }
                }
            ],
        }
        for f in findings
    ]
    sarif = {
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "version": "2.1.0",
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "bssm-domain-sast",
                        "version": "1.0.0",
                        "rules": rules,
                    }
                },
                "results": results,
            }
        ],
    }
    return json.dumps(sarif, ensure_ascii=False, indent=2)


def build_parser() -> argparse.ArgumentParser:
    """Build CLI argument parser."""
    default_root = str(Path(__file__).resolve().parents[1])
    parser = argparse.ArgumentParser(
        description="AST-based domain SAST scanner for meister-backend."
    )
    parser.add_argument(
        "paths",
        nargs="*",
        default=[default_root],
        help="Target files or directories to scan (default: BE/).",
    )
    parser.add_argument(
        "--format",
        choices=("text", "json", "sarif"),
        default="text",
        help="Output format (default: text).",
    )
    parser.add_argument(
        "--output",
        help="Optional output file path.",
    )
    parser.add_argument(
        "--fail-on",
        choices=("error", "warning", "none"),
        default="error",
        help="Minimum severity that causes non-zero exit code (default: error).",
    )
    parser.add_argument(
        "--strict-sql",
        action="store_true",
        help="Warn even when f-string SQL uses allowlisted fragment variables.",
    )
    parser.add_argument(
        "--exclude",
        action="append",
        default=[],
        help="Additional directory/file names to exclude.",
    )
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    """CLI entrypoint."""
    args = build_parser().parse_args(argv)
    excludes = tuple(dict.fromkeys([*DEFAULT_EXCLUDES, *args.exclude]))
    targets = [Path(p) for p in args.paths]
    files = collect_python_files(targets, excludes)

    all_findings: list[Finding] = []
    total_suppressed = 0
    for file_path, scan_root in files:
        file_findings, file_suppressed = scan_file(file_path, scan_root, args.strict_sql)
        all_findings.extend(file_findings)
        total_suppressed += file_suppressed

    all_findings.sort(key=lambda f: (0 if f.severity == "ERROR" else 1, f.file, f.line, f.col))

    if args.format == "sarif":
        rendered = format_sarif(all_findings)
    elif args.format == "json":
        rendered = format_json(all_findings, len(files), total_suppressed)
    else:
        rendered = format_text(all_findings, len(files), total_suppressed)

    if args.output:
        Path(args.output).write_text(rendered + "\n", encoding="utf-8")
    else:
        print(rendered)

    errors = sum(1 for f in all_findings if f.severity == "ERROR")
    warnings = sum(1 for f in all_findings if f.severity == "WARNING")
    if args.fail_on == "error" and errors > 0:
        return 1
    if args.fail_on == "warning" and (errors > 0 or warnings > 0):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
