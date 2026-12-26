"""Unit tests for Sub0 safe read-only I/O guard and --task workflow routing."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sub0.agent import build_agent_tree
from sub0.cli import main as sub0_main
from sub0.config import load_config
from sub0.io_guard import MAX_FILE_CHARS, UnsafeFileAccessError, load_safe_text_file
from sub0.telemetry import load_runs


def test_load_safe_text_file_enforces_16k_char_cap(tmp_path: Path) -> None:
    ok_file = tmp_path / "ok.py"
    ok_file.write_text("x" * MAX_FILE_CHARS, encoding="utf-8")
    assert len(load_safe_text_file("ok.py", workspace_root=tmp_path)) == MAX_FILE_CHARS

    too_big = tmp_path / "too_big.py"
    too_big.write_text("x" * (MAX_FILE_CHARS + 1), encoding="utf-8")
    with pytest.raises(UnsafeFileAccessError, match="16000-character limit"):
        load_safe_text_file("too_big.py", workspace_root=tmp_path)


@pytest.mark.parametrize(
    "filename",
    [
        ".env",
        ".env.local",
        ".env.production",
        "private.key",
        "cert.pem",
        "credentials.json",
        "my_secret.txt",
        "auth_token.txt",
    ],
)
def test_load_safe_text_file_blocks_sensitive_files(
    tmp_path: Path,
    filename: str,
) -> None:
    secret_file = tmp_path / filename
    secret_file.write_text("TOP_SECRET=123", encoding="utf-8")
    with pytest.raises(UnsafeFileAccessError, match="sensitive file"):
        load_safe_text_file(filename, workspace_root=tmp_path)


def test_load_safe_text_file_blocks_path_traversal(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("outside data", encoding="utf-8")

    with pytest.raises(UnsafeFileAccessError, match="escapes workspace root"):
        load_safe_text_file("../outside.txt", workspace_root=workspace)


@pytest.mark.parametrize(
    ("task", "expected_phrase"),
    [
        ("general", "central zero-cost orchestrator"),
        ("code-review", "code-review mode"),
        ("csv-compare", "csv-compare mode"),
    ],
)
def test_task_routing_tailors_root_instructions(task: str, expected_phrase: str) -> None:
    env = {"GOOGLE_GENAI_USE_VERTEXAI": "FALSE"}
    cfg = load_config(env=env)
    tree = build_agent_tree(cfg, task=task, env=env, check_ollama=False)
    assert expected_phrase in str(tree.instruction)
    sub_names = {s.name for s in tree.sub_agents}
    assert sub_names == {"groq_fast_worker", "openrouter_free_worker"}


def test_cli_file_blocks_sensitive_and_records_task_in_telemetry(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("GOOGLE_GENAI_USE_VERTEXAI", "FALSE")

    # Sensitive file fails fast before any API call
    exit_code = sub0_main(["--file", ".env", "--task", "code-review"])
    assert exit_code == 2
    assert "[IO_BLOCKED]" in capsys.readouterr().err

    # Dry-run with --task records task type into telemetry (works from any CWD)
    monkeypatch.chdir(Path(__file__).resolve().parent.parent)
    runs_file = tmp_path / "runs.jsonl"
    assert (
        sub0_main(
            ["--file", "examples/sample_buggy.py", "--task", "code-review", "--dry-run"],
            telemetry_path=runs_file,
        )
        == 0
    )
    dry_out = json.loads(capsys.readouterr().out)
    assert dry_out["task"] == "code-review"

    records = load_runs(runs_file)
    assert len(records) == 1
    assert records[0]["task"] == "code-review"
    assert records[0]["zero_cost_verified"] is True
