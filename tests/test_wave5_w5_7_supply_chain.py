"""Behavioral tests for Wave 5 Phase W5-7: Supply-Chain Pin & CVE Floor Auditor (Epics 37-42)."""

from __future__ import annotations

from pathlib import Path

import pytest

from sub0.supply_chain_guard import (
    COMPROMISED_VERSIONS,
    DEC_2026_CVE_FLOORS,
    DependencyEntry,
    audit_all_repos,
    audit_repo_manifests,
    check_cve_floor_versions,
    evaluate_dependency,
    parse_dockerfile_text,
    parse_gradle_kts_text,
    parse_libs_versions_toml_text,
    parse_pyproject_text,
    parse_requirements_text,
    parse_version_tuple,
    specifier_allows_version,
)


def test_compromised_litellm_versions_blocked_explicitly() -> None:
    assert "1.82.7" in COMPROMISED_VERSIONS["litellm"]
    assert "1.82.8" in COMPROMISED_VERSIONS["litellm"]

    for bad in ("1.82.7", "1.82.8"):
        dep = DependencyEntry("r", "requirements.txt", "python", "litellm", f"=={bad}")
        findings = evaluate_dependency(dep)
        assert any(f.severity == "CRITICAL" and f.code == "COMPROMISED_VERSION" for f in findings)


@pytest.mark.parametrize(
    ("spec", "expected_blocked"),
    [
        ("==1.82.7", True),
        ("==1.82.8", True),
        (">=1.82.0,<1.83.0", True),
        (">=1.82.0,!=1.82.7,!=1.82.8", False),
        (">=1.84", False),
        ("==1.112.2", False),
        ("", True),
    ],
)
def test_litellm_specifier_range_audit(spec: str, expected_blocked: bool) -> None:
    dep = DependencyEntry("r", "pyproject.toml", "python", "litellm", spec)
    findings = evaluate_dependency(dep)
    has_crit = any(f.severity == "CRITICAL" for f in findings)
    assert has_crit is expected_blocked


@pytest.mark.parametrize(
    ("spec", "target", "expected"),
    [
        (">=1.84", "1.82.7", False),
        (">=1.84", "1.84.0", True),
        ("~=1.82.6", "1.82.7", True),
        ("~=1.82.6", "1.83.0", False),
        ("==1.82.*", "1.82.8", True),
        ("!=1.82.7", "1.82.7", False),
    ],
)
def test_specifier_allows_version_edge_cases(spec: str, target: str, expected: bool) -> None:
    assert specifier_allows_version(spec, target) is expected


def test_parse_version_tuple_handles_semver_calver_and_llamacpp_build() -> None:
    assert parse_version_tuple("2026.12.2") == (2026, 12, 2)
    assert parse_version_tuple("v1.11.0") == (1, 11, 0)
    assert parse_version_tuple("b12658") == (12658,)
    assert parse_version_tuple("b13267") > parse_version_tuple("b12658")


def test_dec_2026_cve_floors_pass_at_exact_floor() -> None:
    exact = {
        "home_assistant_core": "2026.12.2",
        "go2rtc": "1.11.0",
        "eufy_mega_security": "0.1.317",
        "tailscale": "1.106.5",
        "llama_cpp": "b12658",
    }
    assert check_cve_floor_versions(exact) == []
    assert set(DEC_2026_CVE_FLOORS.keys()) == set(exact.keys())


@pytest.mark.parametrize(
    ("pkg", "bad_ver"),
    [
        ("home_assistant_core", "2026.12.1"),
        ("home-assistant", "2026.11.3"),
        ("go2rtc", "1.10.9"),
        ("eufy-mega-security", "0.1.316"),
        ("tailscale", "1.106.4"),
        ("llama.cpp", "b12657"),
    ],
)
def test_dec_2026_cve_floors_flag_vulnerable_versions(pkg: str, bad_ver: str) -> None:
    findings = check_cve_floor_versions({pkg: bad_ver})
    assert len(findings) == 1
    assert findings[0].severity == "CRITICAL"
    assert findings[0].code == "BELOW_CVE_FLOOR"


def test_parsers_cover_requirements_pyproject_gradle_toml_and_docker() -> None:
    reqs = parse_requirements_text(
        "# comment\nrequests==2.32.3\nbarepkg\n-r other.txt\nhttpx[http2]>=0.27.0\n",
        repo="demo",
        file_label="requirements.txt",
    )
    assert [e.name for e in reqs] == ["requests", "barepkg", "httpx"]

    pyproj = parse_pyproject_text(
        '[project]\nname="x"\ndependencies=["pydantic>=2.7.0", "litellm>=1.84"]\n'
        '[project.optional-dependencies]\ndev=["pytest>=8.0.0"]\n',
        repo="demo",
        file_label="pyproject.toml",
    )
    assert len(pyproj) == 3

    gradle = parse_gradle_kts_text(
        'dependencies {\n  implementation("com.squareup.okhttp3:okhttp:4.12.0")\n'
        '  testImplementation("junit:junit:+")\n  // implementation("a:b:1.0")\n}\n',
        repo="demo",
        file_label="build.gradle.kts",
    )
    assert len(gradle) == 2
    assert any(
        f.code == "DYNAMIC_GRADLE_VERSION"
        for dep in gradle
        for f in evaluate_dependency(dep)
    )

    catalog = parse_libs_versions_toml_text(
        '[versions]\nokhttp = "4.12.0"\njunit = "4.13.2"\n',
        repo="demo",
        file_label="gradle/libs.versions.toml",
    )
    assert len(catalog) == 2

    docker = parse_dockerfile_text(
        "FROM python:3.12-slim\nFROM alpine:latest\nFROM ubuntu\nFROM scratch\nFROM busybox@sha256:abc123\n",
        repo="demo",
        file_label="Dockerfile",
    )
    assert len(docker) == 4
    docker_warnings = [f for d in docker for f in evaluate_dependency(d) if f.code == "UNPINNED_DOCKER_IMAGE"]
    assert len(docker_warnings) == 2


def test_audit_repo_manifests_flags_unpinned_and_compromised_in_temp_repo(tmp_path: Path) -> None:
    (tmp_path / "requirements.txt").write_text("litellm==1.82.7\nfoo\nbar==1.0.0\n", encoding="utf-8")
    (tmp_path / "Dockerfile").write_text("FROM python:latest\n", encoding="utf-8")
    _entries, findings, fcount = audit_repo_manifests(tmp_path, repo_name="tmp")
    assert fcount == 2
    codes = {f.code for f in findings}
    assert "COMPROMISED_VERSION" in codes
    assert "UNPINNED_DEPENDENCY" in codes
    assert "UNPINNED_DOCKER_IMAGE" in codes


def test_audit_all_repos_workspace_has_zero_blocking_violations() -> None:
    report = audit_all_repos()
    assert report["ok"] is True
    assert report["violation_count"] == 0
    assert report["files_scanned"] >= 3
    assert "zero-cost-orchestrator" in report["repos_scanned"]
    assert report["compromised_blocklist"]["litellm"] == ["1.82.7", "1.82.8"]


def test_strict_pins_mode_promotes_unpinned_advisories(tmp_path: Path) -> None:
    repo = tmp_path / "sample"
    repo.mkdir()
    (repo / "requirements.txt").write_text("pkg_no_pin\n", encoding="utf-8")
    non_strict = audit_all_repos(scratch_root=tmp_path, repos=("sample",), strict_pins=False)
    strict = audit_all_repos(scratch_root=tmp_path, repos=("sample",), strict_pins=True)
    assert non_strict["ok"] is True
    assert non_strict["advisory_count"] == 1
    assert strict["ok"] is False
    assert strict["violation_count"] == 1
