"""
变更守护：模型/图纸快照与差异影响分析（实体级）。

快照在“最终路径重开后的文档”上采集（见 sw_identity 契约）。比较时按面 PID
识别新增/删除/参数变化，推导受影响的孔、视图与交付物；本模块只做判定，
不自动改图，所有变化都要求人工复核。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping

try:
    from .sw_connect import connect_solidworks, get_com_member, open_document
    from .sw_identity import collect_identity
except ImportError:
    from sw_connect import connect_solidworks, get_com_member, open_document
    from sw_identity import collect_identity

SCHEMA_VERSION = "1.0"
SNAPSHOT_KIND = "cad-change-snapshot"
RADIUS_TOLERANCE_M = 1e-9
CENTER_TOLERANCE_M = 1e-6
DRAWING_OUTPUT_SUFFIXES = {".slddrw", ".pdf", ".dxf", ".dwg", ".svg", ".png"}


class ChangeSnapshotError(RuntimeError):
    """@brief 快照或比较输入不完整。"""


def sha256_file(path: str | Path | None) -> str:
    if not path:
        return ""
    target = Path(path)
    if not target.is_file():
        return ""
    digest = hashlib.sha256()
    with target.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _face_params(face: Mapping[str, Any]) -> list[float] | None:
    params = face.get("surfaceParams")
    return [float(value) for value in params] if params else None


def _hole_from_face(face: Mapping[str, Any]) -> dict[str, Any] | None:
    if face.get("surface") != "cylinder":
        return None
    params = _face_params(face)
    if not params or len(params) < 7:
        return None
    return {
        "pid": face["pid"],
        "feature": face.get("feature", ""),
        "centerMm": [round(value * 1000.0, 6) for value in params[:3]],
        "radiusMm": round(params[6] * 1000.0, 6),
    }


def _index_faces(identity: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    return {face["pid"]: face for face in identity.get("faces", [])}


def _holes(identity: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    holes = {}
    for face in identity.get("faces", []):
        hole = _hole_from_face(face)
        if hole:
            holes[hole["pid"]] = hole
    return holes


def drawing_view_index(spec: Mapping[str, Any]) -> dict[str, Any]:
    """@brief 从 DrawingSpec 提取视图依赖：标准视图 + sections/details。"""
    views = dict(spec.get("views") or {})
    standard = [key for key in ("front", "top", "bottom", "left", "right", "isometric") if key in views]
    sections = [
        {"id": str(row.get("id", "")), "label": str(row.get("label", "")), "baseView": row.get("baseView", "front")}
        for row in views.get("sections") or []
    ]
    details = [
        {"id": str(row.get("id", "")), "label": str(row.get("label", "")), "baseView": row.get("baseView", "front")}
        for row in views.get("details") or []
    ]
    return {"standard": standard, "sections": sections, "details": details}


def build_snapshot(
    identity: Mapping[str, Any],
    *,
    model_path: str | Path | None = None,
    spec_path: str | Path | None = None,
    spec: Mapping[str, Any] | None = None,
    outputs: Iterable[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """@brief 构造可持久化的变更快照（模型身份 + spec 摘要 + 交付物摘要）。"""
    if not identity.get("faces"):
        raise ChangeSnapshotError("身份数据为空，不能建立变更快照")
    spec_content = dict(spec) if spec is not None else None
    if spec_content is None and spec_path and Path(spec_path).is_file():
        spec_content = json.loads(Path(spec_path).read_text(encoding="utf-8"))
    return {
        "schemaVersion": SCHEMA_VERSION,
        "kind": SNAPSHOT_KIND,
        "createdAt": datetime.now(timezone.utc).isoformat(),
        "model": {
            "path": str(model_path) if model_path else "",
            "sha256": sha256_file(model_path),
            "faceCount": identity.get("faceCount", len(identity.get("faces", []))),
            "identity": {
                "schemaVersion": identity.get("schemaVersion", SCHEMA_VERSION),
                "unit": identity.get("unit", "m"),
                "bounds": identity.get("bounds"),
                "faces": [
                    {
                        "pid": face["pid"],
                        "feature": face.get("feature", ""),
                        "surface": face.get("surface", "unknown"),
                        "surfaceParams": face.get("surfaceParams"),
                        "triangleCount": face.get("triangleCount", 0),
                    }
                    for face in identity["faces"]
                ],
            },
        },
        "spec": {
            "path": str(spec_path) if spec_path else "",
            "sha256": sha256_file(spec_path),
            "views": drawing_view_index(spec_content) if spec_content else None,
        },
        "outputs": [
            {"kind": str(item.get("kind", "")), "path": str(item.get("path", "")), "sha256": sha256_file(item.get("path"))}
            for item in outputs
            if item.get("path")
        ],
    }


def _params_changed(before: list[float] | None, after: list[float] | None) -> bool:
    if before is None and after is None:
        return False
    if before is None or after is None or len(before) != len(after):
        return True
    if len(before) >= 7:
        if abs(before[6] - after[6]) > RADIUS_TOLERANCE_M:
            return True
        if any(abs(before[index] - after[index]) > CENTER_TOLERANCE_M for index in range(3)):
            return True
        return any(abs(before[index] - after[index]) > CENTER_TOLERANCE_M for index in range(3, 6))
    return any(abs(a - b) > CENTER_TOLERANCE_M for a, b in zip(before, after))


def compare_snapshots(
    before: Mapping[str, Any],
    identity: Mapping[str, Any],
    *,
    model_path: str | Path | None = None,
    spec_path: str | Path | None = None,
    spec: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """@brief 对比快照与当前模型身份，输出受影响孔/视图/交付物与原因。"""
    old_faces = _index_faces(before.get("model", {}).get("identity", {}))
    new_faces = _index_faces(identity)
    added_pids = sorted(set(new_faces) - set(old_faces))
    removed_pids = sorted(set(old_faces) - set(new_faces))
    changed = []
    for pid in sorted(set(old_faces) & set(new_faces)):
        old_face, new_face = old_faces[pid], new_faces[pid]
        if old_face.get("surface") != new_face.get("surface") or _params_changed(_face_params(old_face), _face_params(new_face)):
            changed.append((old_face, new_face))

    old_holes, new_holes = _holes(before.get("model", {}).get("identity", {})), _holes(identity)
    hole_changes = []
    for pid in sorted(set(old_holes) & set(new_holes)):
        old_hole, new_hole = old_holes[pid], new_holes[pid]
        radius_changed = abs(old_hole["radiusMm"] - new_hole["radiusMm"]) > 1e-6
        moved = any(abs(a - b) > 1e-3 for a, b in zip(old_hole["centerMm"], new_hole["centerMm"]))
        if radius_changed or moved:
            hole_changes.append({
                "pid": pid,
                "feature": new_hole["feature"],
                "beforeRadiusMm": old_hole["radiusMm"],
                "afterRadiusMm": new_hole["radiusMm"],
                "beforeCenterMm": old_hole["centerMm"],
                "afterCenterMm": new_hole["centerMm"],
                "radiusChanged": radius_changed,
                "moved": moved,
            })

    spec_sha_old = str(before.get("spec", {}).get("sha256") or "")
    spec_sha_new = sha256_file(spec_path)
    if spec is not None and not spec_path:
        spec_sha_new = hashlib.sha256(json.dumps(spec, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    spec_changed = bool(spec_sha_new) and spec_sha_new != spec_sha_old
    model_sha_old = str(before.get("model", {}).get("sha256") or "")
    model_sha_new = sha256_file(model_path)
    model_sha_changed = bool(model_sha_old and model_sha_new and model_sha_old != model_sha_new)

    features = sorted({
        *(new_faces[pid].get("feature", "") for pid in added_pids),
        *(old_faces[pid].get("feature", "") for pid in removed_pids),
        *(new_face.get("feature", "") for _, new_face in changed),
        *(hole["feature"] for hole in hole_changes),
    } - {""})

    model_changed = bool(added_pids or removed_pids or changed or hole_changes)
    reasons = []
    if model_sha_changed:
        reasons.append({"code": "MODEL_FILE_CHANGED", "severity": "review", "message": "模型文件哈希已变化"})
    if added_pids:
        reasons.append({"code": "FACE_ADDED", "severity": "review", "message": f"新增 {len(added_pids)} 个面"})
    if removed_pids:
        reasons.append({"code": "FACE_REMOVED", "severity": "blocking", "message": f"删除 {len(removed_pids)} 个面，引用这些面的标注可能失效"})
    if hole_changes:
        reasons.append({"code": "HOLE_CHANGED", "severity": "review", "message": f"{len(hole_changes)} 个孔的位置或半径变化"})
    if changed and not hole_changes:
        reasons.append({"code": "SURFACE_CHANGED", "severity": "review", "message": f"{len(changed)} 个面的几何参数变化"})
    if spec_changed:
        reasons.append({"code": "SPEC_CHANGED", "severity": "review", "message": "DrawingSpec 已变化"})

    views = before.get("spec", {}).get("views")
    if not views and spec:
        views = drawing_view_index(spec)
    affected_views: list[str] = []
    if views and (model_changed or spec_changed):
        affected_views = list(views.get("standard") or [])
        affected_views += [f"sections:{row['id']}" for row in views.get("sections") or []]
        affected_views += [f"details:{row['id']}" for row in views.get("details") or []]

    outputs = []
    for item in before.get("outputs") or []:
        suffix = Path(item.get("path", "")).suffix.lower()
        if (model_changed or spec_changed) and (suffix in DRAWING_OUTPUT_SUFFIXES or suffix in {".stl", ".step", ".stp", ".obj", ".glb"}):
            outputs.append({"kind": item.get("kind", ""), "path": item.get("path", ""), "reason": "stale-after-change"})

    return {
        "schemaVersion": SCHEMA_VERSION,
        "kind": "cad-change-impact",
        "status": "changed" if (model_changed or spec_changed) else "unchanged",
        "modelShaChanged": model_sha_changed,
        "specShaChanged": spec_changed,
        "faces": {
            "added": [{"pid": pid, "feature": new_faces[pid].get("feature", ""), "surface": new_faces[pid].get("surface", "")} for pid in added_pids],
            "removed": [{"pid": pid, "feature": old_faces[pid].get("feature", ""), "surface": old_faces[pid].get("surface", "")} for pid in removed_pids],
            "changed": [
                {
                    "pid": new_face["pid"],
                    "feature": new_face.get("feature", ""),
                    "beforeSurface": old_face.get("surface"),
                    "afterSurface": new_face.get("surface"),
                    "beforeParams": _face_params(old_face),
                    "afterParams": _face_params(new_face),
                }
                for old_face, new_face in changed
            ],
        },
        "holes": hole_changes,
        "featuresAffected": features,
        "affectedViews": affected_views,
        "affectedOutputs": outputs,
        "reasons": reasons,
        "manualReviewRequired": True,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="CAD 变更快照 / 影响分析")
    sub = parser.add_subparsers(dest="command", required=True)

    snap = sub.add_parser("snapshot", help="为当前零件建立变更快照")
    snap.add_argument("--file", type=Path, required=True)
    snap.add_argument("--spec", type=Path)
    snap.add_argument("--out", type=Path, required=True)
    snap.add_argument("--output", type=Path, nargs="*", default=[])
    snap.add_argument("--version")

    cmp_parser = sub.add_parser("compare", help="比较快照与当前文件")
    cmp_parser.add_argument("--before", type=Path, required=True)
    cmp_parser.add_argument("--file", type=Path, required=True)
    cmp_parser.add_argument("--spec", type=Path)
    cmp_parser.add_argument("--out", type=Path)
    cmp_parser.add_argument("--version")

    args = parser.parse_args(argv)
    sw = connect_solidworks(version=getattr(args, "version", None))
    if isinstance(sw, tuple):
        sw = sw[0]
    model = open_document(sw, str(args.file), read_only=True, silent=True)
    identity = collect_identity(model)
    title = str(get_com_member(model, "GetTitle"))
    sw.CloseDoc(title)

    if args.command == "snapshot":
        snapshot = build_snapshot(
            identity,
            model_path=args.file,
            spec_path=args.spec,
            outputs=[{"kind": path.suffix.lstrip("."), "path": path} for path in args.output],
        )
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({"status": "pass", "snapshot": str(args.out), "faceCount": snapshot["model"]["faceCount"]}, ensure_ascii=False))
        return 0

    before = json.loads(args.before.read_text(encoding="utf-8"))
    impact = compare_snapshots(before, identity, model_path=args.file, spec_path=args.spec)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(impact, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(impact, ensure_ascii=False, indent=2)[:4000])
    return 0


if __name__ == "__main__":
    sys.exit(main())
