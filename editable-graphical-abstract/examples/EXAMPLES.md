# 合成调用示例

这些文件只用于演示和开发测试，**不是平台正式案例、正式答案、已发表研究结果或对照输出**。两个示例中的实体、关系和数值均为合成。

## 示例一：材料界面与柱状图

从 Skill 根目录运行：

```bash
python3 scripts/ga_render.py \
  --spec examples/synthetic/spec.json \
  --output-dir /tmp/ga-material-example \
  --formats svg,png,pdf

python3 scripts/ga_validate.py \
  --spec examples/synthetic/spec.json \
  --output-dir /tmp/ga-material-example \
  --formats svg,png,pdf
```

预期生成 `graphical_abstract.svg/.png/.pdf`、`graphical_abstract.spec.json`、`source_map.json` 和 `provenance.json`；验证后生成 `qa_report.json/.md`。PNG/PDF 由环境里第一个可用的后端产生（CairoSVG/rsvg-convert/Inkscape/ImageMagick/pdftoppm），都不可用时用内置 `builtin-pillow` + `builtin-raster-pdf`；实际后端写在 `provenance.json` 的 `exports[].backend`，不应假定与作者机器一致。示例输入见 `synthetic/case.json`，附加结果草稿见 `synthetic/result_draft.json`：

```bash
python3 scripts/ga_result.py \
  --case examples/synthetic/case.json \
  --draft examples/synthetic/result_draft.json \
  --output-dir /tmp/ga-material-example \
  --status partial
```

这里使用 `partial`，因为示例没有随附实际科学/视觉复核记录。若复制复核模板并如实完成 Agent 复核，可在 QA 中使用 `--review`；不得把合成内容的结构通过写成真实研究已被验证。

## 示例二：受体机制、折线和缺失值

```bash
python3 scripts/ga_render.py \
  --spec examples/synthetic-biology/spec.json \
  --output-dir /tmp/ga-biology-example \
  --formats svg,png,pdf

python3 scripts/ga_validate.py \
  --spec examples/synthetic-biology/spec.json \
  --output-dir /tmp/ga-biology-example \
  --formats svg,png,pdf
```

8 h 的测量为 `null`，最终图应显示断点和 `NA`，而不是连接 4 h 与 24 h 或生成插值。该示例用于测试不同领域、不同图型和缺失数据，不提供真实生物学证据。

## 一键开发检查

```bash
python3 scripts/ga_selftest.py --output /tmp/ga-selftest-report.json
```

测试报告只说明当前代码对上述合成输入和故障注入的实际表现，不包含官方成绩或基础 Agent 增益。若某台机器的真实字体比模板假设更宽，渲染器会按记录的顺序自动缩字号/换行并在 `provenance.json` 的 `text_fit_findings` 里列出对象；`ga_validate.py` 会把真正被截断的对象报成错误，需要改布局而不是忽略。
