"""CAD 安装发现：不可读盘符 / 网络映射盘不得中断检测（issue #109）。"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import cad_installation  # noqa: E402
from cad_installation import discover_installations  # noqa: E402


def _unreadable_network_drive_exists(path: Path) -> bool:
    """P: 映射盘不可读时抛 PermissionError，与 Windows 上的实际行为一致。"""
    if str(path).upper().startswith("P:"):
        raise PermissionError(5, "Access is denied", str(path))
    return str(path).lower() == r"c:\program files\solidworks corp\solidworks\sldworks.exe"


def test_discover_installations_skips_unreadable_network_drive(monkeypatch):
    """issue #109: P: 映射盘抛 PermissionError 时，注册表发现的 C: 安装仍应返回。"""
    monkeypatch.setattr(cad_installation, "_shortcut_paths", lambda _product: [])
    monkeypatch.setattr(
        cad_installation,
        "_uninstall_registry_candidates",
        lambda _product: [
            {
                "path": Path(r"C:\Program Files\SOLIDWORKS Corp\SOLIDWORKS\SLDWORKS.exe"),
                "source": "uninstall-registry",
                "version": "2026",
                "service_pack": "SP4.1",
                "display_name": "SOLIDWORKS 2026 SP4.1",
                "shortcut": None,
            }
        ],
    )
    monkeypatch.setattr(
        cad_installation,
        "_common_candidates",
        lambda _product: [
            Path(r"P:\Solidworks\SOLIDWORKS\SLDWORKS.exe"),
            Path(r"C:\Program Files\SOLIDWORKS Corp\SOLIDWORKS\SLDWORKS.exe"),
        ],
    )

    result = discover_installations("solidworks", exists=_unreadable_network_drive_exists)

    assert [item["executable"].upper() for item in result] == [
        r"C:\PROGRAM FILES\SOLIDWORKS CORP\SOLIDWORKS\SLDWORKS.EXE"
    ]
    assert result[0]["source"] == "uninstall-registry"


def test_common_candidates_skips_unreadable_glob_patterns(monkeypatch):
    """单张盘符上的 glob 抛 PermissionError 时，其余盘符的候选仍应生成。"""
    monkeypatch.setattr(cad_installation, "_candidate_drives", lambda: ("P:", "F:"))
    real_glob = cad_installation.glob.glob

    def _fake_glob(pattern):
        if pattern.startswith("P:"):
            raise PermissionError(5, "Access is denied", pattern)
        return real_glob(pattern)

    monkeypatch.setattr(cad_installation.glob, "glob", _fake_glob)

    candidates = cad_installation._common_candidates("solidworks")

    assert any(str(path).lower().startswith("f:") for path in candidates)


def test_shortcut_paths_survives_unreadable_public_desktop(monkeypatch):
    """PUBLIC 桌面目录不可读时，快捷方式枚举应退回静态候选而不是抛错。"""

    class _UnreadableDesktop:
        def is_dir(self) -> bool:
            raise PermissionError(5, "Access is denied", r"P:\Desktop")

    monkeypatch.setattr(cad_installation, "PUBLIC_DESKTOP", _UnreadableDesktop())

    paths = cad_installation._shortcut_paths("solidworks")

    assert paths == [cad_installation.SHORTCUTS["solidworks"]]


def test_shortcut_info_treats_unreadable_shortcut_as_missing(monkeypatch):
    """快捷方式文件本身不可读时，_shortcut_info 应安静返回空结果。"""

    class _UnreadableShortcut:
        def is_file(self) -> bool:
            raise PermissionError(5, "Access is denied", r"P:\Desktop\SOLIDWORKS.lnk")

    monkeypatch.setattr(cad_installation.os, "name", "nt")

    assert cad_installation._shortcut_info(_UnreadableShortcut()) == (None, None)
