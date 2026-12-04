# Confluence 工具配置向导

## 强制读取条件

当 `scripts/config.py` 不存在、配置同步门禁失败，或用户要求查看、补齐、修改配置时，
必须在任何探测、写配置或页面操作前完整读取本文件。读取后先向用户说明：
“已读取 `references/configuration-guide.md`，将按配置来源和逐项询问规则执行。”

## 初始化门禁

1. 检查关键脚本是否存在：`md_import.py`、`md_preflight.py`、`math_upgrade.py`、
   `toc_upgrade.py`、`md_export.py`、`common.py`、`config_parser.py`、
   `debug_utils.py`、`dependency_check.py`、`check_config_sync.py`、`package_check.py`。
   缺失或损坏时不要直接重写；先向用户说明，并在用户确认后按 git 状态恢复跟踪文件。
2. Python 路径确定后运行：

   ```bash
   "<python_path>" -X utf8 "<SKILL_DIR>/scripts/dependency_check.py"
   ```

   必须能实际导入 `requests`、`markdown2`、`beautifulsoup4`（`bs4`）、
   `markdownify` 和 `Pillow`（`PIL.Image`）。缺依赖时中断；安装前展示命令并取得用户批准。
3. `config.py` 已存在时运行：

   ```bash
   "<python_path>" -X utf8 "<SKILL_DIR>/scripts/check_config_sync.py"
   ```

   门禁比较七个配置分组的键集合和值类型，不比较值；退出码 1/2 时中断，
   按报告补齐后重新检查。配置使用 AST + `ast.literal_eval` 解析，拒绝函数调用、
   导入和其他副作用代码。

## 配置来源与交互规则

- 配置向导中所有值只来自用户本次输入；禁止读取或预填历史配置、旧会话日志、
  备份文件或其他 skill 副本。
- 先直接询问 Python 解释器路径。只有用户明确表示“不提供、请帮我找”后，才能扫描
  `where python`、Anaconda、PATH 等候选；找到后必须展示给用户选择，不能自动决定。
- Confluence 地址、PAT Token 和导入默认空间是必需项；缺一项即中断，且不创建半成品。
- 用户名、默认页面、默认父级等选填项必须明确询问是否留空。
- 使用普通文本逐项一问一答，不使用选项式提问工具承载 URL、Token、路径等开放输入。
- 配置确认后写入 `scripts/config.py`；真实凭据只能存在于该文件，不能写入模板、文档或日志。

## 七组配置项

### `common_config`

1. `python_path`：Python 解释器完整路径。
2. `confluence_url`：服务器基础 URL，必需，不以 `/` 结尾。
3. `confluence_user`：选填，仅记录，不参与认证。
4. `confluence_token`：PAT，必需；运行时可由 `CONFLUENCE_TOKEN` 环境变量覆盖。
5. `heading_math_mode`：`literal` 或 `mathinline`；默认 `literal`。
6. `toc_target_macro`：导入与目录升级共用的目标宏，`easy_heading` 或 `toc`；
   默认 `easy_heading`。`toc_upgrade.py --target` 可临时覆盖；旧配置中的
   `toc_upgrade_config.target_macro` 仅作为兼容回退读取。

### `manual_run_config`

1. `md_import_mode`：人工执行 `md_import.py --manual` 时选择 `file`（默认，单文件）或
   `tree`（目录树）。树模式还需 `import_config.tree_import=true`。
2. `md_import_dir`：`tree` 模式使用的根目录；建议填写绝对路径，留空时树模式报错。
3. `md_import_file`：仅在人工显式执行 `md_import.py --manual` 且选择 `file` 时作为单文件导入源；
   建议填写绝对路径，留空表示禁用。AI 助手执行导入时显式传入文件或目录，不使用该默认值。

### `import_config`

1. `space`：默认导入空间，必需。
2. `math_align`：`left` 或 `center`，默认 `left`。
3. `default_parent_id`：新建页面的默认父页面 ID；留空则建在空间根。
4. `default_page_name`：默认标题；留空取 Markdown 文件名。
5. `tree_import`：是否允许 `--dir` 树导入，默认 `false`。
6. `materialize_root_page`：是否把 `--dir` 传入的根文件夹实体化为根页面，默认 `false`。
   开启后优先使用同名 `.md`；缺少时创建空的 Confluence 页面而不补写本地文件，
   根目录内其他 `.md` 各自作为该根页面的直接子页面。
7. `fix_hierarchy`：`confirm`、`auto` 或 `off`，默认 `confirm`。
8. `toc_enabled`：是否按 `common_config.toc_target_macro` 自动插入目录宏，默认 `true`。
9. `toc_min_headings`：H2～H6 达到多少个时插入目录宏，默认 `4`。
10. `preflight_review`：上传前只读审核原件；有问题时创建并验证同级完整修复副本，默认 `true`。
11. `image_width`：本地图片附件的默认显示宽度，单位 px，默认 `750`；只接受非负整数，
    `0` 表示不统一设置。单页与树导入共用，非法值在创建网络会话前拒绝。
    源图片路径中的 `{width=... height=...}` 参数、HTML `width`/`height` 属性及
    `style="width: ...px; height: ...px"` 像素样式优先；任一维度已指定时不补默认宽度。
    无源尺寸时只设置宽度，高度按比例缩放；不重采样原图，不处理外链或 data URI 图片。
    修改配置只影响后续导入，不自动修改已有页面；已有页面的尺寸调整需指定范围。
12. `image_small_width_threshold`：小图例外阈值，单位为原图像素宽度 px，默认 `200`；
    只接受非负整数，`0` 关闭小图例外。非法值在网络会话及日志初始化前拒绝。
    当 `image_width` 非零且源文档未指定尺寸时，原图宽度严格小于阈值则按原宽显示，
    宽度等于或大于阈值则使用 `image_width`；高度、面积均不参与阈值判断。
    例如阈值 `200`、统一宽度 `750` 时，16 px 图显示为 16 px，200 px 和 482 px 图均显示为 750 px。
    `image_width=0` 时不补默认宽度，小图阈值也不介入；源文档明确尺寸始终优先。
    Pillow 只读图片尺寸，不重采样或修改上传字节；支持 PNG、JPEG、GIF、WebP 等栅格图片。
    无法识别尺寸时（例如 SVG），提示并沿用 `image_width`；需要指定尺寸时使用源文档宽高。
    单页和树导入共用此规则，仅影响后续导入，不自动回溯服务器上的已有页面。
13. `code_collapse_threshold`：导入生成的代码宏折叠阈值，默认 `10`；只接受非负整数。
    实际代码行数小于或等于阈值时 `collapse=false`，大于阈值时 `collapse=true`；
    `0` 表示折叠所有非空代码块，空代码块仍展开。非法值在网络会话及日志初始化前拒绝。
    按代码文本实际换行计数，CRLF、CR 和 LF 等价；不计围栏、语言标记或屏幕自动换行。
    忽略首尾空白行，内部空行和注释计入；HTML 实体及高亮包装按其代码文本计数。
    计数不删改代码正文或其他宏参数；行内代码、数学宏和已有原生代码宏保持原有处理方式。
    单页与树导入共用；仅影响后续上传或重新导入，不自动批量修改服务器已有页面。
14. `inline_code_font` 控制 Markdown 反引号标记的行内代码字体。默认值 `body` 使参数名、
    命令和函数名继承所在段落或表格单元格的字体。`monospace` 使用站点主题提供的等宽代码字体。
    两种模式都保留 `<code>` 标签，导出 Markdown 时仍可还原反引号。此项适用于后续单页与树导入。

### `upgrade_config`

1. `default_page`：数学升级默认页面 ID，可留空。
2. `space`：数学升级默认空间，可留空。
3. `math_align`：`left` 或 `center`，默认 `left`。
4. `auto_update`：验证后是否自动提交，默认 `true`。
5. `ai_verify`：是否等待人工确认，默认 `false`。
6. `recursive`：有页面 ID 时是否默认递归，默认 `true`。
7. `max_depth`：递归最大深度，`0` 表示不限。

### `toc_upgrade_config`

1. `default_page`：目录宏转换默认页面 ID，可留空。
2. `space`：空间范围默认值；建议留空，避免误触空间批量写入。
3. `recursive`：是否默认处理全部后代，默认 `false`；不设置深度上限。
4. `auto_update`：验证后是否自动提交，默认 `true`。
5. `ai_verify`：是否等待人工确认，默认 `false`。
6. `macro_parameters`：供导入或升级新建 Easy Heading 使用，不覆盖已有 Easy 宏参数：
   - `titleExpandClickable`：`true` / `false`，默认 `true`；
   - `hiddenEditedFlag`：插件内部标记，固定建议 `true`；
   - `navigationExpandOption`：展开策略，默认 `expand-all-by-default`；
   - `useNavigationHiddenMode`：悬停显示侧栏，默认 `true`；
   - 可选 `selector`、`wrapNavigationText`、`navigationTitle`。
   未知键、非法布尔值或非法枚举必须在远端写入前失败。

### `export_config`

1. `default_page`：默认导出页面 ID，可留空；与 `space` 不能同时设置。
2. `output_dir`：默认 `confluence_export`，支持相对或绝对路径。
3. `recursive`：页面导出是否默认包含后代，默认 `true`。
4. `space`：默认导出空间，可留空；与 `default_page` 不能同时设置。

### `debug_config`

1. `max_size_mb`：日志总大小阈值，默认 `50`。
2. `keep_recent`：至少保留的最近时间戳目录数量，默认 `20`。

## 运行期规则

- 后续执行直接读取 `scripts/config.py`，不重复询问；只有用户主动要求时才用 CLI 覆盖。
- 取值优先级：用户显式 CLI 参数 > `config.py` > 代码默认值。
- `--manual` 必须显式启用，并与 Markdown 位置参数、`--dir`、`--resume` 互斥；
  模式非法、所选路径为空或类型不匹配时，在连接服务器前失败；文件模式必须是已有 `.md`
  文件，树模式必须是已有目录且已开启 `import_config.tree_import`。
  `--manual --plan-only` 可预览树模式计划；不传 `--manual` 时不读取人工默认路径。
- 401、403、连接超时或配置门禁失败时，停止页面操作并引导重新配置。
- `config.py` 被 `.gitignore` 排除，git 无法恢复；丢失后必须重新运行配置向导。
