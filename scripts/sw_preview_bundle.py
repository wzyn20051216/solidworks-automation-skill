"""
SolidWorks 预览身份包：一次导出 GLB + 面映射 + preview.json 清单。

供应用执行器在交付阶段调用；清单字段与 CadPreview 读取约定一致：
manifest.identityMapping 指向映射 JSON，应用会自动启用面拾取与剖切工具。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Mapping

try:
    from .sw_connect import connect_solidworks, get_com_member, open_document
    from .sw_identity import export_identity
except ImportError:
    from sw_connect import connect_solidworks, get_com_member, open_document
    from sw_identity import export_identity

SCHEMA_VERSION = "1.0"


def build_preview_manifest(
    source_path: str | Path,
    bundle: Mapping[str, Any],
    *,
    sha256: str = "",
    limitations: list[str] | None = None,
) -> dict[str, Any]:
    """@brief 生成 CadPreview 可读的预览清单（identityMapping 为同目录文件名）。"""
    mapping = Path(bundle["mapping"])
    glb = Path(bundle["glb"])
    return {
        "previewVersion": SCHEMA_VERSION,
        "sourceArtifact": str(source_path),
        "previewArtifact": str(glb),
        "identityMapping": mapping.name,
        "units": "mm",
        "mode": "delivery-preview",
        "sha256": sha256,
        "faceCount": bundle.get("faceCount"),
        "triangleCount": bundle.get("triangleCount"),
        "limitations": list(limitations or []),
    }


def export_preview_bundle(
    model: Any,
    source_path: str | Path,
    out_dir: str | Path,
    stem: str = "identity",
    *,
    sha256: str = "",
) -> dict[str, Any]:
    """@brief 导出身份包并写 preview.json，返回产物记录。"""
    out_dir = Path(out_dir)
    bundle = export_identity(model, out_dir, stem)
    manifest = build_preview_manifest(
        source_path,
        bundle,
        sha256=sha256,
        limitations=["面身份映射用于预览与变更定位，不代替工程图审核"],
    )
    manifest_path = out_dir / f"{stem}.preview.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return {
        "status": "pass",
        "glb": bundle["glb"],
        "mapping": bundle["mapping"],
        "manifest": str(manifest_path),
        "faceCount": bundle["faceCount"],
        "triangleCount": bundle["triangleCount"],
        "unit": bundle["unit"],
        "artifacts": [
            {"kind": "identity_glb", "path": bundle["glb"], "identityMapping": bundle["mapping"], "exists": True},
            {"kind": "preview_manifest", "path": str(manifest_path), "exists": True},
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="导出 SolidWorks 预览身份包（GLB+映射+清单）")
    parser.add_argument("--file", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--stem", default=None)
    parser.add_argument("--version", default=None)
    args = parser.parse_args(argv)
    stem = args.stem or args.file.stem
    sw = connect_solidworks(version=args.version)
    if isinstance(sw, tuple):
        sw = sw[0]
    model = open_document(sw, str(args.file), read_only=True, silent=True)
    result = export_preview_bundle(model, args.file, args.out_dir, stem)
    sw.CloseDoc(str(get_com_member(model, "GetTitle")))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
