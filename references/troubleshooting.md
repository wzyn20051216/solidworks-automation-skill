# 常见问题排查

## 连接问题

### 无法连接到 SolidWorks

```
错误: pywintypes.com_error: (-2147221005, '无效的类字符串', None, None)
```

**原因**: SolidWorks 未安装或 COM 未注册
**解决**: 确认 SolidWorks 已安装，尝试指定版本号连接：
```python
sw = win32com.client.Dispatch("SldWorks.Application.32")  # SW 2024
```

### GetActiveObject 失败

```
错误: pywintypes.com_error: (-2147221021, '操作不可用', None, None)
```

**原因**: SolidWorks 可能未运行，也可能已有可响应实例但当前会话无法从运行对象表（ROT）取得它。先核对进程、版本和桌面状态，不反复启动新实例。

已有唯一、版本明确的目标实例，且本机已确认版本化 `Dispatch` 可返回同一实例时，可在执行进程环境中显式设置 `SW_ATTACH_EXISTING_DISPATCH=1`，再调用 `connect_solidworks(version=2024)`（年份按实际版本填写）。MCP客户端需将此变量传给服务进程并重连；未设置或值不为 `1` 时仍保留原来的禁止重复构造行为。

回退仍先等待ROT，随后核对返回PID、实际版本及前后进程清单；不符合就停止，不进行后续建模，也不取得退出既有实例的所有权。**这不是保证构造器绝不启动新实例**：不同版本或安装环境可能返回其他进程。身份不符时不会擅自退出该进程，应先检查实例清单和未保存文档，再决定如何处理；不要自动重试。此选项不修复Windows的ROT机制，目标不唯一、未知版本及清单变化仍拒绝附着。

`visible` 只控制本轮新启动的实例，附着不会修改已有窗口状态。SW2024 的贡献者记录见[原始 ROT 回退验证](https://github.com/wzyn20051216/solidworks-automation-skill/blob/main/docs/rot-sw2024-regression.md)；本轮独立的 SW2026 直接 API、MCP stdio、可见/隐藏窗口及未保存文档验收见[SW2026 验收](https://github.com/wzyn20051216/solidworks-automation-skill/blob/main/docs/rot-sw2026-regression.md)。验收文档与手工测试位于源码仓库，运行时包不包含 `docs/` 和 `tests/`。

### 通孔切除返回空（Issue #82）

圆孔 `FeatureCut4` 返回空时，直接 API 保留 `SolidWorks 未创建特征` 错误前缀，并附加只读诊断；MCP 返回 `error_code=SW_HOLE_NOT_CREATED`、`diagnostics` 和 `retryable=false`。诊断是失败后的状态：选择数、是否仍在编辑草图、实体数、草图实体/轮廓数、请求的平面和深度；读取失败的字段为 null，不能当作不存在。

保留失败草图，检查选择、草图平面、切除方向及其与实体的相交关系；不要自动重试或反向切除。SW2026 SP1.1 的新建、重开、独立 MCP 及已有孔板回归通过；#82 原报告的 SW2024 build 32.5.0 场景尚未验证，不能因此宣称已修复。原生报告、源码回归入口和采集方法见[通孔回归与诊断](https://github.com/wzyn20051216/solidworks-automation-skill/blob/main/docs/hole-reopen-regression.md)。

### Python 32/64 位不匹配

**原因**: Python 位数必须与 SolidWorks 一致（通常为 64 位）
**解决**: 安装 64 位 Python

## 类型错误

### COM 伪可调用属性导致“找不到成员”

场景：遍历特征树或读取模型摘要时，`FirstFeature`、`GetNextFeature`、`GetTitle` 等成员在 pywin32 中显示 `callable=True`，但调用后报：

```text
(-2147352573, '找不到成员。', None, None)
```

原因：SolidWorks 某些 COM 成员在动态派发下既可能表现为属性，也可能表现为方法；`callable(member)` 不能作为唯一判断。

稳定写法：优先使用 `sw_connect.get_com_member()` 或 `sw_assembly.safe_get_com_member()`。

```python
from sw_connect import get_com_member

feature = get_com_member(model, "FirstFeature")
while feature:
    print(get_com_member(feature, "Name"), get_com_member(feature, "GetTypeName2"))
    feature = get_com_member(feature, "GetNextFeature")
```

### Motion Study 成员“找不到成员”

场景：`model.Extension.GetMotionStudyManager()` 或 `motion_mgr.CreateMotionStudy()` 报：

```text
(-2147352573, '找不到成员。', None, None)
```

常见原因：

1. Motion Study 的强类型接口位于 `swmotionstudy.tlb`，不是主 `sldworks` 类型库。
2. pywin32 动态派发下，`GetMotionStudyManager`、`CreateMotionStudy`、`Activate`、`Calculate`、`Play` 可能表现为属性，不是方法。

稳定写法：优先使用 `sw_motion.py`。

```python
from sw_motion import create_motion_study, motion_member

study = create_motion_study(asm, name="Motion_60RPM", duration=4.0)
calculated = motion_member(study, "Calculate")
```

如果必须底层调用，先加载类型库：

```python
from sw_motion import ensure_motion_type_library

ensure_motion_type_library(raise_on_error=True)
motion_mgr = asm.Extension.GetMotionStudyManager
study = motion_mgr.CreateMotionStudy
```

### SelectByID2 类型不匹配

```
错误: TypeError: Objects of type 'NoneType' can not be converted to a COM VARIANT
```

**解决**: 对 Callout 参数使用显式 VARIANT：
```python
from win32com.client import VARIANT
import pythoncom
callout = VARIANT(pythoncom.VT_DISPATCH, None)
model.Extension.SelectByID2("Front Plane", "PLANE", 0, 0, 0, False, 0, callout, 0)
```

### by-ref 参数错误

**解决**: 使用 VARIANT 包装输出参数：
```python
errors = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
warnings = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
```

### Pack and Go 获取对象时报缺少参数

场景：`model.Extension.GetPackAndGo()` 或强类型 `IModelDocExtension.GetPackAndGo()` 报缺少必要参数，但官方 API 和 Interop 反射都显示它是零参数返回 `IPackAndGo`。

原因：本机 SW2024/2026 + pywin32 运行时对象会把 `[out, retval] IPackAndGo**` 编组错位。实测官方零参数动态调用和显式 `VT_BYREF | VT_DISPATCH` 都可能拿不到返回指针。

稳定写法：优先使用 `sw_delivery.pack_and_go()`。封装会先尝试 pywin32 官方零参数调用；若 pywin32 抛出签名错误，再使用 `comtypes` 早绑定调用原生 `IModelDocExtension.GetPackAndGo()` / `SavePackAndGo()`。

```python
from sw_delivery import pack_and_go

report = pack_and_go(assembly, r"E:\\delivery\\pack_and_go", flatten=True)
assert report["success"], report
```

### Pack and Go 只输出顶层装配体

场景：`IModelDoc2.GetDependencies2()` 能返回装配体引用的 `.SLDPRT`，但 `IPackAndGo.GetDocumentNames()` 只有顶层 `.SLDASM`，保存后交付包也只有装配文件。

处理：不要把保存前枚举直接当作最终产物，也不要用 `AddExternalDocuments` 补装配体原生零件。`sw_delivery.pack_and_go()` 会先执行原生 `SavePackAndGo()`，再按本轮实际落盘文件审计依赖；SW2026 SP01.1 的基础两零件装配已连续三次输出完整的 1 个装配体和 2 个零件。若实际落盘仍缺依赖，默认策略生成明确标记的 `pilot` 暂存包，严格策略返回 `status=blocked` 和 `SW_PACK_AND_GO_DEPENDENCY_ENUMERATION_INCOMPLETE`；两者都必须保留缺失证据并人工复核。

### STL 导出了当前装配体而不是目标零件

场景：`IModelDocExtension.SaveAs()` 返回成功，但目标零件名的 STL 不存在，目录中反而出现
`零件名 - 装配组件名.STL` 等多个文件。

原因：SW2024 的 STL 导出可能读取 `ActiveDoc`，只持有目标零件 `IModelDoc2` 并不足以保证
导出对象正确。

处理：使用 `sw_export.batch_export_formats()`。它会在每个格式导出前调用 `ActivateDoc3()`，
并严格核对活动文档路径；路径不一致时停止，不接受 API 的表面成功结果。

## 操作失败

### run_review 只截到一个零件或子装配

场景：装配体里组件数量、可见状态和颜色回读都正常，但 `run_review()` 导出的图只看到一个轮毂/一个小零件，其他几何只剩阴影或完全不可见。

常见原因：

1. SolidWorks `SaveBMP()` 使用当前活动图形窗口，目标 `model` 不是活动文档。
2. 批量打开零件/子装配后，活动文档停留在最后一个组件上。
3. 规则审查只判断预览非空白，无法发现“截错文档”的视觉错误。

稳定写法：使用新版 `sw_review.save_preview()` / `run_review()`；它会在截图前按 `GetTitle()` 激活目标文档。若手写截图流程，必须先 `ActivateDoc3()`，再 `ClearSelection2(True)`、`ViewZoomtofit2()`、`SaveBMP()`。

```python
errors = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
sw.ActivateDoc3(model.GetTitle(), False, 0, errors)
model.ClearSelection2(True)
model.ViewZoomtofit2()
model.SaveBMP(r"E:\review\assembly.bmp", 1600, 1000)
```

最终仍要目视检查四视图；`evaluation.status=pass` 不能替代几何判断。

### STEP 分件装配后全部叠在原点

场景：把一个彩色 STEP/装配拆成多个 STEP，再逐个导入 SolidWorks 原生分件并新建总装；组件数量正确，但预览中只看到一个轮子或一团重叠阴影。

原因：部分 CAD 导出器在“单独导出某个实体”时会保留实体原始坐标；而 SolidWorks `AddComponent5(path, ..., x, y, z)` 可能按组件包围盒中心放置，传 `(0,0,0)` 会把所有分件居中叠放。

稳定写法：

1. 导出分件 manifest 时记录每个实体导出前的全局包围盒中心。
2. 添加组件时传入该中心坐标（米），而不是统一 `(0,0,0)`。
3. 添加后读取组件 `Transform2.ArrayData[9:12]` 和 `GetBox()`，确认装配包围盒接近原始整机尺寸。
4. 对子装配 `.SLDASM` 递归检查内部组件，不要只看顶层组件数。

```python
center_m = [value / 1000.0 for value in bbox_center_mm]
component = add_component(asm, native_path, x=center_m[0], y=center_m[1], z=center_m[2])
```

### GetModelDoc2 返回 None

场景：装配体中组件明明存在，但 `component.GetModelDoc2()` 返回 `None`，后续无法读取基准面、实体面或特征。

常见原因：

1. 组件处于压缩或轻化状态。
2. 组件引用文件没有加载到内存。
3. 刚添加组件后装配体尚未解析。

稳定写法：先解析组件，再读取模型；优先用 `sw_assembly.get_component_model()`。

```python
from sw_assembly import get_component_model, resolve_component

resolve_component(component)  # 默认 swComponentFullyResolved=2，失败时回退 swComponentResolved=3
part = get_component_model(component)
```

### AddComponent4 返回 None

场景：SW2024 中文版 + pywin32 下，`asm.AddComponent4(path, "", x, y, z)` 无异常但持续返回 `None`，导致装配体无法添加零件。

稳定写法：优先使用 `sw_assembly.add_component()`。当前封装先检查文件路径，然后调用 `AddComponent5(path, 0, "", False, config, x, y, z)`，失败后回退 `AddComponent4()`；若仍为空，会自动静默打开零件、重新激活装配体，再重试 `AddComponent5()`。

```python
from sw_assembly import add_component, get_components

component = add_component(asm, r"E:\parts\probe_block.SLDPRT", x=0, y=0, z=0)
if component is None:
    raise RuntimeError("添加组件失败")
print(get_components(asm))
```

真实 SolidWorks 回归验证：

```powershell
py -3.13 tests\solidworks_add_component_regression.py --output-dir C:\CADAutomationWorkbench\solidworks_add_component_regression
```

通过标准：`component_count >= 1`，`component_name` 非空，`.SLDASM` 保存成功，`review_evaluation.status` 为 `pass` 或至少 `review_checks.expected_outputs_exist=true`。

### Mate 创建后特征树没有真实配合

场景：脚本报告“成功”，但 SolidWorks 里没有 Gear Mate / Concentric Mate，拖动也不会联动。

排查：

1. `AddMate5()` 是否返回 `None`。
2. by-ref `ErrorStatus` 是否为成功码；`swAddMateError_NoError=1`，部分版本也会在成功时返回 0。
3. 创建前选择集是否正好有 2 个对象。
4. 选择对象是否为装配体上下文实体，而不是零件文档内实体。
5. Mate 是否写入 `MateGroup` 子特征。

稳定写法：

```python
from sw_assembly import add_mate5_checked, collect_mate_feature_summary

mate = add_mate5_checked(asm, 1, lock_rotation=False, name="shaft_concentric")
print(collect_mate_feature_summary(asm))
```

### AddMate5 返回 Mate 但 error_status=1

场景：`AddMate5()` 返回了非空 Mate，SolidWorks 特征树里也有配合，但脚本仍报失败：

```text
AddMate5 失败: type=1, error_status=1
```

原因：`swAddMateError_e` 中 `1=swAddMateError_NoError`，不是错误。不要只把 `0` 当成功。

验证命令：

```powershell
Add-Type -Path 'E:\Solidworks\SOLIDWORKS\SolidWorks.Interop.swconst.dll'
[int][SolidWorks.Interop.swconst.swAddMateError_e]::swAddMateError_NoError
```

稳定写法：使用新版 `sw_assembly.add_mate5_checked()`，它接受 `0` 和 `1` 作为成功码，并仍会检查 Mate 是否为空。

### 选择集被清空

场景：第一个面选择成功，执行解析组件或切换文档后，第二个面选择成功但 `AddMate5()` 失败。

原因：`SetSuppression2()`、激活文档、部分重建操作会清空或改变选择集。

稳定顺序：

1. 先解析所有参与 Mate 的组件。
2. 再用 `GetCorresponding()` 映射到装配体上下文。
3. 再清空选择集并连续选择两个实体。
4. 立即调用 `AddMate5()`。

```python
from sw_assembly import select_entities_for_mate

select_entities_for_mate(asm, entity_a, entity_b, mark=1)
```

### GetCorresponding 返回 None

场景：零件内基准面或面存在，但 `component.GetCorresponding(face_or_feature)` 返回 `None`。

常见原因：

1. 传入对象不是该组件引用文档里的对象。
2. 组件未解析。
3. 使用了错误组件实例；同一零件插入多次时必须用目标实例调用 `GetCorresponding()`。
4. 选择的是临时几何或已失效对象。

稳定写法：从 `get_component_model(component)` 返回的模型中查找特征/面，再由同一个 `component` 映射。

### 同心 Mate 后零件不能转

原因通常不是“没有铰链”，而是旋转自由度被锁死：

1. `lock_rotation=True` 或 GUI 中勾选了 Lock Rotation。
2. 旋转件又被三个基准面重合约束完全固定。
3. 组件本身被固定。
4. 轴向定位 Mate 太多，导致过定义。

做运动装配时，同心 Mate 默认应使用：

```python
add_concentric_mate_by_cylinders(..., lock_rotation=False)
```

上盖铰链可用同心 Mate 保留旋转，再用一个平面重合/距离 Mate 限制轴向窜动。

### 特征创建失败（返回 None）

常见原因：
1. **未选择正确实体** - 检查 SelectByID2 的实体名称和类型
2. **草图未完全约束** - 添加足够的约束和尺寸
3. **草图有开环** - 拉伸需要闭合轮廓
4. **单位错误** - API 使用米，不是毫米

### SelectByID2("SKETCH") 持续返回 False

场景：SolidWorks 2024 中文版中，`SelectByID2("草图1", "SKETCH", ...)` 和 `SelectByID2("Sketch1", "SKETCH", ...)` 都返回 `False`，随后 `FeatureExtrusion3()` 返回 `None`。

根因：部分版本/语言环境下，草图名称选择不稳定；旧版 `sw_part._ensure_sketch_selected()` 还曾经把“当前选择集数量 > 0”当成成功条件，导致前几个零件靠残留选择集偶然成功，选择集被清空后全部失败。

稳定写法：

1. 优先使用 `with sketch(model, "...") as sketch_name:`，由 `sw_part.py` 在创建草图时缓存真实草图对象引用。
2. 不要在特征创建前依赖残留选择集；切换文档、重建、解析组件和失败的 API 调用都可能清空选择集。
3. 选择草图时优先用对象级 `Select2()` 选择草图 Feature / Sketch；最后才回退 `SelectByID2("SKETCH")`。
4. 若必须手写底层流程，`end_sketch(model)` 的返回值可直接传给 `extrude_boss()` / `extrude_cut()`。

```python
from sw_part import end_sketch, extrude_boss, sketch_circle, start_sketch

start_sketch(model, "Front Plane")
sketch_circle(model, 0, 0, 0.025)
sketch_ref = end_sketch(model)
feature = extrude_boss(model, sketch_ref, 0.05)
if feature is None:
    raise RuntimeError("拉伸失败：检查草图闭合、方向和对象选择")
```

真实 SolidWorks 回归验证：

```powershell
py -3.13 tests\solidworks_sketch_selection_regression.py --output-dir C:\CADAutomationWorkbench\solidworks_skill_regression
```

通过标准：脚本在两次 `ClearSelection2(True)` 后都报告 `selection_count=0`，随后仍能生成 `凸台-拉伸1` 和 `切除-拉伸1`，保存 `.SLDPRT`、导出 `.step`，并且 `review_evaluation.status` 为 `pass`。

### FeatureCut4 长参数不稳定

场景：手写 `FeatureCut4(...)` 后特征返回 `None`，但同一草图在 GUI 或封装函数中可切除。

原因：`FeatureCut4` 参数多，终止条件、翻转方向、`FlipSide`、`NormalCut`、选择集状态任一不匹配都会静默失败。不要凭记忆拼长参数。

稳定写法：

1. 优先使用 `sw_part.extrude_cut()`。
2. 如果必须底层调用，先用最小圆柱/矩形测试各种方向和终止条件。
3. 每次切除后检查返回特征对象；失败时不要继续保存交付文件。

```python
from sw_part import extrude_cut

feature = extrude_cut(model, sketch_name, 0, direction=True, flip=False)
if feature is None:
    feature = extrude_cut(model, sketch_name, 0, direction=True, flip=True)
if feature is None:
    raise RuntimeError("切除失败，需检查草图、方向或终止条件")
```

### 中心基准面切槽导致轴被剖开

场景：轴类零件上要做长圆槽/键槽，脚本在 `Front Plane` 上画槽并盲切，结果模型出现沿轴向的大平面切口，看起来像把圆柱剖掉一半。

原因：`Front Plane` 常穿过轴线，不是圆柱外表面。直接从中心面切槽会产生剖切效果，而不是表面凹槽。

稳定写法：先创建切向偏置参考面，再在该平面上画槽并按槽深盲切；见 `references/part-modeling.md` 的“圆柱表面长圆槽”。

### 槽特征树成功但预览不可见

场景：特征树中已有 `Cut_*_Slot`，`run_review()` 也通过，但等轴测或主视图看不到槽。

排查：

1. 槽是否切到了背侧；尝试翻转 `flip` 或导出另一侧视图。
2. 槽是否从中心面切除但被当前着色遮挡；查看俯视/右视。
3. 特征是否只切掉了不可见的内部体积；用剖视或修改切向参考面确认。
4. 预览图是否显示了被选中的参考面，导致遮挡槽轮廓。

处理：不要只依赖 `feature is not None`。导出 `isometric/front/top/right`，目视确认关键几何确实出现。

### 基准面选择失败

**原因**: 中英文名称不同
**解决**:
```python
# 尝试英文名称
success = model.Extension.SelectByID2("Front Plane", "PLANE", 0, 0, 0, False, 0, None, 0)
if not success:
    # 尝试中文名称
    model.Extension.SelectByID2("前视基准面", "PLANE", 0, 0, 0, False, 0, None, 0)
```

### 保存/导出失败

检查错误码：
```python
errors = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
warnings = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
success = model.Extension.SaveAs(path, 0, 1, None, errors, warnings)
print(f"错误码: {errors.value}, 警告码: {warnings.value}")
# 查看 references/export.md 中的错误码对照表
```

### STEP/IGES 用 OpenDoc6 崩溃或弹模板对话框

场景：`OpenDoc6()` 打开 `.step/.stp/.igs/.iges` 时 SolidWorks 退出、RPC 断开；或
`LoadFile4(path, "", importData, errors)` 弹出“新建 SOLIDWORKS 文件”模板对话框并阻塞。

原因：非 DXF/DWG、非 Pro/E 外来文件应通过 `LoadFile4` 导入为新的 SolidWorks 文档，
并将 `ArgString` 设为 `"r"`。空字符串在 SW2024 环境中可能触发模板选择 UI，不适合自动化。

稳定写法：优先使用 `sw_connect.open_document()` / `SolidWorksSession.open()`；封装会对
STEP/STP/IGES/IGS 自动调用 `LoadFile4(file_path, "r", sw.GetImportFileData(file_path), errors)`。
导入前还会调用 `ensure_default_templates()`，设置默认零件/装配/工程图模板，并打开
`swAlwaysUseDefaultTemplates=111`，避免 SolidWorks 弹出“新建 SOLIDWORKS 文件”模板窗口。

```python
from sw_session import SolidWorksSession

session = SolidWorksSession(version=2024, visible=True)
model = session.open(r"E:\parts\body.step", silent=True, raise_on_error=True)
session.save(model, r"E:\parts\body.SLDPRT")
```

真实 SolidWorks 回归验证：

```powershell
py -3.13 tests\solidworks_loadfile4_import_regression.py --output-dir C:\CADAutomationWorkbench\solidworks_loadfile4_import_regression
```

通过标准：`status=pass`，`body_count >= 1`，导入后的 `.SLDPRT` 保存成功，并生成四视图审查报告。

注意：默认模板路径的字符串偏好枚举为 `swDefaultTemplatePart=8`、
`swDefaultTemplateAssembly=9`、`swDefaultTemplateDrawing=10`。不要误用文件位置枚举或旧值，
否则 `NewDocument()` / `LoadFile4()` 仍可能弹模板对话框。

若完整大型 STEP 反复触发 `pywintypes.com_error: (-2147023170, '远程过程调用失败。')`，
不要继续盲目重试同一 SolidWorks 进程；先保存日志，重启 SolidWorks 后改用更小分件导入、
Parasolid 中间格式，或让用户手工确认模板弹窗。`ensure_default_templates()` 只能降低弹窗概率，
不能保证所有 SW2024 本地模板配置都静默导入。

### OBJ/STL 用 OpenDoc6 打不开或 LoadFile4 类型不匹配

场景：公开网格参考模型、汽车外观模型或测试立方体 `.obj/.stl` 用 `OpenDoc6(path, swDocPART, ...)`
打开失败，错误码为 `2097152`（`swFileRequiresRepairError`）；改用
`LoadFile4(path, "r", None, errors)` 又报 `com_error(-2147352571, '类型不匹配。')`。

原因：在部分 SolidWorks 2024 COM 环境中，OBJ/STL 不能按普通零件文档路径打开；
`LoadFile4()` 第三个参数也不能传 Python `None`。这不一定表示网格文件坏，即使一个
684 字节的简单 STL 立方体也可能复现同样问题。

稳定写法：优先使用 `scripts/sw_import_mesh_reference.py`，或手写以下最小导入：

```python
from sw_connect import connect_solidworks, create_empty_dispatch_variant, save_document
from win32com.client import VARIANT
import pythoncom

sw, _ = connect_solidworks(visible=True)
sw.SetUserPreferenceIntegerValue(208, 0)   # swImportStlVrmlModelType_Graphics
sw.SetUserPreferenceIntegerValue(210, 2)   # swMETER
sw.SetUserPreferenceToggle(303, True)      # swImportStlVrmlTextureInformation
sw.SetUserPreferenceToggle(679, True)      # swVrmlStlImportAsPSMesh

errors = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
model = sw.LoadFile4(
    r"E:\work\reference_scaled_m.obj",
    "r",
    create_empty_dispatch_variant(),
    errors,
)
assert model is not None, errors.value
save_document(model, r"E:\work\reference.SLDPRT")
```

注意：STEP/STP/IGES/IGS 与 OBJ/STL 的导入数据参数不同。中性 CAD 文件继续使用
`sw.GetImportFileData(path)`；OBJ/STL 网格参考模型使用空 Dispatch 变体。不要把两条路线混用。

### SaveAs 错误码 1 或覆盖失败

场景：`session.save(model, path)` 或 `model.Extension.SaveAs(...)` 返回失败，错误码为 `1`，目标文件明明存在且路径正确。

常见原因：同名文档已经在 SolidWorks 会话中打开，或目标文件被当前 SolidWorks 进程占用，导致覆盖失败。

稳定写法：

```python
session = SolidWorksSession()
session.sw.CloseDoc("Drawing_Stepped_Shaft.SLDPRT")
model = session.new_part()
```

注意：只关闭本次脚本明确要覆盖的输出文档，不要盲目 `CloseAllDocuments()`，除非用户确认可以清理整个会话。

### 临时 SLDPRT 删除失败

场景：PowerShell `Remove-Item` 报：

```text
The process cannot access the file ... because it is being used by another process.
```

原因：调试零件仍在 SolidWorks 中打开。

处理顺序：

1. 用 `sw.CloseDoc("<文件名>.SLDPRT")` 关闭对应文档。
2. 再用 `Remove-Item -LiteralPath <path> -Force` 清理临时文件。
3. 删除前校验路径只匹配预期临时文件，例如 `debug_*.SLDPRT`。

### 参考面或草图污染预览图

场景：`run_review()` 导出的 BMP 出现橙色大参考面、草图或选择高亮，影响判断实体几何。

稳定写法：

```python
for plane_name in created_plane_names:
    model.ClearSelection2(True)
    selected = model.Extension.SelectByID2(
        plane_name, "PLANE", 0, 0, 0, False, 0,
        create_empty_dispatch_variant(), 0,
    )
    if selected:
        model.BlankRefGeom()

model.BlankSketch()
model.ClearSelection2(True)
model.ForceRebuild3(False)
```

`BlankRefGeom()` 通常需要先选择要隐藏的参考几何；单独调用不一定隐藏脚本新建的基准面。

### 多色装配体几乎全部变绿

场景：脚本配置了红、蓝、银、黑等颜色，但装配体或 BMP 预览几乎只有绿色。

原因通常有两类，必须分别验证：

1. 把普通 Python `list` 直接传给 `MaterialPropertyValues`，导致 COM 数组编组错位。
2. 截图前仍有组件、面或边被选中，SolidWorks 绿色选择高亮覆盖真实外观。

稳定写法：

```python
from sw_appearance import set_component_appearance, verify_appearance

assert set_component_appearance(component, "signal_red")
assert verify_appearance(component, "signal_red")["ok"]

model.ClearSelection2(True)
model.GraphicsRedraw2()
```

不要自行把列表换成 tuple 后继续尝试；应统一使用 `material_variant()` 生成
`VT_ARRAY | VT_R8`。不要用 `bool(SetMaterialPropertyValues2(...))` 判断结果，
因为该方法返回 `void`。验证命令：

```powershell
python tests\solidworks_appearance_regression.py
```

### MathUtility.CreateTransform 不稳定

场景：尝试 `sw.GetMathUtility().CreateTransform(data)` 或 `math_utility.CreateTransform()` 时 COM 返回异常、空对象，或组件移动后不求解。

稳定写法：读取组件已有 `Transform2`，修改 `ArrayData`，再调用 `SetTransformAndSolve2()`；失败时再回退到 `component.Transform2 = transform`。

```python
from sw_assembly import apply_component_transform_x
from sw_connect import deg

ok = apply_component_transform_x(component, 0.1, 0.0, 0.0, deg(30))
```

注意：直接改 Transform 适合生成演示帧或定位；如果目标是在 SolidWorks 里可拖动，仍要靠真实 Mate 保留自由度。

### SolidWorks 内部错误或 COM 变慢

场景：大批量生成零件/装配后，`AddComponent4`、保存、导出或特征操作随机失败。

常见原因：打开文档过多、图形窗口和特征树刷新堆积、同一进程长时间运行。

处理顺序：

1. 保存关键输出。
2. 调用 `sw.CloseAllDocuments(False)` 清理会话。
3. 分批重新打开必要零件并装配。
4. 仍不稳定时，让用户确认后重启 `SLDWORKS.exe`。
5. 脚本内记录失败组件和失败 API，不要只打印“完成”。

### FeatureFillet 报"非选择性的参数"

场景：`model.FeatureManager.FeatureFillet(195, radius, 0, 0, None, None, None)` 报

```text
com_error: (-2147352561, '非选择性的参数。', None, None)
```

原因：`IFeatureManager::FeatureFillet` **只接受 4 个参数**：`(Options, Radius, R1, R2)`。
传 7 个参数（末尾补三个 `None`）会在 SolidWorks 2024 和 2026 上都失败。旧文档和早期
封装里有这个错误写法，真机实测确认。

稳定写法：

```python
from sw_edge_select import select_edges
from sw_part import fillet
from sw_connect import mm

# 必须先建立非空的边线选择集
selection = select_edges(model, {"axis": "z", "convex_only": True})
if selection["status"] != "ok":
    raise RuntimeError(f"未选中边线: {selection['errors']}")
feature = fillet(model, mm(4))
```

`sw_part.fillet()` 会在选择集为空时抛 `ValueError` 而不是继续——选择集为空时
SolidWorks 会对"当前轮廓"执行圆角，产生难以排查的错误特征。

### 圆角/倒角选到错误的边

场景：脚本没报错，但圆角加到了不该加的边上；或者模型改了尺寸后再跑，圆角位置全变了。

原因：`SelectByID2("Edge1", "EDGE", x, y, z, ...)` 依赖实体的坐标魔法值，模型一改就失效，
而且失败是静默的（返回 `False` 但后续特征不报错）。

稳定写法：改用 `sw_edge_select.select_edges()` 按 B-Rep 几何条件选边。详见
[references/edge-selection.md](edge-selection.md)。

```python
from sw_edge_select import select_edges

# 先预览选中了哪些边，以及每条被排除的边的原因
preview = select_edges(model, {"axis": "z", "convex_only": True})
print(preview["selected_count"], preview["selected"])
print(preview["rejected_sample"])
```

### IEdge.Select4 报"类型不匹配"

场景：`edge.Select4(True, None, False)` 报

```text
com_error: (-2147352571, '类型不匹配。', None, None)
```

原因：`Select4(Append, Callout)` 的第二个参数是 **Callout 对象**，必须是 Dispatch VARIANT，
不能是 Python 的 `None`。

稳定写法：优先用 `Select2(Append, Mark)`，它没有这个问题；必须用 Select4 时传
`create_empty_dispatch_variant()`。

```python
from sw_connect import create_empty_dispatch_variant

edge.Select2(True, 0)                                    # 首选
edge.Select4(True, create_empty_dispatch_variant())      # 回退
```

### 孔"创建成功"但模型上没有孔

场景：`create_through_hole()` 返回特征证据，但特征树里没有切除，或报
`SolidWorks 未创建特征`。

逐项排查：

1. **单位**。`sw_hole_features` 的 `center` / `diameter` / `depth` 全部期望**米**。
   传毫米（例如把 10 当成 10mm）会得到 1000 倍大的草图，切除完全落在实体之外而被
   静默拒绝。实测把 100x60x6mm 的板撑到 13300mm 的包围盒就是这个原因。
   ```python
   from sw_connect import mm
   create_through_hole(model, center=(mm(10), mm(10)), diameter=mm(6.6))
   ```
2. **孔位是否在实体范围内**。切除草图完全在实体外时 SolidWorks 不报错、只返回 `None`。
   用 `build_from_spec.validate_holes_inside_base()` 或自己核对边界。
3. **返回值取错键**。`HoleFeatureEvidence.to_dict()` 的键是 `feature_names`（元组），
   没有 `status` / `feature_name`。写成 `result.get("status")` 会把成功的孔判成失败。

### 特征返回值判空而不是判真

SolidWorks 大多数特征 API 在失败时返回 `None`。**不要**只写 `if feature:` 就继续保存，
也不要忽略返回值。每次创建特征后检查，失败就中止或降级：

```python
feature = extrude_boss(model, sketch_ref, mm(8))
if feature is None:
    raise RuntimeError("拉伸失败：检查草图是否闭合、方向是否正确、深度是否非零")
```

### 读取包围盒得到 1000 倍或 0.001 倍的尺寸

场景：`model.GetPartBox(True)` 的返回值被当成毫米或米用错。

原因：`GetPartBox` 有两个模式，单位不同：

| 调用 | 返回单位 |
|---|---|
| `GetPartBox(True)` | **米**（系统单位） |
| `GetPartBox(False)` | **毫米**（文档单位，受文档单位制影响） |

`sw_measure.collect_bounding_box()` 统一使用 `True` 并换算为毫米，直接用封装即可。

```python
from sw_measure import collect_bounding_box
box = collect_bounding_box(model)
print(box["size_mm"])   # [长, 宽, 高]，毫米
```

### 质量属性提示"未分配材料"

场景：`collect_mass_properties()` 返回的 `warnings` 里有"文档未分配材料"。

原因：SolidWorks 对未分配材料的文档按默认密度（1000 kg/m³）计算。数值算得出来，
但**不能直接用于工程判断**（电机选型、运输重量、成本估算都会偏）。

处理：在文档里分配材料，或显式传入密度覆盖：

```python
result = collect_mass_properties(model, density_kg_m3=7850.0)   # 45 钢
```

另外，`IMassProperty.Status` 在部分版本（实测 SW2024 SP5）不可用，返回 `status: null`
是正常的，不影响质量数值。

### MCP 调用长时间无响应

场景：调用任何 SolidWorks MCP 工具后一直不返回，后续工具调用也全部挂起。

原因：SolidWorks 弹出模态对话框（模板选择、许可证提示、文件覆盖确认）时不会响应
Automation 调用，而且不会超时。持锁的上一个操作因此卡死。

处理：

1. 调用 `solidworks_recover` 诊断——它会枚举 SolidWorks 窗口，报告检测到的模态对话框
   和当前持锁的操作。
2. 切到 SolidWorks 窗口**手动**关闭对话框。需要自动关闭时传
   `{"dismiss_dialogs": true}`，但注意 `WM_CLOSE` 可能丢弃未保存的更改，故默认关闭。
3. 窗口完全无响应时，用任务管理器结束 `SLDWORKS.exe`，再调用 `solidworks_connect`。

锁超时上限为 300 秒；超过后工具返回结构化错误而不是永久阻塞。

## 未封装 API 调用

当需要使用本 skill 尚未封装的 SolidWorks API 时：

1. 先查 SolidWorks 官方 API 文档或本地 SDK 文档，确认接口签名和枚举。
2. 用最小脚本验证接口，不要直接嵌入大任务。
3. 对 COM 返回值做 `None` / `False` 检查，并打印错误码/警告码。
4. 完成后把稳定写法补进 `scripts/`，把坑位补进本文件或对应 `references/*.md`。

沉淀模板：

```text
### <API 或错误现象>

场景:
错误/症状:
原因:
稳定写法:
  # 最小可运行示例
验证方式:
```

## 性能优化

### 大型装配体操作慢

```python
# 开启后台处理模式
model.FeatureManager.EnableFeatureTree = False
model.ActiveView.EnableGraphicsUpdate = False

# ... 执行操作 ...

# 恢复并刷新
model.FeatureManager.EnableFeatureTree = True
model.ActiveView.EnableGraphicsUpdate = True
model.GraphicsRedraw2()
```

### 批量操作优化

```python
# 禁用自动重建
sw.UserControl = False

# 执行批量操作...

# 手动重建
model.EditRebuild3()
sw.UserControl = True
```

## 版本号对照

| SolidWorks | 修订号 | ProgID |
|---|---|---|
| 2020 | 28 | SldWorks.Application.28 |
| 2021 | 29 | SldWorks.Application.29 |
| 2022 | 30 | SldWorks.Application.30 |
| 2023 | 31 | SldWorks.Application.31 |
| 2024 | 32 | SldWorks.Application.32 |
| 2025 | 33 | SldWorks.Application.33 |
| 2026 | 34 | SldWorks.Application.34 |
| 2027 | 35 | SldWorks.Application.35（未验证） |

公式: `修订号 = (年份 - 2000) + 8`

## 宿主版本门禁

孔工具、PDF 导出和原生 wire 工具会读取当前 `RevisionNumber` 并与 `capabilities.yaml` 的已验证年份（2024、2026）比对。未验证版本返回 `status: blocked`、`error_code: SW_HOST_VERSION_UNVERIFIED`，不会继续写入或用通用错误掩盖；`get_capability_status` 同时暴露 `host_version`、`host_version_verified` 和 `host_version_unverified`。不要修改清单绕过门禁；拿到新版本证据后再加入 `verified_versions`。记录见[SW2027 回归处理](https://github.com/wzyn20051216/solidworks-automation-skill/blob/main/docs/sw2027-regression.md)。

## 许可证与加载项边界

SolidWorks 基础 COM 可连接，并不证明 Simulation、Routing、Motion 或模具加载项具备可用许可证。能力探测必须分别记录加载项注册、加载状态和最小真实操作结果；缺少合法授权时返回 `blocked` 与具体依赖，不把授权问题误报为普通脚本失败。

本项目不修补许可证、不绕过激活、不修改授权服务，也不为非授权安装伪造能力。此时仍可使用 OCP、CalculiX、ezdxf 等合法无头后端完成开放格式范围内的任务。
