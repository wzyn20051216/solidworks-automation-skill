"""长圆槽草图的 COM 调用契约（离线替身；真实几何另由 SolidWorks 真机回归验证）。"""
import pytest

from scripts import sw_part


class FakeSketchManager:
    """记录 CreateSketchSlot 的入参。"""

    def __init__(self):
        self.slot_calls = []
        self.ret = [object()]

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
    assert args[1] == pytest.approx(0.016)
    assert args[2] == pytest.approx(0.016)
    assert args[3:9] == pytest.approx((0.01, 0.02, 0.0, 0.04, 0.02, 0.0))
    assert args[9:] == (0, 0, 0, 1, False)


def test_sketch_slot_keeps_endpoint_coordinates_when_doubling_radius() -> None:
    """±20mm 端点、R8 槽：端点坐标原样保留，Width 为 16mm 而不是 8mm。"""
    model = FakeModel()

    sw_part.sketch_slot(model, -0.020, 0.0, 0.020, 0.0, 0.008)

    args = model.SketchManager.slot_calls[0]
    assert args[1] == pytest.approx(0.016)
    assert args[3:9] == pytest.approx((-0.020, 0.0, 0.0, 0.020, 0.0, 0.0))
