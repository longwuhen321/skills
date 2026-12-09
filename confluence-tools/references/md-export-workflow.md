# Markdown 导出流程

## 强制读取条件

执行 `md_export.py` 的单页、页面树或空间导出前，必须完整读取本文件。
读取后先向用户说明：“已读取 `references/md-export-workflow.md`，将按分页、附件和安全路径规则执行。”

## 命令入口

```bash
"<python_path>" -X utf8 "<SKILL_DIR>/scripts/md_export.py"
"<python_path>" -X utf8 "<SKILL_DIR>/scripts/md_export.py" --page-id <ID> [--recursive|--no-recursive] [--output <目录>]
"<python_path>" -X utf8 "<SKILL_DIR>/scripts/md_export.py" --space <KEY> [--output <目录>]
```

## 转换结果

- `mathblock` → `$$...$$`，`mathinline` → `$...$`，兼容旧 mathjax 宏。
- code 宏 → 语言围栏；原生 `toc` 和 Easy Heading 目录宏直接省略；
  note/info/warning → 引用块。
- 未知宏保留可读正文，并附带 HTML 转义的原始 Confluence XHTML 注释；
  注释中的 `--` 转为 `&#45;&#45;`。
- `ri:url`、外链图片和未知宏正文中的独立 URL 保留。
- 原生链接保留 `ac:plain-text-link-body` 的 CDATA 文字；带锚点时使用源页实际渲染的
  href，并核实目标 HTML ID。导出的同页锚点也链接到服务器原页，避免误用 Markdown
  自动生成的标题 ID。候选不唯一或定位失败时保留标签和未解析定位信息，整体返回非零。
- 仅有页面标题、没有 ID 且不带锚点的原生页链接继续保留显示文字，不猜测 URL。
- 代码和公式使用占位符穿过正文空行规范化；代码恢复后禁止再次全局整理空行。
- 单列且每格只有代码块的表格按行拆成独立围栏代码块；多列或代码与说明混合的表格按
  “第 N 行 + 列标签 + 内容”纵向展开，避免 Typora 把 HTML 标签和 Shell 变量渲染为正文或公式。
- 多列纯文本表格继续输出 GFM 管道表格；不规则含代码表格按实际单元格顺序展开，立即提示并在结束时汇总。

## 输出结构

```text
<输出根>/
└── <页面标题>/
    ├── <页面标题>.md
    ├── <页面标题>.assets/        # 页面有附件图片时才创建
    └── <子页面标题>/             # 递归导出时保留层级
        └── <子页面标题>.md
```

- 页面目录默认只使用页面标题。
- 同一导出层级存在同名标题，或标题清理后发生目录名冲突时，冲突组内全部页面改用
  `<页面ID>_<页面标题>`；脚本立即提示冲突页面 ID，并在运行结束时汇总，禁止静默覆盖。
- 页面标题和附件名移除路径字符、尾随点/空格；Windows 保留名加安全前缀。
- 附件文件名使用附件 ID + basename，并验证解析路径仍在页面 assets 目录内。
- 跨页附件按 `ri:attachment` 内的 `ri:page` 查找所属页；标题引用必须在所属空间唯一定位，
  不能回退到当前页同名附件。完成 ID 前缀消歧后再次检查全部目录名，仍冲突时在写页前失败。
- 下载链接设置 `download=true` 并保留其他查询参数，流式计算原件字节数和 SHA-256；
  有原件大小元数据时必须一致。先写临时文件，验证后替换目标，失败不覆盖已有导出附件。
- 下载失败时在 Markdown 保留说明，并使整体任务返回失败。

## 范围和分页

- 无参数运行时从 `export_config.default_page` 或 `export_config.space` 读取默认范围；
  两者不能同时设置。
- `--page-id`：导出单页；`--recursive` 时递归导出后代并嵌套目录。
- `--space`：空间索引已经包含全部页面，按平铺方式每页导出一次；不得对每页再次递归。
- 显式 `--page-id` 或 `--space` 覆盖对应的默认范围；同一次执行不允许页面和空间范围同时生效。
- 页面、子页面和附件列表必须通过公共分页器拉取全量；HTTP 或 JSON 错误直接失败，
  不把截断结果当作成功。
- `--output` 覆盖 `export_config.output_dir`；支持相对和绝对路径。
- 每页原始 storage 保存到 `logs/export/`，用于诊断但不代替导出结果校验。
- 附件 ID、名称、版本、大小、原件哈希和未解析锚点写入本次日志目录的
  `export_verification.json`，不放入 Markdown 交付目录。此哈希记录描述下载结果；
  与导入源文件的比对、历史原件证据复用另按页面树流程核验，不宣称已自动完成。
