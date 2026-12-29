"""任务级变更快照后处理测试（无 COM）。"""
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from apps.desktop.cad_workbench import change_snapshot as change_snapshot_mod  # noqa: E402
from apps.desktop.cad_workbench import queue_worker  # noqa: E402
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


def test_run_agent_job_change_snapshot_toggle_semantics(tmp_path, monkeypatch):
    """@brief uiConfig.changeSnapshot 为 true 时启用快照，false 时关闭，未设置时沿用环境变量默认。"""
    part = make_part(tmp_path)
    spec = write_spec(tmp_path / "plate.spec.json", source_model=str(part))
    out_file = tmp_path / "agent-out.json"
    monkeypatch.setattr(queue_worker, "agent_output_path", lambda job, cwd: out_file)
    monkeypatch.setattr(change_snapshot_mod, "_default_exporter", fake_exporter)

    def fake_runner(command, cwd, timeout_seconds):
        payload = {
            "summary": "done",
            "changedFiles": [str(part), str(spec)],
            "verification": [],
            "risks": [],
            "nextSteps": [],
        }
        return subprocess.CompletedProcess(
            command, 0, stdout=json.dumps({"structured_output": payload}), stderr="",
        )

    def run_with(toggle, *, env_val="1"):
        monkeypatch.setenv("CAD_STUDIO_CHANGE_SNAPSHOT", env_val)
        ui_cfg = {
            "agentRuntime": {
                "provider": "claude",
                "providerName": "Claude Code",
                "protocol": "claude-print-v1",
            },
            "identityPreview": False,
        }
        if toggle is not None:
            ui_cfg["changeSnapshot"] = toggle
        job = {
            "id": f"snapshot-toggle-{toggle}-{env_val}",
            "kind": "agent_task",
            "executor": "agent",
            "cwd": str(ROOT),
            "projectPath": str(part),
            "objective": "验证变更快照开关",
            "uiConfig": ui_cfg,
        }
        return queue_worker.run_agent_job(job, runner=fake_runner, timeout_seconds=3)

    # 显式开启应覆盖环境变量关闭并生成快照
    res_enabled = run_with(True, env_val="0")
    assert res_enabled["changeSnapshot"] is not None
    assert res_enabled["changeSnapshot"].endswith("plate.snapshot.json")
    assert any(item["kind"] == "change_snapshot" for item in res_enabled["artifacts"])

    # 显式关闭应跳过快照，即使环境变量开启
    res_disabled = run_with(False, env_val="1")
    assert res_disabled["changeSnapshot"] is None
    assert not any(item["kind"] == "change_snapshot" for item in res_disabled["artifacts"])

    # 未设置或非布尔值时沿用环境变量默认
    res_env_off = run_with(None, env_val="0")
    assert res_env_off["changeSnapshot"] is None
    res_non_bool = run_with("false", env_val="1")
    assert res_non_bool["changeSnapshot"] is not None
    assert res_non_bool["changeSnapshot"].endswith("plate.snapshot.json")
