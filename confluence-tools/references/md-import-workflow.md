# Markdown 导入流程

## 强制读取条件

执行 `md_import.py` 的单页导入、文件夹树导入或断点恢复前，必须完整读取本文件。
读取后先向用户说明：“已读取 `references/md-import-workflow.md`，将按导入范围、
预审、页面消歧和并发保护规则执行。”

## 目录

- [命令入口](#命令入口)
- [通用流程](#通用流程)
- [页面定位与并发](#页面定位与并发)
- [Markdown 与 storage 规则](#markdown-与-storage-规则)
  - [代码围栏和 Mermaid](#代码围栏和-mermaid)
- [文件夹树导入](#文件夹树导入)
- [完成检查](#完成检查)

## 命令入口

```bash
"<python_path>" -X utf8 "<SKILL_DIR>/scripts/md_import.py" "<md文件>" [--page-id ID] [--parent-id ID] [--page-name NAME] [--space KEY] [--align left|center] [--force] [--preflight-review|--no-preflight-review]
"<python_path>" -X utf8 "<SKILL_DIR>/scripts/md_import.py" --manual [--page-id ID] [--parent-id ID] [--page-name NAME] [--space KEY] [--align left|center] [--force] [--preflight-review|--no-preflight-review]
"<python_path>" -X utf8 "<SKILL_DIR>/scripts/md_import.py" --dir "<根文件夹>" [--space KEY] [--align left|center] [--fix-hierarchy confirm|auto|off] [--plan-only] [--yes] [--force] [--preflight-review|--no-preflight-review]
"<python_path>" -X utf8 "<SKILL_DIR>/scripts/md_import.py" --resume "<tree_plan.json>" [--yes] [--force]
```

## 通用流程

1. 使用用户指定的 Markdown 文件或目录，并直接读取 `import_config`；不重复询问配置已有值。
   人工运行可显式传 `--manual`，按 `manual_run_config.md_import_mode` 选择 `file`（默认，
   读取 `md_import_file`）或 `tree`（读取 `md_import_dir`）。该开关与位置参数、`--dir`、
   `--resume` 互斥；文件必须是已有 `.md`，目录必须存在且开启 `import_config.tree_import`，
   并在远端操作前显示完整路径。树模式复用 `--dir` 流程，支持 `--plan-only`、`--yes`
   和 `--fix-hierarchy`；例如 `md_import.py --manual --plan-only` 先预览目录树计划。
   AI 助手执行导入时始终显式传入文件或目录范围，不使用人工默认值。
2. 用户主动指定 `--space`、`--parent-id`、`--page-id`、`--page-name`、`--align`
   等参数时覆盖配置；不得自行推断更窄或更宽范围。
3. 先计算最终 `preflight_review`。开启时，按 `SKILL.md` 的直接路由，在任何远端查询或写入前
   同时完整读取 `md-import-preflight-rules.md`，只读预审全部待写文件。助手同时按入口直接路由的
   `md-import-splitting-rules.md` 全量评估容量；格式通过且无需拆分时才直接上传原件。需要修复
   或拆分时在同级完整 `__修复` 副本中处理，并执行“全部受影响文件通过 → 最终目录全量通过”
   的两级复审。关闭格式预审不等于关闭容量评估；关闭时明确提示风险。
4. 任一必要页面、附件或树节点失败时，整体命令返回非零；不得把部分成功报告为全部成功。
5. 最终审核对象与实际上传对象必须是同一个文件或目录；远端写入前重新核对全对象哈希，
   审核后发生变化时停止并要求重审。

## 页面定位与并发

- `--page-id` 是精确选择器。否则按空间 + 标题查找；`--parent-id` 同时参与同名消歧。
- 查询严格返回 `FOUND`、`NOT_FOUND` 或 `ERROR`。只有 `NOT_FOUND` 可以新建；
  同名多候选、分页失败、API 异常均为 `ERROR`，禁止猜测或误建。
- 新建页面时 `default_parent_id` 或 `--parent-id` 决定父级；更新已有页面时位置默认不变。
- 更新提交核对源 ID、空间、标题、父级、版本和正文哈希，写后立即回读；失败或状态不明
  不记完成。409 默认失败；显式 `--force` 仅允许从身份未变的最新基线重试一次。
- 新建取得 ID 后核对实际正文和父级；响应缺失时不能重复新建。完整树与导航、局部更新和
  再次导入的审核边界由入口直接路由的页面树更新流程规定。
- 图片上传失败时保留原始引用、汇总失败项，并将页面或树节点标记为失败。
- `data:` URI 不作为本地附件上传，保留原始引用并汇总提示。

## Markdown 与 storage 规则

- 独占一行的 `[toc]` 转为 `common_config.toc_target_macro` 指定的目录宏；
  自动插入前同时检查原生 `toc` 和 Easy Heading，避免重复目录。
- H2～H6 数量达到 `toc_min_headings` 且 `toc_enabled=true` 时，才按同一通用配置自动插入目录宏。
- 标题 H1～H6 按 `common_config.heading_math_mode` 处理：`literal` 保留 `$...$`，
  `mathinline` 使用原生行内宏；正文公式仍按导入转换规则处理。
- Confluence storage 必须保持 XHTML 合法；代码、公式、宏和 CDATA 先保护再转换，
  `<br>` / `<hr>` 使用自闭合形式。
- 脚注 `[^标签]` 与 `[^标签]: 正文` 生成可对应的页内引用和脚注正文，保留正文中的
  文本、代码及公式；不得把脚注定义当成普通链接定义丢弃。源定义及转换结果的完整性
  由预审检查，规则见入口直接路由的 `md-import-preflight-rules.md`。
- 正文 `==高亮==` 转为 `<strong>` 前，完整保护 `code`、`pre`、已有宏及图片区域；
  代码中的 `==` 和图片属性不参与匹配，也不得跨保护区域配对高亮标记；代码反斜杠保持原样。
  脚注和高亮处理只作用于转换结果，不为规避转换器缺陷而改写合法源 Markdown。
- 公式兼容按入口直接路由的 `math-compatibility-rules.md` 执行；三入口共用
  `math_compat.py`。合法源 Markdown 不作兼容替换，生成数学宏时再规范化。
  源格式与目标兼容性分别记录；需要人工复核的公式阻断写入。关闭预审时仍检查候选，
  树导入在首个远端写入前完成全部待写 Markdown 的转换检查。

### 代码围栏和 Mermaid

保留围栏语言、代码缩进、反斜杠及逻辑换行。C++ 和 Bash 使用对应的代码宏语言，空行仍按既有规则参与折叠计数。

1. 识别 Mermaid 围栏并保留完整源码。获得页面 ID 后，查询该页 Gliffy 原生附件的版本和内嵌源码。同页已有相同图表时复用它，包括已经命名的图表。相同源码的多个出现位置各有独立宏 ID。
2. 新图在本机渲染为 SVG 和 PNG，从站点取得 Gliffy 空白模板，保存含 Mermaid 源码的原生图和 PNG。渲染器可读取本机 Markdown Preview Enhanced 的 Mermaid 浏览器脚本，也可通过环境变量 `MERMAID_JS` 指向本机 `mermaid.min.js`。浏览器可以通过 `CHROME_BIN` 指定，或使用自动发现的 Chrome、Edge 或 Chromium。复用已有图表仅需站点访问。
3. 保存前检查同名附件，保存后回读原生源码。请求结果不明确时先查询附件。确认站点宏输出实际预览图、可解码的 PNG 和全屏查看器后，再把源码块替换为 Gliffy 宏。发布完成后按页面版本、顺序和数量核对正文里的图。
4. 图表准备或核验失败时报告对应图，并将该导入标为失败。新页已有可读源码，已有页面在所需图表准备失败时保留当前正文。树续传复用已记录的页面 ID 和已保存的附件。报告中单列编辑入口的状态，完整的交互编辑须另行验证。

## 文件夹树导入

- 每个含 `.md` 的文件夹是一个页面；优先使用与文件夹同名的 `.md`；子文件夹是子页面，
  `.assets/` 只作为附件源；没有 `.md` 的中间文件夹跳级。
- `materialize_root_page=true` 时，传入的根文件夹始终实体化为根页面：有同名 `.md`
  就作为正文，否则创建空页面但不在本地补文件；根目录内其他 `.md` 作为直接子页面。
  已存在的空根节点只复用，不用空正文覆盖用户后来填写的内容。
- 需要修复或拆分时先完整复制用户指定的根文件夹；初始名称、附件和层级与原目录一致。
  拆分后按最终文件生成页面树，原逻辑根标题不带 `__修复`。已拆分整章备份放在上传范围外。
- 修复副本重名时必须询问覆盖、另起同级名称或取消；不得静默覆盖。状态报告放在副本旁边，
  不放入待上传目录。
- 助手流程：全目录格式与容量评估 → 必要时副本修复／均衡拆分 → 两级复审 →
  按最终文件扫描建树 → 一次拉取空间索引 →
  生成只读计划 → 处理移动确认 → 最终哈希复核 → 父先子后执行。
- 计划固化 page ID、源身份/父级/版本/storage 哈希及源 Markdown 哈希；同一 page ID
  被多个节点命中时整批拒绝。空间索引之后逐页读取正文建立基线，读取失败不执行计划。
- `fix_hierarchy=confirm`：存在移动时每次展示计划并等待确认；`auto`：直接移动；
  `off`：更新正文但不移动。
- `--plan-only` 只审核并生成计划，不创建副本、不拆分、不执行远端写入；发现待修复问题时停止。
  助手先列出全目录容量与拟拆分清单；该命令本身不提供自动拆分功能。
  `--yes` 可跳过重复确认，但不能代替修复副本重名选择。
- 写后核实通过才完成节点并更新 `tree_plan.json`。`--resume` 先重新核对已完成节点的
  verified 记录及引用附件的 ID/名称/版本/大小，再跳过写入。格式 2 的检查点绑定完整输入
  快照，包含本地附件；源文件变化、旧计划缺少基线、新建 pending 均停止相应项。
  恢复模式启动时不得先清理日志，以免检查点在读取前被删除。
- 每次已核实的写入刷新发布记录，附件阶段失败也保留最新远端基线。页面全部完成后绑定
  源 Markdown 哈希。发布记录中的专用转换待审标记或远端偏移会阻止普通整页导入。
- 树导入开启预审时，必须在远端查询前先验证全部待写页面；任何问题未完成两级修复复审时
  零远端写入。

## 完成检查

- 报告页面 ID、版本以及成功/失败汇总。
- 树导入核对页面数量和父子关系；附件失败不得隐藏。拆分导入还要核对正文顺序、公式数量、
  图片引用、目录和实际渲染锚点；保存源章节／分段文件／页面 ID 对应表。
- 内容核验和加载性能分开报告；不得用 API 成功或容量下降代替浏览器性能验证。
- 分别说明源格式、已知兼容规则、目标渲染器解析及页面显示的验证结果；静态检查
  的 `renderer_validation=not_run` 不得写成已渲染通过。
- 复盘本次审核规则与修复：可稳定复现、适用于其他文档的通用问题，按维护规则提出脚本
  优化并配套回归测试；只对当前内容成立的个例，向用户询问是否记入 `KNOWN_ISSUES.md`，
  未经确认不记录。
- 真实测试只操作明确授权的测试页面，完成后按精确 ID 删除。
