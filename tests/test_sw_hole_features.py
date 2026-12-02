"""@brief 复杂孔槽创建封装的离线回归测试。"""

from contextlib import contextmanager

import pytest

from scripts import sw_hole_features as holes


class FakeFeature:
    """@brief 模拟 SolidWorks Feature。"""

    Name = ""


class FakeFeatureManager:
    """@brief 记录沉头锥形切除参数。"""

    def __init__(self):
        self.cut_calls = []
        self.chamfer_calls = []

    def FeatureCut4(self, *args):
        self.cut_calls.append(args)
        return FakeFeature()

    def InsertFeatureChamfer(self, *args):
        self.chamfer_calls.append(args)
        return FakeFeature()


class FakeModel:
    """@brief 仅提供复杂孔模块直接访问的 FeatureManager。"""

    def __init__(self):
        self.FeatureManager = FakeFeatureManager()

    def ClearSelection2(self, clear_all):
        return clear_all


@pytest.fixture
def fake_ops(monkeypatch):
    """@brief 用可观测假对象替换草图与普通切除。"""
    calls = {"circles": [], "slots": [], "cuts": [], "selected": []}

    @contextmanager
    def fake_sketch(model, plane_name):
        yield f"Sketch_{plane_name}"

    def fake_circle(model, x, y, radius):
        calls["circles"].append((x, y, radius))
        return object()

    def fake_slot(model, x1, y1, x2, y2, radius):
        calls["slots"].append((x1, y1, x2, y2, radius))
        return [object()]

    def fake_cut(model, sketch_name, depth, **kwargs):
        calls["cuts"].append((sketch_name, depth, kwargs))
        return FakeFeature()

    monkeypatch.setattr(holes, "sketch", fake_sketch)
    monkeypatch.setattr(holes, "sketch_circle", fake_circle)
    monkeypatch.setattr(holes, "sketch_slot", fake_slot)
    monkeypatch.setattr(holes, "extrude_cut", fake_cut)
    monkeypatch.setattr(holes, "_find_hole_entry_edge", lambda *args: object())
    monkeypatch.setattr(holes, "_select_com_object", lambda edge, append=False, mark=0: True)
    return calls


def test_counterbore_creates_through_and_recess_cuts(fake_ops) -> None:
    evidence = holes.create_counterbore_hole(FakeModel(), (0.02, 0.03), 0.006, 0.012, 0.004)

    assert fake_ops["circles"] == [(0.02, 0.03, 0.003), (0.02, 0.03, 0.006)]
    assert [depth for _sketch, depth, _kwargs in fake_ops["cuts"]] == [0.0, 0.004]
    assert evidence["feature_kind"] == "counterbore"
    assert evidence["counterbore_diameter_mm"] == 12.0
    assert evidence["counterbore_depth_mm"] == 4.0


def test_countersink_computes_depth_from_included_angle(fake_ops) -> None:
    model = FakeModel()
    evidence = holes.create_countersink_hole(model, (0.01, 0.02), 0.005, 0.010, included_angle_deg=90.0)

    assert evidence["feature_kind"] == "countersink"
    assert evidence["countersink_angle_deg"] == 90.0
    assert model.FeatureManager.chamfer_calls[0][0:2] == (4, 1)
    assert model.FeatureManager.chamfer_calls[0][2] == pytest.approx(0.0025)
    assert model.FeatureManager.chamfer_calls[0][3] == pytest.approx(0.7853981633974483)


def test_semicircular_slot_uses_half_width_as_slot_radius(fake_ops) -> None:
    evidence = holes.create_semicircular_slot(FakeModel(), (0.01, 0.02), (0.04, 0.02), 0.010, depth=0.0)

    assert fake_ops["slots"] == [(0.01, 0.02, 0.04, 0.02, 0.005)]
    assert fake_ops["cuts"][0][1] == 0.0
    assert evidence["through"] is True
    assert evidence["width_mm"] == 10.0


def test_through_hole_reverse_direction_flips_cut_direction(fake_ops) -> None:
    default = holes.create_through_hole(FakeModel(), (0.0, 0.0), 0.006)
    reversed_hole = holes.create_through_hole(FakeModel(), (0.0, 0.0), 0.006, reverse_direction=True)

    assert default["reverse_direction"] is False
    assert reversed_hole["reverse_direction"] is True
    assert [kwargs for _sketch, _depth, kwargs in fake_ops["cuts"]] == [
        {"direction": True},
        {"direction": False},
    ]


def test_reverse_direction_applies_to_counterbore_recess_and_slot(fake_ops) -> None:
    holes.create_counterbore_hole(FakeModel(), (0.0, 0.0), 0.006, 0.012, 0.004, reverse_direction=True)
    holes.create_semicircular_slot(
        FakeModel(), (0.0, 0.0), (0.02, 0.0), 0.010, reverse_direction=True
    )

    assert [kwargs for _sketch, _depth, kwargs in fake_ops["cuts"]] == [
        {"direction": False},
        {"direction": False},
        {"direction": False},
    ]


def test_failed_reversed_cut_reports_actual_com_direction(fake_ops, monkeypatch):
    monkeypatch.setattr(holes, "extrude_cut", lambda *args, **kwargs: None)
    with pytest.raises(holes.HoleFeatureCreationError) as error:
        holes.create_through_hole(FakeModel(), (0.0, 0.0), 0.006, reverse_direction=True)
    assert error.value.diagnostics["direction_reversed"] is False


def test_hole_pattern_preserves_explicit_positions(fake_ops) -> None:
    evidence = holes.create_hole_pattern(
        FakeModel(),
        [(0.01, 0.02), (0.03, 0.04)],
        holes.create_blind_hole,
        diameter=0.008,
        depth=0.010,
        name="定位盲孔",
    )

    assert [item["center_mm"] for item in evidence] == [[10.0, 20.0], [30.0, 40.0]]
    assert [item["feature_names"][0] for item in evidence] == ["定位盲孔_1", "定位盲孔_2"]


@pytest.mark.parametrize(
    "call",
    [
        lambda model: holes.create_blind_hole(model, (0.0, 0.0), 0.0, 0.01),
        lambda model: holes.create_counterbore_hole(model, (0.0, 0.0), 0.008, 0.006, 0.003),
        lambda model: holes.create_countersink_hole(model, (0.0, 0.0), 0.005, 0.010, 180.0),
        lambda model: holes.create_semicircular_slot(model, (0.0, 0.0), (0.0, 0.0), 0.010),
    ],
)
def test_invalid_hole_parameters_fail_before_com(call, fake_ops) -> None:
    with pytest.raises(ValueError):
        call(FakeModel())


def test_failed_through_cut_reports_state_without_retrying_or_changing_direction(fake_ops, monkeypatch):
    """缺少 COM 诊断成员仍保留原始失败；不能擅自反向重试。"""
    calls = []
    def fail(*args, **kwargs):
        calls.append((args, kwargs))
        return None
    monkeypatch.setattr(holes, "extrude_cut", fail)
    with pytest.raises(holes.HoleFeatureCreationError, match="SolidWorks 未创建特征: H_Reopen") as error:
        holes.create_through_hole(FakeModel(), (0.01, 0.02), .006, name="H_Reopen")
    assert len(calls) == 1 and calls[0][0][2] == 0.0 and calls[0][1] == {"direction": True}
    assert error.value.code == "SW_HOLE_NOT_CREATED"
    assert error.value.diagnostics["state"] == "after_failed_cut"
    assert error.value.diagnostics["direction_reversed"] is True
    assert error.value.diagnostics["sketch_name"] == "Sketch_Front Plane"
    assert error.value.diagnostics["selection_count"] is None
    assert error.value.diagnostics["solid_body_count"] is None


def test_failed_cut_can_report_selection_editing_and_body_state(fake_ops, monkeypatch):
    from types import SimpleNamespace
    model = FakeModel()
    model.SelectionManager = SimpleNamespace(GetSelectedObjectCount2=lambda mark: 0)
    model.SketchManager = SimpleNamespace(ActiveSketch=None)
    model.GetBodies2 = lambda kind, hidden: [object()]
    monkeypatch.setattr(holes, "extrude_cut", lambda *args, **kwargs: None)
    with pytest.raises(holes.HoleFeatureCreationError) as error:
        holes.create_through_hole(model, (0, 0), .006)
    assert error.value.diagnostics["selection_count"] == 0
    assert error.value.diagnostics["editing_sketch"] is False
    assert error.value.diagnostics["solid_body_count"] == 1
