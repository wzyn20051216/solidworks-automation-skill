import type { BufferGeometry } from "three";
import type { PreviewIdentityFace, PreviewIdentityMapping } from "./previewTypes";

export const SURFACE_LABELS: Record<string, string> = {
  plane: "平面", cylinder: "圆柱面", cone: "圆锥面", sphere: "球面", torus: "圆环面",
  other: "曲面", unknown: "未知面",
};

export function surfaceLabel(surface?: string) {
  return surface ? SURFACE_LABELS[surface] ?? surface : "";
}

export function faceVertexIndices(geometry: BufferGeometry, triangleIndex: number): [number, number, number] {
  const index = geometry.getIndex();
  if (index) return [index.getX(triangleIndex * 3), index.getX(triangleIndex * 3 + 1), index.getX(triangleIndex * 3 + 2)];
  return [triangleIndex * 3, triangleIndex * 3 + 1, triangleIndex * 3 + 2];
}

/** @brief GLTFLoader 会把自定义属性名小写化（_FACEID → _faceid），两种都接受。 */
function faceIdAttribute(geometry: BufferGeometry) {
  return geometry.getAttribute("_FACEID") ?? geometry.getAttribute("_faceid");
}

/** @brief 从拾取三角形读取 `_FACEID` 顶点属性（sw_identity GLB 约定）。 */
export function resolveFaceId(geometry: BufferGeometry, triangleIndex?: number | null): number | undefined {
  if (triangleIndex == null) return undefined;
  const attribute = faceIdAttribute(geometry);
  if (!attribute || triangleIndex * 3 >= attribute.count) return undefined;
  return Math.round(attribute.getX(faceVertexIndices(geometry, triangleIndex)[0]));
}

/** @brief 收集某个面全部三角形的位置数据，用于面高亮叠加层。 */
export function collectFacePositions(geometry: BufferGeometry, faceId: number): number[] {
  const faceIdAttr = faceIdAttribute(geometry);
  const positionAttr = geometry.getAttribute("position");
  if (!faceIdAttr || !positionAttr) return [];
  const positions: number[] = [];
  const triangleCount = Math.floor((geometry.getIndex()?.count ?? positionAttr.count) / 3);
  for (let triangle = 0; triangle < triangleCount; triangle += 1) {
    const vertices = faceVertexIndices(geometry, triangle);
    if (Math.round(faceIdAttr.getX(vertices[0])) !== faceId) continue;
    for (const vertex of vertices) positions.push(positionAttr.getX(vertex), positionAttr.getY(vertex), positionAttr.getZ(vertex));
  }
  return positions;
}

export function findFaceInfo(identity: PreviewIdentityMapping | null | undefined, faceId?: number): PreviewIdentityFace | undefined {
  if (!identity || faceId == null) return undefined;
  return identity.faces.find((face) => face.faceIndex === faceId);
}
