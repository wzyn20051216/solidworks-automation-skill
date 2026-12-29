"""
SolidWorks 结果自审查工具。

用途:
    生成或修改 CAD 后，导出多视角预览图并收集基础模型摘要，帮助代理通过截图
    或导出的 BMP 判断几何是否符合用户意图。
"""
import os
import json
import argparse
import math
import re
import sys
from collections import deque
from pathlib import Path

try:
    from .sw_connect import connect_solidworks, get_com_member, open_document
    from .sw_preflight import import_com_dependencies
except ImportError:
    from sw_connect import connect_solidworks, get_com_member, open_document
    from sw_preflight import import_com_dependencies


pythoncom, _win32com, VARIANT = import_com_dependencies()


STANDARD_VIEWS = {
    "front": 1,
    "back": 2,
    "left": 3,
    "right": 4,
    "top": 5,
    "bottom": 6,
    "isometric": 7,
    "trimetric": 8,
    "dimetric": 9,
}


_PDF_DIMENSION_TEXT = re.compile(
    r"(?:^\s*\d+(?:[.,]\d+)?\s*$|^\s*\d+\s*[x×]\s*[Ø⌀]?\s*\d+(?:[.,]\d+)?\s*$|[Ø⌀Rr]\s*\d|\bM\d|\d+(?:[.,]\d+)?\s*(?:(?:mm|deg)\b|°(?=\s|$))|\d+(?:[.,]\d+)?\s*[±]\s*\d)",
    re.IGNORECASE,
)


def _pdf_text_overlap_candidate(text: str) -> bool:
    """@brief 排除图框分区字母和单字符页码造成的 PDF 包围盒伪重叠。"""
    compact = re.sub(r"\s+", "", str(text or "")).strip()
    return not (len(compact) == 1 and compact.isalnum())


def _import_pdf_parser():
    """@brief 导入 PyMuPDF，并支持 E 盘等显式可选依赖目录。"""
    try:
        import fitz
        return fitz
    except ImportError as first_error:
        configured = os.environ.get("CADSTUDIO_PYMUPDF_PATH")
        if configured:
            candidate = str(Path(configured).expanduser().resolve())
            if Path(candidate).is_dir() and candidate not in sys.path:
                sys.path.insert(0, candidate)
            try:
                import fitz
                return fitz
            except ImportError:
                pass
        raise first_error


def _drawing_boxes_overlap(first, second, padding_m=0.001) -> bool:
    """@brief 判断两个工程图二维边界框是否相交。"""
    if not first or not second:
        return False
    required = {"left", "bottom", "right", "top"}
    if not required <= set(first) or not required <= set(second):
        return False
    return not (
        float(first["right"]) + padding_m <= float(second["left"])
        or float(second["right"]) + padding_m <= float(first["left"])
        or float(first["top"]) + padding_m <= float(second["bottom"])
        or float(second["top"]) + padding_m <= float(first["bottom"])
    )


def review_drawing_layout(structure, *, padding_m=0.001, preview_evidence=None) -> dict:
    """@brief 复核视图、尺寸文字与标题栏的结构化碰撞证据。

    该规则只能依据 SolidWorks 返回的包围盒筛出风险，不能替代 PDF/PNG 目视复核。
    """
    views = list(structure.get("views") or [])
    dimensions = list(structure.get("dimensions") or [])
    notes = list(structure.get("notes") or [])
    title_block = structure.get("title_block") or {}
    title_box = title_block.get("box")
    findings = []

    def add_finding(code, severity, first_kind, first_name, second_kind, second_name, *, evidence_source="native", confidence="high"):
        """@brief 追加稳定字段的工程图碰撞记录。"""
        findings.append({
            "code": code,
            "severity": severity,
            "first": {"kind": first_kind, "name": str(first_name or "")},
            "second": {"kind": second_kind, "name": str(second_name or "")},
            "evidence_source": evidence_source,
            "confidence": confidence,
            "confirmed_collision": evidence_source == "native",
        })

    for index, view in enumerate(views):
        for other in views[index + 1:]:
            if _drawing_boxes_overlap(view.get("box"), other.get("box"), padding_m):
                add_finding("DRAWING_VIEW_OVERLAP", "fail", "view", view.get("name"), "view", other.get("name"))
        if _drawing_boxes_overlap(view.get("box"), title_box, padding_m):
            add_finding("DRAWING_VIEW_TITLE_BLOCK_INTRUSION", "fail", "view", view.get("name"), "title_block", "title_block")

    for index, dimension in enumerate(dimensions):
        dimension_source = dimension.get("box_source") or "native"
        dimension_confidence = dimension.get("box_confidence") or "high"
        dimension_severity = "warning" if dimension_source == "estimated" else "fail"
        for other in dimensions[index + 1:]:
            if _drawing_boxes_overlap(dimension.get("box"), other.get("box"), padding_m):
                other_source = other.get("box_source") or "native"
                source = "estimated" if "estimated" in {dimension_source, other_source} else "native"
                confidence = min(
                    (dimension_confidence, other.get("box_confidence") or "high"),
                    key={"unavailable": 0, "low": 1, "medium": 2, "high": 3}.get,
                )
                add_finding(
                    "DRAWING_DIMENSION_TEXT_OVERLAP",
                    "warning" if source == "estimated" else "fail",
                    "dimension", dimension.get("name"), "dimension", other.get("name"),
                    evidence_source=source,
                    confidence=confidence,
                )
        if _drawing_boxes_overlap(dimension.get("box"), title_box, padding_m):
            add_finding(
                "DRAWING_DIMENSION_TITLE_BLOCK_INTRUSION", dimension_severity,
                "dimension", dimension.get("name"), "title_block", "title_block",
                evidence_source=dimension_source,
                confidence=dimension_confidence,
            )
        for view in views:
            if dimension.get("view") == view.get("name"):
                continue
            if _drawing_boxes_overlap(dimension.get("box"), view.get("box"), padding_m):
                add_finding(
                    "DRAWING_DIMENSION_OTHER_VIEW_INTRUSION", "warning",
                    "dimension", dimension.get("name"), "view", view.get("name"),
                    evidence_source=dimension_source,
                    confidence=dimension_confidence,
                )

    def same_sheet(first, second):
        """@brief 只在同一图纸页内检查注释与其它对象的碰撞。"""
        first_sheet = str(first.get("sheet") or "")
        second_sheet = str(second.get("sheet") or "")
        return not first_sheet or not second_sheet or first_sheet == second_sheet

    def evidence_for(item):
        source = item.get("box_source") or "native"
        confidence = item.get("box_confidence") or "high"
        return source, confidence, "warning" if source != "native" else "fail"

    def is_owner_view_label(note, view):
        """@brief 识别剖视/局部视图自带标签，避免把标签与所属视图判成侵入。"""
        if note.get("note_kind") == "view_label":
            owner_name = str(note.get("owner_view") or "")
            return bool(owner_name and owner_name == str(view.get("name") or ""))
        if str(note.get("text") or "").strip():
            return False
        overlapping_special_views = [
            item for item in views
            if item.get("type") in {2, 3}
            and same_sheet(note, item)
            and _drawing_boxes_overlap(note.get("box"), item.get("box"), padding_m)
        ]
        return len(overlapping_special_views) == 1 and overlapping_special_views[0] is view

    for index, note in enumerate(notes):
        note_source, note_confidence, note_severity = evidence_for(note)
        if _drawing_boxes_overlap(note.get("box"), title_box, padding_m):
            add_finding(
                "DRAWING_NOTE_TITLE_BLOCK_INTRUSION", note_severity,
                "note", note.get("text"), "title_block", "title_block",
                evidence_source=note_source, confidence=note_confidence,
            )
        for view in views:
            if is_owner_view_label(note, view):
                continue
            if same_sheet(note, view) and _drawing_boxes_overlap(note.get("box"), view.get("box"), padding_m):
                add_finding(
                    "DRAWING_NOTE_VIEW_INTRUSION", note_severity,
                    "note", note.get("text"), "view", view.get("name"),
                    evidence_source=note_source, confidence=note_confidence,
                )
        for dimension in dimensions:
            if same_sheet(note, dimension) and _drawing_boxes_overlap(note.get("box"), dimension.get("box"), padding_m):
                dimension_source = dimension.get("box_source") or "native"
                source = "estimated" if "estimated" in {note_source, dimension_source} else note_source if note_source != "native" else dimension_source
                confidence = min(
                    (note_confidence, dimension.get("box_confidence") or "high"),
                    key={"unavailable": 0, "low": 1, "medium": 2, "high": 3}.get,
                )
                add_finding(
                    "DRAWING_NOTE_DIMENSION_OVERLAP",
                    "warning" if source != "native" else "fail",
                    "note", note.get("text"), "dimension", dimension.get("name"),
                    evidence_source=source, confidence=confidence,
                )
        for other in notes[index + 1:]:
            if same_sheet(note, other) and _drawing_boxes_overlap(note.get("box"), other.get("box"), padding_m):
                source = note_source if note_source != "native" else other.get("box_source") or "native"
                confidence = min(
                    (note_confidence, other.get("box_confidence") or "high"),
                    key={"unavailable": 0, "low": 1, "medium": 2, "high": 3}.get,
                )
                add_finding(
                    "DRAWING_NOTE_TEXT_OVERLAP", "warning" if source != "native" else "fail",
                    "note", note.get("text"), "note", other.get("text"),
                    evidence_source=source, confidence=confidence,
                )

    view_boxes_complete = bool(views) and all(item.get("box") for item in views)
    dimension_boxes_complete = not dimensions or all(item.get("box") for item in dimensions)
    note_boxes_complete = not notes or all(item.get("box") for item in notes)
    estimated_dimensions = [item for item in dimensions if item.get("box_source") == "estimated"]
    native_dimensions = [item for item in dimensions if (item.get("box_source") or "native") == "native"]
    rendered_dimensions = [item for item in dimensions if item.get("box_source") == "pdf_vector_text"]
    rendered_notes = [item for item in notes if item.get("box_source") == "pdf_vector_text"]
    confirmed_findings = [item for item in findings if item.get("confirmed_collision")]
    estimated_risk_findings = [item for item in findings if not item.get("confirmed_collision")]
    previews = list(preview_evidence or [])
    pixel_preview_available = bool(previews) and all(
        item.get("exists") and not item.get("likely_blank")
        for item in previews
    )
    checks = [
        {"id": "drawing-view-count", "status": "pass" if len(views) >= 3 else "fail", "message": f"读取到 {len(views)} 个工程图视图"},
        {"id": "drawing-view-boxes", "status": "pass" if view_boxes_complete else "warning", "message": "视图边界完整" if view_boxes_complete else "视图边界证据不完整"},
        {
            "id": "drawing-dimension-boxes",
            "status": "pass" if dimension_boxes_complete and not estimated_dimensions else "warning",
            "message": (
                "没有读取到尺寸实体"
                if not dimensions
                else "尺寸文字边界完整（SolidWorks 原生或最终 PDF 矢量文字）"
                if dimension_boxes_complete and not estimated_dimensions
                else f"SolidWorks 原生边界 {len(native_dimensions)}/{len(dimensions)}，PDF 最终文字边界 {len(rendered_dimensions)}/{len(dimensions)}，保守估算 {len(estimated_dimensions)}/{len(dimensions)}"
            ),
        },
        {
            "id": "drawing-dimension-estimate-provenance",
            "status": "warning" if estimated_dimensions else "pass",
            "message": "估算边界仅用于风险筛查，不作为 SolidWorks 原生包围盒" if estimated_dimensions else "没有使用估算尺寸边界",
        },
        {"id": "drawing-title-block-box", "status": "pass" if title_box else "warning", "message": "标题栏区域可用于碰撞检查" if title_box else "缺少标题栏区域证据"},
        {
            "id": "drawing-note-boxes",
            "status": "pass" if note_boxes_complete else "warning",
            "message": f"注释边界完整（PDF 回填 {len(rendered_notes)} 项）" if note_boxes_complete else "部分注释缺少边界，无法完整检查注释碰撞",
        },
        {
            "id": "drawing-layout-collisions",
            "status": "fail" if confirmed_findings else "warning" if estimated_risk_findings else "pass",
            "message": (
                f"确认碰撞 {len(confirmed_findings)} 项，估算风险 {len(estimated_risk_findings)} 项"
                if findings else "未发现结构化布局碰撞风险"
            ),
        },
        {
            "id": "drawing-pixel-preview",
            "status": "pass" if pixel_preview_available else "warning",
            "message": "BMP 预览存在且非空，可辅助目视确认" if pixel_preview_available else "未提供可用 BMP 像素证据；无法辅助确认估算边界",
        },
    ]
    if len(views) < 3:
        status = "blocked"
        error_code = "DRAWING_STANDARD_VIEWS_MISSING"
    elif confirmed_findings:
        status = "review_required"
        error_code = "DRAWING_LAYOUT_COLLISION_DETECTED"
    elif estimated_risk_findings:
        status = "review_required"
        error_code = "DRAWING_LAYOUT_ESTIMATED_COLLISION_RISK"
    elif not view_boxes_complete or not dimension_boxes_complete or not title_box or not note_boxes_complete:
        status = "review_required"
        error_code = "DRAWING_LAYOUT_EVIDENCE_INCOMPLETE"
    elif estimated_dimensions:
        status = "review_required"
        error_code = "DRAWING_LAYOUT_ESTIMATED_EVIDENCE_REQUIRES_VISUAL_REVIEW"
    else:
        status = "pass"
        error_code = None
    return {
        "status": status,
        "stage": "review",
        "checks": checks,
        "findings": findings,
        "evidence_summary": {
            "dimension_count": len(dimensions),
            "native_dimension_box_count": len(native_dimensions),
            "rendered_dimension_box_count": len(rendered_dimensions),
            "estimated_dimension_box_count": len(estimated_dimensions),
            "confirmed_collision_count": len(confirmed_findings),
            "estimated_collision_risk_count": len(estimated_risk_findings),
            "pixel_preview_available": pixel_preview_available,
            "estimated_evidence_is_native": False,
        },
        "manual_review_required": status != "pass",
        "retryable": status != "pass",
        "error_code": error_code,
    }


def _expand_path(path):
    """展开输出路径。"""
    return Path(os.path.expandvars(str(path))).expanduser().resolve()


def _file_info(path):
    """返回文件存在性和大小信息。"""
    path = _expand_path(path)
    return {
        "path": str(path),
        "exists": path.exists(),
        "size_bytes": path.stat().st_size if path.exists() else 0,
    }


def _read_bmp_size(path):
    """
    读取 BMP 宽高。

    返回:
        (width, height)；读取失败时返回 (None, None)
    """
    try:
        with open(path, "rb") as file:
            header = file.read(26)
        if len(header) < 26 or header[:2] != b"BM":
            return None, None
        width = int.from_bytes(header[18:22], "little", signed=True)
        height = int.from_bytes(header[22:26], "little", signed=True)
        return abs(width), abs(height)
    except Exception:
        return None, None


def inspect_pdf_text_layout(path, *, maximum_spans=20000, minimum_overlap_area_pt2=0.5):
    """@brief 读取 SolidWorks PDF 矢量文字边界并筛查文字重叠。

    该证据来自 SolidWorks 官方 PDF 导出的渲染文字，不是 COM 原生尺寸包围盒；扫描
    PDF 或被轮廓化的字体可能没有可提取文字，此时必须继续使用 BMP/PNG 目视复核。
    """
    source = _expand_path(path)
    base = {
        "status": "blocked",
        "stage": "pdf_text_layout",
        "path": str(source),
        "source": "solidworks_pdf_vector_text",
        "native_com_bounding_box_available": False,
        "pages": [],
        "text_span_count": 0,
        "numeric_text_span_count": 0,
        "overlaps": [],
        "manual_review_required": True,
        "retryable": False,
        "error_code": None,
        "limitations": [
            "PDF 文字框属于导出产物证据，不是 IAnnotation/IDisplayDimension 原生包围盒。",
            "只能检查可提取矢量文字之间的重叠，不能证明文字与尺寸线、几何线或标题栏边框无碰撞。",
        ],
    }
    if source.suffix.lower() != ".pdf" or not source.is_file() or not 0 < source.stat().st_size <= 256 * 1024 * 1024:
        base.update({"error_code": "DRAWING_PDF_INVALID", "message": "PDF 不存在、为空或超过 256 MiB。"})
        return base
    try:
        fitz = _import_pdf_parser()
    except ImportError:
        base.update({
            "error_code": "DRAWING_PDF_TEXT_PARSER_MISSING",
            "message": "缺少 PyMuPDF；安装 requirements-pdf.txt 后可读取 PDF 真实文字边界。",
        })
        return base

    spans = []
    try:
        with fitz.open(source) as document:
            for page_index, page in enumerate(document):
                page_spans = []
                payload = page.get_text("dict")
                for block in payload.get("blocks", []):
                    for line in block.get("lines", []):
                        for span in line.get("spans", []):
                            text = str(span.get("text") or "").strip()
                            box = list(span.get("bbox") or [])
                            if not text or len(box) != 4 or not all(math.isfinite(float(value)) for value in box):
                                continue
                            record = {
                                "page": page_index + 1,
                                "spanIndex": len(page_spans),
                                "text": text,
                                "bboxPt": [float(value) for value in box],
                                "originPt": list(span.get("origin") or []),
                                "direction": list(line.get("dir") or []),
                                "font": str(span.get("font") or ""),
                                "fontSizePt": float(span.get("size") or 0.0),
                                "dimensionCandidate": bool(_PDF_DIMENSION_TEXT.search(text)),
                            }
                            page_spans.append(record)
                            spans.append(record)
                            if len(spans) > maximum_spans:
                                raise ValueError(f"PDF 文字 span 超过安全上限 {maximum_spans}。")
                base["pages"].append({
                    "page": page_index + 1,
                    "widthPt": float(page.rect.width),
                    "heightPt": float(page.rect.height),
                    "textSpans": page_spans,
                })
    except Exception as exc:
        base.update({"error_code": "DRAWING_PDF_TEXT_PARSE_FAILED", "message": str(exc), "retryable": True})
        return base

    overlaps = []
    for page in base["pages"]:
        ordered = sorted(page["textSpans"], key=lambda item: item["bboxPt"][0])
        active = []
        for current in ordered:
            x0, y0, x1, y1 = current["bboxPt"]
            active = [item for item in active if item["bboxPt"][2] > x0]
            for other in active:
                if not _pdf_text_overlap_candidate(other["text"]) or not _pdf_text_overlap_candidate(current["text"]):
                    continue
                ox0, oy0, ox1, oy1 = other["bboxPt"]
                width = min(x1, ox1) - max(x0, ox0)
                height = min(y1, oy1) - max(y0, oy0)
                area = width * height if width > 0 and height > 0 else 0.0
                if area > minimum_overlap_area_pt2:
                    overlaps.append({
                        "page": page["page"],
                        "firstText": other["text"],
                        "secondText": current["text"],
                        "firstSpanIndex": other["spanIndex"],
                        "secondSpanIndex": current["spanIndex"],
                        "intersectionAreaPt2": area,
                        "intersectionHeightPt": height,
                        "confirmedGeometryOverlap": True,
                        "confirmedVisualDefect": False,
                        "evidenceSource": "pdf_vector_text_bbox",
                    })
            active.append(current)
    base.update({
        "status": "review_required",
        "text_span_count": len(spans),
        "numeric_text_span_count": sum(1 for item in spans if item["dimensionCandidate"]),
        "overlaps": overlaps,
        "error_code": "DRAWING_PDF_TEXT_OVERLAP_RISK" if overlaps else None,
        "message": "PDF 中未提取到矢量文字。" if not spans else "PDF 矢量文字边界已读取。",
    })
    if not spans:
        base["error_code"] = "DRAWING_PDF_VECTOR_TEXT_MISSING"
    return base


def inspect_bmp_preview(path, sample_limit=200000):
    """
    对 BMP 预览图做轻量检查。

    该检查不替代人工/视觉模型判断，只用于发现空白、文件过小、导出失败等明显问题。
    """
    info = _file_info(path)
    info.update({
        "width": None,
        "height": None,
        "unique_sample_values": 0,
        "dark_pixel_ratio": 0.0,
        "likely_blank": True,
    })
    if not info["exists"] or info["size_bytes"] <= 0:
        return info

    width, height = _read_bmp_size(path)
    info["width"] = width
    info["height"] = height

    try:
        with open(path, "rb") as file:
            data = file.read()
        # 不能只采样文件开头：SolidWorks 的图框和几何可能位于像素区中后段。
        # 这里读取标准 BI_RGB BMP 的像素网格，兼容 24/32 位导出并避免引入图像依赖。
        pixel_offset = int.from_bytes(data[10:14], "little") if len(data) >= 14 else 54
        bits_per_pixel = int.from_bytes(data[28:30], "little") if len(data) >= 30 else 0
        row_stride = ((width * bits_per_pixel + 31) // 32) * 4 if width and bits_per_pixel else 0
        channels = bits_per_pixel // 8 if bits_per_pixel in (24, 32) else 0
        samples = []
        dark = 0
        total = 0
        if pixel_offset > 0 and row_stride > 0 and channels:
            # BMP 高度为正时像素自底向上；负高度表示自顶向下。
            signed_height = int.from_bytes(data[22:26], "little", signed=True)
            top_down = signed_height < 0
            sample_width = min(width, 96)
            sample_height = min(abs(signed_height), 96)
            for grid_y in range(sample_height):
                y = grid_y * max(abs(signed_height) - 1, 1) // max(sample_height - 1, 1)
                source_y = y if top_down else abs(signed_height) - 1 - y
                row_start = pixel_offset + source_y * row_stride
                for grid_x in range(sample_width):
                    x = grid_x * max(width - 1, 1) // max(sample_width - 1, 1)
                    start = row_start + x * channels
                    pixel = data[start:start + channels]
                    if len(pixel) != channels:
                        continue
                    # BGR(A) -> 亮度；低于 245 视为非白背景，机械线稿可稳定命中。
                    luminance = (pixel[0] * 0.114) + (pixel[1] * 0.587) + (pixel[2] * 0.299)
                    samples.append(tuple(pixel[:3]))
                    dark += int(luminance < 245)
                    total += 1
        if not samples:
            sample = data[pixel_offset:pixel_offset + sample_limit] if len(data) > pixel_offset else data
            info["unique_sample_values"] = len(set(sample))
            info["likely_blank"] = info["unique_sample_values"] < 8
        else:
            info["unique_sample_values"] = len(set(samples))
            info["dark_pixel_ratio"] = dark / total if total else 0.0
            info["likely_blank"] = info["dark_pixel_ratio"] < 0.0005
    except Exception as exc:
        info["error"] = str(exc)
    return info


def zoom_to_fit(model):
    """缩放到适合窗口并刷新图形。"""
    get_com_member(model, "ViewZoomtofit2")
    get_com_member(model, "GraphicsRedraw2")


def clear_selection_for_preview(model):
    """清除选择高亮并重绘，避免绿色选择色覆盖真实外观。"""
    get_com_member(model, "ClearSelection2", True)
    selection_manager = get_com_member(model, "SelectionManager")
    if selection_manager is not None:
        try:
            selected_count = get_com_member(selection_manager, "GetSelectedObjectCount2", -1)
            if selected_count:
                get_com_member(model, "ClearSelection2", True)
        except Exception:
            pass
    get_com_member(model, "GraphicsRedraw2")


def activate_model_for_preview(model):
    """激活待审查文档，避免 SaveBMP 截到 SolidWorks 当前活动的其他零件/子装配。"""
    if model is None:
        return False
    title = get_com_member(model, "GetTitle")
    if not title:
        return False
    try:
        sw = _win32com.GetActiveObject("SldWorks.Application")
    except Exception:
        return False
    errors = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
    try:
        active = sw.ActivateDoc3(title, False, 0, errors)
    except Exception:
        try:
            sw.ActivateDoc2(title, False, errors)
            active = sw.ActiveDoc
        except Exception:
            return False
    return active is not None


def set_standard_view(model, view_name="isometric"):
    """
    设置标准视图方向。

    参数:
        view_name: "isometric"、"front"、"top"、"right"，也可传 SolidWorks 视图名。
    """
    if view_name == "opposite_isometric":
        model.ShowNamedView2("", STANDARD_VIEWS["isometric"])
        view = get_com_member(model, "ActiveView")
        view.RotateAboutCenter(0.0, math.pi)
        zoom_to_fit(model)
        return
    view_id = STANDARD_VIEWS.get(str(view_name).lower())
    if view_id is None:
        model.ShowNamedView2(str(view_name), -1)
    else:
        model.ShowNamedView2("", view_id)
    zoom_to_fit(model)


def save_preview(model, output_path, view_name="isometric", width=1600, height=1000):
    """
    导出当前模型预览图。

    参数:
        model: IModelDoc2 对象
        output_path: BMP 输出路径
        view_name: 标准视图方向
        width: 导出图片宽度
        height: 导出图片高度

    返回:
        输出路径字符串
    """
    output_path = _expand_path(output_path)
    if output_path.suffix.lower() != ".bmp":
        output_path = output_path.with_suffix(".bmp")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    activate_model_for_preview(model)
    clear_selection_for_preview(model)
    set_standard_view(model, view_name)
    clear_selection_for_preview(model)
    ok = model.SaveBMP(str(output_path), int(width), int(height))
    if not ok or not output_path.exists():
        raise RuntimeError(f"预览图导出失败: {output_path}")
    return str(output_path)


def save_review_previews(model, output_dir, basename="review", views=None):
    """
    导出多视角预览图。

    参数:
        model: IModelDoc2 对象
        output_dir: 输出目录
        basename: 文件名前缀
        views: 视图列表，默认导出等轴测、前视、俯视、右视

    返回:
        预览图路径列表
    """
    views = views or ("isometric", "front", "top", "right")
    output_dir = _expand_path(output_dir)
    return [
        save_preview(model, output_dir / f"{basename}_{view}.bmp", view)
        for view in views
    ]


def _feature_health(feature):
    """@brief 回读 GetErrorCode2 的警告标记；未知证据不解释成致命错误。"""
    result = {"error_code": None, "is_warning": None, "health_status": "unknown"}
    try:
        method = getattr(feature, "GetErrorCode2", None)
        if method is None:
            code = int(get_com_member(feature, "GetErrorCode"))
            result.update(error_code=code, health_status="healthy" if code == 0 else "unknown")
            return result
        warning = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_BOOL, False)
        try:
            value = method(warning)
            is_warning = bool(warning.value)
        except TypeError:
            value = method()
            is_warning = None
        if isinstance(value, (tuple, list)):
            code, is_warning = value
            is_warning = None if is_warning is None else bool(is_warning)
        else:
            code = value
        code = int(code)
        result.update(error_code=code, is_warning=is_warning,
            health_status="healthy" if code == 0 else "warning" if is_warning is True else "error" if is_warning is False else "unknown")
    except Exception as error:
        result["health_error"] = str(error)
    return result


def collect_model_summary(model):
    """
    收集基础模型摘要。

    返回:
        dict，包含标题、类型、特征数量、保存路径等信息。
    """
    features = []
    feature_error = None
    try:
        feature = get_com_member(model, "FirstFeature")
        while feature:
            features.append({
                "name": get_com_member(feature, "Name"),
                "type": get_com_member(feature, "GetTypeName2"),
                **_feature_health(feature),
            })
            feature = get_com_member(feature, "GetNextFeature")
    except Exception as exc:
        feature_error = str(exc)

    summary = {
        "title": get_com_member(model, "GetTitle"),
        "path": get_com_member(model, "GetPathName"),
        "type": get_com_member(model, "GetType"),
        "feature_count": len(features),
        "features": features,
        "faulty_features": [item for item in features if item["health_status"] == "error"],
        "warning_features": [item for item in features if item["health_status"] == "warning"],
        "unknown_feature_health": [item for item in features if item["health_status"] == "unknown"],
    }
    if feature_error:
        summary["feature_error"] = feature_error
    return summary


def _unit_vector(values):
    """@brief 返回三维单位向量；零向量返回 None。"""
    vector = [float(value) for value in values[:3]]
    length = math.sqrt(sum(value * value for value in vector))
    if length <= 1e-12:
        return None
    return [value / length for value in vector]


def _axis_distance_mm(point_mm, origin_mm, axis):
    """@brief 计算毫米点到空间轴线的垂直距离。"""
    direction = _unit_vector(axis)
    if direction is None:
        return float("inf")
    offset = [float(point_mm[index]) - float(origin_mm[index]) for index in range(3)]
    projection = sum(offset[index] * direction[index] for index in range(3))
    perpendicular = [offset[index] - projection * direction[index] for index in range(3)]
    return math.sqrt(sum(value * value for value in perpendicular))


def group_coaxial_hole_segments(segments, position_tolerance_mm=0.05, axis_tolerance=1e-5):
    """
    @brief 把同轴圆柱孔段归并为简单孔或复合孔证据。
    @param segments collect_geometry_measurements() 生成的孔段。
    @param position_tolerance_mm 同轴线距离容差。
    @param axis_tolerance 轴向平行容差。
    @return 带 segment_count、diameters_mm 和 feature_kind 的孔组。
    """
    groups = []
    for segment in segments:
        axis = _unit_vector(segment.get("axis") or [])
        origin = segment.get("position_mm") or segment.get("origin_mm") or []
        if axis is None or len(origin) < 3:
            continue
        matched = None
        for group in groups:
            group_axis = group["axis"]
            parallel = abs(sum(axis[index] * group_axis[index] for index in range(3)))
            distance = _axis_distance_mm(origin, group["position_mm"], group_axis)
            if abs(1.0 - parallel) <= axis_tolerance and distance <= position_tolerance_mm:
                matched = group
                break
        if matched is None:
            matched = {"position_mm": list(origin[:3]), "axis": axis, "segments": []}
            groups.append(matched)
        matched["segments"].append(segment)

    normalized = []
    for group in groups:
        diameters = sorted({round(float(item.get("diameter_mm", 0.0)), 6) for item in group["segments"]})
        normalized.append({
            "position_mm": [round(float(value), 6) for value in group["position_mm"]],
            "axis": [round(float(value), 9) for value in group["axis"]],
            "segment_count": len(group["segments"]),
            "diameters_mm": diameters,
            "feature_kind": "compound" if len(diameters) > 1 else "simple",
            "segments": group["segments"],
        })
    return normalized


def _match_hole_candidates(candidates):
    """逐孔搜索增广路径，允许先前的孔改配，保证合格匹配数量最大。"""
    assigned = {}
    owner = {}
    for start in range(len(candidates)):
        pending = deque([start])
        previous = {}
        # 以期望孔为节点，沿已占用的实测孔找到可改配的期望孔。
        while pending:
            expected = pending.popleft()
            for actual in candidates[expected]:
                if actual in previous:
                    continue
                previous[actual] = expected
                if actual in owner:
                    pending.append(owner[actual])
                    continue
                while actual is not None:
                    expected = previous[actual]
                    owner[actual] = expected
                    displaced = assigned.get(expected)
                    assigned[expected] = actual
                    actual = displaced
                pending.clear()
                break
    return assigned


def _hole_errors(expected, candidate):
    """忽略轴线、孔径或偏差无效的实测孔。"""
    position = expected.get("position_mm") or []
    origin = candidate.get("position_mm") or []
    axis = candidate.get("axis") or []
    if min(len(position), len(origin), len(axis)) < 3:
        return None
    expected_diameter = float(expected.get("diameter_mm") or 0)
    diameter = float(candidate.get("diameter_mm") or 0)
    if diameter <= 0 or expected_diameter <= 0:
        return None
    diameter_error = abs(diameter - expected_diameter)
    position_error = _axis_distance_mm(position, origin, axis)
    if not math.isfinite(diameter_error + position_error):
        return None
    return diameter_error, position_error


def validate_hole_positions(measurements, expected_holes, position_tolerance_mm=0.1, diameter_tolerance_mm=0.05):
    """
    @brief 用孔轴线验证期望孔径和孔位，返回逐孔机器验收结果。

    matched_actual_index 是 holes 数组的零基索引。未匹配时为 None，偏差仅供诊断。
    该函数只证明孔径与轴线位置。盲孔深度、通孔状态和沉头类型必须继续使用
    特征参数回读或创建函数返回的 feature_evidence 交叉验证。
    """
    actual = measurements.get("holes") or []
    expected_holes = list(expected_holes)
    candidates = []
    nearest = {}
    for index, expected in enumerate(expected_holes):
        eligible = []
        for actual_index, candidate in enumerate(actual):
            errors = _hole_errors(expected, candidate)
            if errors is None:
                continue
            score = sum(errors)
            if index not in nearest or score < nearest[index][0]:
                nearest[index] = (score, actual_index)
            if errors[0] <= diameter_tolerance_mm and errors[1] <= position_tolerance_mm:
                eligible.append((score, actual_index))
        candidates.append([idx for _, idx in sorted(eligible)])

    assigned = _match_hole_candidates(candidates)
    checks = []
    for index, expected in enumerate(expected_holes):
        passed = index in assigned
        # 未匹配时保留最近孔的偏差用于诊断，不能把它计为成功匹配。
        actual_index = assigned.get(index)
        if not passed and index in nearest:
            actual_index = nearest[index][1]
        candidate = actual[actual_index] if actual_index is not None else None
        errors = _hole_errors(expected, candidate) if candidate is not None else None
        checks.append({
            "id": expected.get("id") or f"hole-{index + 1}",
            "passed": passed,
            "expected_diameter_mm": float(expected.get("diameter_mm") or 0),
            "expected_position_mm": list(expected.get("position_mm") or []),
            "matched_actual_index": assigned.get(index),
            "actual_diameter_mm": candidate.get("diameter_mm") if candidate is not None else None,
            "diameter_error_mm": round(errors[0], 6) if errors else None,
            "position_error_mm": round(errors[1], 6) if errors else None,
            "evidence_scope": "B-Rep diameter and axis position only",
        })
    return {
        "status": "pass" if checks and all(item["passed"] for item in checks) else "fail",
        "position_tolerance_mm": float(position_tolerance_mm),
        "diameter_tolerance_mm": float(diameter_tolerance_mm),
        "checks": checks,
        "unmatched_actual_count": len(actual) - len(assigned),
    }


def _cylinder_span_mm(face, surface, axis, area_mm2, diameter_mm, loops, edges):
    """读圆柱面的轴向跨度。局部圆弧的面积除以整圆周长会低估跨度。"""
    if loops == 2 and edges == 2 and diameter_mm > 0 and area_mm2 > 0:
        return round(area_mm2 / (math.pi * diameter_mm), 6), "full_cylinder_area"
    try:
        # 圆柱的一个参数沿轴向变化，另一参数绕轴转动。投影消去周向分量。
        u0, u1, v0, v1 = get_com_member(face, "GetUVBounds")
        direction = _unit_vector(axis)
        if direction is None or not (u0 < u1 and v0 < v1):
            return None, "unavailable"
        start = get_com_member(surface, "Evaluate", u0, v0, 0, 0)
        end = get_com_member(surface, "Evaluate", u1, v1, 0, 0)
        span = abs(sum((end[i] - start[i]) * direction[i] for i in range(3))) * 1000
        if math.isfinite(span) and span > 0:
            return round(span, 6), "face_uv_projection"
    except Exception:
        # 部分 COM 绑定不暴露曲面求值。保留孔径与轴线，长度明确标为未知。
        pass
    return None, "unavailable"


def collect_geometry_measurements(model):
    """
    @brief 从零件 B-Rep 读取包围盒和内部圆柱面，生成制造级机器证据。
    @param model SolidWorks IModelDoc2/IPartDoc 对象。
    @return 包含 envelope_mm、holes 和 cylindrical_faces 的字典。

    axial_length_mm 表示单张圆柱面的轴向跨度，无法测量时为空，不代表特征深度。
    `FaceInSurfaceSense=True` 的圆柱面按内部孔壁记录；False 的外圆柱面仍保留在
    `cylindrical_faces`，但不会被 Reviewer Gate 当作孔径证据。
    """
    measurements = {
        "units": "mm",
        "measurement_source": "SolidWorks API GetPartBox(True) + B-Rep cylindrical faces",
        "envelope_mm": None,
        "holes": [],
        "compound_holes": [],
        "slot_arc_candidates": [],
        "cylindrical_faces": [],
        "errors": [],
    }
    document_type = get_com_member(model, "GetType", default=None)
    if document_type not in (None, 1):
        measurements.update(unsupported_doc_type=document_type, hole_count=0, hole_groups=[])
        return measurements
    try:
        box = list(get_com_member(model, "GetPartBox", True) or [])
        if len(box) >= 6:
            sizes = [abs(float(box[index + 3]) - float(box[index])) * 1000.0 for index in range(3)]
            measurements["envelope_mm"] = {
                "length": round(sizes[0], 6),
                "width": round(sizes[1], 6),
                "height": round(sizes[2], 6),
                "axis_order": "model_xyz",
            }
        else:
            measurements["errors"].append("GetPartBox(True) 未返回 6 个坐标值")
    except Exception as exc:
        measurements["errors"].append(f"包围盒读取失败: {exc}")

    try:
        bodies = get_com_member(model, "GetBodies2", 0, False) or []
        for body_index, body in enumerate(bodies):
            for face_index, face in enumerate(get_com_member(body, "GetFaces") or []):
                try:
                    surface = get_com_member(face, "GetSurface")
                    if not surface or not get_com_member(surface, "IsCylinder"):
                        continue
                    params = list(get_com_member(surface, "CylinderParams") or [])
                    if len(params) < 7:
                        continue
                    internal = bool(get_com_member(face, "FaceInSurfaceSense"))
                    area_mm2 = float(get_com_member(face, "GetArea") or 0.0) * 1_000_000.0
                    diameter_mm = float(params[6]) * 2000.0
                    loops = int(get_com_member(face, "GetLoopCount") or 0)
                    edges = int(get_com_member(face, "GetEdgeCount") or 0)
                    span, source = _cylinder_span_mm(
                        face, surface, params[3:6], area_mm2, diameter_mm, loops, edges
                    )
                    cylinder = {
                        "diameter_mm": round(diameter_mm, 6),
                        "origin_mm": [round(float(value) * 1000.0, 6) for value in params[:3]],
                        "axis": [round(float(value), 9) for value in params[3:6]],
                        "area_mm2": round(area_mm2, 6),
                        "axial_length_mm": span,
                        "axial_length_source": source,
                        "internal": internal,
                        "loop_count": loops,
                        "edge_count": edges,
                        "body_index": body_index,
                        "face_index": face_index,
                    }
                    measurements["cylindrical_faces"].append(cylinder)
                    if internal:
                        evidence = {
                            "diameter_mm": cylinder["diameter_mm"],
                            "position_mm": cylinder["origin_mm"],
                            "axis": cylinder["axis"],
                            "axial_length_mm": span,
                            "axial_length_source": source,
                            "through_state": "unknown",
                            "through_evidence": "B-Rep cylinder boundaries cannot distinguish blind from through",
                            "measurement_source": "B-Rep internal cylindrical face",
                        }
                        if cylinder["edge_count"] <= 2:
                            measurements["holes"].append(evidence)
                        else:
                            evidence["classification_reason"] = "internal cylinder has more than two boundary edges"
                            measurements["slot_arc_candidates"].append(evidence)
                except Exception as exc:
                    measurements["errors"].append(f"圆柱面读取失败 body={body_index} face={face_index}: {exc}")
    except Exception as exc:
        measurements["errors"].append(f"实体拓扑读取失败: {exc}")
    measurements["hole_count"] = len(measurements["holes"])
    measurements["hole_groups"] = group_coaxial_hole_segments(measurements["holes"])
    measurements["compound_holes"] = [
        group for group in measurements["hole_groups"] if group["feature_kind"] == "compound"
    ]
    return measurements


def build_review_report(model, output_dir, basename="review", views=None, expected_outputs=None):
    """
    生成结构化审查报告数据。

    参数:
        model: IModelDoc2 对象
        output_dir: 预览图和报告输出目录
        basename: 输出文件名前缀
        views: 需要导出的视图列表
        expected_outputs: 期望存在的输出文件列表，如 sldprt、step、stl

    返回:
        dict 审查报告
    """
    output_dir = _expand_path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    rebuild_ok = bool(get_com_member(model, "ForceRebuild3", False))
    zoom_to_fit(model)

    views = views or ("isometric", "front", "top", "right")
    preview_paths = save_review_previews(model, output_dir, basename=basename, views=views)
    previews = [inspect_bmp_preview(path) for path in preview_paths]
    expected = [_file_info(path) for path in (expected_outputs or [])]
    summary = collect_model_summary(model)
    geometry = collect_geometry_measurements(model)
    interference = None
    drawing_structure = None
    drawing_layout = None
    if summary.get("type") == 2:
        try:
            from .sw_assembly import get_interference_detection
        except ImportError:
            from sw_assembly import get_interference_detection
        interference = get_interference_detection(model)
    elif summary.get("type") == 3:
        try:
            from .sw_drawing import inspect_drawing_structure
        except ImportError:
            from sw_drawing import inspect_drawing_structure
        drawing_structure = inspect_drawing_structure(model)
        drawing_layout = review_drawing_layout(drawing_structure)
    sketch_quality = None
    if summary.get("type") == 1:
        try:
            from .sw_sketch_quality import inspect_model_sketches
        except ImportError:
            from sw_sketch_quality import inspect_model_sketches
        sketch_quality = inspect_model_sketches(model)

    checks = {
        "rebuild_succeeded": rebuild_ok,
        "model_available": model is not None,
        "previews_created": all(item["exists"] and item["size_bytes"] > 0 for item in previews),
        "previews_not_blank": all(not item["likely_blank"] for item in previews),
        "expected_outputs_exist": all(item["exists"] and item["size_bytes"] > 0 for item in expected) if expected else None,
        "feature_summary_available": "feature_error" not in summary,
        "geometry_measurements_available": geometry.get("envelope_mm") is not None,
        "geometry_measurements_error_free": not geometry.get("errors"),
        "feature_errors_absent": not summary.get("faulty_features"),
    }

    review_notes = [
        "人工或视觉模型仍需检查预览图中的主体、比例、方向、关键部件、重叠/悬空问题。",
        "若 previews_not_blank 为 false，优先检查视图缩放、模型是否为空、SaveBMP 是否成功。",
        "若 expected_outputs_exist 为 false，优先检查保存/导出路径和 COM 错误码。",
    ]

    report = {
        "model": summary,
        "cad_spec": geometry,
        "sketch_quality": sketch_quality,
        "interference": interference,
        "drawing_structure": drawing_structure,
        "drawing_layout": drawing_layout,
        "previews": previews,
        "expected_outputs": expected,
        "checks": checks,
        "review_notes": review_notes,
    }
    report["evaluation"] = evaluate_review_report(report)
    return report


def evaluate_review_report(report):
    """
    对结构化审查报告做规则评分。

    返回:
        dict，包含 status、score、issues、recommendations、manual_review_required。
    """
    checks = report.get("checks", {})
    previews = report.get("previews", [])
    expected_outputs = report.get("expected_outputs", [])
    issues = []
    recommendations = []
    score = 100
    hard_fail = False

    def add_issue(code, severity, message, recommendation, penalty):
        nonlocal score, hard_fail
        issues.append({
            "code": code,
            "severity": severity,
            "message": message,
        })
        recommendations.append(recommendation)
        score -= penalty
        if severity == "fail":
            hard_fail = True

    if checks.get("rebuild_succeeded") is False:
        add_issue("rebuild_failed", "fail", "模型重建失败，无法确认交付状态。", "修复特征错误后重新重建与审查。", 40)
    summary = report.get("model") or {}
    if summary.get("faulty_features"):
        add_issue("feature_errors_present", "fail", "特征树包含已确认的错误特征。", "修复报告列出的特征后重建。", 35)
    if summary.get("warning_features") or summary.get("unknown_feature_health"):
        add_issue("feature_health_review_required", "warn", "特征存在警告或无法取得完整错误证据。", "复核特征错误/警告明细。", 8)
    envelope = (report.get("cad_spec") or {}).get("envelope_mm")
    if summary.get("type") == 1 and envelope:
        try:
            values = [float(envelope[name]) for name in ("length", "width", "height")]
            valid = all(math.isfinite(value) and value >= 0 for value in values)
            valid = valid and any(value > 1e-6 for value in values)
        except (KeyError, TypeError, ValueError):
            valid = False
        if not valid:
            add_issue("degenerate_envelope", "fail", "零件包络退化或不是有限尺寸。", "确认真实实体存在。", 35)
    interference = report.get("interference")
    if interference:
        if interference.get("status") == "blocked":
            add_issue("interference_check_blocked", "warn", "装配体干涉证据读取失败。", "检查完整加载与 CAD 状态。", 8)
        elif interference.get("interference_count"):
            add_issue("interference_detected", "warn", "装配体存在干涉，体积与组件详见明细。", "确认是否为有意过盈，否则修复配合。", 20)
    structure = report.get("drawing_structure")
    if structure is not None:
        if structure.get("error_code") == "DRAWING_VIEWS_MISSING" or (structure.get("status") in {"pass", "ok"} and not structure.get("views")):
            add_issue("drawing_views_missing", "fail", "工程图没有可用视图。", "创建并复核工程图视图。", 35)
        elif structure.get("status") == "blocked":
            add_issue("drawing_structure_blocked", "warn", "工程图结构证据无法读取。", "复核工程图结构。", 8)
    layout = report.get("drawing_layout")
    if layout and layout.get("status") not in {"pass", "ok"}:
        add_issue("drawing_layout_review_required", "warn", "工程图布局仍需复核。", "检查布局明细与最终 PDF。", 8)
    quality = report.get("sketch_quality")
    if quality and quality.get("status") != "pass":
        add_issue("sketch_quality_review_required", "warn", "建模草图的约束或驱动尺寸未通过回读。", "检查草图约束、Fix 与设计参数后重新验收。", 10)

    if not checks.get("model_available"):
        add_issue(
            "model_missing",
            "fail",
            "没有可审查的 SolidWorks 模型对象。",
            "先确认连接成功并打开或新建了有效文档。",
            40,
        )

    if not checks.get("previews_created"):
        add_issue(
            "previews_missing",
            "fail",
            "预览图未成功生成。",
            "检查 SaveBMP、输出目录权限、模型视图是否可见。",
            35,
        )

    if checks.get("previews_created") and not checks.get("previews_not_blank"):
        add_issue(
            "previews_blank",
            "fail",
            "至少一张预览图疑似空白。",
            "检查模型是否为空、是否缩放到合适窗口、是否只停留在草图状态。",
            35,
        )

    if checks.get("expected_outputs_exist") is False:
        add_issue(
            "expected_outputs_missing",
            "fail",
            "期望输出文件不存在或大小为 0。",
            "重新检查保存/导出路径和 SolidWorks SaveAs 错误码。",
            30,
        )

    if checks.get("expected_outputs_exist") is None:
        add_issue(
            "expected_outputs_not_declared",
            "warn",
            "未声明期望输出文件，无法验证交付物是否完整。",
            "调用 run_review() 时传入 expected_outputs。",
            8,
        )

    if not checks.get("feature_summary_available"):
        add_issue(
            "feature_summary_unavailable",
            "warn",
            "无法读取特征树摘要。",
            "若几何预览正常可继续；若需调试特征树，检查 COM 成员兼容性。",
            8,
        )

    if len(previews) < 2:
        add_issue(
            "too_few_previews",
            "warn",
            "预览视角过少，难以判断三维几何。",
            "至少导出 isometric/front/top/right 四个视角。",
            8,
        )

    for preview in previews:
        if preview.get("exists") and preview.get("size_bytes", 0) < 10000:
            add_issue(
                "preview_file_too_small",
                "warn",
                f"预览图文件过小: {preview.get('path')}",
                "确认 BMP 是否完整导出，必要时重新导出预览图。",
                5,
            )
        if preview.get("width") and preview.get("height"):
            if preview["width"] < 640 or preview["height"] < 480:
                add_issue(
                    "preview_resolution_low",
                    "warn",
                    f"预览图分辨率偏低: {preview.get('path')}",
                    "使用默认 1600x1000 或更高分辨率导出。",
                    4,
                )

    for output in expected_outputs:
        if output.get("exists") and output.get("size_bytes", 0) < 1024:
            add_issue(
                "output_file_too_small",
                "warn",
                f"输出文件过小: {output.get('path')}",
                "检查文件是否只是空壳或导出失败残留。",
                6,
            )

    score = max(0, min(100, score))
    if hard_fail:
        status = "fail"
    elif issues:
        status = "warn"
    else:
        status = "pass"

    return {
        "status": status,
        "score": score,
        "issues": issues,
        "recommendations": list(dict.fromkeys(recommendations)),
        "manual_review_required": True,
        "manual_review_reason": "规则评分只能发现明显失败，最终几何是否符合用户意图仍需查看预览图或截图。",
    }


def write_review_report(report, output_path):
    """
    写入 JSON 审查报告。

    返回:
        报告路径字符串
    """
    output_path = _expand_path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as file:
        json.dump(report, file, ensure_ascii=False, indent=2)
    return str(output_path)


def write_markdown_summary(report, output_path):
    """
    写入 Markdown 审查摘要。

    返回:
        摘要路径字符串
    """
    output_path = _expand_path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    evaluation = report.get("evaluation", {})
    checks = report.get("checks", {})
    lines = [
        "# SolidWorks Review Summary",
        "",
        f"- Status: `{evaluation.get('status', 'unknown')}`",
        f"- Score: `{evaluation.get('score', 0)}`",
        f"- Manual review required: `{evaluation.get('manual_review_required', True)}`",
        "",
        "## Checks",
        "",
    ]
    for key, value in checks.items():
        lines.append(f"- `{key}`: `{value}`")

    lines.extend(["", "## Issues", ""])
    issues = evaluation.get("issues", [])
    if issues:
        for issue in issues:
            lines.append(f"- `{issue.get('severity')}` `{issue.get('code')}`: {issue.get('message')}")
    else:
        lines.append("- No rule-based issues.")

    lines.extend(["", "## Recommendations", ""])
    recommendations = evaluation.get("recommendations", [])
    if recommendations:
        for item in recommendations:
            lines.append(f"- {item}")
    else:
        lines.append("- Inspect generated previews and confirm geometry matches the user request.")

    lines.extend(["", "## Previews", ""])
    for preview in report.get("previews", []):
        lines.append(f"- `{preview.get('path')}`")

    with open(output_path, "w", encoding="utf-8") as file:
        file.write("\n".join(lines) + "\n")
    return str(output_path)


def save_review_sheet(report, views, output_path):
    """额外输出四视图 PNG，保留原始 BMP 证据和审查结论。"""
    from PIL import Image, ImageDraw, ImageFont

    previews = report["previews"]
    layouts = ({"isometric", "front", "top", "right"},
               {"isometric", "opposite_isometric", "front", "back"})
    if len(previews) != 4 or len(views) != 4 or set(views) not in layouts:
        raise ValueError("需要标准四视图或端盖双面四视图")
    sheet = Image.new("RGB", (1600, 1080), "#eef2f7")
    draw = ImageDraw.Draw(sheet)
    try:
        font = ImageFont.load_default(size=19)
    except TypeError:  # Pillow 10.0
        font = ImageFont.load_default()
    box = report["cad_spec"].get("envelope_mm")
    size = "unavailable"
    if box and box.get("axis_order") == "model_xyz":
        size = " x ".join(f"{box[key]:.3f}" for key in ("length", "width", "height")) + " mm"
    draw.text((20, 16), f"Approx. model envelope (X / Y / Z)    {size}", fill="#18334e", font=font)
    for index, (view, preview) in enumerate(zip(views, previews)):
        x, y = 12 + index % 2 * 800, 56 + index // 2 * 512
        draw.rectangle((x, y, x + 775, y + 498), fill="white")
        label = ("OPPOSITE ISOMETRIC (SW 7 + 180 deg)" if view == "opposite_isometric"
                 else f"SW {STANDARD_VIEWS[view]}   {view.upper()}")
        draw.text((x + 14, y + 10), label, fill="#18334e", font=font)
        with Image.open(preview["path"], formats=["BMP"]) as source:
            source.thumbnail((770, 450), Image.Resampling.LANCZOS)
            sheet.paste(source, (x + (776 - source.width) // 2, y + 40 + (450 - source.height) // 2))
    with open(output_path, "xb") as target:
        sheet.save(target, format="PNG", optimize=True)
    return str(output_path)


def run_review(model, output_dir, basename="review", views=None, expected_outputs=None, *, png_sheet=False):
    """
    一站式运行自审查并写入 `review_report.json`。

    返回:
        (report, report_path)
    """
    output_dir = _expand_path(output_dir)
    report = build_review_report(
        model,
        output_dir=output_dir,
        basename=basename,
        views=views,
        expected_outputs=expected_outputs,
    )
    if png_sheet:
        report["preview_sheet"] = save_review_sheet(
            report, views or ("isometric", "front", "top", "right"), output_dir / f"{basename}_views.png"
        )
    report_path = write_review_report(report, output_dir / f"{basename}_review_report.json")
    summary_path = write_markdown_summary(report, output_dir / f"{basename}_review_summary.md")
    report["summary_path"] = summary_path
    write_review_report(report, report_path)
    return report, report_path


def _parse_args():
    """解析命令行参数。"""
    parser = argparse.ArgumentParser(description="导出 SolidWorks 多视角预览图并生成结构化自审查报告。")
    parser.add_argument("--file", help="要打开并审查的 SolidWorks 文件；不传则审查当前活动文档。")
    parser.add_argument("--output-dir", required=True, help="预览图和 review_report.json 输出目录。")
    parser.add_argument("--basename", default="review", help="输出文件名前缀。")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--views", default="isometric,front,top,right", help="逗号分隔的视图列表。")
    group.add_argument("--endcap-views", action="store_true", help="两侧等轴测、前视和后视。")
    parser.add_argument("--expected", action="append", default=[], help="期望存在的输出文件，可重复传入。")
    parser.add_argument("--version", type=int, help="SolidWorks 年份，例如 2024。")
    parser.add_argument("--silent-open", action="store_true", help="静默打开 --file。")
    parser.add_argument("--png-sheet", action="store_true", help="另存四视图 PNG，保留 BMP 和审查结果。")
    parser.add_argument("--fail-on-warn", action="store_true", help="warn 也返回非零退出码。")
    return parser.parse_args()


def main():
    """命令行入口。"""
    args = _parse_args()
    sw, model = connect_solidworks(version=args.version)
    if args.file:
        model = open_document(sw, args.file, silent=args.silent_open, raise_on_error=True)
    if model is None:
        raise RuntimeError("没有可审查的活动 SolidWorks 文档")

    views = (["isometric", "opposite_isometric", "front", "back"] if args.endcap_views
             else [item.strip() for item in args.views.split(",") if item.strip()])
    report, report_path = run_review(
        model,
        output_dir=args.output_dir,
        basename=args.basename,
        views=views,
        expected_outputs=args.expected,
        png_sheet=args.png_sheet,
    )
    evaluation = report["evaluation"]
    print(f"报告: {report_path}")
    print(f"摘要: {report.get('summary_path')}")
    print(f"状态: {evaluation['status']} / 分数: {evaluation['score']}")
    if evaluation["issues"]:
        print("问题:")
        for issue in evaluation["issues"]:
            print(f"- [{issue['severity']}] {issue['code']}: {issue['message']}")
    if evaluation["status"] == "fail":
        return 2
    if args.fail_on_warn and evaluation["status"] == "warn":
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
