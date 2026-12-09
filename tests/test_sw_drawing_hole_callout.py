"""孔向导落图规格、入口几何和多段 PDF 文字的离线回归。"""
from types import SimpleNamespace

import pytest

from scripts.drawing_spec import validate_drawing_spec
from scripts.sw_drawing import validate_generic_drawing_generation
from scripts.sw_drawing_hole_callout import _visible_openings
from scripts import sw_drawing_review


def spec(callout):
    return {
        "schemaVersion": "1.0", "sourceModel": "C:/cad/plate.sldprt", "documentType": "part",
        "standard": "GB_T", "projection": "first_angle", "paperSize": "A3",
        "views": {"front": {}, "top": {}, "right": {}},
        "professionalAnnotations": {"holeCallouts": [callout]},
        "outputs": {"slddrw": True, "pdf": True, "report": True},
    }


def test_hole_callout_schema_distinguishes_generation_from_legacy_review():
    executable = spec({"id": "H1", "view": "front", "featureName": "Hole1", "positionMm": [220, 230]})
    legacy = spec({"id": "H1", "view": "front", "text": "Ø6.6"})
    assert validate_drawing_spec(executable)["status"] == "pass"
    assert validate_generic_drawing_generation(executable)["status"] == "pass"
    assert validate_drawing_spec(legacy)["status"] == "pass"
    assert validate_generic_drawing_generation(legacy)["status"] == "blocked"
    legacy["requiredDimensions"] = [{
        "id": "WIDTH", "kind": "linear", "view": "front", "axis": "horizontal", "valueMm": 120,
        "positionMm": [220, 254], "target": {"kind": "line", "startMm": [-60, 40, 10], "endMm": [60, 40, 10]},
    }]
    assert validate_drawing_spec(legacy)["status"] == "pass"
    assert validate_generic_drawing_generation(legacy)["status"] == "blocked"


def test_hole_callout_and_derived_dimensions_share_unique_binding_ids():
    callout = {"id": "H1", "view": "front", "featureName": "Hole1", "positionMm": [220, 230],
               "locations": [{"id": "H1", "axis": "horizontal", "positionMm": [220, 254],
                              "datumEdge": {"kind": "line", "startMm": [-60, -40, 10], "endMm": [-60, 40, 10]}}]}
    result = validate_drawing_spec(spec(callout))
    assert result["status"] == "blocked"
    assert any(issue["code"] == "DRAWING_BINDING_ID_INVALID" for issue in result["issues"])


@pytest.mark.parametrize("expected_length,valid", [(20.6, True), (14.0, False)])
def test_slot_opening_edges_prove_full_length(expected_length, valid):
    wizard = SimpleNamespace(Name="Slot1", GetTypeName2="HoleWzd")
    base = SimpleNamespace(Name="Base", GetTypeName2="Boss")
    faces = [SimpleNamespace(GetFeature=wizard), SimpleNamespace(GetFeature=base, GetSurface=SimpleNamespace(IsPlane=True))]
    edges = [SimpleNamespace(GetTwoAdjacentFaces2=faces,
                             GetCurve=SimpleNamespace(IsCircle=True, CircleParams=(x, 0, 0.01, 0, 0, 1, 0.0033)))
             for x in (-0.007, 0.007)]
    view = SimpleNamespace(GetVisibleComponents=[object()], GetVisibleEntities2=lambda *_: edges)
    feature = {"name": "Slot1", "kind": "blind_slot", "quantity": 1,
               "opening_diameter_mm": 6.6, "sizes_mm": {"hw-slot-length": expected_length}}
    if valid:
        assert [target["centerMm"][0] for target, _ in _visible_openings(view, feature)] == [-7, 7]
    else:
        with pytest.raises(ValueError, match="全长"):
            _visible_openings(view, feature)


@pytest.mark.parametrize("depth_text,expected_status", [("8", "pass"), ("9", "review_required")])
def test_pdf_requires_every_wizard_callout_text_part(depth_text, expected_status, monkeypatch):
    parts = [{"text": "6.60 X 20.60", "position_m": [0.10, 0.10]}, {"text": "8", "position_m": [0.12, 0.10]}]
    spans = [
        {"text": "6.60 X 20.60", "bboxPt": [100, 194, 118, 197], "dimensionCandidate": False},
        {"text": depth_text, "bboxPt": [120, 194, 124, 197], "dimensionCandidate": True},
    ]
    pdf = {"status": "pass", "pages": [{"widthPt": 420, "heightPt": 297, "textSpans": spans}]}
    monkeypatch.setattr(sw_drawing_review._MODULE, "inspect_pdf_text_layout", lambda _: pdf)
    report = sw_drawing_review.inspect_pdf_dimension_rendering("drawing.pdf", {
        "sheet_size": {"width_m": 0.42, "height_m": 0.297},
        "dimensions": [{"name": "Slot1", "hole_callout_text_parts": parts}],
    })
    assert report["status"] == expected_status
    if depth_text == "8":
        assert report["matched"][0]["text"] == "6.60 X 20.60\n8"
        assert report["matched"][0]["bbox_pt"] == [100, 194, 124, 197]
    else:
        assert report["matched"] == []
        assert report["unmatched_dimension_indexes"] == [0]


@pytest.mark.parametrize("same_callout,height,expected_risks", [
    (True, 0.32, 0), (True, 1.0, 1), (False, 0.32, 1),
])
def test_pdf_keeps_separate_annotation_collisions(same_callout, height, expected_risks):
    overlap = {"page": 1, "firstSpanIndex": 0, "secondSpanIndex": 1, "intersectionHeightPt": height}
    pdf = {"overlaps": [overlap], "error_code": "DRAWING_PDF_TEXT_OVERLAP_RISK", "pages": [{
        "page": 1, "textSpans": [
            {"originPt": [100, 366.03], "fontSizePt": 12.403, "direction": [1, 0]},
            {"originPt": [110, 378.35], "fontSizePt": 12.404, "direction": [1, 0]},
        ],
    }]}
    rendering = {"matched": [{"page": 1, "dimension_index": 1,
                               "native_callout_span_indexes": [0, 1] if same_callout else [0]}]}
    revised = sw_drawing_review._MODULE._review_pdf_text_overlaps(pdf, rendering)
    assert len(revised["overlaps"]) == expected_risks
    assert len(revised.get("native_callout_font_contacts", [])) == 1 - expected_risks
    assert pdf["overlaps"] == [overlap]
