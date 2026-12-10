"""预览身份包清单契约测试（不依赖 COM）。"""
import json
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))


def _stub_get_com_member(obj, attr_name, *args, default=None):
    try:
        member = getattr(obj, attr_name)
    except AttributeError:
        return default
    if args:
        return member(*args)
    return member() if callable(member) else member


# 其他测试可能先注入残缺的 sw_connect 桩，这里强制安装完整版本后再导入模块。
sys.modules["sw_connect"] = types.SimpleNamespace(
    get_com_member=_stub_get_com_member,
    connect_solidworks=lambda *a, **k: None,
    open_document=lambda *a, **k: None,
)

import sw_preview_bundle as bundle_mod  # noqa: E402


def fake_export_identity(model, out_dir, stem):
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    glb = out_dir / f"{stem}.glb"
    mapping = out_dir / f"{stem}.mapping.json"
    glb.write_bytes(b"glb")
    mapping.write_text("{}", encoding="utf-8")
    return {"status": "pass", "glb": str(glb), "mapping": str(mapping),
            "faceCount": 8, "triangleCount": 212, "vertices": 636, "bytes": 10, "unit": "m", "bounds": None}


def test_manifest_uses_sibling_mapping_name(tmp_path):
    manifest = bundle_mod.build_preview_manifest(
        tmp_path / "plate.sldprt",
        {"glb": tmp_path / "sub" / "plate.glb", "mapping": tmp_path / "sub" / "plate.mapping.json",
         "faceCount": 7, "triangleCount": 112},
        sha256="abc",
    )
    assert manifest["identityMapping"] == "plate.mapping.json"
    assert manifest["previewVersion"] == "1.0"
    assert manifest["sourceArtifact"].endswith("plate.sldprt")
    assert manifest["faceCount"] == 7


def test_export_preview_bundle_writes_manifest_and_records(tmp_path, monkeypatch):
    monkeypatch.setattr(bundle_mod, "export_identity", fake_export_identity)
    result = bundle_mod.export_preview_bundle(None, tmp_path / "plate.sldprt", tmp_path / "out", "plate", sha256="deadbeef")
    assert result["status"] == "pass"
    manifest_path = Path(result["manifest"])
    assert manifest_path.is_file()
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert payload["identityMapping"] == "plate.mapping.json"
    assert payload["sha256"] == "deadbeef"
    kinds = {item["kind"]: item for item in result["artifacts"]}
    assert kinds["identity_glb"]["identityMapping"].endswith("plate.mapping.json")
    assert kinds["preview_manifest"]["path"] == result["manifest"]
