"""SW2026 端盖最小验收。使用空白会话、新建目录和合成几何，无需用户图纸。"""
import argparse
import json
import math
from pathlib import Path
import sys

import win32com.client

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.sw_connect import get_com_member as get, save_part_safe
from scripts.sw_export import export_to_step
from scripts.sw_part import extrude_circle_bosses, trim_outer_cylinder
from scripts.sw_review import run_review
from scripts.sw_session import SolidWorksSession


def volume_mm3(model):
    if not get(model, "ForceRebuild3", False):
        raise RuntimeError("重建失败")
    body, = get(model, "GetBodies2", 0, False)
    return get(body, "GetMassProperties", 1.0)[3] * 1e9


def run(output):
    sw = win32com.client.GetActiveObject("SldWorks.Application.34")
    if get(sw, "GetDocumentCount") != 0:
        raise RuntimeError("请使用空白 SW2026 会话")
    output.mkdir(parents=True, exist_ok=False)
    with SolidWorksSession(version=2026) as session:
        if session.connection_info["process_id"] != get(sw, "GetProcessID"):
            raise RuntimeError("会话发生变化")
        model = session.new_part()
        extrude_circle_bosses(model, [{"xy": [0, 0], "diameter": 58}], z_start_mm=0, z_end_mm=6)
        nominal = math.pi * 29**2 * 6
        if not math.isclose(volume_mm3(model), nominal, abs_tol=.001):
            raise RuntimeError("基体体积不符")
        # 两个圆心在同一分布圆上，间距不足 8 mm，需拆成两张草图。
        angle = math.radians(12)
        pair = [{"xy": [25.25, 0], "diameter": 8},
                {"xy": [25.25 * math.cos(angle), 25.25 * math.sin(angle)], "diameter": 8}]
        bosses = extrude_circle_bosses(model, pair, z_start_mm=3.2, z_end_mm=6)
        before = volume_mm3(model)
        if len(bosses) != 2 or before <= nominal:
            raise RuntimeError("未得到两个独立拉伸及外突")
        if not export_to_step(model, str(output / "before.step")):
            raise RuntimeError("修齐前 STEP 导出失败")
        trim_outer_cylinder(model, 58, 63, 6, 2.8)
        after = volume_mm3(model)
        if not math.isclose(after, nominal, abs_tol=.001):
            raise RuntimeError("修齐后体积不符")
        saved = save_part_safe(model, output / "trimmed.SLDPRT")
        if not export_to_step(model, str(output / "after.step")):
            raise RuntimeError("修齐后 STEP 导出失败")
        report, _ = run_review(model, output, views=["isometric", "opposite_isometric", "front", "back"],
                               png_sheet=True, expected_outputs=[saved])
        if report["evaluation"]["status"] != "pass":
            raise RuntimeError("模型审查失败")
        session.close(model)
        reopened = session.open(saved, read_only=True, silent=True)
        if not math.isclose(volume_mm3(reopened), nominal, abs_tol=.001):
            raise RuntimeError("重开后体积不符")
    result = {"before_mm3": before, "after_mm3": after, "nominal_mm3": nominal,
              "review": report["evaluation"]}
    (output / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print("Geometry checked. Inspect review_views.png.", output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    run(parser.parse_args().output.resolve())
