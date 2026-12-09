"""Build and verify inline weweave Mermaid Diagram macros for Confluence Data Center."""
import json
import re
import uuid
from html.entities import html5
from xml.etree import ElementTree as ET

from bs4 import BeautifulSoup

from common import request_with_retry


MACRO = 'mermaiddiagram'
RESOURCE = 'confluence-mermaid:weweaveConfluenceMermaid-resources-html'


def diagram_macro(source):
    literal = source.replace(']]>', ']]]]><![CDATA[>')
    return (f'<ac:structured-macro ac:name="{MACRO}" ac:schema-version="1" '
            f'ac:macro-id="{uuid.uuid4()}"><ac:plain-text-body><![CDATA[{literal}]]>'
            '</ac:plain-text-body></ac:structured-macro>')


def diagram_sources(storage):
    """Read actual macro bodies in page order, including adjacent CDATA sections."""
    if MACRO not in storage:
        return []
    soup = BeautifulSoup(storage, 'html.parser')
    sources = []
    for macro in soup.find_all('ac:structured-macro', attrs={'ac:name': MACRO}):
        body = macro.find('ac:plain-text-body', recursive=False)
        if body is None:
            raise ValueError(f'第 {len(sources) + 1} 张 Mermaid Diagram 缺少源码正文')
        sources.append(body.get_text())
    return sources


def verify_view(view, sources):
    """Check the plugin's per-diagram container and the exact code it sends to its renderer."""
    if not isinstance(view, str):
        raise ValueError('站点未返回 Mermaid Diagram 的 HTML 视图')
    soup = BeautifulSoup(view, 'html.parser')
    macros = soup.select(f'.conf-macro[data-macro-name="{MACRO}"]')
    if len(macros) != len(sources):
        raise ValueError(f'Mermaid Diagram 预期 {len(sources)} 张，插件输出 {len(macros)} 张')
    seen = set()
    for number, (macro, source) in enumerate(zip(macros, sources), 1):
        script = macro.select_one('script.wwmc-code[type="application/json"][data-uuid]')
        identifier = script.get('data-uuid') if script else None
        if (not identifier or identifier in seen or
                not macro.find(class_='wwmc-mermaid', id='wwmc-mermaid-' + identifier)):
            raise ValueError(f'第 {number} 张 Mermaid Diagram 缺少独立的图表容器')
        seen.add(identifier)
        payload = re.sub(r'^//<!\[CDATA\[|//\]\]>$', '', (script.string or '').strip()).strip()
        # The Data Center renderer also unwraps doubled outer quotes before JSON.parse.
        if len(payload) >= 4 and payload.startswith('""') and payload.endswith('""'):
            payload = payload[1:-1]
        try:
            actual = json.loads(payload)
        except ValueError as exc:
            raise ValueError(f'第 {number} 张 Mermaid Diagram 的插件源码无法解码') from exc
        if actual != source:
            raise ValueError(f'第 {number} 张 Mermaid Diagram 的插件源码与 Markdown 不符')


def verify_preview(session, base_url, sources, space_key, page_id=None):
    """Preview all diagrams for this page in one non-publishing conversion."""
    for number, source in enumerate(sources, 1):
        if not source.strip():
            raise ValueError(f'第 {number} 张 Mermaid Diagram 源码为空')
    params = {'spaceKeyContext': space_key, 'expand': 'webresource.keys'}
    payload = {'representation': 'storage', 'value': '\n'.join(diagram_macro(s) for s in sources)}
    if page_id:
        params['contentId'] = str(page_id)
        payload['content'] = {'id': str(page_id), 'type': 'page'}
    response = request_with_retry(session, 'POST', base_url + '/rest/api/contentbody/convert/view',
                                  params=params, json=payload, allow_redirects=False)
    response.raise_for_status()
    data = response.json()
    resources = data.get('webresource') if isinstance(data, dict) else None
    keys = resources.get('keys') if isinstance(resources, dict) else None
    if not isinstance(keys, list) or RESOURCE not in keys:
        raise ValueError('目标空间的预览未加载 weweave Mermaid Diagram 插件')
    verify_view(data.get('value'), sources)


def same_storage(previous, candidate):
    """Ignore server-assigned macro IDs, parameter order and root-level layout whitespace."""
    def xml_entity(match):
        # XML knows only five named entities. Leave literal CDATA and comments untouched.
        value = html5.get((match[1] or '') + ';')
        return ''.join(f'&#{ord(char)};' for char in value) if value else match[0]

    def comparable(storage):
        if '&' in storage:
            storage = re.sub(r'<!\[CDATA\[.*?\]\]>|<!--.*?-->|&([A-Za-z][A-Za-z0-9]*);',
                             xml_entity, storage, flags=re.DOTALL)
        root = ET.fromstring('<root xmlns:ac="urn:ac" xmlns:ri="urn:ri">' + storage + '</root>')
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
