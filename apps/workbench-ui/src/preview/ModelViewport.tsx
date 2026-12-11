import { forwardRef, useEffect, useImperativeHandle, useRef } from "react";
import { collectFacePositions, findFaceInfo, holesFromIdentity, resolveFaceId, snapToHoles, surfaceLabel, type SectionPointMm } from "./previewIdentity";
import type { PreviewActions, PreviewIdentityMapping, PreviewSelection, PreviewStats } from "./previewTypes";
import { extensionOf, hasWebGlSupport } from "./previewUtils";

type StandardView = "iso" | "front" | "back" | "left" | "right" | "top" | "bottom";

export type SectionDrawResult = {
  startMm: SectionPointMm;
  endMm: SectionPointMm;
  snappedStart: boolean;
  snappedEnd: boolean;
};

export type DetailDrawResult = {
  centerMm: SectionPointMm;
  radiusMm: number;
  snapped: boolean;
};

type ModelViewportProps = {
  url: string;
  path?: string;
  identity?: PreviewIdentityMapping | null;
  sectionActive?: boolean;
  onSectionLine?: (result: SectionDrawResult) => void;
  detailActive?: boolean;
  onDetailCircle?: (result: DetailDrawResult) => void;
  onPhase: (phase: string, message?: string) => void;
  onSelection: (selection: PreviewSelection | null) => void;
  onStats: (stats: PreviewStats) => void;
  onProjection: (projection: "perspective" | "orthographic") => void;
  onFailure: (reason: string) => void;
};

function boundsLabel(size: { x: number; y: number; z: number }) {
  return `${size.x.toFixed(1)} × ${size.y.toFixed(1)} × ${size.z.toFixed(1)}`;
}

/** @brief Three.js 网格视口，采用按需渲染避免预览空转。 */
export const ModelViewport = forwardRef<PreviewActions, ModelViewportProps>(function ModelViewport({ url, path, identity, sectionActive, onSectionLine, detailActive, onDetailCircle, onPhase, onSelection, onStats, onProjection, onFailure }, ref) {
  const hostRef = useRef<HTMLDivElement>(null);
  const actionsRef = useRef<PreviewActions | null>(null);
  const identityRef = useRef<PreviewIdentityMapping | null>(null);
  const sectionActiveRef = useRef(false);
  const onSectionLineRef = useRef<((result: SectionDrawResult) => void) | undefined>(undefined);
  const detailActiveRef = useRef(false);
  const onDetailCircleRef = useRef<((result: DetailDrawResult) => void) | undefined>(undefined);
  const rendererRef = useRef<import("three").WebGLRenderer | null>(null);
  const controlsRef = useRef<import("three/examples/jsm/controls/OrbitControls.js").OrbitControls | null>(null);

  useImperativeHandle(ref, () => ({
    zoom: (direction) => actionsRef.current?.zoom(direction),
    fit: () => actionsRef.current?.fit(),
    reset: () => actionsRef.current?.reset(),
    setStandardView: (view) => actionsRef.current?.setStandardView(view),
    clearSelection: () => actionsRef.current?.clearSelection(),
    toggleProjection: () => actionsRef.current?.toggleProjection?.(),
  }), []);

  useEffect(() => {
    identityRef.current = identity ?? null;
  }, [identity]);

  useEffect(() => {
    sectionActiveRef.current = Boolean(sectionActive);
    detailActiveRef.current = Boolean(detailActive);
    onSectionLineRef.current = onSectionLine;
    onDetailCircleRef.current = onDetailCircle;
    if (controlsRef.current) controlsRef.current.enabled = !sectionActive && !detailActive;
    if (rendererRef.current) rendererRef.current.domElement.style.cursor = sectionActive || detailActive ? "crosshair" : "";
  }, [sectionActive, onSectionLine, detailActive, onDetailCircle]);

  useEffect(() => {
    const host = hostRef.current;
    if (!host) return;
    let disposed = false;
    let renderer: import("three").WebGLRenderer | undefined;
    let resizeObserver: ResizeObserver | undefined;
    let controls: import("three/examples/jsm/controls/OrbitControls.js").OrbitControls | undefined;
    let loadedObject: import("three").Object3D | undefined;
    let selectionHelper: import("three").BoxHelper | undefined;
    let faceOverlay: import("three").Mesh | undefined;
    let sectionLineObj: import("three").Line | undefined;
    let removeSectionListeners: (() => void) | undefined;
    let detailCircleObj: import("three").LineLoop | undefined;
    let removeDetailListeners: (() => void) | undefined;
    let suppressClick = false;
    let cleanupMaterials: Array<() => void> = [];
    actionsRef.current = null;
    host.replaceChildren();
    onSelection(null);
    onPhase("正在检查", "检查 WebGL 能力");
    if (!hasWebGlSupport()) {
      const reason = "当前环境不支持 WebGL。";
      onFailure(reason);
      return;
    }
    onPhase("正在解码", "加载 Three.js 与模型解析器");
    import("three").then(async (THREE) => {
      const [{ OrbitControls }, { STLLoader }, { GLTFLoader }, { OBJLoader }] = await Promise.all([
        import("three/examples/jsm/controls/OrbitControls.js"),
        import("three/examples/jsm/loaders/STLLoader.js"),
        import("three/examples/jsm/loaders/GLTFLoader.js"),
        import("three/examples/jsm/loaders/OBJLoader.js"),
      ]);
      if (disposed) return;
      onPhase("正在建立场景", "构建机械检视台场景");
      const scene = new THREE.Scene();
      scene.background = new THREE.Color("#f8faf7");
      const perspective = new THREE.PerspectiveCamera(38, host.clientWidth / Math.max(1, host.clientHeight), 0.01, 100000);
      const orthographic = new THREE.OrthographicCamera(-1, 1, 1, -1, 0.01, 100000);
      let camera: import("three").PerspectiveCamera | import("three").OrthographicCamera = perspective;
      let projection: "perspective" | "orthographic" = "perspective";
      renderer = new THREE.WebGLRenderer({ antialias: true, alpha: false, powerPreference: "high-performance" });
      renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
      renderer.setSize(host.clientWidth, host.clientHeight);
      rendererRef.current = renderer;
      host.replaceChildren(renderer.domElement);
      scene.add(new THREE.HemisphereLight(0xffffff, 0x7f8f8b, 2.2));
      const keyLight = new THREE.DirectionalLight(0xffffff, 2.4); keyLight.position.set(4, 5, 6); scene.add(keyLight);
      scene.add(new THREE.GridHelper(5, 10, 0xc8d7d1, 0xe4ece7));
      scene.add(new THREE.AxesHelper(1.2));
      controls = new OrbitControls(camera, renderer.domElement);
      controls.enableDamping = false;
      controls.enablePan = true;
      controls.enabled = !sectionActiveRef.current;
      controlsRef.current = controls;
      const render = () => renderer?.render(scene, camera);
      controls.addEventListener("change", render);
      resizeObserver = new ResizeObserver(() => {
        if (!renderer || host.clientWidth <= 0 || host.clientHeight <= 0) return;
        perspective.aspect = host.clientWidth / host.clientHeight;
        perspective.updateProjectionMatrix();
        const aspect = host.clientWidth / Math.max(1, host.clientHeight);
        const span = Math.max(1, controls?.target.length() || 1);
        orthographic.left = -span * aspect;
        orthographic.right = span * aspect;
        orthographic.top = span;
        orthographic.bottom = -span;
        orthographic.updateProjectionMatrix();
        renderer.setSize(host.clientWidth, host.clientHeight);
        render();
      });
      resizeObserver.observe(host);
      const extension = extensionOf(path);
      let object: import("three").Object3D;
      if (extension === "stl") {
        const geometry = await new STLLoader().loadAsync(url);
        geometry.computeVertexNormals();
        object = new THREE.Mesh(geometry, new THREE.MeshStandardMaterial({ color: 0x3d8175, metalness: 0.16, roughness: 0.52 }));
      } else if (extension === "obj") object = await new OBJLoader().loadAsync(url);
      else object = (await new GLTFLoader().loadAsync(url)).scene;
      if (disposed) {
        object.traverse((child) => {
          const mesh = child as import("three").Mesh;
          mesh.geometry?.dispose();
          const materials = Array.isArray(mesh.material) ? mesh.material : mesh.material ? [mesh.material] : [];
          materials.forEach((material) => material.dispose());
        });
        return;
      }
      let meshCount = 0;
      object.traverse((child) => {
        const mesh = child as import("three").Mesh;
        if (mesh.isMesh) {
          meshCount += 1;
          mesh.name = mesh.name || `Mesh ${meshCount}`;
          if (!mesh.material) mesh.material = new THREE.MeshStandardMaterial({ color: 0x3d8175, metalness: 0.1, roughness: 0.55 });
        }
      });
      const box = new THREE.Box3().setFromObject(object);
      const center = box.getCenter(new THREE.Vector3());
      const size = box.getSize(new THREE.Vector3());
      const radius = Math.max(size.x, size.y, size.z, 0.01);
      object.position.sub(center);
      scene.add(object);
      loadedObject = object;
      const setCameraPosition = (view: StandardView) => {
        const distance = radius * 2.35;
        const vectors: Record<StandardView, [number, number, number]> = {
          iso: [distance, distance * 0.72, distance], front: [0, 0, distance], back: [0, 0, -distance], left: [-distance, 0, 0], right: [distance, 0, 0], top: [0, distance, 0], bottom: [0, -distance, 0],
        };
        camera.position.set(...vectors[view]);
        camera.near = Math.max(radius / 1000, 0.001); camera.far = radius * 200; camera.updateProjectionMatrix();
        controls?.target.set(0, 0, 0); controls?.update(); render();
      };
      const fit = () => setCameraPosition("iso");
      const clearHighlight = () => {
        selectionHelper?.removeFromParent(); selectionHelper = undefined;
        if (faceOverlay) {
          faceOverlay.removeFromParent();
          faceOverlay.geometry.dispose();
          (faceOverlay.material as import("three").Material).dispose();
          faceOverlay = undefined;
        }
      };
      const reset = () => { clearHighlight(); onSelection(null); fit(); };
      const clearSelection = () => { clearHighlight(); onSelection(null); render(); };
      const updateOrthographic = () => {
        const aspect = host.clientWidth / Math.max(1, host.clientHeight);
        orthographic.left = -radius * 1.35 * aspect;
        orthographic.right = radius * 1.35 * aspect;
        orthographic.top = radius * 1.35;
        orthographic.bottom = -radius * 1.35;
        orthographic.position.copy(perspective.position);
        orthographic.near = perspective.near;
        orthographic.far = perspective.far;
        orthographic.updateProjectionMatrix();
      };
      actionsRef.current = {
        zoom: (direction) => { camera.position.multiplyScalar(direction > 0 ? 0.84 : 1.18); controls?.update(); render(); },
        fit,
        reset,
        setStandardView: setCameraPosition,
        clearSelection,
        toggleProjection: () => {
          if (projection === "perspective") {
            updateOrthographic();
            camera = orthographic;
            projection = "orthographic";
          } else {
            perspective.position.copy(orthographic.position);
            camera = perspective;
            projection = "perspective";
          }
          controls?.dispose();
          controls = new OrbitControls(camera, renderer!.domElement);
          controls.enableDamping = false;
          controls.enabled = !sectionActiveRef.current;
          controlsRef.current = controls;
          controls.addEventListener("change", render);
          controls.target.set(0, 0, 0); controls.update();
          onProjection(projection); render();
        },
      };
      renderer.domElement.addEventListener("click", (event) => {
        if (suppressClick) { suppressClick = false; return; }
        const rect = renderer!.domElement.getBoundingClientRect();
        const pointer = new THREE.Vector2(((event.clientX - rect.left) / rect.width) * 2 - 1, -((event.clientY - rect.top) / rect.height) * 2 + 1);
        const raycaster = new THREE.Raycaster();
        raycaster.setFromCamera(pointer, camera);
        const hit = raycaster.intersectObjects([object], true)[0];
        clearHighlight();
        if (!hit) { onSelection(null); render(); return; }
        const mesh = hit.object as import("three").Mesh;
        const geometry = mesh.geometry as import("three").BufferGeometry;
        const faceId = resolveFaceId(geometry, hit.faceIndex);
        const faceInfo = findFaceInfo(identityRef.current, faceId);
        if (faceId != null) {
          const positions = collectFacePositions(geometry, faceId);
          if (positions.length) {
            const overlayGeometry = new THREE.BufferGeometry();
            overlayGeometry.setAttribute("position", new THREE.Float32BufferAttribute(positions, 3));
            const overlay = new THREE.Mesh(overlayGeometry, new THREE.MeshBasicMaterial({
              color: 0xd66b1f, transparent: true, opacity: 0.55, side: THREE.DoubleSide, depthWrite: false,
            }));
            overlay.renderOrder = 10;
            mesh.add(overlay);
            faceOverlay = overlay;
          }
        } else {
          selectionHelper = new THREE.BoxHelper(mesh, 0xd66b1f); scene.add(selectionHelper);
        }
        onSelection({
          id: `${mesh.uuid}:${faceId ?? "mesh"}`,
          name: faceInfo?.feature || mesh.name || "Mesh",
          type: faceInfo ? `面 · ${surfaceLabel(faceInfo.surface)}` : "mesh",
          faceId,
          feature: faceInfo?.feature,
          surface: faceInfo?.surface,
          pid: faceInfo?.pid,
          component: faceInfo?.component,
        });
        render();
      });
      renderer.domElement.addEventListener("dblclick", () => actionsRef.current?.fit());

      const sectionPlane = new THREE.Plane(new THREE.Vector3(0, 0, 1), 0);
      let dragStart: import("three").Vector3 | null = null;
      let dragging = false;
      const pointerToPlane = (event: PointerEvent) => {
        const rect = renderer!.domElement.getBoundingClientRect();
        const pointer = new THREE.Vector2(((event.clientX - rect.left) / rect.width) * 2 - 1, -((event.clientY - rect.top) / rect.height) * 2 + 1);
        const raycaster = new THREE.Raycaster();
        raycaster.setFromCamera(pointer, camera);
        const target = new THREE.Vector3();
        return raycaster.ray.intersectPlane(sectionPlane, target) ? target : null;
      };
      const setSectionLine = (a: import("three").Vector3, b: import("three").Vector3) => {
        const geometry = new THREE.BufferGeometry().setFromPoints([a, b]);
        if (sectionLineObj) {
          sectionLineObj.geometry.dispose();
          sectionLineObj.geometry = geometry;
        } else {
          sectionLineObj = new THREE.Line(geometry, new THREE.LineBasicMaterial({ color: 0xd66b1f, depthTest: false }));
          sectionLineObj.renderOrder = 20;
          scene.add(sectionLineObj);
        }
        render();
      };
      const onSectionPointerDown = (event: PointerEvent) => {
        if (!sectionActiveRef.current || event.button !== 0) return;
        const point = pointerToPlane(event);
        if (!point) return;
        event.stopPropagation();
        event.preventDefault();
        dragging = true;
        suppressClick = true;
        dragStart = point.clone();
        setSectionLine(dragStart, point);
      };
      const onSectionPointerMove = (event: PointerEvent) => {
        if (!dragging || !dragStart) return;
        const point = pointerToPlane(event);
        if (point) setSectionLine(dragStart, point);
      };
      const onSectionPointerUp = (event: PointerEvent) => {
        if (!dragging || !dragStart) return;
        dragging = false;
        const point = pointerToPlane(event) ?? dragStart;
        const holes = holesFromIdentity(identityRef.current);
        const snappedStart = snapToHoles({ xMm: dragStart.x * 1000, yMm: dragStart.y * 1000 }, holes);
        const snappedEnd = snapToHoles({ xMm: point.x * 1000, yMm: point.y * 1000 }, holes);
        setSectionLine(
          new THREE.Vector3(snappedStart.xMm / 1000, snappedStart.yMm / 1000, 0),
          new THREE.Vector3(snappedEnd.xMm / 1000, snappedEnd.yMm / 1000, 0),
        );
        onSectionLineRef.current?.({
          startMm: { xMm: snappedStart.xMm, yMm: snappedStart.yMm },
          endMm: { xMm: snappedEnd.xMm, yMm: snappedEnd.yMm },
          snappedStart: snappedStart.snapped,
          snappedEnd: snappedEnd.snapped,
        });
        dragStart = null;
        render();
      };
      renderer.domElement.addEventListener("pointerdown", onSectionPointerDown, true);
      renderer.domElement.addEventListener("pointermove", onSectionPointerMove);
      window.addEventListener("pointerup", onSectionPointerUp);
      removeSectionListeners = () => {
        renderer?.domElement.removeEventListener("pointerdown", onSectionPointerDown, true);
        renderer?.domElement.removeEventListener("pointermove", onSectionPointerMove);
        window.removeEventListener("pointerup", onSectionPointerUp);
      };

      let detailCenter: import("three").Vector3 | null = null;
      let draggingDetail = false;
      const setDetailCircle = (center: import("three").Vector3, radiusWorld: number) => {
        const radius = Math.max(radiusWorld, 0.0005);
        const points: import("three").Vector3[] = [];
        for (let step = 0; step < 64; step += 1) {
          const angle = (step / 64) * Math.PI * 2;
          points.push(new THREE.Vector3(
            center.x + Math.cos(angle) * radius,
            center.y + Math.sin(angle) * radius,
            0,
          ));
        }
        const geometry = new THREE.BufferGeometry().setFromPoints(points);
        if (detailCircleObj) {
          detailCircleObj.geometry.dispose();
          detailCircleObj.geometry = geometry;
        } else {
          detailCircleObj = new THREE.LineLoop(geometry, new THREE.LineBasicMaterial({ color: 0x2f6fd6, depthTest: false }));
          detailCircleObj.renderOrder = 20;
          scene.add(detailCircleObj);
        }
        render();
      };
      const onDetailPointerDown = (event: PointerEvent) => {
        if (!detailActiveRef.current || event.button !== 0) return;
        const point = pointerToPlane(event);
        if (!point) return;
        event.stopPropagation();
        event.preventDefault();
        draggingDetail = true;
        suppressClick = true;
        detailCenter = point.clone();
        setDetailCircle(detailCenter, 0.001);
      };
      const onDetailPointerMove = (event: PointerEvent) => {
        if (!draggingDetail || !detailCenter) return;
        const point = pointerToPlane(event);
        if (point) setDetailCircle(detailCenter, detailCenter.distanceTo(point));
      };
      const onDetailPointerUp = (event: PointerEvent) => {
        if (!draggingDetail || !detailCenter) return;
        draggingDetail = false;
        const point = pointerToPlane(event) ?? detailCenter;
        const radiusMmRaw = detailCenter.distanceTo(point) * 1000;
        const holes = holesFromIdentity(identityRef.current);
        const snapped = snapToHoles({ xMm: detailCenter.x * 1000, yMm: detailCenter.y * 1000 }, holes);
        const radiusMm = Math.max(1, radiusMmRaw);
        setDetailCircle(new THREE.Vector3(snapped.xMm / 1000, snapped.yMm / 1000, 0), radiusMm / 1000);
        onDetailCircleRef.current?.({
          centerMm: { xMm: snapped.xMm, yMm: snapped.yMm },
          radiusMm,
          snapped: snapped.snapped,
        });
        detailCenter = null;
        render();
      };
      renderer.domElement.addEventListener("pointerdown", onDetailPointerDown, true);
      renderer.domElement.addEventListener("pointermove", onDetailPointerMove);
      window.addEventListener("pointerup", onDetailPointerUp);
      removeDetailListeners = () => {
        renderer?.domElement.removeEventListener("pointerdown", onDetailPointerDown, true);
        renderer?.domElement.removeEventListener("pointermove", onDetailPointerMove);
        window.removeEventListener("pointerup", onDetailPointerUp);
      };
      fit();
      controls.saveState();
      onStats({ meshCount, boundsLabel: boundsLabel(size), units: "mm" });
      onProjection(projection);
      onPhase("可交互", `${meshCount} 个网格 · 按需渲染`);
      render();
    }).catch((error: Error) => {
      if (!disposed) onFailure(`模型读取失败: ${error.message}`);
    });
    return () => {
      disposed = true;
      actionsRef.current = null;
      controlsRef.current = null;
      rendererRef.current = null;
      removeSectionListeners?.();
      removeDetailListeners?.();
      if (sectionLineObj) {
        sectionLineObj.removeFromParent();
        sectionLineObj.geometry.dispose();
        (sectionLineObj.material as import("three").Material).dispose();
        sectionLineObj = undefined;
      }
      if (detailCircleObj) {
        detailCircleObj.removeFromParent();
        detailCircleObj.geometry.dispose();
        (detailCircleObj.material as import("three").Material).dispose();
        detailCircleObj = undefined;
      }
      resizeObserver?.disconnect();
      controls?.dispose();
      selectionHelper?.removeFromParent();
      if (faceOverlay) {
        faceOverlay.removeFromParent();
        faceOverlay.geometry.dispose();
        (faceOverlay.material as import("three").Material).dispose();
        faceOverlay = undefined;
      }
      loadedObject?.traverse((child) => {
        const mesh = child as import("three").Mesh;
        mesh.geometry?.dispose();
        const materials = Array.isArray(mesh.material) ? mesh.material : mesh.material ? [mesh.material] : [];
        cleanupMaterials.push(...materials.map((material) => () => material.dispose()));
      });
      cleanupMaterials.forEach((cleanup) => cleanup());
      renderer?.dispose();
      host.replaceChildren();
    };
  }, [onFailure, onPhase, onProjection, onSelection, onStats, path, url]);

  return <div ref={hostRef} className="cad-preview-canvas" onContextMenu={(event) => event.preventDefault()} />;
});
