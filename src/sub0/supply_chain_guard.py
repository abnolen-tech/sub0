"""Supply-Chain Pin & Dec 2026 CVE Floor Auditor (Wave 5 Phase W5-7, Epics 37-42).

Pure stdlib only. Zero paid API calls, zero network fetches, zero secret reads.
Scans across all 6 Zero-Suite repositories:
  - requirements*.txt
  - pyproject.toml
  - build.gradle.kts / libs.versions.toml
  - Dockerfile*

Detects:
  - Unpinned or floating dependencies (advisory warning unless strict_pins=True)
  - Known compromised packages (explicitly blocking litellm 1.82.7 / 1.82.8)
  - Violations of Dec 2026 CVE minimum version floors:
      * home_assistant_core >= 2026.12.2
      * go2rtc >= 1.11.0
      * eufy_mega_security >= 0.1.317
      * tailscale >= 1.106.5
      * llama_cpp >= b12658
"""

from __future__ import annotations

import json
import re
import sys
import tomllib
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

SCRATCH_ROOT = Path(r"C:\Users\1\.gemini\antigravity\scratch")
DEFAULT_REPOS: tuple[str, ...] = (
    "Sub0",
    "zero-cost-orchestrator",
    "Touch0",
    "Vehicle0",
    "resume-builder",
    "research-pilot",
)
SKIP_DIRS: frozenset[str] = frozenset(
    {".git", ".venv", "venv", "node_modules", "__pycache__", "build", ".gradle", ".pytest_cache", ".tmp"}
)

COMPROMISED_VERSIONS: dict[str, frozenset[str]] = {
    "litellm": frozenset({"1.82.7", "1.82.8"}),
}

DEC_2026_CVE_FLOORS: dict[str, str] = {
    "home_assistant_core": "2026.12.2",
    "go2rtc": "1.11.0",
    "eufy_mega_security": "0.1.317",
    "tailscale": "1.106.5",
    "llama_cpp": "b12658",
}

_CVE_ALIASES: dict[str, str] = {
    "homeassistant": "home_assistant_core",
    "home-assistant": "home_assistant_core",
    "home_assistant": "home_assistant_core",
    "home_assistant_core": "home_assistant_core",
    "home-assistant-core": "home_assistant_core",
    "go2rtc": "go2rtc",
    "eufy-mega-security": "eufy_mega_security",
    "eufy_mega_security": "eufy_mega_security",
    "tailscale": "tailscale",
    "llama.cpp": "llama_cpp",
    "llama-cpp": "llama_cpp",
    "llama_cpp": "llama_cpp",
    "llama-server": "llama_cpp",
}

_PEP508_RE = re.compile(
    r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*(?:\[[^\]]*\])?\s*(.*?)(?:\s*;.*)?$"
)
_CLAUSE_RE = re.compile(r"(===|==|~=|!=|<=|>=|<|>)\s*([A-Za-z0-9._*+-]+)")
_GRADLE_DEP_RE = re.compile(
    r"""["']([A-Za-z0-9_.-]+:[A-Za-z0-9_.-]+):([^"']+)["']"""
)
_DOCKER_FROM_RE = re.compile(r"^\s*FROM\s+(?:--[^\s]+\s+)*(\S+)", re.IGNORECASE)


def _normalize_pkg(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name.strip().lower())


def parse_version_tuple(raw: str) -> tuple[int, ...]:
    """Parse SemVer / CalVer / llama.cpp 'bNNNN' build strings into comparable int tuples."""
    s = raw.strip().lower()
    if s.startswith("v") and len(s) > 1 and s[1].isdigit():
        s = s[1:]
    if s.startswith("b") and len(s) > 1 and s[1:].isdigit():
        return (int(s[1:]),)
    nums = [int(m) for m in re.findall(r"\d+", s)]
    return tuple(nums) if nums else (0,)


def _cmp_versions(a: str, b: str) -> int:
    ta = parse_version_tuple(a)
    tb = parse_version_tuple(b)
    max_len = max(len(ta), len(tb))
    pa = ta + (0,) * (max_len - len(ta))
    pb = tb + (0,) * (max_len - len(tb))
    if pa < pb:
        return -1
    if pa > pb:
        return 1
    return 0


def specifier_allows_version(spec: str, target_version: str) -> bool:
    """Return True if a PEP 440 style specifier string allows `target_version`."""
    cleaned = spec.strip()
    if not cleaned:
        return True
    clauses = _CLAUSE_RE.findall(cleaned)
    if not clauses:
        return True
    for op, ver in clauses:
        if op in {"==", "==="}:
            if ver.endswith(".*"):
                prefix = ver[:-2]
                if not (target_version == prefix or target_version.startswith(prefix + ".")):
                    return False
            elif _cmp_versions(target_version, ver) != 0:
                return False
        elif op == "!=":
            if ver.endswith(".*"):
                prefix = ver[:-2]
                if target_version == prefix or target_version.startswith(prefix + "."):
                    return False
            elif _cmp_versions(target_version, ver) == 0:
                return False
        elif op == ">=":
            if _cmp_versions(target_version, ver) < 0:
                return False
        elif op == ">":
            if _cmp_versions(target_version, ver) <= 0:
                return False
        elif op == "<=":
            if _cmp_versions(target_version, ver) > 0:
                return False
        elif op == "<":
            if _cmp_versions(target_version, ver) >= 0:
                return False
        elif op == "~=":
            t_target = parse_version_tuple(target_version)
            t_ver = parse_version_tuple(ver)
            if _cmp_versions(target_version, ver) < 0:
                return False
            if len(t_ver) >= 2 and t_target[: len(t_ver) - 1] != t_ver[: len(t_ver) - 1]:
                return False
    return True


def _extract_lower_bound(spec: str) -> tuple[str | None, bool]:
    """Extract (version, is_exact_pin) from specifier string."""
    clauses = _CLAUSE_RE.findall(spec or "")
    for op, ver in clauses:
        if op in {"==", "==="} and not ver.endswith(".*"):
            return ver, True
    for op, ver in clauses:
        if op in {">=", "~="}:
            return ver, False
    return None, False


@dataclass(frozen=True)
class DependencyEntry:
    repo: str
    file: str
    ecosystem: str
    name: str
    specifier: str
    line_no: int = 0


@dataclass(frozen=True)
class SupplyChainFinding:
    severity: str
    code: str
    repo: str
    file: str
    package: str
    specifier: str
    message: str
    line_no: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def parse_requirements_text(text: str, *, repo: str, file_label: str) -> list[DependencyEntry]:
    entries: list[DependencyEntry] = []
    for line_no, raw in enumerate(text.splitlines(), start=1):
        line = raw.split("#", 1)[0].strip()
        if not line or line.startswith(("-", "--")):
            continue
        match = _PEP508_RE.match(line)
        if not match:
            continue
        entries.append(
            DependencyEntry(
                repo=repo,
                file=file_label,
                ecosystem="python",
                name=match.group(1),
                specifier=match.group(2).strip(),
                line_no=line_no,
            )
        )
    return entries


def parse_pyproject_text(text: str, *, repo: str, file_label: str) -> list[DependencyEntry]:
    entries: list[DependencyEntry] = []
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return entries

    project = data.get("project") or {}
    deps: list[str] = list(project.get("dependencies") or [])
    opt_deps = project.get("optional-dependencies") or {}
    if isinstance(opt_deps, dict):
        for group_list in opt_deps.values():
            if isinstance(group_list, list):
                deps.extend(str(x) for x in group_list)

    for raw in deps:
        line = str(raw).strip()
        match = _PEP508_RE.match(line)
        if not match:
            continue
        entries.append(
            DependencyEntry(
                repo=repo,
                file=file_label,
                ecosystem="python",
                name=match.group(1),
                specifier=match.group(2).strip(),
            )
        )
    return entries


def parse_gradle_kts_text(text: str, *, repo: str, file_label: str) -> list[DependencyEntry]:
    entries: list[DependencyEntry] = []
    for line_no, raw in enumerate(text.splitlines(), start=1):
        stripped = raw.strip()
        if stripped.startswith("//"):
            continue
        for match in _GRADLE_DEP_RE.finditer(raw):
            entries.append(
                DependencyEntry(
                    repo=repo,
                    file=file_label,
                    ecosystem="gradle",
                    name=match.group(1),
                    specifier=match.group(2).strip(),
                    line_no=line_no,
                )
            )
    return entries


def parse_libs_versions_toml_text(text: str, *, repo: str, file_label: str) -> list[DependencyEntry]:
    entries: list[DependencyEntry] = []
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return entries
    versions = data.get("versions") or {}
    if isinstance(versions, dict):
        for key, val in versions.items():
            if isinstance(val, str):
                entries.append(
                    DependencyEntry(
                        repo=repo,
                        file=file_label,
                        ecosystem="gradle_catalog",
                        name=str(key),
                        specifier=f"=={val.strip()}",
                    )
                )
    return entries


def parse_dockerfile_text(text: str, *, repo: str, file_label: str) -> list[DependencyEntry]:
    entries: list[DependencyEntry] = []
    for line_no, raw in enumerate(text.splitlines(), start=1):
        stripped = raw.strip()
        if stripped.startswith("#"):
            continue
        m = _DOCKER_FROM_RE.match(stripped)
        if not m:
            continue
        image_ref = m.group(1)
        if image_ref.lower() == "scratch":
            continue
        if "@sha256:" in image_ref:
            img, digest = image_ref.split("@", 1)
            entries.append(
                DependencyEntry(
                    repo=repo,
                    file=file_label,
                    ecosystem="docker",
                    name=img,
                    specifier=f"@{digest}",
                    line_no=line_no,
                )
            )
        elif ":" in image_ref.rsplit("/", 1)[-1]:
            img, tag = image_ref.rsplit(":", 1)
            entries.append(
                DependencyEntry(
                    repo=repo,
                    file=file_label,
                    ecosystem="docker",
                    name=img,
                    specifier=f":{tag}",
                    line_no=line_no,
                )
            )
        else:
            entries.append(
                DependencyEntry(
                    repo=repo,
                    file=file_label,
                    ecosystem="docker",
                    name=image_ref,
                    specifier="",
                    line_no=line_no,
                )
            )
    return entries


def evaluate_dependency(entry: DependencyEntry) -> list[SupplyChainFinding]:
    """Audit a single parsed dependency entry for compromised versions, CVE floors, and pinning."""
    findings: list[SupplyChainFinding] = []
    norm = _normalize_pkg(entry.name)

    # 1. Compromised package check (CRITICAL)
    bad_versions = COMPROMISED_VERSIONS.get(norm)
    if bad_versions:
        if entry.ecosystem == "python":
            clauses = _CLAUSE_RE.findall(entry.specifier)
            explicit_exclusions = {
                ver for op, ver in clauses if op == "!="
            }
            for bad in sorted(bad_versions):
                if bad in explicit_exclusions:
                    continue
                if entry.specifier and specifier_allows_version(entry.specifier, bad):
                    findings.append(
                        SupplyChainFinding(
                            severity="CRITICAL",
                            code="COMPROMISED_VERSION",
                            repo=entry.repo,
                            file=entry.file,
                            package=entry.name,
                            specifier=entry.specifier,
                            message=(
                                f"Specifier {entry.specifier!r} allows compromised {entry.name}=={bad}. "
                                "Pin above the compromised release or add explicit exclusion."
                            ),
                            line_no=entry.line_no,
                        )
                    )
                elif not entry.specifier:
                    findings.append(
                        SupplyChainFinding(
                            severity="CRITICAL",
                            code="COMPROMISED_VERSION_UNPINNED",
                            repo=entry.repo,
                            file=entry.file,
                            package=entry.name,
                            specifier="(unpinned)",
                            message=(
                                f"Unpinned {entry.name} could resolve to compromised versions "
                                f"{sorted(bad_versions)}."
                            ),
                            line_no=entry.line_no,
                        )
                    )

    # 2. CVE floor check (CRITICAL)
    cve_norm = _normalize_pkg(entry.name.rsplit("/", 1)[-1]) if entry.ecosystem == "docker" else norm
    canonical_cve = _CVE_ALIASES.get(cve_norm) or _CVE_ALIASES.get(cve_norm.replace("-", "_"))
    if canonical_cve and canonical_cve in DEC_2026_CVE_FLOORS:
        floor_ver = DEC_2026_CVE_FLOORS[canonical_cve]
        bound_ver, _is_exact = _extract_lower_bound(entry.specifier)
        if bound_ver is None and entry.specifier.startswith(":"):
            bound_ver = entry.specifier[1:]
        below_floor_flagged = False
        if (
            bound_ver is not None
            and any(ch.isdigit() for ch in bound_ver)
            and _cmp_versions(bound_ver, floor_ver) < 0
        ):
            below_floor_flagged = True
            findings.append(
                SupplyChainFinding(
                    severity="CRITICAL",
                    code="BELOW_CVE_FLOOR",
                    repo=entry.repo,
                    file=entry.file,
                    package=entry.name,
                    specifier=entry.specifier,
                    message=f"{entry.name} ({bound_ver}) is below Dec 2026 CVE floor >= {floor_ver}.",
                    line_no=entry.line_no,
                )
            )
        if not below_floor_flagged and entry.specifier:
            for op, ver in _CLAUSE_RE.findall(entry.specifier):
                if (op == "<" and _cmp_versions(ver, floor_ver) <= 0) or (
                    op == "<=" and _cmp_versions(ver, floor_ver) < 0
                ):
                    findings.append(
                        SupplyChainFinding(
                            severity="CRITICAL",
                            code="BELOW_CVE_FLOOR",
                            repo=entry.repo,
                            file=entry.file,
                            package=entry.name,
                            specifier=entry.specifier,
                            message=(
                                f"{entry.name} upper bound ({op}{ver}) sits below "
                                f"Dec 2026 CVE floor >= {floor_ver}."
                            ),
                            line_no=entry.line_no,
                        )
                    )
                    break

    # 3. Pinning check (WARNING / advisory)
    if entry.ecosystem == "python":
        if not entry.specifier:
            findings.append(
                SupplyChainFinding(
                    severity="WARNING",
                    code="UNPINNED_DEPENDENCY",
                    repo=entry.repo,
                    file=entry.file,
                    package=entry.name,
                    specifier="(none)",
                    message=f"Python package {entry.name} has no version pin or lower bound.",
                    line_no=entry.line_no,
                )
            )
        elif not any(op in {"==", "===", ">=", "~="} for op, _ in _CLAUSE_RE.findall(entry.specifier)):
            findings.append(
                SupplyChainFinding(
                    severity="WARNING",
                    code="MISSING_EXACT_OR_FLOOR_PIN",
                    repo=entry.repo,
                    file=entry.file,
                    package=entry.name,
                    specifier=entry.specifier,
                    message=f"Python package {entry.name} ({entry.specifier}) lacks == or >= bound.",
                    line_no=entry.line_no,
                )
            )
    elif entry.ecosystem == "gradle":
        if "+" in entry.specifier or entry.specifier.lower().startswith("latest"):
            findings.append(
                SupplyChainFinding(
                    severity="WARNING",
                    code="DYNAMIC_GRADLE_VERSION",
                    repo=entry.repo,
                    file=entry.file,
                    package=entry.name,
                    specifier=entry.specifier,
                    message=f"Gradle dependency {entry.name}:{entry.specifier} uses a dynamic version.",
                    line_no=entry.line_no,
                )
            )
    elif entry.ecosystem == "docker":
        if not entry.specifier or entry.specifier.lower() == ":latest":
            findings.append(
                SupplyChainFinding(
                    severity="WARNING",
                    code="UNPINNED_DOCKER_IMAGE",
                    repo=entry.repo,
                    file=entry.file,
                    package=entry.name,
                    specifier=entry.specifier or "(none)",
                    message=f"Docker image {entry.name} is missing a pinned tag or digest.",
                    line_no=entry.line_no,
                )
            )

    return findings


def check_cve_floor_versions(observed_versions: Mapping[str, str]) -> list[SupplyChainFinding]:
    """Compare observed runtime/stack versions against Dec 2026 CVE minimum floors."""
    findings: list[SupplyChainFinding] = []
    for raw_name, raw_ver in observed_versions.items():
        norm = _normalize_pkg(raw_name)
        canonical = _CVE_ALIASES.get(norm) or _CVE_ALIASES.get(norm.replace("-", "_")) or raw_name
        floor = DEC_2026_CVE_FLOORS.get(canonical)
        if not floor:
            continue
        ver_str = str(raw_ver or "").strip()
        if not ver_str or _cmp_versions(ver_str, floor) < 0:
            findings.append(
                SupplyChainFinding(
                    severity="CRITICAL",
                    code="BELOW_CVE_FLOOR",
                    repo="stack-policy",
                    file="DEC_2026_CVE_FLOORS",
                    package=canonical,
                    specifier=ver_str or "(missing)",
                    message=f"{canonical} observed version {ver_str!r} violates Dec 2026 CVE floor >= {floor}.",
                )
            )
    return findings


def _is_manifest_file(path: Path) -> bool:
    name = path.name
    if re.match(r"^requirements.*\.txt$", name, re.IGNORECASE):
        return True
    if name in {"pyproject.toml", "build.gradle.kts", "libs.versions.toml"}:
        return True
    if name.startswith("Dockerfile"):
        return True
    return False


def audit_repo_manifests(repo_root: Path, *, repo_name: str | None = None) -> tuple[list[DependencyEntry], list[SupplyChainFinding], int]:
    """Scan a single repository for dependency manifests and evaluate findings."""
    rname = repo_name or repo_root.name
    entries: list[DependencyEntry] = []
    findings: list[SupplyChainFinding] = []
    files_scanned = 0

    if not repo_root.is_dir():
        return entries, findings, files_scanned

    for path in sorted(repo_root.rglob("*")):
        if not path.is_file():
            continue
        if any(part in SKIP_DIRS for part in path.relative_to(repo_root).parts):
            continue
        if not _is_manifest_file(path):
            continue
        files_scanned += 1
        rel = str(path.relative_to(repo_root)).replace("\\", "/")
        text = path.read_text(encoding="utf-8", errors="replace")
        if re.match(r"^requirements.*\.txt$", path.name, re.IGNORECASE):
            parsed = parse_requirements_text(text, repo=rname, file_label=rel)
        elif path.name == "pyproject.toml":
            parsed = parse_pyproject_text(text, repo=rname, file_label=rel)
        elif path.name == "build.gradle.kts":
            parsed = parse_gradle_kts_text(text, repo=rname, file_label=rel)
        elif path.name == "libs.versions.toml":
            parsed = parse_libs_versions_toml_text(text, repo=rname, file_label=rel)
        else:
            parsed = parse_dockerfile_text(text, repo=rname, file_label=rel)

        entries.extend(parsed)
        for dep in parsed:
            findings.extend(evaluate_dependency(dep))

    return entries, findings, files_scanned


def audit_all_repos(
    *,
    scratch_root: Path = SCRATCH_ROOT,
    repos: tuple[str, ...] = DEFAULT_REPOS,
    observed_stack_versions: Mapping[str, str] | None = None,
    strict_pins: bool = False,
) -> dict[str, Any]:
    """Run full cross-repo supply-chain pin and Dec 2026 CVE floor audit."""
    all_entries: list[DependencyEntry] = []
    all_findings: list[SupplyChainFinding] = []
    total_files = 0
    repos_scanned: list[str] = []

    for name in repos:
        repo_path = scratch_root / name
        if not repo_path.is_dir():
            continue
        repos_scanned.append(name)
        entries, findings, fcount = audit_repo_manifests(repo_path, repo_name=name)
        all_entries.extend(entries)
        all_findings.extend(findings)
        total_files += fcount

    if observed_stack_versions:
        all_findings.extend(check_cve_floor_versions(observed_stack_versions))

    blocking = [
        f for f in all_findings if f.severity == "CRITICAL" or (strict_pins and f.severity == "WARNING")
    ]
    advisories = [f for f in all_findings if f not in blocking]

    return {
        "schema_version": 5,
        "checked_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "repos_scanned": repos_scanned,
        "files_scanned": total_files,
        "dependencies_audited": len(all_entries),
        "cve_floors": dict(DEC_2026_CVE_FLOORS),
        "compromised_blocklist": {k: sorted(v) for k, v in COMPROMISED_VERSIONS.items()},
        "violation_count": len(blocking),
        "advisory_count": len(advisories),
        "blocking_violations": [f.to_dict() for f in blocking],
        "advisory_warnings": [f.to_dict() for f in advisories],
        "ok": len(blocking) == 0,
    }


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    strict = "--strict-pins" in args
    report = audit_all_repos(strict_pins=strict)
    if "--json" in args:
        print(json.dumps(report, indent=2))
    else:
        print(
            f"{'PASS' if report['ok'] else 'FAIL'}: supply_chain_guard "
            f"repos={len(report['repos_scanned'])} files={report['files_scanned']} "
            f"deps={report['dependencies_audited']} violations={report['violation_count']} "
            f"advisories={report['advisory_count']}"
        )
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
