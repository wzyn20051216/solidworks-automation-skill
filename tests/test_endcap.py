"""压铸端盖复盘回归。COM 只用替身，STEP 截面测试按需加载 OCP。"""
import json
import math
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts import sw_connect, sw_endcap, sw_part, sw_review, sw_session


@pytest.fixture
def plan():
    path = Path(__file__).resolve().parents[1] / "examples" / "endcap_plan.json"
    return json.loads(path.read_text(encoding="utf-8"))


def test_separate_drawing_and_plan_checks(plan):
    assert sw_endcap.check_endcap(plan)["status"] == "continue_planning"
    part = plan["plan"]
    for xy in part["anchors"].values():
        xy[0] *= -1
    part["ribs"].pop()
    part["ribs"][0]["top_z"] -= 1.3
    part["holes"][0].update(depth=4.0, surround="boss")
    part["bosses"][0]["xy"] = [25.25, 0]
    result = sw_endcap.check_endcap(plan)
    assert result["status"] == "review_required"
    assert result["overhangs_mm"] == {"B1": .25}
    for text in ["手性反转", "R2 缺失", "筋顶高度", "孔周凸台", "-0.8 mm"]:
        assert any(text in issue for issue in result["issues"])


def test_axial_band_excludes_the_flange(plan):
    plan["plan"]["bosses"][0].update(xy=[25.25, 0], z=[0, 3.2])
    assert not sw_endcap.check_endcap(plan)["overhangs_mm"]
    plan["plan"]["holes"][0]["depth"] = 3.2
    assert sw_endcap.check_endcap(plan)["status"] == "review_required"


def test_degenerate_anchor_and_duplicate_features_are_not_evidence(plan):
    plan["drawing"]["anchors"]["notch"] = [-9, 14]
    with pytest.raises(ValueError, match="共线"):
        sw_endcap.check_endcap(plan)
    plan["drawing"]["anchors"]["notch"] = [-16, -8]
    plan["plan"]["ribs"] *= 2
    with pytest.raises(ValueError, match="重复"):
        sw_endcap.check_endcap(plan)


def test_circle_clearance_and_invalid_radius():
    circles = [dict(xy=[x, 0], diameter=8) for x in (0, 8.05, 20)]
    assert sw_endcap.circle_batches(circles) == [[0, 2], [1]]
    circles[-1]["diameter"] = float("nan")
    with pytest.raises(ValueError):
        sw_part.extrude_circle_bosses(None, circles, z_start_mm=0, z_end_mm=1)


@pytest.mark.parametrize("cut, start, end, reverse", [
    (False, -3, 2, False), (False, 2, -3, True),
    (True, -3, 2, True), (True, 2, -3, False),
])
def test_z_direction_and_offset(monkeypatch, cut, start, end, reverse):
    model = Mock()
    monkeypatch.setattr(sw_part, "_ensure_sketch_selected", Mock())
    monkeypatch.setattr(sw_part, "preview_checkpoint", Mock())
    sw_part.extrude_z(model, "profile", z_start_mm=start, z_end_mm=end, cut=cut)
    manager = model.FeatureManager
    args = (manager.FeatureCut4 if cut else manager.FeatureExtrusion3).call_args.args
    assert args[2] is reverse and args[5] == pytest.approx(.005)
    offset = args[23:26] if cut else args[20:23]
    assert offset == (3, abs(start) / 1000, start < 0)
    with pytest.raises(ValueError):
        sw_part.extrude_z(model, "profile", z_start_mm=0, z_end_mm=0, cut=cut)


def test_trim_and_overlapping_bosses(monkeypatch):
    import contextlib
    model = SimpleNamespace(GetBodies2=lambda *_: [object()])
    monkeypatch.setattr(sw_part, "sketch", lambda *_: contextlib.nullcontext("profile"))
    circle, extrude, define = Mock(), Mock(), Mock()
    monkeypatch.setattr(sw_part, "_define_profile", define)
    monkeypatch.setattr(sw_part, "sketch_circle", circle)
    monkeypatch.setattr(sw_part, "extrude_z", extrude)
    sw_part.trim_outer_cylinder(model, 58, 63, 6, 2)
    assert [call.args[-1] for call in circle.call_args_list] == [.029, .0315]
    extrude.assert_called_once_with(model, "profile", z_start_mm=6, z_end_mm=4, cut=True)
    with pytest.raises(ValueError):
        sw_part.trim_outer_cylinder(model, 58, 57, 6, 2)
    bosses = [dict(xy=[x, 0], diameter=8) for x in (0, 7)]
    assert len(sw_part.extrude_circle_bosses(model, bosses, z_start_mm=0, z_end_mm=3)) == 2
    assert extrude.call_count == define.call_count == 3


def test_safe_part_save_preserves_files_and_checks_readback(tmp_path, monkeypatch):
    target = tmp_path / "part.SLDPRT"
    doc = SimpleNamespace(GetType=lambda: 1, GetPathName=lambda: str(target))
    save = Mock(return_value=False)
    monkeypatch.setattr(sw_connect, "save_document", save)
    with pytest.raises(RuntimeError, match="保存失败"):
        sw_connect.save_part_safe(doc, target)
    save.return_value = True
    with pytest.raises(RuntimeError, match="校验失败"):
        sw_connect.save_part_safe(doc, target)
    save.side_effect = lambda _, path: Path(path).write_bytes(b"part")
    assert sw_connect.save_part_safe(doc, target) == str(target.resolve())
    with pytest.raises(FileExistsError):
        sw_connect.save_part_safe(doc, target)
    assert save.call_count == 3


def test_exit_requires_owned_empty_matching_pid(monkeypatch):
    app = Mock()
    app.GetDocuments.return_value = []
    app.GetProcessID.return_value = 7
    info = {"started_by_cad_studio": True, "process_id": None}
    monkeypatch.setattr(sw_session, "connect_solidworks", lambda **_: (app, None, info))
    session = sw_session.SolidWorksSession()
    assert not session.quit_owned_instance()
    info["process_id"] = 8
    assert not session.quit_owned_instance()
    info["process_id"] = 7
    app.GetDocuments.return_value = [object()]
    assert not session.quit_owned_instance()
    app.ExitApp.assert_not_called()
    app.GetDocuments.return_value = []
    assert session.quit_owned_instance()
    app.ExitApp.assert_called_once()


def test_opposite_view_starts_from_standard_iso(monkeypatch, tmp_path):
    model = SimpleNamespace(ShowNamedView2=Mock(), ActiveView=SimpleNamespace(RotateAboutCenter=Mock()))
    monkeypatch.setattr(sw_review, "zoom_to_fit", Mock())
    sw_review.set_standard_view(model, "opposite_isometric")
    model.ShowNamedView2.assert_called_once_with("", 7)
    model.ActiveView.RotateAboutCenter.assert_called_once_with(0, math.pi)
    image = pytest.importorskip("PIL.Image")
    bmp = tmp_path / "view.bmp"
    image.new("RGB", (80, 40)).save(bmp)
    report = {"previews": [{"path": str(bmp)}] * 4, "cad_spec": {}}
    views = ["isometric", "opposite_isometric", "front", "back"]
    sw_review.save_review_sheet(report, views, tmp_path / "both.png")
    assert (tmp_path / "both.png").is_file()


def test_step_sampling_detects_only_the_interfering_band(tmp_path):
    pytest.importorskip("OCP")
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Fuse
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
    base = BRepPrimAPI_MakeCylinder(29, 6).Shape()
    axis = gp_Ax2(gp_Pnt(25.25, 0, 3.2), gp_Dir(0, 0, 1))
    boss = BRepPrimAPI_MakeCylinder(axis, 4, 2.8).Shape()
    part = BRepAlgoAPI_Fuse(base, boss).Shape()
    path = tmp_path / "sample.step"
    writer = STEPControl_Writer()
    writer.Transfer(part, STEPControl_AsIs)
    writer.Write(str(path))
    report = sw_endcap.sample_register_step(path, 58, [1, 5])
    assert report["status"] == "overhang_detected"
    assert report["samples"][0]["radial_excess_mm"] == 0
    assert report["samples"][1]["radial_excess_mm"] == pytest.approx(.25, abs=.001)
    with pytest.raises(ValueError, match="缺少有效截面"):
        sw_endcap.sample_register_step(path, 58, [9])
