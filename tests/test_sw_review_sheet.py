"""验证预览拼图顺序、原始证据保留与输出冲突。"""
import pytest

from scripts.sw_review import save_review_sheet


def test_sheet_follows_requested_view_order_and_keeps_sources(tmp_path):
    image = pytest.importorskip("PIL.Image")
    previews = []
    for index in range(4):
        path = tmp_path / f"{index}.bmp"
        image.new("RGB", (80, 60), (index * 50, 100, 100)).save(path)
        previews.append({"path": str(path)})
    report = {"previews": previews, "cad_spec": {"envelope_mm": {
        "length": 120, "width": 80, "height": 28, "axis_order": "model_xyz"}}}
    views = ["top", "isometric", "right", "front"]
    sheet = tmp_path / "views.png"
    save_review_sheet(report, views, sheet)
    with image.open(sheet) as rendered:
        assert rendered.format == "PNG"
        for i in range(4):
            assert rendered.getpixel((400 + 800 * (i % 2), 320 + 512 * (i // 2)))[0] == i * 50
    assert len(list(tmp_path.glob("*.bmp"))) == 4
    with pytest.raises(FileExistsError):
        save_review_sheet(report, views, sheet)
    with pytest.raises(ValueError):
        save_review_sheet(report, views[:2], sheet)
