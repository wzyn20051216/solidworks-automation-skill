# 工程图生成参考

## 从已保存零件出图

将以下规格保存为 JSON，替换源零件和本机图框的绝对路径。

```json
{
  "schemaVersion": "1.0",
  "sourceModel": "C:/cad/bracket.sldprt",
  "documentType": "part",
  "standard": "GB_T",
  "projection": "first_angle",
  "paperSize": "A3",
  "templateCandidates": ["C:/cad/templates/a3 - gb.slddrt"],
  "views": {"front": {}, "top": {}, "right": {}},
  "outputs": {"slddrw": true, "pdf": true, "report": true}
}
```

将 JSON 路径传给 MCP `solidworks_generate_drawing` 的 `spec_path`，或运行 CLI。

```powershell
python scripts/sw_drawing_package.py --spec C:\cad\drawing.json --output-dir C:\cad\delivery
```

零件省略 `modelSizeMm` 时，出图包只读测量活动配置中全部实体沿模型 X、Y、Z 轴的极值，用外形尺寸规划标准视图的位置和比例。图纸重开后逐个核对各标准视图的源文件与配置，证据写入 `modelSizeEvidence`。缺少有效实体尺寸时，在创建图纸前阻断。

自动选比例时，导入模型尺寸的图纸会预留标注空间。受控出图包统一图纸与标准视图的比例，并在保存重开后回读。

装配和钣金规格要求提供 `modelSizeMm`。孔槽定位、制造公差和 GD&T 按设计要求提供，成图继续走 PDF 和布局审查。

孔向导零件可用同一出图入口生成 [原生孔标注与基准边定位尺寸](hole-callouts.md)。

## 自动主视、剖视和局部放大

SW2026 单零件通过同一个 CLI 或 MCP 出图入口启用这些选项。下面是 A2、第一角投影、主比例 `1:1` 的腔体示例，可替换上方规格的 `views` 并按零件调整坐标。

```json
{
  "front": {"orientation": "auto"},
  "top": {},
  "right": {},
  "sections": [
    {"id": "A", "parentView": "front", "axis": "vertical", "throughMm": [0, 0, 0], "positionMm": [458, 194]}
  ],
  "details": [
    {"id": "B", "parentView": "front", "centerMm": [35, 18, -22.5], "radiusMm": 11, "positionMm": [480, 316], "scale": "2:1"}
  ]
}
```

- `orientation: "auto"` 比较六个标准模型方向的消隐线可见边数，数量相同时按视图轮廓面积选择。所请求的正交视图随选中的主视投影，等轴测沿用模型视图方向。当前识别简体中文和英文的标准视图名。
- `parentView` 使用已请求的正交视图角色 `front/top/bottom/left/right`。`id` 使用唯一的大写英文字母，剖视 `A` 在图面显示为 `A-A`。
- `throughMm` 和 `centerMm` 使用模型的 XYZ 坐标，单位为毫米。`axis` 为父视图图面上的 `vertical` 或 `horizontal`，剖切线通过该模型点的投影。`radiusMm` 是局部圆在模型上的半径。`details[].scale` 为局部视图相对模型的比例，须大于父视图比例。
- `positionMm` 使用图纸左下角为原点的 XY 毫米坐标。剖视用视图位置，局部放大用圆心投影的位置。切线和局部圆应覆盖所需几何，放置时为图框、其它视图和视图标签留出空间。

按图纸坐标指定派生视图时，使用 `baseView`、`lineMm` 或二维 `centerMm`。该方式支持省略几何或放置位置，由基础视图包围盒推导。见 [标准视图和图纸坐标示例](../../../references/drawing.md)。

出图报告的 `generation.mainViewSelection` 记录主视候选。`generation.derivedViews` 记录创建和重开的原生父视图、切线或局部圆、位置、比例和可见边，剖视还回读剖面填充。成图保持 `review_required`，供工程图目视复核。

## 标准

GB/T 路线默认第一角投影：俯视位于主视下方，右视位于主视左侧。SolidWorks 的
`SetupSheet6` / `NewSheet4` 投影参数必须和布局保持一致，并在生成后回读。

受控出图包为新建图纸加载所选 `.slddrt` 时，使用 `SetupSheet6` 的 `RemoveModifiedNotes` 清除文档模板带入的旧图框注释，避免新旧分区编号在同一页重叠。

## 证据要求

- 视图对象、方向、位置和比例必须回读。
- `InsertModelAnnotations3/4` 返回值不能单独作为尺寸已插入证据，必须再次读取真实 `DisplayDimension`。
- 图框文件名只代表候选证据，不能证明模板内容符合 GB/T。
- PDF/BMP 输出必须存在且非空；PDF 文字边界只能用于风险筛查。

## API 规则

新增或未封装的 SolidWorks API 先查 `references/api-lookup.md` 和官方 API Help，确认签名、
枚举、返回值和版本差异后再实现。COM 返回 `None` 或 `False` 时返回明确状态，不伪造成功。

