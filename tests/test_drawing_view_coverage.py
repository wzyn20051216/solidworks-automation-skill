"""任意正交视图子集与结构化剖视/局部视图的无 COM 契约测试。"""
from __future__ import annotations

from scripts.sw_drawing import (
    add_detail_view,
    add_section_view,
    generate_drawing_from_spec,
    plan_standard_view_layout,
    validate_generic_drawing_generation,
)
from scripts.sw_drawing_native import map_views


def _spec(views, **overrides):
    payload = {
        "schemaVersion": "1.0",
        "sourceModel": "C:/cad/plate.sldprt",
        "documentType": "part",
        "standard": "GB_T",
        "projection": "first_angle",
        "paperSize": "A3",
        "modelSizeMm": [120, 80, 12],
        "views": views,
        "outputs": {"slddrw": True, "pdf": True, "report": True},
    }
    payload.update(overrides)
    return payload


def _inside_working_area(layout):
    area = layout["working_area"]
    return all(
        view["box"]["left"] >= area["left"] - 1e-12
        and view["box"]["bottom"] >= area["bottom"] - 1e-12
        and view["box"]["right"] <= area["right"] + 1e-12
        and view["box"]["top"] <= area["top"] + 1e-12
        for view in layout["views"]
    )


def test_layout_supports_front_top_subset_only():
    layout = plan_standard_view_layout((0.12, 0.08, 0.012), views=["front", "top"], paper_size="A3", projection="third_angle")
    by_name = {item["name"]: item for item in layout["views"]}

    assert layout["status"] == "pass"
    assert sorted(by_name) == ["*Front", "*Top"]
    assert by_name["*Top"]["center"][1] > by_name["*Front"]["center"][1]
    assert _inside_working_area(layout)


def test_layout_places_bottom_left_and_isometric_per_projection():
    first = plan_standard_view_layout(
        (0.12, 0.08, 0.012),
        views=["front", "left", "bottom", "isometric"],
        paper_size="A3",
        projection="first_angle",
    )
    third = plan_standard_view_layout(
        (0.12, 0.08, 0.012),
        views=["front", "left", "bottom", "isometric"],
        paper_size="A3",
        projection="third_angle",
    )
    first_by_name = {item["name"]: item for item in first["views"]}
    third_by_name = {item["name"]: item for item in third["views"]}

    assert set(first_by_name) == {"*Front", "*Left", "*Bottom", "*Isometric"}
    # 第一角左视图在右侧、仰视图在上方；第三角相反。
    assert first_by_name["*Left"]["center"][0] > first_by_name["*Front"]["center"][0]
    assert first_by_name["*Bottom"]["center"][1] > first_by_name["*Front"]["center"][1]
    assert third_by_name["*Left"]["center"][0] < third_by_name["*Front"]["center"][0]
    assert third_by_name["*Bottom"]["center"][1] < third_by_name["*Front"]["center"][1]
    assert _inside_working_area(first) and _inside_working_area(third)


def test_layout_keeps_six_views_inside_working_area_when_scale_is_small():
    layout = plan_standard_view_layout(
        (2.4, 1.8, 0.9),
        views=["front", "top", "bottom", "left", "right", "isometric"],
        paper_size="A3",
        projection="third_angle",
    )

    assert layout["status"] == "pass"
    assert layout["scale"] < 1.0
    assert len(layout["views"]) == 6
    assert _inside_working_area(layout)


def test_gate_accepts_structured_sections_and_details_without_com_mutation():
    payload = _spec(
        views={
            "front": {},
            "top": {},
            "sections": [{"id": "S1", "baseView": "front", "label": "A", "lineMm": [10, 0, 10, 40], "flip": False, "notAligned": False}],
            "details": [{"id": "D1", "baseView": "top", "label": "B", "radiusMm": 5, "scale": "2:1", "style": 0, "showType": 1}],
        },
    )

    assert validate_generic_drawing_generation(payload)["issues"] == []


def test_gate_blocks_invalid_auxiliary_view_requests():
    class MustNotBeTouched:
        def __getattr__(self, name):
            raise AssertionError(f"能力预检后不应访问 COM: {name}")

    payload = _spec(
        views={
            "front": {},
            "sections": [
                {"id": "1bad", "baseView": "isometric", "lineMm": [5, 5, 5, 5], "foo": True},
            ],
            "details": [
                {"id": "1detail", "baseView": "front", "radiusMm": -1, "scale": "0:1"},
            ],
        },
    )

    result = generate_drawing_from_spec(MustNotBeTouched(), payload, payload["sourceModel"])

    assert result["status"] == "blocked"
    assert result["stage"] == "capability_preflight"
    issues = [item for item in result["issues"] if item["code"] == "DRAWING_AUXILIARY_VIEW_SPEC_INVALID"]
    assert len(issues) >= 4


def test_gate_requires_front_and_rejects_view_options_beyond_position():
    no_front = validate_generic_drawing_generation(_spec(views={"top": {}}))
    extra = validate_generic_drawing_generation(_spec(views={"front": {"name": "自定义"}}))

    assert any(item["code"] == "DRAWING_STANDARD_VIEW_SET_UNSUPPORTED" for item in no_front["issues"])
    assert any(item["code"] == "DRAWING_VIEW_OPTIONS_UNSUPPORTED" for item in extra["issues"])


def test_add_section_view_uses_seven_parameter_api():
    calls = []

    class Drawing:
        def CreateSectionViewAt5(self, *args):
            calls.append(args)
            return object()

    add_section_view(Drawing(), 0.1, 0.2, label="B", options=5)

    assert calls == [(0.1, 0.2, 0.0, "B", 5, None, 0.0)]


def test_add_detail_view_uses_twelve_parameter_api():
    calls = []

    class Drawing:
        def CreateDetailViewAt4(self, *args):
            calls.append(args)
            return object()

    add_detail_view(Drawing(), 0.1, 0.2, label="C", scale=(3.0, 1.0), style=1, show_type=0)

    assert calls == [(0.1, 0.2, 0.0, 1, 3.0, 1.0, "C", 0, True, False, False, 1)]


class _LocalizedView:
    """@brief 模拟中文 SolidWorks 只接受本地化视图名时的返回值。"""

    def __init__(self, name):
        self.Name = name
        self.orientation = name
        self.ScaleRatio = ()
        self._position = None

    @property
    def Position(self):
        return self._position

    @Position.setter
    def Position(self, value):
        decoded = getattr(value, "value", value)
        self._position = tuple(decoded) if decoded is not None else None

    def SetViewPosition(self, position, _auto):
        decoded = getattr(position, "value", position)
        self._position = tuple(decoded)
        return True

    def GetOrientationName(self):
        return self.orientation


def test_create_views_falls_back_to_localized_names():
    from scripts.sw_drawing import create_adaptive_standard_views

    localized = {"*前视", "*上视", "*下视", "*左视", "*等轴测"}

    class Drawing:
        def __init__(self):
            self.calls = []

        def CreateDrawViewFromModelView3(self, _path, name, _x, _y, _z):
            self.calls.append(name)
            return _LocalizedView(name) if name in localized else None

    layout = plan_standard_view_layout(
        (0.12, 0.08, 0.012),
        views=["front", "top", "bottom", "left", "isometric"],
        paper_size="A3",
        projection="first_angle",
    )
    drawing = Drawing()

    result = create_adaptive_standard_views(drawing, "part.sldprt", layout)

    assert result["status"] == "pass"
    assert result["view_count"] == 5
    assert drawing.calls[:2] == ["*Front", "*前视"]
    assert localized <= set(drawing.calls)


def test_sheet_mapping_keeps_named_auxiliary_orientations():
    from scripts.sw_drawing import _MODULE

    class View:
        def __init__(self, name, orientation, position):
            self.Name, self.Type, self.Position = name, 7, position
            self.orientation = orientation

        def GetOrientationName(self):
            return self.orientation

        def GetBaseView(self):
            return None

    mapping, _, method = _MODULE._map_standard_views_from_sheet_views([
        View("v1", "*前视", (0.15, 0.13)),
        View("v2", "*左视", (0.05, 0.13)),
        View("v3", "*仰视", (0.15, 0.21)),
        View("v4", "*等轴测", (0.30, 0.05)),
    ])

    assert set(mapping) == {"front", "left", "bottom", "isometric"}
    assert method == "orientation_name"


def test_native_map_views_accepts_requested_subset():
    class View:
        def __init__(self, name):
            self.Name = name

    class Sheet:
        def GetViews(self):
            return [View("Drawing View1"), View("Drawing View2")]

    class Drawing:
        def GetCurrentSheet(self):
            return Sheet()

    creation = {"views": [
        {"name": "*Front", "actual_name": "Drawing View1"},
        {"name": "*Left", "actual_name": "Drawing View2"},
    ]}

    mapped = map_views(Drawing(), creation)

    assert set(mapped) == {"front", "left"}
