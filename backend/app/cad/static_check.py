"""Static AST whitelist for LLM-generated build123d scripts.

This is the first defense layer (fast rejection with a readable error that can
be fed back to the LLM). It is NOT a security boundary on its own: generated
scripts always run in an isolated child process with restricted builtins and
an audit hook (see `app.cad.worker`).
"""
from __future__ import annotations

import ast

ALLOWED_IMPORTS = frozenset({"build123d", "math"})
DEFAULT_MAX_CHARS = 20000

# Names that must never be referenced by generated code.
FORBIDDEN_NAMES = frozenset({
    "eval", "exec", "compile", "__import__", "open", "input", "breakpoint",
    "exit", "quit", "help", "globals", "locals", "vars", "getattr", "setattr",
    "delattr", "memoryview", "type", "super", "__loader__", "__spec__",
    "__builtins__", "__file__", "__package__", "__subclasses__", "__dict__",
    "__class__", "__bases__", "__mro__", "__globals__", "__code__", "__closure__",
    "os", "sys", "subprocess", "socket", "pathlib", "shutil", "importlib",
    "ctypes", "builtins", "pickle", "marshal", "io", "inspect", "threading",
    "multiprocessing", "signal", "resource", "tempfile", "webbrowser", "http",
    "urllib", "requests", "httpx",
})

# Attribute names that must never be accessed (module smuggling, I/O helpers).
FORBIDDEN_ATTRS = frozenset({
    "os", "sys", "subprocess", "socket", "pathlib", "shutil", "importlib",
    "ctypes", "builtins", "pickle", "marshal", "inspect", "tempfile", "io",
    "open", "eval", "exec", "compile", "getattr", "setattr", "delattr",
    "globals", "locals", "vars", "system", "popen", "spawn", "fork",
    "remove", "unlink", "rmdir", "rename", "environ", "chmod", "kill",
})


class ScriptRejected(ValueError):
    """Raised when a generated script violates the static sandbox policy."""


def check_script(script: str, max_chars: int = DEFAULT_MAX_CHARS) -> ast.Module:
    """Validate `script` and return its AST; raise ScriptRejected with a fixable message."""
    if not isinstance(script, str) or not script.strip():
        raise ScriptRejected("script is empty")
    if len(script) > max_chars:
        raise ScriptRejected(f"script is too long ({len(script)} chars > {max_chars} limit)")
    try:
        tree = ast.parse(script, filename="<generated>", mode="exec")
    except SyntaxError as exc:
        raise ScriptRejected(f"SyntaxError: {exc.msg} (line {exc.lineno})") from None

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                if root not in ALLOWED_IMPORTS:
                    raise ScriptRejected(
                        f"import of module '{alias.name}' is not allowed; allowed modules: build123d, math"
                    )
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                raise ScriptRejected("relative imports are not allowed")
            root = (node.module or "").split(".")[0]
            if root not in ALLOWED_IMPORTS:
                raise ScriptRejected(
                    f"import from '{node.module}' is not allowed; allowed modules: build123d, math"
                )
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("__"):
                raise ScriptRejected(f"access to dunder attribute '{node.attr}' is not allowed")
            if node.attr in FORBIDDEN_ATTRS:
                raise ScriptRejected(f"access to attribute '{node.attr}' is not allowed")
        elif isinstance(node, ast.Name):
            if node.id in FORBIDDEN_NAMES:
                raise ScriptRejected(f"use of '{node.id}' is not allowed")
            if node.id.startswith("__") and node.id != "__name__":
                raise ScriptRejected(f"use of dunder name '{node.id}' is not allowed")
    return tree
