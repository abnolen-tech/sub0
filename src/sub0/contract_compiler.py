"""AST-based cross-repo contract compiler for Zero-Suite (Wave 4 Phase S7, Epics 37–39).

Parses:
  - Python dataclasses / Pydantic BaseModels via `ast`
  - Kotlin `data class` DTOs in `fold-touch-agent`
  - Hub0 YAML dashboard/profile manifests in `command-center/drafts/`

Emits unified `_blueprints/contract_graph.json` with drift error checks.
"""

from __future__ import annotations

import ast
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCRATCH_ROOT = Path(r"C:\Users\1\.gemini\antigravity\scratch")
DEFAULT_GRAPH_PATH = SCRATCH_ROOT / "_blueprints" / "contract_graph.json"

_KT_DATA_CLASS_RE = re.compile(
    r"(?:^|\n)\s*(?:@\w+(?:\([^)]*\))?\s*)*(?:public\s+|internal\s+|private\s+)?data\s+class\s+(\w+)\s*\(([^)]*)\)",
    re.MULTILINE | re.DOTALL,
)
_KT_PARAM_RE = re.compile(r"\b(?:val|var)\s+(\w+)\s*:\s*([A-Za-z0-9_<>,.? ]+)")

DEFAULT_PY_TARGETS: tuple[tuple[str, str], ...] = (
    ("sub0", "command-center/context_bus.py"),
    ("sub0", "command-center/smart_home_codecs.py"),
    ("sub0", "command-center/sub0/storm_outage_engine.py"),
    ("sub0", "command-center/sub0/voice_assist_guard.py"),
    ("sub0", "command-center/sub0/ai_ops_governor.py"),
    ("sub0", "zero-cost-orchestrator/src/sub0/dag_scheduler.py"),
    ("sub0", "zero-cost-orchestrator/src/sub0/rate_limiter.py"),
    ("sub0", "zero-cost-orchestrator/src/sub0/supply_chain_guard.py"),
    ("sub0", "zero-cost-orchestrator/src/sub0/schedule_conflict_engine.py"),
    ("sub0", "zero-cost-orchestrator/src/sub0/subscription_ledger.py"),
    ("vehicle0", "CarBuyingAI/vehicle0_wave3_intel.py"),
)
DEFAULT_KT_TARGETS: tuple[str, ...] = (
    "fold-touch-agent/app/src/main/java/com/foldtouch/agent/network/CommandCenterModels.kt",
    "fold-touch-agent/app/src/main/java/com/foldtouch/agent/alerts/WatchSosAlertBridge.kt",
    "fold-touch-agent/app/src/main/java/com/foldtouch/agent/ui/Wave3Batch42Contracts.kt",
)


def extract_python_contracts(py_path: Path, *, pillar: str) -> list[dict[str, Any]]:
    """Parse Python AST for dataclass / Pydantic BaseModel classes and field lists."""
    if not py_path.is_file():
        return []
    tree = ast.parse(py_path.read_text(encoding="utf-8", errors="replace"), filename=str(py_path))
    contracts: list[dict[str, Any]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef):
            continue
        is_dataclass = any(
            (isinstance(d, ast.Name) and d.id == "dataclass")
            or (isinstance(d, ast.Call) and isinstance(d.func, ast.Name) and d.func.id == "dataclass")
            for d in node.decorator_list
        )
        is_pydantic = any(
            isinstance(b, ast.Name) and b.id == "BaseModel"
            for b in node.bases
        )
        if not (is_dataclass or is_pydantic):
            continue
        fields: list[dict[str, str]] = []
        for stmt in node.body:
            if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                if stmt.target.id == "model_config":
                    continue
                ftype = ast.unparse(stmt.annotation) if stmt.annotation is not None else "Any"
                fields.append({"name": stmt.target.id, "type": ftype})
        contracts.append({
            "kind": "pydantic" if is_pydantic else "dataclass",
            "language": "python",
            "pillar": pillar,
            "name": node.name,
            "source": py_path.name,
            "fields": fields,
        })
    return contracts


def extract_kotlin_contracts(kt_path: Path, *, pillar: str = "touch0") -> list[dict[str, Any]]:
    """Parse Kotlin `data class` declarations and parameter lists."""
    if not kt_path.is_file():
        return []
    text = kt_path.read_text(encoding="utf-8", errors="replace")
    contracts: list[dict[str, Any]] = []
    for match in _KT_DATA_CLASS_RE.finditer(text):
        cls_name = match.group(1)
        raw_params = match.group(2)
        fields = [
            {"name": pm.group(1), "type": pm.group(2).strip().rstrip(",")}
            for pm in _KT_PARAM_RE.finditer(raw_params)
        ]
        contracts.append({
            "kind": "data_class",
            "language": "kotlin",
            "pillar": pillar,
            "name": cls_name,
            "source": kt_path.name,
            "fields": fields,
        })
    return contracts


def extract_hub0_yaml_summary(drafts_dir: Path) -> dict[str, Any]:
    """Summarize Hub0 HA dashboard & YAML manifest schemas under `command-center/drafts/`."""
    dash_dir = drafts_dir / "ha_dashboards"
    yaml_files = sorted(dash_dir.rglob("*.yaml")) if dash_dir.is_dir() else []
    manifest_file = dash_dir / "dashboard_registry_manifest.yaml"
    profiles_file = dash_dir / "wave4_unified_profiles.yaml"
    return {
        "dashboard_yaml_count": len(yaml_files),
        "manifest_present": manifest_file.is_file(),
        "unified_profiles_present": profiles_file.is_file(),
        "dashboards": [str(p.relative_to(dash_dir)).replace("\\", "/") for p in yaml_files],
    }


def compile_contract_graph(
    *,
    scratch_root: Path = SCRATCH_ROOT,
    out_path: Path | None = DEFAULT_GRAPH_PATH,
) -> dict[str, Any]:
    """Compile Python AST + Kotlin DTO + Hub0 YAML contracts and verify zero drift errors."""
    nodes: list[dict[str, Any]] = []
    drift_errors: list[str] = []

    for pillar, rel in DEFAULT_PY_TARGETS:
        p = scratch_root / rel
        if not p.is_file():
            drift_errors.append(f"Missing Python contract source: {rel}")
            continue
        nodes.extend(extract_python_contracts(p, pillar=pillar))

    for rel in DEFAULT_KT_TARGETS:
        p = scratch_root / rel
        if not p.is_file():
            drift_errors.append(f"Missing Kotlin contract source: {rel}")
            continue
        nodes.extend(extract_kotlin_contracts(p, pillar="touch0"))

    hub0 = extract_hub0_yaml_summary(scratch_root / "command-center" / "drafts")

    # Verify required cross-repo anchor contracts exist.
    names = {n["name"] for n in nodes}
    required_anchors = (
        "BusEvent",
        "DeviceSnapshot",
        "AlertRecord",
        "ActionAudit",
        "DagTask",
        "TundraSaleEstimate",
        "DeploymentEndpoint",
        "RouteDecision",
        "SupplyChainFinding",
        "CalendarOccurrence",
        "FlexShift",
        "SubscriptionRecord",
        "CashEnvelopeEntry",
        "NutReading",
        "WhisperTranscript",
        "Qwen4MtpProfile",
    )
    for anchor in required_anchors:
        if anchor not in names:
            drift_errors.append(f"Required contract anchor missing: {anchor}")

    # Verify zero duplicate Python/Kotlin contract names within the same language+source.
    seen_keys: set[tuple[str, str, str]] = set()
    for n in nodes:
        key = (n["language"], n["source"], n["name"])
        if key in seen_keys:
            drift_errors.append(f"Duplicate contract symbol: {key}")
        seen_keys.add(key)

    graph = {
        "schema_version": 5,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "node_count": len(nodes),
        "python_contracts": sum(1 for n in nodes if n["language"] == "python"),
        "kotlin_contracts": sum(1 for n in nodes if n["language"] == "kotlin"),
        "hub0_yaml": hub0,
        "drift_errors": len(drift_errors),
        "drift_details": drift_errors,
        "ok": len(drift_errors) == 0,
        "contracts": nodes,
    }
    if out_path is not None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(graph, indent=2) + "\n", encoding="utf-8")
    return graph


if __name__ == "__main__":
    g = compile_contract_graph()
    print(
        f"{'PASS' if g['ok'] else 'FAIL'}: contract_graph nodes={g['node_count']} "
        f"(py={g['python_contracts']}, kt={g['kotlin_contracts']}, "
        f"hub0_yaml={g['hub0_yaml']['dashboard_yaml_count']}) drift_errors={g['drift_errors']}"
    )
    raise SystemExit(0 if g["ok"] else 1)
