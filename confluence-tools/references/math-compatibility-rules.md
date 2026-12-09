# Confluence 数学公式兼容规则

## 强制读取条件

Markdown 单页、树导入、恢复上传、公式升级、`--confirm` 或已发布页面公式报错复查与
定点修复前，以及维护公式兼容逻辑时，必须按 `SKILL.md` 直接路由完整读取本文件，
不受 `preflight_review` 开关影响。
读取后在公开回执中列出本文件，并说明：“仅按已知规则转换数学宏正文，特殊结构先复核，
源文件格式、目标公式兼容性和实际渲染分别记录。”

## 目录

- [强制读取条件](#强制读取条件)
- [适用基线与职责](#适用基线与职责)
- [自动处理范围](#自动处理范围)
- [大括号矩阵的插件兼容](#大括号矩阵的插件兼容)
- [扩展依赖声明](#扩展依赖声明)
- [条件支持与环境差异](#条件支持与环境差异)
- [人工复核与写入阻断](#人工复核与写入阻断)
- [数据保护与审核记录](#数据保护与审核记录)
- [验证层次](#验证层次)

## 适用基线与职责

- 规则基于 Confluence 9.2.1 Data Center 的数学宏及 MathJax 2.7.9；合法 LaTeX 在目标
  环境中仍可能因扩展未加载而报 `Undefined control sequence`，不能据此认定源文档写错。
  插件 `com.tensixtwo.conf.latexmath` 5.1.16 默认预载部分扩展；默认配置清单不等于浏览器
  本次已成功加载。页面同时引用多个 MathJax 版本时，须取得运行时证据才能判断是否冲突。
- `scripts/math_compat.py` 是唯一规则实现；`md_preflight.py` 分析并报告，`md_import.py`
  在生成 storage 时应用，`math_upgrade.py` 同时处理新转换的公式和已有原生数学宏。
- 不新增配置或 CLI 参数，不自动探测服务器、安装扩展或改服务器配置。`\require` 使用
  下表列出的固定扩展名；它是公式级依赖声明，仍以目标环境提供这些扩展为前提。
- 这是已知规则检查器，不是完整 TeX 解析器。未知命令保留，不猜测替换；静态通过不表示
  所有公式都已实际渲染成功。目标渲染器或扩展版本变化时须重新验证，再修订规则基线。

## 自动处理范围

| 原写法 | 转换与边界 |
|---|---|
| `\dfrac` | 读取两个 TeX 参数，转换为局部作用域的 `{\displaystyle\frac...}`；支持嵌套分式及合法的省略花括号参数，避免 displaystyle 泄漏到后续公式 |
| `\operatorname{rank}` | 简单字母数字名称改为 `\mathop{\mathrm{rank}}\nolimits `；末尾保留空格，避免后续字母拼成错误命令 |
| `\operatorname*{argmax}` | 简单名称改为 `\mathop{\mathrm{argmax}} `，保留算子的上下标行为；已验证的 `B\acute{e}zier`、`SB\acute{e}zier` 名称也可转换 |
| 其他 `\operatorname` 参数、显式 `\limits` / `\nolimits` | 保留原命令，显式加载 `AMSmath`，避免粗暴替换改变文字排版或上下标语义 |
| `\wideparen{AOB}` | 仅对大写字母圆弧标签使用 `\overset{\mmlToken{mo}[stretchy=true]{⏜}}{AOB}`；其他参数人工复核 |
| `\iddots` | 改为 `\mathinner{⋰}`，保留向右上方延伸的省略号方向 |
| `\left\{\begin{matrix}...\end{matrix}\right.` | 仅在配对的 `matrix` 环境后紧接隐形右定界符时，将当前左定界符改为等价的 `\left\lbrace`；矩阵内容、行列和右定界符保持原文 |

### 大括号矩阵的插件兼容

- 数学插件 `com.tensixtwo.conf.latexmath` 5.1.16 的转换输出已复现：
  将 `\left\{\begin{matrix}...\end{matrix}` 改为 `cases` 后仍保留 `\right.`，
  使合法源公式在 MathJax 中报 `Missing \left or extra \right`。
- `MATH_COMPAT_MATRIX_LBRACE` 按完整 TeX 控制序列识别上述结构，跳过注释和转义
  反斜杠；允许命令间空白及注释，用环境栈匹配嵌套 `begin/end`，不跨错误闭合定位。
  同一公式内所有命中的结构均处理，二次转换无变化。
- 当前自动规则只覆盖 `matrix` 与隐形右定界符的组合；普通集合、正常闭合的大括号、
  `array` 等其他环境以及已有 `\lbrace` 不套用此规则。其他插件版本或环境变体需单独
  验证，不能将它们视为已验证安全。无法正确闭合的匹配矩阵进入人工复核。
- 只替换命中的定界符别名，不改成 `cases`，不调整对齐或重新组织矩阵；合法源
  Markdown 保持原文，预审仅报告兼容 changes，导入与升级在数学宏正文中应用。

### 扩展依赖声明

按下表命令或 `\begin{环境名}` 识别依赖，在当前公式前补缺少的 `\require{扩展名}`。
保留原命令与已有声明，不重复添加；精确命令集合只在 `scripts/math_compat.py` 维护。

| 扩展 | 已纳入的命令或环境 |
|---|---|
| `AMSmath` | 分式、二项式、极限算子、多重积分、带标箭头、括号和重音等命令，例如 `tfrac cfrac genfrac tbinom dbinom xleftarrow iiiint idotsint sideset injlim projlim varliminf varlimsup varinjlim varprojlim nobreakspace negmedspace negthickspace`；环境 `smallmatrix`、`subarray` |
| `AMSsymbols` | 244 个扩展专有命令，包括 `geqq leqq geqslant leqslant triangleq square varnothing`；已在核心定义的 `rightleftharpoons` 不额外声明 |
| `cancel` | `cancel bcancel xcancel cancelto` |
| `extpfeil` | `xtwoheadrightarrow xtwoheadleftarrow xmapsto xlongequal xtofrom` |
| `enclose` | `enclose` |
| `AMScd` | `minCDarrowwidth minCDarrowheight`；环境 `CD` |
| `mediawiki-texvc` | 保留 `oiint`、`vline` 的声明转换；`vline` 还需要 `AMSmath`。依赖目标预载条件，见下节 |

命令识别遵守完整控制序列边界，跳过 TeX 注释和转义反斜杠；不能用全局字符串替换处理
公式。已有扩展声明不会被删除、去重或重排，也不把注释中的声明视为已加载。所需扩展
的首次声明晚于首次使用时进入人工复核，例如 `a\geqslant b\require{AMSsymbols}`；
不能因声明存在于公式尾部而认定依赖已满足。

核心自带或自动加载的 `boldsymbol`、`verb`、`unicode`、`bbox`、`mathchoice`、`tag` 及
`align` 环境保持原有行为。当前 Safe 处理后 `\require{{AMSsymbols}}` 可用，不把嵌套
花括号单独判为错误；扩展名使用表中规范大小写，不依据 Windows 加载结果推断其他系统。

### 条件支持与环境差异

- `mediawiki-texvc` 不在默认 Safe 的可动态加载清单中；仅追加 `\require` 不能保证
  `oiint`、`vline` 等命令可用。插件默认预载时本次样例通过；保留现有声明转换并在相应
  变更消息注明条件，静态结果仍为 `renderer_validation=not_run`。单独取得目标转换与
  解析证据；不新增按外部证据条件放行或豁免的接口。
- 默认 Safe 拒绝通过 `\require` 加载 `autoload-all`、`autobold`，不能用它们兜底加载
  未知命令；按已验证的精确依赖处理，不调整服务器安全配置。
- 不统一给 `\color` 补扩展：`\color{red}{x}+y` 在核心中仅将 x 设为红色，加载 color
  后红色作用域可包含 x+y。新增颜色写法须核对作用域，解析无报错不足以确认语义等价。
- 已复现的 `\color{blue}\tilde x`、`\color{blue}\dot{...}`、`\hat` 和 `\text`
  直接跟随形式进入人工复核：核心按参数取值可能使后续命令缺参数，扩展则可能按声明着色。
  诊断定位到 `\color`；不自动改写或加载 color。显式颜色模型参数也要求单独核实。
  明确原作用域后，可在候选中写成 `{\color{blue}{\tilde x}}` 等显式分组，并分别在
  未加载/已加载 color 的初态核对符号、结构和继承颜色。保留已支持的显式参数写法；
  这项窄规则不表示所有其他颜色形式都已验证。
- `bm`、`SI`、`si`、`num`、`qty`、`coloneqq`、`textnormal` 的已测样例依赖插件默认宏
  或贡献扩展；不列入通用禁用表，也不把该配置下的成功推广到其他部署。
- `mathtip`、`texttip`、`toggle` 加载 action 后可生成交互 MathML；本模块不自动补该
  扩展，使用时需另行核实依赖并验收浏览器交互，不能只以解析成功交付。

## 人工复核与写入阻断

- `\multicolumn`、`\cline` 涉及矩阵跨列和分隔线，报告 `MATH_COMPAT_REVIEW_REQUIRED`。
  当前插件的 `multicolumn` 样例虽可解析，却未产生 `columnspan` 且误消费参数；`cline`
  样例解析失败。旧任务中个别矩阵的修复不能推广为通用替换，须核对行列、元素和分隔关系。
- `array` 列格式中的 `p{…}`、`@{…}`、`*{…}{…}` 进入复核：已复现解析成功却忽略列宽、
  列间内容或重复对齐；也检查 `*2{c}`、`@x`、`@\,` 等省略参数花括号的形式。
  普通 `c/l/r` 和已验证的分隔线保持原有行为，不重组矩阵内容。
- `\multirow`、`\underbracket`、`\mathbbm` 在当前核心与插件默认条件下的样例均未通过
  解析，进入复核；这是目标基线限制，不表示它们是非法 LaTeX。
- `\documentclass`、`\usepackage` 属于完整文档或宏包指令，转换预览样例中被移除；
  数学宏中遇到它们须复核，不能用 `\usepackage` 代替 MathJax 扩展声明。
- 上表之外的 `\wideparen` 参数、待转换命令缺参数，以及 `\def`、`\newcommand`、
  `\renewcommand`、`\let`、`\DeclareMathOperator` 等自定义宏进入人工复核；
  `\newenvironment`、`\renewenvironment` 虽受解析器支持，也须复核定义和作用域。
- 同一公式存在未解决问题时，保持该公式原文，不应用一部分改动后宣称修复。
- 预审开启时返回源文件路径、行列、规则 ID 和消息；格式本身仍可能是 `CLEAN`。
  修复只能进入已批准的修复副本，完成问题文件及最终对象复审后再上传。
- 预审关闭时，导入转换仍执行兼容检查。单页在页面写入前阻断；树导入实际执行前先转换
  全部待写文件，任一失败则不开始远端写入。关闭格式预审不能绕过兼容门禁。
- 升级及 `--confirm` 对未解决或尚未规范化的数学宏拒绝写入；允许美元符残留的开关
  不能绕过兼容检查。人工修复后重新生成候选并复核，不能只修改报告状态。

## 数据保护与审核记录

- 合法源 Markdown 无须为了 Confluence 改写，也不因纯兼容转换而新建 `__修复` 副本。
  原有格式修复、副本、容量拆分和哈希门禁规则继续生效。
- 导入先执行 `heading_math_mode`，再规范化原生数学宏；`literal` 标题保留字面公式，
  `mathinline` 标题与正文使用同一兼容规则，不调整现有标题展示政策。
- 只修改 `mathinline`、`mathblock` 的正文参数或纯文本正文；不重序列化整个页面。
  支持富文本宏内嵌数学宏；代码、注释、CDATA 中的伪标签不参与宏识别。参数按 XML
  文本解码一次，纯文本正文安全编码为 CDATA；宏 ID、非正文参数及其他正文保持原字节。
- 预审 `review.json` 单独保存 `format_status` 和 `math_compatibility`。后者含 profile、
  changes、issues、passed、renderer_validation；顶层 `status` 是综合门禁，兼容问题使其
  成为 `BLOCKED`。自动兼容转换只列入 changes，不列作源 Markdown 格式修复项。
- 升级 debug 保留原有 before/after/info，并增加 `math_compatibility.json`，记录公式序号、
  storage 正文偏移、公式内偏移、变更与问题。无变化不 PUT、不增加版本。

## 验证层次

1. **格式检查**：Markdown 定界符、花括号、环境及 XHTML 结构检查。
2. **已知兼容检查**：本模块的规则匹配、候选检查和幂等验证；默认
   `renderer_validation=not_run`，不能改称“全部公式渲染通过”。
3. **插件转换检查**：扩展依赖或结构兼容性需验证时，对照原数学宏与 `body.view` 中
   `script[data-latex-markup]` 的最终 TeX；候选可通过不保存页面的
   `POST /rest/api/contentbody/convert/view` 核对。检查定界符及环境作用域是否保留；
   数量相等只能用于筛查，不能据此判定任意 TeX 正确。API HTML 没有错误提示、storage
   一致或候选保存成功，均不能代替这一步。该结果与 `renderer_validation` 分开记录，
   共享模块本身不自动连接服务器。
4. **渲染器解析**。以插件最终 TeX 和显示模式为输入，使用与目标一致的 MathJax 版本、
   资源、Safe 策略和宏配置。已发布页面报错复查和候选验证分别执行以下两项。

   - **逐页冷启动**。每页从独立的基础上下文开始，按 `body.view` 的数学宏原顺序解析。
     待核实扩展不提前预载，保留公式自身的显式 `\require` 和目标支持的按需加载。
     记录报错和相关扩展首次加载的宏序号。
   - **公式独立解析**。每个输入从与逐页冷启动相同的初态开始，隔离其他公式留下的
     扩展、宏、环境和标签等状态。同一运行条件下可按完全一致的最终 TeX 和显示模式
     去重，并映射回全部出现位置。复用上下文时须确认每次解析前与初态一致。
     状态变化后重建上下文，无法证明初态一致时逐式新建。

   有证据支持的目标预载条件另作对照，预载通过只覆盖该条件。以 MathJax 2.7.9 为例，
   前面的 `\tag` 可按需加载 `AMSmath`，使后面未声明依赖的 `\tfrac` 暂时通过。
   候选用相同条件复测，并核对符号、颜色作用域、行列和跨度等语义。
   分别记录各条件的版本、配置、初始扩展、资源哈希、页数、公式数、去重数和报错位置。
   渲染器或必要配置不可用时记录未运行或待核实，离线解析与实际浏览器验收分开记录。
5. **页面效果与性能**：storage/view 回读和浏览器显示、加载性能分别记录；公网效果由实际
   公网环境确认。用户选择自行验收时，不擅自追加页面测试或宣称已完成。

回归用例位于 `scripts/test/selftest.py` 的 `TestMathCompatibilityRules` 和
`TestMathCompatibilityIntegration`，覆盖命令与环境依赖、声明顺序、结构复核、条件消息、
三个入口及确认、写入前阻断与幂等性。未知命令继续保留，不建立“未列出即禁止”的规则。
