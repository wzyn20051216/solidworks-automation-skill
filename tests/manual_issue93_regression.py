"""Issue #93：cut+midplane 语义修复与未验证主机门禁真机回归（需已装 SolidWorks）。"""
import argparse
import json
import math
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "mcp-server"))

import server  # noqa: E402
from scripts import sw_native_wire  # noqa: E402
from scripts.core.capability import get_capability_status  # noqa: E402
from scripts.sw_connect import get_com_member as get, get_sw_version  # noqa: E402
from scripts.sw_export import export_to_pdf  # noqa: E402
from scripts.sw_part import extrude_boss, sketch, sketch_rectangle  # noqa: E402
from scripts.sw_process import solidworks_processes  # noqa: E402
from scripts.sw_session import SolidWorksSession  # noqa: E402

PLATE_VOLUME_MM3 = 80.0 * 60.0 * 10.0
REMOVED_MM3 = math.pi * 4.0 ** 2 * 10.0


def volume(model):
    """回读单实体体积，单位立方毫米。"""
    bodies = list(get(model, "GetBodies2", 0, False) or [])
    assert len(bodies) == 1
    return float(get(bodies[0], "GetMassProperties", 1.)[3]) * 1e9


def assert_gates(sw, year, report):
    """已验证主机不得被门禁误伤，未验证主机必须返回结构化 blocked。"""
    assert server._host_version_blocked(sw, "holes_and_finishing") is None
    assert server._host_version_blocked(sw, "export_delivery") is None
    assert sw_native_wire._unverified_host_payload(sw) is None
    verified = get_capability_status("holes_and_finishing", solidworks_year=year)
    assert verified["host_version_verified"] is True
    assert verified["unattended_allowed"] is True
    unverified = get_capability_status("holes_and_finishing", solidworks_year=2027)
    assert unverified["host_version_unverified"] is True
    assert unverified["unattended_allowed"] is False
    report["gates"] = {"verified_host": verified, "unverified_host": unverified}


def run(version, output):
    """板件上执行 cut+midplane，核对真实减料量，并验证主机版本门禁。"""
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=False)
    before = solidworks_processes()
    assert before is not None and len(before) <= 1, "验收需要至多一个 SolidWorks 实例"
    report = {"status": "failed", "cases": []}
    try:
        with SolidWorksSession(version=version, wait_seconds=60) as session:
            assert get(session.sw, "GetDocumentCount") == 0, "需空白会话"
            info = get_sw_version(session.sw)
            report["environment"] = info
            model = session.new_part()
            with sketch(model) as ref:
                assert sketch_rectangle(model, 0, 0, .080, .060) is not None
            assert extrude_boss(model, ref, .010) is not None
            assert math.isclose(volume(model), PLATE_VOLUME_MM3, abs_tol=1e-4)

            payload = json.loads(server.solidworks_sketch_and_extrude(
                server.SolidWorksSketchOnPlaneInput(
                    plane_name="Front Plane", shape="circle",
                    center_x_mm=0.0, center_y_mm=0.0, radius_mm=4.0,
                    # midplane 的 D1 是总深度（两侧各一半）：20mm 才能贯穿 10mm 板
                    depth_mm=20.0, cut=True, midplane=True,
                )
            ))
            removed = PLATE_VOLUME_MM3 - volume(model)
            assert payload["status"] == "ok", payload
            assert payload["operation"] == "cut", payload
            assert payload["feature_created"] is True, payload
            assert math.isclose(removed, REMOVED_MM3, abs_tol=1e-4), f"减料量异常: {removed}"

            path = output / "cut-midplane.SLDPRT"
            assert session.save(model, str(path))
            report["cases"].append({
                "case": "cut-midplane", "removed_mm3": removed,
                "tool": payload, "path": str(path),
            })
            assert_gates(session.sw, int(info["year"]), report)
            print(json.dumps(report["cases"][0], ensure_ascii=False), flush=True)
            session.close(model)
            assert get(session.sw, "GetDocumentCount") == 0

            drawing = session.new_drawing()
            pdf_path = output / "session-app.pdf"
            assert export_to_pdf(drawing, str(pdf_path), sw=session.sw) is True
            assert pdf_path.read_bytes()[:5] == b"%PDF-"
            session.close(drawing)
            report["cases"].append({
                "case": "pdf-session-app", "path": str(pdf_path),
                "bytes": pdf_path.stat().st_size,
            })
            print(json.dumps(report["cases"][1], ensure_ascii=False), flush=True)
        report["status"] = "passed"
    except Exception as error:
        report["error"] = repr(error)
        raise
    finally:
        (output / "issue93-regression-report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", type=int, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(run(args.version, args.output), ensure_ascii=False, indent=2))
