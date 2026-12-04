"""Unit tests for project-centric dimension discovery and document budgeting."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from sw_connect import count_top_level_documents, top_level_documents  # noqa: E402
from sw_edit import list_dimensions  # noqa: E402


class FakeParameter:
    def __init__(self, value_mm):
        self.SystemValue = value_mm / 1000.0


class FakeDisplayDimension:
    def __init__(self, name):
        self._name = name

    def GetNameForSelection(self):
        return self._name


class FakeFeature:
    def __init__(self, name, type_name, dimensions=(), next_feature=None):
        self.Name = name
        self._type = type_name
        self._dimensions = list(dimensions)
        self._next = next_feature

    def GetTypeName2(self):
        return self._type

    def GetFirstDisplayDimension(self):
        return self._dimensions[0] if self._dimensions else None

    def GetNextDisplayDimension(self, current):
        index = self._dimensions.index(current)
        return self._dimensions[index + 1] if index + 1 < len(self._dimensions) else None

    def GetNextFeature(self):
        return self._next


class FakeModel:
    def __init__(self, features, values):
        self._first = features[0]
        self._values = values

    def FirstFeature(self):
        return self._first

    def Parameter(self, name):
        return FakeParameter(self._values[name]) if name in self._values else None


def test_list_dimensions_dedupes_absorbed_sketch_dimensions_and_skips_folders():
    sketch = FakeFeature(
        "草图1",
        "ProfileFeature",
        [FakeDisplayDimension("D1@草图1"), FakeDisplayDimension("D2@草图1")],
    )
    extrude = FakeFeature(
        "凸台-拉伸1",
        "Extrusion",
        [
            FakeDisplayDimension("D1@凸台-拉伸1"),
            FakeDisplayDimension("D1@草图1"),
        ],
    )
    folder = FakeFeature("实体", "SolidBodyFolder", [FakeDisplayDimension("D1@草图1")])
    sketch._next = extrude
    extrude._next = folder
    model = FakeModel(
        [sketch, extrude, folder],
        {"D1@草图1": 60.0, "D2@草图1": 40.0, "D1@凸台-拉伸1": 8.0},
    )

    result = list_dimensions(model)

    assert result["truncated"] is False
    assert [item["name"] for item in result["dimensions"]] == [
        "D1@草图1",
        "D2@草图1",
        "D1@凸台-拉伸1",
    ]
    assert result["dimensions"][2]["value_mm"] == 8.0


class FakeComponent:
    def __init__(self, path, model=None):
        self._path = path
        self._model = model

    def GetPathName(self):
        return self._path

    def GetModelDoc2(self):
        return self._model


class FakeDocument:
    def __init__(self, path, doc_type, components=()):
        self._path = path
        self._type = doc_type
        self._components = list(components)

    def GetPathName(self):
        return self._path

    def GetType(self):
        return self._type

    def GetComponents(self, top_level_only):
        return list(self._components)


class FakeApp:
    def __init__(self, documents):
        self._documents = documents

    def GetDocuments(self):
        return list(self._documents)


def test_top_level_documents_excludes_assembly_components():
    part = FakeDocument(r"C:\project\base.SLDPRT", 1)
    assembly = FakeDocument(
        r"C:\project\project.SLDASM",
        2,
        [FakeComponent(r"C:\project\base.SLDPRT", part)],
    )
    sw = FakeApp([assembly, part])

    assert count_top_level_documents(sw) == 1
    assert [doc.GetPathName() for doc in top_level_documents(sw)] == [r"C:\project\project.SLDASM"]
