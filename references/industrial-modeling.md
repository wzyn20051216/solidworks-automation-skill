# 工业图纸转三维的预检与验收

## 先确认图纸能否支持建模

仅在有权限的本地 CAD 会话中使用。DWG 和 DXF 不可互换。企业管控文件按组织授权流程处理。以下命令只做规划前的风险筛查，不解析受保护文件，也不导出图纸几何。

从仓库根目录，在项目虚拟环境运行以下任一命令。

```powershell
python scripts/cad_2d_preflight.py --report drawing-review.json --sections 2
python scripts/cad_2d_preflight.py --active autocad --sections 1
python scripts/cad_2d_preflight.py --active zwcad --sections 3 --multiple-pulls
```

`--report` 支持 `acad_review.py` 或 `acad_headless.inspect_dxf` 的成功报告。使用 `--active` 前应确认当前图纸。此模式只附着已运行的实例，读 ModelSpace.Count，不打开文件、不切换视图。AutoCAD/ZWCAD 路径仅做过接口替身测试。

- 图纸明细与图形不一致时传入 `--conflicting-dimensions`，直接转复核。图元为空、数据不可用也转复核。
- 图元超过 1,000 且剖视数量未知、存在多处剖视或标记了多向抽芯时，命令返回 `review_required`，退出码 2。此阈值是保守的经验规则。块参照内的嵌套实体不会展开计数。
- `continue_planning` 只允许继续规划。按每个视图分别确认比例与单位，用已知尺寸反算局部放大图比例。剖视数量和抽芯方向需人工提供。
- 需复核时，先列出主实体、型腔、抽芯方向、基准面、对称关系、冲突尺寸和缺失截面，确认后分段建模。

## 批量草图和特征顺序

```python
from scripts.sw_part import sketch, sketch_corner_rectangle

with sketch(model, "Front Plane", add_to_db=True) as ref:
    for x in (0.0, 0.03, 0.06):
        sketch_corner_rectangle(model, x, 0, x + 0.02, 0.01)
```

坐标单位为米。`add_to_db=True` 用于已算好端点的轮廓。它会跳过自动捕捉与推理，退出草图前恢复进入时的状态。需要自动几何关系时保持默认设置。检查闭合轮廓数、切除后的体积以及实际腔体数，不能只看重建结果。

薄壁件先确定壁厚、拔模方向和开口面。先试单腔，确认深度、起始面与相切边界，再按排增加腔体。大圆角与切除冲突时，在副本中比较切除后再倒圆的顺序。起始偏置和拔模角必须由图纸确定，不能套用其他零件的数值。抽壳前重新选择开口面，重建后核验最薄壁厚和开口。多截面放样应逐一核对截面顺序和对应点。无法稳定选面或取得轴时停止，保留失败证据。

## 四视图复核

```powershell
python scripts/sw_review.py --output-dir output/run-01 --png-sheet
```

使用新的输出目录。保留四张 BMP 和原审查报告，另存 `review_views.png`。图中标签是 SolidWorks 标准视图名和编号，零件实际安装方向需结合建模基准判断。近似包络按模型 X、Y、Z 排列，来自报告的 `GetPartBox`，无证据时显示 unavailable。包络不能证明孔槽尺寸正确，长圆槽还要复核端弧直径和圆心距。
