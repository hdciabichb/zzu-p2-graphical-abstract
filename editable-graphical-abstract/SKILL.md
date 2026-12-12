---
name: editable-graphical-abstract
description: 将论文、实验记录、表格、数据和原始图像组织为单页、可编辑、可核验的科研图形摘要（Graphical Abstract/TOC graphic）。用于用户要求制作、修改或导出包含研究问题、方法、核心结果和结论的图形摘要，以及 Harbor 案例中的 graphical_abstract 工单；支持分子、细胞、材料、器件、样本、机制、空间关系和真实数据图。也用于“editable scientific graphical abstract”“evidence-linked visual abstract”等请求。不用于只需独立统计图、多页 PPT、无来源装饰海报、单纯位图润色或不要求单页可编辑摘要的任务。
---

# 可编辑科研图形摘要

把**科学证据 → 主线与关系 → 单页视觉编码 → 可编辑源文件 → 真实导出 → 独立核验**作为同一工作流。最终图面必须实际表达研究问题、方法、核心结果和结论；不能只生成绘图代码、空白占位图或 PNG。

## 必读资源

开始设计前读取：

1. `references/scientific-encoding.md`：证据边界、实体/空间/关系、数据与图例、版式和科学审计。
2. `references/specification.md`：JSON 字段、节点/边/图表、测量引用、主张引用和修改规则。
3. `references/operations.md`：依赖探测、命令、结果契约、异常和维护。

需要复用坐标时读取 `assets/layouts.json`；需要公平对照或公开方法依据时读取 `references/evaluation.md` 与 `references/sources.md`。所有相对资源均从本 Skill 安装目录解析，不依赖作者个人路径。

## 不可违反的科学与交付约束

- 实际 `task.md`、`case.json`、原始材料和 `output_contract` 是任务权威。案例规定的文件名、格式、画布、DPI、图例、比例尺和条件优先于默认主题。
- 不根据领域标签或常识补造实体、机制、数值、单位、比例尺、误差、显著性或结论。相关不能升级为因果，流程先后不能写成作用机制。
- 每个非装饰科学对象必须有 `source_refs`；主线文本必须有 `claim_ref`；每条关系必须匹配来源 `assertions`；每个定量标记必须回指 `measurement_ref`。
- 数值缺失使用 `null`、断点或 `NA`，不等于 0，不插值。没有真实数据时不生成 plot placeholder，改用有来源的定性结果或标记部分完成。
- `figure03` 或案例指定的原始生物学来源必须按原图、图注及条件核对，不能用相似机制替代。
- 不把整页截图、嵌入 PNG 的 SVG 或文本转路径称为可编辑图稿。真实显微图/照片可以作为有出处的独立图像对象保留，并记录校准与处理。
- PNG/PDF 必须由最终 SVG 真实导出并重新打开检查。导出失败、未复核或契约不完整时，不得声称 `complete`。

## 1. 解析契约与运行环境

正式 Harbor 运行时：

1. 读取 `/input/case.json`、`/input/task.md` 及全部实际材料；工作文件放 `/app/work`，最终成果放 `/app/output`。
2. 原样保存 `case_id` 和完整 `output_contract`。逐项整理必需格式、文件名、字段、页面尺寸、分辨率、可编辑形式和案例特有辅助信息，写入规范的 `requirements`。
3. 按题面提供的位置读取 `environment/resources.yaml`；探测 Python、Pillow、字体、PDF 解析和 SVG 导出后端。不要假定本机工具在评测容器中可用。
4. 检查剩余模型请求和时间。默认只制作一个证据完整的候选，预留最终导出、视觉复核和 JSON 修复时间。

其他环境使用用户指定的输入/输出目录。只有获得任务授权时才安装缺失依赖；不得写入凭证或依赖未说明的网络服务。

## 2. 建立证据与主线记录

阅读真实 PDF、表格、数据和图像，不使用预写答案。将材料整理到 `/app/work/spec.json`：

1. **四段主线**：为 question、method、result、conclusion 选择实际可见节点及来源。结论保留研究对象、条件和不确定性。
2. **来源**：每个来源记录 `path,locator,excerpt,kind`，尽可能精确到页/区域、图/面板、表/行/单元格或数据键。
3. **文本主张**：来源 `claims` 保存 `display_text,statement,qualifier`；主线文本通过 `claim_ref` 回指，后续改写必须同步审核。
4. **实体与关系**：来源 `entities` 统一同义名称；`assertions` 保存 `subject,predicate,object,qualifier`。节点用 `entity_id`，边用受控 `relation`，方向不得颠倒。
5. **测量**：在来源 `measurements` 中保存值、单位、类别/x、条件和误差定义。派生值必须实际计算并记录公式，不能伪装成原始测量。
6. **不确定性**：记录缺失、歧义、冲突、假设、未解析来源和人工确认状态；核心问题未解决时降低图面结论或标记 `partial`。

先保存规范、证据缺口和契约清单作为早期检查点，再投入视觉细节。

## 3. 设计单页场景

- 根据研究关系选择横向流程、匹配对照、中心机制或自定义结构。不要机械套四栏，不用多页 PPT 或海报替代摘要。
- 让入口、阅读顺序和核心结果清晰；对齐比较条件，保持共同基线和一致尺度。连接线不得穿过文本、数据或关键实体。
- 使用 `assets/theme.json` 的统一字体、颜色和线宽。定性、顺序和发散数据采用不同色彩逻辑，并配合直接标签、形状、线型或纹理。
- 节点 ID 稳定且具有语义。背景与装饰使用 `decorative:true`，科学内容不得借此豁免来源。
- 简化图符只表达来源允许的实体。特定化学结构、解剖、器件几何或空间关系用自定义矢量 path 按来源重建；无法重建时记录限制。
- 图例由数据系列派生。柱状图保留零基线；折线在缺失处断开；热图保留行列标签、单位和色条。比例尺必须有原始像素校准。

规范字段和可用图标详见 `references/specification.md`。

## 4. 渲染与真实导出

正式安装位置的默认调用为：

```bash
python3 /skills/weekly-skill/scripts/ga_render.py \
  --spec /app/work/spec.json \
  --source-root /input \
  --output-dir /app/output \
  --formats svg,png,pdf \
  --dpi 300
```

按实际契约调整格式、文件名和 DPI。渲染器首先保存：

- `graphical_abstract.svg`：分层、原生文本和对象的可编辑源图；
- `graphical_abstract.spec.json`：本次规范快照；
- `source_map.json`：来源定位、哈希及对象映射。

随后生成真实 PNG/PDF 和 `provenance.json`。导出按固定顺序尝试 CairoSVG → rsvg-convert → Inkscape → ImageMagick（仅在版本横幅确认是 ImageMagick 时使用，避免撞上 Windows 自带的 `convert.exe`）→ `pdftoppm` → **内置后端**。内置后端用 Pillow 直接栅格化最终 SVG（`builtin-pillow`），再把该栅格封装成单页 PDF（`builtin-raster-pdf`，页面物理尺寸精确、内容为预览用位图）。因此即使容器里没有任何 SVG 引擎，也仍能产出真实可打开的 PNG/PDF；`provenance.json` 会如实记录每个格式的实际后端、字体文件和是否矢量化。可编辑矢量源永远是 `graphical_abstract.svg`，PDF 只是渲染预览。

文本不再因溢出直接失败：渲染器按“缩字号到声明最小值 → 收紧行高 → 允许单词内硬断 → 略低于最小值 → 省略号”的顺序降级，每次偏离都写进 `provenance.json` 的 `text_fit_findings`，并由 `ga_validate.py` 转成对应对象 ID 的警告或错误。需要“溢出即失败”的 CI 场景可加 `--strict-text`。

默认最多两轮针对性修正：先修科学错误，再修溢出、遮挡和字体，最后修视觉细节。每次修订前保留最近有效检查点，最终预览必须由最终 SVG 重新导出。渲染器返回非零时仍要检查已保存成果并继续 QA，不要因 shell `set -e` 跳过失败记录。

## 5. 自动 QA 与实际复核

先复制 `assets/review_template.json` 为 `/app/work/review.json`。完成初版后运行：

```bash
python3 /skills/weekly-skill/scripts/ga_validate.py \
  --spec /app/work/spec.json \
  --source-root /input \
  --output-dir /app/output \
  --formats svg,png,pdf \
  --dpi 300 \
  --review /app/work/review.json
```

自动 QA 分别检查来源、主张、实体/关系、测量、布局、SVG 可编辑性、PNG 和 PDF。修复所有错误；警告必须逐项判断并记录，不能用文件存在代替科学正确。

随后实际打开最终 PNG，并在需要时用 `pdftoppm` 栅格化 PDF 检查：

1. 四段主线是否可见，阅读路径和视觉焦点是否合理。
2. 实体、层级、位置、箭头谓词/方向/限定是否与来源一致。
3. 数值、类别、单位、误差、图例、缺失值和比例尺是否一致。
4. 是否有遮挡、裁切、逐字符断词、过小字号、字体替换、空白图或低对比度。
5. SVG 中是否仍有独立文本、实体、连接和图例对象，能否进行局部修改。

在 `review.json` 中记录实际方法和未解决项。Agent 可以记录自己的科学与视觉复核，但不得设置 `human_verified:true`。没有图像查看能力时保持 `visual:not-recorded`，最终只能为 `partial`。

## 6. 写出原始结果契约

从 `assets/result_draft_template.json` 准备附加字段，随后运行：

```bash
python3 /skills/weekly-skill/scripts/ga_result.py \
  --case /input/case.json \
  --draft /app/work/result_draft.json \
  --output-dir /app/output \
  --status complete
```

`ga_result.py` 会用原始输入恢复 `case_id` 和完整 `output_contract`，按真实文件重建产物清单，并回读验证 JSON。不得删除或改写原契约字段。

状态判据：

- `complete`：案例契约成果齐全，QA 非失败，科学与最终视觉复核均记录为 `passed` 或 `passed-with-limitations`，不确定性已披露。
- `partial`：有可编辑或预览成果，但仍有证据、格式、警告或复核缺口。
- `failed`：核心任务无法完成；仍保留原契约字段、失败原因和已生成的真实文件。

最终输出通常包括 SVG、契约要求的 PNG/PDF、规范快照、`source_map.json`、`provenance.json`、`qa_report.json/.md` 和 `result.json`。案例要求其他可编辑格式时，使用环境真实能力生成并验证，不得改扩展名冒充。

## 7. 异常处置原则

- **数值缺失**：保留 `null` 和断点/NA，不填 0。
- **实体歧义**：核对上下文和原始图注；核心歧义未解时标 `partial`。
- **文本溢出**：先精简文字、调整区域或换布局。渲染器会自动降级并在 `text_fit_findings` 记录；只要该对象出现 `truncated`/`overflow`，QA 记为错误，必须改布局或文字后重跑，不得把省略号当成已解决。
- **字体替换**：记录实际字体，重新测量、排版、导出和复核。
- **画布超限**：修改布局，不用 viewBox 裁掉内容，不擅改契约尺寸。
- **图例/单位冲突**：从测量与系列重新生成，不手工掩盖。
- **导出失败**：查看 `provenance.json` 中每个后端的真实错误；内置 Pillow 后端仍失败时（例如无 Pillow）才允许报告缺失格式，不生成空白预览或虚假成功记录。
- **JSON 失败**：保留独立图稿，用契约脚本原子重写并回读。

详细诊断见 `references/operations.md`。

## 8. 限制

内置图符是示意图，不保证特定结构的科学真实性。自动摘录匹配、三元组和测量检查不能证明全部语义蕴含，复杂跨页条件和图像内容仍需实际复核。对比度、灰度和字体检查不是期刊合规或可访问性认证。确定性 SVG 不保证模型每次抽取相同科学语义。当前脚本不替代原生 PPTX/Office 编辑器，也不从无标定位图恢复比例尺或精确数据。

内置光栅后端只支持本渲染器实际生成的 SVG 子集（rect/circle/ellipse/line/path 的 M/L/C/Q/Z、data URI 图像、text/tspan、单层 marker）；遇到其他元素会报错而不是静默留白。它生成的 PDF 是预览用位图，不含可选文字或矢量路径；需要矢量 PDF 时使用 CairoSVG/rsvg-convert/Inkscape。字体按 fc-match → 系统常见字体路径（Windows/macOS/Linux）解析，找不到真实字体会退回保守字符宽度估算，此时 SVG 排版与实机字体仍可能有差异，必须目视复核最终 PNG。

## 9. 最小示例与开发验证

两个示例均为**合成材料，不是正式案例或研究结果**：

```bash
python3 scripts/ga_render.py \
  --spec examples/synthetic/spec.json \
  --output-dir /tmp/ga-example --formats svg,png,pdf
python3 scripts/ga_validate.py \
  --spec examples/synthetic/spec.json \
  --output-dir /tmp/ga-example --formats svg,png,pdf
python3 scripts/ga_selftest.py --output /tmp/ga-selftest-report.json
```

`examples/EXAMPLES.md` 给出完整调用。开发测试覆盖材料柱状图、生物机制折线、散点、热图、源图像比例尺、缺失数据、反向边、错值、错单位、未同步主线文字、溢出、缺证据、缺预览、重复运行和原始契约保留。它们不构成官方对照或得分证据；公平对照协议见 `references/evaluation.md`。
