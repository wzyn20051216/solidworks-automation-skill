"""SW2026 精密安装座验收。仅在空白会话中创建新零件，在副本上改尺寸。"""
import argparse
import json
import math
import shutil
import sys
from pathlib import Path

import win32com.client as com

ROOT = Path(__file__).resolve().parents[1]
CNC = ROOT / "subskills" / "solidworks-fillet-chamfer-cnc"
sys.path.insert(0, str(CNC / "scripts"))

import create_cnc_mount_template as cnc
from sw_connect import get_com_member as get, get_sw_version
from sw_document_data import update_dimension_mm
from sw_review import collect_geometry_measurements, save_review_sheet
from sw_session import SolidWorksSession


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def check_geometry(model):
    """核对原始尺寸、恢复后的尺寸和槽端圆心，体积基准来自精密样例。"""
    require(get(model, "ForceRebuild3", False), "重建失败")
    body, = get(model, "GetBodies2", 0, False)
    volume = get(body, "GetMassProperties", 1.0)[3] * 1e9
    meas = collect_geometry_measurements(model)
    for axis, size in zip(("length", "width", "height"), (120, 80, 28)):
        require(abs(meas["envelope_mm"][axis] - size) < .05, f"{axis} 超差")
    ends = [(-23, 0, 16), (23, 0, 16)] + [(x, y, 24) for x in (-45, 45) for y in (-3, 3)]
    for x, y, diameter in ends:
        require(any(abs(face["diameter_mm"] - diameter) < .01
                    and math.dist(face["origin_mm"][:2], (x, y)) < .01
                    and abs(face["axis"][2]) > .999 for face in meas["cylindrical_faces"]),
                f"缺少槽端圆弧: {x}, {y}, {diameter}")
    require(math.isclose(volume, 155223.325388, rel_tol=1e-5), f"体积超差: {volume}")
    return {"envelope_mm": meas["envelope_mm"], "volume_mm3": volume}


def change_base(model, sketches):
    base, = [item for item in sketches if "Base" in item["consumed_by"]]
    dimensions = {name: get(model.Parameter(name), "SystemValue") * 1000
                  for name in base["driving_dimensions"]}
    print("Base dimensions (mm)", dimensions)
    for name, value in dimensions.items():
        for nominal in (120, 80):
            if not any(math.isclose(value, size, abs_tol=.001) for size in (nominal, nominal / 2)):
                continue
            target = value * (nominal + 2) / nominal
            require(update_dimension_mm(model, name, target)["success"], f"无法修改 {name}")
            envelope = collect_geometry_measurements(model)["envelope_mm"]
            print("Edited envelope (mm)", envelope)
            axis = "length" if nominal == 120 else "width"
            require(abs(envelope[axis] - nominal - 2) < .05, f"底座未响应: {envelope}")
            require(update_dimension_mm(model, name, value)["success"], f"无法恢复 {name}")
            return {"dimension": name, "original_mm": value, "modified_mm": target,
                    "edited_envelope_mm": envelope}
    raise RuntimeError(f"未找到底座长宽尺寸: {dimensions}")


def run(output):
    sw = com.GetActiveObject("SldWorks.Application.34")
    pid = get(sw, "GetProcessID")
    require(get(sw, "GetDocumentCount") == 0, "请使用空白 SW2026 会话")
    output.mkdir(parents=True, exist_ok=False)
    params, validation = cnc.build_parameters(
        cnc.load_parameter_file(CNC / "examples" / "cnc_mount_precision_params.json"))
    with SolidWorksSession(version=2026) as session:
        require(session.connection_info["process_id"] == pid, "会话不一致")
        built = cnc.build_model(params, validation, output, "CNC_Precision", "strict", session=session)
        part = Path(built["part_path"])
        require(part.stat().st_size and Path(built["step_path"]).stat().st_size, "CAD 文件为空")
        report = json.loads(Path(built["review_path"]).read_text(encoding="utf-8"))
        save_review_sheet(report, ["isometric", "front", "top", "right"], output / "sheet.png")
        session.close(session.model)
        require(get(sw, "GetDocumentCount") == 0, "存在其他打开的文档")
        copy = output / "CNC_Edit_Test.SLDPRT"
        shutil.copyfile(part, copy)
        model = session.open(str(copy), silent=True)
        require(Path(get(model, "GetPathName")).resolve() == copy.resolve(), "未打开测试副本")
        before = check_geometry(model)
        evidence = cnc.verify_profiles(model)
        edit = change_base(model, evidence["sketches"])
        restored = check_geometry(model)
        cnc.verify_profiles(model)
    require(get(sw, "GetDocumentCount") == 0, "测试文档未关闭")
    require(all(t["status"] == "pass" for t in built["treatments"]), "圆角或倒角降级")
    require(report["evaluation"]["status"] == "pass", str(report["evaluation"]))
    result = {"version": get_sw_version(sw), "evaluation": report["evaluation"],
              "reopened": before, "sketches": evidence["sketches"], "edit": edit,
              "restored": restored}
    (output / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print("PASS", output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path, help="新的验收目录")
    run(parser.parse_args().output.resolve())
