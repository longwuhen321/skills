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

## [2026-12-04] 预审把代码示例当作页面标签、公式和附件

- **现象**　包含 `<br>`、`$x$` 或 Markdown 图片示例的技术文档被拒绝。较长的反引号围栏和波浪线围栏内还可能出现虚假的脚注或公式诊断。
- **根因**　附件检查扫描了整个候选文档，公式预审与导入器各自识别围栏。对 storage 全文匹配标签时，代码宏的 CDATA 也进入了宏计数和残留检查。
- **修复**　共用代码边界，仅在正文中定位本地图片，直接从原文计算行列。storage 校验按实际标签和注释检查宏、裸标签及公式残留。
- **排查方法**　将相同示例分别放入代码和正文。核对代码原文、真实缺图的行列、数学宏数量，以及实际未闭合的 LaTeX 围栏。8 项新增回归与原有 306 项全部通过。

## [2026-12-04] 导入代码围栏丢失源语言并误转义反斜杠

- **现象**　两个 C++ 和一个 Bash 围栏的语言均变成 `none`，Bash 中的反斜杠在代码宏内变成字面文本 `&#92;`。
- **根因**　原流程从 Markdown 转出的高亮 HTML 反推语言，并在 CDATA 内再次转义反斜杠。后续 HTML 清理也可能命中代码示例中的标签。
- **修复**　`md_import.py` 从源围栏直接取语言和正文，在普通正文转换后生成代码宏。已有折叠阈值及 HTML 代码块处理继续沿用。
- **排查方法**　从 XML 读回代码宏语言与正文，逐字符核对缩进、反斜杠、换行、字面标签及 CDATA 结束符。样本的 11 个围栏已通过源码核对。

## [2026-11-21] 写后状态、恢复附件与链接导出缺少完整核验

- **现象**：PUT 成功响应直接成为完成记录；超时无法区分是否已提交。导出丢失纯文本
  链接标签或锚点，跨页图片可能取到当前页同名附件。仅检查 Markdown 和页面正文的恢复
  会漏过本地图片或远端附件版本变化；目录添加 ID 前缀后还可能再次碰撞。
- **根因**：导入和升级各自处理写响应，缺少共享写后核验；恢复记录未绑定完整输入与附件；
  导出未处理 plain-text-link-body、实际渲染锚点和附件所属页。
- **修复**：公共正文写入核对源身份/父级/版本/哈希，回读后才返回实际版本；响应不明先核实，
  不盲重试。导入复用该逻辑，保留显式 force 的单次版本重试。检查点升级为格式 2，绑定
  完整输入快照、verified 正文和引用附件元数据；新建 pending 不自动重试。发布记录在每次
  核实写入后刷新，专用转换待审或远端偏移阻止旧流程整页覆盖。
  导出恢复并转义链接文字，按渲染 href 和目标 HTML ID 核验锚点；跨页附件严格解析所属页。
  下载保留版本参数并请求原件，先写临时文件、核对大小及计算 SHA-256，再替换目标。
  最终目录名仍冲突时在写页前失败。
- **公式补充**：共享兼容模块定位 color 后直接跟随 tilde/dot/hat/text 的风险形式及颜色模型
  参数，要求人工核实作用域；不统一加载 color、不自动改写颜色语义。现有支持写法保持。
- **排查方法**：区分 verified、not_committed、conflict、uncertain；对照检查点中的源快照、
  verified 与 verified_attachments，以及导出日志中的原件哈希和未解析定位。静态诊断
  不代替渲染；不通过删除哈希或待审标记绕过恢复与发布记录检查。
- **验证范围**：基线 301 项、自测增加至 332 项全部通过；独立 mock HTTP 的 10 个实际
  场景通过，覆盖响应丢失、附件中断恢复、源/远端漂移、跨页附件、锚点和目录二次冲突。
  历史实样 14 条修复前公式全部触发定位，修复后全部通过已知规则。未连接真实服务器，
  未新做 MathJax、浏览器或性能验证；renderer_validation 仍为 not_run。

## [2026-11-06] 扩展依赖映射不全，部分可解析公式仍丢失结构语义

- **现象**：合法的 `\geqq`、`\leqq` 等命令在未加载扩展时报告未定义；扩展声明出现在
  使用之后仍可能通过静态检查。部分 `array` 列格式及插件 `multicolumn` 虽不报错，
  却丢失列宽、列间内容、重复对齐或跨列信息。
- **根因**：原规则仅覆盖 5 个 `AMSsymbols` 命令，只扫描命令、不识别扩展环境；已有
  `require` 未检查先后顺序。默认 Safe 还可能忽略媒体扩展加载，插件预载和核心条件
  存在差异；API 转换成功或解析无错误不足以证明符号及布局语义正确。
- **修复**：`scripts/math_compat.py` 增加 268 个命令映射与 3 种环境映射，
  `AMSsymbols` 从 5 个补至 244 个（新增 239 个，含 `geqq/leqq`），精确清单仅在代码维护。
  增加声明顺序、复杂 `array` 列格式、自定义环境及已知不兼容命令/文档指令的复核；
  保留原有 `multicolumn` / `cline` 阻断。媒体扩展保留声明转换并注明预载条件，
  `renderer_validation=not_run`；color 作用域、插件默认宏和交互扩展写入条件支持说明。
  同步兼容规则、脚本开发规则和回归用例，不新增配置、CLI 参数或运行时网络依赖。
- **排查方法**：对照宏正文与插件转换后的最终 TeX，分别用未预载、显式依赖及插件默认
  配置解析；检查符号、作用域、行列与跨度。声明存在不等于已生效，必要时核实 Safe
  策略及浏览器实际加载状态，不通过全局替换把合法扩展命令改为近似符号。
- **验证范围**：修改前基线 284 项、修改后 301 项自测通过；部署资源哈希与核查基线一致，
  342 项解析比对及 32 项行内/块宏的不保存转换预览通过，预览最终 TeX 的 64 项解析结果
  与已核实的 MathML 一致（含 Safe 条件下媒体扩展不可用的预期结果）。
  页面存在多版本 MathJax 引用，但尚无运行时证据证明混载是原始错误
  的原因；未完成全页浏览器视觉或性能验收。本次只维护技能，不回溯修改服务器页面。

## [2026-10-13] Markdown 导入丢失脚注正文，代码中的等号被误作高亮

- **现象**：`[^标签]: 正文` 导入后脚注正文消失；含公式的脚注可能被公式数量校验拦截，
  纯文本脚注则可能静默丢失。同一行多个 `flag==0` 等行内代码可被跨段配成高亮，
  生成交叉嵌套的 `<strong>` / `<code>` 标签。
- **根因**：Markdown 转换未启用 `markdown2` 的 `footnotes` 扩展，脚注定义被当作普通
  链接定义处理；高亮转换未保护完整代码区域。反斜杠清理也未完整保护
  `code` / `pre`，可能继续改写代码中的字面反斜杠。
- **修复**：`scripts/md_import.py` 启用脚注扩展；高亮转换完整保护 `code`、`pre`、
  已有宏和图片，反斜杠清理同步保护完整代码区域。`scripts/md_preflight.py` 复用已安装
  `markdown2` 的脚注解析，阻断缺定义、重复或规范化 ID 碰撞、空定义和未引用定义；
  记录源脚注摘要，并与实际 storage 中的目标、引用次数和正文对照。公式继续使用现有
  数量及兼容门禁；正常重复引用允许，合法源 Markdown 不改写，无新配置或 CLI 参数。
- **排查方法**：查看 `review.json` 的 `FOOTNOTE_DEFINITION_*` 规则、`footnotes` 摘要
  和 `storage_validation` 内的 `footnote_integrity`；正文与引用不能只按数量验收。
  运行 `selftest.py` 的脚注正文／公式／代码、异常定义和高亮保护回归。
- **验证范围**：现有 Python 3.12 下基线 279 项、修改后 290 项完整自测通过，新增 11 个
  测试方法；配置所用 Python 3.10 下受影响的 90 项通过。Python 3.10 的完整基线原有
  16 项因测试使用 Python 3.11 起提供的 `unittest.TestCase.enterContext` 报错，本次未扩展范围
  修改这些测试。Python 3.12 仅以进程级 `PYTHONPATH` 复用已安装依赖，未改配置或安装包。
  最终代码在禁止网络调用条件下复测原书 25 份 Markdown（5 份含脚注），全部通过，
  153 个源文件哈希未变；未执行服务器写入、浏览器显示或加载性能验证，
  `renderer_validation=not_run`。关闭预审时未新增脚注强制门禁。

## [2026-10-12] 数学插件改写大括号矩阵后残留孤立的右定界符

- **现象**：合法的 `\left\{\begin{matrix}...\end{matrix}\right.` 在原生数学宏中报
  `Missing \left or extra \right`；原稿、storage 和 API HTML 的表面回读均可通过。
- **根因**：数学插件 `com.tensixtwo.conf.latexmath` 5.1.16 在生成最终 TeX 时将左大括号
  与矩阵改为 `cases`，却留下 `\right.`；实际错误在客户端解析该输入时出现。
- **修复**：`scripts/math_compat.py` 增加 `MATH_COMPAT_MATRIX_LBRACE`，仅识别左大括号、
  正确配对的 `matrix` 和隐形右定界符，将该左定界符改为等价 `\left\lbrace`。
  支持同一公式多个命中和嵌套环境，保留注释、转义、宏身份及其他内容；不处理普通集合、
  正常闭合定界符、`array` 等其他环境。预审、导入、升级继续共用该模块，无新配置或参数。
- **排查方法**：从 `body.view` 的 `script[data-latex-markup]` 提取最终 TeX，与宏正文对照；
  用不保存页面的转换接口核对候选，不能只搜索 API HTML 中的错误提示文字。
  数量配对仅为筛查，还需核对定界符和环境的实际作用域。
- **验证范围**：原基线 270 项自测通过，新增 9 项回归覆盖真实系数公式、多个命中、嵌套
  环境、幂等、注释与代码保护、三个共享入口及写入前校验。合法源文件、CLI、配置和
  非数学内容保持原契约；已知规则与插件转换检查不等于浏览器显示或公网性能验证，
  未运行目标渲染器时仍记录 `renderer_validation=not_run`。

## [2026-09-22] 合法 LaTeX 在目标数学宏中报未定义命令，已有原生宏未检查兼容性

- **现象**：`mathblock` / `mathinline` 报 `Undefined control sequence`，典型命令为
  `\dfrac`、`\operatorname`；格式检查或 API 更新成功后，仍可能存在扩展和特殊矩阵问题。
- **根因**：Markdown 格式有效不代表目标 MathJax 2.7.9 的扩展已加载；导入原样写入命令，
  旧公式升级流程又跳过已有原生宏正文，缺少三个入口共用的兼容规则。
- **修复**：新增 `scripts/math_compat.py` 与 `references/math-compatibility-rules.md`。
  在生成 storage 时处理分式、算子、圆弧、反向省略号及已知扩展依赖；保留合法源文件。
  预审单独报告格式与兼容性；升级覆盖已有原生宏，确认候选也复查。`multicolumn`、
  `cline` 和自定义宏等阻断并报告人工复核位置，不推广历史个例矩阵改写。
- **排查方法**：查看 `review.json` 的 `format_status` / `math_compatibility` 或升级 debug
  的 `math_compatibility.json`；再按公式位置核对原文和目标渲染器条件。
  离线用例见 `TestMathCompatibilityRules` / `TestMathCompatibilityIntegration`，覆盖
  三入口、代码保护、参数作用域、扩展幂等及写入前阻断。静态通过不表示实际渲染完成。

## [2026-08-13] md_export：HTML 表格包裹代码块导致 Typora 标签泄漏与 Shell 变量误渲染

- **现象**：导出单列表格内的多个 Confluence `code` 宏后，Typora 直接显示 `</code></pre></td>` 等 HTML 标签，代码行列错乱；`$FRC`、`$PARAM_FILE` 和 `#` 等 Shell 内容脱离代码块后被误作数学公式或 Markdown 语法。
- **根因**：旧 `_protect_complex_tables` 将任何含 `<pre>/<code>` 的表格整体保留为 HTML；Typora 对 `<table><pre><code>` 组合不能稳定解析，代码占位符还原后又把多行载荷塞回 HTML 表格，最终破坏标签和代码边界。GFM 管道表格本身也不能容纳多行围栏，因此不能直接改成普通 Markdown 表格。
- **修复**：`scripts/md_export.py` 在 markdownify 前按结构展开含代码表格：单列且每格只有一个代码块时按行拆成独立围栏；多列或混合内容时按“第 N 行 + 表头/第 N 列”纵向展开；合并单元格或行宽不一致时仍按原单元格顺序保留内容，并即时提示、末尾汇总。纯文本表格继续走 GFM，不含代码的其他复杂宏表格保持原有 HTML 兜底。
- **排查方法**：导出 Markdown 出现 `<table`、`</code>` 等标签正文，或 Shell 变量在表格区域触发数学错误时，检查 storage 是否为表格单元格内嵌 `code` 宏；selftest 的 `test_single_column_code_macro_table_preserves_order_and_shell_text`、`test_multi_column_code_table_expands_vertically` 和 `test_irregular_code_table_flattens_without_losing_cells` 覆盖。

## [2026-08-12] 空格公式在 Markdown 表格中泄露为文本或被 emphasis 拆坏（已修复）

- **现象**：`$ \boldsymbol{x}_{n} $` 等公式在 Confluence 表格中显示原始美元符和 LaTeX；下划线可能先被 Markdown 转成 `<em>`，导致公式结构破坏。块公式中的嵌套 `$...$` 还可能被重复转换为 `mathinline`。
- **根因**：旧行内公式规则只接受紧凑 `$x$`，对称空格未在 Markdown 转换前保护；块宏生成后又进入行内公式扫描；上传前没有源文件、storage 和宏数量的统一门禁。
- **修复**：`common.py` 提供共享行内公式识别与内容修复；`md_import.py`、`math_upgrade.py` 支持对称空格并修复公式内 emphasis，生成的块宏先占位保护；新增 `md_preflight.py`，默认生成审核副本并在远端写入前完成公式、附件、XHTML、宏数量和残留校验。高置信度单边空格只改副本，模糊写法继续阻断。
- **排查方法**：检查 `review.json` 的公式计数、修复项和 `storage_validation`；运行 `TestMdPreflight`、表格空格公式、块公式嵌套美元符回归，并将实际远端 `mathinline` / `mathblock` 数量与审核副本逐页对账。

## [2026-08-12] 树续传 checkpoint 被日志清理删除，裸 br 被 Confluence 拒绝（已修复）

- **现象**：旧 checkpoint 执行 `--resume` 时可能在读取前消失；包含表格换行的页面上传返回 400：`Unexpected close tag </td>; expected </br>`。
- **根因**：importer 初始化无条件清理整个 `logs`，可能删除传入的旧计划目录；通用 XHTML 平衡器按 HTML void 元素容忍 `<br>`，但 Confluence storage 要求 `<br/>`。
- **修复**：`md_import.py` 的 resume 入口在初始化阶段关闭日志清理；Markdown 转 storage 时把 `br/hr` 规范为自闭合形式；`md_preflight.py` 增加 Confluence void 元素专用门禁。
- **排查方法**：运行 checkpoint 保留测试与 `test_markdown_line_break_is_confluence_xhtml_self_closing`；遇到 storage 400 时检查 `before_upload.html` 是否有裸 `<br>` / `<hr>`。

## [2026-08-12] 目录中的标题行内公式被拆散或错位（已修复）

- **现象**：正文标题显示正常，但 Confluence 9.2.1 的目录宏遇到标题内 `mathinline` 后会把公式字符拆成相距很远的片段；同一标题改成字面 `$...$` 后目录可正常渲染。数学升级脚本还会把人工修复的标题 `$...$` 再转回宏。
- **根因**：`md_import.py` 对全文统一执行 `$...$ → mathinline`，未区分 H1~H6；`math_upgrade.py` 只保护标签本身而非完整标题内容，其零残留校验也把标题中的有意 `$...$` 视为失败。导入、升级之间缺少统一的标题公式语义。
- **修复**：`scripts/common.py` 新增公共标题行内公式归一化，仅在 H1~H6 中把 `mathinline` / 旧行内 mathjax 宏还原为字面 `$...$`；`md_import.py` 在最终 storage 清理后调用；`math_upgrade.py` 在通用转换前修复旧标题宏、完整保护标题、调整宏数量校验与变更统计，并在残留检查中只豁免标题区域。正文公式宏逻辑保持不变。
- **排查方法**：目录公式异常时先查看 storage 的 H1~H6 内是否含 `ac:name="mathinline"`；运行 `scripts/test/selftest.py`，重点检查标题导入+toc、旧标题宏修复、零残留豁免、二次升级幂等及导出往返用例。

## [2026-08-11] 页面歧义、查询错误和过期内容可能写错页面或覆盖新版本（已修复）

- **现象**：同名页面会直接更新第一个候选，`--parent-id` 未真正消除歧义；查询异常可能被当成页面不存在后继续创建；409 重试和公式 `--confirm` 可能提交旧正文；附件或子页失败仍返回成功；递归只处理前 200 项、空间导出重复子树；未知宏、外链图片、代码宏空行或同名路径可能丢失/被改写。
- **根因**：页面查找只有“找到/没找到”两态且未按真实父级过滤；更新流程未绑定源版本/哈希；批量路径分别吞掉异常且缺公共分页器；导出在还原代码后继续全局归一化，命名只做字符清洗；未知宏与 `ri:url` 没有可逆降级；配置仍由 `exec` 执行，依赖与发布敏感项也缺统一门禁。
- **修复**：`md_import.py` 增 `FOUND / NOT_FOUND / ERROR`、父级/`--page-id` 消歧、源版本绑定和仅导入 409 可显式 `--force` 的单次重试；`math_upgrade.py` 确认前复取版本+SHA256且变化必停、零残留默认门禁和 alignment 幂等；`common.py` 提供公共分页器；`md_export.py` 统一非递归空间核心、代码占位空行处理、page ID 目录与附件 containment、`[toc]` 闭环、未知宏正文+原始 XHTML 注释及 `ri:url`/外链图；所有未处理失败令 CLI 非零。配置改 `config_parser.py` 的 AST + `ast.literal_eval`，并新增依赖/发布门禁和树计划 checkpoint `--resume`。
- **排查方法**：运行 `scripts/test/selftest.py`，重点查看 `test_regressions.py` 的多候选/三态、409、stale confirm、附件失败入口退出码、分页、未知宏/外链图、路径 containment、resume、依赖与 packaging 对抗用例；真实运行先执行 `python -X utf8 scripts/dependency_check.py` 和配置同步门禁，任何查询/附件/批量错误或非零退出码都不得当作成功继续。

## [2026-08-05] load_config 漏组装 export_config 分组：md_export 配置永远不生效

- **现象**：config.py 补写了 `export_config`（output_dir=绝对路径），但导出仍输出到默认相对目录 `confluence_export`；`python -c "import config"` 能看到配置，`load_config()` 却返回 `export_config=None`。
- **根因**：`scripts/common.py` `load_config()` 的 return dict 只组装了 4 个分组（common/import/upgrade/debug），**漏了后来新增的 `export_config`**——md_export 的 `cfg.get('export_config', {})` 永远拿到空 dict 走代码默认值。selftest 未暴露：TestMdExport 用 `patch('md_export.load_config', return_value=MOCK_CFG)`，mock 配置里有 export_config，绕过真实加载路径。
- **修复**：`scripts/common.py` `load_config()` return 增加 `'export_config': ns.get('export_config', {})`，docstring 同步为"五个分组"。
- **排查方法**：config.py 有配置但脚本行为像没读到（用默认值）时，先 `load_config()` 打印分组是否齐全，再查 `common.py` 的 return 组装是否漏了新分组；selftest 有 `test_load_config_returns_export_config` 覆盖（真实写临时 config.py 走 load_config 全路径）。
- **教训**：新增配置分组时，`common.py` 的 `load_config()` 组装、`config.example.py` 模板、SKILL.md 配置向导三处要同步——本 bug 正是"模板与向导已同步、加载器漏了"的典型。

## [2026-08-05] md_export：toc 宏嵌在 h1 内被并成一行、空 pre 导出为空代码围栏、ac:link 内链丢失

- **现象**：导出 rcS 页面（73597027）后：① `[toc]` 目录失效——md 中出现 `# [toc] 前提：`（toc 与标题合并成一行，Typora 要求 `[toc]` 独占一行才渲染目录）；② 4 个空代码围栏（``` 空 ```）——页面上是作者留白用的空等宽块，用户误以为"折叠的代码丢失"；③ 内链丢失——"查看： 。"处 `ac:link` 链接文字消失（`<ac:link><ri:page ri:content-title="rcS脚本解读"/></ac:link>`）。
- **根因**：① 原始 storage 为 `<h1><ac:structured-macro ac:name="toc" .../><br/>前提：</h1>`——toc 宏嵌在 h1 **内部**，`_convert_macros` 用占位 `<div>` **原位替换**，markdownify 把 h1 内全部内容合并输出一行；② 页面含 `<pre><br /></pre>`（无文本的空 pre），markdownify 转成空代码围栏；③ `ac:link` 宏（内链/外链/附件/用户）完全未处理，标签被 markdownify 剥掉后文字也丢。
- **修复**：`scripts/md_export.py`——① toc 分支：占位 div 不再原位替换，父元素非 document/body 时 `parent.insert_before(div)` + `macro.decompose()`，`[toc]` 独占一行；② 新增 `_drop_empty_pres`（`pre.get_text(strip=True)` 为空 → decompose），在 `_convert_macros` 前调用；③ 新增 `_convert_links`：`ac:link` → `<a>` 标签（markdownify 转 markdown 链接），ri:url → 外链、ri:page/ri:child-page → 有 content-id 生成 `${base_url}/pages/viewpage.action?pageId={id}`、无 id 保留标题文本、ri:attachment/ri:user 保留兜底文本；显示文本优先 `ac:link-body`。
- **排查方法**：md 出现 `# [toc] xxx`（toc 与标题同行）、` ``` ` 后紧跟 ` ``` ` 的空围栏、正文中链接文字消失（原文 `<ac:link>` 结构）即此类；selftest 有 `test_toc_inside_h1_stays_on_own_line` / `test_empty_pre_dropped_no_empty_fence` / `test_ac_link_page_with_id_to_markdown_link` / `test_ac_link_page_without_id_keeps_title` / `test_ac_link_url_with_body_to_markdown_link` 覆盖。

## [2026-08-04] debug 清理失效：时间戳目录扫描不到 + 完整路径排序误删最新快照

- **现象**：`debug/import` 子目录累积 43 个仍不清理（`keep_recent=20` 形同虚设）；改为递归扫描后 `debug/export` 最新快照被误删（export 目录时间戳最新却被当"最旧"优先删）。
- **根因**：两处——① `_get_timestamp_dirs` 只列 `debug_root` 直接子目录（`import/`/`upgrade/`/`export/` 3 个），时间戳目录嵌套在其下**从未被统计**；叠加原清理需"大小超 **且** 数量超"双条件，实际从不触发；② 递归修复后按**完整路径**排序，功能子目录字母序（`export`<`import`<`upgrade`）优先于时间戳，`export` 目录总排最前被误删。
- **修复**：`scripts/debug_utils.py`——清理触发改"大小/数量**二选一**即清理"（从最旧删到都达标，保留下限 keep_recent）；`_get_timestamp_dirs` 改 `os.walk` 递归扫描 `YYYYMMDD_HHMMSS` 格式目录；排序改按时间戳名（`sort(key=basename)`）。
- **排查方法**：debug 目录长期不清理时，先确认时间戳目录是否嵌套在功能子目录下（旧版只扫一层）；删除异常时检查排序键是否混入路径前缀；selftest 有 `test_cleanup_debug_by_count_when_size_ok` / `test_get_timestamp_dirs_sorted_by_name_across_subdirs` 覆盖。

## [2026-08-04] md_export：表格单元格含代码块 → GFM 围栏破坏表格结构（导出乱码）

- **现象**：md_export 导出含代码表格的页面（apriltag 方案精准降落实测），Typora 打开表格乱码——行列错乱、`|` 被误判列分隔；md 中表格单元格出现 ` ``` ` 围栏横跨多行。
- **根因**：GFM/Typora 表格单元格不能含多行围栏代码块。markdownify 把表格内的 `<pre><code>` 直接输出为围栏（` ``` `），围栏横跨单元格结构；代码内 `|`（如 `||`）未转义，进一步破坏列分割。
- **修复**：`scripts/md_export.py` 当时新增 `_protect_complex_tables`（宏/图片转换后、markdownify 前调用）：含 `pre`/`code`/`ac:` 的表格整体保留为原始 HTML，纯文本表格走 GFM 且单元格文本 `|` → `\|`；同时修正占位符还原顺序。后续发现 Typora 对 HTML 表格嵌套代码块仍不可靠，此临时兜底已由 2026-08-13 的“含代码表格纵向展开”方案取代。
- **排查方法**：导出的 md 中表格单元格出现围栏、HTML 标签或行列错乱即此类；当前由 `test_single_column_code_macro_table_preserves_order_and_shell_text`、`test_multi_column_code_table_expands_vertically`、`test_table_pipe_escaped_in_gfm` 覆盖。

## [2026-08-04] ==高亮== 正则误配 base64 图片 padding，`<strong>` 进入 src 属性 → 导入 400

- **现象**：含内嵌 base64 图片（`![](data:image/png;base64,...== "title")`）的页面导入报
  `400 Error parsing xhtml: Unexpected character '<' (code 60) in attribute value`；
  调试 HTML 中 `<img src="data:...base64<strong>"`，`<strong>` 混入 src 属性值
  （Altitude Mode (Fixed-Wing) 页面实测，首次 --dir 导入 12 页仅此页失败）。
- **根因**：`_convert_highlight_marks` 的 `==高亮==` 正则 `==([^\n]*?)==` 把 base64
  data URI 的 `==` 结尾（base64 padding）当作高亮标记；同一行内两个 base64 图片的
  `==` 被配对成高亮，中间整段（含 `<img>` 标签）被包成 `<strong>` 并写进 `src`
  属性，生成畸形 XHTML，Confluence 拒绝解析（报错特征：code 60 = 裸 `<` 出现在属性值）。
- **修复**：`scripts/md_import.py` `_convert_highlight_marks` 的 re.split 保护模式增加
  `<img\b[^>]*>` 分支（与既有宏/代码保护一致），`<img>` 标签整体跳过高亮转换；
  该函数在 `_convert_md_links` 之前执行，img 随后由后者正常处理（data: URI 保留原始引用）。
- **排查方法**：导入 400 报 `Unexpected character '<' (code 60) in attribute value` 且
  md 含 base64 内嵌图片时，查 `debug/import/*/before_upload.html` 是否 `<strong>` 出现在
  `<img src="...">` 属性内；selftest 有 `test_highlight_marks_ignore_base64_padding` 覆盖。

## [2026-08-03] 自闭合宏（toc 目录宏）破坏保护段分割，图片被吞不转换

- **现象**：TECS 页面（73596957）导入后 3 张图片不显示，storage 中 `<ri:attachment>` 引用
  数少于 md 中图片数；页面顶部有 toc 宏时 `_convert_md_links` 只转换了部分图片。
  源 md 是标准 `![alt](path)` 语法，导入无失败报告。
- **根因**：toc 宏是**自闭合**标签 `<ac:structured-macro ac:name="toc" .../>`，没有
  `</ac:structured-macro>` 闭合标签。宏保护正则 `.*?</ac:structured-macro>`（非贪婪）从
  自闭合宏开始匹配到**后面第一个成对宏**（如 mathinline）的闭合标签，把中间所有内容
  （含图片）误判为"宏内部"而跳过转换。自闭合宏由 2026-08-02 新增的 toc 自动目录功能引入。
- **修复**：`scripts/md_import.py` 4 处（`_convert_math_blocks` / `_convert_code_blocks` /
  `_convert_md_links` / `_clean_unnecessary_backslashes`）与 `scripts/math_upgrade.py`
  verify 残留检测（`re.sub` 去宏处）的宏保护正则统一改为
  `<ac:structured-macro\b[^>]*/>|<ac:structured-macro\b.*?</ac:structured-macro>`
  二选一（先匹配自闭合，再匹配成对）；math_upgrade 173 行原有模式即此，属对齐。
- **排查方法**：页面图片缺失且无失败报告时，看 `debug/import/*/before_upload.html` 是否残留
  未转换的 `<img>` 标签；或打印 `_convert_md_links` 的 `protected_parts` 分段，若图片所在段
  被标记为保护段（i 为奇数）即此因。selftest 有
  `test_self_closing_macro_does_not_swallow_images` 覆盖。

## [2026-08-02] 更新页面时同名附件上传 400，图片引用被覆盖为原始 markdown 路径

- **现象**：对已导入页面重跑 md_import（更新场景），4 张图片全部
  `附件上传失败: 400 ... /child/attachment`，结束时图片引用被写成
  `./Laplace transform - Wikipedia.assets/...`（原始 md 相对路径），页面图片变死链。
- **根因**：`_upload_attachment` 只用 POST `/child/attachment` 创建附件；同名附件已存在时
  Confluence 返回 400 `Cannot add a new attachment with same file name`（Server/DC 不允许
  重复创建），上传失败后 `_convert_md_links` 退回 `match.group(0)` 原始引用，
  **覆盖**首次导入的正确 `<ri:attachment>` 引用。
- **修复**：`scripts/md_import.py` `_upload_attachment` 遇 400/409 时
  `GET /child/attachment?filename=<name>` 查附件 id，再
  `POST /child/attachment/{id}/data` 更新数据。注意端点区分：**Server/DC 用 POST**，
  Cloud 文档是 PUT（实测 DC 9.2.1 POST 返回 200，PUT 返回 405）。
- **排查方法**：更新导入报"附件上传失败: 400 ... same file name"即此类；selftest 有
  `test_upload_attachment_updates_existing` 覆盖（mock session.request 按
  create 400 → GET 200 → update 200 顺序）。

## [2026-08-02] mathblock CDATA 内 LaTeX `](0)` 被图片正则误判

- **现象**：导入含 `$$...\\left[e^{-sX}\\right](0)....$$` 的 md 时，结束时误报
  `⚠️ 图片未能上传: 0（本地文件不存在: .../0）`，页面内容本身未损坏。
- **根因**：`_convert_md_links` 图片正则 `!\[(.*?)\]\((.*?)\)` 匹配了 mathblock 宏的
  `<![CDATA[` 前缀（字面 `![`），非贪婪 `(.*?)\]\(` 又恰好吞到 LaTeX 的 `\\right](`，
  `0` 被当成图片路径。该函数对**整个 HTML**（含已转换宏）做正则，未保护宏区域。
- **修复**：`scripts/md_import.py` `_convert_md_links` 先 `re.split` 保护
  `<ac:structured-macro>`/`<code>`/`<pre>` 区域（复用 `_convert_math_blocks` 既有模式），
  图片正则只作用于非保护部分。
- **排查方法**：导入结束报"本地文件不存在: <数字/短串>"且页面无此图即此类；selftest 有
  `test_md_links_ignores_macro_cdata` 覆盖。

## [2026-08-02] 行内公式含不等式（< >）未被识别导致导入 400

- **现象**：md 内 `$0<x<\pi$` 导入报
  `400 Error parsing xhtml: Unexpected character '&' (code 38) expected space, or '>' or '/>'`，
  调试 HTML 出现裸 `<x`。markdown2 对 `$0<x<\pi$` 转义不一致：`<x` 被当潜在标签保留为裸 `<`，
  `<\p` 却转成 `&lt;`，产物为 `$0<x&lt;\pi$`。
- **根因**：行内公式正则内容禁 `<`/`>`（`[^$<>\n]`，防 `$PWD / $OLDPWD` 跨 span 配对而加）。
  md 阶段 `_protect_math_blocks` 漏掉含不等式的公式 → markdown2 转出裸 `<x` →
  HTML 阶段 `_convert_math_blocks` 仍禁 `<` → `$0<x&lt;\pi$` 残留 →
  Confluence 把 `<x` 当标签解析，标签内遇到 `&` 报 400。
- **修复**：仅 `scripts/md_import.py` 两处放宽（`_protect_math_blocks` 与 `_convert_math_blocks`，
  `[^$<>\n]` → `[^$\n]`）。md 阶段是纯文本无标签，放宽安全；HTML 阶段 md 源不含
  storage span 结构，放宽可接受。**`scripts/math_upgrade.py` 不放宽**：它处理 Confluence
  storage 格式，`<` 已转义为 `&lt;` 实体，能通过旧正则 `[^$<>\n]`，本来就可匹配；
  放宽反而让 `$PWD</span>...<span>$OLDPWD` 跨 span 配对（回归
  `test_shell_variables_not_math`）。错误放宽后已回滚（见下方"踩坑"）。
- **排查方法**：400 报 `Unexpected character '&' ... expected space, or '>' or '/>'` +
  调试 HTML 存在裸 `<x` 即此类；selftest 有
  `test_inline_math_inequality_protected`（md_import，裸 `<` 形式）与
  `test_inline_math_inequality_converts`（math_upgrade，storage 实体 `&lt;` 形式）覆盖。
- **踩坑**：曾把 math_upgrade.py 同步放宽，导致 `TestMathUpgrade.test_shell_variables_not_math`
  失败（`$PWD</span>...<span>$OLDPWD` 被跨标签配对）——storage 与 markdown 文本的
  `<` 存在形式不同（实体 vs 裸字符），两脚本的正则规则**不能盲目统一**，需按输入格式区分。

## [2026-08-01] 幂等性缺陷：重复升级导致版本号虚涨

- **现象**：已转换完成的页面每次重跑 math_upgrade 都报告"转换 N 处"
  并 PUT 版本 +1（TECS 页面 v2→v6），但页面内容字节级无变化。
- **根因**：`_apply_alignment` 对已是 `alignment=left` 的 mathblock 宏仍执行
  "移除参数+重新插入"（结果字节不变），`total_changes>0` → 每次都提交。
- **修复**：`scripts/math_upgrade.py` `_apply_alignment` 检测到宏已含
  `alignment=left` 时直接跳过（不重写、不计数）；重跑已转换页面 =
  "无需转换" = 版本不涨。
- **排查方法**：页面版本持续增长但内容无变化时，重跑一次看是否报
  "无需转换"；selftest 有 `test_apply_alignment_idempotent_when_already_left`
  覆盖。

## [2026-08-01] XHTML 配对检查器误报（CDATA 代码文本当标签）

- **现象**：verify 报 `多余闭合 </ac:plain-text-body>`，但页面宏数量正确、
  无公式残留；同类页面（含 C++ 代码宏）批量升级被批量拦截。
- **根因**：`_check_xhtml_balance` 未剔除 CDATA/注释——代码宏 CDATA 内的
  `<mmc::Irlock>`、`if (x < y)` 等文本被正则当成 HTML 标签入栈，污染
  配对栈，导致真正的 `</ac:plain-text-body>` 误判为多余闭合。
- **修复**：`scripts/math_upgrade.py` `_check_xhtml_balance` 先剔除
  `<!\[CDATA\[...\]\]>` 与 `<!--...-->` 再配对。
- **排查方法**：verify 报"多余闭合"且宏数量正确时，先确认页面是否含代码
  宏；selftest 有 `test_xhtml_balance_ignores_cdata_and_comments` 覆盖。

## [2026-08-01] span 删除导致 XHTML 不配对（PUT 400）

- **现象**：批量升级个别页面 PUT 报
  `400 Error parsing xhtml: Unexpected close tag </span>; expected </td>`。
  典型场景：表格单元格内 math span 嵌套
  `<td><span class="math-inline"><span>$x$</span></span></td>`。
- **根因**：span 删除正则 `<span[^>]*class=...math...>.*?</span>` 用非贪婪
  `.*?</span>`——嵌套 span 时把内层 `</span>` 当成自己的闭合，删完留下
  外层的孤立 `</span>`；且会整段删掉 span 内的公式内容。
- **修复**：`scripts/math_upgrade.py` 新增 `_strip_math_spans`：
  只剥"内容无嵌套 span"的 math span 的壳（**保留内容**），嵌套 span 原样
  保留；`verify()` 新增 `_check_xhtml_balance` 栈式标签配对校验
  （支持 ac:/ri: 前缀与 HTML 空元素），PUT 前拦截不配对 XHTML。
- **排查方法**：PUT 400 "Error parsing xhtml" 时看 verify 报告的
  "XHTML 标签配对" 行；selftest 有 `test_nested_math_span_kept_balanced`、
  `test_xhtml_balance_checker` 覆盖。

## [2026-08-01] mathinline 宏内 `\*` 未定义控制序列渲染报错

- **现象**：页面公式宏渲染报 `Undefined control sequence \*`（MathJax 不识别
  `\*`），如共轭符号写成了 `q^\* = a-bi-cj-dk`。
- **根因**：原始 LaTeX 文本中的 `\*` 被原样搬入宏 body，转换引擎只做
  `& < >` 转义，未清理非法控制序列。
- **修复**：`scripts/math_upgrade.py` 新增 `_sanitize_latex`（`\*` → `*`），
  应用于 convert() 的 block/latex/inline 三处及旧宏升级；
  `scripts/md_import.py` 的 `_clean_latex` 同步（inline body + block CDATA）。
  `*` 是 TeX 数学模式合法字符（渲染为星号）。
- **排查方法**：页面宏报 Undefined control sequence 时，先拉 storage 查宏
  body/CDATA 内的 `\*`；selftest 有 `test_undefined_control_seq_star_sanitized`
  用例（math_upgrade 与 md_import 各一）。

## [2026-08-01] 批量升级偶发"拉取失败"（无 debug 记录）

- **现象**：空间模式批量升级时个别页面报 `❌ 拉取失败`，debug 目录无该页面
  记录（可据此判定失败阶段：无 debug = 拉取失败；有 debug = verify/PUT 失败）。
  重跑同一页面可成功，属瞬时性问题。
- **根因**：fetch_page 网络/服务器瞬时错误（内网抖动、5xx），GET 未重试。
- **修复**：`scripts/common.py` `request_with_retry` 增加 `retry_on` 参数支持
  5xx 重试；math_upgrade 的 fetch_page / get_child_pages 与 collect_space_pages
  传 `retry_on=(429,500,502,503,504)`；`process_single` 拉取失败再兜底
  等待 3s 重试一次。
- **排查方法**：批量升级失败后看 debug 目录有无该页面记录判断失败阶段；
  无记录先重跑该页面确认是否瞬时问题。

## [2026-08-01] bash 变量 $PWD / $OLDPWD 被误识别为行内公式

- **现象**：页面正文（非代码宏内）出现 `$PWD / $OLDPWD` 时被转成 mathinline
  宏，且宏内容吞入 HTML 标签（`body=PWD&lt;/span&gt;...`），页面渲染错乱。
  典型结构：`<span><span>$PWD</span><span> / </span><span>$OLDPWD</span></span>`，
  正则把第一个 `$` 与 `$OLDPWD` 的 `$` 配对成公式。
- **根因**：行内公式正则只禁 `$` 和换行，未防：
  1) 闭合 `$` 前是空白（`$PWD / $OLDPWD` 跨变量配对）；
  2) 内容含 HTML 标签字符 `<`/`>`（跨 span 吞标签）。
- **修复**：`scripts/math_upgrade.py` + `scripts/md_import.py` 的行内公式正则
  统一为：开头 `$` 后禁空白、闭合 `$` 前禁空白、内容禁 `<`/`>`/`$`/换行；
  mathblock 内容同步禁 `<`/`>`；verify 残留检测正则同步。
- **排查方法**：升级后页面出现 body 含 `&lt;`/`&gt;` 的 mathinline 宏即为此类；
  selftest 有 `test_shell_variables_not_math` / `test_currency_not_math` 覆盖。

## [2026-08-01] base64 内嵌图片被当本地文件路径处理

- **现象**：md 内 `![alt](data:image/png;base64,...)` 内嵌图片导入后，控制台
  把整段 base64 当作"本地文件不存在"打印，失败报告刷屏。
- **根因**：md_import.py `_convert_md_links` 只排除了 `http`/`//` 前缀，
  未识别 `data:` URI，base64 内容被当成本地路径去 `os.path.exists` 判断。
- **修复**：`scripts/md_import.py` `_convert_md_links` 增加 `data:` 前缀分支
  ——跳过本地处理、保留原始引用、不进入失败报告，导入结束提示
  "跳过 N 张 base64 内嵌图片"。计数存 `self.data_images_skipped`。
- **排查方法**：导入输出中出现超长"本地文件不存在"且路径以 `data:` 开头，
  即为此类图片；selftest 有 `test_data_uri_image_skipped` 用例覆盖。

## [2026-08-01] `<p>` 标签错位导致导入 400

- **现象**：段落以行内公式（mathinline）开头、后接 mathblock 段时，导入报
  `400 Error parsing xhtml: Unexpected close tag </p>`，调试 HTML 中出现
  有 `</p>` 无 `<p>`（或反之）的段落。
- **根因**：md_import.py 5.5 步清理块级元素外层 `<p>` 的正则使用
  `.*?</ac:structured-macro>` + DOTALL，`.*?` 可跨段落延伸，把中间的
  `</p><p>` 吞进捕获组，导致两段标签各剩一半。
- **修复**：`scripts/md_import.py` 5.5 步改为 `(?:(?!<p).)*?` 防跨段匹配
  （组内禁止出现 `<p` 开标签，阻止跨段落延伸）。
- **排查方法**：导入失败时看 `debug/import/*/before_upload.html` 找不成对
  的 `<p>`；本地可用 XML 解析（把 `ac:`/`ri:` 前缀替换为空后）快速校验
  标签配对，配平即 OK。
