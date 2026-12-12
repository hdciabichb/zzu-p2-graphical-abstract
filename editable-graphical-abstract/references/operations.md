# 运行、导出、异常与维护

## 1. 依赖与环境探测

SVG 生成仅需要 Python 3.10+ 标准库。其他能力按实际环境探测：

| 能力 | 首选 | 备用/限制 |
| --- | --- | --- |
| 字体度量 | Pillow + fontconfig (`fc-match`) | 无 fontconfig 时按 Windows/macOS/常见 Linux 字体路径解析（`Pillow+system-font`）；无 Pillow 才退回保守字符估算，且必须检查最终渲染 |
| PNG/PDF | CairoSVG | `rsvg-convert`、Inkscape、ImageMagick（须以 `-version` 确认，Windows 自带 `convert.exe` 会被跳过）、PDF 已生成时用 `pdftoppm` 生成 PNG；全部缺失时用**内置后端** `builtin-pillow` / `builtin-raster-pdf` |
| PNG 解码、非空检查、原图尺寸 | Pillow | 无 Pillow 时只能进行有限文件头检查；`image` 节点明确要求 Pillow |
| PDF 页数和页面尺寸 | 内置 MediaBox 解析（无需外部工具） | 解析失败且无 `pdfinfo` 时才记录未检查 |
| 文本/PDF 来源抽取 | UTF-8 读取、`pdftotext` | 抽取失败时人工检查真实 PDF，保留未核查状态 |

先读取评测提供的 `environment/resources.yaml` 和实际可执行文件，不假定本机环境等于评测容器。脚本不联网、不写入凭证。只有在任务授权和网络/包资源允许时才安装依赖，例如 `python3 -m pip install --user cairosvg`；安装失败不是伪造预览的理由。

可在工作目录执行：

```bash
python3 - <<'PY'
import importlib.util, shutil
for name in ('PIL', 'cairosvg'):
    print(name, bool(importlib.util.find_spec(name)))
for name in ('fc-match','rsvg-convert','inkscape','convert','pdfinfo','pdftotext','pdftoppm'):
    print(name, shutil.which(name))
PY
fc-match Arial
```

## 2. 标准调用

以下示例假设 Skill 已安装到 `/skills/weekly-skill`，实际输入在 `/input`。其他环境使用 Skill 文件夹的相对路径，不要硬编码作者目录。

```bash
python3 /skills/weekly-skill/scripts/ga_render.py \
  --spec /app/work/spec.json \
  --source-root /input \
  --output-dir /app/output \
  --formats svg,png,pdf \
  --dpi 300

python3 /skills/weekly-skill/scripts/ga_validate.py \
  --spec /app/work/spec.json \
  --source-root /input \
  --output-dir /app/output \
  --formats svg,png,pdf \
  --dpi 300 \
  --review /app/work/review.json
```

格式、尺寸和 DPI 以实际案例契约为准。`--basename` 可修改默认的 `graphical_abstract` 文件名，但契约指定其他名称时应使用契约名称并保留所需附加文件。

渲染器先写真实 SVG、规范快照和 `source_map.json`，再尝试导出。因此导出失败时仍保留可编辑阶段成果，并返回非零状态。不要用 `set -e` 让后续 QA 和 `result.json` 生成被跳过。

导出顺序固定为 CairoSVG → rsvg-convert → Inkscape → 已验证的 ImageMagick → `pdftoppm` → 内置后端。内置后端把最终 SVG 用 Pillow 栅格化，再把栅格封装成页面尺寸精确的单页 PDF；`provenance.json` 的 `exports[].backend` 与 `render_details.vector` 会说明每个格式是否矢量化。

### 2.1 文本适配策略

`ga_render.py` 默认 `--text-policy fit`：先缩字号到声明的最小值，其次收紧行高，再允许超长单词硬断，然后允许略低于最小值，最后用省略号并丢弃放不下的行；每次偏离写入 `provenance.json` 的 `text_fit_findings`。`ga_validate.py` 用严格模式独立复算同一文本框，`truncated`/`overflow` 记为错误、`below-minimum`/`hard-break` 记为警告。`--strict-text` 可恢复“溢出即失败”，适合修改模板后的回归测试。

## 3. 输出文件

| 文件 | 内容 |
| --- | --- |
| `graphical_abstract.svg` | 单页、分层、原生文本和对象的可编辑源图 |
| `graphical_abstract.png` | 按物理尺寸和 DPI 生成的真实预览，检查像素尺寸和非空内容 |
| `graphical_abstract.pdf` | 单页真实 PDF，检查 MediaBox/页面尺寸和渲染 |
| `graphical_abstract.spec.json` | 本次生成的完整规范快照 |
| `source_map.json` | 来源定位、哈希、对象映射、要求和不确定性 |
| `provenance.json` | 渲染器/Python/导出后端版本、输入输出哈希、失败与改动 |
| `qa_report.json/.md` | 结构、来源、布局、导出和复核状态；不是科学认证 |
| `result.json` | 原 `case_id`、完整原 `output_contract`、状态、产物、来源、不确定性和改动 |

案例契约要求其他可编辑格式时，按环境真实能力生成并检查，不能把 SVG 改扩展名冒充。源文件中嵌入的显微图像仍是可移动/替换的栅格对象，不应宣称整幅内容已矢量化。

## 4. 实际复核记录

复制 `assets/review_template.json` 到工作目录，在实际完成后填写：

```json
{
  "reviewer_type": "agent",
  "human_verified": false,
  "scientific": {
    "status": "passed-with-limitations",
    "method": "Rendered-mark to source assertion/measurement audit",
    "notes": "List exact unresolved source or qualifier issues"
  },
  "visual": {
    "status": "passed",
    "method": "Opened final PNG and PDF rasterization at target size",
    "notes": "Record inspected canvas, fonts, overlaps and missing-data display"
  }
}
```

只有真实人类完成复核时才能使用 `reviewer_type:"human"` 和 `human_verified:true`。Agent 可以记录自己的来源与视觉检查，但不能把它写成人类验证。未打开真实图面时保持 `not-recorded`。

## 5. 结果契约

准备只含附加字段的草稿，然后调用：

```bash
python3 /skills/weekly-skill/scripts/ga_result.py \
  --case /input/case.json \
  --draft /app/work/result_draft.json \
  --output-dir /app/output \
  --status complete
```

脚本会用原始输入覆盖草稿中的 `case_id` 和 `output_contract`，并再次解析写出的 JSON 验证二者完全相等。产物列表根据实际文件、字节数和 SHA-256 重建。

- `complete`：契约成果齐全，自动 QA 非失败，科学和最终图面复核均已记录为 `passed` 或 `passed-with-limitations`。
- `partial`：存在可用的 SVG/预览或来源图，但仍有缺失格式、未解决警告、证据缺口或未复核项。
- `failed`：核心任务无法完成；仍须保留原始契约字段、失败原因和已生成的真实文件。

不要删除原始契约中看似不需要的字段，也不要把自拟的 `output_contract` 当成原始值。

## 6. 异常处置

| 异常 | 必须采取的动作 | 禁止做法 |
| --- | --- | --- |
| 数值缺失 | 使用 `null`、断线/NA 或文字说明；保留来源和不确定性 | 填 0、插值、编造合理值 |
| 实体歧义 | 对照同义词、上下文和原始图注；核心歧义未解时标 `partial` | 根据领域标签任选一种 |
| 关系不确定 | 降级为来源实际支持的谓词，使用虚线和限定文字 | 把相关/顺序升级为因果 |
| 文本溢出 | 精简非必要文字、调整区域或换布局；重新测量和预览 | 截断科学限定、逐字符断词、缩到不可读 |
| 字体缺失/替换 | 用 `fc-match` 查实际字体，记录替换，重新排版和导出 | 只改字体名称而不检查宽度与字形 |
| 画布超限 | 按契约调整布局，检查节点和连接线，不擅自改变页面尺寸 | 用 viewBox 裁掉超出内容 |
| 图例/单位冲突 | 从测量和系列重新生成图例及标签 | 手工改图例掩盖数据问题 |
| PNG/PDF 失败 | 查看 `provenance.json` 的真实后端错误，换已安装后端或修复授权内依赖 | 改扩展名、空白图、声称已渲染 |
| PDF 抽取失败 | 使用真实 PDF 阅读/渲染工具，记录人工定位 | 假定有文本答案层或编造摘录 |
| 结果 JSON 无效 | 保留独立图稿，使用 `ga_result.py` 原子重写并回读 | 为通过检查删除原契约字段 |

渲染失败或 QA 失败时读取具体对象 ID 修复。保留最近一次有效检查点到 `/app/work`，不要用未验证的新版本覆盖唯一成果。

## 7. 预算与检查点

正式案例有 900 秒和 64 次模型请求预算。建议：

1. 首先解析契约和工具，尽早写出证据图及规范。
2. 生成一个科学内容完整的 SVG 和真实预览，立即运行 QA 并保存。
3. 默认最多两轮针对性修正：先科学错误，再溢出/遮挡/字体，最后视觉细节。
4. 不为形式上的多方案消耗主要预算；只有用户要求时才生成额外候选。
5. 最后重新导出、复核、写 `result.json`。模型请求用于整批材料分析，不为每个对象单独调用。

## 8. 开发测试和维护

```bash
python3 scripts/ga_selftest.py --output /tmp/selftest_report.json
python3 scripts/ga_replay.py \
  --spec examples/synthetic/spec.json --formats svg \
  --output /tmp/replay_report.json
python3 scripts/check_submission.py /path/to/submission
```

`ga_selftest.py` 使用两个明确标注的合成案例，动态测试散点、热图和源图像比例尺，并注入反向关系、错误数值、混合单位、未同步主线文字、文本溢出、缺失证据和缺失预览。它验证检查器能发现这些已形式化的问题，不证明所有科学内容都正确，也不构成官方对照结果。

维护时：更新规范版本与 `RENDERER_VERSION`；运行两个示例、故障注入和全格式导出；检查文档命令与实际参数一致；记录真实后端版本；不得把正式案例、隐藏测试、官方输出或凭证写回 Skill。
