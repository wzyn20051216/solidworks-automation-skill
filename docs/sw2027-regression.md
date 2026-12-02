# SOLIDWORKS 2027 回归处理记录（Issue #93）

报告环境：SOLIDWORKS 2027 SP0，RevisionNumber 35.0.0。维护环境只有 SOLIDWORKS 2026 SP1.1（34.1.1），因此 2027 专属失败无法在本机复现；本记录区分**已验证修复**与**主机版本门禁**。

## 症状与处理

| # | 症状 | 结论 | 处理 |
|---|------|------|------|
| 1 | `solidworks_create_hole_feature` 的 `FeatureCut4` 始终失败 | 2027 宿主行为未验证 | 孔工具执行前检查宿主年份；2027 返回 `SW_HOST_VERSION_UNVERIFIED`，不再尝试写入后报通用失败 |
| 2 | `solidworks_sketch_and_extrude(cut=true, midplane=true)` 实际生成凸台却返回 `operation: cut` | 与版本无关的调度缺陷：`midplane` 分支先于 `cut`，走成 `extrude_midplane`（凸台） | 新增 `extrude_cut_midplane`（`T1=swEndCondMidPlane=6`），`cut` 优先；返回真实 `operation` |
| 3 | PDF 导出抛 `AttributeError: <unknown>.GetSldWorksObject` | 动态 `IModelDoc2` 在该版本未暴露该方法 | `export_to_pdf` 优先使用会话 `ISldWorks` 对象取得 `swExportPDFData`；仅未传会话对象时才回退 `model.GetSldWorksObject()` |
| 4 | `solidworks_inspect_native_geometry` 抛 `FileNotFoundError [WinError 2]` | 原生 wire 依赖版本相关 PIA/子进程，2027 未验证 | 原生工具在任何 PowerShell/PIA 操作前做宿主版本门禁，返回 blocked |
| 5 | `unattended_allowed` 不考虑宿主版本 | 门禁只看能力等级 | `unattended_allowed`/`get_capability_status` 增加主机年份判断，暴露 `host_version`、`host_version_verified`、`host_version_unverified` |

## cut + midplane 语义

`FeatureCut4` 的 `D1` 在中面（`swEndCondMidPlane`）下是**总深度**，两侧各一半。在 Z=0..10 mm 板上，`depth_mm=10` 只会切入 5 mm；贯穿需要 `depth_mm=20`。

SW2026 真机验收（`tests/manual_issue93_regression.py`，通过真实 MCP 工具调用）：直径 8 mm 圆、`depth_mm=20`、`cut=true, midplane=true`，实际减料 **502.6548245743761 mm³**（π·4²·10），返回 `operation: cut`、`feature_created: true`。

## 宿主版本门禁

已验证年份来自 `capabilities.yaml` 的 `verified_versions.solidworks`（当前 `["2024", "2026"]`）。未验证主机返回：

```json
{
  "status": "blocked",
  "error_code": "SW_HOST_VERSION_UNVERIFIED",
  "capability_id": "holes_and_finishing",
  "host_version": 2027,
  "host_revision": "35.0.0",
  "verified_versions": [2024, 2026],
  "retryable": false,
  "manual_review_required": true
}
```

覆盖范围：孔工具（`holes_and_finishing`）、PDF/导出（`export_delivery`）、原生 wire 工具（`native_round_sweeps`）。版本读取失败时不阻断既有流程。2026 已验证主机不被误伤。

## 仍未完成

- 症状 1、3、4 在 2027 上的**根因**尚未确认；当前行为是显式 blocked/回退，而非修复 2027 兼容性。
- 拿到 2027 环境后应重跑 `tests/manual_issue93_regression.py --version 2027`、孔方向验收与原生 wire 回归；只有在真实证据齐全后才可把 2027 加入 `verified_versions`。
- 门禁不替代人工审查；未验证版本需要人工确认几何、保存和重开结果。

## 回归命令

```powershell
python -m pytest -q
python tests/manual_issue93_regression.py --version 2026 --output E:\cad-tests\issue93
python scripts/validate_skill.py
```
