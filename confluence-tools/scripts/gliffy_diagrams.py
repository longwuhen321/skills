"""Publish Mermaid source as editable Gliffy diagrams on the owning Confluence page."""
import base64
import hashlib
import html
import io
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import uuid
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from xml.etree import ElementTree as ET

import requests
from bs4 import BeautifulSoup
from PIL import Image

from common import collect_paginated_results, request_with_retry


TITLE = '<ac:parameter ac:name="title">Mermaid</ac:parameter>'
MIME = 'application/gliffy+json'
CDATA = re.compile(r'<!\[CDATA\[(.*?)\]\]>', re.S)
# Skip opaque XML before looking for a real code macro emitted by this importer.
BLOCKS = re.compile(
    r'<!--.*?-->|<!\[CDATA\[.*?\]\]>|(?P<macro><ac:structured-macro ac:name="code">' +
    TITLE + r'(?:<ac:parameter ac:name="[^"]+">[^<]*</ac:parameter>)*'
    r'<ac:plain-text-body>(?P<data>(?:<!\[CDATA\[.*?\]\]>)+)</ac:plain-text-body>'
    r'</ac:structured-macro>)', re.S)


def mermaid_blocks(storage):
    if TITLE in storage:
        for match in BLOCKS.finditer(storage):
            if match['macro']:
                yield match, ''.join(CDATA.findall(match['data']))


class DiagramError(ValueError):
    """An unavailable or unverifiable diagram must remain a readable code block."""


@dataclass(frozen=True)
class Diagram:
    name: str
    version: int
    width: int

    def macro(self, page_id, position):
        identifier = uuid.uuid5(uuid.NAMESPACE_URL, f'{page_id}/{self.name}/{position}')
        name = html.escape(self.name)
        return (f'<ac:structured-macro ac:name="gliffy" ac:schema-version="1" ac:macro-id="{identifier}">'
                f'<ac:parameter ac:name="name">{name}</ac:parameter>'
                f'<ac:parameter ac:name="pagePin">{self.version}</ac:parameter>'
                f'<ac:parameter ac:name="macroId">{identifier}</ac:parameter>'
                f'<ac:parameter ac:name="size">{self.width}</ac:parameter></ac:structured-macro>')


# Render only local resources. The document is data, never script or an executable command.
DRIVER = """
(async () => {
 const out = document.getElementById('result');
 try {
  const source = JSON.parse(document.getElementById('source').textContent);
  mermaid.initialize({startOnLoad:false, securityLevel:'strict', htmlLabels:false,
    fontFamily:'Microsoft YaHei, Arial, sans-serif',
    flowchart:{htmlLabels:false, useMaxWidth:false, nodeSpacing:20, rankSpacing:32, diagramPadding:10}});
  const result = await mermaid.render('diagram', source);
  const svg = new DOMParser().parseFromString(result.svg, 'image/svg+xml').documentElement;
  const box = svg.viewBox.baseVal;
  const width = Math.ceil(box.width), height = Math.ceil(box.height);
  if (!(width > 0 && height > 0 && width*height <= 8000000 && Math.max(width,height) <= 8192))
    throw Error('SVG dimensions out of range');
  svg.setAttribute('width',width); svg.setAttribute('height',height); svg.style.maxWidth='none';
  const vector = new XMLSerializer().serializeToString(svg);
  const image = new Image();
  const loaded = new Promise((ok,fail) => {image.onload=ok; image.onerror=() => fail(Error('SVG decode'));});
  image.src = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(vector); await loaded;
  const canvas = document.createElement('canvas'); canvas.width=width*2; canvas.height=height*2;
  const ctx = canvas.getContext('2d'); ctx.fillStyle='white'; ctx.fillRect(0,0,canvas.width,canvas.height);
  ctx.drawImage(image,0,0,canvas.width,canvas.height);
  out.textContent = JSON.stringify({width,height,svg:vector,type:mermaid.detectType(source),
    png:canvas.toDataURL('image/png').split(',')[1]});
 } catch (e) { out.textContent = JSON.stringify({error:String(e).slice(0,250)}); }
})();
"""


def _local_renderer():
    override = os.environ.get('MERMAID_JS')
    if override:
        library = Path(override).expanduser().resolve()
    else:
        extensions = Path.home() / '.vscode' / 'extensions'
        candidates = sorted(extensions.glob(
            'shd101wyy.markdown-preview-enhanced-*/crossnote/dependencies/mermaid/mermaid.min.js'))
        library = candidates[-1] if candidates else None
    if not library or not library.is_file():
        raise DiagramError('缺少本地 Mermaid 浏览器版脚本，可用 MERMAID_JS 指定 mermaid.min.js')
    browser = os.environ.get('CHROME_BIN')
    if not browser:
        browser = next((p for name in ('chromium', 'chromium-browser', 'google-chrome', 'chrome', 'msedge')
                        if (p := shutil.which(name))), None)
    if not browser:
        candidates = [Path(base) / rel for var in ('PROGRAMFILES', 'PROGRAMFILES(X86)', 'LOCALAPPDATA')
                      if (base := os.environ.get(var)) for rel in
                      ('Google/Chrome/Application/chrome.exe', 'Microsoft/Edge/Application/msedge.exe')]
        browser = next((str(p) for p in candidates if p.is_file()), None)
    if not browser or not Path(browser).is_file():
        raise DiagramError('缺少本地 Chromium 浏览器，可用 CHROME_BIN 指定可执行文件')
    return library, browser


def render_mermaid(source):
    library, browser = _local_renderer()
    with tempfile.TemporaryDirectory(prefix='confluence-mermaid-') as temp:
        root = Path(temp)
        page = root / 'render.html'
        data = json.dumps(source, ensure_ascii=False).replace('<', '\\u003c')
        nonce = uuid.uuid4().hex
        page.write_text(
            '<!doctype html><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" '
            f'content="default-src \'none\'; script-src \'nonce-{nonce}\'; style-src \'unsafe-inline\'; '
            'img-src data: blob:;"><script nonce="' + nonce + '" src="' +
            html.escape(library.as_uri(), quote=True) + '"></script><body><script type="application/json" '
            'id="source">' + data + '</script><pre id="result"></pre><script nonce="' + nonce + '">' +
            DRIVER + '</script>', encoding='utf-8')
        try:
            proc = subprocess.run(
                [browser, '--headless=new', '--disable-gpu', '--disable-extensions', '--no-first-run',
                 '--no-default-browser-check', '--disable-background-networking', '--disable-sync',
                 '--disable-component-update', '--user-data-dir=' + str(root / 'profile'),
                 '--virtual-time-budget=30000', '--dump-dom', page.as_uri()],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=60, check=True,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        except (OSError, subprocess.SubprocessError) as exc:
            raise DiagramError('无法启动或完成本地 Mermaid 渲染') from exc
        output = BeautifulSoup(proc.stdout, 'html.parser').select_one('#result')
        if not output or not output.get_text():
            raise DiagramError('本地 Mermaid 渲染器没有返回图表')
        item = json.loads(output.get_text())
    if 'error' in item:
        raise DiagramError('Mermaid 渲染失败：' + item['error'])
    svg = ET.fromstring(item['svg'])
    if svg.tag != '{http://www.w3.org/2000/svg}svg':
        raise DiagramError('本地渲染器没有返回 SVG')
    for node in svg.iter():
        if node.tag.rsplit('}', 1)[-1] in ('script', 'foreignObject', 'image'):
            raise DiagramError('SVG 含不能作为独立图表保存的嵌入元素')
        for attribute, value in node.attrib.items():
            local = attribute.rsplit('}', 1)[-1].lower()
            if local.startswith('on') or (local == 'href' and not value.startswith('#')):
                raise DiagramError('SVG 含活动内容或外部引用')
    item['png'] = base64.b64decode(item['png'], validate=True)
    with Image.open(io.BytesIO(item['png'])) as image:
        if image.format != 'PNG' or image.size != (2 * item['width'], 2 * item['height']):
            raise DiagramError('本地预览 PNG 与矢量图尺寸不一致')
        image.verify()
    return item


def native_document(template, name, source, figure):
    gon = deepcopy(template)
    width, height = figure['width'], figure['height']
    gon['stage'].update(width=width, height=height, nodeIndex=2, gridOn=False, objects=[{
        'id': 1, 'order': 0, 'x': 0, 'y': 0, 'width': width, 'height': height, 'rotation': 0,
        'uid': 'com.gliffy.shape.basic.basic_v1.default.svg', 'tid': 'com.gliffy.stencil.custom.svg.static',
        'lockAspectRatio': True, 'lockShape': False, 'children': None, 'linkMap': [],
        'graphic': {'type': 'Svg', 'Svg': {'embeddedResourceId': 1, 'strokeWidth': 2,
                    'strokeColor': '#000000', 'dropShadow': False, 'shadowX': 0, 'shadowY': 0}}}])
    gon['metadata'].update(title=name, revision=1)
    gon['embeddedResources'] = {'index': 2, 'resources': [{
        'id': 1, 'mimeType': 'image/svg+xml', 'data': figure['svg'], 'sourceType': 'mermaid',
        'source': source, 'diagramType': figure['type'], 'x': 0, 'y': 0, 'width': width, 'height': height}]}
    return gon


class GliffyPage:
    """Resolve editable attachments on one page, including diagrams with existing human names."""

    def __init__(self, session, base_url, page_id):
        self.session = session
        self.base = base_url.rstrip('/')
        self.page_id = str(page_id)
        self.sources = {}
        self.titles = set()
        self.blank = None
        self.preview_hashes = {}

    def _url(self, path):
        url = urljoin(self.base + '/', path)
        origin, target = urlsplit(self.base), urlsplit(url)
        if (target.scheme, target.netloc) != (origin.scheme, origin.netloc):
            raise DiagramError('图表资源指向另一个站点')
        return url

    def _request(self, method, path, **kwargs):
        # Exceptions from requests may contain the editor's temporary CSRF query value.
        try:
            response = request_with_retry(self.session, method, self._url(path),
                                          allow_redirects=False, **kwargs)
        except requests.RequestException as exc:
            raise DiagramError(f'Gliffy {method} 请求失败（{type(exc).__name__}）') from None
        if not 200 <= response.status_code < 300:
            raise DiagramError(f'Gliffy {method} {urlsplit(path).path} HTTP {response.status_code}')
        return response

    def _native(self, attachment):
        version = attachment['version']['number']
        entry = self._request('GET', self.base + '/rest/gliffy/1.0/diagrams/' + str(attachment['id']),
                              params={'version': version}).json()
        if (str(entry['pageId']) != self.page_id or entry['name'] != attachment['title']
                or int(entry['version']) != version):
            raise DiagramError('图表附件的页面、名称或版本不一致')
        doc = entry['gon']
        nodes = doc['stage']['objects']
        if len(nodes) != 1:
            return
        ref = ((nodes[0].get('graphic') or {}).get('Svg') or {}).get('embeddedResourceId')
        for resource in doc.get('embeddedResources', {}).get('resources', []):
            if (ref and resource.get('id') == ref and resource.get('sourceType') == 'mermaid'
                    and resource.get('mimeType') == 'image/svg+xml' and resource.get('data')
                    and resource.get('source')):
                diagram = Diagram(entry['name'], version, math.ceil(nodes[0]['width']))
                self.sources.setdefault(resource['source'], diagram)
                return

    def scan(self, only=None):
        attachments = collect_paginated_results(
            self.session, self.base + '/rest/api/content/' + self.page_id + '/child/attachment',
            base_url=self.base, params={'expand': 'metadata,version'})
        self.titles = {a['title'] for a in attachments}
        for attachment in attachments:
            if only is not None and attachment['title'] != only:
                continue
            mime = attachment.get('metadata', {}).get('mediaType') or attachment.get('extensions', {}).get('mediaType')
            if mime == MIME and attachment['title'] + '.png' in self.titles:
                self._native(attachment)

    def _template(self):
        if self.blank is None:
            data = self._request('GET', self.base + '/rest/gliffy/1.0/templates/com.gliffy.template.blank').json()
            template = data.get('gon', data)
            if template.get('contentType') != MIME or template['stage']['objects']:
                raise DiagramError('站点未返回可用的 Gliffy 空白模板')
            self.blank = template
        return self.blank

    def resolve(self, source):
        if source in self.sources:
            return self.sources[source]
        name = 'Mermaid-' + hashlib.sha256(source.encode('utf-8')).hexdigest()[:24]
        if name in self.titles or name + '.png' in self.titles:
            raise DiagramError('同名图表附件不完整或内容不同：' + name)
        template = self._template()
        figure = render_mermaid(source)
        gon = native_document(template, name, source, figure)
        view = self._request('GET', self.base + '/pages/viewpage.action', params={'pageId': self.page_id})
        meta = BeautifulSoup(view.content, 'html.parser').select_one('meta[name="ajs-atl-token"]')
        csrf = meta.get('content') if meta else None
        try:
            self._request('POST', self.base + '/rest/gliffy/1.0/diagrams',
                          params={'atlToken': csrf} if csrf else {},
                          headers={'X-Atlassian-Token': 'no-check'},
                          data={'ceoid': self.page_id, 'title': name},
                          files={'gon': ('blob', json.dumps(gon, ensure_ascii=False).encode('utf-8'), MIME),
                                 'image': ('blob', figure['png'], 'image/png')})
        except DiagramError:
            # A lost response or concurrent create may already have saved the pair. Never overwrite it.
            self.scan(only=name)
            if source not in self.sources:
                raise
        else:
            self.scan(only=name)
        if source not in self.sources:
            raise DiagramError('原生保存后未读回相同的 Mermaid 源码')
        self.preview_hashes[name] = hashlib.sha256(figure['png']).digest()
        return self.sources[source]

    def verify(self, diagram, macro):
        response = self._request('POST', self.base + '/rest/api/contentbody/convert/view',
                                 params={'contentId': self.page_id}, json={'value': macro,
                                 'representation': 'storage', 'content': {'id': self.page_id, 'type': 'page'}})
        html_view = BeautifulSoup(response.json()['value'], 'html.parser')
        element = html_view.select_one('.gliffy-container')
        if (not element or element.get('data-filename') != diagram.name
                or element.get('data-ceoid') != self.page_id or not element.select_one('img.gliffy-image[src]')):
            raise DiagramError('站点宏未渲染为该页图表')
        preview = self._request('GET', element.img['src'])
        expected = self.preview_hashes.get(diagram.name)
        if expected is not None and hashlib.sha256(preview.content).digest() != expected:
            raise DiagramError('正文预览与本次上传的 PNG 内容不同')
        with Image.open(io.BytesIO(preview.content)) as image:
            if image.format != 'PNG':
                raise DiagramError('图表预览并非 PNG')
            image.verify()
        full = self._request('GET', element['data-full'])
        title = BeautifulSoup(full.content, 'html.parser').title
        if not title or 'Gliffy' not in title.get_text():
            raise DiagramError('全屏查看未返回 Gliffy 查看器')
        try:
            edit = self._request('GET', element['data-edit'])
            editor = BeautifulSoup(edit.content, 'html.parser')
            if not editor.select_one('script[src*="gliffy" i]'):
                raise DiagramError('编辑入口未返回 Gliffy 编辑器')
            status = '编辑入口可打开'
        except (DiagramError, KeyError) as exc:
            status = f'编辑入口未验证（{exc}）'
        print(f'Gliffy {diagram.name}：源码、正文预览和全屏查看通过，{status}')


def publish_diagrams(storage, session, base_url, page_id):
    """Replace only verified diagram spans. Return readable source and diagnostics on failure."""
    blocks = list(mermaid_blocks(storage))
    if not blocks:
        return storage, []
    page = GliffyPage(session, base_url, page_id)
    failures = []
    cache = {}
    errors = (requests.RequestException, ValueError, KeyError, TypeError,
              OSError, ET.ParseError)
    try:
        page.scan()
    except errors as exc:
        return storage, [f'无法核对本页 Gliffy 附件：{exc}']
    parts = []
    cursor = 0
    for position, (match, source) in enumerate(blocks):
        parts.append(storage[cursor:match.start()])
        if source not in cache:
            try:
                diagram = page.resolve(source)
                page.verify(diagram, diagram.macro(page_id, position))
                cache[source] = diagram
            except errors as exc:
                failures.append(f'第 {position + 1} 张 Mermaid 图：{exc}')
                cache[source] = None
        diagram = cache[source]
        parts.append(diagram.macro(page_id, position) if diagram else match['macro'])
        cursor = match.end()
    return ''.join(parts) + storage[cursor:], failures



def _storage_root(storage):
    return ET.fromstring('<root xmlns:ac="urn:ac" xmlns:ri="urn:ri">' + storage + '</root>')


def same_storage(previous, candidate):
    """Ignore server-assigned macro IDs, parameter order and root-level layout whitespace."""
    def comparable(storage):
        root = _storage_root(storage)
        root.text = (root.text or '').strip()
        for child in root:
            if child.tail and not child.tail.strip():
                child.tail = None
        for macro in root.iter('{urn:ac}structured-macro'):
            macro.attrib.pop('{urn:ac}macro-id', None)
            macro.attrib.pop('{urn:ac}schema-version', None)
            params = sorted(macro.findall('{urn:ac}parameter'), key=lambda p: p.get('{urn:ac}name', ''))
            macro[:] = params + [child for child in macro if child.tag != '{urn:ac}parameter']
        return ET.canonicalize(ET.tostring(root, encoding='unicode'))
    try:
        return previous == candidate or comparable(previous) == comparable(candidate)
    except ET.ParseError:
        return False


def published_view_matches(storage, view, page_id):
    try:
        root = _storage_root(storage)
    except ET.ParseError:
        return False
    expected = [macro.findtext("{urn:ac}parameter[@{urn:ac}name='name']")
                for macro in root.iter('{urn:ac}structured-macro') if macro.get('{urn:ac}name') == 'gliffy']
    actual = [element.get('data-filename') for element in BeautifulSoup(view, 'html.parser').select('.gliffy-container')
              if element.get('data-ceoid') == str(page_id) and element.select_one('img.gliffy-image[src]')]
    return bool(expected) and actual == expected


