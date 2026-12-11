"""图纸结构 Diff 回归测试。"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import drawing_diff  # noqa: E402


def box(left=0.01, top=0.2):
    return {"left": left, "bottom": 0.1, "right": left + 0.05, "top": top}


def structure():
    return {
        "views": [
            {"name": "工程图视图1", "type": 7, "orientation": "*前视", "scale": [2.0, 1.0], "box": box()},
            {"name": "剖面视图 A-A", "type": 2, "orientation": "", "scale": [2.0, 1.0], "box": box(0.25)}, 
        ],
        "dimensions": [
            {"name": "D1@草图1@v1@工程图视图1", "view": "工程图视图1", "value_mm": 120.0, "kind": 11, "box": box()},
            {"name": "D2@草图1@v1@工程图视图1", "view": "工程图视图1", "value_mm": 80.0, "kind": 11, "box": box(0.02)},
        ],
        "notes": [
            {"owner_view": "剖面视图 A-A", "text": "A-A", "box": box(0.25)},
        ],
    }


def test_identical_structures_are_unchanged():
    impact = drawing_diff.diff_structures(structure(), structure())
    assert impact["status"] == "unchanged"
    assert impact["changes"] == []


def test_view_add_remove_and_modify():
    after = structure()
    after["views"] = after["views"][:1]
    after["views"].append({"name": "局部视图 B (2 : 1)", "type": 3, "orientation": "", "scale": [1.0, 1.0], "box": box(0.3)})
    after["views"][0]["scale"] = [1.0, 1.0]
    after["views"][0]["box"] = box(0.05)
    impact = drawing_diff.diff_structures(structure(), after)
    kinds = {item["kind"]: item for item in impact["changes"]}
    assert kinds["view_removed"]["id"] == "剖面视图 A-A"
    assert kinds["view_added"]["id"] == "局部视图 B (2 : 1)"
    modified = kinds["view_modified"]
    assert modified["id"] == "工程图视图1"
    fields = {field["field"] for field in modified["detail"]["fields"]}
    assert fields == {"scale", "box"}
    assert set(impact["affectedViews"]) == {"剖面视图 A-A", "局部视图 B (2 : 1)", "工程图视图1"}


def test_scale_list_and_tuple_with_same_values_are_equal():
    before = {"views": [{"name": "v", "type": 7, "scale": [2.0, 1.0], "box": box()}], "dimensions": [], "notes": []}
    after = {"views": [{"name": "v", "type": 7, "scale": (2.0, 1.0), "box": box()}], "dimensions": [], "notes": []}
    impact = drawing_diff.diff_structures(before, after)
    assert impact["status"] == "unchanged"


def test_dimension_value_change_and_box_tolerance():
    after = structure()
    after["dimensions"][0]["value_mm"] = 125.0
    after["dimensions"][1]["box"] = box(0.0205)  # 0.5mm 小于 1mm 阈值
    impact = drawing_diff.diff_structures(structure(), after)
    assert impact["status"] == "changed"
    assert impact["counts"] == {"dimension_modified": 1}
    fields = {field["field"] for field in impact["changes"][0]["detail"]["fields"]}
    assert fields == {"value_mm"}
    assert impact["affectedViews"] == ["工程图视图1"]


def test_renamed_dimension_with_same_signature_is_modification():
    before = {"views": [], "dimensions": [
        {"name": "D1@草图1@drawing7@工程图视图2", "view": "工程图视图2", "value_mm": 12.0, "kind": 11, "box": box()},
    ]}
    after = {"views": [], "dimensions": [
        {"name": "D1@草图1@drawing9@工程图视图2", "view": "工程图视图2", "value_mm": 12.0, "kind": 11, "box": box()},
    ]}
    impact = drawing_diff.diff_structures(before, after)
    assert impact["status"] == "changed"
    assert impact["counts"] == {"dimension_modified": 1}
    fields = impact["changes"][0]["detail"]["fields"]
    assert fields[0]["field"] == "name"
    assert fields[0]["before"].startswith("D1@草图1@drawing7")
    assert impact["affectedViews"] == ["工程图视图2"]


def test_renamed_dimension_with_changed_value_pairs_by_view_and_type():
    before = {"views": [], "dimensions": [
        {"name": "D1@草图1@drawing7@工程图视图2", "view": "工程图视图2", "value_mm": 12.0, "kind": 11, "box": box()},
    ]}
    after = {"views": [], "dimensions": [
        {"name": "D1@草图1@drawing9@工程图视图2", "view": "工程图视图2", "value_mm": 16.0, "kind": 11, "box": box()},
    ]}
    impact = drawing_diff.diff_structures(before, after)
    assert impact["status"] == "changed"
    assert impact["counts"] == {"dimension_modified": 1}
    fields = {field["field"]: field for field in impact["changes"][0]["detail"]["fields"]}
    assert set(fields) == {"name", "value_mm"}
    assert fields["value_mm"] == {"field": "value_mm", "before": 12.0, "after": 16.0}


def test_dimension_added_and_removed():
    after = structure()
    after["dimensions"] = after["dimensions"][:1]
    after["dimensions"].append({"name": "D3@草图1@v1@工程图视图1", "view": "工程图视图1", "value_mm": 12.0, "kind": 11, "box": box()})
    impact = drawing_diff.diff_structures(structure(), after)
    kinds = {item["kind"] for item in impact["changes"]}
    assert kinds == {"dimension_added", "dimension_removed"}


def test_note_changes():
    after = structure()
    after["notes"][0]["text"] = "B-B"
    impact = drawing_diff.diff_structures(structure(), after)
    kinds = {item["kind"] for item in impact["changes"]}
    assert kinds == {"note_added", "note_removed"}
    assert impact["affectedViews"] == ["剖面视图 A-A"]


def test_markdown_summary_lists_changes():
    after = structure()
    after["dimensions"][0]["value_mm"] = 125.0
    impact = drawing_diff.diff_structures(structure(), after)
    text = drawing_diff.summarize_markdown(impact)
    assert "尺寸变化: 1" in text
    assert "D1@草图1@v1@工程图视图1" in text
    assert "125.0" in text
    assert drawing_diff.summarize_markdown({"counts": {}, "changes": [], "affectedViews": []}) == "结构无变化。"


def test_missing_dimension_names_fall_back_to_signature():
    before = {"views": [], "dimensions": [{"view": "工程图视图1", "kind": 11, "value_mm": 10.0}]}
    after = {"views": [], "dimensions": [{"view": "工程图视图1", "kind": 11, "value_mm": 12.0}]}
    impact = drawing_diff.diff_structures(before, after)
    kinds = {item["kind"] for item in impact["changes"]}
    assert kinds == {"dimension_added", "dimension_removed"}
