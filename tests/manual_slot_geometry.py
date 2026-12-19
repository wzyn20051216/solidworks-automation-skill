"""SW2026 原生槽回归。只创建临时零件，核对重建后实体包络与体积。"""
import json
import math
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.sw_connect import get_com_member as get, get_sw_version
from scripts.sw_part import extrude_boss, sketch, sketch_slot
from scripts.sw_session import SolidWorksSession


def run():
    rows = []
    with SolidWorksSession(version=2026, wait_seconds=60, visible=False) as session:
        if get(session.sw, "GetDocumentCount") != 0:
            raise RuntimeError("请使用空白 SolidWorks 会话")
        version = get_sw_version(session.sw)
        for dx, dy, radius in [(40, 0, 8), (46, 0, 8), (0, 6, 12)]:
            model = session.new_part()
            with sketch(model) as ref:
                sketch_slot(model, -dx / 2000, -dy / 2000, dx / 2000, dy / 2000, radius / 1000)
            if extrude_boss(model, ref, .005) is None or not get(model, "ForceRebuild3", False):
                raise RuntimeError("长圆槽实体拉伸或重建失败")
            body, = get(model, "GetBodies2", 0, False)
            box = get(body, "GetBodyBox")
            sizes = [(box[i + 3] - box[i]) * 1000 for i in range(3)]
            expected = [dx + 2 * radius, dy + 2 * radius, 5]
            volume = get(body, "GetMassProperties", 1.0)[3] * 1e9
            nominal = (2 * radius * math.hypot(dx, dy) + math.pi * radius ** 2) * 5
            row = {"expected_mm": expected, "actual_mm": sizes,
                   "expected_mm3": nominal, "actual_mm3": volume}
            if not all(math.isclose(a, b, abs_tol=.01) for a, b in zip(sizes, expected)):
                raise RuntimeError(f"包络超差: {row}")
            if not math.isclose(volume, nominal, rel_tol=1e-5):
                raise RuntimeError(f"体积超差: {row}")
            rows.append(row)
            session.close(model)
    return {"version": version, "cases": rows}


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
