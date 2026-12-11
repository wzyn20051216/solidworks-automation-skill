"""任务级变更快照后处理测试（无 COM）。"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from apps.desktop.cad_workbench.change_snapshot import (  # noqa: E402
    enrich_artifacts_with_snapshot,
    pick_spec_for_part,
    select_spec_candidates,
)


def write_spec(path: Path, source_model: str = "", notes: str = "") -> Path:
    path.write_text(json.dumps({"schemaVersion": "1.0", "sourceModel": source_model,
                                "views": {"front": {}}, "notes": notes}), encoding="utf-8")
    return path


def make_part(tmp_path: Path, name="plate.sldprt") -> Path:
    path = tmp_path / name
    path.write_bytes(b"part")
    return path


def test_select_spec_candidates_filters_invalid_and_non_spec(tmp_path):
    good = write_spec(tmp_path / "plate.spec.json")
    bad = tmp_path / "broken.json"
    bad.write_text("{not-json", encoding="utf-8")
    other = tmp_path / "data.json"
    other.write_text(json.dumps({"views": {"front": {}}}), encoding="utf-8")  # kind 不是 spec
    specs = select_spec_candidates([
        {"kind": "spec", "path": str(good)},
        {"kind": "spec", "path": str(bad)},
        {"kind": "data", "path": str(other)},
    ])
    assert specs == [good]


def test_pick_spec_prefers_source_model_match(tmp_path):
    part = make_part(tmp_path)
    same_stem = write_spec(tmp_path / "plate.spec.json")
    matched = write_spec(tmp_path / "drawing.spec.json", source_model=str(part))
    chosen = pick_spec_for_part(part, [same_stem, matched])
    assert chosen == matched


def fake_exporter(part, spec, out_dir: Path, stem, outputs):
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f"{stem}.snapshot.json"
    target.write_text(json.dumps({"kind": "cad-change-snapshot", "outputs": outputs}), encoding="utf-8")
    return {"status": "pass", "snapshot": str(target), "faceCount": 8}


def test_enrich_writes_snapshot_artifact(tmp_path):
    part = make_part(tmp_path)
    spec = write_spec(tmp_path / "plate.spec.json", source_model=str(part))
    artifacts = [{"kind": "sldprt", "path": str(part)}, {"kind": "spec", "path": str(spec)}]
    result = enrich_artifacts_with_snapshot(artifacts, exporter=fake_exporter, disabled=False)
    assert result["status"] == "pass"
    assert result["snapshot"].endswith("plate.snapshot.json")
    assert result["artifacts"][0]["kind"] == "change_snapshot"
    assert result["artifacts"][0]["producedThisRun"] is True
    snapshot = json.loads(Path(result["snapshot"]).read_text(encoding="utf-8"))
    assert any(item["path"] == str(part) for item in snapshot["outputs"])


def test_enrich_skips_without_spec_or_part(tmp_path):
    part = make_part(tmp_path)
    result = enrich_artifacts_with_snapshot([{"kind": "sldprt", "path": str(part)}], exporter=fake_exporter, disabled=False)
    assert result["status"] == "skipped"
    assert result["reason"] == "missing-part-or-spec"


def test_enrich_disabled(tmp_path):
    part = make_part(tmp_path)
    spec = write_spec(tmp_path / "plate.spec.json")
    result = enrich_artifacts_with_snapshot(
        [{"kind": "sldprt", "path": str(part)}, {"kind": "spec", "path": str(spec)}],
        exporter=fake_exporter, disabled=True,
    )
    assert result["status"] == "skipped" and result["reason"] == "disabled"


def test_enrich_failure_becomes_risk(tmp_path):
    part = make_part(tmp_path)
    spec = write_spec(tmp_path / "plate.spec.json")

    def broken(*args, **kwargs):
        raise RuntimeError("SolidWorks 未运行")

    result = enrich_artifacts_with_snapshot(
        [{"kind": "sldprt", "path": str(part)}, {"kind": "spec", "path": str(spec)}],
        exporter=broken, disabled=False,
    )
    assert result["status"] == "failed"
    assert result["artifacts"] == []
    assert result["risks"] and "变更快照生成失败" in result["risks"][0]
