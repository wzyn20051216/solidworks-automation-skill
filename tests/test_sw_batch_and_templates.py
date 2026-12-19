"""离线验证批量草图状态、中文模板与非默认安装路径（#113）。"""
from types import SimpleNamespace

import pytest

from scripts import sw_connect, sw_part


@pytest.mark.parametrize("initial", [False, True])
@pytest.mark.parametrize("fail", [False, True])
def test_batch_sketch_restores_state_before_closing(monkeypatch, initial, fail):
    manager = SimpleNamespace(AddToDB=initial)
    model = SimpleNamespace(SketchManager=manager)
    closed = []
    monkeypatch.setattr(sw_part, "start_sketch", lambda *_: None)
    monkeypatch.setattr(sw_part, "_capture_sketch_ref", lambda *a, **kw: "ref")
    monkeypatch.setattr(sw_part, "end_sketch", lambda m: closed.append(m.SketchManager.AddToDB))

    def draw():
        with sw_part.sketch(model, add_to_db=True) as ref:
            assert ref == "ref" and manager.AddToDB is True
            if fail:
                raise RuntimeError("draw failed")

    if fail:
        with pytest.raises(RuntimeError, match="draw failed"):
            draw()
    else:
        draw()
    assert closed == [initial]


@pytest.mark.parametrize(("kind", "filename", "pref"), [
    ("part", "零件.prtdot", 8), ("assembly", "装配体.asmdot", 9), ("drawing", "工程图.drwdot", 10),
])
def test_template_uses_current_install_and_only_requested_preference(tmp_path, monkeypatch, kind, filename, pref):
    monkeypatch.setenv("ProgramData", str(tmp_path))
    folder = tmp_path / "sw2025" / "lang" / "chinese-simplified"
    folder.mkdir(parents=True)
    for name in (filename, "aaa." + filename.split(".")[1], "~$" + filename):
        (folder / name).touch()
    calls = []
    sw = SimpleNamespace(GetExecutablePath=lambda: str(tmp_path / "sw2025" / "SLDWORKS.exe"),
                         GetUserPreferenceStringValue=lambda n: calls.append(n))
    assert sw_connect.find_template(sw, kind) == str(folder / filename)
    assert calls == [pref]


def test_template_handles_directory_api_and_failed_preference(tmp_path, monkeypatch):
    monkeypatch.setenv("ProgramData", str(tmp_path))
    install = tmp_path / "sw2025" / "SOLIDWORKS"
    folder = install.parent / "templates"
    folder.mkdir(parents=True)
    expected = folder / "gb_part.PRTDOT"
    expected.touch()

    def fail_read(_):
        raise OSError("broken preference")

    sw = SimpleNamespace(GetExecutablePath=lambda: str(install), GetUserPreferenceStringValue=fail_read)
    assert sw_connect.find_template(sw) == str(expected)


def test_configured_template_precedes_version_and_ignores_wrong_extension(tmp_path, monkeypatch):
    monkeypatch.setenv("ProgramData", str(tmp_path))
    for year in (2025, 2026):
        folder = tmp_path / "SOLIDWORKS" / f"SOLIDWORKS {year}" / "templates"
        folder.mkdir(parents=True)
        (folder / "part.prtdot").touch()
    custom = tmp_path / "custom.prtdot"
    wrong = tmp_path / "part.drwdot"
    custom.touch()
    wrong.touch()
    sw = SimpleNamespace(RevisionNumber="33.0.0", GetUserPreferenceStringValue=lambda n: f"{wrong};{custom}")
    assert sw_connect.find_template(sw) == str(custom)
    custom.unlink()
    assert sw_connect.find_template(sw) == str(tmp_path / "SOLIDWORKS" / "SOLIDWORKS 2025" / "templates" / "part.prtdot")
