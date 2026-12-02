"""Issue #96：材料位于草图基准面两侧时的通孔切除方向真机验收。"""
import argparse
import json
import math
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.sw_connect import get_com_member as get, get_sw_version
from scripts.sw_hole_features import create_through_hole, HoleFeatureCreationError
from scripts.sw_part import sketch, sketch_rectangle, extrude_boss
from scripts.sw_process import solidworks_processes
from scripts.sw_session import SolidWorksSession

PLATE_VOLUME_MM3 = 96000.0
REMOVED_MM3 = math.pi * 3 ** 2 * 20


def volume(model):
    """回读单实体体积，单位立方毫米。"""
    bodies = list(get(model, "GetBodies2", 0, False) or [])
    assert len(bodies) == 1
    return float(get(bodies[0], "GetMassProperties", 1.)[3]) * 1e9


def make_plate(session, positive_side):
    """创建 80×60×20 mm 板；positive_side 控制材料位于前视基准面 +Z 或 -Z 侧。"""
    model = session.new_part()
    with sketch(model) as ref:
        assert sketch_rectangle(model, 0, 0, .080, .060) is not None
    assert extrude_boss(model, ref, .020, direction=not positive_side) is not None
    assert math.isclose(volume(model), PLATE_VOLUME_MM3, abs_tol=1e-4)
    return model


def expect_hole(model, output_path, reverse_direction):
    """执行一次孔创建并核对体积变化；成功或失败都必须与预期一致。"""
    before = volume(model)
    try:
        evidence = create_through_hole(
            model, (0.0, 0.0), .006, name="H_Direction", reverse_direction=reverse_direction
        )
    except HoleFeatureCreationError as error:
        assert math.isclose(volume(model), before, abs_tol=1e-4), "失败后体积不应变化"
        return {"outcome": "failed", "diagnostics": error.diagnostics, "path": str(output_path)}
    removed = before - volume(model)
    assert math.isclose(removed, REMOVED_MM3, abs_tol=1e-4), f"减料量异常: {removed}"
    assert evidence["reverse_direction"] is reverse_direction
    return {"outcome": "created", "removed_mm3": removed, "evidence": evidence, "path": str(output_path)}


def run(version, output):
    """四组对照：正/负材料侧 × 默认/反向方向，保存零件和 JSON 报告。"""
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=False)
    before = solidworks_processes()
    assert before is not None and len(before) <= 1, "验收需要至多一个 SolidWorks 实例"
    report = {"status": "failed", "cases": []}
    try:
        with SolidWorksSession(version=version, wait_seconds=60) as session:
            assert get(session.sw, "GetDocumentCount") == 0, "需空白会话"
            report["environment"] = get_sw_version(session.sw)
            expectations = [
                (True, False, "created", "positive-default"),
                (True, True, "failed", "positive-reversed"),
                (False, False, "failed", "negative-default"),
                (False, True, "created", "negative-reversed"),
            ]
            for positive_side, reverse_direction, outcome, label in expectations:
                model = make_plate(session, positive_side)
                path = output / f"{label}.SLDPRT"
                row = expect_hole(model, path, reverse_direction)
                assert row["outcome"] == outcome, f"{label} 结果应为 {outcome}，实际 {row['outcome']}"
                assert session.save(model, str(path))
                row.update({"case": label, "positive_side": positive_side,
                            "reverse_direction": reverse_direction})
                report["cases"].append(row)
                print(json.dumps(row, ensure_ascii=False), flush=True)
                session.close(model)
            assert get(session.sw, "GetDocumentCount") == 0
        report["status"] = "passed"
    except Exception as error:
        report["error"] = repr(error)
        raise
    finally:
        (output / "hole-direction-report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", type=int, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(run(args.version, args.output), ensure_ascii=False, indent=2))
