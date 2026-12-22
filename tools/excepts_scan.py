"""List exception handlers in the product code that do not re-raise.

A handler is listed when its whole body is ``pass``, ``continue`` or
``return`` of a constant.  docs/audit/EXCEPTS.md gives the reason each one is
safe; tests/test_excepts_documented.py fails when a handler is found that the
file does not list.

    python tools/excepts_scan.py            # one line per handler
"""
import ast
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NOT_PRODUCT = ("tests/", "tools/")
NOT_PRODUCT_FILES = ("testenv.py", "run_tests.py", "conftest.py", "check_release.py")


def product_files(root=ROOT):
    out = subprocess.run(["git", "ls-files", "*.py"], cwd=root, check=True,
                         capture_output=True, text=True).stdout.split()
    return sorted(f for f in out
                  if not f.startswith(NOT_PRODUCT)
                  and not os.path.basename(f).startswith("test_")
                  and f not in NOT_PRODUCT_FILES)


def _silent(body):
    if len(body) != 1:
        return None
    stmt = body[0]
    if isinstance(stmt, ast.Pass):
        return "pass"
    if isinstance(stmt, ast.Continue):
        return "continue"
    if isinstance(stmt, ast.Return):
        if stmt.value is None:
            return "return"
        if isinstance(stmt.value, ast.Constant):
            return f"return {stmt.value.value!r}"
    return None


def scan(root=ROOT, files=None):
    """Return (path, line, function, exception, body) for each silent handler."""
    found = []
    for path in files or product_files(root):
        with open(os.path.join(root, path), encoding="utf-8") as fh:
            tree = ast.parse(fh.read())
        funcs = [(n.lineno, n.end_lineno, n.name) for n in ast.walk(tree)
                 if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
        for node in ast.walk(tree):
            if not isinstance(node, ast.Try):
                continue
            for handler in node.handlers:
                body = _silent(handler.body)
                if body is None:
                    continue
                inside = [(a, n) for (a, b, n) in funcs if a <= handler.lineno <= b]
                func = max(inside)[1] if inside else "<module>"
                exc = ast.unparse(handler.type) if handler.type else "bare"
                found.append((path, handler.lineno, func, exc, body))
    return sorted(found)


def main():
    for path, line, func, exc, body in scan():
        print(f"{path}:{line} {func} | except {exc}: {body}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
