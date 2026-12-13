"""PDF 视觉 Diff 回归测试（PyMuPDF + Pillow）。"""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

pymupdf = pytest.importorskip("pymupdf")
pytest.importorskip("PIL")

import drawing_pdf_diff  # noqa: E402


def make_pdf(path: Path, *, text: str = "CAD DEMO", rect=(100, 100, 200, 150), extra_page: bool = False):
    document = pymupdf.open()
    page = document.new_page(width=595, height=842)
    page.insert_text((72, 72), text)
    page.draw_rect(pymupdf.Rect(*rect), color=(0, 0, 0), width=1)
    if extra_page:
        second = document.new_page(width=595, height=842)
        second.insert_text((72, 72), "SECOND PAGE")
    document.save(str(path))
    document.close()


def test_identical_pdfs_report_unchanged(tmp_path):
    before = tmp_path / "a.pdf"
    after = tmp_path / "b.pdf"
    make_pdf(before)
    make_pdf(after)
    report = drawing_pdf_diff.diff_pdfs(before, after, out_dir=tmp_path / "diff")
    assert report["status"] == "unchanged"
    assert report["changedPages"] == 0
    assert report["pages"][0]["status"] == "unchanged"
    assert report["pages"][0]["regions"] == []
    assert Path(report["pages"][0]["overlayImage"]).is_file()
    assert Path(report["pages"][0]["sideBySideImage"]).is_file()


def test_moved_geometry_produces_regions_and_images(tmp_path):
    before = tmp_path / "a.pdf"
    after = tmp_path / "b.pdf"
    make_pdf(before)
    make_pdf(after, rect=(160, 220, 280, 300))
    report = drawing_pdf_diff.diff_pdfs(before, after, out_dir=tmp_path / "diff")
    assert report["status"] == "changed"
    page = report["pages"][0]
    assert page["status"] == "changed"
    assert page["diffRatio"] > 0
    assert page["regions"], "应至少检测到一个差异区块"
    region = page["regions"][0]
    assert len(region["bboxPx"]) == 4 and len(region["bboxMm"]) == 4
    assert region["blocks"] >= 1
    assert Path(page["overlayImage"]).stat().st_size > 0


def test_text_change_is_detected(tmp_path):
    before = tmp_path / "a.pdf"
    after = tmp_path / "b.pdf"
    make_pdf(before, text="VERSION A")
    make_pdf(after, text="VERSION B")
    report = drawing_pdf_diff.diff_pdfs(before, after, out_dir=tmp_path / "diff", dpi=96)
    assert report["status"] == "changed"
    assert report["pages"][0]["diffRatio"] > 0
    text_changes = report["pages"][0]["textChanges"]
    assert "VERSION A" in text_changes["removed"]
    assert "VERSION B" in text_changes["added"]
    assert report["textSummary"] == {"added": 1, "removed": 1}


def test_identical_text_reports_no_text_changes(tmp_path):
    before = tmp_path / "a.pdf"
    after = tmp_path / "b.pdf"
    make_pdf(before, text="SAME TEXT")
    make_pdf(after, text="SAME TEXT")
    report = drawing_pdf_diff.diff_pdfs(before, after, out_dir=tmp_path / "diff", dpi=72)
    assert report["textSummary"] == {"added": 0, "removed": 0}
    assert report["pages"][0]["textChanges"] == {"added": [], "removed": []}


def test_page_count_change(tmp_path):
    before = tmp_path / "a.pdf"
    after = tmp_path / "b.pdf"
    make_pdf(before)
    make_pdf(after, extra_page=True)
    report = drawing_pdf_diff.diff_pdfs(before, after, out_dir=tmp_path / "diff")
    assert report["pageCountBefore"] == 1 and report["pageCountAfter"] == 2
    statuses = [page["status"] for page in report["pages"]]
    assert statuses[0] == "unchanged"
    assert statuses[1] == "page_added"


def test_cli_writes_json(tmp_path, capsys):
    before = tmp_path / "a.pdf"
    after = tmp_path / "b.pdf"
    make_pdf(before)
    make_pdf(after, rect=(160, 220, 280, 300))
    out = tmp_path / "report.json"
    code = drawing_pdf_diff.main([
        "--before", str(before), "--after", str(after),
        "--out-dir", str(tmp_path / "diff"), "--out", str(out), "--dpi", "96",
    ])
    assert code == 0
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["status"] == "changed"
    printed = capsys.readouterr().out
    assert "changedPages" in printed
