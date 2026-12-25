"""Pure-stdlib line coverage gate for Sub0 safety modules (Master 1500 ID 109).

Avoids third-party pytest-cov dependencies so it works offline inside the uv venv.
"""

from __future__ import annotations

import ast
import sys
import trace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT / "src"
DEFAULT_MODULES = (
    SRC_DIR / "sub0" / "safety_guards.py",
    SRC_DIR / "sub0" / "io_guard.py",
)


def executable_lines(py_path: Path) -> set[int]:
    """Return executable statement lines inside functions/methods (excludes import/def headers)."""
    tree = ast.parse(py_path.read_text(encoding="utf-8-sig"), filename=str(py_path))
    lines: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for child in ast.walk(node):
                if child is node:
                    continue
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    continue
                if isinstance(child, ast.stmt) and hasattr(child, "lineno"):
                    if (
                        isinstance(child, ast.Expr)
                        and isinstance(child.value, ast.Constant)
                        and isinstance(child.value.value, str)
                    ):
                        continue
                    lines.add(child.lineno)
    return lines


def measure_safety_coverage(target_files: tuple[Path, ...] = DEFAULT_MODULES, threshold: float = 85.0) -> dict[str, object]:
    import pytest

    tracer = trace.Trace(count=True, trace=False)
    # Run targeted unit tests exercising safety_guards and io_guard.
    rc = tracer.runfunc(
        pytest.main,
        [
            "-q",
            "-p",
            "no:cacheprovider",
            str(ROOT / "tests" / "test_wave0_sub0.py"),
            str(ROOT / "tests" / "test_io_guard.py"),
        ],
    )
    results = tracer.results()
    resolved_targets = {str(p.resolve()): p for p in target_files}
    hit_map: dict[str, set[int]] = {k: set() for k in resolved_targets}
    for (fname, lineno), count in results.counts.items():
        if count <= 0:
            continue
        key = str(Path(fname).resolve())
        if key in hit_map:
            hit_map[key].add(lineno)

    modules: dict[str, dict[str, object]] = {}
    total_exec = 0
    total_hit = 0
    for key, path in resolved_targets.items():
        exec_set = executable_lines(path)
        hit_set = exec_set & hit_map[key]
        pct = (len(hit_set) / len(exec_set) * 100.0) if exec_set else 100.0
        total_exec += len(exec_set)
        total_hit += len(hit_set)
        modules[path.name] = {
            "executable": len(exec_set),
            "hit": len(hit_set),
            "coverage_pct": round(pct, 2),
        }

    overall_pct = (total_hit / total_exec * 100.0) if total_exec else 100.0
    return {
        "pytest_exit_code": int(rc),
        "threshold_pct": float(threshold),
        "overall_coverage_pct": round(overall_pct, 2),
        "passed": int(rc) == 0 and overall_pct >= float(threshold),
        "modules": modules,
    }


def main(argv: list[str] | None = None) -> int:
    threshold = 85.0
    if argv and len(argv) >= 2 and argv[0] == "--threshold":
        threshold = float(argv[1])
    report = measure_safety_coverage(threshold=threshold)
    print(f"Safety coverage: {report['overall_coverage_pct']}% (threshold {threshold}%)")
    for name, info in report["modules"].items():  # type: ignore[union-attr]
        print(f"  {name}: {info['hit']}/{info['executable']} ({info['coverage_pct']}%)")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
