"""二维转三维前的只读分流。只读取已有报告或已获授权的活动图纸图元计数。"""
import argparse
import json
from pathlib import Path


APPLICATIONS = {"autocad": "AutoCAD.Application", "zwcad": "ZWCAD.Application"}


def active_count(product, *, get_active=None):
    """仅附着，禁止启动应用、打开文件、变更视图或导出图纸内容。"""
    if get_active is None:
        from win32com.client import GetActiveObject
        get_active = GetActiveObject
    app = get_active(APPLICATIONS[product])
    return app.ActiveDocument.ModelSpace.Count


def assess(count, *, sections=None, multiple_pulls=False, conflicting_dimensions=False):
    """按已知风险分流。未命中规则仍须校验视图对应、单位和尺寸。"""
    if type(count) is not int or count < 0:
        raise ValueError("invalid modelspace entity count")
    if sections is not None and (type(sections) is not int or sections < 0):
        raise ValueError("invalid section count")
    reasons = []
    if not count:
        reasons.append("empty_modelspace")
    if conflicting_dimensions:
        reasons.append("conflicting_dimensions")
    if count > 1000:
        if sections is None:
            reasons.append("section_count_unknown")
        elif sections >= 2:
            reasons.append("multiple_sections")
        if multiple_pulls:
            reasons.append("multiple_pull_directions")
    return {"status": "review_required" if reasons else "continue_planning",
            "entityCount": count, "sectionCount": sections, "reasons": reasons}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--report", type=Path, help="acad_headless 或 acad_review 的 JSON 报告")
    source.add_argument("--active", choices=APPLICATIONS, help="已获授权的当前活动文档，仅取数量")
    parser.add_argument("--sections", type=int, help="工程师确认的剖视数量")
    parser.add_argument("--multiple-pulls", action="store_true")
    parser.add_argument("--conflicting-dimensions", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.report:
            data = json.loads(args.report.read_text(encoding="utf-8-sig"))
            if not isinstance(data, dict) or data.get("status") != "ok":
                raise ValueError("invalid report")
            count = data.get("entityCount", data.get("modelspace_entity_count"))
        else:
            count = active_count(args.active)
        result = assess(count, sections=args.sections, multiple_pulls=args.multiple_pulls,
                        conflicting_dimensions=args.conflicting_dimensions)
    except Exception as exc:
        # 不回显 COM 异常内可能出现的文档名、路径或客户信息。
        result = {"status": "review_required", "reasons": ["input_unavailable"],
                  "errorType": type(exc).__name__}
    print(json.dumps(result))
    return 2 if result["status"] == "review_required" else 0


if __name__ == "__main__":
    raise SystemExit(main())
