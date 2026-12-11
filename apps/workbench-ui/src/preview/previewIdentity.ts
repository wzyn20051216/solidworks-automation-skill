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

export type SectionPointMm = { xMm: number; yMm: number };

/** @brief 把前视图平面上的模型点换算为图纸视图局部坐标（原点=视图中心，Y 向上）。 */
export function toFrontViewMm(point: { x: number; y: number }, center: { x: number; y: number }): SectionPointMm {
  return { xMm: (point.x - center.x) * 1000, yMm: (point.y - center.y) * 1000 };
}

export type HoleAnchor = { centerMm: [number, number, number]; radiusMm: number };

export function holesFromIdentity(identity: PreviewIdentityMapping | null | undefined): HoleAnchor[] {
  if (!identity) return [];
  return identity.faces
    .filter((face) => face.surface === "cylinder" && face.surfaceParams && face.surfaceParams.length >= 7)
    .map((face) => ({
      centerMm: [face.surfaceParams![0] * 1000, face.surfaceParams![1] * 1000, face.surfaceParams![2] * 1000] as [number, number, number],
      radiusMm: face.surfaceParams![6] * 1000,
    }));
}

/** @brief 端点吸附到孔心：距孔轴 2mm 内取最近孔心，否则保持原值。 */
export function snapToHoles(point: SectionPointMm, holes: HoleAnchor[], toleranceMm = 2): SectionPointMm & { snapped: boolean } {
  let best: HoleAnchor | null = null;
  let bestDistance = toleranceMm;
  for (const hole of holes) {
    const dx = point.xMm - hole.centerMm[0];
    const dy = point.yMm - hole.centerMm[1];
    const distance = Math.hypot(dx, dy);
    if (distance <= bestDistance) {
      best = hole;
      bestDistance = distance;
    }
  }
  if (!best) return { ...point, snapped: false };
  return { xMm: best.centerMm[0], yMm: best.centerMm[1], snapped: true };
}

/** @brief 生成可并入 DrawingSpec 的局部放大声明（centerMmLocal = 视图局部坐标，毫米）。 */
export function detailSpecFromCircle(
  center: SectionPointMm,
  radiusMm: number,
  options: { id?: string; label?: string; baseView?: string; scale?: string } = {},
) {
  return {
    id: options.id ?? "D1",
    baseView: options.baseView ?? "front",
    label: options.label ?? "B",
    centerMmLocal: [Number(center.xMm.toFixed(3)), Number(center.yMm.toFixed(3))],
    radiusMm: Number(Math.max(1, radiusMm).toFixed(3)),
    scale: options.scale ?? "2:1",
  };
}

/** @brief 生成可并入 DrawingSpec 的剖视声明（lineMmLocal = 视图局部坐标，毫米）。 */
export function sectionSpecFromLine(start: SectionPointMm, end: SectionPointMm, options: { id?: string; label?: string; baseView?: string } = {}) {
  return {
    id: options.id ?? "S1",
    baseView: options.baseView ?? "front",
    label: options.label ?? "A",
    lineMmLocal: [
      Number(start.xMm.toFixed(3)),
      Number(start.yMm.toFixed(3)),
      Number(end.xMm.toFixed(3)),
      Number(end.yMm.toFixed(3)),
    ],
  };
}
