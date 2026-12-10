"""剖视/局部视图局部坐标直连通道（画布直出）契约测试。"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "subskills" / "solidworks-engineering-drawing" / "scripts"))

import drawing_workflow as wf  # noqa: E402


class FakeView:
    Name = "工程图视图1"

    def __init__(self, box=None, view_type=7):
        self._box = box or {"left": 0.1, "bottom": 0.05, "right": 0.22, "top": 0.11}
        self.Type = view_type

    def GetOutline(self):
        return dict(self._box)


def layout():
    return {
        "working_area": {"left": 0.012, "bottom": 0.085, "right": 0.408, "top": 0.285},
        "gap_m": 0.018,
    }


def patch_creators(monkeypatch):
    captured = {}

    def fake_section(model, base_name, line_m, **kwargs):
        captured["section"] = {"base": base_name, "line_m": list(line_m), **kwargs}
        return FakeView(view_type=2)

    def fake_detail(model, base_name, center_m, radius_m, **kwargs):
        captured["detail"] = {"base": base_name, "center_m": list(center_m), "radius_m": radius_m, **kwargs}
        return FakeView(view_type=3)

    monkeypatch.setattr(wf, "create_section_view", fake_section)
    monkeypatch.setattr(wf, "create_detail_view", fake_detail)
    return captured


def test_local_coordinates_bypass_layout_conversion(monkeypatch):
    captured = patch_creators(monkeypatch)
    spec = {"views": {
        "front": {},
        "sections": [{"id": "S1", "lineMmLocal": [-40, 10, 40, -5], "positionMm": [300, 150]}],
        "details": [{"id": "D1", "centerMmLocal": [30, -10], "radiusMm": 8, "positionMm": [360, 150]}],
    }}
    result = wf.create_auxiliary_views(None, spec, layout(), {"front": FakeView()})
    assert result["status"] == "pass"
    assert captured["section"]["line_m"] == pytest.approx([-0.04, 0.01, 0.04, -0.005])
    assert captured["detail"]["center_m"] == pytest.approx([0.03, -0.01])
    assert captured["detail"]["radius_m"] == pytest.approx(0.008)
    assert result["views"][0]["derived"]["lineMmLocal"] == "explicit_view_local"
    assert result["views"][1]["derived"]["centerMmLocal"] == "explicit_view_local"


def test_sheet_millimeter_inputs_still_convert_via_base_center(monkeypatch):
    captured = patch_creators(monkeypatch)
    spec = {"views": {
        "front": {},
        "sections": [{"id": "S1", "lineMm": [100, 50, 110, 50], "positionMm": [300, 150]}],
        "details": [{"id": "D1", "centerMm": [160, 80], "radiusMm": 8, "positionMm": [360, 150]}],
    }}
    result = wf.create_auxiliary_views(None, spec, layout(), {"front": FakeView()})
    assert result["status"] == "pass"
    # 基础视图中心 = ((0.1+0.22)/2, (0.05+0.11)/2) = (0.16, 0.08)
    assert captured["section"]["line_m"] == pytest.approx([-0.06, -0.03, -0.05, -0.03])
    assert captured["detail"]["center_m"] == pytest.approx([0.0, 0.0])
    assert "lineMm" not in result["views"][0]["derived"]
    assert "centerMm" not in result["views"][1]["derived"]
