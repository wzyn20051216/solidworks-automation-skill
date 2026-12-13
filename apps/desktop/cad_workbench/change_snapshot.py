"""
执行器变更快照后处理：当任务同时产出零件与 DrawingSpec 时自动建立变更基线。

排障提示：快照的 PID 基线必须在“最终路径重开后的文档”采集；本模块通过
只读打开产物零件建立基线，满足该契约。失败不阻断任务，作为风险返回。
环境变量 ``CAD_STUDIO_CHANGE_SNAPSHOT=0`` 可关闭。
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Callable, Mapping

from .identity_preview import select_identity_candidates, solidworks_active

SnapshotExporter = Callable[[str, str, Path, str, list[dict[str, Any]]], Mapping[str, Any]]


def _env_disabled() -> bool:
    return os.environ.get("CAD_STUDIO_CHANGE_SNAPSHOT", "1").strip().lower() in {"0", "false", "off", "no"}


def select_spec_candidates(artifacts: list[Mapping[str, Any]]) -> list[Path]:
    candidates: list[Path] = []
    for artifact in artifacts:
        path = Path(str(artifact.get("path") or ""))
        if not path.is_file() or path.suffix.lower() != ".json":
            continue
        kind = str(artifact.get("kind") or "").lower()
        looks_like_spec = "spec" in kind or path.name.lower().endswith(".spec.json")
        if not looks_like_spec:
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(payload, dict) and isinstance(payload.get("views"), dict):
            candidates.append(path)
    return candidates


def pick_spec_for_part(part: Path, specs: list[Path]) -> Path | None:
    """@brief 优先选择 sourceModel 指向该零件的规格，其次同名 stem。"""
    best: Path | None = None
    best_score = -1
    for spec in specs:
        score = 0
        try:
            payload = json.loads(spec.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        source = Path(str(payload.get("sourceModel") or ""))
        if source.is_file() and source.resolve() == part.resolve():
            score = 2
        elif spec.stem.lower().startswith(part.stem.lower()) or part.stem.lower() in spec.stem.lower():
            score = 1
        if score > best_score:
            best, best_score = spec, score
    return best


def _default_exporter(part: str, spec: str, out_dir: Path, stem: str, outputs: list[dict[str, Any]]) -> Mapping[str, Any]:
    import sys

    if os.environ.get("PYTEST_CURRENT_TEST"):
        raise RuntimeError("测试环境跳过 SolidWorks 快照导出")
    if not solidworks_active():
        raise RuntimeError("SolidWorks 未运行，跳过变更快照")
    repo_root = Path(__file__).resolve().parents[3]
    for entry in (str(repo_root), str(repo_root / "scripts")):
        if entry not in sys.path:
            sys.path.insert(0, entry)
    from scripts.sw_change_guard import build_snapshot
    from scripts.sw_connect import connect_solidworks, get_com_member, open_document
    from scripts.sw_identity import collect_identity

    sw = connect_solidworks(version=None)
    if isinstance(sw, tuple):
        sw = sw[0]
    model = open_document(sw, part, read_only=True, silent=True)
    try:
        identity = collect_identity(model)
    finally:
        try:
            sw.CloseDoc(str(get_com_member(model, "GetTitle")))
        except Exception:
            pass
    snapshot = build_snapshot(identity, model_path=part, spec_path=spec, outputs=outputs)
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f"{stem}.snapshot.json"
    target.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"status": "pass", "snapshot": str(target), "faceCount": identity.get("faceCount")}


def enrich_artifacts_with_snapshot(
    artifacts: list[dict[str, Any]],
    *,
    exporter: SnapshotExporter | None = None,
    disabled: bool | None = None,
) -> dict[str, Any]:
    """@brief 为“零件 + DrawingSpec”任务自动建立变更快照。"""
    if disabled is None:
        disabled = _env_disabled()
    if disabled:
        return {"status": "skipped", "reason": "disabled", "artifacts": [], "risks": []}
    parts = select_identity_candidates(artifacts)
    specs = select_spec_candidates(artifacts)
    if not parts or not specs:
        return {"status": "skipped", "reason": "missing-part-or-spec", "artifacts": [], "risks": []}

    export = exporter or _default_exporter
    outputs = [
        {"kind": str(item.get("kind") or ""), "path": str(item.get("path") or "")}
        for item in artifacts
        if item.get("path") and str(item.get("kind") or "") not in {"agent_output", "engineering_plan"}
    ]
    added: list[dict[str, Any]] = []
    risks: list[str] = []
    snapshot_path = ""
    for part in parts[:1]:
        spec = pick_spec_for_part(part, specs)
        if spec is None:
            continue
        out_dir = part.parent / "change"
        try:
            result = export(str(part), str(spec), out_dir, part.stem, outputs)
        except Exception as exc:  # noqa: BLE001 - 快照失败不阻断交付
            risks.append(f"变更快照生成失败（{part.name}）: {exc}")
            continue
        snapshot_path = str(result.get("snapshot") or "")
        if not snapshot_path:
            risks.append(f"变更快照产物不完整（{part.name}）")
            continue
        added.append({"kind": "change_snapshot", "path": snapshot_path, "exists": True,
                      "producedThisRun": True, "sourceArtifact": str(part)})
    return {
        "status": "pass" if added else ("failed" if risks else "skipped"),
        "snapshot": snapshot_path,
        "artifacts": added,
        "risks": risks,
    }
