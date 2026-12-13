import { ArrowClockwise, ArrowsOut, CubeFocus, Eye, Minus, Plus, Selection, Stack, X } from "@phosphor-icons/react";
import type { PreviewActions, PreviewMode } from "./previewTypes";

type PreviewToolbarProps = {
  ready: boolean;
  mode: PreviewMode;
  projection: "perspective" | "orthographic";
  actions?: PreviewActions | null;
  section?: { active: boolean; onToggle: () => void };
  detail?: { active: boolean; onToggle: () => void };
};

/** @brief CAD 视口的紧凑图标工具栏。 */
export function PreviewToolbar({ ready, mode, projection, actions, section, detail }: PreviewToolbarProps) {
  const disabled = !ready || !actions;
  return (
    <div className="cad-preview-tools mechanical">
      <button type="button" title="缩小预览" aria-label="缩小预览" disabled={disabled} onClick={() => actions?.zoom(-1)}><Minus size={16} /></button>
      <button type="button" title="放大预览" aria-label="放大预览" disabled={disabled} onClick={() => actions?.zoom(1)}><Plus size={16} /></button>
      <button type="button" title="适配视图 (F)" aria-label="适配视图" disabled={disabled} onClick={() => actions?.fit()}><ArrowsOut size={16} /></button>
      <button type="button" title="重置视图" aria-label="重置视图" disabled={disabled} onClick={() => actions?.reset()}><ArrowClockwise size={16} /></button>
      <button type="button" title="清除选择 (Esc)" aria-label="清除选择" disabled={disabled} onClick={() => actions?.clearSelection()}><X size={16} /></button>
      {section && mode === "mesh" ? (
        <button type="button" title="剖切标注：在前视图拖一条剖切线" aria-label="剖切标注" aria-pressed={section.active}
          disabled={disabled} onClick={section.onToggle} style={section.active ? { outline: "2px solid #d66b1f" } : undefined}>剖切</button>
      ) : null}
      {detail && mode === "mesh" ? (
        <button type="button" title="局部放大：在前视图拖一个圆" aria-label="局部放大" aria-pressed={detail.active}
          disabled={disabled} onClick={detail.onToggle} style={detail.active ? { outline: "2px solid #2f6fd6" } : undefined}>局部</button>
      ) : null}
      <span className="view-cluster" aria-label="标准视图">
        {(["iso", "front", "right", "top"] as const).map((view) => (
          <button key={view} type="button" title={`${view} 视图`} disabled={disabled} onClick={() => actions?.setStandardView(view)}>{view === "iso" ? "ISO" : view === "front" ? "前" : view === "right" ? "右" : "俯"}</button>
        ))}
      </span>
      <button type="button" title="透视/正交相机" aria-label="透视/正交相机" disabled={disabled || mode !== "mesh" || !actions?.toggleProjection} onClick={() => actions?.toggleProjection?.()}><Eye size={16} /></button>
      <span className="preview-mode-chip"><CubeFocus size={15} /> {mode === "dxf" ? "DXF 场景" : mode === "mesh" ? "Three.js 网格" : mode === "image" ? "图像回退" : "预览"}</span>
      <span className="preview-mode-chip"><Stack size={15} /> {projection === "orthographic" ? "正交" : "透视"}</span>
      <span className="preview-mode-chip"><Selection size={15} /> F / 1-6 / Esc</span>
    </div>
  );
}
