"""Safe read-only file input guard for Sub0."""

from __future__ import annotations

import re
from pathlib import Path

MAX_FILE_CHARS = 16_000

_SENSITIVE_EXTENSIONS: frozenset[str] = frozenset({".key", ".pem", ".p12", ".pfx", ".jks"})
_SENSITIVE_NAME_PATTERN = re.compile(
    r"(credentials|secret|secrets|token|password|id_rsa|id_ed25519)",
    re.IGNORECASE,
)


class UnsafeFileAccessError(RuntimeError):
    """Raised when a file read violates path-traversal, secret-file, or size limits."""


def _is_sensitive_path(target: Path) -> bool:
    name = target.name
    lower_name = name.lower()
    if lower_name == ".env" or lower_name.startswith(".env."):
        return True
    if target.suffix.lower() in _SENSITIVE_EXTENSIONS:
        return True
    if _SENSITIVE_NAME_PATTERN.search(lower_name):
        return True
    return False


def load_safe_text_file(
    path: str | Path,
    workspace_root: str | Path | None = None,
    *,
    max_chars: int = MAX_FILE_CHARS,
) -> str:
    """Read a text file inside workspace_root, blocking secrets, traversal, and >16k chars."""
    root = Path(workspace_root or Path.cwd()).resolve()
    raw_path = Path(path)
    candidate = raw_path if raw_path.is_absolute() else (root / raw_path)
    target = candidate.resolve()

    try:
        target.relative_to(root)
    except ValueError as exc:
        raise UnsafeFileAccessError(
            f"Path '{path}' escapes workspace root '{root}' and is blocked."
        ) from exc

    if _is_sensitive_path(target):
        raise UnsafeFileAccessError(
            f"Access to sensitive file '{target.name}' is blocked."
        )

    if not target.exists() or not target.is_file():
        raise UnsafeFileAccessError(f"File not found: '{path}'.")

    try:
        content = target.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise UnsafeFileAccessError(
            f"File '{path}' is not valid UTF-8 text."
        ) from exc

    if len(content) > max_chars:
        raise UnsafeFileAccessError(
            f"File '{path}' has {len(content)} characters, exceeding the {max_chars}-character limit."
        )

    return content
