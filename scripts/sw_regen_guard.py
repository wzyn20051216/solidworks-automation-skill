"""
变更闭环：对比快照 → 重生成工程图 → 结构/PDF Diff → 复核包。

流程只生成证据与复核清单，不会自动通过 Reviewer Gate；重生成产物与差异都需
人工逐项确认后才能进入交付。
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

try:
    from .drawing_diff import diff_structures, summarize_markdown
    from .drawing_pdf_diff import diff_pdfs
    from .sw_change_guard import build_snapshot, compare_snapshots
    from .sw_identity import collect_identity
except ImportError:
    from drawing_diff import diff_structures, summarize_markdown
    from drawing_pdf_diff import diff_pdfs
    from sw_change_guard import build_snapshot, compare_snapshots
    from sw_identity import collect_identity

SCHEMA_VERSION = "1.0"
REVIEW_KIND = "cad-change-review"


def plan_steps(impact: Mapping[str, Any]) -> list[str]:
    """@brief 依影响分析决定最小动作集。"""
    if impact.get("status") != "changed":
        return []
    steps = ["regenerate-drawing"]
    if impact.get("specShaChanged"):
        steps.append("revalidate-drawing-spec")
    return steps


def build_review_package(
    impact: Mapping[str, Any],
    *,
    regenerated: Mapping[str, Any] | None = None,
    structure_diff: Mapping[str, Any] | None = None,
    pdf_diff: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """@brief 汇总影响、重生成产物与两类 Diff，生成逐项复核清单。"""
    items: list[dict[str, Any]] = []
    for reason in impact.get("reasons") or []:
        items.append({"type": "impact", "code": reason.get("code"), "severity": reason.get("severity", "review"),
                      "message": reason.get("message", "")})
    for hole in impact.get("holes") or []:
        if hole.get("radiusChanged"):
            items.append({"type": "hole_radius", "feature": hole.get("feature"),
                          "beforeMm": hole.get("beforeRadiusMm"), "afterMm": hole.get("afterRadiusMm"),
                          "message": "孔径变化，复核对应尺寸与孔标注"})
        if hole.get("moved"):
            items.append({"type": "hole_moved", "feature": hole.get("feature"),
                          "message": "孔位移动，复核定位尺寸与剖切线"})
    for dimension in impact.get("affectedDimensions") or []:
        items.append({"type": "dimension", "id": dimension.get("id"), "view": dimension.get("view"),
                      "message": "孔变化影响该尺寸（holeId 绑定），复核数值与位置"})
    for change in (structure_diff or {}).get("changes") or []:
        items.append({"type": "structure", "change": change.get("kind"), "id": change.get("id"),
                      "message": "图纸结构变化，复核视图/尺寸/注释"})
    for page in (pdf_diff or {}).get("pages") or []:
        if page.get("status") in {"changed", "page_added", "page_removed"}:
            items.append({"type": "pdf_page", "page": page.get("page"), "regions": len(page.get("regions") or []),
                          "overlayImage": page.get("overlayImage"),
                          "message": "版面像素变化，对照 overlay/左右图复核"})
        text_changes = page.get("textChanges") or {}
        for line in text_changes.get("added") or []:
            items.append({"type": "pdf_text", "page": page.get("page"), "change": "added", "text": line,
                          "message": "图纸文字新增，复核标注/标题栏"})
        for line in text_changes.get("removed") or []:
            items.append({"type": "pdf_text", "page": page.get("page"), "change": "removed", "text": line,
                          "message": "图纸文字删除，复核标注/标题栏"})
    markdown = ""
    if structure_diff:
        markdown = summarize_markdown(structure_diff)
    return {
        "schemaVersion": SCHEMA_VERSION,
        "kind": REVIEW_KIND,
        "createdAt": datetime.now(timezone.utc).isoformat(),
        "status": "review_required" if items else "clean",
        "impact": impact,
        "structureDiff": structure_diff,
        "pdfDiff": pdf_diff,
        "structureSummaryMarkdown": markdown,
        "regenerated": dict(regenerated or {}),
        "reviewItems": items,
        "manualReviewRequired": True,
    }


def _regenerate_drawing(spec: Mapping[str, Any], model_path: str, out_dir: Path, stem: str, version: str | None) -> dict[str, Any]:
    """@brief 用技能工作流重生成图纸并导出 PDF/结构。"""
    repo_root = Path(__file__).resolve().parents[1]
    for entry in (str(repo_root), str(repo_root / "scripts")):
        if entry not in sys.path:
            sys.path.insert(0, entry)
    from sw_drawing import export_sheet_to_pdf, generate_drawing_from_spec, inspect_drawing_structure
    from sw_session import SolidWorksSession

    out_dir.mkdir(parents=True, exist_ok=True)
    drawing_path = out_dir / f"{stem}.slddrw"
    pdf_path = out_dir / f"{stem}.pdf"
    with SolidWorksSession(version=version, visible=True, wait_seconds=20, max_documents=24) as session:
        drawing = session.new_drawing()
        generation = generate_drawing_from_spec(
            drawing, dict(spec), str(model_path), sw_app=session.sw,
            initial_save_path=drawing_path, evidence_context={},
        )
        if generation.get("status") in {"failed", "blocked"}:
            raise RuntimeError(f"重生成失败: {generation.get('stage')} {generation.get('error_code')}")
        session.save(drawing, str(drawing_path))
        exported = export_sheet_to_pdf(drawing, str(pdf_path))
        structure = inspect_drawing_structure(drawing)
        session.close(model=drawing)
    return {
        "status": "pass",
        "slddrw": str(drawing_path),
        "pdf": str(pdf_path),
        "pdfOk": bool(exported) and pdf_path.is_file(),
        "structure": structure,
        "generation": {"status": generation.get("status"), "auxiliaryViews": generation.get("auxiliaryViews")},
    }


def run_regeneration_cycle(
    snapshot_path: Path,
    model_path: Path,
    spec_path: Path | None,
    out_dir: Path,
    *,
    before_pdf: Path | None = None,
    before_structure: Path | None = None,
    version: str | None = None,
    stem: str | None = None,
) -> dict[str, Any]:
    """@brief 执行完整闭环；模型未变化时直接返回 unchanged，不触碰 SolidWorks。"""
    snapshot = json.loads(Path(snapshot_path).read_text(encoding="utf-8"))
    spec = json.loads(Path(spec_path).read_text(encoding="utf-8")) if spec_path and Path(spec_path).is_file() else None

    repo_root = Path(__file__).resolve().parents[1]
    for entry in (str(repo_root), str(repo_root / "scripts")):
        if entry not in sys.path:
            sys.path.insert(0, entry)
    from sw_connect import connect_solidworks, get_com_member, open_document

    sw = connect_solidworks(version=version)
    if isinstance(sw, tuple):
        sw = sw[0]
    model = open_document(sw, str(model_path), read_only=True, silent=True)
    try:
        identity = collect_identity(model)
    finally:
        sw.CloseDoc(str(get_com_member(model, "GetTitle")))

    impact = compare_snapshots(snapshot, identity, model_path=model_path, spec_path=spec_path)
    steps = plan_steps(impact)
    if not steps:
        return {"status": "unchanged", "impact": impact, "steps": [], "review": None}

    if spec is None:
        raise RuntimeError("模型已变化但缺少 DrawingSpec，无法重生成图纸")
    out_dir = Path(out_dir)
    stem = stem or Path(model_path).stem
    regenerated = _regenerate_drawing(spec, str(model_path), out_dir, stem, version)

    structure_diff = None
    if before_structure and Path(before_structure).is_file():
        structure_diff = diff_structures(
            json.loads(Path(before_structure).read_text(encoding="utf-8")),
            regenerated["structure"],
        )
    pdf_diff = None
    if before_pdf and Path(before_pdf).is_file() and Path(regenerated["pdf"]).is_file():
        pdf_diff = diff_pdfs(before_pdf, regenerated["pdf"], out_dir=out_dir / "pdf-diff", stem=f"{stem}-diff")

    review = build_review_package(impact, regenerated={k: v for k, v in regenerated.items() if k != "structure"},
                                  structure_diff=structure_diff, pdf_diff=pdf_diff)
    review_path = out_dir / f"{stem}.review.json"
    review_path.write_text(json.dumps(review, ensure_ascii=False, indent=2), encoding="utf-8")
    next_snapshot = build_snapshot(
        identity, model_path=model_path, spec_path=spec_path,
        outputs=[{"kind": "slddrw", "path": regenerated["slddrw"]}, {"kind": "pdf", "path": regenerated["pdf"]}],
    )
    next_snapshot_path = out_dir / f"{stem}.snapshot.next.json"
    next_snapshot_path.write_text(json.dumps(next_snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
    return {
        "status": review["status"],
        "steps": steps,
        "impact": impact,
        "regenerated": {k: v for k, v in regenerated.items() if k != "structure"},
        "structureDiff": structure_diff,
        "pdfDiff": pdf_diff,
        "reviewPath": str(review_path),
        "nextSnapshot": str(next_snapshot_path),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="变更闭环：重生成工程图 + 结构/PDF Diff + 复核包")
    parser.add_argument("--snapshot", type=Path, required=True)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--spec", type=Path)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--before-pdf", type=Path)
    parser.add_argument("--before-structure", type=Path)
    parser.add_argument("--stem")
    parser.add_argument("--version")
    args = parser.parse_args(argv)
    result = run_regeneration_cycle(
        args.snapshot, args.model, args.spec, args.out_dir,
        before_pdf=args.before_pdf, before_structure=args.before_structure,
        version=args.version, stem=args.stem,
    )
    print(json.dumps({
        "status": result["status"],
        "steps": result.get("steps"),
        "reviewPath": result.get("reviewPath"),
        "nextSnapshot": result.get("nextSnapshot"),
        "pdfDiff": None if not result.get("pdfDiff") else {
            "status": result["pdfDiff"]["status"], "changedPages": result["pdfDiff"]["changedPages"],
        },
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
