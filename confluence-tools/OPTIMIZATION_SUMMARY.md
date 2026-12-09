# confluence-tools 优化总结

> 本文档是优化交接文档：记录历次大优化"改了哪些文件、验证到什么程度、
> 踩过哪些坑、遗留了什么"，供后续做优化前对齐、避免重复踩坑。
> 优化前先读本文件，优化后追加记录，保持不过时。
> 如何追加：新优化直接复制「一、优化范围」顶部的【追加模板】（HTML 注释块），
> 把模板替换为本次内容、插入到模板所在位置即可——模板即操作说明，无需理解章节结构。
> 条目按时间倒序排列（新 → 旧）：最新优化在最前，紧随模板之后（读文件时最先看到最近改动）。

## 一、优化范围

<!-- ============================ 追加模板（新优化记录写在这里） ============================
如何追加：把本注释块整体复制到它所在的位置（即「一、优化范围」顶部、最新条目之前），
将下方占位内容替换为本次优化的实际内容。条目按时间倒序（新 → 旧），最新条目在最前。
日期用系统当前时间：
Windows: Get-Date -Format "yyyy-MM-dd"；Linux/macOS: date +%F
===========================================================================

### YYYY-MM-DD：优化简述

| 类别 | 内容 |
|------|------|
| 新功能 / 脚本改动 / 流程改动 / 测试 / 验证 | 本次优化改了什么、验证到什么程度 |

**过程要点**：
- 设计决策、踩过的坑、与既有机制的交互

**遗留事项更新**：
- （原）...
- （新增）...

============================================================================
追加模板结束——复制时删除上方/下方的分隔注释与本说明，只保留替换后的正式条目
============================================================================ -->

### 2026-12-09　Markdown 导入使用内嵌的 Mermaid Diagram 宏

| 项目 | 实施与核验 |
|---|---|
| 导入 | 单页、目录导入和未完成节点的续传共用 `mermaiddiagram`。每个围栏单独保存源码和宏 ID，普通图片仍走附件上传流程。此次变更取代 12 月 4 日记录的 Gliffy 图表导入方式。 |
| 写入与复核 | 创建或更新页面前在目标空间预览，核对插件资源、图表容器和源码。发布后按版本、顺序和内容回读宏正文与阅读视图。预览失败中止该页写入，回读失败的树节点可沿用已记录的页面 ID 续传。 |
| 离线回归 | 修改前 317 项、修改后 320 项自测全部通过。覆盖重复图、CDATA 分段、脚注中的图、宏缺失、并发编辑及旧断点续传。 |
| 线上复验 | 以已验收的 5 张图对照。原 Markdown 通过预审，空间预览与页面预览各返回 5 张。5 段源码经编辑格式往返后逐字一致，也与已发布页的宏正文及阅读视图一致。复验前后页面均为第 4 版，正文相同。 |

**过程要点**

- 核对插件传给浏览器的源码，兼容 Data Center 插件在 JSON 外层增加引号的格式。浏览器绘制与交互编辑沿用用户此前的页面验收。

**遗留事项更新**

- 本次改动作用于后续导入。已有 Gliffy 图和历史附件由页面所有者按需迁移。

### 2026-12-04　Markdown 行内代码字体可配置

| 项目 | 实施与核验 |
|---|---|
| 配置 | 新增 `import_config.inline_code_font`。模板与本机配置默认使用 `body`，让行内代码继承周围文字的字体。`monospace` 使用 Confluence 主题的等宽代码字体。 |
| 导入与导出 | 表格和段落共用配置，两种模式都保留 `<code>` 语义，导出样例中的参数名和函数名均带反引号。围栏代码继续使用原生代码宏。 |
| 离线回归 | 修改前 314 项自测通过。新增字体模式、非法配置及导出往返 3 项回归后，317 项全部通过。单文件和目录预审对同一份样例生成相同正文。 |
| 文档样本 | 两种模式均通过参数手册的预审。291 处行内代码中有 241 处位于表格，50 处位于表格外。归一化自动生成的宏 UUID 后，两份结果仅在目标字体属性上有差异。 |
| 服务器核验 | 两种模式的表格与段落样例通过页面预览、编辑格式转换及转回存储格式三项检查。验证使用格式转换接口，现有页面在验证前后均为第 3 版。 |

### 2026-12-04　Mermaid 围栏导入为原生 Gliffy 图表

| 项目 | 实施与核验 |
|---|---|
| 导入 | 单页、树导入和续传共用图表处理。优先按本页原生附件中的源码复用，新增图表保存源码、矢量图和 PNG。 |
| 失败与恢复 | 预览或源码核对失败时保留可读内容并报告失败。保存请求的响应丢失时，先回读比对附件。 |
| 样本 | 5 张图均在本地渲染并逐张核对节点和连线，同一文档的 108 项参数、24 张表、27 个公式和 49 个链接通过检查。 |
| 离线回归 | Python 3.10 下原有 295 项、图表导入相关的 11 项和预审边界的 8 项共 314 项通过。覆盖附件复用、部分失败、树续传、源文件诊断位置及代码原文保持。 |
| 线上复验 | 只读检查确认 5 张既有图表的 Mermaid 源码、节点、连线、正文 PNG 与全屏查看入口正确。5 个编辑入口均返回 HTTP 500。复验前后页面和附件版本一致。 |

### 2026-11-21：页面树导航流程与可核实的发布恢复

| 类别 | 内容 |
|------|------|
| 流程 | 新增直接路由的页面树更新流程，明确页首/页尾/返回/分段导航策略、原书目录保留、实际锚点、同级顺序及附件原件证据复用条件 |
| 公共实现 | 正文更新统一写前基线与写后核验；children 使用原生页面链接参数，独立于页内标题目录转换 |
| 发布恢复 | 检查点格式 2 保存完整输入快照及正文/附件完成证据；发布记录同步实际版本与哈希、源哈希、转换和导航策略；不自动重放任意历史补丁 |
| 导出与诊断 | 修复链接标签/锚点及跨页附件定位，记录原件下载哈希，拒绝二次目录重名；新增窄范围颜色参数诊断 |
| 验证 | 301 → 332 项完整自测通过，10 个独立离线 HTTP 场景通过，14 条历史颜色实样诊断符合预期；保持静态、服务器和浏览器验证边界 |

**过程要点**：
- 入口原有内容保留，只增加直接路由、写后核验和恢复摘要；具体步骤集中于对应 references。
- 保留 CLI 参数、配置模板、触发契约和普通输出目录命名。旧格式 1 检查点需保留并重新生成，
  不伪造缺失的源哈希；同一服务器与空间的本地发布记录使用单一写入者。
- 独立使用检查暴露了附件漂移、跨页同名图片和目录二次碰撞，已补充真实行为回归。
- 页面树导航整理、位置更新和专用转换仍由审核后的助手流程执行，没有新增全自动树管理命令。

**遗留事项更新**：
- 真实服务器保存、MathJax/浏览器显示及性能未在本次维护中执行，后续仅按授权页面范围验证。
- 历史项目首次使用发布记录前须按新流程建立基线；下载哈希记录仍需与实际导入原件对照。
- 原有 toc_upgrade 微秒日志目录清理缺口保持独立，本次未修改清理器。

### 2026-09-18：导入图片默认显示宽度配置

| 类别 | 内容 |
|------|------|
| 配置 | 新增 `import_config.image_width`，模板与实际配置均为 750 px；0 关闭默认宽度，非负整数以外的值在网络会话和日志初始化前拒绝 |
| 脚本 | 单页与树导入共用现有图片转换逻辑；本地图片无源尺寸时补 `ac:width`，路径尺寸参数、HTML 宽高属性和像素样式优先；已有高度时不补默认宽度 |
| 边界 | 只控制显示尺寸，不重采样原图；外链、data URI、代码和宏保持原有处理方式；不自动回溯已有页面，不改变命令参数、页面树或公式策略 |
| 文档 | 同步入口、配置指南、脚本开发规则、配置模板和实际配置 |
| 验证 | 基线 232 项自测通过，增加 5 项测试后 237 项通过；配置同步、依赖、四入口 help、UTF-8/LF、Python 语法与隔离发布检查通过 |

**过程要点**：
- 默认宽度只在源图没有任何明确宽高时生效，避免给已有高度的图片补宽度后造成变形。
- 新配置的导入行为通过离线转换与 mock 验证，未为此新建远端测试页；已上传页面的尺寸调整单独按指定页面 ID 执行并回读核对。

**遗留事项更新**：
- 配置调整不自动修改既有页面，已有页面需另行指定处理范围；浏览器实际阅读效果由用户验收。

### 2026-09-17：助手导入前全目录容量评估与均衡拆分

| 类别 | 内容 |
|------|------|
| 流程 | 全目录容量评估、内容边界优先、均衡拆分、完整副本及最终文件建树；格式三态不变 |
| 文档 | 同步入口、导入流程和预审规则，新增直接路由的 md-import-splitting-rules.md |
| 边界 | 仅助手工作流；导入脚本、配置、CLI 和触发契约不变；不增加直接覆盖已有副本的通用许可 |
| 验证 | 232 项 selftest、七组配置同步、依赖、四入口 help、隔离发布检查、文档路由及 UTF-8/LF 检查通过；真实书籍 9 份全量评估、拆分后 17 份全部 CLEAN，逐段还原与原文一致；17 页回读、6937 个公式宏、136 个图片引用和 68 个目录链接通过；加载和渲染效果由用户验收 |

**过程要点**：
- 格式 CLEAN 与页面容量分别判断，避免内容正确但过长的页面直接上传。
- 计数单位明确标注，原始正文、公式和附件引用守恒，页面计划绑定最终文件和实际 ID。

**遗留事项更新**：
- 独立运行导入脚本仍不自动拆分；不把文档流程扩展描述为脚本功能。

### 2026-08-19：人工单文件默认配置与 `--manual` 安全入口

| 类别 | 内容 |
|------|------|
| 新功能 | 新增独立 `manual_run_config.md_import_file`，供人工执行 `md_import.py --manual` 时选择默认 Markdown 文件；AI 助手仍显式传入文件或目录范围，不读取人工默认值 |
| CLI 与优先级 | `--manual` 必须显式启用，并与 Markdown 位置参数、`--dir`、`--resume` 互斥；显式文件路径保持原有行为且不加载人工默认值 |
| 写入安全 | 人工配置为空、无法解析、文件不存在或扩展名不是 `.md` 时，在创建导入器和任何 Confluence 操作前失败；使用配置时显示解析后的完整路径 |
| 配置与文档 | 配置同步门禁由六组扩展为七组；同步 `config.example.py`、真实 `scripts/config.py`、`SKILL.md`、配置向导、导入流程、维护规则和脚本开发规则 |
| 测试与验证 | 新增显式文件忽略人工配置、有效人工文件、来源互斥及非法路径用例；完整 selftest 由 223 增至 227 项并全部通过，七组配置同步、四入口 help、依赖、AST 语法、LF、`git diff --check` 和隔离发布检查均通过 |

**过程要点**：
- 导入属于远端写操作，脚本无法可靠识别调用者是人工还是 AI，因此没有让无参数运行自动读取默认文件，而是使用显式 `--manual` 门禁。
- `manual_run_config` 只承载人工入口文件路径；空间、父页面、页面标题和转换策略仍由 `import_config` 管理，避免重复配置。
- 真实配置中的 `md_import_file` 初始留空，由用户按需填写绝对路径；本次未连接或修改 Confluence。

**遗留事项更新**：
- （新增）无。

### 2026-08-13：Markdown 导出目录按需使用 Page ID

| 类别 | 内容 |
|------|------|
| 导出行为 | 无同层重名时页面目录由 `<page ID>_<标题>` 简化为 `<标题>`；同层标题相同或文件名清理后冲突时，冲突组全部使用 `<page ID>_<标题>` |
| 冲突安全 | 在同层页面写入前统一规划目录名，不依赖遍历顺序；即时打印冲突标题和全部 Page ID，结束时汇总冲突组、父目录与页面 ID，避免实际覆盖 |
| 范围 | 单页、递归页面树和空间平铺导出共用规则；已有导出目录不回溯重命名，storage 调试快照仍保留 Page ID |
| 文档 | 同步 `SKILL.md`、`references/md-export-workflow.md` 和 `references/script-development-rules.md` |
| 测试 | 修改前 217 项通过；更新普通页面和递归目录断言，新增递归同名、空间同名、清理后重名及冲突汇总用例，修改后 221 项通过 |

**过程要点**：
- 同名组中的所有页面统一带 Page ID，避免“第一个页面无 ID、后续页面带 ID”造成结果依赖 API 返回顺序。
- 目录冲突按文件名清理后的结果且忽略大小写判断，覆盖 Windows 文件系统的实际碰撞语义。

**遗留事项更新**：
- 已经导出的目录按用户要求不回溯修改；重新导出后使用新命名规则。

### 2026-08-13：Markdown 导出省略 Confluence 目录宏

| 类别 | 内容 |
|------|------|
| 导出行为 | `md_export.py` 不再把原生 `toc` 转成 `[toc]`，也不再把 `easy-heading-free` 当作未知宏输出 XHTML 注释；两类目录宏在 Markdown 导出中统一省略 |
| 内容安全 | 只删除目录宏节点；宏嵌在 H1～H6 内时保留父标题和后续正文 |
| 日志核对 | 最新 `logs/export/20260813_143325` 含 2 个 storage 快照；其中页面 `12058630` 含 1 个无正文 body 的 `easy-heading-free` 宏，可安全省略 |
| 文档 | 同步 `SKILL.md`、`references/md-export-workflow.md` 和 `references/script-development-rules.md`，明确导出不生成 Markdown 目录标记或目录宏注释 |
| 测试 | 新增 Easy Heading 省略用例，并把原生 toc 根级/标题内用例改为省略语义；修改前 216 项通过，修改后 217 项通过 |

**过程要点**：
- 最新页面实际使用 Easy Heading，而旧导出器只识别原生 `toc`；因此旧输出既可能出现 `[toc]`，也可能出现“未处理的宏”注释，需要同时处理两种宏名。
- 不增加配置开关，直接将“目录属于 Confluence 展示结构”固化为导出语义，避免 Markdown 阅读器兼容性差异。

**遗留事项更新**：
- 已经导出的 Markdown 按用户要求不回溯修改；后续重新导出时自动应用新行为。

### 2026-08-13：通用目录宏与可配置树根页面

| 类别 | 内容 |
|------|------|
| 通用 TOC 配置 | 新增 `common_config.toc_target_macro`，`md_import.py` 的 `[toc]` 与自动目录、`toc_upgrade.py` 的默认转换目标共用 `easy_heading` / `toc`；CLI `--target` 仍优先，旧 `toc_upgrade_config.target_macro` 保留兼容读取 |
| 共享宏逻辑 | Easy Heading 参数校验、原生 TOC / Easy Heading 构造和已有目录检测收敛到 `common.py`；显式标记和自动插入不再硬编码原生 `toc`，同时识别两类目录以防重复 |
| 树根页面 | 新增 `import_config.materialize_root_page`。开启时根文件夹始终成为页面：同名 `.md` 作正文，缺失时用合法最小空正文创建 Confluence 页面且不修改本地目录；根级其他 `.md` 各自作为直接子页面 |
| 已有根页安全 | 合成根页面已存在且无需移动时直接复用，不用空正文覆盖已有内容；需要移动时先读取并保留当前 storage，版本变化则停止并要求重新生成计划 |
| 配置与文档 | `config.example.py` 默认关闭根页以兼容旧行为；当前 `.codex` 实际配置启用根页并以 Easy Heading 为通用目标。同步 `SKILL.md`、配置指南、导入与目录升级工作流 |
| 测试与验证 | 修改前 selftest 204 项通过；新增通用目标、重复目录、合成根页、根级 Markdown、空正文创建、已有根页复用和保留正文移动用例，修改后 selftest 212 项通过。未执行真实 Confluence 写入 |

**过程要点**：
- 根页开关不能只创建空父页；否则 `ROS2/课程简介.md` 会被吞作根页正文或被忽略，因此开启后将非同名根级 Markdown 显式建成子节点。
- 合成根页只存在于导入计划和 Confluence，不生成 `<根目录名>.md`，继续遵守原件只读与修复副本规则；`synthetic` 标记随 `tree_plan.json` 保存，可断点续传。
- `.codex` 与 `.agents` 是独立副本，本次只修改 `C:\Users\MSI\.codex\skills\confluence-tools`。

**遗留事项更新**：
- 真实 Confluence 页面创建、已有合成根页移动与 Easy Heading 渲染仍需在明确授权的受控范围验证；本次只做离线 mock 与静态门禁。

### 2026-08-13：Markdown 原件直传与同级完整修复副本

| 类别 | 内容 |
|------|------|
| 预审状态 | `md_preflight.py` 明确输出 `CLEAN` / `FIXABLE` / `BLOCKED`；审核候选只保留在内存，`logs/` 仅写 `review.json` 与 `manifest.json`，不再生成供修改或上传的 `candidate.md` |
| 原件与副本 | 单文件或目录先只读全量审核；全部干净时直接上传原件。发现任一问题时在同级创建 `<原名>__修复` 完整副本，目录内部文件、附件、名称和层级初始保持一致；只修改副本，原件字节不变 |
| 冲突与标题 | 修复副本已存在时交互选择覆盖、另起同级名称或取消，禁止静默覆盖；副本旁的 `.confluence-review.json` 保存原逻辑名称和待复审文件，`__修复` 不进入 Confluence 页面标题 |
| 两级复审 | 先复审全部问题文件，全部通过后再全量复审整个副本；全量审核发现新问题时返回问题文件阶段。最终审核对象在远端写入前按完整文件集合复核 SHA256，变化即停止 |
| 复盘规则 | 通用问题按维护流程固化到审核/转换脚本并补回归测试；仅当前内容成立的个例先询问用户是否写入 `KNOWN_ISSUES.md` |
| 测试与验证 | 新增原件直传、单文件修复、完整目录复制、问题文件优先、页面标题、冲突改名、路径越界和审核后变更用例；完整 selftest 204 项通过，六组配置同步、四依赖、编译、四入口 help、LF、差异及隔离发布检查通过 |

**过程要点**：
- 修复状态文件放在副本旁边而不是副本内部，既能跨次运行恢复问题文件清单，又不污染待上传目录结构。
- `--plan-only` 保持只读：只审核原件并生成计划；发现问题时停止，不创建修复副本。
- 本次仅做离线脚本、临时目录和文档门禁验证，没有连接或修改 Confluence，也没有读取真实 `logs/`。

**遗留事项更新**：
- （原）审核 Markdown 放在 `logs/` 中导致 AI 修改成本高 → **已解决**，日志不再承载可编辑候选，实际修复只发生在原件同级副本。
- （新增）本次未发现只针对某一上传内容的个例错误，因此没有新增 `KNOWN_ISSUES.md` 条目。

### 2026-08-12：SKILL.md 渐进式披露与强制路由

| 类别 | 内容 |
|------|------|
| 入口瘦身 | 将 `SKILL.md` 从 466 行压缩为 204 行；入口只保留触发说明、任务路由、公开读取回执、执行门禁、命令速查和全局安全红线，详细配置与工作流移入直接路由的参考文档 |
| 文档拆分 | 新增 `configuration-guide.md`、`md-import-workflow.md`、`math-upgrade-workflow.md`、`toc-upgrade-workflow.md`、`md-export-workflow.md` 和 `maintenance-rules.md`；为原有 `md-import-preflight-rules.md`、`script-development-rules.md` 补齐统一的“强制读取条件”与用户可见回执 |
| 防略读机制 | `SKILL.md` 使用单层直接路由：要求在调用页面脚本、修改文件或连接服务器前完整读取全部命中文档；缺失、读取不完整或规则冲突时停止，并按固定格式向用户公开任务类型、已读文件、范围和执行边界 |
| 安全保留 | 页面范围、写入前验证、批量失败、并发版本、凭据、XHTML、真实测试清理、权限、临时产物和 HTTP 重试仍保留在入口；参数全集、流程细节、脚本恢复和发布门禁移至对应权威参考文件 |
| 测试与验证 | 新增 `TestSkillDocumentationRoutes` 4 项回归，机械检查入口为 180～240 行、8 个直接引用存在且含强制完整读取措辞、核心红线未丢失及上位维护标准可达；完整 selftest 196 项通过，六组配置同步与依赖检查通过 |

**过程要点**：
- 采用“入口直接路由 + 参考文档强制读取条件 + 用户可见回执 + 回归测试”四层约束，降低长入口被略读和多级引用漏读的风险。
- 条件性预审规则也由入口直接列出，避免依赖 workflow 再转述下一层文档；核心安全规则允许在入口和工作流有意重复。
- 本次只调整 skill 文档结构及文档契约测试，没有修改运行期脚本、配置值或连接 Confluence 服务器。

**遗留事项更新**：
- （原）`toc_upgrade` 微秒时间戳日志尚未被清理器识别 → **保持未处理**，仍按独立 bug 流程修复，不混入本次文档结构优化。

### 2026-08-12：目录宏与 Easy Heading Macro 双向转换

| 类别 | 内容 |
|------|------|
| 新功能 | 新增 `scripts/toc_upgrade.py`，支持单页面、根页面及全部后代、整个空间三种范围，在 Confluence 原生 `toc` 与 Easy Heading Macro 3.6.3 的 `easy-heading-free` 之间双向转换；CLI 可覆盖目标宏，脚本可脱离 AI 助手独立运行 |
| 配置 | 新增第六配置组 `toc_upgrade_config`；默认目标为 `easy_heading`，默认不递归且不预设空间；新建 Easy 宏采用参考页面 68223008 的 `titleExpandClickable=true`、`hiddenEditedFlag=true`、`navigationExpandOption=expand-all-by-default`，并默认启用 `useNavigationHiddenMode=true`；常用可选参数使用严格白名单和枚举校验 |
| 冲突与安全 | 只有源宏时原位替换；两类宏各一个时保留目标宏并删除非目标宏，已有 Easy 参数不覆盖；无源宏跳过；任一类型超过一个则拒绝修改该页；新宏生成独立 UUID。转换只编辑目标宏的原始 storage 跨度，确认提交前复查源版本、源 SHA256、转换结果 SHA256、XHTML 和目标宏数量 |
| 公共代码 | `common.py` 抽取版本化 storage 更新、直属子页面分页读取和页面树收集，`math_upgrade.py` 改为复用共享接口；配置解析和同步门禁扩展为六分组 |
| 文档与测试 | 同步 `config.example.py`、`SKILL.md` 和 `references/script-development-rules.md`；新增双向转换、共存、重复宏拒绝、CDATA/注释保护、参数校验、幂等、完整后代、空间去重及过期确认测试，完整 selftest 192 项通过；依赖、六组配置同步、编译、LF、差异与隔离发布检查均通过 |
| 实机验证 | 在 `ALG` 新建唯一命名的临时根页 `76054720` 与子页 `76054721`，验证单页范围不影响子页、完整子树 toc → Easy、幂等和 Easy → toc 回转；两页均按精确 ID 从当前页面删除并验证 `status=current` 为 404。当前账号无永久清空空间回收站权限，服务器返回 403，因此页面保留在回收站，未触碰其他页面 |

**过程要点**：
- Easy Heading 的固定宏名、schema 和 `macro-id` 不开放配置；只把稳定且常用的插件参数作为配置项，未知参数在远端写入前失败。
- `--recursive` 按需求始终遍历全部后代，不提供最大层级参数；真实空间级写入未在既有空间执行，避免修改非测试页面，空间范围由隔离测试覆盖。
- 真实测试首次清理时永久 purge 被权限拒绝；后续只按已记录的页面 ID、唯一标题和空间执行删除与复核，没有扩大权限或操作其他内容。

**遗留事项更新**：
- （新增）`toc_upgrade` 日志目录使用 `YYYYMMDD_HHMMSS_ffffff`，而现有 `debug_utils.py` 只识别 `YYYYMMDD_HHMMSS`；其日志尚未纳入自动清理候选，需单独修复并补回归测试。
- （新增）若要求测试页从回收站永久消失，需要具备对应空间 purge 权限的管理员按精确 ID 清理；当前普通账号只能移入回收站。

### 2026-08-12：Markdown/LaTeX 上传前预审与审核副本

| 类别 | 内容 |
|------|------|
| 配置与流程 | `import_config.preflight_review` 默认开启；单页和树导入在任何远端写入前审核全部 Markdown，源文件字节不变，只把 `candidate.md` 交给正文转换，附件仍从源目录解析 |
| 审核产物 | 新增 `scripts/md_preflight.py` 和按需规则 `references/md-import-preflight-rules.md`；产物写入 `logs/intermediate/<时间>/<任务>/`，成功归档到 `logs/_archive/`，失败保留 `candidate.md`、`review.json`、`manifest.json` |
| 公式安全 | 支持对称空格 `$ x $`；仅对含 LaTeX 命令、上下标或明确算术运算的单边空格公式做副本级修复；模糊 `$ x$` / `$x $`、shell 变量和金额继续阻断。审核花括号、环境、分隔符、附件、XHTML、宏数量、残留占位符和数学宏内 emphasis |
| 验证 | 16 个 Kalman Filter Markdown 全部离线预审和 storage 验证通过，3 处高置信度单边空格只在副本修复；仅更新 `22708986` 下映射的 16 页，远端逐页对账 16/16 通过 |

**过程要点**：
- 树导入先全量预审再写第一页，避免中途发现坏源文件后留下不完整树。
- 块公式宏先用内部占位符保护，防止 `\colorbox{...}{$...$}` 内部美元符被二次转换成行内宏。
- `--resume` 初始化时禁用日志清理，避免待恢复 checkpoint 在读取前被保留策略删除。
- Confluence storage 要求 `<br>` / `<hr>` 自闭合；转换器统一规范化，预审器增加专用门禁。

**遗留事项更新**：
- 预审默认开启并已完成受控子树实机验证；其他页面未修改。

### 2026-08-12：标题公式存储模式配置化

| 类别 | 内容 |
|------|------|
| 配置与脚本 | `common_config.heading_math_mode` 新增 `literal` / `mathinline` 两值枚举，默认 `literal`；`md_import.py` 与 `math_upgrade.py` 通过 `common.py` 的统一校验和标题归一化逻辑读取同一值，非法值立即失败 |
| 模式语义 | `literal` 保持 Confluence 9.2.1 已验证的标题 `$...$` / 正文宏行为；`mathinline` 将标题字面公式和旧行内 mathjax 宏统一为原生行内宏，且不套用正文复杂公式转块宏的启发式规则 |
| 验证 | 新增导入与升级双模式、旧宏、非法值、宏数量校验和二次运行幂等测试；完整 selftest 增至 159 项并通过（最终门禁见本次交付报告） |

**过程要点**：
- 配置放在 `common_config`，避免导入与升级使用不同策略后互相回退。
- 配置名使用枚举而非布尔值，使 storage 目标格式自描述；`$$...$$` 不作为标题模式，因为它是块公式定界符。

**遗留事项更新**：
- （原）目录标题公式固定为字面 `$...$` → **已配置化**，默认行为不变。
- （新增）`mathinline` 模式用于其他 Confluence 版本或插件环境；在 9.2.1 的 toc 宏中仍可能复现已知错位，因此不作为默认值。

### 2026-08-11：安全工程门禁与页面全链路可靠性补强

| 类别 | 内容 |
|------|------|
| 安全与工程 | 新增 `scripts/config_parser.py`，运行期与配置同步检查统一使用 AST + `ast.literal_eval` 解析五个 `*_config` 字典，拒绝导入、函数调用和副作用代码；新增 `scripts/package_check.py`，路径优先拒绝真实配置、logs、缓存/虚拟环境、环境文件、链接、凭据文件名和常见 Token；新增 `scripts/dependency_check.py`，一次实际导入并汇总 `requests`、`markdown2`、`beautifulsoup4`、`markdownify`，脚本不自行安装，缺失时先申请用户批准 |
| 页面定位与并发 | 页面查找改为 `FOUND / NOT_FOUND / ERROR` 三态，查询异常禁止按“不存在”继续创建；同名多候选默认中止，支持按真实父页面过滤或显式 `--page-id`；导入更新记录源版本，409 默认中止，仅显式 `--force` 才拉取最新版本重试一次 |
| 公式安全 | `math_upgrade --confirm` 在确认前重新拉取页面并校验源版本与 SHA256，任一变化都必须重新生成或中止，不能用 `--force` 绕过；默认要求零公式残留，显式容忍模式输出残留位置；center 删除旧 alignment，left 插入或替换；无效转义 docstring 已修正 |
| 导入导出完整性 | 附件上传/下载、树节点和批量失败统一累计并令 CLI 非零；公共分页器遍历全部页面并传播请求错误；空间导出统一调用非递归单页核心，避免重复子树；代码宏占位期间整理空行，还原后不再全局归一化 |
| 格式与路径 | 页面目录加入稳定 page ID；附件使用安全 basename 并校验解析路径位于 assets 内；导入识别独占 `[toc]` 且避免重复目录宏；未知宏保留正文及转义后的原始 XHTML 注释，`ri:url` 与外链图片地址不丢失 |
| 树形流程 | 每次树导入只构建一次页面索引，计划固化 page ID/version 并拒绝同一 page ID 被多个节点占用；checkpoint 支持 `--resume`，失败节点保留版本信息供续传 |
| 测试与文档 | 固化 `python -X utf8` 验证入口和测试能力矩阵（配置、退出码、日志隔离、CLI、依赖缺失、Windows 编码）；修正历史测试路径；最终 151/151，通过 17 个允许文件 staging packaging check、三入口 help/`SyntaxWarning`、四依赖实际导入、LF 与 skill 结构验证 |

**过程要点**：
- `md_import` 的 409 `--force` 只用于用户明确要求后的单次并发重试；`math_upgrade --confirm` 不提供 force 绕过，防止旧 `after.html` 覆盖已变化页面。
- 发布检查先按路径/元数据拒绝并剪枝，再读取允许文本；Python 文件用 AST 扫真实敏感字面量，其他文本才允许无引号 Token，`X-Atlassian-Token: nocheck` 作为固定 CSRF 哨兵放行但真实值仍拦截。
- 页面/附件失败采用“部分结果可保留、整体命令非零”的契约，调用方不能把已写入部分页面误报成全量成功。

**遗留事项更新**：
- （原）树导入无断点续传、每次重复查重 → **已完成**（单次索引 + 固化计划 + checkpoint/`--resume`，2026-08-11）。
- （原）未知宏统一降级且外链图可能丢失 → **已完成**（正文 + 原始 XHTML 注释 + `ri:url`/外链图片）。
- （新增）本轮只做离线 mock，Confluence Data Center 的真实权限、API 差异和大空间分页仍需受控实机验证；敏感值扫描为保守启发式，不替代专业密钥扫描器。

### 2026-08-08：测试目录更名（scripts/debug/ → scripts/test/）

| 类别 | 内容 |
|------|------|
| 流程改动 | 测试目录从 `scripts/debug/` 更名 `scripts/test/`——目录里存的是测试文件，`test/` 比 `debug/` 自描述；与日志目录更名同逻辑，至此全项目消除 debug 语义歧义（`logs/` 日志、`scripts/test/` 测试） |
| 磁盘 | `scripts/debug/` → `scripts/test/`（内容不动） |
| 文档 | SKILL.md 3 处 `scripts/debug` → `scripts/test`（含目录树 `│ └── test/`）；「本地测试（git 不追踪）」→「git 追踪」 |
| 测试 | selftest 从 `scripts/test/selftest.py` 运行 107 全绿（相对路径定位自动跟随，零代码改动） |

**过程要点**：
- **⚠️ sed 误伤**：全局替换误伤 `scripts/debug_utils.py` → `scripts/test_utils.py`（SKILL.md 脚本完整性检查 L23），已修复——真实文件名与测试目录同名前缀，全局替换需加边界
- 与 web2md / md2zh 同步更名（三 skill 统一）；`debug_utils.py` 文件名保留（调试工具，非测试）

**遗留事项更新**：
- （新增）历史条目仍写 `scripts/debug/`，属当时事实，保留不改


### 2026-08-08：日志目录更名（debug/ → logs/）

| 类别 | 内容 |
|------|------|
| 脚本改动 | `math_upgrade.py` / `md_export.py` / `md_import.py` 各 2 处 `'debug'` → `'logs'`（路径字符串）；`debug_utils.py` `cleanup_debug` 默认参 `'debug'` → `'logs'`（标识符 `debug_dir`/`debug_utils`/`debug_root` 不动） |
| 文档 | SKILL.md 2 处日志语境 `debug/` → `logs/`（调试日志节 + 文件结构树）；`scripts/debug/`（测试）保留 |
| 磁盘 | `confluence-tools/debug/` → `confluence-tools/logs/`（内容不动） |
| gitignore | `/*/debug` → `/*/logs`（全局规则覆盖） |
| 测试 | `test_export_saves_storage_debug` 断言 `debug/export` → `logs/export`；selftest 107 全绿 |

**过程要点**：
- 更名动机：`debug/` 与 `scripts/debug/`（测试）同名造成语义混淆；`logs/` 自描述「日志」
- 与 md2zh 同步更名（三 skill 统一：日志归 `<skill>/logs/`）；`debug_dir` 等标识符保留（语义仍是"调试目录"，无歧义）

**遗留事项更新**：
- （新增）历史条目仍写 `debug/`，属当时事实，保留不改


### 2026-08-08：skill 文档自描述规范化

| 类别 | 内容 |
|------|------|
| 流程改动 | 应用「skill 文档自描述」规范：结构/流程说明必须自描述——规则写全本文件内、复杂结构用「占位符 + 示例图」、不引用其他 skill 的规则细节、不用具体实例名（真实项目/平台名）；该规范同日于 md2zh 先行确立落地，本 skill 跟进 |
| 落地清单 | ① md_export 输出结构「与 web2md 输出、md_import --dir 目录结构一致，导出的目录树**可直接用 --dir 反向导回** Confluence」→ 删 web2md 引用 + 删全部连通断言，改为**自描述输出示例图**（`<输出根>/<页面A>/<页面A>.md + <页面A>.assets/`，页面无图不产生 assets；子页面嵌套保留层级）——不再断言与其他 skill 的兼容性（结构兼容与否由读者自行判断，README 已承担跨 skill 关系说明）；② 配置确认后「写入 Bash allow 规则（Claude Code 为 .claude/settings.local.json，Reasonix 为 reasonix.toml 的 [permissions].allow）」→ 改为「写入当前 AI 助手平台的免确认白名单（按平台方式设置）」，不绑具体平台 |
| 判定标准 | **执行依赖**的跨 skill 引用 → 删（自含规则）；**对接/兼容说明**（目录结构一致）→ 自描述化或删；**真实默认值/命令值**（`confluence_export`、`--confirm latest`）→ 保留；**禁止项清单**（settings.json 等"禁止读取"对象）→ 保留 |

**过程要点**：
- 与 md2zh 清理同款问题：md_export 的「与 web2md 输出…可直接反向导回」是跨 skill 引用 + 连通暗示（skill 独立不连通）
- **⚠️ 教训 1（首改不彻底）**：第一轮修改只删了 web2md 引用和「直接」二字，却保留了「输入一致，可反向导入」的连通断言——换说法重申了要删的东西。删断言必须删干净，不留"化妆式修改"（用户点破后，改为自描述示例图 + 不再断言任何兼容性，兼容与否由读者自行判断）
- **⚠️ 教训 2（断言必须读代码核实）**：改 md_export 输出结构前未读代码，沿用原文兼容断言。读 md_export.py:325-345,453-463 后确认：`<标题>.md` 与文件夹同名、`.assets/` 页面无图时不产生、子页面嵌套——结构与 `_scan_tree` 的"同名 md 优先"确实兼容，但兼容性是读者的判断，本 skill 不应自行断言
- **⚠️ 教训 3（规范须应用于自身输出）**：最初记录本条目时写了「（见 md2zh/OPTIMIZATION_SUMMARY.md 2026-08-08 条目）」——在禁止跨引用的规范条目里写了跨文档指针，规范没应用到自己的输出。规范定义必须自含，只留"同日于 md2zh 先行确立落地"的事实陈述
- 平台配置段（settings.local.json / reasonix.toml）是具体平台引用，对不用的用户是噪音 → 泛化为「当前 AI 助手平台的免确认白名单」
- 保留项判定：`confluence_export`（真实默认输出目录名）、`--confirm latest`（真实命令值）、独立运行示例（用法展示，非结构说明）、L31/L327 的 settings.json（"禁止读取"清单，非引用）

**遗留事项更新**：
- （新增）「skill 文档自描述」规范落地完成（本 skill SKILL.md 已无跨引用、无连通断言）


### 2026-08-08：配置同步强制门禁（check_config_sync.py，五分组全检查）

| 类别 | 内容 |
|------|------|
| 新脚本 | `check_config_sync.py`：对比 `scripts/config.py` 与 `config.example.py` 的**全部五分组**（`common_config` / `import_config` / `upgrade_config` / `export_config` / `debug_config`）**键集合 + 值类型**（`exec` 解析，与 `load_config()` 同源）；三类差异 `missing` / `extra` / `type` 逐条列出（含分组名）；退出码 0 = 同步 / 1 = 有差异 / 2 = 文件缺失或损坏；`--config-text` 从 stdin 读取（配置向导写入后复核）；`--groups` 逗号分隔指定分组（默认自动发现 example 中全部 `*_config` 分组） |
| 流程改动 | SKILL.md「首次运行」节：`config.py` 存在时先跑门禁，不一致（退出码 1/2）**中断任务**；脚本完整性检查补 `check_config_sync.py`；文件结构段同步更新 |
| 测试 | `debug/test_config_sync.py` 9 用例（真实文件同步通过 / 临时对同步 / 缺分组 / 缺键 / 多余键 / 类型不符 / 文件缺失 / 损坏 / stdin 模式）；selftest.py 改为 suite 装载（`loadTestsFromModule` + 显式加 ConfigSyncTests）→ 107 用例全绿（98 原 + 9 新） |

**过程要点**：
- **同构性核实**：所有选填键均为 `.get(key, 默认值)`（md_import.py:45-55 / math_upgrade.py:51-57 / md_export.py:65-68）——缺键必静默降级，漂移通道真实存在，与 web2md / md2zh 完全同构
- **否决先前的"不推荐"论证**：五分组部分配置合法 → 但 `load_config` 强制返回五组且选填键全 `.get`，缺键必降级无合法跳过；凭据组 token 环境变量覆盖 → 但 `CONFLUENCE_TOKEN` 只覆盖值、键本身必在（必需项），键集合对比不受影响；占位符类型坑 → md2zh 的 `max_block_chars` 同样存在，非 confluence 独有
- **五分组全检查（用户拍板 A）**：静态配置一次检查永不漂移；键在值空不拦（查存在性不比值）；`common_config` 必需键缺失本就 `sys.exit(1)`，门禁捕获的是选填键静默降级
- 踩坑：confluence selftest.py 为单文件结构（非 discover），新测试不自动发现 → `loadTestsFromModule(sys.modules[__name__])` + 显式加 ConfigSyncTests（注意别重复加载）

**遗留事项更新**：
- （新增）真实 config.py 当前五分组键与 example 一致（exit 0）；`--groups` 支持部分分组检查，后续如遇"只查某组"需求可直接传参，无需改脚本


### 2026-08-08：新增收尾自查（记录建议由用户决定）

| 类别 | 内容 |
|------|------|
| 流程改动 | SKILL.md「自进化」节新增「收尾自查」：会话改动过 `scripts/*.py` / `SKILL.md` / `config.example.py` / `references/*.md` 时，向用户提出记录建议（bug → KNOWN_ISSUES.md；优化 → OPTIMIZATION_SUMMARY.md），**是否记录、记录到哪由用户决定**——不自动强制补记（对应用户原则：我们出决策建议、由客户拍板） |
| 说明 | 与 web2md / md2zh 三 skill 同步新增（同措辞）；web2md 的优化条目见其 OPTIMIZATION_SUMMARY 2026-08-08 |

**过程要点**：
- 补上「固化方案」覆盖不到的空隙：原「修复后向用户提出固化方案」只在错误修复后触发，纯优化（如新增配置项）不在其列；收尾自查覆盖任何改动
- 此前讨论过 config 同步门禁（check_config_sync.py）是否同步到本 skill——**结论：不推荐**：五分组结构（部分配置合法）误报面 > 捕获面、凭据组 token 可环境变量覆盖、占位符类型坑（如 `default_parent_id: ""` str vs 真实 int）、且与「配置来源唯一原则」哲学冲突；已有「运行期配置补齐」机制覆盖实际漂移场景

**遗留事项更新**：
- （新增）config 同步门禁待用户后续决定是否讨论落地



### 2026-08-04：debug 清理策略调整 + md_export 原始 storage 快照

| 类别 | 内容 |
|------|------|
| 脚本改动 | `debug_utils.py`：清理触发改"大小/数量二选一即清理"（原需双条件同时超，实际从不触发）；`_get_timestamp_dirs` 改 `os.walk` 递归扫描 `YYYYMMDD_HHMMSS` 时间戳目录（原只扫 debug_root 直接子目录，嵌套的时间戳目录从未被统计）；排序改按时间戳名（修复完整路径排序被功能子目录字母序干扰、误删 export 快照的 bug，见 KNOWN_ISSUES 2026-08-04） |
| 脚本改动 | `md_export.py`：每页原始 storage 存 `debug/export/<时间戳>/<page_id>_<标题>.html`（同一次运行共用一个时间戳目录），纳入统一 cleanup_debug 清理 |
| 测试 | selftest +4 用例（数量超即清理 / 保留下限 / 跨目录按时间戳排序 / export 快照生成），79 → 83 全绿；TestMdExport 隔离 `md_export.SKILL_ROOT` 到临时目录防污染真实 debug/ |
| 验证 | 真实运行：debug/import 43→0、upgrade 37→20（保留最近 20 个）、export 快照 `73596957_...html` 生成且保留 |

**过程要点**：
- 用户质疑"keep_recent=20 但目录超过 20"引出排查：根因是时间戳目录嵌套在功能子目录下、旧 `_get_timestamp_dirs` 只扫一层 + 双条件触发，两因素叠加导致清理从未真正执行
- 排序 bug 在真实验证中暴露（export 最新快照被误删），说明真实验证能发现离线用例覆盖不到的组合问题；已补跨目录排序回归用例
- 旁路发现：直接 `python -c` 调 debug_utils 打印 🗑️ emoji 会 GBK `UnicodeEncodeError`（无 UTF-8 wrap 的入口）；真实脚本入口（md_import/math_upgrade/md_export）顶部均有 wrap，不受影响

**遗留事项更新**：
- （原）无
- （新增）无

### 2026-08-04：md_export 新增——Confluence → Markdown 导出（基于原型工程化）

| 类别 | 内容 |
|------|------|
| 新功能 | `scripts/md_export.py`：把 Confluence 页面（storage XHTML）导出为 Typora 兼容 Markdown——mathblock/mathinline 原生宏 → `$$...$$`/`$...$`（旧 mathjax 宏兼容）、code → ```语言 围栏、toc → `[toc]`、note/info/warning → 引用块、未知宏 → 注释保留；图片下载到 `<标题>.assets/`（`{附件id}_{原名}` 防重名，页面无图不建目录）；输出 `<标题>/<标题>.md + .assets/` 与 web2md / `md_import --dir` 目录结构对齐，导出树可闭环反向导入 |
| 脚本改动 | `common.py` 新增 `fetch_page`（md_export / math_upgrade 共用，429/5xx 重试）；`math_upgrade.py` 的 fetch_page 改为委托 common.fetch_page（行为与返回结构不变，无回归） |
| 配置 | `export_config` 分组：output_dir（默认 confluence_export，相对 cwd）/ recursive（默认 true）/ space；同步 config.example.py + scripts/config.py + SKILL.md（配置向导 19-21 项、子命令第 4 项、md_export 章节、文件结构） |
| CLI | `--page-id` / `--space` / `--recursive` / `--no-recursive` / `--output`；默认值走 config.py，CLI 覆盖 |
| 测试 | selftest +16 用例（TestMdExport：宏还原/CDATA 反转义/图片引用与 .assets 懒创建/树导出结构/递归开关/front-matter），60 → 76 全绿 |
| 验证 | 真实页面导出：73596957（TECS，34 mathblock + 190 mathinline + 7 图）、12714011（apriltag，74 code + 5 图）——front-matter/[toc]/`$$...$$`/`$...$`/表格/图片引用/代码围栏全部正确，`\frac` 未被 markdownify 转义 |

**过程要点**：
- 原型 `E:\study_data\code\python\test\confluence_to_markdown.py` 只认 v8 第三方 mathjax 宏、Basic Auth、独立配置；正式版改 PAT Bearer + 原生 mathblock/mathinline 支持 + 复用 common.py + `export_config` 配置
- markdownify 两个坑：① `convert()` 接收 **HTML 字符串**而非 soup（内部重新解析，传 soup 会 `'NoneType' object is not callable`）；② 新版默认**无** `language-` 提取且 `code_language_callback` 收到的是 `<pre>` 元素——需自定义回调从内部 `<code class="language-xx">` 提取
- CDATA 用占位符保护（html.parser 不解析 CDATA）；公式/代码/[toc]/未知宏注释全部走「占位符 → markdownify 后还原」，避免被 markdownify 转义（`\frac`、`_` 等）
- 真实页面边缘情况（均为源数据如此，转换忠实）：toc 宏嵌在 `<h1>` 内 → 输出 `# [toc] ...`；code 宏无 language 参数 → 空语言围栏
- 依赖：新增 beautifulsoup4 + markdownify（目标环境已装；脚本实例化时检测缺失并提示）

**遗留事项更新**：
- （原）无
- （新增）md_export 首版未知宏统一降级为注释（Confluence 内置 panel/lorem 等未专门处理）；toc 嵌标题内未做提取到标题外；`\_` 转义为 markdownify 默认行为（Typora 渲染正常）

### 2026-08-04：selftest 重复用例清理 + 文档数字/参数同步

| 类别 | 内容 |
|------|------|
| 脚本改动 | `scripts/selftest.py` 删除 `TestMdImport` 内重复定义的 `test_upload_attachment_updates_existing`（旧版 session.post/get mock 与新版 session.request 版本共存，旧版被覆盖成死代码），仅保留新版 |
| 测试 | 60 用例全绿（实测，2026-08-04；文档原 58 为更早时点遗留） |
| 文档同步 | README / SKILL.md / OPTIMIZATION_SUMMARY 用例数统一为 60；SKILL.md「升级数学公式」补 `--confirm` 参数说明（math_upgrade.py:525 已有该参数，与 config.example.py 注释对齐）；SKILL.md 文件结构"见 skills/.gitignore"笔误改为"见根目录 .gitignore" |

**过程要点**：
- 08-04 未提交的 base64 高亮保护修复（KNOWN_ISSUES 条目 + `md_import.py` `<img>` 保护 + selftest highlight 用例）保留不动，本次仅清理重复用例与同步文档
- 实测基线：confluence 60 / web2md 49 / md2zh 10 全绿

**遗留事项更新**：
- （原）无
- （新增）无

### 2026-08-03：md_import 自动目录宏（toc）

| 类别 | 内容 |
|------|------|
| 新功能 | 页面子标题（H2~H6）数量达到阈值时，导入时自动在正文顶部插入 Confluence 目录宏（`<ac:structured-macro ac:name="toc">`） |
| 配置 | `import_config.toc_enabled`（开关，默认 true）+ `import_config.toc_min_headings`（阈值，默认 4，用户确认）；H1 视为页面标题本身不计入 |
| 脚本改动 | `md_import.py` 新增 `_maybe_add_toc`（统计转换后 HTML 的 `<h2>`~`<h6>` 标签数，达标在正文最前插 toc 宏）；`_convert_md_to_storage` 末尾调用，单文件与 --dir 树导入共用 |
| 测试 | selftest +3 用例（达标插入 / 不达标不插入 / 开关关闭），58 用例全绿 |
| 验证 | 73596940（Commands）重跑导入，标题多自动补目录宏 |
| 同步 | config.example.py（+2 键）、config.py（+2 键）、SKILL.md（配置向导第 11 项、后续编号顺延） |

**过程要点**：
- toc 宏是自闭合标签，引入后暴露宏保护正则在自闭合场景的缺陷（见 KNOWN_ISSUES.md 2026-08-03，修复后 selftest 补 `test_self_closing_macro_does_not_swallow_images`）

**遗留事项更新**：
- （原）无
- （新增）toc 阈值（toc_min_headings）暂为全局配置，未做按页面覆盖

### 2026-08-03：文件夹树批量导入（--dir 模式）

| 类别 | 内容 |
|------|------|
| 新功能 | 把 web2md 输出的目录结构（标题文件夹 + 同名 .md + .assets）整棵导入 Confluence，保留层级（子文件夹 = 子页面，挂父页面下，任意深度） |
| 配置 | `import_config.tree_import`（功能开关，默认 false，配置向导首次询问）+ `import_config.fix_hierarchy`（confirm/auto/off，默认 confirm，移动前预览确认） |
| 脚本改动 | `_scan_tree`（含 .md 文件夹=节点、同名 md 优先、多 md 跳过提示、.assets 排除、无 md 中间文件夹跳级）→ `_build_plan`（只读查重+父级判定）→ `_execute_plan`（深度优先：新建挂父级/更新/按策略移动+ancestors、父级失败子节点跳过、_title_id_map 解析）；`_convert_md_to_storage` 抽取供单文件与树共用；`_update_page` 加可选 ancestors（None 保持/[] 移根/id 移父，单文件零影响） |
| CLI | `--dir <根>` / `--plan-only`（只读计划）/ `--yes`（跳过确认）/ `--fix-hierarchy`；--space/--align 默认从 config.py 读取 |
| 测试 | selftest +9 用例，55 用例全绿 |

**过程要点**：
- 用户决策：命中已有页面按 fix_hierarchy 决定是否移动（会影响空间内同名页面）；tree_import 默认关闭，开启需用户确认
- 与 md2zh 树形翻译镜像树（`<根名>_zh/`）对接：`web2md 抓取 → md2zh 翻译 → md_import --dir 导入` 完整流水线

**遗留事项更新**：
- （原）无
- （新增）树导入无断点续传（重跑会重新计划，幂等安全但重复查重）

### 2026-08-02：脚本完整性检查 + 恢复流程（容错增强）

| 类别 | 内容 |
|------|------|
| 流程改动 | SKILL.md「首次运行」新增脚本完整性检查（md_import.py / math_upgrade.py / common.py / selftest.py 缺失时提示按 git 恢复，不直接重写）；「容错与安全」新增脚本文件恢复条目（**先与用户确认是否需要恢复，确认后才执行** → git status 判定 → git checkout 恢复 → 版本丢失警示 → config.py 无法恢复需重跑向导） |

**过程要点**：
- 配置向导原本只检查 config.py，不检查脚本文件——脚本被删时无提示，执行直接报"文件不存在"
- git 恢复的是最近提交版本，未提交改动会丢失——重要改动需及时 commit（由用户决定提交时机）

**遗留事项更新**：
- （原）无
- （新增）无

### 2026-08-02：md_import 交互流程修正：配置优先、不再询问

| 类别 | 内容 |
|------|------|
| 流程改动 | SKILL.md 交互流程改为"直接读取 config.py 执行，不询问；用户主动提及变更才用 CLI 参数覆盖"；新增"取值优先级：用户显式指定 > config.py > 代码默认值"；删除冗余的"脚本自动：已存在→更新"步骤描述（属脚本内部默认逻辑） |

**过程要点**：
- 问题：交互流程仍是早期版本（每次导入询问父页面/标题/空间），与配置向导"后续调用不再询问"矛盾——实际导入时每次三连问
- 说明：脚本本身早已支持该优先级（配置化时实现），本次仅修正文档描述，无代码改动

**遗留事项更新**：
- （原）无
- （新增）无

### 2026-08-02：Claude 措辞通用化 + claude_verify → ai_verify 重构

| 类别 | 内容 |
|------|------|
| 流程改动 | SKILL.md / config.example.py / math_upgrade.py 中"Claude 验证 / Claude 依赖 / 不用 Claude"等 → "AI 助手 / AI 验证 / 不依赖 AI 助手" |
| 脚本改动（破坏性） | `upgrade_config.claude_verify` → `ai_verify`；CLI `--claude-verify` / `--no-claude-verify` → `--ai-verify` / `--no-ai-verify`（同步 math_upgrade.py / config.example.py / config.py / selftest.py / SKILL.md 五处） |
| 流程改动 | README 标题 `Claude Code Skills` → `AI Agent Skills`，导语/安装章节标注"AI 助手（Claude Code / Reasonix 等）" |
| 测试 | 42 用例全绿（键名改动无回归） |

**过程要点**：
- 动机：skill 原为 Claude 时代编写，文档与配置特指 Claude；改为中性表述，任何 AI 助手均可执行
- 旧配置键 `claude_verify` 与旧参数已失效，历史命令需改用 `--ai-verify`；config.py 的键名已同步迁移

**遗留事项更新**：
- （原）无
- （新增）无

### 2026-08-02：md_import 配置化：default_parent_id / default_page_name

| 类别 | 内容 |
|------|------|
| 脚本改动 | `md_import.py` 新增读取 `import_config.default_parent_id`（默认父页面 ID，留空不挂父级）与 `import_config.default_page_name`（默认页面标题，留空取 md 文件名）；取值优先级 **CLI 参数（--parent-id / --page-name）> 配置 > 默认值** |
| 流程改动 | 父级**仅新建页面生效**（已存在页面按标题整空间查重更新、位置不变）；`--page-name` 参数保留（用户决策） |
| 测试 | selftest +3 用例（配置读取/新建挂父级/CLI 覆盖），42 用例全绿 |
| 同步 | config.example.py（+2 键）、scripts/config.py（+2 键空值）、SKILL.md（配置向导第 7/8 项、交互步骤、CLI 注释、文件结构补 OPTIMIZATION_SUMMARY 行、自进化章节新增优化前读取/优化后追加规则） |
| 文档清理 | README 与本文档第六节用例数 39→42；内网地址改占位符（`http://<confluence-server>:8090`）；空间统计标注时点 |

**过程要点**：
- 用户决策：--page-name 保留 + 新增 default_page_name 配置（非删除参数）

**遗留事项更新**：
- （原）无
- （新增）README 未提 CLI 参数细节（保持现状）；config.py 中新键为空值，需使用时手动填入

### 2026-08-01：confluence-tools 大优化交接（初始工程化）

| 类别 | 内容 |
|------|------|
| 脚本改动 | `common.py`：`build_block_template`（left/center 宏模板）、`request_with_retry`（429/5xx 指数退避重试 + timeout）、`collect_space_pages`（分页收集）、`load_config`（CONFLUENCE_TOKEN 环境变量覆盖） |
| 脚本改动 | `md_import.py`：公式对齐配置（`import_config.math_align` + `--align`）、标题内存匹配（绕开 CQL title bug）、版本号流程修复（原硬编码 version=2 必 409）、409 自动重试、占位符随机 token、base64 图片跳过、`\*` 控制序列归一化、图片失败汇总报告 |
| 脚本改动 | `math_upgrade.py`：原生 `mathblock + alignment=left`（替代 mathinline+`\displaystyle` hack）、`_apply_alignment` 幂等（防版本虚涨）、span 剥壳保留内容（防 XHTML 400）、`_check_xhtml_balance` 标签配对校验（剔除 CDATA/注释防误报）、`_sanitize_latex`（`\*`→`*`）、批量遇错继续 + `--stop-on-error`、拉取失败兜底重试 |
| 测试 | `selftest.py` 39 个离线用例（mock 配置与网络），修改脚本后必须全绿 |
| 文档同步 | SKILL.md（配置向导规则收紧、对齐配置、容错与安全、自进化流程）／ KNOWN_ISSUES.md（8 条问题记录）／ README.md（confluence-tools 章节）／ config.example.py（math_align）／ 根目录 .gitignore（迁移 + `/config.py` 防误提交） |

**过程要点**：
- 真实环境验证：ES 空间 204/204、ALG 空间 50/50、新空间 111/111 全量升级通过；mathblock `alignment=left` 在 Confluence 9.2.1 服务器实测支持
- 协作风格（10 条）与遗留事项见下方章节，本批确立后沿用至今

**遗留事项更新**：
- （原）无
- （新增）草稿清理不可行（REST API 无法删草稿）；P3 有意不做：atlassian-python-api 依赖、批量并发处理

## 二、验证结果

- ES 空间 204/204、ALG 空间 50/50、新空间 111/111 全量升级通过
- mathblock `alignment=left` 在 Confluence 9.2.1 服务器实测支持
- toc 自动目录宏真实验证：73596940（Commands）重跑导入，标题多自动补目录宏
- 多轮真实页面导入/升级/修复验证（含 --dir 树导入、同名附件更新、自闭合宏修复后回归），全部闭环
- selftest：全部用例全绿（实测）

## 三、过程中的 bug 序列（按时间）

1. **硬编码 version=2** → 更新已有页面必 409 → 返回真实版本号
2. **全局删 `<span>`** → 破坏编辑器格式 → 只删 math class
3. **stdout 双重 wrap** → 多模块 import 时 print 崩溃 → 幂等化
4. **`$PWD / $OLDPWD` 误识别为公式** → 正则三规则（开头 $ 后禁空白、闭合 $ 前禁空白、内容禁 `<>`）
5. **`\*` 未定义控制序列** → `_sanitize_latex` 归一化
6. **span 嵌套删除 → XHTML 400** → 剥壳保留内容 + 禁嵌套匹配
7. **XHTML 检查器 CDATA 误报**（`<mmc::Irlock>` 当标签）→ 剔除 CDATA/注释
8. **`_apply_alignment` 非幂等 → 版本虚涨**（TECS v2→v6 内容不变）→ 已 left 跳过
9. **行内公式含不等式（< >）未被识别 → 导入 400** → md_import 两处放宽（math_upgrade 不放宽，见 KNOWN_ISSUES 08-02）
10. **mathblock CDATA 内 `](0)` 被图片正则误判** → `_convert_md_links` 保护宏区域
11. **同名附件上传 400 → 图片引用被覆盖** → `GET 查附件 id` + `POST {id}/data` 更新
12. **自闭合宏（toc）破坏保护段分割** → 宏保护正则二选一（自闭合/成对）

## 四、协作风格（本仓库通用约定）

1. **先方案后动手**：写代码前输出方案（含默认值/影响范围），用户确认后才实施；方案被否就重出
2. **任务清单跟踪**：多步任务用任务列表推进，不半途遗忘
3. **测试先行**：所有代码改动必须 selftest 全绿才交付；测试也随功能同步补
4. **真实环境验证**：代码改完在真实服务器验证（建测试页/跑批量），**验证产物用后即清**，不留残留
5. **证据驱动排查**：遇到问题先拉数据/日志定位根因（如 debug 目录判断失败阶段），不猜
6. **文档同步**：代码、配置模板、SKILL.md、KNOWN_ISSUES、README 保持一致
7. **诚实报告**：做过什么、没做什么、验证到什么程度，如实说明
8. **安全优先**：token 不落盘不打印；含真实凭据的文件不读全文；删除/批量操作被安全机制拦截时停下向用户解释，等明确授权
9. **一次性脚本即用即删**：临时验证脚本跑完删除，不留在 scripts/
10. **配置驱动设计**：脚本从 config.py 自给自足，无参执行；配置项改文件即生效

## 五、遗留事项

- **草稿清理**：Confluence 9.2.1 REST API 无法删除页面草稿（尝试 5 种方式均失败，草稿是编辑器私有机制）。"未发布更改"标记的草稿无害，关闭浏览器标签页随会话清理；顽固残留需管理员后台处理
- **P3 未做**（有意不做的）：atlassian-python-api 依赖、批量并发处理
- **README 未提 CLI 参数细节**（保持现状）
- **config.py 新键空值**（default_parent_id / default_page_name 等）需使用时手动填入
- **树导入断点续传**：已实现单次页面索引、固化 page ID/version 的计划和 checkpoint `--resume`（2026-08-11）
- **toc 阈值无按页面覆盖**（全局配置）
- **实机验证**：2026-08-11 本轮新增的歧义消除、分页、并发与 resume 仅完成离线 mock，仍需在受控真实空间验证权限/API 差异

## 六、环境速查

- Confluence：9.2.1（Data Center，build 9109），PAT Bearer 认证
- Python：`<python 解释器路径>`（需安装 requests / markdown2 / beautifulsoup4 / markdownify；执行前由 `dependency_check.py` 一次实际导入预检）
- 测试命令：`"<python>" -X utf8 scripts/test/selftest.py` → 全部用例通过
