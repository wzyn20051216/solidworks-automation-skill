# 孔向导标注与定位尺寸

适用范围为 SW2026 单零件的孔向导盲孔、贯穿柱形沉孔和直盲槽。只读测量视图引用的活动配置，从可见入口边和孔向导定义回读位置、规格和实例数。单个圆孔可按用户选定的基准边生成关联定位尺寸。

## 在 DrawingSpec 中声明

在 [基础 DrawingSpec](drawing.md) 中加入下列字段。使用模型特征树中的实际特征名，为标注和定位尺寸选择图纸位置。

```json
{
  "insertModelDimensions": false,
  "professionalAnnotations": {
    "holeCallouts": [
      {
        "id": "BLIND_HOLE",
        "view": "front",
        "featureName": "WZD_BLIND",
        "positionMm": [312, 247],
        "locations": [
          {
            "id": "BLIND_X",
            "axis": "horizontal",
            "datumEdge": {
              "kind": "line",
              "startMm": [-60, -40, 18],
              "endMm": [-60, 40, 18]
            },
            "positionMm": [210, 258]
          }
        ]
      }
    ]
  }
}
```

`datumEdge` 的两端为模型 XYZ 毫米坐标。水平定位使用投影中的竖直基准边，垂直定位使用水平基准边。出图器从视图变换回读孔心与基准边的距离，并校验生成的原生尺寸值。`positionMm` 为图纸左下角起算的毫米坐标。

直槽每项对应一个孔向导直槽，槽宽与全长从圆弧和特征定义相互核对。槽和成组孔需要定位时，在 `requiredDimensions` 中明确几何目标。

## 出图与验收

将规格路径传给 MCP `solidworks_generate_drawing`，或运行 `scripts/sw_drawing_package.py --spec <规格> --output-dir <输出目录>`。原生标注和定位尺寸参与保存重开核验，PDF 复核逐段匹配标注中的尺寸、深度及文字。工程图结构中的 `hole_callouts` 记录实际特征、入口圆边、标注变量和渲染文字。生成报告中的 `holeLocationDimensions` 记录按基准边测得的定位值。

旧版 `holeCallouts` 的 `text` 字段可用于审查已有原生孔标注。工程师复核图面、尺寸链及设计公差后再交付制造。
