"""自动主视和原生派生视图的规格、投影与几何复核。"""
from types import SimpleNamespace

import pytest

from scripts.drawing_spec import validate_drawing_spec
from scripts.sw_drawing import _MODULE, validate_generic_drawing_generation
from scripts.sw_drawing_views import _oriented_model_size, derived_view_matches, requires_view_automation, verify_projected_views


def spec():
    return {
        "schemaVersion": "1.0", "sourceModel": "C:/cad/cavity.sldprt", "documentType": "part",
        "standard": "GB_T", "projection": "first_angle", "paperSize": "A2", "scale": "1:1",
        "views": {
            "front": {"orientation": "auto"}, "top": {}, "right": {},
            "sections": [{"id": "A", "parentView": "front", "axis": "vertical", "throughMm": [0, 0, 0],
                          "positionMm": [458, 194]}],
            "details": [{"id": "B", "parentView": "front", "centerMm": [35, 18, -22.5], "radiusMm": 11,
                         "positionMm": [480, 316], "scale": "2:1"}],
        },
        "outputs": {"slddrw": True, "pdf": True, "report": True},
    }


def test_automatic_and_derived_views_fit_the_existing_spec_contract():
    assert validate_drawing_spec(spec())["status"] == "pass"
    assert validate_generic_drawing_generation(spec())["status"] == "pass"


def test_sheet_coordinates_can_be_used_with_model_coordinates():
    payload = spec()
    sheet_section = {"id": "S1", "baseView": "left", "label": "C", "lineMm": [10, 0, 10, 40]}
    payload["views"]["left"] = {}
    payload["views"]["sections"].append(sheet_section)
    assert validate_drawing_spec(payload)["status"] == "pass"
    assert validate_generic_drawing_generation(payload)["status"] == "pass"

    payload["views"] = {"front": {}, "left": {}, "sections": [sheet_section]}
    assert not requires_view_automation(payload)
    assert validate_drawing_spec(payload)["status"] == "pass"
    sheet_section["parentView"] = "left"
    assert validate_drawing_spec(payload)["status"] == "blocked"


@pytest.mark.parametrize("change,code", [
    ({"id": "A"}, "DRAWING_AUXILIARY_VIEW_ID_DUPLICATE"),
    ({"positionMm": [595, 302]}, "DRAWING_POSITION_OUTSIDE_SHEET"),
    ({"scale": "2:0"}, "DRAWING_DETAIL_SCALE_INVALID"),
    ({"parentView": "isometric"}, "DRAWING_REQUESTED_VIEWS_UNSUPPORTED"),
    ({"parentView": "left"}, "DRAWING_AUXILIARY_VIEW_SPEC_INVALID"),
])
def test_bad_derived_view_requests_block_before_com(change, code):
    payload = spec()
    payload["views"]["details"][0].update(change)
    result = validate_generic_drawing_generation(payload)
    assert result["status"] == "blocked"
    assert any(item["code"] == code for item in result["issues"])


def transform(rotation, offset=(0, 0, 0), scale=1.0):
    return [*rotation, *offset, scale, 0, 0, 0]


IDENTITY = (1, 0, 0, 0, 1, 0, 0, 0, 1)
TOP_AS_FRONT = (1, 0, 0, 0, 0, 1, 0, -1, 0)


def test_sheet_coordinates_account_for_parent_view_scale(monkeypatch):
    inverse = SimpleNamespace(ArrayData=transform(IDENTITY, (-0.564, -0.463, 0), 2))
    front = SimpleNamespace(Name="Front", GetOutline=(0.2436, 0.2031, 0.3204, 0.2599),
                            GetSketch=SimpleNamespace(ModelToSketchTransform=inverse))
    payload = {"views": {
        "sections": [{"id": "A", "lineMm": [232, 234.5, 332, 234.5], "positionMm": [463, 155]}],
        "details": [{"id": "B", "centerMm": [299.5, 242.75], "radiusMm": 5.5, "positionMm": [480, 316]}],
    }}
    calls = {}

    def section(_drawing, _name, line, **_options):
        calls["line"] = line
        return SimpleNamespace(Type=2, Name="Section")

    def detail(_drawing, _name, center, radius, **_options):
        calls["circle"] = (*center, radius)
        return SimpleNamespace(Type=3, Name="Detail")

    monkeypatch.setattr(_MODULE, "create_section_view", section)
    monkeypatch.setattr(_MODULE, "create_detail_view", detail)
    result = _MODULE.create_auxiliary_views(object(), payload, {}, {"front": front})

    assert result["status"] == "pass"
    assert calls["line"] == pytest.approx((-0.1, 0.006, 0.1, 0.006))
    assert calls["circle"] == pytest.approx((0.035, 0.0225, 0.011))


def test_top_as_main_view_requires_parent_relative_projections():
    front = SimpleNamespace(Name="Front", Type=7, GetOrientationName="*上视", Position=(0.28, 0.27),
                            ModelToViewTransform=SimpleNamespace(ArrayData=transform(TOP_AS_FRONT)))
    top = SimpleNamespace(Type=4, GetBaseView=front, Position=(0.28, 0.16),
                          ModelToViewTransform=SimpleNamespace(ArrayData=transform((1, 0, 0, 0, -1, 0, 0, 0, -1))))
    right = SimpleNamespace(Type=4, GetBaseView=front, Position=(0.14, 0.27),
                            ModelToViewTransform=SimpleNamespace(ArrayData=transform((0, 0, 1, -1, 0, 0, 0, -1, 0))))
    views = {"front": front, "top": top, "right": right}
    selection = {"selected": {"orientation": "top"}}
    assert _oriented_model_size([120, 24, 80], transform(TOP_AS_FRONT)) == [120, 80, 24]
    verify_projected_views(views, selection, "first_angle")
    right.ModelToViewTransform.ArrayData = transform((0, 0, -1, 1, 0, 0, 0, -1, 0))
    with pytest.raises(RuntimeError, match="投影方向"):
        verify_projected_views(views, selection, "first_angle")


def test_automatic_main_view_with_optional_bottom_left_and_isometric():
    front = SimpleNamespace(Name="Front", Type=7, GetOrientationName="*上视", Position=(0.28, 0.27),
                            ModelToViewTransform=SimpleNamespace(ArrayData=transform(TOP_AS_FRONT)))
    bottom = SimpleNamespace(Type=4, GetBaseView=front, Position=(0.28, 0.16),
                             ModelToViewTransform=SimpleNamespace(ArrayData=transform(IDENTITY)))
    left = SimpleNamespace(Type=4, GetBaseView=front, Position=(0.14, 0.27),
                           ModelToViewTransform=SimpleNamespace(ArrayData=transform((0, 0, -1, 1, 0, 0, 0, -1, 0))))
    iso = SimpleNamespace(Type=7, GetOrientationName="*等轴测")
    selection = {"selected": {"orientation": "top"}}
    verify_projected_views({"front": front, "bottom": bottom, "left": left, "isometric": iso}, selection, "third_angle")


def test_native_section_must_cut_solid_at_the_requested_model_point():
    row = spec()["views"]["sections"][0]
    evidence = {
        "kind": "section", "label": "A", "scaleRatio": [1, 1], "parentScale": 1, "positionM": [0.458, 0.194],
        "visibleEdges": 9, "hatchCount": 1, "cutLineSketchM": [[0, -0.05, 0], [0, 0.05, 0]],
        "parentModelToSheet": transform(TOP_AS_FRONT, (0.277, 0.274, 0)),
        "parentSheetToSketch": transform(IDENTITY, (-0.277, -0.274, 0)),
    }
    assert derived_view_matches(evidence, row, "section")
    assert not derived_view_matches({**evidence, "hatchCount": 0}, row, "section")
    assert not derived_view_matches({**evidence, "cutLineSketchM": [[0.02, -0.05, 0], [0.02, 0.05, 0]]}, row, "section")


def test_detail_requires_the_requested_circle_and_rendered_anchor():
    row = spec()["views"]["details"][0]
    evidence = {
        "kind": "detail", "label": "B", "scaleRatio": [2, 1], "parentScale": 1,
        "visibleEdges": 2, "centerSketchM": [0.035, 0.0225, 0], "radiusSketchM": 0.011,
        "parentModelToSheet": transform(TOP_AS_FRONT, (0.277, 0.274, 0)),
        "parentSheetToSketch": transform(IDENTITY, (-0.277, -0.274, 0)),
        "modelToSheet": transform(TOP_AS_FRONT, (0.410, 0.271, 0), 2),
    }
    assert derived_view_matches(evidence, row, "detail")
    assert not derived_view_matches({**evidence, "radiusSketchM": 0.02}, row, "detail")
    assert not derived_view_matches({**evidence, "visibleEdges": 0}, row, "detail")
