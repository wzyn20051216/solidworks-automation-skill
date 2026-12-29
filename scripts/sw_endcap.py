"""压铸端盖建模前检查。输入均为内腔视图的毫米坐标，无需启动 CAD。"""
import argparse
import json
import math
from pathlib import Path


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"需要有限数值: {value!r}")
    return float(value)


def _positive(value):
    value = _number(value)
    if value <= 0:
        raise ValueError("长度和直径必须大于零")
    return value


def _xy(point):
    if not isinstance(point, (tuple, list)):
        raise ValueError("xy 坐标需要二元数组")
    x, y = point
    return _number(x), _number(y)


def _turn(points):
    a, b, c = map(_xy, points)
    cross = (b[0]-a[0]) * (c[1]-a[1]) - (b[1]-a[1]) * (c[0]-a[0])
    if abs(cross) <= 1e-8 * max(math.dist(a, b) * math.dist(a, c), 1):
        raise ValueError("手性锚点重复或近似共线")
    return "ccw" if cross > 0 else "cw"


def _interval(pair):
    low, high = map(_number, pair)
    if low >= high:
        raise ValueError("Z 区间需要按下限、上限排列")
    return low, high


def circle_batches(circles, clearance_mm=0.05):
    """将实心凸台圆按输入顺序分组，返回各张草图的索引列表。不适用于环形孔。"""
    gap = _number(clearance_mm)
    if gap < 0:
        raise ValueError("轮廓间距不得为负")
    data = [(_xy(c["xy"]), _positive(c["diameter"]) / 2) for c in circles]
    groups = []
    for i, (center, radius) in enumerate(data):
        for group in groups:
            if all(math.dist(center, data[j][0]) > radius + data[j][1] + gap for j in group):
                group.append(i)
                break
        else:
            groups.append([i])
    return groups


def _inventory(items):
    if not isinstance(items, list):
        raise ValueError("特征清单必须是数组")
    result = {}
    for item in items:
        key = item["id"]
        if not isinstance(key, str) or not key.strip() or key in result:
            raise ValueError(f"特征标识缺失或重复: {key!r}")
        result[key] = item
    return result


def check_endcap(data):
    """比对独立录入的图纸与建模计划。通过只表示可以继续建模。"""
    drawing, plan = data["drawing"], data["plan"]
    issues = []
    anchors = drawing["anchors"]
    if len(anchors) != 3 or set(anchors) != set(plan["anchors"]):
        raise ValueError("图纸与方案需要同名的三个非对称锚点")
    points = [_xy(plan["anchors"][key]) for key in anchors]
    source_turn, plan_turn = _turn(anchors.values()), _turn(points)
    if source_turn != plan_turn:
        issues.append("视图手性反转")
    if any(math.dist(_xy(a), b) > 1e-6 for a, b in zip(anchors.values(), points)):
        issues.append("锚点坐标不一致")

    for kind in ("ribs", "holes"):
        expected, actual = _inventory(drawing[kind]), _inventory(plan[kind])
        for key in sorted(expected.keys() - actual.keys()):
            issues.append(f"{kind}/{key} 缺失")
        for key in sorted(actual.keys() - expected.keys()):
            issues.append(f"{kind}/{key} 多余")
        for key in sorted(expected.keys() & actual.keys()):
            ref, item = expected[key], actual[key]
            if kind == "ribs":
                for rib in (ref, item):
                    if _xy(rib["start"]) == _xy(rib["end"]):
                        raise ValueError(f"{key} 筋长度为零")
                if any(math.dist(_xy(ref[k]), _xy(item[k])) > 1e-6 for k in ("start", "end")):
                    issues.append(f"{key} 筋方向或起止点不符")
                if abs(_number(ref["top_z"]) - _number(item["top_z"])) > 1e-6:
                    issues.append(f"{key} 筋顶高度不符")
            else:
                if ref["surround"] not in ("flat", "boss") or item["surround"] != ref["surround"]:
                    issues.append(f"{key} 孔周凸台与图纸不符")
                if ref["kind"] not in ("blind", "through") or item["kind"] != ref["kind"]:
                    issues.append(f"{key} 盲孔/通孔类型不符")
                if item["kind"] == "blind":
                    remaining = _positive(ref["available"]) - _positive(item["depth"])
                    if remaining <= 0:
                        issues.append(f"{key} 盲孔剩余壁厚 {remaining:g} mm，存在穿透")
    register = drawing["register"]
    radius = _positive(register["diameter"]) / 2
    low, high = _interval(register["z"])
    overhangs = {}
    bosses = plan["bosses"]
    for name, boss in _inventory(bosses).items():
        bottom, top = _interval(boss["z"])
        if top <= low or bottom >= high:
            continue
        excess = math.hypot(*_xy(boss["xy"])) + _positive(boss["diameter"]) / 2 - radius
        if excess > 1e-9:
            overhangs[name] = round(excess, 6)
            issues.append(f"{name} 超出止口 {excess:g} mm，需修齐并复测")
    return {"status": "review_required" if issues else "continue_planning",
            "drawing_turn": source_turn, "plan_turn": plan_turn, "issues": issues,
            "overhangs_mm": overhangs, "circle_batches": circle_batches(bosses)}


def sample_register_step(path, diameter_mm, z_levels_mm):
    """用可选 OCP 在指定模型 Z 截面抽查最大半径。抽样不能证明整个止口合格。"""
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Section
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.STEPControl import STEPControl_Reader
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_SOLID
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS
    from OCP.gp import gp_Dir, gp_Pln, gp_Pnt

    radius = _positive(diameter_mm) / 2
    levels = [_number(z) for z in z_levels_mm]
    if not levels:
        raise ValueError("请给出配合区域内的 Z 截面")
    reader = STEPControl_Reader()
    if reader.ReadFile(str(path)) != IFSelect_RetDone or not reader.TransferRoots():
        raise ValueError("STEP 读取失败")
    shape = reader.OneShape()
    solids = TopExp_Explorer(shape, TopAbs_SOLID)
    if not solids.More():
        raise ValueError("STEP 中没有实体")
    solids.Next()
    if solids.More():
        raise ValueError("止口抽检仅支持单实体 STEP")
    samples = []
    for z in levels:
        plane = gp_Pln(gp_Pnt(0, 0, z), gp_Dir(0, 0, 1))
        section = BRepAlgoAPI_Section(shape, plane)
        if not section.IsDone():
            raise RuntimeError(f"Z={z} 截面求交失败")
        edges = TopExp_Explorer(section.Shape(), TopAbs_EDGE)
        maximum = None
        while edges.More():
            curve = BRepAdaptor_Curve(TopoDS.Edge_s(edges.Current()))
            start, end = curve.FirstParameter(), curve.LastParameter()
            for i in range(65):
                point = curve.Value(start + (end - start) * i / 64)
                r = math.hypot(point.X(), point.Y())
                maximum = r if maximum is None else max(maximum, r)
            edges.Next()
        if maximum is None or not math.isfinite(maximum):
            raise ValueError(f"Z={z} 缺少有效截面，无法验收")
        samples.append({"z_mm": z, "max_radius_mm": round(maximum, 6),
                        "radial_excess_mm": round(maximum - radius, 6)})
    exceeded = any(row["radial_excess_mm"] > 0 for row in samples)
    return {"status": "overhang_detected" if exceeded else "sample_only", "samples": samples}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    parser.add_argument("--step", type=Path, help="可选，按图纸止口直径抽检单实体 STEP")
    parser.add_argument("--z", type=float, nargs="+", help="止口范围内的截面高度 mm")
    args = parser.parse_args()
    if bool(args.step) != bool(args.z):
        parser.error("--step 和 --z 必须一起使用")
    try:
        data = json.loads(args.plan.read_text(encoding="utf-8-sig"))
        report = check_endcap(data)
        if args.step:
            register = data["drawing"]["register"]
            low, high = _interval(register["z"])
            if not all(low < z < high for z in args.z):
                raise ValueError("截面必须位于止口区间内部")
            sample = sample_register_step(args.step, register["diameter"], args.z)
            report["step_check"] = sample
            if sample["status"] == "overhang_detected":
                report["issues"].append("STEP 截面检测到止口外突")
                report["status"] = "review_required"
    except (KeyError, TypeError, ValueError, OSError, OverflowError, AttributeError, ImportError, RuntimeError) as error:
        report = {"status": "review_required", "issues": [f"输入无效: {error}"]}
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["status"] == "continue_planning" else 2


if __name__ == "__main__":
    raise SystemExit(main())
