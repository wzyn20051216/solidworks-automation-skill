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
import math
import re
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
DIAMETER_PATTERN = re.compile(r"[ØΦ]\s*([0-9]+(?:\.[0-9]+)?)")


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


def _parse_diameter(specification: Any) -> float | None:
    match = DIAMETER_PATTERN.search(str(specification or ""))
    return float(match.group(1)) if match else None


def spec_semantics(spec: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """@brief 固化 DrawingSpec 的孔与尺寸语义，用于把模型变化映射到具体 ID。"""
    if not isinstance(spec, Mapping):
        return None
    holes = []
    for row in spec.get("holeRequirements") or []:
        if not isinstance(row, Mapping):
            continue
        holes.append({
            "id": str(row.get("id") or ""),
            "diameterMm": _parse_diameter(row.get("specification")),
            "locationsMm": [[float(v) for v in (loc or [])][:2] for loc in row.get("locationsMm") or []],
            "view": row.get("view"),
        })
    dimensions = []
    for row in spec.get("requiredDimensions") or []:
        if not isinstance(row, Mapping):
            continue
        dimensions.append({
            "id": str(row.get("id") or ""),
            "view": row.get("view"),
            "kind": row.get("kind"),
            "valueMm": row.get("valueMm"),
            "holeId": row.get("holeId"),
        })
    return {"holes": holes, "dimensions": dimensions}


def _match_hole_requirement(center_mm: list[float], radius_mm: float, holes: list[dict[str, Any]],
                            before_radius_mm: float | None = None) -> dict[str, Any] | None:
    best = None
    best_distance = 2.0
    for hole in holes:
        diameter = hole.get("diameterMm")
        if diameter is not None:
            after_diff = abs(diameter / 2.0 - radius_mm)
            before_diff = abs(diameter / 2.0 - before_radius_mm) if before_radius_mm is not None else after_diff
            if min(after_diff, before_diff) > 0.05:
                continue
        for location in hole.get("locationsMm") or []:
            if len(location) < 2:
                continue
            distance = math.hypot(location[0] - center_mm[0], location[1] - center_mm[1])
            if distance <= best_distance:
                best, best_distance = hole, distance
    return best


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
    semantics = spec_semantics(spec_content)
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
            "semantics": semantics,
        },
        "outputs": [
            {"kind": str(item.get("kind", "")), "path": str(item.get("path", "")), "sha256": sha256_file(item.get("path"))}
            for item in outputs
            if item.get("path")
        ],
    }


def _center_distance(a: Mapping[str, Any], b: Mapping[str, Any]) -> float:
    ca, cb = _face_params(a), _face_params(b)
    if not ca or not cb:
        return 0.0
    return sum((ca[index] - cb[index]) ** 2 for index in range(min(len(ca), len(cb)))) ** 0.5


def _match_faces_by_signature(old_faces: list[dict[str, Any]], new_faces: list[dict[str, Any]]):
    """@brief 路径变化时的几何签名匹配：按特征+曲面分桶，桶内按最近距离配对。"""
    buckets: dict[tuple[str, str], tuple[list, list]] = {}
    for face in old_faces:
        buckets.setdefault((face.get("feature", ""), face.get("surface", "unknown")), ([], []))[0].append(face)
    for face in new_faces:
        buckets.setdefault((face.get("feature", ""), face.get("surface", "unknown")), ([], []))[1].append(face)
    matched, added, removed = [], [], []
    for _, (olds, news) in buckets.items():
        olds = list(olds)
        news = list(news)
        while olds and news:
            old_face = olds.pop(0)
            best_index = min(range(len(news)), key=lambda index: _center_distance(old_face, news[index]))
            matched.append((old_face, news.pop(best_index)))
        removed.extend(olds)
        added.extend(news)
    return added, removed, matched


def _match_holes_by_feature(old_holes: dict[str, dict], new_holes: dict[str, dict]):
    """@brief 路径变化时的孔配对：同特征内按最近孔心匹配。"""
    old_by_feature: dict[str, list[dict]] = {}
    new_by_feature: dict[str, list[dict]] = {}
    for hole in old_holes.values():
        old_by_feature.setdefault(hole.get("feature", ""), []).append(hole)
    for hole in new_holes.values():
        new_by_feature.setdefault(hole.get("feature", ""), []).append(hole)
    pairs = []
    for feature, olds in old_by_feature.items():
        news = list(new_by_feature.get(feature, []))
        for old_hole in olds:
            if not news:
                break
            best_index = min(range(len(news)), key=lambda index: sum(
                (old_hole["centerMm"][axis] - news[index]["centerMm"][axis]) ** 2 for axis in range(3)
            ) ** 0.5)
            pairs.append((old_hole, news.pop(best_index)))
    return pairs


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
    old_identity = before.get("model", {}).get("identity", {})
    old_faces = _index_faces(old_identity)
    new_faces = _index_faces(identity)

    old_model_path = str(before.get("model", {}).get("path") or "")
    new_model_path = str(model_path or "")
    path_changed = False
    if old_model_path and new_model_path:
        try:
            path_changed = Path(old_model_path).resolve() != Path(new_model_path).resolve()
        except OSError:
            path_changed = old_model_path != new_model_path

    # 路径变化时 PID 全部失效（PID 含文件身份），改用几何签名匹配避免全量增删误报。
    if path_changed:
        matched_added, matched_removed, face_pairs = _match_faces_by_signature(
            list(old_faces.values()), list(new_faces.values())
        )
        added_faces = matched_added
        removed_faces = matched_removed
    else:
        added_faces = [new_faces[pid] for pid in sorted(set(new_faces) - set(old_faces))]
        removed_faces = [old_faces[pid] for pid in sorted(set(old_faces) - set(new_faces))]
        face_pairs = [(old_faces[pid], new_faces[pid]) for pid in sorted(set(old_faces) & set(new_faces))]
    changed = [
        (old_face, new_face)
        for old_face, new_face in face_pairs
        if old_face.get("surface") != new_face.get("surface")
        or _params_changed(_face_params(old_face), _face_params(new_face))
    ]

    old_holes, new_holes = _holes(old_identity), _holes(identity)
    if path_changed:
        hole_pairs = _match_holes_by_feature(old_holes, new_holes)
    else:
        hole_pairs = [(old_holes[pid], new_holes[pid]) for pid in sorted(set(old_holes) & set(new_holes))]
    hole_changes = []
    for old_hole, new_hole in hole_pairs:
        radius_changed = abs(old_hole["radiusMm"] - new_hole["radiusMm"]) > 1e-6
        moved = any(abs(a - b) > 1e-3 for a, b in zip(old_hole["centerMm"], new_hole["centerMm"]))
        if radius_changed or moved:
            hole_changes.append({
                "pid": new_hole["pid"],
                "feature": new_hole["feature"],
                "beforeRadiusMm": old_hole["radiusMm"],
                "afterRadiusMm": new_hole["radiusMm"],
                "beforeCenterMm": old_hole["centerMm"],
                "afterCenterMm": new_hole["centerMm"],
                "radiusChanged": radius_changed,
                "moved": moved,
            })

    semantics = before.get("spec", {}).get("semantics")
    if not semantics:
        spec_content = dict(spec) if spec is not None else None
        if spec_content is None and spec_path and Path(spec_path).is_file():
            try:
                spec_content = json.loads(Path(spec_path).read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                spec_content = None
        semantics = spec_semantics(spec_content)
    affected_hole_ids: list[str] = []
    affected_dimensions: list[dict[str, Any]] = []
    if semantics:
        for change in hole_changes:
            match = _match_hole_requirement(
                change["afterCenterMm"], change["afterRadiusMm"], semantics.get("holes") or [],
                change.get("beforeRadiusMm"),
            )
            if match and match.get("id") and match["id"] not in affected_hole_ids:
                affected_hole_ids.append(match["id"])
        for dimension in semantics.get("dimensions") or []:
            if dimension.get("holeId") and dimension["holeId"] in affected_hole_ids:
                affected_dimensions.append({
                    "id": dimension.get("id"),
                    "view": dimension.get("view"),
                    "kind": dimension.get("kind"),
                    "reason": "holeId",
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
        *(face.get("feature", "") for face in added_faces),
        *(face.get("feature", "") for face in removed_faces),
        *(new_face.get("feature", "") for _, new_face in changed),
        *(hole["feature"] for hole in hole_changes),
    } - {""})

    model_changed = bool(added_faces or removed_faces or changed or hole_changes or path_changed)
    reasons = []
    if path_changed:
        reasons.append({"code": "MODEL_PATH_CHANGED", "severity": "review",
                        "message": "模型路径已变化，持久 ID 失效，已按几何签名匹配；请确认后重建快照基线"})
    if model_sha_changed:
        reasons.append({"code": "MODEL_FILE_CHANGED", "severity": "review", "message": "模型文件哈希已变化"})
    if added_faces:
        reasons.append({"code": "FACE_ADDED", "severity": "review", "message": f"新增 {len(added_faces)} 个面"})
    if removed_faces:
        reasons.append({"code": "FACE_REMOVED", "severity": "blocking", "message": f"删除 {len(removed_faces)} 个面，引用这些面的标注可能失效"})
    if hole_changes:
        reasons.append({"code": "HOLE_CHANGED", "severity": "review", "message": f"{len(hole_changes)} 个孔的位置或半径变化"})
    if affected_dimensions:
        reasons.append({"code": "DIMENSIONS_AFFECTED", "severity": "review",
                        "message": "尺寸绑定孔变化: " + "、".join(item["id"] for item in affected_dimensions)})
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
        "modelPathChanged": path_changed,
        "specShaChanged": spec_changed,
        "faces": {
            "added": [{"pid": face.get("pid", ""), "feature": face.get("feature", ""), "surface": face.get("surface", "")} for face in added_faces],
            "removed": [{"pid": face.get("pid", ""), "feature": face.get("feature", ""), "surface": face.get("surface", "")} for face in removed_faces],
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
        "affectedHoleIds": affected_hole_ids,
        "affectedDimensions": affected_dimensions,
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
