"""
工程图结构 Diff：对比两版 inspect_drawing_structure 结果，输出可复核的变更清单。

匹配键：视图按 name；尺寸按 name（无 name 时按 view+value+kind 组合）；注释按
owner_view+text。位置变化以包围盒左上角毫米偏移判定（默认 1mm 阈值）。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Iterable, Mapping

SCHEMA_VERSION = "1.0"
DEFAULT_POSITION_TOLERANCE_MM = 1.0


def _box_key(box: Mapping[str, Any] | None) -> tuple[float, float] | None:
    if not box:
        return None
    try:
        return (round(float(box.get("left", 0.0)) * 1000.0, 3), round(float(box.get("top", 0.0)) * 1000.0, 3))
    except (TypeError, ValueError):
        return None


def _box_moved(before: Mapping[str, Any] | None, after: Mapping[str, Any] | None, tolerance_mm: float) -> bool:
    a, b = _box_key(before), _box_key(after)
    if a is None or b is None:
        return False
    return abs(a[0] - b[0]) > tolerance_mm or abs(a[1] - b[1]) > tolerance_mm


def _same_scale(before: Any, after: Any) -> bool:
    try:
        left = [round(float(value), 9) for value in (before or [])]
        right = [round(float(value), 9) for value in (after or [])]
    except (TypeError, ValueError):
        return before == after
    return left == right


def _index(items: Iterable[Mapping[str, Any]], key_fn) -> dict[str, Mapping[str, Any]]:
    result: dict[str, Mapping[str, Any]] = {}
    for item in items or []:
        key = key_fn(item)
        if key and key not in result:
            result[key] = item
    return result


def diff_structures(
    before: Mapping[str, Any],
    after: Mapping[str, Any],
    *,
    position_tolerance_mm: float = DEFAULT_POSITION_TOLERANCE_MM,
) -> dict[str, Any]:
    """@brief 对比两版结构快照，返回 added/removed/modified 变更清单。"""
    changes: list[dict[str, Any]] = []

    def view_key(view: Mapping[str, Any]) -> str:
        return str(view.get("name") or "")

    before_views = _index(before.get("views"), view_key)
    after_views = _index(after.get("views"), view_key)
    for name in sorted(set(after_views) - set(before_views)):
        changes.append({"kind": "view_added", "id": name, "detail": {"type": after_views[name].get("type")}})
    for name in sorted(set(before_views) - set(after_views)):
        changes.append({"kind": "view_removed", "id": name, "detail": {"type": before_views[name].get("type")}})
    for name in sorted(set(before_views) & set(after_views)):
        old, new = before_views[name], after_views[name]
        fields = []
        if old.get("type") != new.get("type"):
            fields.append({"field": "type", "before": old.get("type"), "after": new.get("type")})
        if old.get("orientation") != new.get("orientation"):
            fields.append({"field": "orientation", "before": old.get("orientation"), "after": new.get("orientation")})
        if not _same_scale(old.get("scale"), new.get("scale")):
            fields.append({"field": "scale", "before": old.get("scale"), "after": new.get("scale")})
        if _box_moved(old.get("box"), new.get("box"), position_tolerance_mm):
            fields.append({"field": "box", "before": old.get("box"), "after": new.get("box")})
        if fields:
            changes.append({"kind": "view_modified", "id": name, "detail": {"fields": fields}})

    def dimension_key(dim: Mapping[str, Any]) -> str:
        name = str(dim.get("name") or "")
        if name:
            return name
        return f"{dim.get('view', '')}|{dim.get('kind', dim.get('type', ''))}|{dim.get('value_mm')}|{dim.get('value_degrees')}"

    before_dims = _index(before.get("dimensions"), dimension_key)
    after_dims = _index(after.get("dimensions"), dimension_key)
    added_keys = set(after_dims) - set(before_dims)
    removed_keys = set(before_dims) - set(after_dims)

    def dimension_signature(dim: Mapping[str, Any]):
        return (
            dim.get("view"),
            round(float(dim.get("value_mm") or 0.0), 6),
            round(float(dim.get("value_degrees") or 0.0), 6),
            dim.get("type", dim.get("kind")),
        )

    # SolidWorks 尺寸名可能随视图会话变化；同视图+同值+同类型视为改名而非增删。
    for removed in sorted(removed_keys):
        signature = dimension_signature(before_dims[removed])
        match = next((added for added in sorted(added_keys) if dimension_signature(after_dims[added]) == signature), None)
        if match:
            added_keys.discard(match)
            removed_keys.discard(removed)
            changes.append({"kind": "dimension_modified", "id": match,
                            "detail": {"view": after_dims[match].get("view"),
                                       "fields": [{"field": "name", "before": removed, "after": match}]}})
    # 回退：同一视图同一类型若各只剩一个，视为同一尺寸的改名+改值。
    def view_type_bucket(dim: Mapping[str, Any]):
        return (dim.get("view"), dim.get("type", dim.get("kind")))

    removed_buckets: dict[Any, list[str]] = {}
    added_buckets: dict[Any, list[str]] = {}
    for key in removed_keys:
        removed_buckets.setdefault(view_type_bucket(before_dims[key]), []).append(key)
    for key in added_keys:
        added_buckets.setdefault(view_type_bucket(after_dims[key]), []).append(key)
    def dimension_tag(dim: Mapping[str, Any]) -> str:
        return str(dim.get("name") or "").split("@", 1)[0]

    for bucket, removed_list in removed_buckets.items():
        added_list = added_buckets.get(bucket) or []
        if len(removed_list) == 1 and len(added_list) == 1:
            removed, added = removed_list[0], added_list[0]
            old, new = before_dims[removed], after_dims[added]
            tag = dimension_tag(old)
            # 只对同名前缀（如 D1@… → D1@…）做改名配对，避免把无关增删合并。
            if not tag or tag != dimension_tag(new):
                continue
            fields = [{"field": "name", "before": removed, "after": added}]
            for field in ("value_mm", "value_degrees"):
                if old.get(field) != new.get(field):
                    fields.append({"field": field, "before": old.get(field), "after": new.get(field)})
            changes.append({"kind": "dimension_modified", "id": added,
                            "detail": {"view": new.get("view"), "fields": fields}})
            removed_keys.discard(removed)
            added_keys.discard(added)
    for key in sorted(added_keys):
        dim = after_dims[key]
        changes.append({"kind": "dimension_added", "id": key, "detail": {"view": dim.get("view"), "value_mm": dim.get("value_mm")}})
    for key in sorted(removed_keys):
        dim = before_dims[key]
        changes.append({"kind": "dimension_removed", "id": key, "detail": {"view": dim.get("view"), "value_mm": dim.get("value_mm")}})
    for key in sorted(set(before_dims) & set(after_dims)):
        old, new = before_dims[key], after_dims[key]
        fields = []
        for field in ("value_mm", "value_degrees", "text", "prefix", "basic"):
            if old.get(field) != new.get(field):
                fields.append({"field": field, "before": old.get(field), "after": new.get(field)})
        if _box_moved(old.get("box"), new.get("box"), position_tolerance_mm):
            fields.append({"field": "box", "before": old.get("box"), "after": new.get("box")})
        if fields:
            changes.append({"kind": "dimension_modified", "id": key, "detail": {"view": new.get("view"), "fields": fields}})

    def note_key(note: Mapping[str, Any]) -> str:
        return f"{note.get('owner_view', '')}|{note.get('text', '')}"

    before_notes = _index(before.get("notes"), note_key)
    after_notes = _index(after.get("notes"), note_key)
    for key in sorted(set(after_notes) - set(before_notes)):
        changes.append({"kind": "note_added", "id": key, "detail": {"owner_view": after_notes[key].get("owner_view")}})
    for key in sorted(set(before_notes) - set(after_notes)):
        changes.append({"kind": "note_removed", "id": key, "detail": {"owner_view": before_notes[key].get("owner_view")}})

    affected_views = sorted({
        str(item.get("detail", {}).get("view") or "")
        for item in changes if item["kind"].startswith("dimension_")
    } | {
        str(item.get("detail", {}).get("owner_view") or "")
        for item in changes if item["kind"].startswith("note_")
    } | {
        item["id"] for item in changes if item["kind"].startswith("view_")
    } - {""})

    counts: dict[str, int] = {}
    for item in changes:
        counts[item["kind"]] = counts.get(item["kind"], 0) + 1
    return {
        "schemaVersion": SCHEMA_VERSION,
        "kind": "drawing-structure-diff",
        "status": "changed" if changes else "unchanged",
        "counts": counts,
        "changes": changes,
        "affectedViews": affected_views,
        "manualReviewRequired": True,
    }


def summarize_markdown(impact: Mapping[str, Any]) -> str:
    """@brief 生成人读的变更摘要（中文，供复核记录/PR 描述）。"""
    lines = []
    for name, count in sorted((impact.get("counts") or {}).items()):
        label = {
            "view_added": "新增视图", "view_removed": "删除视图", "view_modified": "视图变化",
            "dimension_added": "新增尺寸", "dimension_removed": "删除尺寸", "dimension_modified": "尺寸变化",
            "note_added": "新增注释", "note_removed": "删除注释",
        }.get(name, name)
        lines.append(f"- {label}: {count}")
    if impact.get("affectedViews"):
        lines.append("- 受影响视图: " + "、".join(impact["affectedViews"]))
    if not lines:
        return "结构无变化。"
    lines.append("")
    lines.append("| 类型 | 对象 | 变化 |")
    lines.append("| --- | --- | --- |")
    for item in impact.get("changes") or []:
        detail = item.get("detail", {})
        if "fields" in detail:
            text = "；".join(
                f"{field['field']}: {field.get('before')} → {field.get('after')}"
                for field in detail["fields"]
            )
        else:
            text = json.dumps(detail, ensure_ascii=False)
        lines.append(f"| {item['kind']} | {item['id']} | {text} |")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="工程图结构 Diff")
    parser.add_argument("--before", type=Path, required=True)
    parser.add_argument("--after", type=Path, required=True)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--markdown", type=Path)
    parser.add_argument("--tolerance-mm", type=float, default=DEFAULT_POSITION_TOLERANCE_MM)
    args = parser.parse_args(argv)
    before = json.loads(args.before.read_text(encoding="utf-8"))
    after = json.loads(args.after.read_text(encoding="utf-8"))
    impact = diff_structures(before, after, position_tolerance_mm=args.tolerance_mm)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(impact, ensure_ascii=False, indent=2), encoding="utf-8")
    markdown = summarize_markdown(impact)
    if args.markdown:
        args.markdown.parent.mkdir(parents=True, exist_ok=True)
        args.markdown.write_text(markdown + "\n", encoding="utf-8")
    print(json.dumps({"status": impact["status"], "counts": impact["counts"], "affectedViews": impact["affectedViews"]}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
