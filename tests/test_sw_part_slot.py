"""长圆槽草图的 COM 调用契约（离线替身；真实几何另由 SolidWorks 真机回归验证）。"""
from types import SimpleNamespace

import pytest

from scripts import sw_part


class FakeSketchManager:
    """记录 CreateSketchSlot 的入参。"""

    def __init__(self):
        self.slot_calls = []
        self.ret = SimpleNamespace(Width=0.016)

    def CreateSketchSlot(self, *args):
        self.slot_calls.append(args)
        return self.ret


class FakeModel:
    """仅提供 SketchManager.CreateSketchSlot 的最小替身。"""

    def __init__(self):
        self.SketchManager = FakeSketchManager()


def test_sketch_slot_passes_full_width_to_create_sketch_slot() -> None:
    """radius 是槽端半径，传给 CreateSketchSlot 的 Width 必须是 2 * radius。"""
    model = FakeModel()

    result = sw_part.sketch_slot(model, 0.01, 0.02, 0.04, 0.02, 0.008)

    assert result is model.SketchManager.ret
    assert len(model.SketchManager.slot_calls) == 1
    args = model.SketchManager.slot_calls[0]
    assert args[0] == 0
    assert type(args[1]) is int and args[1] == 0  # CenterCenter
    assert args[2] == pytest.approx(0.016)
    assert args[3:9] == pytest.approx((0.01, 0.02, 0.0, 0.04, 0.02, 0.0))
    assert args[9:] == (0, 0, 0, 1, False)


def test_sketch_slot_keeps_endpoint_coordinates_when_doubling_radius() -> None:
    """±20mm 端点、R8 槽：端点坐标原样保留，Width 为 16mm 而不是 8mm。"""
    model = FakeModel()

    sw_part.sketch_slot(model, -0.020, 0.0, 0.020, 0.0, 0.008)

    args = model.SketchManager.slot_calls[0]
    assert args[2] == pytest.approx(0.016)
    assert args[3:9] == pytest.approx((-0.020, 0.0, 0.0, 0.020, 0.0, 0.0))


@pytest.mark.parametrize("result", [None, SimpleNamespace(Width=0.008)])
def test_missing_or_half_width_slot_stops_before_extrusion(result):
    model = FakeModel()
    model.SketchManager.ret = result
    with pytest.raises(RuntimeError, match="槽"):
        sw_part.sketch_slot(model, -.020, 0, .020, 0, .008)


def test_large_slot_does_not_switch_to_full_length_mode():
    model = FakeModel()
    model.SketchManager.ret = object()  # 绑定不提供 Width
    sw_part.sketch_slot(model, 0, 0, 0, .6, .4)
    assert model.SketchManager.slot_calls[0][:3] == (0, 0, .8)


@pytest.mark.parametrize("radius", [0, -1, float("inf"), float("nan")])
def test_invalid_radius_skips_com(radius):
    model = FakeModel()
    with pytest.raises(ValueError):
        sw_part.sketch_slot(model, 0, 0, 1, 0, radius)
    assert model.SketchManager.slot_calls == []
