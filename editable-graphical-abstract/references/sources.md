# 方法与设计来源

以下来源用于工作流设计，检索日期为 2026-12-11。没有复制这些项目的代码；本 Skill 的场景规范、渲染器和检查器按赛题要求单独实现。

## 图形摘要设计

- Jambor HK, Bornhäuser M. *Ten simple rules for designing graphical abstracts*. PLOS Computational Biology, 2024, 20(2): e1011789. [DOI](https://doi.org/10.1371/journal.pcbi.1011789)。已读取全文。采用其中关于明确主线、统一图标风格、少量真实数据、阅读方向、箭头语义、简洁文本、定性与定量色彩、可编辑矢量和反馈修订的建议。本文同时指出图形摘要不能替代论文全文，因此本 Skill 保留精确来源和必要限定，而不承诺单图自足表达全部研究细节。

## 公开 Skill

- [`sai-tv/academic-figures`](https://github.com/sai-tv/academic-figures)，读取 `master/SKILL.md`。仓库元数据标示 MIT。借鉴原生 SVG、描述性对象 ID、图层、字体与画布检查和多布局思路。其面向快速原型和数据占位的流程未直接照搬；本题要求真实数据与真实导出。
- [`fmschulz/scientific-illustrations-skill`](https://github.com/fmschulz/scientific-illustrations-skill)，读取 `main/skill/SKILL.md`。仓库元数据标示 MIT。借鉴精确标签清单、来源 brief、逐轮批评、来源记录和“不可用时不得声称矢量完成”的失败处理。本 Skill 不使用其图像生成和 Penpot 依赖。
- [`K-Dense-AI/scientific-agent-skills` 的 `scientific-visualization`](https://github.com/K-Dense-AI/scientific-agent-skills/blob/main/skills/scientific-visualization/SKILL.md)，读取 `main` 版本。其 Skill frontmatter 标示 MIT。借鉴诚实数据编码、缺失与不确定性、颜色冗余、原生 SVG 文本与路径的取舍、导出后检查，以及“自动检查不是科学/可访问性/期刊合规认证”的边界。

这些来源的某些通用默认值并不直接成为本 Skill 的规则。例如多候选图、固定期刊尺寸、Penpot 或特定期刊模板，都必须服从实际案例契约和评测环境。

## 赛题直接依据

- [本题官方指南](https://play.bohrium.com/challenge/graphical-abstract-7030fff2/guide)
- [本题官方 API](https://play.bohrium.com/api/challenges/graphical-abstract-7030fff2)
- [Agent 提交流程](https://play.bohrium.com/api/docs/agent-workflow)
- [竞赛与提交](https://play.bohrium.com/api/docs/compete-and-submit)

本 Skill 的 100 分评分维度、文本提交限制、Harbor 路径、执行预算、真实预览和原始结果契约来自用户提供的 2026-12-09 题面快照。正式提交前应检查官方更新；本文件不补造未公开的评分档位、隐藏案例或扣分公式。
