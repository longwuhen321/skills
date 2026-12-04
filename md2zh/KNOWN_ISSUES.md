# KNOWN_ISSUES — 已知问题与修复记录

> 排查需修改 `scripts/*.py` 的问题时读取本文件。
> 如何追加：新条目直接复制文件顶部的【追加模板】（HTML 注释块），把模板替换为本次
> 修复内容即可——模板所在位置就是插入位置（最新条目之前），无需理解结构。
> 条目按时间倒序排列（新 → 旧）：最新修复在最前，紧随模板之后（排查时最先看到最近修复）。
> 不删除旧条目。

---

<!-- ============================ 追加模板（新修复记录写在这里） ============================
如何追加：把本注释块整体复制到它所在的位置（即「历史条目」列表顶部、最新条目之前），
将下方占位内容替换为本次修复的实际内容。条目按时间倒序（新 → 旧），最新条目在最前。
日期用系统当前时间：
Windows: Get-Date -Format "yyyy-MM-dd"；Linux/macOS: date +%F
===========================================================================

## [YYYY-MM-DD] 问题简述
- **现象**：...
- **根因**：...
- **修复**：`scripts/xxx.py` 何处、怎么改
- **排查方法**：下次如何快速定位/验证

============================================================================
追加模板结束——复制时删除上方/下方的分隔注释与本说明，只保留替换后的正式条目
============================================================================ -->

## [2026-10-16] 相邻图片替代文本下划线跨标签误配（已修复）

- **现象**：多张相邻带链接图片位于同一段时，未翻译的原始块也可能触发 crossed protected marker pairs，导致正常图片无法通过块验证。
- **根因**：强调标记栈只按标记字符分组，图片替代文本中文件名的下划线被跨独立链接/图片标签配对，生成本来就交叉的元数据。
- **修复**：`scripts/md2zh_pipeline.py` 仅在生成配对元数据时加入当前链接/图片标签作用域；不改变 SEG/PROTECT、token 值、可译表面或验证器。`scripts/test/selftest.py` 增加相邻图片身份渲染、合法嵌套强调和交叉标记仍拒绝的回归。
- **排查方法**：先验证原始 template 是否也失败，再检查 token 的 pair_id/pair_role 与结构作用域。恢复旧任务前必须证明源 SHA、unit/token 值、块表面和分块指纹完全不变，保留旧 state/manifest/accepted 证据；不自动刷新不匹配的哈希或重启其他 accepted 块。

## [2026-10-16] 嵌套列表续行被误判为缩进代码（已修复）

- **现象**：嵌套列表的四空格以上正文续行被整个保护，部分两位序号下的子列表也未进入翻译表面；提取结果仍报告零模糊区域。
- **根因**：`protected_line_indexes` 直接以整行缩进判断代码，未扣除非引用列表的正文列缩进。
- **修复**：`scripts/md2zh_pipeline.py` 跟踪非引用列表容器的正文列，按相对缩进识别代码；引用容器保持既有行为。真正缩进代码、围栏代码及 SEG/PROTECT、确定性渲染和完成门禁不变。`scripts/test/selftest.py` 新增嵌套有序/无序列表续行、两位序号、列表内外真实代码保护，以及含行内代码/公式/链接的 CRLF 字节级还原回归。
- **排查方法**：运行完整离线自测；对照源中嵌套列表续行与翻译块可见段，不能只依据 `ambiguous_count=0` 判断覆盖完整。真实树任务的前后保护行差异仅限七篇的 126 行（含两行图片），其余 174 篇及真实 Lua 代码保护范围未变。

## [2026-08-11] 配置可执行、同名归档覆盖及 cleanup 可绕过完整审阅（已修复）

- **现象**：读取 Python 配置时可能执行导入或函数调用；同名 task-id 再次归档可能覆盖旧结果；任务只要块状态 accepted 就能 cleanup，缺失 merge/render/verify/review 或 review 产物时仍可能归档。
- **根因**：配置使用执行式解析；归档目标直接复用 task-id；任务状态没有四阶段完成模型与产物哈希绑定，review artifact 曾被当成可选项。
- **修复**：`scripts/config_literal.py`、`check_config_sync.py` 与 `md2zh_pipeline.py` 统一使用 AST + `ast.literal_eval` 并拒绝所有非普通字面量赋值；归档冲突追加唯一后缀且不覆盖/不裁剪；新增 `completion.json`、`mark-reviewed` 及 merge/render/verify/review 四阶段哈希门禁，review 文件缺失或任一产物变化时 cleanup 必须失败。`scripts/package_check.py` 同步加入发布前敏感路径和值检查。
- **排查方法**：运行 `scripts/test/selftest.py`，重点确认 AnnAssign/副作用配置、同名归档、缺 review artifact、过期 review 哈希与 packaging 用例；遇 cleanup 拒绝时先检查 `completion.json` 四阶段、对应文件是否存在及哈希是否匹配，不要手工绕过门禁。

## [2026-08-03] 含弯引号的目录名在 PowerShell 双引号字符串中被误解析（已知行为）

- **现象**：`NSH “Built-In” Applications` 这类含弯引号（`“”`）的目录路径放进 PowerShell 双引号字符串（`"$outRoot\NSH “Built-In” Applications\..."`）时报 `ParserError: UnexpectedToken`，`New-Item`/`Copy-Item` 失败。
- **根因**：PowerShell 把 `“` `”` 也当作字符串定界符，弯引号内容被拆成位置参数。
- **修复**：无脚本改动（环境行为）。执行约定：含弯引号的路径拼接用**单引号字符串 + 变量拼接**（`$outRoot + '\NSH “Built-In” Applications\...'`）；已写入 SKILL.md「翻译执行注意事项」。
- **排查方法**：PowerShell 报 `UnexpectedToken`/`PositionalParameterNotFound` 且路径含中文弯引号时即此类。

## [2026-08-03] cleanup-run 拒绝清理：state 不在任务目录内（已知行为）

- **现象**：`cleanup-run` 报 `refusing to clean an invalid block run path`，任务目录残留无法自动清理。
- **根因**：`md2zh_pipeline.py` `cleanup_run` 校验 `path_is_within(state_path, task_dir)`——state.json 放在任务目录外（如系统 TEMP）时校验失败；只有 state/blocks 等中间产物位于 `<skill-directory>/debug/intermediate/<task-id>/` 内才允许清理。
- **修复**：执行约定：extract 的 `--state`/`--blocks` 放任务目录内（`intermediate/<task>/`），随任务清理；已写入 SKILL.md「翻译执行注意事项」。
- **排查方法**：cleanup 报 `invalid block run path` 时检查 state 文件路径是否在 `<task-id>/` 内（`manifest.state_path`）。

## [2026-08-03] validate-block 报 "introduced Markdown syntax"：译文引入反斜杠/转义字符（已知行为）

- **现象**：译文含字面 `\`（如经 PowerShell 写入的 `\u201c`）时 validate 报 `unit-xxxx introduced Markdown syntax outside protected markers`。
- **根因**：`validate_no_introduced_syntax` 检查译文是否引入原文没有的 Markdown 语法字符（`\`、`*`、`[` `]` 等）。PowerShell 双引号字符串不解析 `\uXXXX` 转义，`\u201c` 以字面 6 字符写入文件 → 反斜杠被判定为新语法。
- **修复**：执行约定：译文用中文引号（`“”`）直接书写，不写 `\u` 转义；`apply_translations.py` 用 utf-8-sig 读映射（容错 BOM）；已写入 SKILL.md「翻译执行注意事项」。
- **排查方法**：validate 报 `introduced Markdown syntax` 时，检查译文内容行的反斜杠来源（shell 转义 vs 原文保护标记）。

## [2026-08-03] validate-block 报 "empty translation"：SEG 内容行译文为空（已知行为）

- **现象**：某内容行映射为空字符串时 validate 报 `unit-xxxx has an empty translation`。
- **根因**：`parse_block_surface`/`validate_block` 契约要求每个 SEG 内容行都有非空译文——空译文会被视为契约违规（防止翻译丢行）。
- **修复**：执行约定：每个 SEG 内容行**必须有译文**（无可见文本的块直接复制 input 为 output，不写空映射）；已写入 SKILL.md「翻译执行注意事项」。
- **排查方法**：validate 报 `empty translation` 时查对应 SEG 号的内容行是否被映射为空串。

---

（更多条目待追加：遇到非一次性错误并修复后，按顶部模板追加。）
