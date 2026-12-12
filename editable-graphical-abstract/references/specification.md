# 场景规范与可复用接口

## 1. 坐标、图层与文件

规范为 UTF-8 JSON。`assets/spec_schema.json` 提供 JSON Schema 文档；运行时不依赖 `jsonschema`，`ga_validate.py` 会执行必需的科学和结构检查。

- 坐标单位为 mm，原点在画布左上角；节点采用 `x,y,w,h`。
- 字号单位为 pt。默认最小字号为 7 pt，案例契约更严格时以契约为准。
- `assets/theme.json` 的 `units_per_mm=10` 决定 SVG viewBox 精度。不要仅为解决溢出而提高该值。
- 核心图层固定为 `background → entities → data → connectors → annotations`。节点可用 `layer` 指定所属层。
- 节点和边 ID 使用 `^[a-z][a-z0-9-]*$`，在重复生成和局部修改时保持不变。
- 所有文本保留为 SVG `<text>/<tspan>`；科学插图由分组矢量对象组成。只有 `image` 节点可以嵌入有真实来源的 PNG/JPEG 图像对象。

`assets/layouts.json` 只提供坐标起点，不包含科学内容。可复制 `horizontal-flow`、`matched-comparison` 或 `central-mechanism` 的区域，再按案例画布和信息密度调整。

## 2. 顶层结构

必需字段为：

```json
{
  "schema_version": "1.0",
  "metadata": {"title": "Case title", "case_id": "from-input", "language": "en"},
  "canvas": {"width_mm": 180, "height_mm": 100, "margin_mm": 5, "reading_direction": "left-to-right"},
  "story": {
    "question": {"node_ids": ["question"], "source_refs": ["S1"]},
    "method": {"node_ids": ["method"], "source_refs": ["S1"]},
    "result": {"node_ids": ["result"], "source_refs": ["S1"]},
    "conclusion": {"node_ids": ["conclusion"], "source_refs": ["S1"]}
  },
  "sources": {},
  "nodes": [],
  "edges": [],
  "requirements": [],
  "uncertainties": [],
  "changes": [],
  "export": {"formats": ["svg", "png", "pdf"], "png_dpi": 300}
}
```

`story` 的四个角色必须映射到实际可见节点，而不是只写在元数据或图注中。四段主线可以采用统一构图，不必机械画成四个盒子。`requirements` 还将案例特有要求映射到节点，例如单位、条件、图例、比例尺、对照组或指定格式。

## 3. 来源、实体和断言

每个来源 ID 至少需要：

```json
"S1": {
  "path": "paper-or-table.pdf",
  "kind": "pdf",
  "locator": "Page 4, Fig. 2B and caption paragraph 2",
  "excerpt": "Exact supporting passage when text extraction permits",
  "entities": [
    {"id": "treatment", "label": "Treatment A"},
    {"id": "response", "label": "Response B"}
  ],
  "assertions": [
    {"subject": "treatment", "predicate": "activates", "object": "response", "qualifier": "reported in this experiment"}
  ],
  "claims": {
    "c-conclusion": {
      "display_text": "Treatment A increases response B under the tested conditions",
      "statement": "Exact original sentence supporting the displayed claim",
      "qualifier": "tested conditions only"
    }
  },
  "measurements": {}
}
```

- 相对 `path` 先按规范文件目录解析，再按 `--source-root` 解析；运行时可使用实际输入的绝对路径。
- `locator` 应尽可能精确到 PDF 页/区域、图/面板、表/行/单元格、数据记录键。只有文件名不足以支持独立复核。
- `excerpt` 是支持该断言或测量的原始摘录，不是模型改写。PDF 抽取不可靠时保留实际定位并在 QA 中人工核对，不能伪造“精确摘录已匹配”。
- `entities` 将稳定实体键与原始名称对应。节点通过 `entity_id` 和 `source_refs` 回指。
- `assertions` 是来源明确支持的关系三元组。边的 `from.entity_id → relation → to.entity_id` 必须与其完全一致。反向箭头、把相关升级为因果、换用未证实谓词都会失败。
- `qualifier` 记录 proposed、may、uncertain 等限定。带此类限定的边必须使用 `certainty:"uncertain"` 或相应 `uncertainty_refs`，不能画成确定结论。
- `claims` 记录图面文字主张：`display_text` 是实际显示文字，`statement` 是来源摘录中的支持原句，`qualifier` 保留适用范围。问题、方法、结果和结论中的 `text` 节点必须以 `claim_ref:{"source":"S1","id":"c-conclusion"}` 回指。修改图面文字而不更新主张记录会失败；主张是否被原句真正蕴含仍需来源复核。

受控关系及其默认视觉形式：

| relation | 科学含义 | 默认端点 |
| --- | --- | --- |
| `sequence` | 已记录的时间、流程或论证顺序 | 实心箭头 |
| `causes` | 来源明确支持的因果关系 | 实心箭头 |
| `activates` | 来源明确支持的激活 | 实心箭头 |
| `inhibits` | 来源明确支持的抑制 | T 形端点 |
| `transports` | 物质、电荷或信息运输 | 实心箭头 |
| `associates` | 相关、结合或未定向关联；不自动等于因果 | 无箭头 |
| `measures` | 测量或读出关系 | 实心箭头，宜配合标签 |
| `contains` | 组成或层级包含 | 空心箭头 |
| `labels` | 标注引线 | 无箭头 |

如果同一箭头样式承担多种含义，使用文字标签或图例消除歧义。

## 4. 测量记录与派生值

测量值保存在来源内部：

```json
"measurements": {
  "m-control": {
    "value": 17.4,
    "unit": "%",
    "x": "Control",
    "error_low": 0.4,
    "error_high": 0.4,
    "error_type": "95% CI",
    "conditions": "n=3 independent devices",
    "locator": "Table 2, row Control"
  },
  "m-missing": {"value": null, "unit": "%", "x": "Not measured"}
}
```

- `value:null` 表示未报告或缺失，不等于 0。
- 单位必须显式给出；无量纲量使用 `unitless`、`fold change` 等准确说明。
- 误差棒必须说明 SD、SE、CI、分位数或其他定义，并保留独立重复单位和条件。
- 图面数字优先使用 `metric` 节点或图表的 `measurement_ref`，不要重复手工输入。
- 派生值必须真正由代码计算，并在 `changes` 中记录公式、操作数、单位和来源。不要把模型心算结果伪装成原始测量。若案例禁止新增分析，只呈现来源已报告的派生值。

## 5. 节点类型

所有节点需要 `id,type,x,y,w,h`；非装饰科学对象需要 `source_refs`。

| type | 关键字段与用途 |
| --- | --- |
| `text` | `text,role,claim_ref,font_size_pt,fill,stroke,align,valign,bold`；主线文本必须有 `claim_ref`，普通注释按内容回指来源 |
| `metric` | `measurement_ref,label,precision,template`；数值和单位直接来自测量记录 |
| `icon` | `icon,label,entity_id,accent,icon_fill`；用于可编辑的简化科学实体 |
| `shape` | `shape:rect/circle/ellipse/path`；自定义 `path` 需要局部 `d` 和 `view_box` |
| `stack` | `layers:[{label,fill,weight}],orientation`；用于器件或材料层级，不暗示未声明的比例 |
| `chart` | `chart_type,series` 或热图矩阵；只绘制实际数据，不支持空白占位图 |
| `legend` | `for:<chart-id>` 自动继承系列颜色和标记，避免手工图例漂移 |
| `image` | `path,label,scale_bar`；保留原始图像对象、尺寸、比例尺校准和出处 |

内置 `icon`：`cell,tissue,molecule,membrane,dna,protein,particle,catalyst,device,sample,flask,microscope,droplet,leaf,light,electron,magnet`。它们是示意图符，不是解剖结构、晶体结构或实验外形的证据。需要特定结构时使用 `shape:path` 按来源重建；无法支持的视觉对象应明确记录限制，不能用无关图标替代。

装饰节点必须设置 `role:"decoration"` 和 `decorative:true`，不得用装饰豁免隐藏科学断言。

## 6. 图表

### 柱状图、折线图和散点图

```json
{
  "id": "result-chart",
  "type": "chart",
  "role": "result",
  "entity_id": "response",
  "source_refs": ["S1"],
  "chart_type": "line",
  "x": 100, "y": 25, "w": 45, "h": 40,
  "x_label": "Time", "x_unit": "h",
  "y_label": "Response", "y_unit": "fold change",
  "y_axis_label": "Response (fold)",
  "show_values": true,
  "show_missing": true,
  "series": [
    {
      "label": "Treatment",
      "color": "#0072B2",
      "marker": "circle",
      "points": [
        {"measurement_ref": {"source": "S1", "id": "m0"}},
        {"measurement_ref": {"source": "S1", "id": "m1"}}
      ]
    }
  ]
}
```

- `bar` 的 `x` 为类别，默认包含零基线；`line/scatter` 的 `x` 为数值。
- `line` 按给定顺序连接相邻的已报告点，遇到 `null` 断线，不跨缺失值插值。`show_missing:true` 在相应 x 位置标记 `NA`。
- `scatter` 只画点；`line` 画线段和点。不会自动拟合、平滑或添加统计显著性。
- `show_values` 控制数值标签；`y_axis_label/x_label` 可为长单位提供紧凑但准确的显示文本。
- 多系列默认显示图例，并用颜色和 marker 冗余编码。独立 `legend` 使用 `for` 自动继承。

### 热图

热图使用 `rows,columns,values`。每个数值单元格采用 `{"measurement_ref":...}`，`null` 显示缺失纹理。`scale:"sequential"` 或 `"diverging"`；发散标度需合理设置 `vmin,vcenter,vmax`。单位、色条和行列标签必须保留。不会插值或重排矩阵。

## 7. 图像和比例尺

`image` 节点用于真实显微图、照片或实验图像，不允许用整页截图冒充可编辑摘要。原生像素尺寸由 Pillow 核实。比例尺示例：

```json
"scale_bar": {
  "measurement_ref": {"source": "S-image", "id": "scale-20um"},
  "source_pixel_length": 125,
  "precision": 0
}
```

`source_pixel_length` 是原始图像中对应测量长度的像素数。渲染宽度随原图显示比例计算。没有校准信息时不要生成比例尺；需要比例尺但无法校准时，设置 `requires_scale_bar:true` 并将状态保留为部分完成。当前接口不支持裁剪或图像增强；如需这些操作，应在工作目录另行记录参数、处理代码和原始文件哈希。

## 8. 边、锚点和不确定性

边支持 `geometry:straight/curve/elbow`、`bend_mm`、`label`、`color`、`certainty`。默认端点各留 0.8 mm 间隙，可用 `start_gap_mm/end_gap_mm` 调整。

```json
{
  "id": "method-to-result",
  "from": "method",
  "to": "result",
  "relation": "causes",
  "source_refs": ["S1"],
  "from_anchor": [1, 0.8],
  "to_anchor": [0, 0.5],
  "geometry": "straight"
}
```

锚点是节点框内归一化坐标 `[0..1,0..1]`。`uncertainties` 使用 `id,description,affected_ids,status`；节点和边通过 `uncertainty_refs` 采用虚线提示。核心结论不确定时，应在可见文本中保留限定，而不只依赖虚线。

## 9. 修改与复核

优先修改 JSON 规范后重新生成，以同步更新图表、图例、来源映射和预览。手工在 Illustrator/Inkscape 中调整 SVG 时，必须将实际改动写回 `changes`，并重新导出和核查；否则规范与最终 SVG 会分叉。每次修改记录版本、对象、原因和实际工具。科学内容和视觉检查分别记录，不能用结构 QA 替代逐条来源审计。
