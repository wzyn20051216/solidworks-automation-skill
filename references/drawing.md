# 工程图 API 参考

## 创建视图

### 标准三视图

```python
drawing.Create3rdAngleViews2(partPath)  # 第三角投影法
drawing.CreateFirstAngleViews2(partPath) # 第一角投影法
```

### 自定义视图

```python
view = drawing.CreateDrawViewFromModelView3(
    ModelName,     # str: 零件/装配体路径
    ViewName,      # str: 视图方向（见下表）
    X, Y, Z        # float: 放置位置（米）
)
```

视图方向名称：
| 名称 | 说明 |
|---|---|
| `*Front` | 前视图 |
| `*Back` | 后视图 |
| `*Top` | 俯视图 |
| `*Bottom` | 仰视图 |
| `*Left` | 左视图 |
| `*Right` | 右视图 |
| `*Isometric` | 等轴测 |
| `*Trimetric` | 三等轴测 |
| `*Dimetric` | 二等轴测 |

> **本地化界面（如中文 SolidWorks）**：`CreateDrawViewFromModelView3` 只接受本地化
> 视图名。中文 SW2026 真机确认 `*Front/*Top/*Isometric` 等英文名返回 `None`，可用名为
> `*前视/*后视/*上视/*下视/*左视/*右视/*等轴测`。工作流会按候选名逐个回退
> （`VIEW_CREATE_NAME_ALIASES`），失败时返回 `attempted_names` 便于排查。

### 视图集与剖视/局部视图

`DrawingSpec.views` 不再局限于三视图：`front` 必需，`top/bottom/left/right/isometric`
可任意组合（2–6 个标准视图）。布局按第一角/第三角自动决定俯视、仰视、左视、右视
所在的行列，轴测图固定放在右下角空位；全部视图必须回读成功，否则整次生成失败并
返回 `DRAWING_VIEW_READBACK_INCOMPLETE`。

```python
# 剖视：必须先用 ActivateView 激活基础视图，InsertSketch 才会进入视图自带草图。
drawing.ClearSelection2(True)
drawing.ActivateView(baseViewName)
drawing.SketchManager.InsertSketch(True)          # SW2026 成功返回 None
segment = drawing.SketchManager.CreateLine(x1, y1, 0, x2, y2, 0)
drawing.SketchManager.InsertSketch(True)          # 退出草图
drawing.ClearSelection2(True)
segment.Select4(False, empty_dispatch_variant())  # 用实体对象自身选中剖切线
view = drawing.CreateSectionViewAt5(x, y, 0, "A", options, None, 0)

# 局部放大：同样先画圆（CreateCircleByRadius）并选中。
circle = drawing.SketchManager.CreateCircleByRadius(cx, cy, 0, radius)
drawing.ClearSelection2(True)
circle.Select4(False, empty_dispatch_variant())
view = drawing.CreateDetailViewAt4(
    x, y, 0,                 # 放置位置（图纸坐标，米）
    style,                   # 0=标准 1=断裂 2=轮廓 3=圆 4=矩形
    scale1, scale2,          # 必须都为正数；历史封装传 0 必然失败
    label,                   # 视图标签
    showType,                # 0=轮廓 1=圆 2=不显示
    True,                    # fullOutline
    False, False,            # jaggedOutline, noOutline
    1                        # shapeIntensity
)
```

SW2026 真机确认的三条硬约束：

1. **必须 `ActivateView` 激活基础视图**。用 `SelectByID2(name,"DRAWINGVIEW")` 再
   `InsertSketch` 会新建图纸级草图，剖切线因此不被识别，`CreateSectionViewAt5`
   返回 `None`；`ActivateView` 后 `InsertSketch` 编辑的是视图自有草图
   （`IView::GetSketch`）。
2. **剖切线/局部圆必须用实体对象自身选中**。退出视图草图后 SolidWorks 会自动选中
   父视图；`SelectByID2("Line1@草图1","SKETCHSEGMENT",...)` 对视图草图线段返回
   `False`，须先 `ClearSelection2(True)`，再对 `CreateLine`/`CreateCircleByRadius`
   返回的实体调用 `Select4(False, callout)`（选中类型 10，名称“直线1/圆弧1”）。
3. **草图坐标是视图局部坐标**（原点为视图中心），不是图纸坐标；`positionMm`
   才是图纸坐标。`create_auxiliary_views` 按父视图草图的实际坐标变换和比例，将 `lineMm/centerMm/radiusMm` 换算为视图局部尺寸。

剖视 `options` 位：`1=不旋转对齐`、`2=偏移剖`、`4=反向`；`CreateSectionViewAt5`
共 7 个参数，`CreateDetailViewAt4` 共 12 个参数。两者都必须回读 `IView.Type`
（剖视=2，局部=3），返回对象类型不符即视为失败。`options`/`depth` 取值（0/32、
0/0.02 等）均已验证可用，不是失败原因。

`DrawingSpec` 中的结构化请求字段：

```json
{
  "views": {
    "front": {},
    "sections": [{"id": "S1", "baseView": "front", "label": "A", "lineMm": [0, 10, 120, 10], "flip": false, "notAligned": false}],
    "details": [{"id": "D1", "baseView": "front", "label": "B", "centerMm": [60, 40], "radiusMm": 8, "scale": "2:1", "style": 0, "showType": 1}]
  }
}
```

省略 `lineMm`/`centerMm`/`radiusMm`/`positionMm` 时由实现按基础视图包围盒推导，
并在结果 `auxiliaryViews[].derived` 中列出推导字段；显式值一律以毫米为单位并经过
Schema 与能力预检双重校验。

> **视图局部坐标直连（画布出品）**：应用内画布（`_FACEID` 身份 GLB）拖出的剖切线
> 使用视图局部坐标（原点=视图中心），应以 `lineMmLocal`（4 元数组）声明剖视、
> `centerMmLocal`（2 元数组）声明局部圆，工作流会跳过按基础视图中心的换算直接使用；
> 结果 `derived` 标记 `explicit_view_local`。图纸毫米坐标仍用 `lineMm`/`centerMm`。
> SW2026 真机已验证：画布剖切线 → `lineMmLocal` → 生成 `剖面视图 A-A`（Type=2）并导出 PDF。

### 实体身份与变更守护

- `scripts/sw_identity.py`：导出面持久引用 ID（PID）、特征/曲面语义与逐面 GLB
  （`<stem>.glb` + `<stem>.mapping.json`），供应用预览点选与身份追溯。
  装配体支持顶层零件组件：PID 来自组件文档，几何按组件变换（SW ArrayData：
  3x3 旋转 0..8 + 平移 9..11）变换到装配空间并记录 `component/componentPath`；
  嵌套装配体按组件复合变换递归展开（单测覆盖；真机样例无嵌套）。
  SW2026 齿轮箱真机验证 4402 面 / 16 组件与包围盒一致。
  真机契约：PID 在 `ForceRebuild3`、参数修改与保存重开后稳定；基线必须在最终路径
  重开后的文档上采集（SaveAs 到新路径后需关闭重开）；网格 `GetTessTriangles(True)`
  为米制。
- `scripts/sw_change_guard.py`：为零件 + DrawingSpec + 交付物建立快照，按面 PID
  对比新旧模型，输出受影响的孔/视图/交付物与原因（`HOLE_CHANGED`、`FACE_REMOVED`
  等），全部标记人工复核。
- `scripts/drawing_diff.py`：对两版 `inspect_drawing_structure` 结果做结构 Diff
  （视图/尺寸/注释的增删改与位置变化），输出 JSON 与中文 Markdown 摘要。
- `scripts/drawing_pdf_diff.py`：PDF 视觉 Diff（PyMuPDF + Pillow），逐页栅格化、
  区块差异与红 overlay/左右对照图，输出 `overlayImage`/`sideBySideImage` 供人工复核；
  同时抽取文字层做行级 `textChanges`（新增/删除文字，`textSummary` 汇总）。
- `scripts/sw_preview_bundle.py`：一次导出 `<stem>.glb` + `<stem>.mapping.json` +
  `<stem>.preview.json`（`identityMapping` 预置），应用 CadPreview 可直接启用
  面拾取、剖切工具与变更影响面板。应用执行器会在 SolidWorks 已运行且存在
  `.sldprt/.sldasm` 产物时自动调用（`CAD_STUDIO_IDENTITY_PREVIEW=0` 可关闭；
  任务级 `uiConfig.identityPreview=false` / `identityPreviewMaxParts` 覆盖默认；失败只记风险）。
- `scripts/sw_regen_guard.py`：变更闭环——快照对比 →（仅模型变化时）重生成图纸 →
  结构 Diff + PDF Diff（像素 + 文字层）→ 生成 `*.review.json` 逐项复核包与
  `*.snapshot.next.json` 新基线。复核包不会自动通过 Reviewer Gate，必须人工确认后
  才能交付。模型改名/另存会报 `MODEL_PATH_CHANGED` 并按几何签名匹配，不会全量误报。
- **尺寸精确绑定**：`requiredDimensions[]` 可声明 `holeId`；快照固化
  `holeRequirements`（id/直径/位置）与尺寸语义，孔变化按 XY/直径匹配孔 ID，输出
  `affectedHoleIds` / `affectedDimensions`（reason=`holeId`）并进入复核包；未声明
  `holeId` 的尺寸仍按视图级提示。应用预览的变更面板提供“重新生成受影响项”按钮，
  通过本地 Agent 任务执行 `sw_regen_guard.py`。

### 设置视图比例

```python
view.ScaleRatio = (1.0, 2.0)  # 1:2 比例
view.ScaleRatio = (2.0, 1.0)  # 2:1 比例
```

## 尺寸标注

### 自动标注（模型项目）

```python
drawing.InsertModelAnnotations3(
    InsertType,    # int: 0=整个模型
    AnnotationType, # int: 32768=标记为工程图的模型尺寸
    DuplicateDims, # bool
    AutoArrange,   # bool
    UseDoc,        # bool
    UseView        # bool
)
```

> SW2024/2026 的动态 pywin32 代理通常把 `InsertModelAnnotations3` 暴露在工程图
> `IModelDoc2` 上，而不是 `IModelDocExtension`。技能脚本会先尝试文档对象，
> 再兼容旧的 Extension 代理。`32` 是几何公差，`32768` 才是标记为工程图
> 的模型尺寸；返回 `False` 或
> 复核不到尺寸实体时不得把尺寸证据标记为已验证。
>
> 该 API 只导入模型中已经存在的 `DisplayDimension`。对没有草图尺寸的矩形
> 或只有拉伸参数的零件，先在草图编辑态调用 `sw_part.auto_dimension_sketch()`
> 或由明确的参数化建模步骤创建模型尺寸；不得期待工程图 API 凭空生成尺寸。
>
> 能力清单将这一路径单独记录为 `drawing_dimension_insertion=verified`（SW2024/2026）。
> SW2026 SP01.1 已连续三次回读 3 个真实视图和 6 个真实尺寸实体。
> 完整工程图交付仍属于 `drawings_and_bom=pilot`，因为尺寸布局、孔槽定位链、
> 图框、标题栏和 BOM 需要人工目视复核。

### SW2026 尺寸文字边界证据

本机 `SolidWorks.Interop.sldworks.dll` 反射确认：

- `IAnnotation.GetPosition()` 返回注解锚点。
- `IAnnotation.GetTextFormat(index)` / `GetTextFormatCount()` 返回文字格式。
- `ITextFormat.CharHeight`、`WidthFactor`、`CharSpacingFactor` 可读取字体尺度。
- `IDisplayDimension.GetText(swDimensionTextParts_e)` 可读取用户文字片段。
- `IAnnotation` 没有尺寸文字原生 bounding-box API；不要调用或宣称存在 `GetBox()`。

`scripts/sw_drawing.py::estimate_dimension_text_box()` 因此只生成保守估算边界：

1. 以 `IAnnotation.GetPosition()` 为中心。
2. 按字符数、`CharHeight`、`WidthFactor` 和 `CharSpacingFactor` 估算未旋转文字宽高。
3. 由于 API 未给出尺寸文字角度，使用该矩形对角线构造任意旋转均可覆盖的方形包络。
4. padding 取 `max(1 mm, 0.4 * CharHeight)`；字段缺失时使用保守默认值并降低置信度。
5. `GetText(0)` 在 SW2026 可能不返回格式化后的主尺寸数值；缺失时按 8 个等宽字符保守占位。

报告必须保留以下字段，禁止把估算值冒充原生证据：

```json
{
  "box_source": "estimated",
  "box_confidence": "low | medium | unavailable",
  "box_evidence": {
    "native_bounding_box_available": false,
    "method": "annotation_position_text_format_arbitrary_rotation_envelope",
    "padding_m": 0.001,
    "orientation_assumption": "unknown_angle_conservative_square_envelope"
  }
}
```

即使全部估算边界未发现碰撞，`review_drawing_layout()` 仍返回
`review_required / DRAWING_LAYOUT_ESTIMATED_EVIDENCE_REQUIRES_VISUAL_REVIEW`。
估算边界发生相交时返回 `DRAWING_LAYOUT_ESTIMATED_COLLISION_RISK`，finding 必须为
`evidence_source=estimated`、`confirmed_collision=false`；只有原生边界证据才可使用
`DRAWING_LAYOUT_COLLISION_DETECTED` 表示确认碰撞。
非空 BMP/PDF 只能证明预览产物可用，不能自动证明尺寸没有重叠；最终必须目视复核。

更强的非 COM 方案是先用 SolidWorks 官方导出 PDF，再调用
`sw_review.inspect_pdf_text_layout()` 读取 PDF 中真实矢量文字 span 的边界。该方法能
发现可提取文字之间的实际重叠，比字符宽度估算更可靠，也不需要 OCR；但它仍不能
证明文字与尺寸线、几何线或被轮廓化字体之间无碰撞。标题栏中“第 张 + 页码”等
设计性叠放也可能产生真实边界相交，因此结果只标记重叠风险，不直接判定视觉缺陷。
缺少 PyMuPDF 时安装：

```powershell
python -m pip install -r requirements-pdf.txt
```

依赖安装在自定义目录时设置 `CADSTUDIO_PYMUPDF_PATH` 指向该目录。

因此工程图边界证据强度依次为：PDF 矢量文字边界 > COM 锚点/字体保守估算 > OCR，
最终交付仍保留一次 PDF/BMP 目视复核。

### 手动添加尺寸

```python
# 先选择两个实体
drawing.Extension.SelectByID2("Edge1@View1", "EDGE", 0, 0, 0, False, 0, None, 0)
drawing.Extension.SelectByID2("Edge2@View1", "EDGE", 0, 0, 0, True, 0, None, 0)
# 添加尺寸
drawing.AddDimension2(x, y, 0)  # 尺寸标注放置位置
```

## 注释与标注

```python
# 添加注释
note = drawing.InsertNote(text)

# 添加表面粗糙度符号
drawing.InsertSurfaceFinishSymbol3(...)

# 添加焊接符号
drawing.InsertWeldSymbol(...)

# 添加基准符号
drawing.InsertDatumTag2(...)
```

## BOM 表

```python
bom = drawing.InsertBomTable4(
    TemplateName,  # str: BOM 模板路径(.sldbomtbt)
    X, Y,          # float: 位置
    BomType,       # int: 1=顶层, 2=仅零件, 3=缩进
    Configuration, # str: 配置名
    TableAnchor,   # str: 锚点名
    Hidden         # bool: 是否包含隐藏组件
)
```

## 图纸操作

```python
# 获取当前图纸
sheet = drawing.GetCurrentSheet()

# 获取所有图纸名称
names = drawing.GetSheetNames()

# 激活指定图纸
drawing.ActivateSheet(sheetName)

# 添加新图纸
drawing.NewSheet4(
    Name,        # str: 图纸名称
    PaperSize,   # int: 纸张大小（5=A4, 6=A3, 7=A2, 8=A1, 9=A0）
    TemplateIn,  # int: 12=自定义
    Scale1,      # float: 比例分子
    Scale2,      # float: 比例分母
    FirstAngle,  # bool: 第一角投影法
    Template,    # str: 图纸格式路径
    W, H,        # float: 宽高
    PropertySheet, # str
    Zone_LeftMargin, Zone_RightMargin, Zone_TopMargin, Zone_BottomMargin,
    Zone_Col, Zone_Row  # int: 分区
)

# 设置图纸格式
sheet.SetTemplateName(formatPath)  # .slddrt 文件路径
```

## 导出 PDF

```python
from scripts.sw_drawing import export_sheet_to_pdf

# 从受控会话取得真实应用对象；SW2026 不依赖 ModelDoc2.GetSldWorksObject。
if not export_sheet_to_pdf(drawing, "output.pdf", sw_app=session.sw):
    raise RuntimeError("PDF 导出失败")
```
