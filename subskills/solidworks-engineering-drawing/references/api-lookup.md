# 工程图 API 查证清单

实现以下 API 前必须查询官方文档或本机 Interop：

- `SetupSheet6`、`NewSheet4`
- `CreateFirstAngleViews2`、`Create3rdAngleViews2`
- `GetModelViewNames`、`CreateDrawViewFromModelView3`、`CreateUnfoldedViewAt3`
- `InsertModelAnnotations3/4`
- `InsertBomTable4`
- `CreateSectionViewAt5`、`CreateDetailViewAt4`、`GetLineInfo`、`GetProfileItems`
- `InsertDatumTag2`、`InsertSurfaceFinishSymbol3`、`InsertWeldSymbol`

保留最小验证脚本，检查对象返回、保存、导出和再次读取结果。
