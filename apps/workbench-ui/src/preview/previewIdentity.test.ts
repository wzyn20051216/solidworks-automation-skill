import { describe, expect, it } from "vitest";
import { BufferGeometry, Float32BufferAttribute, Uint16BufferAttribute } from "three";
import {
  collectFacePositions, detailSpecFromCircle, faceVertexIndices, findFaceInfo, holesFromIdentity, resolveFaceId,
  sectionSpecFromLine, snapToHoles, surfaceLabel, toFrontViewMm,
} from "./previewIdentity";

function nonIndexedGeometry() {
  const geometry = new BufferGeometry();
  geometry.setAttribute("position", new Float32BufferAttribute([
    0, 0, 0, 1, 0, 0, 0, 1, 0,
    0, 0, 1, 1, 0, 1, 0, 1, 1,
  ], 3));
  geometry.setAttribute("_FACEID", new Float32BufferAttribute([0, 0, 0, 1, 1, 1], 1));
  return geometry;
}

describe("previewIdentity", () => {
  it("resolves face id for non-indexed triangles", () => {
    const geometry = nonIndexedGeometry();
    expect(resolveFaceId(geometry, 0)).toBe(0);
    expect(resolveFaceId(geometry, 1)).toBe(1);
    expect(resolveFaceId(geometry, 7)).toBeUndefined();
    expect(resolveFaceId(geometry, undefined)).toBeUndefined();
  });

  it("resolves face id for indexed triangles", () => {
    const geometry = new BufferGeometry();
    geometry.setAttribute("position", new Float32BufferAttribute([
      0, 0, 0, 1, 0, 0, 0, 1, 0, 1, 1, 0,
    ], 3));
    geometry.setAttribute("_FACEID", new Float32BufferAttribute([0, 0, 1, 1], 1));
    geometry.setIndex(new Uint16BufferAttribute([0, 1, 2, 2, 1, 3], 1));
    expect(faceVertexIndices(geometry, 1)).toEqual([2, 1, 3]);
    expect(resolveFaceId(geometry, 0)).toBe(0);
    expect(resolveFaceId(geometry, 1)).toBe(1);
  });

  it("collects triangle positions belonging to one face", () => {
    const geometry = nonIndexedGeometry();
    expect(collectFacePositions(geometry, 0)).toEqual([0, 0, 0, 1, 0, 0, 0, 1, 0]);
    expect(collectFacePositions(geometry, 1)).toEqual([0, 0, 1, 1, 0, 1, 0, 1, 1]);
    expect(collectFacePositions(geometry, 9)).toEqual([]);
  });

  it("accepts lowercased face id attribute from GLTFLoader", () => {
    const geometry = new BufferGeometry();
    geometry.setAttribute("position", new Float32BufferAttribute([0, 0, 0, 1, 0, 0, 0, 1, 0], 3));
    geometry.setAttribute("_faceid", new Float32BufferAttribute([3, 3, 3], 1));
    expect(resolveFaceId(geometry, 0)).toBe(3);
    expect(collectFacePositions(geometry, 3)).toEqual([0, 0, 0, 1, 0, 0, 0, 1, 0]);
  });

  it("returns empty positions without identity attributes", () => {
    const geometry = new BufferGeometry();
    geometry.setAttribute("position", new Float32BufferAttribute([0, 0, 0, 1, 0, 0, 0, 1, 0], 3));
    expect(resolveFaceId(geometry, 0)).toBeUndefined();
    expect(collectFacePositions(geometry, 0)).toEqual([]);
  });

  it("looks up mapping entries and labels surfaces", () => {
    const identity = {
      faces: [
        { faceIndex: 0, pid: "aa", feature: "凸台-拉伸1", surface: "plane", triangleCount: 12 },
        { faceIndex: 1, pid: "bb", feature: "凸台-拉伸1", surface: "cylinder", triangleCount: 24 },
      ],
    };
    expect(findFaceInfo(identity, 1)?.pid).toBe("bb");
    expect(findFaceInfo(identity, 5)).toBeUndefined();
    expect(findFaceInfo(null, 1)).toBeUndefined();
    expect(surfaceLabel("cylinder")).toBe("圆柱面");
    expect(surfaceLabel("custom")).toBe("custom");
    expect(surfaceLabel(undefined)).toBe("");
  });

  it("converts model points to front-view local millimeters", () => {
    expect(toFrontViewMm({ x: 0.03, y: 0.01 }, { x: 0, y: 0 })).toEqual({ xMm: 30, yMm: 10 });
    expect(toFrontViewMm({ x: 0.01, y: 0.02 }, { x: 0.05, y: 0.03 })).toEqual({
      xMm: expect.closeTo(-40, 6), yMm: expect.closeTo(-10, 6),
    });
  });

  it("extracts hole anchors and snaps section endpoints to hole centers", () => {
    const identity = {
      faces: [
        { faceIndex: 0, pid: "p", feature: "f", surface: "plane", triangleCount: 2 },
        { faceIndex: 1, pid: "c1", feature: "f", surface: "cylinder", triangleCount: 8, surfaceParams: [-0.03, 0.015, -0.006, 0, 0, 1, 0.004] },
        { faceIndex: 2, pid: "c2", feature: "f", surface: "cylinder", triangleCount: 8, surfaceParams: [0.03, -0.01, -0.006, 0, 0, 1, 0.002] },
      ],
    };
    const holes = holesFromIdentity(identity);
    expect(holes).toHaveLength(2);
    expect(holes[0].centerMm).toEqual([-30, 15, -6]);
    expect(snapToHoles({ xMm: -29, yMm: 15.5 }, holes)).toEqual({ xMm: -30, yMm: 15, snapped: true });
    expect(snapToHoles({ xMm: 10, yMm: 10 }, holes)).toEqual({ xMm: 10, yMm: 10, snapped: false });
    expect(snapToHoles({ xMm: 0, yMm: 0 }, [])).toEqual({ xMm: 0, yMm: 0, snapped: false });
  });

  it("builds DrawingSpec detail declarations from the drawn circle", () => {
    const detail = detailSpecFromCircle({ xMm: -30.04, yMm: 14.96 }, 6.2);
    expect(detail).toEqual({
      id: "D1", baseView: "front", label: "B",
      centerMmLocal: [-30.04, 14.96], radiusMm: 6.2, scale: "2:1",
    });
    expect(detailSpecFromCircle({ xMm: 0, yMm: 0 }, 0.2).radiusMm).toBe(1);
  });

  it("builds DrawingSpec section declarations from the drawn line", () => {
    const section = sectionSpecFromLine({ xMm: -29.8, yMm: 15.2 }, { xMm: 30.1, yMm: -10.4 });
    expect(section).toEqual({ id: "S1", baseView: "front", label: "A", lineMmLocal: [-29.8, 15.2, 30.1, -10.4] });
  });
});
