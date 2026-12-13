"""变更闭环计划与复核包测试（无 COM）。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import sw_regen_guard as regen  # noqa: E402


def impact(**overrides):
    payload = {
        "status": "changed",
        "specShaChanged": False,
        "reasons": [{"code": "HOLE_CHANGED", "severity": "review", "message": "1 个孔变化"}],
        "holes": [{"pid": "p", "feature": "凸台-拉伸1", "radiusChanged": True, "moved": True,
                   "beforeRadiusMm": 4, "afterRadiusMm": 5}],
        "featuresAffected": ["凸台-拉伸1"],
        "affectedViews": ["front"],
        "affectedOutputs": [],
    }
    payload.update(overrides)
    return payload


def structure_diff():
    return {
        "status": "changed", "counts": {"dimension_modified": 1},
        "changes": [{"kind": "dimension_modified", "id": "D1@v1", "detail": {"fields": [{"field": "value_mm", "before": 8, "after": 10}]}}],
        "affectedViews": ["工程图视图1"], "manualReviewRequired": True,
    }


def pdf_diff():
    return {
        "status": "changed", "changedPages": 1, "pages": [
            {"page": 1, "status": "changed", "regions": [{"bboxPx": [1, 2, 3, 4]}], "overlayImage": "x.png",
             "textChanges": {"added": ["16"], "removed": ["12"]}},
            {"page": 2, "status": "unchanged", "regions": []},
        ],
    }


def test_plan_steps_respects_change_and_spec():
    assert regen.plan_steps({"status": "unchanged"}) == []
    assert regen.plan_steps(impact()) == ["regenerate-drawing"]
    assert regen.plan_steps(impact(specShaChanged=True)) == ["regenerate-drawing", "revalidate-drawing-spec"]


def test_review_package_collects_all_evidence():
    package = regen.build_review_package(impact(), regenerated={"pdf": "a.pdf"},
                                         structure_diff=structure_diff(), pdf_diff=pdf_diff())
    assert package["kind"] == "cad-change-review"
    assert package["status"] == "review_required"
    assert package["manualReviewRequired"] is True
    types = [item["type"] for item in package["reviewItems"]]
    assert "impact" in types and "hole_radius" in types and "hole_moved" in types
    assert "structure" in types and "pdf_page" in types and "pdf_text" in types
    text_items = [item for item in package["reviewItems"] if item["type"] == "pdf_text"]
    assert {(item["change"], item["text"]) for item in text_items} == {("added", "16"), ("removed", "12")}
    assert "尺寸变化: 1" in package["structureSummaryMarkdown"]
    assert package["regenerated"]["pdf"] == "a.pdf"


def test_review_package_clean_without_items():
    package = regen.build_review_package({"status": "unchanged", "reasons": [], "holes": []})
    assert package["status"] == "clean"
    assert package["reviewItems"] == []
    assert package["manualReviewRequired"] is True


def test_pdf_items_skip_unchanged_pages():
    package = regen.build_review_package({"status": "changed", "reasons": [], "holes": []}, pdf_diff=pdf_diff())
    pdf_items = [item for item in package["reviewItems"] if item["type"] == "pdf_page"]
    assert len(pdf_items) == 1
    assert pdf_items[0]["page"] == 1
    assert pdf_items[0]["overlayImage"] == "x.png"


def test_structure_summary_empty_when_no_diff():
    package = regen.build_review_package({"status": "changed", "reasons": [{"code": "X"}], "holes": []})
    assert package["structureSummaryMarkdown"] == ""
