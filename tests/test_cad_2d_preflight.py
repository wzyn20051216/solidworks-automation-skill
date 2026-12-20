"""二维转三维分流不启动 CAD，不导出文档数据。"""
import json
from types import SimpleNamespace

import pytest

from scripts import cad_2d_preflight as gate


@pytest.mark.parametrize(("product", "prog_id"), [
    ("zwcad", "ZWCAD.Application"), ("autocad", "AutoCAD.Application"),
])
def test_active_count_uses_existing_document_only(product, prog_id):
    calls = []
    app = SimpleNamespace(ActiveDocument=SimpleNamespace(ModelSpace=SimpleNamespace(Count=1301)))
    assert gate.active_count(product, get_active=lambda name: calls.append(name) or app) == 1301
    assert calls == [prog_id]


def test_review_boundary_and_unknowns():
    assert gate.assess(1000, sections=2)["status"] == "continue_planning"
    assert gate.assess(1001, sections=2)["status"] == "review_required"
    assert gate.assess(1300)["reasons"] == ["section_count_unknown"]
    assert gate.assess(1600, sections=0, multiple_pulls=True)["status"] == "review_required"
    assert gate.assess(9, conflicting_dimensions=True)["status"] == "review_required"
    assert gate.assess(0)["status"] == "review_required"


@pytest.mark.parametrize("key", ["modelspace_entity_count", "entityCount"])
def test_report_and_error_do_not_disclose_drawing_data(tmp_path, capsys, key):
    path = tmp_path / "private.json"
    path.write_text(json.dumps({"status": "ok", key: 50, "document": "private"}))
    assert gate.main(["--report", str(path)]) == 0
    assert "private" not in capsys.readouterr().out
    path.write_text('{"status":"ok","entityCount":false}')
    assert gate.main(["--report", str(path)]) == 2
    assert json.loads(capsys.readouterr().out)["status"] == "review_required"
