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

## 压铸端盖与双面视图

先分别从图纸和拟建方案填写 `drawing` 与 `plan`。示例只演示字段，不能代替用户图纸。坐标均以止口中心为 XY 原点，轴向为模型 Z，单位 mm。

1. 以特征密集的内腔视图为基准，+Z 朝观察者，+X 向右，+Y 向上。先根据投影关系把外端面特征转换到同一基准。用缺口、出线孔、偏置螺柱等三个同名非共线点核对顺逆时针与坐标。禁止根据视觉猜测镜像轴。
2. 对照等轴测与剖视图，逐条列出径向筋和斜筋的起止点、方向及筋顶 Z。统一从内向外录入端点。比如每隔 45° 一条的整圈应有八条，还要单独检查销柱脚下的斜筋。孔周按图标为平底直切 `flat` 或带凸台 `boss`，不得凭空添加护壁。
3. 标出止口外径及有效 Z 区间。Ø50.5 分布圆上的 Ø8 凸台最外缘为 29.25 mm，对 Ø58 止口会径向外突 0.25 mm。在筋和凸台完成后限制修齐区域，避开法兰和有意保留的凸耳。计划外突即使已安排修齐也保留提示，最终按修齐后的实体复核。
4. 盲孔要按切削方向填写局部可用厚度 `available` 和计划深度 `depth`，深度应包含实际钻尖影响。3.2 mm 板上切深 4 mm 会超出 0.8 mm。还需按图纸复核最小余壁和背面螺柱。通孔标为 `through`。

```powershell
python scripts/sw_endcap.py examples/endcap_plan.json
python scripts/sw_endcap.py examples/endcap_plan.json --step part.step --z 3.3 4.5 5.9
python scripts/sw_review.py --output-dir output/endcap --endcap-views --png-sheet
```

预检只检查显式录入的内容，不识别图纸。退出码 2 表示需要复核。可选截面抽检依赖 OCP，按单实体 STEP 的模型坐标在指定高度取截面，每条边均匀取 65 个参数点。样本外突会报告截面与超差量，`sample_only` 不能证明整段都合格。选择靠近上下边界、凸台和筋的高度，避开恰好共面的端面。双面预览包含等轴测、绕屏幕 Y 轴旋转 180° 的对侧视图、前视和后视。先核对模型方向再判断哪一侧为内腔。

### 原生建模接口

以下接口仅用于原始前视基准面、草图法向为 +Z 的零件。新增 COM 路径需要按实际版本做原生验收。

- `sw_part.extrude_z(model, ref, z_start_mm=3.2, z_end_mm=6, cut=False)` 统一凸台和切除的起止高度。零长度会报错。原有 `extrude_boss`、`extrude_cut` 的长度仍用米。
- `sw_part.extrude_circle_bosses` 仅接收同一高度范围的实心凸台。将相交、相切或净距不超过 0.05 mm 的圆分开拉伸并合并。按高度分组后再调用，不能用它拆分同心环形轮廓。
- `sw_part.trim_outer_cylinder(doc, 58, 63, 6, 2.8)` 从 Z=6 向下切除直径 58 至 63 mm 的同心环带。先确认单实体、刀具外界覆盖所有外突，且切除区域没有应保留材料。数值仅用于示范。
- `sw_connect.save_part_safe(doc, path)` 要求新的 SLDPRT 路径，保存后核对文档路径和文件大小。已存在、锁定或保存失败时请换用新基名，保留旧文档。使用 `with SolidWorksSession(...) as session` 管理批处理，退出时只清理本轮登记的文档，只有本轮启动、PID 一致且无文档的实例才退出。遇到连接失败先确认许可弹窗、桌面账户和权限级别，不要批量终止进程。

在空白 SW2026 会话运行 `python tests/manual_endcap.py --output output/new-endcap-test`。仅创建合成样件。核对修齐前后 STEP、重开体积和双面 PNG。该测试不涵盖真实压铸件的所有工艺要求。
