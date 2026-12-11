"""执行器身份预览后处理测试（无 COM）。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from apps.desktop.cad_workbench.identity_preview import (  # noqa: E402
    enrich_artifacts_with_identity,
    identity_preview_options,
    select_identity_candidates,
    solidworks_active,
)


def make_part(tmp_path: Path, name="plate.sldprt"):
    path = tmp_path / name
    path.write_bytes(b"fake-part")
    return path


def fake_exporter_ok(part, out_dir: Path, stem: str):
    out_dir.mkdir(parents=True, exist_ok=True)
    glb = out_dir / f"{stem}.glb"
    mapping = out_dir / f"{stem}.mapping.json"
    manifest = out_dir / f"{stem}.preview.json"
    for path in (glb, mapping, manifest):
        path.write_text("{}", encoding="utf-8")
    return {"status": "pass", "glb": str(glb), "mapping": str(mapping), "manifest": str(manifest),
            "faceCount": 8, "triangleCount": 212}


def test_selects_existing_native_artifacts_without_duplicates(tmp_path):
    part = make_part(tmp_path)
    missing = tmp_path / "missing.sldprt"
    assembly = tmp_path / "asm.sldasm"
    assembly.write_bytes(b"x")
    artifacts = [
        {"kind": "sldprt", "path": str(part)},
        {"kind": "sldprt", "path": str(part)},
        {"kind": "sldprt", "path": str(missing)},
        {"kind": "sldasm", "path": str(assembly)},
        {"kind": "pdf", "path": str(tmp_path / "a.pdf")},
    ]
    assert select_identity_candidates(artifacts) == [part, assembly]


def test_disabled_returns_skipped(tmp_path):
    part = make_part(tmp_path)
    result = enrich_artifacts_with_identity([{"kind": "sldprt", "path": str(part)}], disabled=True)
    assert result["status"] == "skipped"
    assert result["artifacts"] == []


def test_success_adds_bundle_artifacts_and_mapping(tmp_path):
    part = make_part(tmp_path)
    artifact = {"kind": "sldprt", "path": str(part), "exists": True}
    result = enrich_artifacts_with_identity([artifact], exporter=fake_exporter_ok, disabled=False)
    assert result["status"] == "pass"
    assert result["manifest"].endswith("plate.preview.json")
    assert artifact["identityMapping"].endswith("plate.mapping.json")
    kinds = [item["kind"] for item in result["artifacts"]]
    assert kinds == ["identity_glb", "preview_manifest"]
    assert all(item["producedThisRun"] is True for item in result["artifacts"])


def test_export_failure_becomes_risk_not_exception(tmp_path):
    part = make_part(tmp_path)

    def broken(part, out_dir, stem):
        raise RuntimeError("SolidWorks 未运行")

    result = enrich_artifacts_with_identity([{"kind": "sldprt", "path": str(part)}], exporter=broken, disabled=False)
    assert result["status"] == "failed"
    assert result["artifacts"] == []
    assert result["risks"] and "身份预览生成失败" in result["risks"][0]


def test_incomplete_bundle_is_rejected(tmp_path):
    part = make_part(tmp_path)

    def incomplete(part, out_dir, stem):
        return {"glb": str(tmp_path / "x.glb")}

    result = enrich_artifacts_with_identity([{"kind": "sldprt", "path": str(part)}], exporter=incomplete, disabled=False)
    assert result["status"] == "failed"
    assert result["risks"]


def test_max_parts_limits_exports(tmp_path):
    first = make_part(tmp_path, "a.sldprt")
    second = make_part(tmp_path, "b.sldprt")
    calls = []

    def counting(part, out_dir, stem):
        calls.append(part)
        return fake_exporter_ok(part, out_dir, stem)

    artifacts = [{"kind": "sldprt", "path": str(first)}, {"kind": "sldprt", "path": str(second)}]
    enrich_artifacts_with_identity(artifacts, exporter=counting, disabled=False, max_parts=1)
    assert calls == [str(first)]


def test_solidworks_active_returns_bool():
    assert isinstance(solidworks_active(), bool)


def test_identity_preview_options_from_ui_config():
    assert identity_preview_options(None) == {"disabled": None, "max_parts": 1}
    assert identity_preview_options({}) == {"disabled": None, "max_parts": 1}
    assert identity_preview_options({"identityPreview": False}) == {"disabled": True, "max_parts": 1}
    assert identity_preview_options({"identityPreview": True, "identityPreviewMaxParts": 3}) == {"disabled": False, "max_parts": 3}
    assert identity_preview_options({"identityPreviewMaxParts": 0}) == {"disabled": None, "max_parts": 1}
