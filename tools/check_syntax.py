"""Fail fast if any project .py file has a syntax error or tab indentation.

Run locally:  python tools/check_syntax.py
Runs automatically in CI (.github/workflows/syntax-check.yml) and
in Render's build step (render.yaml) so a broken file can never deploy.
"""
import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXCLUDE_DIRS = {
    ".git", "__pycache__", "venv", ".venv", "node_modules",
    "downloads", ".mypy_cache", ".pytest_cache",
}


def iter_py_files():
    for path in ROOT.rglob("*.py"):
        if any(part in EXCLUDE_DIRS for part in path.parts):
            continue
        yield path


def main() -> int:
    errors: list[str] = []
    checked = 0
    for path in sorted(iter_py_files()):
        rel = path.relative_to(ROOT)
        try:
            src = path.read_text(encoding="utf-8")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{rel}: cannot read file ({type(exc).__name__}: {exc})")
            continue
        checked += 1
        for lineno, line in enumerate(src.splitlines(), start=1):
            if line.startswith("\t"):
                errors.append(f"{rel}:{lineno}: tab indentation is not allowed (use 4 spaces)")
                break
        try:
            ast.parse(src, filename=str(rel))
        except SyntaxError as exc:
            errors.append(f"{rel}:{exc.lineno}: {exc.msg}")

    if errors:
        print("SYNTAX CHECK FAILED", file=sys.stderr)
        for err in errors:
            print(f" - {err}", file=sys.stderr)
        return 1

    print(f"Syntax OK: {checked} python files")
    return 0


if __name__ == "__main__":
    sys.exit(main())
