---
name: solidworks-engineering-drawing
description: "SolidWorks 工程图生成与制造交付审视子技能，支持 GB/T 第一角零件图、装配图、尺寸链、孔表、BOM、PDF/BMP 证据和钣金能力门禁。"
metadata: { "openclaw": { "os": ["win32"], "requires": { "anyBins": ["python", "py"] } } }
---

# SolidWorks 工程图生成与审视

本子技能专注二维工程图。它依赖根技能 `solidworks-automation` 提供 SolidWorks COM
会话、模型、导出和通用几何证据；自身负责 `DrawingSpec v1`、工程图工作流和制造交付审视。

## 何时调用

- 生成零件工程图或装配工程图。
- 从单零件自动选主视方向，生成直线全剖视或圆形局部放大。
- 需要 GB/T 图框、第一角投影、尺寸链、孔表、BOM 或标题栏。
- 检查工程图视图重叠、尺寸文字、PDF 文字、标题栏侵入或交付证据。
- 钣金任务需要审视展开图证据时。

## 默认规则

- `standard=GB_T` 默认使用 `projection=first_angle`。
- GB/T + 第三角投影会被 `DrawingSpec` 前置检查阻断。
- 所有孔、槽和接口必须有规格、数量和定位信息。
- 工程图交付必须导出 PDF，并将每个 COM 尺寸位置与最终 PDF 的矢量文字框一一关联；PDF 缺失、解析器缺失、关联不完整或文字碰撞都会阻断或要求复核。
- 本子技能不实现强化学习，也不暴露任意 Python/VBA 执行入口。

## 工作流

1. 读取并校验 `schemas/drawing_spec.schema.json`。
   从已保存的 `.sldprt` 出图时可省略 `modelSizeMm`，走 CLI 或 MCP 受控出图包量取当前配置的实体外形。最小规格见 [出图参考](references/drawing.md)。
2. 运行根技能的 SolidWorks preflight 和能力探测。
3. 选择图框，创建图纸页，回读图幅和投影法。
4. 按执行器能力创建视图、尺寸、孔表和 BOM，并回读真实实体；不得静默忽略 DrawingSpec 字段。
5. 保存 `.slddrw`，导出 PDF 和 BMP/PNG。
6. 运行 `drawing_review.py`，生成机器证据和人工复核门禁。

## 能力边界

- 零件和装配工程图为 pilot：跨版本真机回归仍在持续；但在 PDF 尺寸文字框、视图边界、尺寸链、孔表和 BOM 证据全部通过时，工具会返回 `pass`，不会因 COM 缺少原生文字框而无条件降级。
- 通用 MCP 生成器要求 `front`，可按投影法添加 `top/bottom/left/right/isometric`，支持视图位置、比例、模型尺寸导入、结构化尺寸、基准/GD&T、注释和模板化 BOM。原生尺寸/GD&T 适用于 SW2026 单零件。孔表、螺纹标注、标题栏业务字段和钣金专用选项由专项脚本执行。
- `views.sections` 和 `views.details` 可用 `baseView` 声明图纸毫米坐标，缺省几何由基础视图包围盒推导。SW2026 单零件可用 [`orientation: "auto"` 和 `parentView`](references/drawing.md#自动主视剖视和局部放大) 选择主视方向或按模型坐标定位剖切与放大。保存重开后核对关联投影和模型坐标派生视图的几何。
- 审查器按尺寸 ID/视图/种类/数值、孔规格/数量/位置、真实 BOM 类型/数据行/配置及标题栏字段回读做结构化核验；模板候选、任意表格或模糊子串不能作为通过证据。
- SW2026 单零件的孔向导原生标注和圆孔基准边定位使用 [孔向导标注](references/hole-callouts.md)。成图后回读实际关联、参数、定位尺寸和 PDF 文字框。
- `professionalAnnotations` 可声明中心标记、中心线、孔标注、基准、GD&T、表面粗糙度和焊接符号。审查器只接受 SolidWorks 专用实体回读；普通 Note 文字不能替代。
- SW2026 原生 GD&T 见 [`references/native-gdt.md`](references/native-gdt.md)：已有单页单零件 A3 毫米图纸可写新副本；从零件自动落图则使用现有 `solidworks_generate_drawing` 或 `scripts/sw_drawing_package.py`，支持 A4..A0、结构化尺寸/基本尺寸、基准、14 种符号、独立多框/复合框及基准 M/L/S 修饰。先确认几何目标、设计公差和位置，再执行；保存重开核对持久身份、全部层 XML、实际类型/关联、样式和位置，导出 PDF/BMP 并检查源及依赖哈希。结果保持 `review_required`，须目视复核，不能代替公差设计；自由文字 GD&T 不猜测落图，装配体原生标注和未实现专业字段仍阻断。
- 公共基准/子基准组、投影公差带、轮廓不等分布/偏置、CZ/SZ、局部范围/最大公差、互易要求和其他框内修饰，读取 [`references/gdt-extended-options.md`](references/gdt-extended-options.md)。各成员须逐个声明，不能把 `A-B` 当作一个字母基准；使用结构化 `options`，不传任意 XML。所有新语义都参与保存重开和原生审查，缺失或丢失选项即阻断。
- 通用生成器已支持 `centerMarks` 自动写入：每项必须声明 `id`、标准视图、期望总数和 `targets`（`holes`/`fillets`/`slots`），并通过 `GetFirstCenterMark2/GetNext` 实体回读。SW2026 真机确认新建工程图需首次保存后再插入；未保存状态下 API 可能返回 `True` 但实体暂不可回读，封装会保持失败。中心线、粗糙度、焊接符号等其他未实现专业标注仍保持能力阻断。
- 跨版本真机矩阵使用 `python tests/solidworks_drawing_version_matrix.py --years 2024 2025 2026`。脚本只启动已注册的精确版本 ProgID，并核对实际回读年份；未安装版本记为 `unavailable`，不得用默认 ProgID 的结果顶替。
- 钣金工程图只有在本机存在可靠展开图证据时继续；缺证据返回 `blocked`，不宣称无人值守完成。
- 完整 GD&T 语义求解不在本版本范围内，只检查要求是否存在并可追溯。

## 依赖根技能

优先复用：`scripts/sw_connect.py`、`scripts/sw_session.py`、`scripts/sw_export.py`、
`scripts/sw_review.py`、`scripts/sw_document_data.py` 和 `scripts/sw_capability_probe.py`。

变更与身份工具（新增）：`scripts/sw_identity.py` 导出面 PID/曲面语义与逐面 GLB
（应用预览点选）；`scripts/sw_change_guard.py` 建立模型+spec+交付物快照并做实体级
变更影响分析；`scripts/drawing_diff.py` 对两版图纸结构做 Diff；`scripts/sw_regen_guard.py`
在模型变化时重生成图纸并产出结构/PDF Diff 与逐项复核包。画布直出的剖切线
用 `lineMmLocal`、局部圆用 `centerMmLocal`（视图局部坐标，毫米）声明。
