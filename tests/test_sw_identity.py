"""实体身份层回归测试：面 PID 采集、曲面语义、GLB/映射写出、毫米回退。"""
import json
import struct
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))


def fake_get_com_member(obj, attr_name, *args, default=None):
    sentinel = object()

    try:
        member = getattr(obj, attr_name)
    except AttributeError:
        if default is not sentinel:
            return default
        raise
    if args:
        return member(*args)
    if callable(member):
        try:
            return member()
        except TypeError:
            return member
    return member


if "sw_connect" not in sys.modules:
    sys.modules["sw_connect"] = types.SimpleNamespace(
        get_com_member=fake_get_com_member,
        connect_solidworks=lambda *a, **k: None,
        open_document=lambda *a, **k: None,
    )

import sw_identity  # noqa: E402


class FakeSurface:
    def __init__(self, kind="plane", params=None):
        self.kind = kind
        self.params = params or []

    def IsPlane(self):
        return self.kind == "plane"

    def IsCylinder(self):
        return self.kind == "cylinder"

    def IsCone(self):
        return self.kind == "cone"

    def IsSphere(self):
        return self.kind == "sphere"

    def IsTorus(self):
        return self.kind == "torus"

    def CylinderParams(self):
        return list(self.params)


class FakeFeature:
    def __init__(self, name):
        self.Name = name


class FakeFace:
    def __init__(self, pid, surface, feature, tris_meters=None, tris_mm=None):
        self.pid = pid
        self.surface = surface
        self.feature = FakeFeature(feature)
        self.tris_meters = tris_meters
        self.tris_mm = tris_mm
        self.next = None

    def GetSurface(self):
        return self.surface

    def GetFeature(self):
        return self.feature

    def GetTessTriangles(self, no_conversion):
        if no_conversion:
            return self.tris_meters
        return self.tris_mm

    def GetNextFace(self):
        return self.next


class FakeExtension:
    def __init__(self):
        self.calls = 0

    def GetPersistReference3(self, face):
        self.calls += 1
        return list(face.pid)


class FakeBody:
    def __init__(self, faces):
        self.faces = faces

    def GetFirstFace(self):
        return self.faces[0] if self.faces else None


class FakeModel:
    def __init__(self, faces):
        self.body = FakeBody(faces)
        self.Extension = FakeExtension()
        self.path = ""

    def GetBodies2(self, body_type, visible_only):
        return [self.body]

    def GetType(self):
        return 1

    def GetPathName(self):
        return self.path


class FakeTransform:
    def __init__(self, data):
        self.ArrayData = tuple(data)


class FakeComponent:
    def __init__(self, name, document, data=None):
        self.Name = name
        self.document = document
        self.Transform2 = FakeTransform(data or [1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0])

    def GetModelDoc2(self):
        return self.document


class FakeAssembly:
    def __init__(self, components, path="E:/cad/sub.sldasm"):
        self.components = components
        self.path = path

    def GetBodies2(self, body_type, visible_only):
        return []

    def GetComponents(self, top_level_only):
        return list(self.components)

    def GetType(self):
        return 2

    def GetPathName(self):
        return self.path


def tri(*points):
    out = []
    for point in points:
        out.extend(point)
    return out


def build_model():
    plane_tris = tri((0, 0, 0), (0.1, 0, 0), (0.1, 0.05, 0))
    cylinder_tris = tri((0, 0, 0), (0.004, 0, 0), (0, 0.004, 0))
    face1 = FakeFace(b"\x01\x02\x03\x04", FakeSurface("plane"), "凸台-拉伸1", plane_tris, [v * 1000 for v in plane_tris])
    face2 = FakeFace(b"\x05\x06", FakeSurface("cylinder", [0.03, 0.01, 0.0, 0, 0, 1, 0.004]), "凸台-拉伸1", cylinder_tris, None)
    face1.next = face2
    return FakeModel([face1])


def read_glb(path):
    data = Path(path).read_bytes()
    magic, version, length = struct.unpack("<III", data[:12])
    assert magic == 0x46546C67 and version == 2 and length == len(data)
    json_len, json_type = struct.unpack("<II", data[12:20])
    assert json_type == 0x4E4F534A
    gltf = json.loads(data[20:20 + json_len].decode("utf-8"))
    bin_offset = 20 + json_len
    bin_len, bin_type = struct.unpack("<II", data[bin_offset:bin_offset + 8])
    assert bin_type == 0x004E4942
    assert bin_len == len(data) - bin_offset - 8
    return gltf, data[bin_offset + 8:]


def test_collect_identity_records_pid_feature_and_surface():
    identity = sw_identity.collect_identity(build_model())
    assert identity["kind"] == "solidworks-face-identity"
    assert identity["faceCount"] == 2
    faces = identity["faces"]
    assert faces[0]["pid"] == "01020304"
    assert faces[0]["feature"] == "凸台-拉伸1"
    assert faces[0]["surface"] == "plane"
    assert faces[1]["surface"] == "cylinder"
    assert faces[1]["surfaceParams"] == pytest.approx([0.03, 0.01, 0.0, 0, 0, 1, 0.004])
    assert faces[0]["triangleCount"] == 1 and faces[1]["triangleCount"] == 1
    assert identity["positions"][:3] == pytest.approx([0, 0, 0])
    assert identity["bounds"]["max"][0] == pytest.approx(0.1)


def test_collect_identity_converts_millimeter_tessellation():
    face = FakeFace(b"\x0a", FakeSurface("plane"), "f", None, [0, 0, 0, 1000, 0, 0, 0, 1000, 0])
    identity = sw_identity.collect_identity(FakeModel([face]))
    assert identity["positions"][3] == pytest.approx(1.0)
    assert identity["bounds"]["max"][0] == pytest.approx(1.0)


def test_collect_identity_rejects_empty_model():
    with pytest.raises(sw_identity.IdentityExtractionError):
        sw_identity.collect_identity(FakeModel([]))


def test_collect_identity_rejects_missing_pid():
    face = FakeFace(b"", FakeSurface("plane"), "f", tri((0, 0, 0), (1, 0, 0), (0, 1, 0)))
    with pytest.raises(sw_identity.IdentityExtractionError):
        sw_identity.collect_identity(FakeModel([face]))


def test_export_identity_writes_glb_and_mapping(tmp_path):
    result = sw_identity.export_identity(build_model(), tmp_path, "demo")
    assert result["status"] == "pass"
    assert result["faceCount"] == 2
    assert result["unit"] == "m"

    gltf, blob = read_glb(result["glb"])
    assert gltf["asset"]["version"] == "2.0"
    accessors = gltf["accessors"]
    attributes = gltf["meshes"][0]["primitives"][0]["attributes"]
    assert set(attributes) == {"POSITION", "NORMAL", "_FACEID"}
    assert accessors[attributes["POSITION"]]["count"] == 6
    assert accessors[attributes["_FACEID"]]["count"] == 6
    assert gltf["extras"]["faceCount"] == 2
    assert len(blob) == gltf["buffers"][0]["byteLength"]

    mapping = json.loads(Path(result["mapping"]).read_text(encoding="utf-8"))
    assert mapping["kind"] == "solidworks-face-identity"
    assert mapping["glb"] == result["glb"]
    assert [face["pid"] for face in mapping["faces"]] == ["01020304", "0506"]
    assert mapping["faces"][1]["surface"] == "cylinder"


def assembly_part(path="E:/cad/part1.sldprt"):
    part = FakeModel([
        FakeFace(b"\x11", FakeSurface("cylinder", [0, 0, 0, 0, 0, 1, 0.004]), "凸台-拉伸1",
                 tri((0, 0, 0), (0.01, 0, 0), (0, 0.01, 0))),
    ])
    part.path = path
    return part


def test_assembly_identity_applies_component_transform_and_metadata():
    part = assembly_part()
    matrix = [1, 0, 0, 0, 1, 0, 0, 0, 1, 0.1, 0.2, 0.3, 1, 0, 0, 0]
    assembly = FakeAssembly([FakeComponent("part1-1", part, matrix)])
    identity = sw_identity.collect_identity(assembly)
    assert identity["faceCount"] == 1
    face = identity["faces"][0]
    assert face["component"] == "part1-1"
    assert face["componentPath"] == part.path
    assert identity["positions"][:3] == pytest.approx([0.1, 0.2, 0.3])
    assert face["surfaceParams"][:3] == pytest.approx([0.1, 0.2, 0.3])
    assert face["surfaceParams"][6] == pytest.approx(0.004)


def test_assembly_identity_skips_nested_assembly_components():
    nested = types.SimpleNamespace(GetType=lambda: 2, GetPathName=lambda: "E:/cad/sub.sldasm")
    inner = FakeModel([FakeFace(b"\x22", FakeSurface("plane"), "f", tri((0, 0, 0), (1, 0, 0), (0, 1, 0)))])
    inner.GetType = lambda: 2
    assembly = FakeAssembly([FakeComponent("sub-1", inner)])
    with pytest.raises(sw_identity.IdentityExtractionError):
        sw_identity.collect_identity(assembly)


def test_assembly_identity_keeps_component_with_identity_transform():
    part = assembly_part()
    assembly = FakeAssembly([FakeComponent("part1-2", part)])
    identity = sw_identity.collect_identity(assembly)
    assert identity["faces"][0]["component"] == "part1-2"
    assert identity["positions"][:3] == pytest.approx([0, 0, 0])


def test_glb_face_ids_match_face_index(tmp_path):
    result = sw_identity.export_identity(build_model(), tmp_path, "ids")
    gltf, blob = read_glb(result["glb"])
    fid_accessor = gltf["accessors"][gltf["meshes"][0]["primitives"][0]["attributes"]["_FACEID"]]
    view = gltf["bufferViews"][fid_accessor["bufferView"]]
    values = struct.unpack_from(f"<{fid_accessor['count']}f", blob, view["byteOffset"])
    assert values == pytest.approx([0, 0, 0, 1, 1, 1])
