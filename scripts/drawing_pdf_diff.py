"""
工程图 PDF 视觉 Diff：逐页栅格化对比，输出差异区块与叠加图。

结构 Diff（drawing_diff.py）为主，本模块补充“版面是否真的变了”的像素证据：
- 固定 DPI 渲染两版 PDF，逐页计算差异比例；
- 按 block 网格聚合格子并合并相邻格子为差异区域（像素 + 毫米坐标）；
- 产出 `<stem>-diff.png`（红 overlay）与 `<stem>-side.png`（左右对照）供人工复核。
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "1.0"
DEFAULT_DPI = 144
DEFAULT_THRESHOLD = 24
DEFAULT_BLOCK_PX = 32


def _load_pymupdf():
    try:
        import pymupdf  # type: ignore
        return pymupdf
    except ImportError:
        try:
            import fitz  # type: ignore
            return fitz
        except ImportError as exc:  # pragma: no cover - 环境缺库
            raise RuntimeError("需要 PyMuPDF（pip install pymupdf）才能做 PDF 视觉 Diff") from exc


def _load_pillow():
    try:
        from PIL import Image, ImageChops  # type: ignore
        return Image, ImageChops
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError("需要 Pillow（pip install pillow）才能做 PDF 视觉 Diff") from exc


def extract_text_lines(path: str | Path) -> list[list[str]]:
    """@brief 逐页抽取文字行（归一化空白），用于文字层 Diff。"""
    fitz = _load_pymupdf()
    documents = fitz.open(str(path))
    pages: list[list[str]] = []
    try:
        for page in documents:
            text = page.get_text("text") or ""
            pages.append([
                " ".join(line.split())
                for line in text.splitlines()
                if line.strip()
            ])
    finally:
        documents.close()
    return pages


def _text_diff(before_lines: list[str], after_lines: list[str]) -> dict[str, list[str]]:
    before = Counter(before_lines)
    after = Counter(after_lines)
    removed = list((before - after).elements())
    added = list((after - before).elements())
    return {"added": added[:20], "removed": removed[:20]}


def render_pdf(path: str | Path, dpi: int = DEFAULT_DPI) -> list[Any]:
    """@brief 把 PDF 每页渲染为 RGB PIL 图像。"""
    fitz = _load_pymupdf()
    Image, _ = _load_pillow()
    documents = fitz.open(str(path))
    zoom = dpi / 72.0
    matrix = fitz.Matrix(zoom, zoom)
    pages = []
    try:
        for page in documents:
            pixmap = page.get_pixmap(matrix=matrix, alpha=False)
            pages.append(Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples))
    finally:
        documents.close()
    return pages


def _diff_mask(before, after, threshold: int):
    Image, ImageChops = _load_pillow()
    diff = ImageChops.difference(before.convert("RGB"), after.convert("RGB")).convert("L")
    return diff.point(lambda value: 255 if value > threshold else 0)


def _merge_regions(mask, block_px: int) -> list[dict[str, int]]:
    width, height = mask.size
    cols = (width + block_px - 1) // block_px
    rows = (height + block_px - 1) // block_px
    pixels = mask.load()
    cells: set[tuple[int, int]] = set()
    for row in range(rows):
        for col in range(cols):
            x0, y0 = col * block_px, row * block_px
            x1, y1 = min(width, x0 + block_px), min(height, y0 + block_px)
            changed = False
            for y in range(y0, y1, 4):
                for x in range(x0, x1, 4):
                    if pixels[x, y]:
                        changed = True
                        break
                if changed:
                    break
            if changed:
                cells.add((col, row))
    regions = []
    while cells:
        start = cells.pop()
        stack = [start]
        group = [start]
        while stack:
            col, row = stack.pop()
            for neighbor in ((col + 1, row), (col - 1, row), (col, row + 1), (col, row - 1)):
                if neighbor in cells:
                    cells.remove(neighbor)
                    stack.append(neighbor)
                    group.append(neighbor)
        min_col = min(item[0] for item in group)
        max_col = max(item[0] for item in group)
        min_row = min(item[1] for item in group)
        max_row = max(item[1] for item in group)
        regions.append({
            "x0": min_col * block_px,
            "y0": min_row * block_px,
            "x1": min(width, (max_col + 1) * block_px),
            "y1": min(height, (max_row + 1) * block_px),
            "cells": len(group),
        })
    return sorted(regions, key=lambda item: (item["y0"], item["x0"]))


def _save_overlays(before, after, mask, regions, out_dir: Path, stem: str, page_index: int):
    Image, _ = _load_pillow()
    overlay = before.convert("RGB").copy()
    red = Image.new("RGB", overlay.size, (214, 107, 31))
    overlay = Image.composite(red, overlay, mask.point(lambda value: int(value * 0.45)))
    overlay_path = out_dir / f"{stem}-p{page_index + 1}-diff.png"
    overlay.save(overlay_path)

    width, height = before.size
    side = Image.new("RGB", (width * 2 + 24, height), (255, 255, 255))
    side.paste(before.convert("RGB"), (0, 0))
    side.paste(after.convert("RGB"), (width + 24, 0))
    side_path = out_dir / f"{stem}-p{page_index + 1}-side.png"
    side.save(side_path)
    return overlay_path, side_path


def diff_pdfs(
    before_path: str | Path,
    after_path: str | Path,
    *,
    dpi: int = DEFAULT_DPI,
    threshold: int = DEFAULT_THRESHOLD,
    block_px: int = DEFAULT_BLOCK_PX,
    out_dir: str | Path | None = None,
    stem: str = "drawing-diff",
) -> dict[str, Any]:
    """@brief 对比两版 PDF，返回逐页差异区块与图像产物。"""
    before_pages = render_pdf(before_path, dpi)
    after_pages = render_pdf(after_path, dpi)
    before_text = extract_text_lines(before_path)
    after_text = extract_text_lines(after_path)
    target_dir = Path(out_dir) if out_dir else Path(before_path).parent / "diff"
    target_dir.mkdir(parents=True, exist_ok=True)
    pages = []
    total_changed = 0
    for index in range(max(len(before_pages), len(after_pages))):
        before_image = before_pages[index] if index < len(before_pages) else None
        after_image = after_pages[index] if index < len(after_pages) else None
        page_before_text = before_text[index] if index < len(before_text) else []
        page_after_text = after_text[index] if index < len(after_text) else []
        if before_image is None or after_image is None:
            pages.append({
                "page": index + 1,
                "status": "page_added" if before_image is None else "page_removed",
                "diffRatio": 1.0,
                "regions": [],
                "textChanges": _text_diff(page_before_text, page_after_text),
            })
            total_changed += 1
            continue
        if before_image.size != after_image.size:
            after_image = after_image.resize(before_image.size)
        mask = _diff_mask(before_image, after_image, threshold)
        histogram = mask.histogram()
        changed_pixels = histogram[255] if len(histogram) > 255 else 0
        total_pixels = before_image.size[0] * before_image.size[1] or 1
        regions = _merge_regions(mask, block_px)
        overlay_path, side_path = _save_overlays(before_image, after_image, mask, regions, target_dir, stem, index)
        text_changes = _text_diff(page_before_text, page_after_text)
        page = {
            "page": index + 1,
            "status": "changed" if (regions or text_changes["added"] or text_changes["removed"]) else "unchanged",
            "diffRatio": round(changed_pixels / total_pixels, 6),
            "textChanges": text_changes,
            "regions": [
                {
                    "bboxPx": [region["x0"], region["y0"], region["x1"], region["y1"]],
                    "bboxMm": [round(region[key] / dpi * 25.4, 2) for key in ("x0", "y0", "x1", "y1")],
                    "blocks": region["cells"],
                }
                for region in regions
            ],
            "overlayImage": str(overlay_path),
            "sideBySideImage": str(side_path),
        }
        pages.append(page)
        if page["status"] == "changed":
            total_changed += 1
    text_added = sum(len(page.get("textChanges", {}).get("added", [])) for page in pages)
    text_removed = sum(len(page.get("textChanges", {}).get("removed", [])) for page in pages)
    return {
        "schemaVersion": SCHEMA_VERSION,
        "kind": "drawing-pdf-diff",
        "status": "changed" if total_changed else "unchanged",
        "textSummary": {"added": text_added, "removed": text_removed},
        "before": str(before_path),
        "after": str(after_path),
        "dpi": dpi,
        "threshold": threshold,
        "pageCountBefore": len(before_pages),
        "pageCountAfter": len(after_pages),
        "changedPages": total_changed,
        "pages": pages,
        "manualReviewRequired": True,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="工程图 PDF 视觉 Diff")
    parser.add_argument("--before", type=Path, required=True)
    parser.add_argument("--after", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path)
    parser.add_argument("--out", type=Path, help="差异 JSON 路径")
    parser.add_argument("--dpi", type=int, default=DEFAULT_DPI)
    parser.add_argument("--threshold", type=int, default=DEFAULT_THRESHOLD)
    parser.add_argument("--block-px", type=int, default=DEFAULT_BLOCK_PX)
    args = parser.parse_args(argv)
    report = diff_pdfs(
        args.before, args.after, dpi=args.dpi, threshold=args.threshold,
        block_px=args.block_px, out_dir=args.out_dir,
    )
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({
        "status": report["status"],
        "changedPages": report["changedPages"],
        "pages": [
            {"page": page["page"], "status": page["status"], "regions": len(page["regions"]), "diffRatio": page["diffRatio"]}
            for page in report["pages"]
        ],
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
