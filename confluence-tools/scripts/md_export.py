"""
Confluence → Markdown 导出工具 (Confluence 9.x)

将 Confluence 页面（storage format XHTML）导出为 Typora 兼容的 Markdown：

- mathblock / mathinline 原生宏 → $$...$$ / $...$（旧 mathjax 宏兼容）
- code 宏 → ```语言 围栏
- toc / Easy Heading 目录宏 → 省略
- note / info / warning / tip 等提示宏 → 引用块
- 图片附件下载到 <标题>.assets/，md 内引用改写为相对路径
- 输出目录结构：<标题>/<标题>.md + <标题>.assets/；同层标题冲突时目录改为
  <page_id>_<标题>，导出的目录树可直接用 md_import --dir 反向导入

用法:
  python md_export.py --page-id <ID> [--recursive|--no-recursive] [--output <目录>]
  python md_export.py --space <KEY> [--output <目录>]

配置从 scripts/config.py 读取（CLI 参数可覆盖默认值）。
"""

import os
import re
import sys
import io
import html
import json
import argparse
import secrets
import datetime
import hashlib
from urllib.parse import urljoin, urlsplit, urlunsplit, parse_qsl, urlencode, unquote

from dependency_check import require_dependencies
require_dependencies()

import requests
from pathlib import Path

# 修复 Windows GBK 终端 emoji 编码问题（幂等，与 md_import/math_upgrade 一致）
if getattr(sys.stdout, 'encoding', '').lower() not in ('utf-8', 'utf8'):
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')

from bs4 import BeautifulSoup
import markdownify

from common import (SKILL_ROOT, load_config, request_with_retry,
                    collect_space_pages, collect_paginated_results, fetch_page,
                    resolve_attachment_owner)
from debug_utils import cleanup_debug


class ConfluenceExporter:
    """Confluence 页面 → Typora 兼容 Markdown 导出器"""

    def __init__(self, space_key=None, recursive=None, output_dir=None):
        cfg = load_config()
        common = cfg['common_config']
        export_cfg = cfg.get('export_config', {})
        debug_cfg = cfg.get('debug_config', {})

        self.base_url = common['confluence_url'].rstrip('/')
        self.space_key = (
            space_key if space_key is not None else export_cfg.get('space', ''))
        self.default_page = export_cfg.get('default_page', '') or None
        self.recursive = recursive if recursive is not None else bool(
            export_cfg.get('recursive', True))
        self.output_dir = Path(output_dir or export_cfg.get('output_dir', 'confluence_export'))
        self.output_dir.mkdir(parents=True, exist_ok=True)

        self.session = requests.Session()
        self.session.headers.update({
            'Authorization': f"Bearer {common['confluence_token']}",
        })
        self.headers = {'Content-Type': 'application/json'}

        # 调试目录：每页原始 storage 快照（与 md_import/math_upgrade 一致的机制）
        self.debug_dir = os.path.join(SKILL_ROOT, 'logs', 'export')
        os.makedirs(self.debug_dir, exist_ok=True)
        cleanup_debug(os.path.join(SKILL_ROOT, 'logs'),
                      int(debug_cfg.get('max_size_mb', 50)),
                      int(debug_cfg.get('keep_recent', 20)))

        # 占位符随机后缀：防止与页面正文撞车
        self._token = secrets.token_hex(4)
        # CDATA 内容缓存（html.parser 不解析 CDATA，先替换为占位符）
        self._cdata = []
        self._link_labels = {}
        # 附件列表缓存（每页拉一次）
        self._attachments_cache = {}
        self._views = {}
        self._page_spaces = {}
        self.unresolved_links = []
        self.attachment_checks = []
        # 统计
        self.stats = {'pages': 0, 'images': 0, 'failed_images': 0,
                      'skipped_macros': set(),
                      'code_tables_single': 0, 'code_tables_multi': 0,
                      'code_tables_irregular': 0}
        self.failed_pages = []
        self.name_conflicts = []
        self.table_warnings = []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()

    def close(self):
        self.session.close()

    # ── 1. 数据获取 ──

    def fetch_page(self, page_id):
        """拉取页面详情（委托 common.fetch_page，429/5xx 已内置重试）"""
        return fetch_page(self.session, self.base_url, page_id,
                          expand='body.storage,body.view,version,space,ancestors')

    def get_child_pages(self, page_id):
        """拉取直接子页面，返回 [(id, title), ...]"""
        url = f"{self.base_url}/rest/api/content/{page_id}/child/page"
        rows = collect_paginated_results(
            self.session, url, base_url=self.base_url, params={'limit': 200})
        return [(r['id'], r['title']) for r in rows]

    def fetch_attachments(self, page_id):
        """分页拉取页面全部附件列表"""
        if page_id in self._attachments_cache:
            return self._attachments_cache[page_id]
        url = f"{self.base_url}/rest/api/content/{page_id}/child/attachment"
        result = collect_paginated_results(
            self.session, url, base_url=self.base_url,
            params={'expand': 'version', 'limit': 200})
        self._attachments_cache[page_id] = result
        return result

    def _download_attachment(self, attachment, assets_dir):
        """下载单个附件到 assets 目录，返回本地文件名（{id}_{原名}）；失败返回 None"""
        raw_title = str(attachment.get('title', '')).replace('\\', '/')
        basename = self._sanitize_filename(raw_title.rsplit('/', 1)[-1])
        safe_id = re.sub(r'[^A-Za-z0-9_-]', '_', str(attachment.get('id', 'attachment')))
        filename = f"{safe_id}_{basename}"
        dl = attachment.get('_links', {}).get('download')
        if not dl:
            print(f"  ⚠️ 附件无下载链接: {attachment.get('title')}")
            return None
        url = dl if dl.startswith('http') else self.base_url + dl
        parts = urlsplit(url)
        query = [(key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True)
                 if key != 'download']
        url = urlunsplit(parts._replace(query=urlencode(query + [('download', 'true')])))
        temporary = None
        try:
            resp = request_with_retry(self.session, 'GET', url, stream=True,
                                      timeout=60, retry_on=(429, 500, 502, 503, 504))
            resp.raise_for_status()
            assets_root = Path(assets_dir).resolve()
            destination = (assets_root / filename).resolve()
            try:
                destination.relative_to(assets_root)
            except ValueError:
                raise ValueError(f'附件路径越界: {filename}')
            digest, size = hashlib.sha256(), 0
            temporary = destination.with_name(destination.name + '.' + secrets.token_hex(4) + '.part')
            with open(temporary, 'wb') as f:
                for chunk in resp.iter_content(chunk_size=8192):
                    if chunk:
                        f.write(chunk)
                        digest.update(chunk)
                        size += len(chunk)
            expected_size = attachment.get('extensions', {}).get('fileSize')
            if expected_size is not None and int(expected_size) != size:
                raise ValueError('附件下载字节数与原件元数据不一致')
            temporary.replace(destination)
            self.attachment_checks.append({
                'page_id': attachment.get('_owner_page_id'),
                'attachment_id': str(attachment['id']), 'filename': attachment['title'],
                'version': attachment.get('version', {}).get('number'),
                'size': size, 'sha256': digest.hexdigest(), 'path': str(destination),
                'verification': 'downloaded_original',
            })
            return filename
        except Exception as e:
            print(f"  ⚠️ 附件下载失败 {filename}: {e}")
            return None
        finally:
            if temporary is not None and temporary.exists():
                temporary.unlink()

    # ── 2. storage XHTML → Markdown ──

    def _placeholder(self, kind, i):
        return f"⟦MDX-{self._token}-{kind}-{i}⟧"

    def _protect_cdata(self, storage_html):
        """把 <![CDATA[...]]> 内容存起来并替换为占位符（html.parser 不解析 CDATA）"""
        self._cdata = []

        def repl(m):
            self._cdata.append(m.group(1))
            return self._placeholder('CDATA', len(self._cdata) - 1)

        return re.sub(r'<!\[CDATA\[(.*?)\]\]>', repl, storage_html, flags=re.DOTALL)

    def _macro_body_text(self, macro):
        """取宏正文文本：plain-text-body（CDATA）> body 参数 > equation 参数（旧 mathjax 宏）"""
        body = macro.find('ac:plain-text-body')
        if body is not None:
            text = body.get_text()
            m = re.fullmatch(rf'⟦MDX-{self._token}-CDATA-(\d+)⟧', text.strip())
            if m:
                return self._cdata[int(m.group(1))].strip()
            return text.strip()
        for param_name in ('body', 'equation'):
            param = macro.find('ac:parameter', {'ac:name': param_name})
            if param is not None:
                return html.unescape(param.get_text()).strip()
        return ''

    def _convert_macros(self, soup):
        """把 Confluence 宏替换为占位符元素或省略，返回转换载荷。

        math_blocks: {占位符: LaTeX}     → $$...$$
        math_inlines: {占位符: LaTeX}    → $...$
        codes: {占位符: 代码原文}        → 围栏内内容
        """
        math_blocks = {}
        math_inlines = {}
        codes = {}
        unknowns = []
        counters = {'MB': 0, 'MI': 0, 'CODE': 0, 'UNK': 0}

        def ph(kind):
            i = counters[kind]
            counters[kind] += 1
            return self._placeholder(kind, i)

        for macro in soup.find_all('ac:structured-macro'):
            name = macro.get('ac:name', '')
            if name in ('mathblock', 'mathjax-block-macro'):
                content = self._macro_body_text(macro)
                p = ph('MB')
                math_blocks[p] = content
                div = soup.new_tag('div')
                div.string = p
                macro.replace_with(div)
            elif name in ('mathinline', 'mathjax-inline-macro'):
                content = self._macro_body_text(macro)
                p = ph('MI')
                math_inlines[p] = content
                span = soup.new_tag('span')
                span.string = p
                macro.replace_with(span)
            elif name == 'code':
                lang = ''
                lang_param = macro.find('ac:parameter', {'ac:name': 'language'})
                if lang_param:
                    lang = lang_param.get_text(strip=True)
                content = self._macro_body_text(macro)
                p = ph('CODE')
                codes[p] = content
                pre = soup.new_tag('pre')
                code = soup.new_tag('code')
                if lang:
                    code['class'] = f'language-{lang}'
                code.string = p
                pre.append(code)
                macro.replace_with(pre)
            elif name in ('toc', 'easy-heading-free'):
                # 目录宏是 Confluence 展示结构，Markdown 导出不保留。
                # 宏可能嵌在标题内；只删宏节点，保留父标题和后续正文。
                macro.decompose()
            elif name in ('note', 'info', 'warning', 'error', 'tip', 'success'):
                # 提示宏 → 引用块（保留宏内部内容）
                body = macro.find(['ac:rich-text-body', 'ac:plain-text-body'])
                bq = soup.new_tag('blockquote')
                if body:
                    for child in list(body.children):
                        bq.append(child.extract())
                macro.replace_with(bq)
            elif name == 'anchor':
                macro.decompose()
            else:
                # 未知宏：保留正文，并在正文前放可还原的原始 XHTML 注释。
                raw_xhtml = str(macro)
                for i, cdata in enumerate(self._cdata):
                    raw_xhtml = raw_xhtml.replace(
                        self._placeholder('CDATA', i), cdata)
                encoded_xhtml = html.escape(raw_xhtml, quote=False).replace(
                    '--', '&#45;&#45;')
                p = ph('UNK')
                unknowns.append((p, name, encoded_xhtml))
                div = soup.new_tag('div')
                marker = soup.new_tag('span')
                marker.string = p
                div.append(marker)
                body = macro.find(['ac:rich-text-body', 'ac:plain-text-body'])
                if body is not None:
                    for child in list(body.children):
                        div.append(child.extract())
                macro.replace_with(div)
                self.stats['skipped_macros'].add(name)

        return math_blocks, math_inlines, codes, unknowns

    def _drop_empty_pres(self, soup):
        """删除空 <pre>（仅 <br>/空白，页面作者留白用）——避免 markdownify 输出空代码围栏"""
        for pre in soup.find_all('pre'):
            if not pre.get_text(strip=True):
                pre.decompose()

    def _rendered_anchor(self, rendered, text, page_id, target_id, anchor):
        """Use an unambiguous rendered native link and verify the target HTML ID."""
        candidates = set()
        for node in rendered.find_all('a', href=True):
            if node.get_text().strip() != text:
                continue
            href = node['href']
            parts = urlsplit(href)
            if parts.netloc and parts.netloc != urlsplit(self.base_url).netloc:
                continue
            if not parts.fragment:
                continue
            resource = (node.get('data-linked-resource-id')
                        or dict(parse_qsl(parts.query)).get('pageId')
                        or (str(page_id) if href.startswith('#') else None))
            if target_id is not None and resource != str(target_id):
                continue
            fragment = unquote(parts.fragment)
            if fragment != anchor and not fragment.endswith('-' + anchor):
                continue
            if resource:
                candidates.add((str(resource), href, fragment))
        if len(candidates) != 1:
            return ''
        resource, href, fragment = candidates.pop()
        if resource not in self._views:
            target = self.fetch_page(resource)
            self._views[resource] = target['raw']['body']['view']['value']
        target = BeautifulSoup(self._views[resource], 'html.parser')
        if target.find(id=fragment) is None and target.find('a', attrs={'name': fragment}) is None:
            return ''
        if href.startswith('#'):
            href = f'/pages/viewpage.action?pageId={resource}' + href
        return urljoin(self.base_url + '/', href)

    def _convert_links(self, soup, rendered_html='', page_id=None):
        """ac:link（内链/外链/附件/用户链接）→ <a> 标签，由 markdownify 转 markdown 链接

        ri:url → 外链；ri:page / ri:child-page → 有 content-id 时生成页面 URL，
        仅有 content-title（无 id）则保留标题文本（无法构造可靠 URL）。
        纯文本 CDATA 不交给 HTML 解析；锚点使用已核实的渲染 URL。
        """
        rendered = BeautifulSoup(rendered_html, 'html.parser')
        for link in soup.find_all('ac:link'):
            body = link.find(['ac:plain-text-link-body', 'ac:link-body'])
            text = body.get_text().strip() if body else ''
            for i, cdata in enumerate(self._cdata):
                text = text.replace(self._placeholder('CDATA', i), cdata)
            href = ''
            anchor = link.get('ac:anchor', '')
            ri = link.find(['ri:page', 'ri:child-page', 'ri:url',
                            'ri:attachment', 'ri:user'])
            if ri is None:
                text = text or anchor
            elif ri.name == 'ri:url':
                href = ri.get('ri:value', '')
                if not text:
                    text = href
            elif ri.name in ('ri:page', 'ri:child-page'):
                cid = ri.get('ri:content-id', '')
                title = ri.get('ri:content-title', '')
                if not text:
                    text = title or '页面'
                if cid:
                    href = f"{self.base_url}/pages/viewpage.action?pageId={cid}"
            elif ri.name == 'ri:attachment':
                if not text:
                    text = ri.get('ri:filename', '附件')
            else:  # ri:user
                if not text:
                    text = ri.get('ri:userkey', '用户')
            if anchor:
                target_id = (ri.get('ri:content-id') if ri is not None
                             and ri.name in ('ri:page', 'ri:child-page') else
                             (page_id if ri is None else None))
                try:
                    href = self._rendered_anchor(rendered, text, page_id, target_id, anchor)
                except Exception:
                    href = ''
                if not href:
                    self.unresolved_links.append({'page_id': str(page_id),
                                                  'text': text, 'anchor': anchor})
                    # Keep the label and the unresolved locator visible in the artifact.
                    text += f' [未解析锚点: {anchor}]'
            if not text:
                link.decompose()
                continue
            a = soup.new_tag('a', href=href) if href else soup.new_tag('span')
            # markdownify can emit literal <T> or an unescaped closing bracket
            # inside link labels. Restore an explicitly escaped label afterwards.
            label_key = self._placeholder('LINKTEXT', len(self._link_labels))
            self._link_labels[label_key] = re.sub(
                r'([\\`*_\[\]$~])', r'\\\1', html.escape(text, quote=False))
            a.string = label_key
            link.replace_with(a)

        # ri:url may also appear directly inside an unknown macro body.
        for ri in soup.find_all('ri:url'):
            href = ri.get('ri:value', '')
            if not href:
                ri.decompose()
                continue
            a = soup.new_tag('a', href=href)
            a.string = href
            ri.replace_with(a)

    def _code_language_callback(self, el):
        """markdownify 的 convert_pre 把 <pre> 元素传给回调，需从内部
        <code class="language-xx"> 提取语言（新版 markdownify 默认无提取）"""
        code = el.find('code')
        if code is None:
            return ''
        for c in (code.get('class') or []):
            if c.startswith('language-'):
                return c[len('language-'):]
        return ''

    def _convert_images(self, soup, page_id, page_dir):
        """把附件或外链 ``ac:image`` 改写为 ``img``。

        assets 目录懒创建：页面无图时不产生 <标题>.assets/ 文件夹。
        """
        title = page_dir.name.split('_', 1)[1] if '_' in page_dir.name else page_dir.name
        assets_dir = page_dir / f"{title}.assets"
        by_owner = {}
        for image in soup.find_all('ac:image'):
            ri = image.find('ri:attachment')
            ri_url = image.find('ri:url')
            alt_param = image.find('ac:parameter', {'ac:name': 'alt'})
            alt = (image.get('ac:alt')
                   or (alt_param.get_text(strip=True)
                       if alt_param and alt_param.get_text(strip=True) else ''))
            if ri is None and ri_url is not None:
                external_url = ri_url.get('ri:value', '').strip()
                if external_url:
                    img = soup.new_tag(
                        'img', src=external_url, alt=alt or '图片')
                    image.replace_with(img)
                    continue
            if ri is None:
                self.stats['failed_images'] += 1
                image.replace_with('<!-- 图片未导出: 缺少附件或外链地址 -->')
                continue
            filename = ri.get('ri:filename', '')
            alt = alt or filename or '图片'
            owner = ri.find('ri:page')
            owner_id = resolve_attachment_owner(
                self.session, self.base_url, page_id,
                self._page_spaces.get(str(page_id), self.space_key),
                owner.attrs if owner is not None else None)
            if owner_id not in by_owner:
                by_owner[owner_id] = self.fetch_attachments(owner_id)
            matches = [a for a in by_owner[owner_id] if a.get('title') == filename]
            if len(matches) > 1:
                raise ValueError(f'附件同名结果不唯一: {owner_id}/{filename}')
            att = matches[0] if matches else None
            if att:
                assets_dir.mkdir(parents=True, exist_ok=True)
                saved = self._download_attachment(dict(att, _owner_page_id=owner_id), assets_dir)
                if saved:
                    img = soup.new_tag('img', src=f'./{assets_dir.name}/{saved}', alt=alt)
                    image.replace_with(img)
                    self.stats['images'] += 1
                    continue
            self.stats['failed_images'] += 1
            image.replace_with(f'<!-- 图片未导出: {filename or "?"} -->')

    def _protect_complex_tables(self, soup, page_id):
        """展开含代码表格，并保护其余复杂表格。

        GFM/Typora 表格单元格不能含多行围栏代码块，markdownify 把表格内的
        <pre><code> 输出为围栏会彻底破坏表格结构（行列错乱、| 误判列分隔）。
        处理：
        - 单列且每格仅一个代码块 → 按行拆成独立围栏代码块
        - 多列或混合内容且含代码 → 按行、列标签纵向展开
        - 不含代码但含其他复杂宏 → 整体保留为原始 HTML
        - 纯文本表格 → 继续走 GFM，但单元格文本内的 | 转义为 \\|，防止破坏列结构
        返回 {占位符: 原始 HTML 表格}，供还原阶段替换。
        """
        tables = {}
        counter = [0]

        def ph():
            p = self._placeholder('TABLE', counter[0])
            counter[0] += 1
            return p

        def direct_cells(row):
            return row.find_all(['td', 'th'], recursive=False)

        def cell_is_only_code(cell):
            pres = cell.find_all('pre')
            if len(pres) != 1:
                return False
            clone = BeautifulSoup(str(cell), 'html.parser').find(['td', 'th'])
            for pre in clone.find_all('pre'):
                pre.decompose()
            if clone.get_text(strip=True):
                return False
            return clone.find(['img', 'table', 'ul', 'ol', 'blockquote',
                               'ac:structured-macro']) is None

        def append_cell_content(container, cell):
            for child in list(cell.children):
                container.append(child.extract())

        for table_index, table in enumerate(soup.find_all('table'), 1):
            # 只处理当前表格直属语义行，避免把嵌套表格的行重复算入外层。
            rows = [row for row in table.find_all('tr')
                    if row.find_parent('table') is table]
            row_cells = [direct_cells(row) for row in rows]
            has_code = table.find(['pre', 'code']) is not None

            if has_code:
                single_code = bool(row_cells) and all(
                    len(cells) == 1 and cell_is_only_code(cells[0])
                    for cells in row_cells)
                container = soup.new_tag('div')

                if single_code:
                    for cells in row_cells:
                        container.append(cells[0].find('pre').extract())
                    self.stats['code_tables_single'] += 1
                    print(f"ℹ️ 页面 {page_id} 的第 {table_index} 个单列代码表"
                          f"已拆成 {len(row_cells)} 个围栏代码块")
                    table.replace_with(container)
                    continue

                header_cells = []
                data_rows = row_cells
                if (row_cells and row_cells[0]
                        and all(cell.name == 'th' for cell in row_cells[0])
                        and not any(cell.find(['pre', 'code'])
                                    for cell in row_cells[0])):
                    header_cells = row_cells[0]
                    data_rows = row_cells[1:]
                headers = [cell.get_text(' ', strip=True) for cell in header_cells]

                widths = [len(cells) for cells in data_rows]
                irregular = (not data_rows or not widths or len(set(widths)) > 1
                             or any(cell.has_attr('rowspan') or cell.has_attr('colspan')
                                    for cells in row_cells for cell in cells))
                if irregular:
                    self.stats['code_tables_irregular'] += 1
                    warning = {'page_id': str(page_id), 'table': table_index}
                    self.table_warnings.append(warning)
                    print(f"⚠️ 页面 {page_id} 的第 {table_index} 个含代码表格布局不规则，"
                          "已按单元格顺序纵向展开")

                for row_index, cells in enumerate(data_rows, 1):
                    row_label = soup.new_tag('p')
                    row_strong = soup.new_tag('strong')
                    row_strong.string = f'第 {row_index} 行'
                    row_label.append(row_strong)
                    container.append(row_label)
                    for column_index, cell in enumerate(cells, 1):
                        label = (headers[column_index - 1]
                                 if column_index <= len(headers)
                                 and headers[column_index - 1]
                                 else f'第 {column_index} 列')
                        field_label = soup.new_tag('p')
                        field_strong = soup.new_tag('strong')
                        field_strong.string = label
                        field_label.append(field_strong)
                        container.append(field_label)
                        append_cell_content(container, cell)

                self.stats['code_tables_multi'] += 1
                print(f"ℹ️ 页面 {page_id} 的第 {table_index} 个含代码表格"
                      "已按行列标签纵向展开")
                table.replace_with(container)
            elif table.find('ac:structured-macro'):
                # 其他复杂宏不在本次语义展开范围内，保留原始 HTML。
                p = ph()
                tables[p] = str(table)
                div = soup.new_tag('div')
                div.string = p
                table.replace_with(div)
            else:
                # 纯文本表格 → GFM；单元格文本的 | 转义
                for cell in table.find_all(['td', 'th']):
                    for txt in cell.find_all(string=True):
                        if '|' in txt:
                            txt.replace_with(txt.replace('|', r'\|'))
        return tables

    def _convert_storage_to_markdown(self, storage_html, page_dir, page_id, rendered_html=''):
        """storage XHTML → Typora 兼容 Markdown（含图片下载与引用改写）"""
        html_content = self._protect_cdata(storage_html)
        self._link_labels = {}
        soup = BeautifulSoup(html_content, 'html.parser')

        self._drop_empty_pres(soup)
        math_blocks, math_inlines, codes, unknowns = self._convert_macros(soup)
        self._convert_images(soup, page_id, page_dir)
        self._views[str(page_id)] = rendered_html
        self._convert_links(soup, rendered_html, page_id)
        tables = self._protect_complex_tables(soup, page_id)

        md = markdownify.MarkdownConverter(
            heading_style='ATX', bullets='-',
            code_language_callback=self._code_language_callback)
        text = md.convert(str(soup))

        # 先整理结构空行。此时公式/代码/表格等载荷仍是单行占位符，
        # 因而不会压缩代码或公式载荷内部的空行。
        text = re.sub(r'\n{3,}', '\n\n', text)
        for placeholder, label in self._link_labels.items():
            text = text.replace(placeholder, label)

        # 还原占位符（公式/代码/未知宏注释/HTML 表格 原样输出，避免被 markdownify 转义）
        # 注意顺序：HTML 表格先还原（其内部可能含 CODE/MI/MB 等占位符），
        # 其余占位符随后做全局替换，会一并作用于刚插入的 HTML 部分。
        for p, raw in tables.items():
            text = text.replace(p, raw)
        for p, content in math_blocks.items():
            text = text.replace(p, f'$${content}$$')
        for p, content in math_inlines.items():
            text = text.replace(p, f'${content}$')
        for p, content in codes.items():
            text = text.replace(p, content)
        for p, name, encoded_xhtml in unknowns:
            safe_name = re.sub(r'-{2,}', '-', name).rstrip('-') or 'unknown'
            text = text.replace(
                p,
                f'<!-- 未处理的宏: {safe_name}\n'
                f'原始 Confluence XHTML: {encoded_xhtml} -->')
        for i, c in enumerate(self._cdata):
            text = text.replace(self._placeholder('CDATA', i), c)

        return text.strip() + '\n'

    # ── 3. 导出流程 ──

    def _sanitize_filename(self, name):
        """移除非法字符并避开 Windows 保留设备名。"""
        name = re.sub(r'[<>:"/\\|?*]', '', name).strip()
        name = re.sub(r'\s+', ' ', name)
        name = name.rstrip(' .') or 'untitled'
        stem = name.split('.', 1)[0].upper()
        if (stem in {'CON', 'PRN', 'AUX', 'NUL'}
                or re.fullmatch(r'(?:COM|LPT)[1-9]', stem)):
            name = '_' + name
        return name

    def _plan_page_directories(self, pages, parent_path):
        """为同层页面规划无覆盖的目录名，并记录标题冲突。"""
        entries = [(str(pid), self._sanitize_filename(title))
                   for pid, title, *_rest in pages]
        by_title = {}
        for pid, title in entries:
            by_title.setdefault(title.casefold(), []).append((pid, title))

        use_page_id = {
            pid for group in by_title.values() if len(group) > 1
            for pid, _title in group
        }
        candidates = {
            pid: (f'{pid}_{title}' if pid in use_page_id else title)
            for pid, title in entries
        }

        # 防止生成的 "<page_id>_<标题>" 恰好撞上另一个页面的纯标题。
        by_candidate = {}
        for pid, candidate in candidates.items():
            by_candidate.setdefault(candidate.casefold(), []).append(pid)
        for group in by_candidate.values():
            if len(group) > 1:
                use_page_id.update(group)

        plans = {
            pid: (f'{pid}_{title}' if pid in use_page_id else title)
            for pid, title in entries
        }
        if len({name.casefold() for name in plans.values()}) != len(plans):
            raise ValueError('页面目录添加 ID 前缀后仍重名；请先消歧，未写入这些页面')

        recorded = set()
        for group in by_title.values():
            if len(group) < 2:
                continue
            page_ids = tuple(pid for pid, _title in group)
            recorded.add(frozenset(page_ids))
            self.name_conflicts.append({
                'title': group[0][1], 'page_ids': page_ids,
                'parent': Path(parent_path),
            })
            print(f"⚠️ 同层页面目录重名「{group[0][1]}」"
                  f"（ID: {', '.join(page_ids)}），改用 <页面ID>_页面标题")

        for group in by_candidate.values():
            if len(group) < 2 or frozenset(group) in recorded:
                continue
            page_ids = tuple(group)
            candidate = candidates[group[0]]
            self.name_conflicts.append({
                'title': candidate, 'page_ids': page_ids,
                'parent': Path(parent_path),
            })
            print(f"⚠️ 同层页面目录名冲突「{candidate}」"
                  f"（ID: {', '.join(page_ids)}），改用 <页面ID>_页面标题")
        return plans

    def _front_matter(self, page):
        """Typora front-matter：title（JSON 转义防冒号/引号破坏 YAML）、date、math"""
        when = page.get('raw', {}).get('version', {}).get('when', '')
        title = json.dumps(page['title'], ensure_ascii=False)
        return f"---\ntitle: {title}\ndate: {when}\nmath: true\n---\n\n"

    def _save_storage_debug(self, page):
        """把页面原始 storage 保存到 debug/export/<时间戳>/<page_id>_<标题>.html

        同一次运行的多页共用一个时间戳目录，便于按次排查转换问题。
        """
        timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        folder = os.path.join(self.debug_dir, timestamp)
        os.makedirs(folder, exist_ok=True)
        fname = f"{page['page_id']}_{self._sanitize_filename(page['title'])}.html"
        path = os.path.join(folder, fname)
        with open(path, 'w', encoding='utf-8') as f:
            f.write(page['storage'])
        return path

    def export_page(self, page_id, parent_path=None, recursive=None, _visited=None,
                    directory_name=None):
        """导出单页（recursive 时递归子页面），返回 md 文件路径"""
        if _visited is None:
            _visited = set()
        page_id = str(page_id)
        if page_id in _visited:
            print(f"⚠️ 跳过重复页面 ID: {page_id}")
            return None
        _visited.add(page_id)
        parent = Path(parent_path) if parent_path else self.output_dir
        page = self.fetch_page(page_id)
        self._page_spaces[page_id] = page['space_key']
        self._save_storage_debug(page)
        title = self._sanitize_filename(page['title'])
        page_dir = parent / (directory_name or title)
        page_dir.mkdir(parents=True, exist_ok=True)

        md_text = self._convert_storage_to_markdown(
            page['storage'], page_dir, page_id,
            rendered_html=page.get('raw', {}).get('body', {}).get('view', {}).get('value', ''))
        md_path = page_dir / f"{title}.md"
        md_path.write_text(self._front_matter(page) + md_text, encoding='utf-8')
        self.stats['pages'] += 1
        print(f"✅ {page['title']} → {md_path}")

        use_recursive = self.recursive if recursive is None else recursive
        if use_recursive:
            children = self.get_child_pages(page_id)
            child_dirs = self._plan_page_directories(children, page_dir)
            for cid, _ct in children:
                try:
                    self.export_page(cid, str(page_dir), recursive=True,
                                     _visited=_visited,
                                     directory_name=child_dirs[str(cid)])
                except Exception as exc:
                    self.failed_pages.append((str(cid), str(exc)))
                    print(f"❌ 子页面 {cid} 导出失败: {exc}")
        return md_path

    def export_space(self, space_key=None):
        """导出整个空间的全部页面（平铺，每页一个文件夹）"""
        key = space_key or self.space_key
        if not key:
            raise SystemExit("❌ 未指定空间 Key：用 --space 或在 config.py 的 "
                             "export_config.space 设置")
        pages = collect_space_pages(self.session, self.base_url, key)
        print(f"📂 空间「{key}」共 {len(pages)} 个页面")
        page_dirs = self._plan_page_directories(pages, self.output_dir)
        for pid, _t, _v in pages:
            try:
                # 空间清单已包含每一页；这里禁止再次递归，避免重复导出。
                self.export_page(pid, recursive=False,
                                 directory_name=page_dirs[str(pid)])
            except Exception as e:
                print(f"❌ 页面 {pid} 导出失败: {e}")
                self.failed_pages.append((str(pid), str(e)))
        return (not self.failed_pages and not self.unresolved_links
                and self.stats['failed_images'] == 0)

    def _print_summary(self):
        if self.unresolved_links:
            print(f'❌ 未解析锚点: {len(self.unresolved_links)}（原链接文字和定位信息已保留）')
        if self.attachment_checks or self.unresolved_links:
            report = {'attachments': self.attachment_checks,
                      'unresolved_links': self.unresolved_links}
            folder = Path(self.debug_dir) / datetime.datetime.now().strftime('%Y%m%d_%H%M%S')
            folder.mkdir(parents=True, exist_ok=True)
            report_path = folder / 'export_verification.json'
            report_path.write_text(
                json.dumps(report, ensure_ascii=False, indent=2) + '\n',
                encoding='utf-8', newline='\n')
            print(f'核验记录: {report_path}')
        line = (f"📊 导出结果: {self.stats['pages']} 页, 下载图片 {self.stats['images']} 张"
                + (f", 图片失败 {self.stats['failed_images']} 张（md 中已保留注释）"
                   if self.stats['failed_images'] else ""))
        print(line)
        if self.stats['skipped_macros']:
            print("ℹ️ 未处理的宏（已在 md 中保留为注释）: "
                  + ', '.join(sorted(self.stats['skipped_macros'])))
        if self.name_conflicts:
            print(f"⚠️ 页面目录重名: {len(self.name_conflicts)} 组，"
                  "已使用 Page ID 前缀避免覆盖")
            for conflict in self.name_conflicts:
                ids = ', '.join(conflict['page_ids'])
                print(f"  - {conflict['parent']} / {conflict['title']} "
                      f"(ID: {ids})")
        code_tables = (self.stats['code_tables_single']
                       + self.stats['code_tables_multi'])
        if code_tables:
            print("ℹ️ 含代码表格已展开: "
                  f"单列代码表 {self.stats['code_tables_single']} 个, "
                  f"多列/混合表 {self.stats['code_tables_multi']} 个")
        if self.table_warnings:
            print(f"⚠️ 不规则含代码表格: {len(self.table_warnings)} 个")
            for warning in self.table_warnings:
                print(f"  - 页面 {warning['page_id']}, 第 {warning['table']} 个表格")
        if self.failed_pages:
            print(f"❌ 导出失败页面: {len(self.failed_pages)}")
            for page_id, reason in self.failed_pages:
                print(f"  - {page_id}: {reason}")


def main(argv=None):
    parser = argparse.ArgumentParser(description='Confluence → Markdown 导出工具')
    parser.add_argument('--page-id', default=None,
                        help='页面 ID（recursive 时含子页面）')
    parser.add_argument('--space', default=None,
                        help='空间 Key（批量导出整个空间）')
    parser.add_argument('--recursive', action='store_true', default=None,
                        help='导出子页面（默认从 config.py 的 export_config.recursive 读取）')
    parser.add_argument('--no-recursive', action='store_false', dest='recursive',
                        help='不递归，仅导出页面本身')
    parser.add_argument('--output', default=None,
                        help='输出根目录（默认从 config.py 的 export_config.output_dir 读取）')
    args = parser.parse_args(argv)

    space_override = '' if args.page_id is not None else args.space
    with ConfluenceExporter(space_key=space_override, recursive=args.recursive,
                            output_dir=args.output) as exporter:
        page_id = (
            args.page_id if args.page_id is not None
            else (None if args.space is not None else exporter.default_page))
        if page_id and exporter.space_key:
            parser.error('页面范围与空间范围不能同时生效，请清空其中一个配置')
        if not page_id and not exporter.space_key:
            parser.error(
                '必须指定 --page-id 或 --space，或在 export_config 中设置默认范围')

        print("=" * 60)
        print("📤 Confluence → Markdown 导出工具")
        print("=" * 60)

        ok = True
        try:
            if page_id:
                exporter.export_page(page_id)
                ok = (not exporter.failed_pages
                      and not exporter.unresolved_links
                      and exporter.stats['failed_images'] == 0)
            else:
                ok = exporter.export_space()
        except Exception as exc:
            print(f"❌ 导出失败: {exc}")
            ok = False
        finally:
            exporter._print_summary()
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
