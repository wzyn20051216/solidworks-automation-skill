"""变更守护回归测试：孔/面差异、spec 变化、视图与交付物影响。"""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import sw_change_guard as guard  # noqa: E402


def face(pid, feature, surface, params=None, triangles=12):
    return {"pid": pid, "feature": feature, "surface": surface, "surfaceParams": params, "triangleCount": triangles}


def cylinder(pid, feature, center_mm, radius_mm):
    return face(pid, feature, "cylinder", [center_mm[0] / 1000, center_mm[1] / 1000, center_mm[2] / 1000, 0, 0, 1, radius_mm / 1000])


def identity(faces):
    return {"schemaVersion": "1.0", "unit": "m", "faceCount": len(faces), "faces": faces,
            "bounds": {"min": [0, 0, 0], "max": [0.1, 0.05, 0.01]}}


def sample_spec():
    return {
        "views": {
            "front": {},
            "sections": [{"id": "S1", "label": "A", "baseView": "front"}],
            "details": [{"id": "D1", "label": "B", "baseView": "front"}],
        }
    }


def base_identity():
    return identity([
        face("p1", "凸台-拉伸1", "plane"),
        face("p2", "凸台-拉伸1", "plane"),
        cylinder("h1", "凸台-拉伸1", [-30, 15, -6], 4),
        cylinder("h2", "凸台-拉伸1", [30, -10, -6], 2),
    ])


def snapshot(model_identity, spec=None, tmp_path=None, outputs=()):
    spec_path = None
    if spec is not None and tmp_path is not None:
        spec_path = tmp_path / "drawing.spec.json"
        spec_path.write_text(json.dumps(spec), encoding="utf-8")
    return guard.build_snapshot(model_identity, spec_path=spec_path, spec=spec if spec_path is None else None, outputs=outputs)


def test_unchanged_snapshot_reports_no_impact(tmp_path):
    before = snapshot(base_identity(), sample_spec(), tmp_path)
    impact = guard.compare_snapshots(before, base_identity())
    assert impact["status"] == "unchanged"
    assert impact["reasons"] == []
    assert impact["affectedViews"] == []
    assert impact["affectedOutputs"] == []
    assert impact["manualReviewRequired"] is True


def test_hole_radius_change_marks_views_and_outputs(tmp_path):
    before = snapshot(base_identity(), sample_spec(), tmp_path,
                      outputs=[{"kind": "pdf", "path": str(tmp_path / "a.pdf")}])
    changed = identity([
        face("p1", "凸台-拉伸1", "plane"),
        face("p2", "凸台-拉伸1", "plane"),
        cylinder("h1", "凸台-拉伸1", [-30, 15, -6], 5),
        cylinder("h2", "凸台-拉伸1", [30, -10, -6], 2),
    ])
    impact = guard.compare_snapshots(before, changed)
    assert impact["status"] == "changed"
    assert impact["holes"][0]["pid"] == "h1"
    assert impact["holes"][0]["radiusChanged"] is True
    assert impact["holes"][0]["moved"] is False
    assert impact["holes"][0]["beforeRadiusMm"] == pytest.approx(4)
    assert impact["holes"][0]["afterRadiusMm"] == pytest.approx(5)
    assert impact["featuresAffected"] == ["凸台-拉伸1"]
    assert impact["affectedViews"] == ["front", "sections:S1", "details:D1"]
    assert impact["affectedOutputs"][0]["kind"] == "pdf"
    assert {reason["code"] for reason in impact["reasons"]} >= {"HOLE_CHANGED"}


def test_hole_moved_is_detected(tmp_path):
    before = snapshot(base_identity(), sample_spec(), tmp_path)
    changed = identity([
        face("p1", "凸台-拉伸1", "plane"),
        face("p2", "凸台-拉伸1", "plane"),
        cylinder("h1", "凸台-拉伸1", [-20, 15, -6], 4),
        cylinder("h2", "凸台-拉伸1", [30, -10, -6], 2),
    ])
    impact = guard.compare_snapshots(before, changed)
    assert impact["holes"][0]["moved"] is True
    assert impact["holes"][0]["radiusChanged"] is False


def test_removed_face_is_blocking(tmp_path):
    before = snapshot(base_identity(), sample_spec(), tmp_path)
    changed = identity([
        face("p1", "凸台-拉伸1", "plane"),
        cylinder("h1", "凸台-拉伸1", [-30, 15, -6], 4),
        cylinder("h2", "凸台-拉伸1", [30, -10, -6], 2),
    ])
    impact = guard.compare_snapshots(before, changed)
    assert impact["faces"]["removed"][0]["pid"] == "p2"
    blocking = [reason for reason in impact["reasons"] if reason["severity"] == "blocking"]
    assert blocking and blocking[0]["code"] == "FACE_REMOVED"


def test_spec_file_change_is_detected(tmp_path):
    before = snapshot(base_identity(), sample_spec(), tmp_path)
    spec_path = tmp_path / "drawing.spec.json"
    spec_path.write_text(json.dumps({**sample_spec(), "note": "v2"}), encoding="utf-8")
    impact = guard.compare_snapshots(before, base_identity(), spec_path=spec_path)
    assert impact["specShaChanged"] is True
    assert impact["status"] == "changed"
    codes = {reason["code"] for reason in impact["reasons"]}
    assert "SPEC_CHANGED" in codes
    assert impact["affectedViews"] == ["front", "sections:S1", "details:D1"]


def test_drawing_view_index_extracts_standard_and_auxiliary():
    index = guard.drawing_view_index({
        "views": {
            "front": {}, "top": {},
            "sections": [{"id": "S1", "label": "A"}],
            "details": [{"id": "D1", "label": "B", "baseView": "top"}],
        }
    })
    assert index["standard"] == ["front", "top"]
    assert index["sections"][0]["baseView"] == "front"
    assert index["details"][0]["baseView"] == "top"


def spec_with_bindings():
    spec = sample_spec()
    spec["holeRequirements"] = [
        {"id": "H1", "specification": "Ø8 通孔", "count": 1, "locationsMm": [[-30, 15]]},
        {"id": "H2", "specification": "Ø4 通孔", "count": 1, "locationsMm": [[30, -10]]},
    ]
    spec["requiredDimensions"] = [
        {"id": "D1", "kind": "diameter", "view": "front", "valueMm": 8, "positionMm": [200, 100],
         "holeId": "H1", "target": {"kind": "circle", "centerMm": [-30, 15, 0], "radiusMm": 4}},
        {"id": "D2", "kind": "diameter", "view": "front", "valueMm": 4, "positionMm": [220, 100],
         "target": {"kind": "circle", "centerMm": [30, -10, 0], "radiusMm": 2}},
    ]
    return spec


def test_hole_binding_maps_to_requirement_and_dimension(tmp_path):
    before = snapshot(base_identity(), spec_with_bindings(), tmp_path)
    changed = identity([
        face("p1", "凸台-拉伸1", "plane"),
        face("p2", "凸台-拉伸1", "plane"),
        cylinder("h1", "凸台-拉伸1", [-30, 15, -6], 5),
        cylinder("h2", "凸台-拉伸1", [30, -10, -6], 2),
    ])
    impact = guard.compare_snapshots(before, changed)
    assert impact["affectedHoleIds"] == ["H1"]
    assert [item["id"] for item in impact["affectedDimensions"]] == ["D1"]
    assert impact["affectedDimensions"][0]["reason"] == "holeId"
    assert "DIMENSIONS_AFFECTED" in {reason["code"] for reason in impact["reasons"]}


def test_dimension_without_hole_id_is_not_claimed(tmp_path):
    before = snapshot(base_identity(), spec_with_bindings(), tmp_path)
    changed = identity([
        face("p1", "凸台-拉伸1", "plane"),
        face("p2", "凸台-拉伸1", "plane"),
        cylinder("h1", "凸台-拉伸1", [-30, 15, -6], 4),
        cylinder("h2", "凸台-拉伸1", [30, -10, -6], 3),
    ])
    impact = guard.compare_snapshots(before, changed)
    assert impact["affectedHoleIds"] == ["H2"]
    assert impact["affectedDimensions"] == []


def test_spec_semantics_parses_diameter_and_bindings():
    semantics = guard.spec_semantics(spec_with_bindings())
    assert semantics["holes"][0]["diameterMm"] == 8
    assert semantics["dimensions"][0]["holeId"] == "H1"
    assert semantics["dimensions"][1]["holeId"] is None


def test_native_dimension_validation_accepts_hole_id_binding():
    from scripts.sw_drawing_native import validate_dimensions

    row = {"id": "D1", "kind": "diameter", "view": "front", "valueMm": 8,
           "positionMm": [200, 100], "holeId": "H1",
           "target": {"kind": "circle", "centerMm": [-30, 15, 0], "radiusMm": 4}}
    validate_dimensions([row])
    with pytest.raises(ValueError):
        validate_dimensions([{**row, "holeId": 123}])


def test_renamed_model_uses_signature_matching_without_flood(tmp_path):
    before_identity = base_identity()
    before = guard.build_snapshot(before_identity, model_path=tmp_path / "old-name.sldprt")
    renamed = identity([
        face("q1", "凸台-拉伸1", "plane"),
        face("q2", "凸台-拉伸1", "plane"),
        cylinder("qh1", "凸台-拉伸1", [-30, 15, -6], 4),
        cylinder("qh2", "凸台-拉伸1", [30, -10, -6], 2),
    ])
    impact = guard.compare_snapshots(before, renamed, model_path=tmp_path / "new-name.sldprt")
    assert impact["status"] == "changed"
    assert impact["modelPathChanged"] is True
    codes = {reason["code"] for reason in impact["reasons"]}
    assert "MODEL_PATH_CHANGED" in codes
    assert impact["faces"]["added"] == []
    assert impact["faces"]["removed"] == []
    assert impact["holes"] == []


def test_renamed_model_still_detects_radius_change(tmp_path):
    before = guard.build_snapshot(base_identity(), model_path=tmp_path / "old.sldprt")
    renamed = identity([
        face("q1", "凸台-拉伸1", "plane"),
        face("q2", "凸台-拉伸1", "plane"),
        cylinder("qh1", "凸台-拉伸1", [-30, 15, -6], 5),
        cylinder("qh2", "凸台-拉伸1", [30, -10, -6], 2),
    ])
    impact = guard.compare_snapshots(before, renamed, model_path=tmp_path / "new.sldprt")
    assert len(impact["holes"]) == 1
    assert impact["holes"][0]["radiusChanged"] is True
    assert impact["holes"][0]["beforeRadiusMm"] == pytest.approx(4)
    assert impact["holes"][0]["afterRadiusMm"] == pytest.approx(5)
    assert impact["faces"]["added"] == [] and impact["faces"]["removed"] == []


def test_snapshot_rejects_empty_identity():
    with pytest.raises(guard.ChangeSnapshotError):
        guard.build_snapshot({"faces": []})
