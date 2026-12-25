"""Wave 1 Batch 20 Sub0 mypy strict policy & runtime ALTER TABLE ban (IDs 760, 761).

Pure Python 3 stdlib only. Zero live sockets/API calls, zero .env/secret reads.
Covers Master 1500 Wave 1 IDs: 760, 761.
"""

from __future__ import annotations

import pathlib
import re
from typing import Any

# ID 760: Modules targeted for strict mypy checking.
MYPY_STRICT_TARGETS: tuple[str, ...] = (
    "src/sub0/config.py",
    "src/sub0/io_guard.py",
    "src/sub0/privacy.py",
    "src/sub0/safety_guards.py",
    "src/sub0/wave1_batch16_security.py",
)

_ALTER_TABLE_RE = re.compile(r"\bALTER\s+TABLE\b", re.IGNORECASE)


def build_mypy_strict_config() -> dict[str, Any]:
    """Return canonical strict mypy flags for Sub0 safety/API modules (ID 760)."""
    return {
        "strict": True,
        "disallow_untyped_defs": True,
        "warn_return_any": True,
        "no_implicit_optional": True,
        "targets": list(MYPY_STRICT_TARGETS),
    }


def scan_disallowed_runtime_alter_table(src_dir: str | pathlib.Path) -> list[str]:
    """Ban ad-hoc runtime ALTER TABLE statements in src/ (require Alembic) (ID 761)."""
    root = pathlib.Path(src_dir)
    hits: list[str] = []
    for py_file in sorted(root.rglob("*.py")):
        if py_file.name == "wave1_batch20_guards.py":
            continue
        text = py_file.read_text(encoding="utf-8", errors="ignore")
        if _ALTER_TABLE_RE.search(text):
            hits.append(str(py_file.relative_to(root)))
    return hits
