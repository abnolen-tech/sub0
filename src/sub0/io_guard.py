"""Safe read-only file input guard for Sub0."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

MAX_FILE_CHARS = 16_000

_SENSITIVE_EXTENSIONS: frozenset[str] = frozenset({".key", ".pem", ".p12", ".pfx", ".jks", ".keystore"})
_SENSITIVE_EXACT_NAMES: frozenset[str] = frozenset({"config.json", "local.properties"})
_SENSITIVE_NAME_PATTERN = re.compile(
    r"(credentials|secret|secrets|token|password|id_rsa|id_ed25519|qwen4-server-6800xt)",
    re.IGNORECASE,
)


class UnsafeFileAccessError(RuntimeError):
    """Raised when a file read violates path-traversal, secret-file, or size limits."""


def _is_sensitive_path(target: Path) -> bool:
    name = target.name
    lower_name = name.lower()
    if lower_name == ".env" or lower_name.startswith(".env."):
        return True
    if lower_name in _SENSITIVE_EXACT_NAMES:
        return True
    if target.suffix.lower() in _SENSITIVE_EXTENSIONS:
        return True
    if _SENSITIVE_NAME_PATTERN.search(lower_name):
        return True
    if any("qwen4-server-6800xt" in part.lower() for part in target.parts):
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

    max_bytes = max(0, int(max_chars)) * 4
    try:
        file_size = target.stat().st_size
    except OSError as exc:
        raise UnsafeFileAccessError(f"Unable to stat file '{path}': {exc}") from exc
    if file_size > max_bytes:
        raise UnsafeFileAccessError(
            f"File '{path}' is {file_size} bytes, exceeding the {max_chars}-character limit ({max_bytes} bytes)."
        )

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


def _run_git(args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    kwargs: dict[str, object] = {
        "cwd": str(cwd),
        "stdin": subprocess.DEVNULL,
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": 15,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        return subprocess.run(["git", *args], **kwargs)  # type: ignore[arg-type]
    except (OSError, subprocess.SubprocessError) as exc:
        raise UnsafeFileAccessError(f"Failed to run git diff: {exc}") from exc


def load_git_staged_diff(
    workspace_root: str | Path | None = None,
    *,
    max_chars: int = MAX_FILE_CHARS,
) -> str:
    """Read `git diff --staged`, blocking sensitive filenames and >16k chars."""
    root = Path(workspace_root or Path.cwd()).resolve()

    names_proc = _run_git(["diff", "--staged", "--name-only"], cwd=root)
    if names_proc.returncode != 0:
        detail = (names_proc.stderr or "").strip() or f"exit code {names_proc.returncode}"
        raise UnsafeFileAccessError(f"git diff --staged --name-only failed: {detail}")

    changed_paths = [line.strip() for line in names_proc.stdout.splitlines() if line.strip()]
    if not changed_paths:
        return ""

    for rel in changed_paths:
        if _is_sensitive_path(Path(rel)):
            raise UnsafeFileAccessError(
                f"Staged diff touches sensitive file '{Path(rel).name}' and is blocked."
            )

    diff_proc = _run_git(["diff", "--staged", "--no-color"], cwd=root)
    if diff_proc.returncode != 0:
        detail = (diff_proc.stderr or "").strip() or f"exit code {diff_proc.returncode}"
        raise UnsafeFileAccessError(f"git diff --staged failed: {detail}")

    diff_text = diff_proc.stdout
    if len(diff_text) > max_chars:
        raise UnsafeFileAccessError(
            f"Staged diff has {len(diff_text)} characters, exceeding the {max_chars}-character limit."
        )
    return diff_text
