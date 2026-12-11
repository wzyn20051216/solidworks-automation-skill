import { WarningCircle } from "@phosphor-icons/react";
import { invoke } from "@tauri-apps/api/core";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { DxfViewport } from "./preview/DxfViewport";
import { ModelViewport } from "./preview/ModelViewport";
import { PreviewEvidencePanel } from "./preview/PreviewEvidencePanel";
import { PreviewInspector } from "./preview/PreviewInspector";
import { PreviewStatus } from "./preview/PreviewStatus";
import { PreviewToolbar } from "./preview/PreviewToolbar";
import type { PreviewActions, PreviewChangeImpact, PreviewIdentityMapping, PreviewLayer, PreviewManifest, PreviewMode, PreviewPhase, PreviewScene, PreviewSelection, PreviewStats } from "./preview/previewTypes";
import { detailSpecFromCircle, sectionSpecFromLine } from "./preview/previewIdentity";
import { fileName, mimeType, modeForPath, resolveSiblingPath } from "./preview/previewUtils";
import type { DetailDrawResult, SectionDrawResult } from "./preview/ModelViewport";

export type CadPreviewArtifact = {
  path?: string;
  kind?: string;
  exists?: boolean;
  previewManifest?: string;
  identityMapping?: string;
  changeImpact?: string;
  sourceArtifact?: string;
  sourceBackend?: string;
  fallback?: string;
  isDemo?: boolean;
  sha256?: string;
  previewScene?: PreviewScene;
};

type LoadedPreview = {
  url: string;
  path: string;
  mode: PreviewMode;
  manifest?: PreviewManifest | null;
  manifestPath?: string;
  identity?: PreviewIdentityMapping | null;
  impact?: PreviewChangeImpact | null;
  revoke?: () => void;
};

async function readIdentityMapping(path: string): Promise<PreviewIdentityMapping | null> {
  try {
    const parsed = JSON.parse(await readPreviewText(path)) as PreviewIdentityMapping;
    return Array.isArray(parsed?.faces) && parsed.faces.length ? parsed : null;
  } catch {
    return null;
  }
}

function siblingIdentityPath(glbPath: string, manifestPath?: string) {
  if (!/\.glb$/i.test(glbPath)) return "";
  const base = manifestPath && /\.json$/i.test(manifestPath) ? manifestPath : glbPath;
  return resolveSiblingPath(base, `${glbPath.slice(0, -4).split(/[\\/]/).pop()}.mapping.json`);
}

function isLocalRuntime() {
  return "__TAURI_INTERNALS__" in window;
}

async function readPreviewUrl(path: string) {
  if (/^(https?:|asset:|data:|blob:)/i.test(path) || path.startsWith("/") || !isLocalRuntime()) return { url: path, revoke: undefined };
  const payload = await invoke<ArrayBuffer | number[]>("read_preview_file", { path });
  const bytes = payload instanceof ArrayBuffer ? payload : new Uint8Array(payload);
  const objectUrl = URL.createObjectURL(new Blob([bytes], { type: mimeType(path) }));
  return { url: objectUrl, revoke: () => URL.revokeObjectURL(objectUrl) };
}

async function readPreviewText(path: string) {
  const { url, revoke } = await readPreviewUrl(path);
  try {
    const response = await fetch(url);
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    return await response.text();
  } finally {
    revoke?.();
  }
}

function manifestFromArtifact(artifact?: CadPreviewArtifact): PreviewManifest | null {
  if (!artifact) return null;
  return {
    previewVersion: "1.0",
    sourceArtifact: artifact.sourceArtifact || artifact.path,
    previewArtifact: artifact.path,
    identityMapping: artifact.identityMapping,
    fallbackImage: artifact.fallback,
    mode: artifact.isDemo ? "demo-showcase" : "delivery-preview",
    isDemo: artifact.isDemo,
    units: "mm",
    sha256: artifact.sha256,
    limitations: artifact.isDemo ? ["演示预览不能作为本轮交付证据"] : [],
  };
}

/** @brief CAD 交付预览调度层，统一模型、DXF、图片和预览清单。 */
export function CadPreview({ artifact, onRegenerate }: { artifact?: CadPreviewArtifact; onRegenerate?: () => void }) {
  const actionsRef = useRef<PreviewActions | null>(null);
  const dxfActionsRef = useRef<PreviewActions | null>(null);
  const modelActionsRef = useRef<PreviewActions | null>(null);
  const [loaded, setLoaded] = useState<LoadedPreview | null>(null);
  const [phase, setPhase] = useState<PreviewPhase>("等待文件");
  const [message, setMessage] = useState("选择 STL、GLB、GLTF、OBJ、DXF、预览清单或图片产物后显示预览");
  const [selection, setSelection] = useState<PreviewSelection | null>(null);
  const [stats, setStats] = useState<PreviewStats>({});
  const [layers, setLayers] = useState<PreviewLayer[]>([]);
  const [visibleLayers, setVisibleLayers] = useState<Set<string>>(new Set());
  const [projection, setProjection] = useState<"perspective" | "orthographic">("perspective");
  const [sectionActive, setSectionActive] = useState(false);
  const [sectionResult, setSectionResult] = useState<{ spec: ReturnType<typeof sectionSpecFromLine>; snappedStart: boolean; snappedEnd: boolean } | null>(null);
  const [detailActive, setDetailActive] = useState(false);
  const [detailResult, setDetailResult] = useState<{ spec: ReturnType<typeof detailSpecFromCircle>; snapped: boolean } | null>(null);
  const effectiveMode = loaded?.mode ?? modeForPath(artifact?.path);
  const ready = phase === "可交互";

  const handleSectionLine = useCallback((result: SectionDrawResult) => {
    setSectionResult({
      spec: sectionSpecFromLine(result.startMm, result.endMm),
      snappedStart: result.snappedStart,
      snappedEnd: result.snappedEnd,
    });
    setSectionActive(false);
  }, []);

  const handleDetailCircle = useCallback((result: DetailDrawResult) => {
    setDetailResult({
      spec: detailSpecFromCircle(result.centerMm, result.radiusMm),
      snapped: result.snapped,
    });
    setDetailActive(false);
  }, []);

  const setPreviewPhase = useCallback((next: string, detail = "") => {
    setPhase(next as PreviewPhase);
    setMessage(detail || next);
  }, []);

  useEffect(() => {
    let disposed = false;
    setLoaded(null);
    setSelection(null);
    setStats({});
    setLayers([]);
    setVisibleLayers(new Set());
    setSectionActive(false);
    setSectionResult(null);
    setDetailActive(false);
    setDetailResult(null);
    actionsRef.current = null;
    const sourcePath = artifact?.previewManifest || artifact?.path;
    if (!sourcePath || artifact?.exists === false) {
      setPreviewPhase("等待文件", artifact?.exists === false ? "文件缺失，不能预览。" : "等待选择产物。");
      return;
    }
    const load = async () => {
      try {
        if (artifact?.previewScene) {
          const objectUrl = URL.createObjectURL(new Blob([JSON.stringify(artifact.previewScene)], { type: "application/json" }));
          const manifest = manifestFromArtifact(artifact);
          if (!disposed) {
            setLoaded({
              url: objectUrl,
              path: artifact.path || "demo-showcase.scene.json",
              mode: "dxf",
              manifest,
              manifestPath: artifact.previewManifest,
              revoke: () => URL.revokeObjectURL(objectUrl),
            });
            setPreviewPhase("正在解码", "读取演示 PreviewScene");
          } else {
            URL.revokeObjectURL(objectUrl);
          }
          return;
        }
        setPreviewPhase("正在读取文件", fileName(sourcePath));
        let manifest = manifestFromArtifact(artifact);
        let displayPath = artifact?.path || sourcePath;
        if (artifact?.previewManifest || modeForPath(sourcePath) === "manifest") {
          const raw = await readPreviewText(sourcePath);
          manifest = { ...manifest, ...(JSON.parse(raw) as PreviewManifest) };
          displayPath = resolveSiblingPath(sourcePath, manifest.previewArtifact || manifest.fallbackImage || artifact?.path || sourcePath);
        }
        let mode = modeForPath(displayPath);
        if (mode === "unsupported" && manifest?.fallbackImage) {
          displayPath = resolveSiblingPath(sourcePath, manifest.fallbackImage);
          mode = modeForPath(displayPath);
        }
        let identityData: PreviewIdentityMapping | null = null;
        const explicitMapping = artifact?.identityMapping
          || (manifest?.identityMapping ? resolveSiblingPath(artifact?.previewManifest || sourcePath, manifest.identityMapping) : "");
        const mappingPath = explicitMapping || (isLocalRuntime() ? siblingIdentityPath(displayPath, artifact?.previewManifest) : "");
        if (mappingPath) identityData = await readIdentityMapping(mappingPath);
        let impactData: PreviewChangeImpact | null = null;
        if (artifact?.changeImpact) {
          try { impactData = JSON.parse(await readPreviewText(artifact.changeImpact)) as PreviewChangeImpact; } catch { impactData = null; }
        }
        const loadedUrl = await readPreviewUrl(displayPath);
        if (disposed) {
          loadedUrl.revoke?.();
          return;
        }
        setLoaded({ url: loadedUrl.url, path: displayPath, mode, manifest, manifestPath: sourcePath, identity: identityData, impact: impactData, revoke: loadedUrl.revoke });
        setPreviewPhase(mode === "image" ? "可交互" : "正在解码", mode === "image" ? "图像回退预览已就绪" : fileName(displayPath));
      } catch (error) {
        if (!disposed) setPreviewPhase("预览失败", (error as Error).message);
      }
    };
    void load();
    return () => { disposed = true; };
  }, [artifact, setPreviewPhase]);

  useEffect(() => () => loaded?.revoke?.(), [loaded]);

  const handleModelFailure = useCallback((reason: string) => {
    const fallback = loaded?.manifest?.fallbackImage;
    if (!fallback) {
      setPreviewPhase("预览失败", reason);
      return;
    }
    const fallbackPath = resolveSiblingPath(loaded.manifestPath || loaded.path, fallback);
    setPreviewPhase("正在读取文件", `${reason} 正在切换 PNG 回退。`);
    void readPreviewUrl(fallbackPath).then((fallbackUrl) => {
      setLoaded((current) => ({
        url: fallbackUrl.url,
        path: fallbackPath,
        mode: "image",
        manifest: current?.manifest,
        manifestPath: current?.manifestPath,
        revoke: fallbackUrl.revoke,
      }));
      setPreviewPhase("可交互", `${reason} 已显示 PNG 回退预览。`);
    }).catch((error: Error) => setPreviewPhase("预览失败", `${reason} PNG 回退失败: ${error.message}`));
  }, [loaded, setPreviewPhase]);

  useEffect(() => {
    const handler = (event: KeyboardEvent) => {
      if (!actionsRef.current) return;
      if (event.key === "f" || event.key === "F") actionsRef.current.fit();
      if (event.key === "Escape") actionsRef.current.clearSelection();
      const viewMap: Record<string, Parameters<PreviewActions["setStandardView"]>[0]> = { "1": "front", "2": "right", "3": "top", "4": "left", "5": "back", "6": "bottom" };
      if (viewMap[event.key]) actionsRef.current.setStandardView(viewMap[event.key]);
    };
    window.addEventListener("keydown", handler);
    return () => window.removeEventListener("keydown", handler);
  }, []);

  const manifest = loaded?.manifest;
  const layerNames = useMemo(() => new Set(layers.map((layer) => layer.name)), [layers]);
  useEffect(() => { setVisibleLayers(layerNames); }, [layerNames]);
  const activeActions = effectiveMode === "mesh" ? modelActionsRef.current : effectiveMode === "dxf" ? dxfActionsRef.current : null;
  actionsRef.current = activeActions;

  return (
    <section className="cad-preview mechanical-bench" aria-label="CAD 预览">
      <div className="cad-preview-heading">
        <div><span className="eyebrow">CAD INSPECTION BENCH</span><strong>{fileName(loaded?.path || artifact?.path)}</strong></div>
        <span className={`cad-preview-status ${phase === "可交互" ? "ready" : phase === "预览失败" ? "error" : "loading"}`}>{phase}</span>
      </div>
      <PreviewStatus phase={phase} message={message} manifest={manifest} />
      <div className="cad-preview-layout">
        <PreviewInspector
          artifactPath={loaded?.path || artifact?.path}
          manifest={manifest}
          stats={stats}
          selection={selection}
          layers={layers}
          visibleLayers={visibleLayers}
          onToggleLayer={(layer) => setVisibleLayers((current) => {
            const next = new Set(current);
            if (next.has(layer)) next.delete(layer); else next.add(layer);
            return next;
          })}
        />
        <div className="cad-preview-stage">
          {loaded?.mode === "mesh" ? (
            <ModelViewport ref={modelActionsRef} url={loaded.url} path={loaded.path} identity={loaded.identity ?? null}
              sectionActive={sectionActive} onSectionLine={handleSectionLine}
              detailActive={detailActive} onDetailCircle={handleDetailCircle}
              onPhase={setPreviewPhase} onSelection={setSelection} onStats={setStats} onProjection={setProjection} onFailure={handleModelFailure} />
          ) : loaded?.mode === "dxf" ? (
            <DxfViewport ref={dxfActionsRef} url={loaded.url} visibleLayers={visibleLayers} onLayers={setLayers} onStats={setStats} onPhase={setPreviewPhase} onSelection={setSelection} />
          ) : loaded?.mode === "image" ? (
            <img src={loaded.url} alt={fileName(loaded.path)} />
          ) : (
            <div className="cad-preview-empty"><WarningCircle size={22} /><span>{message}</span></div>
          )}
          {phase === "预览失败" ? <div className="cad-preview-error">{message}</div> : null}
        </div>
        <PreviewEvidencePanel manifest={manifest} selection={selection} />
      </div>
      {loaded?.impact?.status === "changed" ? (
        <div style={{ display: "flex", gap: 16, alignItems: "flex-start", margin: "8px 0", padding: "10px 12px", background: "#fdf3f0", border: "1px solid #e3b3a6", borderRadius: 10 }}>
          <div style={{ minWidth: 150 }}>
            <strong style={{ fontSize: 12, color: "#a33b22" }}>变更影响 · 需复核</strong>
            <div style={{ fontSize: 11, opacity: 0.75, marginTop: 4 }}>
              {(loaded.impact.reasons ?? []).map((reason) => reason.message || reason.code).join("；") || "检测到模型变化"}
            </div>
            {loaded.impact.manualReviewRequired ? <div style={{ fontSize: 11, marginTop: 4, color: "#a33b22" }}>重新生成后必须逐项复核</div> : null}
          </div>
          <div style={{ flex: 1, display: "grid", gap: 4, fontSize: 12 }}>
            {(loaded.impact.holes ?? []).map((hole) => (
              <div key={hole.pid}>
                孔 · {hole.feature || "未知特征"}: Ø{hole.beforeRadiusMm != null ? hole.beforeRadiusMm * 2 : "?"} → Ø{hole.afterRadiusMm != null ? hole.afterRadiusMm * 2 : "?"}
                {hole.moved ? " · 位置变化" : ""}{hole.radiusChanged ? " · 直径变化" : ""}
              </div>
            ))}
            {(loaded.impact.affectedViews ?? []).length ? (
              <div style={{ opacity: 0.8 }}>受影响视图: {loaded.impact.affectedViews!.join("、")}</div>
            ) : null}
            {(loaded.impact.affectedOutputs ?? []).length ? (
              <div style={{ opacity: 0.8 }}>待更新交付物: {loaded.impact.affectedOutputs!.map((item) => item.path?.split(/[\\/]/).pop()).filter(Boolean).join("、")}</div>
            ) : null}
          </div>
          {onRegenerate ? <button type="button" onClick={onRegenerate} style={{ whiteSpace: "nowrap" }}>重新生成受影响项</button> : null}
        </div>
      ) : null}
      {sectionResult ? (
        <div style={{ display: "flex", gap: 12, alignItems: "flex-start", margin: "8px 0", padding: "10px 12px", background: "#fff7ef", border: "1px solid #e8c9a8", borderRadius: 10 }}>
          <div style={{ flex: 1 }}>
            <strong style={{ fontSize: 12 }}>剖切线（视图局部坐标 mm）</strong>
            <div style={{ fontFamily: "var(--mono, monospace)", fontSize: 12, marginTop: 4 }}>
              [{sectionResult.spec.lineMmLocal.join(", ")}]{sectionResult.snappedStart || sectionResult.snappedEnd ? " · 已吸附孔心" : ""}
            </div>
            <div style={{ fontFamily: "var(--mono, monospace)", fontSize: 11, marginTop: 4, opacity: 0.75 }}>
              {JSON.stringify({ sections: [sectionResult.spec] })}
            </div>
          </div>
          <div style={{ display: "flex", gap: 6 }}>
            <button type="button" onClick={() => {
              const text = JSON.stringify({ sections: [sectionResult.spec] }, null, 2);
              void navigator.clipboard?.writeText(text);
            }}>复制片段</button>
            <button type="button" onClick={() => setSectionResult(null)}>关闭</button>
          </div>
        </div>
      ) : null}
      {detailResult ? (
        <div style={{ display: "flex", gap: 12, alignItems: "flex-start", margin: "8px 0", padding: "10px 12px", background: "#eef3fd", border: "1px solid #b9c9ea", borderRadius: 10 }}>
          <div style={{ flex: 1 }}>
            <strong style={{ fontSize: 12 }}>局部放大（视图局部坐标 mm）</strong>
            <div style={{ fontFamily: "var(--mono, monospace)", fontSize: 12, marginTop: 4 }}>
              圆心 [{detailResult.spec.centerMmLocal.join(", ")}] · 半径 {detailResult.spec.radiusMm} mm{detailResult.snapped ? " · 已吸附孔心" : ""}
            </div>
            <div style={{ fontFamily: "var(--mono, monospace)", fontSize: 11, marginTop: 4, opacity: 0.75 }}>
              {JSON.stringify({ details: [detailResult.spec] })}
            </div>
          </div>
          <div style={{ display: "flex", gap: 6 }}>
            <button type="button" onClick={() => {
              const text = JSON.stringify({ details: [detailResult.spec] }, null, 2);
              void navigator.clipboard?.writeText(text);
            }}>复制片段</button>
            <button type="button" onClick={() => setDetailResult(null)}>关闭</button>
          </div>
        </div>
      ) : null}
      <PreviewToolbar ready={ready} mode={effectiveMode} projection={projection} actions={activeActions}
        section={{ active: sectionActive, onToggle: () => {
          const next = !sectionActive;
          setSectionActive(next);
          if (next) { setDetailActive(false); activeActions?.setStandardView("front"); }
        } }}
        detail={{ active: detailActive, onToggle: () => {
          const next = !detailActive;
          setDetailActive(next);
          if (next) { setSectionActive(false); activeActions?.setStandardView("front"); }
        } }} />
    </section>
  );
}
