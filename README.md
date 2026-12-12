# 郑州大学第二期 · 赛题 05：制作可编辑的科研图形摘要

本仓库是**郑州大学第二期分站赛第 5 题**的参赛作品（参赛内容是可被加载的 Skill，不是预制答案）。

- 题目：`graphical-abstract-7030fff2`（制作可编辑的科研图形摘要）
- 作品入口：[`editable-graphical-abstract/SKILL.md`](editable-graphical-abstract/SKILL.md)
- 作品目录：[`editable-graphical-abstract/`](editable-graphical-abstract/)

## 这个 Skill 做什么

把论文、实验记录、表格、数据和原始图像整理成**单页、分层、文本可编辑的科研图形摘要**，并产出：

| 产物 | 说明 |
| --- | --- |
| `graphical_abstract.svg` | 分层 + 原生文本对象的可编辑矢量源图 |
| `graphical_abstract.png` / `.pdf` | 由最终 SVG 真实导出的预览（300 DPI，页面物理尺寸精确） |
| `source_map.json` | 每个科学对象的来源定位、哈希与对象映射 |
| `provenance.json` | 渲染器/导出后端版本、输入输出哈希、字体、文本适配记录 |
| `qa_report.json/.md` | 来源、主张、实体、关系、测量、版式、导出、复核状态 |
| `result.json` | 保留原始 `case_id` 与完整 `output_contract` |

## 特点

- **证据约束**：每个非装饰科学对象必须有 `source_refs`，主线文字回指 `claim_ref`，连线必须匹配来源三元组，定量标记回指 `measurement_ref`；反向因果、错值、混单位、未同步文句会被检查器拒绝。
- **确定性渲染**：JSON → 分层 SVG 纯标准库生成，重复运行 SVG 字节一致、PNG 像素一致。
- **导出可降级**：CairoSVG → rsvg-convert → Inkscape → 已验证的 ImageMagick → pdftoppm → 内置 Pillow 后端；容器没有 SVG 引擎时也能产出真实 PNG/PDF。
- **异常有记录**：文本溢出按固定顺序自动降级（缩字号 → 紧行高 → 硬断 → 略低于最小值 → 省略号），每次偏离写入 `provenance.json` 并由 QA 复算成错误或警告。
- **跨领域示例**：材料界面柱状图、受体机制折线（含缺失值断点），均为**合成材料**，明确标注不是正式案例或研究结果。

## 快速开始

```bash
python3 editable-graphical-abstract/scripts/ga_render.py \
  --spec editable-graphical-abstract/examples/synthetic/spec.json \
  --output-dir /tmp/ga-example --formats svg,png,pdf

python3 editable-graphical-abstract/scripts/ga_validate.py \
  --spec editable-graphical-abstract/examples/synthetic/spec.json \
  --output-dir /tmp/ga-example --formats svg,png,pdf
```

依赖：Python 3.10+（SVG 与 PDF 容器仅用标准库）；PNG 栅格化与字体度量需要 Pillow。完整用法、限制与异常处置见 [`SKILL.md`](editable-graphical-abstract/SKILL.md) 与 [`references/`](editable-graphical-abstract/references/)。

## 说明

- 仓库内全部为 UTF-8 文本资源，不含运行时二进制成果、正式案例答案、隐藏测试或凭据。
- 示例中的实体、关系与数值均为合成，用于演示调用方法与测试故障注入，不代表任何真实研究结论。
