import { describe, expect, it } from "vitest";
import { BufferGeometry, Float32BufferAttribute, Uint16BufferAttribute } from "three";
import { collectFacePositions, faceVertexIndices, findFaceInfo, resolveFaceId, surfaceLabel } from "./previewIdentity";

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
});
