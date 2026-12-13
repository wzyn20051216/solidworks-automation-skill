"""本地浏览器验收：身份预览点选 + 剖切/局部工具 + 变更影响面板。

需要本机安装 Playwright Chromium（python -m playwright install chromium）。
默认自动启动 Vite dev server（apps/workbench-ui），也可先手动启动后传 --no-server。

    python tests/ui_identity_preview_live.py
    python tests/ui_identity_preview_live.py --no-server --url http://127.0.0.1:5173/dev/identity-demo.html
"""
from __future__ import annotations

import argparse
import json
import socket
import subprocess
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
UI_ROOT = REPO_ROOT / "apps" / "workbench-ui"
DEFAULT_URL = "http://127.0.0.1:5173/dev/identity-demo.html"


def port_open(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex((host, port)) == 0


def wait_port(host: str, port: int, timeout: float = 90.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if port_open(host, port):
            return
        time.sleep(0.5)
    raise RuntimeError("Vite dev server 未在端口 5173 就绪")


def click_hole(page, canvas_box) -> bool:
    cx, cy = canvas_box["x"] + canvas_box["width"] / 2, canvas_box["y"] + canvas_box["height"] / 2
    for dx in (-74, -66, -58, 58, 66, 74):
        for dy in (-40, -32, -24, 16, 24, 32):
            page.mouse.click(cx + dx, cy + dy)
            page.wait_for_timeout(50)
            if "圆柱面" in page.locator(".cad-preview-inspector").inner_text():
                return True
    return False


def run(url: str, out_dir: Path) -> dict:
    from playwright.sync_api import sync_playwright

    out_dir.mkdir(parents=True, exist_ok=True)
    report: dict = {"steps": {}}
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1440, "height": 1000})
        page.goto(url)
        page.wait_for_load_state("networkidle")
        page.get_by_text("可交互").first.wait_for(timeout=30000)

        body = page.locator("body").inner_text()
        report["steps"]["impactPanel"] = "变更影响 · 需复核" in body
        page.get_by_role("button", name="重新生成受影响项").click()
        report["steps"]["regenerateDispatch"] = bool(page.evaluate("window.__regenClicked"))

        page.get_by_title("front 视图").click()
        page.get_by_label("放大预览").click()
        page.wait_for_timeout(200)
        box = page.locator("canvas").first.bounding_box()
        report["steps"]["holePick"] = click_hole(page, box)
        page.screenshot(path=str(out_dir / "ui-hole-pick.png"), full_page=True)

        page.get_by_label("剖切标注").click()
        page.mouse.move(box["x"] + box["width"] / 2 - 80, box["y"] + box["height"] / 2 - 30)
        page.mouse.down()
        page.mouse.move(box["x"] + box["width"] / 2 + 80, box["y"] + box["height"] / 2 - 6, steps=8)
        page.mouse.up()
        page.wait_for_timeout(300)
        section_text = page.locator("section.cad-preview").inner_text()
        report["steps"]["sectionSpec"] = "lineMmLocal" in section_text
        page.screenshot(path=str(out_dir / "ui-section.png"), full_page=True)

        page.get_by_label("局部放大").click()
        center_x, center_y = box["x"] + box["width"] / 2 - 66, box["y"] + box["height"] / 2 - 32
        page.mouse.move(center_x, center_y)
        page.mouse.down()
        page.mouse.move(center_x + 18, center_y - 12, steps=6)
        page.mouse.up()
        page.wait_for_timeout(300)
        detail_text = page.locator("section.cad-preview").inner_text()
        report["steps"]["detailSpec"] = "centerMmLocal" in detail_text
        page.screenshot(path=str(out_dir / "ui-detail.png"), full_page=True)
        browser.close()
    report["ok"] = all(report["steps"].values())
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="身份预览浏览器验收")
    parser.add_argument("--url", default=DEFAULT_URL)
    parser.add_argument("--out-dir", type=Path, default=REPO_ROOT / "output" / "ui-identity-preview")
    parser.add_argument("--no-server", action="store_true")
    args = parser.parse_args()

    server = None
    if not args.no_server and not port_open("127.0.0.1", 5173):
        server = subprocess.Popen(
            ["cmd", "/c", "npm run dev -- --port 5173 --strictPort"],
            cwd=str(UI_ROOT), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        try:
            wait_port("127.0.0.1", 5173)
            report = run(args.url, args.out_dir)
        finally:
            subprocess.run(["taskkill", "/PID", str(server.pid), "/T", "/F"], capture_output=True)
    else:
        report = run(args.url, args.out_dir)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
