"""
执行器身份预览后处理：为零件产物自动生成 GLB + 映射清单。

处理 .sldprt 与 .sldasm（装配为顶层零件组件）；失败不阻断任务，作为风险返回。
可用环境变量 ``CAD_STUDIO_IDENTITY_PREVIEW=0`` 关闭自动生成。
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

IDENTITY_SUFFIXES = {".sldprt", ".sldasm"}
DEFAULT_OUTPUT_DIR_NAME = "preview-identity"

Exporter = Callable[[str, Path, str], Mapping[str, Any]]


def solidworks_active() -> bool:
    """@brief 仅检测已运行实例，绝不在此处启动 SolidWorks。"""
    try:
        import win32com.client  # type: ignore
        win32com.client.GetActiveObject("SldWorks.Application")
        return True
    except Exception:
        return False


def _default_exporter(path: str, out_dir: Path, stem: str) -> Mapping[str, Any]:
    """@brief 通过技能脚本导出身份包（需要本机 SolidWorks 已运行）。"""
    import sys

    if os.environ.get("PYTEST_CURRENT_TEST"):
        raise RuntimeError("测试环境跳过 SolidWorks 身份导出")
    if not solidworks_active():
        raise RuntimeError("SolidWorks 未运行，跳过身份导出")
    repo_root = Path(__file__).resolve().parents[3]
    for entry in (str(repo_root), str(repo_root / "scripts")):
        if entry not in sys.path:
            sys.path.insert(0, entry)
    from scripts.sw_connect import connect_solidworks, get_com_member, open_document
    from scripts.sw_preview_bundle import export_preview_bundle

    sw = connect_solidworks(version=None)
    if isinstance(sw, tuple):
        sw = sw[0]
    model = open_document(sw, path, read_only=True, silent=True)
    try:
        return export_preview_bundle(model, path, out_dir, stem)
    finally:
        try:
            sw.CloseDoc(str(get_com_member(model, "GetTitle")))
        except Exception:
            pass


def _env_disabled() -> bool:
    return os.environ.get("CAD_STUDIO_IDENTITY_PREVIEW", "1").strip().lower() in {"0", "false", "off", "no"}


def identity_preview_options(ui_config: Mapping[str, Any] | None) -> dict[str, Any]:
    """@brief 任务级开关：uiConfig.identityPreview 为布尔时覆盖环境默认。"""
    config = ui_config if isinstance(ui_config, Mapping) else {}
    value = config.get("identityPreview")
    disabled = (not value) if isinstance(value, bool) else None
    raw_max = config.get("identityPreviewMaxParts")
    max_parts = int(raw_max) if isinstance(raw_max, int) and not isinstance(raw_max, bool) and raw_max > 0 else 1
    return {"disabled": disabled, "max_parts": max_parts}


def select_identity_candidates(artifacts: Iterable[Mapping[str, Any]]) -> list[Path]:
    candidates: list[Path] = []
    seen: set[str] = set()
    for artifact in artifacts:
        path = str(artifact.get("path") or "")
        if not path:
            continue
        suffix = Path(path).suffix.lower()
        if suffix not in IDENTITY_SUFFIXES:
            continue
        key = str(Path(path).resolve()).lower()
        if key in seen:
            continue
        seen.add(key)
        if Path(path).is_file():
            candidates.append(Path(path))
    return candidates


def enrich_artifacts_with_identity(
    artifacts: list[dict[str, Any]],
    *,
    exporter: Exporter | None = None,
    disabled: bool | None = None,
    max_parts: int = 1,
) -> dict[str, Any]:
    """@brief 为零件产物补充身份 GLB/映射/预览清单，返回新增产物与风险。"""
    if disabled is None:
        disabled = _env_disabled()
    if disabled:
        return {"status": "skipped", "reason": "disabled", "artifacts": [], "risks": []}
    candidates = select_identity_candidates(artifacts)[: max(1, max_parts)]
    if not candidates:
        return {"status": "skipped", "reason": "no-part-artifact", "artifacts": [], "risks": []}

    export = exporter or _default_exporter
    added: list[dict[str, Any]] = []
    risks: list[str] = []
    manifest_path = ""
    for part in candidates:
        out_dir = part.parent / DEFAULT_OUTPUT_DIR_NAME
        stem = part.stem
        try:
            bundle = export(str(part), out_dir, stem)
        except Exception as exc:  # noqa: BLE001 - 预览增强失败不应阻断交付
            risks.append(f"身份预览生成失败（{part.name}）: {exc}")
            continue
        glb = str(bundle.get("glb") or "")
        mapping = str(bundle.get("mapping") or "")
        manifest = str(bundle.get("manifest") or "")
        if not glb or not mapping or not manifest:
            risks.append(f"身份预览产物不完整（{part.name}）")
            continue
        manifest_path = manifest or manifest_path
        for artifact in artifacts:
            if str(artifact.get("path") or "") == str(part):
                artifact["identityMapping"] = mapping
        added.append({"kind": "identity_glb", "path": glb, "identityMapping": mapping,
                      "exists": True, "producedThisRun": True, "sourceArtifact": str(part)})
        added.append({"kind": "preview_manifest", "path": manifest, "exists": True,
                      "producedThisRun": True, "sourceArtifact": str(part)})
    return {
        "status": "pass" if added else ("failed" if risks else "skipped"),
        "manifest": manifest_path,
        "artifacts": added,
        "risks": risks,
    }
