"""@brief 验证内联预览默认降采样，显式 full_size 时保留原图。"""
import io
from pathlib import Path
import sys

from PIL import Image as PillowImage

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "mcp-server"))
import server


def _bmp(width: int, height: int) -> bytes:
    buffer = io.BytesIO()
    PillowImage.new("RGB", (width, height), (30, 60, 90)).save(buffer, format="BMP")
    return buffer.getvalue()


def test_preview_downscales_long_edge_by_default():
    encoded = server._preview_png_bytes(_bmp(1600, 1000))
    with PillowImage.open(io.BytesIO(encoded)) as image:
        assert image.format == "PNG"
        assert max(image.size) == server.PREVIEW_MAX_DIMENSION
        assert image.size == (1024, 640)


def test_preview_full_size_keeps_original_resolution():
    encoded = server._preview_png_bytes(_bmp(1600, 1000), full_size=True)
    with PillowImage.open(io.BytesIO(encoded)) as image:
        assert image.size == (1600, 1000)


def test_preview_smaller_than_limit_is_unchanged():
    encoded = server._preview_png_bytes(_bmp(800, 500))
    with PillowImage.open(io.BytesIO(encoded)) as image:
        assert image.size == (800, 500)
