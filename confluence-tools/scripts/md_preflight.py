"""Markdown 上传前只读预审与结构化审核报告。"""

import datetime
import hashlib
import html
import json
import os
import re
import secrets
import shutil
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote

import markdown2
from bs4 import BeautifulSoup

from common import (check_xhtml_balance, compile_inline_math_pattern,
                    inline_math_content)
from math_compat import PROFILE, assess_formula, normalize_math_storage
from mermaid_diagrams import MACRO as MERMAID_MACRO, diagram_sources


# Use the same complete fence and exact-length inline delimiter in review and import.
_FENCE = (r'^(?P<indent>[ \t]*)(?P<fence>(?P<char>`|~)(?P=char){2,})(?!(?P=char))'
          r'(?P<info>%s)\r?\n(?P<body>.*?)^[ \t]*(?P=fence)(?P=char)*[ \t]*(?=\r?$)')
FENCED_CODE = re.compile(_FENCE % r'[^`\r\n]*', re.M | re.S)
LATEX_FENCE_RE = re.compile(_FENCE % r'[ \t]*latex[ \t]*', re.M | re.S | re.I)
_LATEX_OPEN = re.compile(r'^[ \t]*(?:`{3,}|~{3,})[ \t]*latex[ \t]*\r?$', re.M | re.I)
_CODE_SPAN = re.compile(FENCED_CODE.pattern +
                        r'|(?<!`)(?P<ticks>`+)(?!`)(?P<literal>[^\r\n]*?)(?<!`)(?P=ticks)(?!`)',
                        re.M | re.S)
BLOCK_MATH_RE = re.compile(r'\$\$(.*?)\$\$', re.DOTALL)
INLINE_MATH_RE = compile_inline_math_pattern(allow_raw_angle_brackets=True)
ASYMMETRIC_INLINE_MATH_RE = re.compile(
    r'(?<!\\)(?<!\$)\$(?:'
    r'(?P<left>[ \t]+(?P<left_content>[^$\n]+?)(?<![ \t]))|'
    r'(?P<right>(?P<right_content>(?![ \t])[^$\n]+?)[ \t]+)'
    r')\$(?!\$)')
IMAGE_RE = re.compile(r'!\[[^\]]*\]\(([^)\n]+)\)')

REVIEW_CLEAN = 'CLEAN'
REVIEW_FIXABLE = 'FIXABLE'
REVIEW_BLOCKED = 'BLOCKED'


def markdown_code_spans(source):
    """Yield nonoverlapping Markdown code spans in source order, with original offsets."""
    offset = 0
    while match := _CODE_SPAN.search(source, offset):
        if match['fence']:
            kind = 'latex' if match['info'].strip().lower() == 'latex' else 'fenced'
        else:
            # An escaped opener is literal text. Retry after its run so a later opener still counts.
            start = match.start()
            while start and source[start - 1] == '\\':
                start -= 1
            if (match.start() - start) % 2:
                offset = match.end('ticks')
                continue
            kind = 'inline'
        yield kind, match
        offset = match.end()


def fenced_code_parts(match):
    """Take the language and literal code, removing only structural list/footnote indentation."""
    info = match['info'].strip().split()
    body = match['body'].replace('\r\n', '\n')
    if match['indent']:
        body = re.sub('^' + re.escape(match['indent']), '', body, flags=re.MULTILINE)
    return info[0] if info else '', body


def _sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def _line_col(text, offset):
    return text.count('\n', 0, offset) + 1, offset - text.rfind('\n', 0, offset)


def _issue(rule_id, severity, text, offset, message):
    line, column = _line_col(text, offset)
    return {
        'rule_id': rule_id,
        'severity': severity,
        'line': line,
        'column': column,
        'message': message,
    }


def _atomic_write_bytes(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.tmp-' + secrets.token_hex(4))
    temporary.write_bytes(data)
    os.replace(temporary, path)


def _atomic_write_json(path, payload):
    data = (json.dumps(payload, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
    _atomic_write_bytes(path, data)


def _is_markdown_heading(source, offset):
    line_start = source.rfind('\n', 0, offset) + 1
    prefix = source[line_start:offset]
    return bool(re.match(r'^[ \t]{0,3}#{1,6}[ \t]+', prefix))


def _validate_formula(source, content, offset, kind, issues):
    stack = []
    index = 0
    while index < len(content):
        char = content[index]
        slash_count = 0
        cursor = index - 1
        while cursor >= 0 and content[cursor] == '\\':
            slash_count += 1
            cursor -= 1
        escaped = slash_count % 2 == 1
        if char == '{' and not escaped:
            stack.append(index)
        elif char == '}' and not escaped:
            if not stack:
                issues.append(_issue(
                    'LATEX_BRACE_UNEXPECTED_CLOSE', 'error', source,
                    offset + index, f'{kind} 公式含多余的右花括号'))
                break
            stack.pop()
        index += 1
    if stack:
        issues.append(_issue(
            'LATEX_BRACE_UNCLOSED', 'error', source, offset + stack[-1],
            f'{kind} 公式含未闭合的左花括号'))

    environments = []
    for match in re.finditer(r'\\(begin|end)\s*\{([^{}]+)\}', content):
        action, name = match.groups()
        if action == 'begin':
            environments.append(name)
        elif not environments or environments[-1] != name:
            issues.append(_issue(
                'LATEX_ENVIRONMENT_MISMATCH', 'error', source,
                offset + match.start(),
                f'LaTeX 环境结束不匹配: {name}'))
        else:
            environments.pop()
    if environments:
        issues.append(_issue(
            'LATEX_ENVIRONMENT_UNCLOSED', 'error', source, offset,
            f'LaTeX 环境未闭合: {environments[-1]}'))


def _sanitize_formula(content, fixes):
    repaired, emphasis_count = re.subn(r'</?em>', '_', content,
                                       flags=re.IGNORECASE)
    if emphasis_count:
        fixes.append({
            'rule_id': 'LATEX_MARKDOWN_EMPHASIS_REPAIRED',
            'count': emphasis_count,
            'message': '把公式内部的 em 标签恢复为 LaTeX 下划线',
        })
    repaired, star_count = re.subn(r'\\\*', '*', repaired)
    if star_count:
        fixes.append({
            'rule_id': 'LATEX_INVALID_STAR_REPAIRED',
            'count': star_count,
            'message': '把未定义控制序列 \\* 规范化为 *',
        })
    return repaired


def _has_strong_math_signal(content):
    """Only repair asymmetric spacing when the content is clearly mathematics."""
    return bool(
        re.search(r'\\[A-Za-z]+', content)
        or re.search(r'[_^]\s*(?:\{|[A-Za-z0-9])', content)
        or re.search(
            r'(?:[A-Za-z0-9}\]])\s+[+\-*/=]\s+(?:[A-Za-z0-9\\{[])',
            content))


def _find_asymmetric_formula(segment, cursor):
    for match in ASYMMETRIC_INLINE_MATH_RE.finditer(segment, cursor):
        content = (match.group('left_content')
                   if match.group('left') is not None
                   else match.group('right_content'))
        if _has_strong_math_signal(content):
            return match
    return None


def _formula_matches(segment):
    patterns = (
        ('latex', LATEX_FENCE_RE),
        ('block', BLOCK_MATH_RE),
        ('inline', INLINE_MATH_RE),
        ('inline_asymmetric', _find_asymmetric_formula),
    )
    cursor = 0
    while cursor < len(segment):
        candidates = []
        for kind, pattern in patterns:
            match = (pattern(segment, cursor)
                     if kind == 'inline_asymmetric'
                     else pattern.search(segment, cursor))
            if match:
                candidates.append((match.start(), -match.end(), kind, match))
        if not candidates:
            return
        _start, _end, kind, match = min(candidates)
        yield kind, match
        cursor = match.end()


def _process_text_segment(source, segment, base_offset, counts, fixes, issues,
                          compatibility, heading_math_mode):
    candidate = []
    residue = []
    cursor = 0
    for kind, match in _formula_matches(segment):
        candidate.append(segment[cursor:match.start()])
        residue.append(segment[cursor:match.start()])
        if kind in ('inline', 'inline_asymmetric'):
            if kind == 'inline':
                content = inline_math_content(
                    match, repair_markdown_emphasis=True)
            else:
                content = (match.group('left_content')
                           if match.group('left') is not None
                           else match.group('right_content'))
            group = (('spaced' if match.group('spaced') is not None else 'tight')
                     if kind == 'inline' else
                     ('left_content' if match.group('left') is not None else 'right_content'))
            content_offset = base_offset + match.start(group)
            canonical = '$' + _sanitize_formula(content, fixes) + '$'
            counts['inline'] += 1
            if _is_markdown_heading(source, base_offset + match.start()):
                counts['heading_inline'] += 1
            if kind == 'inline' and match.group('spaced') is not None:
                fixes.append({
                    'rule_id': 'MATH_SPACING_NORMALIZED',
                    'count': 1,
                    'message': '把对称空格行内公式规范化为紧凑定界符',
                })
            if kind == 'inline_asymmetric':
                fixes.append({
                    'rule_id': 'MATH_ASYMMETRIC_SPACING_REPAIRED',
                    'count': 1,
                    'message': '仅在具有强数学特征时修复单边空格公式',
                })
        else:
            group = 'body' if kind == 'latex' else 1
            content = match.group(group)
            content_offset = base_offset + match.start(group)
            repaired = _sanitize_formula(content, fixes)
            if kind == 'block':
                canonical = '$$' + repaired + '$$'
                counts['block'] += 1
            else:
                start, end = match.span(group)
                canonical = segment[match.start():start] + repaired + segment[end:match.end()]
                counts['latex_fence'] += 1
        _validate_formula(source, content, content_offset, kind, issues)
        heading_literal = (heading_math_mode == 'literal'
                           and kind in ('inline', 'inline_asymmetric')
                           and _is_markdown_heading(source, base_offset + match.start()))
        if not heading_literal:
            assessed = assess_formula(match.group(group))
            for key in ('changes', 'issues'):
                for item in assessed[key]:
                    located = dict(item)
                    located['line'], located['column'] = _line_col(
                        source, content_offset + item['offset'])
                    compatibility[key].append(located)
        candidate.append(canonical)
        residue.append(''.join('\n' if c == '\n' else ' '
                               for c in match.group(0)))
        cursor = match.end()
    candidate.append(segment[cursor:])
    residue.append(segment[cursor:])
    return ''.join(candidate), ''.join(residue)


def _candidate_and_residue(source, counts, fixes, issues, compatibility,
                           heading_math_mode):
    candidate = []
    residue = []
    cursor = 0
    for kind, code in markdown_code_spans(source):
        if kind == 'latex':
            continue
        processed, remaining = _process_text_segment(
            source, source[cursor:code.start()], cursor, counts, fixes, issues,
            compatibility, heading_math_mode)
        candidate.append(processed)
        residue.append(remaining)
        candidate.append(code.group(0))
        residue.append(''.join('\n' if c == '\n' else ' '
                               for c in code.group(0)))
        cursor = code.end()
    processed, remaining = _process_text_segment(
        source, source[cursor:], cursor, counts, fixes, issues,
        compatibility, heading_math_mode)
    candidate.append(processed)
    residue.append(remaining)
    return ''.join(candidate), ''.join(residue)


def _check_unmatched_delimiters(source, residue, issues):
    for opener in _LATEX_OPEN.finditer(residue):
        issues.append(_issue('LATEX_FENCE_UNCLOSED', 'error', source, opener.start(),
                             'LaTeX 围栏缺少匹配的结束行'))
    cleaned = re.sub(r'\\\$|\$(?:[A-Za-z_][A-Za-z0-9_]*|\d+(?:\.\d+)?)',
                     lambda m: ' ' * len(m[0]), residue)
    block = cleaned.find('$$')
    if block >= 0:
        issues.append(_issue(
            'MATH_BLOCK_DELIMITER_UNMATCHED', 'error', source, block,
            '发现未配对的块公式定界符 $$'))
        cleaned = cleaned.replace('$$', '  ')
    dollar = cleaned.find('$')
    if dollar >= 0:
        issues.append(_issue(
            'MATH_INLINE_DELIMITER_UNMATCHED', 'error', source, dollar,
            '发现无法安全识别的行内公式定界符'))


def _check_attachments(source_path, source, prose, issues):
    base = Path(source_path).resolve().parent
    attachments = []
    for match in IMAGE_RE.finditer(prose):
        # Prose has the same offsets as source, even when a nearby formula needs repair.
        raw = source[match.start(1):match.end(1)].strip()
        if raw.startswith('<') and raw.endswith('>'):
            raw = raw[1:-1]
        raw = re.sub(r'\{[^{}]*\}\s*$', '', raw).strip()
        if raw.startswith(('http://', 'https://', '//', 'data:', '#')):
            continue
        path = (base / unquote(raw)).resolve()
        if not path.is_file():
            issues.append(_issue(
                'ATTACHMENT_NOT_FOUND', 'error', source, match.start(1),
                f'本地附件不存在: {raw}'))
        else:
            attachments.append(str(path))
    return attachments


class _FootnoteMarkdown(markdown2.Markdown):
    """沿用转换库的定义解析，同时记录会被字典覆盖的重复定义。"""

    def __init__(self):
        super().__init__(extras=['tables', 'fenced-code-blocks',
                                 'cuddled-lists', 'footnotes'])
        self.definition_labels = []
        self.unresolved_references = []

    def _extract_footnote_def_sub(self, match):
        self.definition_labels.append(match.group(1))
        return super()._extract_footnote_def_sub(match)

    def postprocess(self, text):
        # 在库恢复转义字符之前检查，避免把字面 \[^...] 误作缺失引用。
        soup = BeautifulSoup(text, 'html.parser')
        for code in soup.find_all(['code', 'pre']):
            code.decompose()
        self.unresolved_references = re.findall(r'\[\^([^\]\n]+)\]', soup.get_text())
        return super().postprocess(text)


def _footnote_snapshot(storage, math_marker=''):
    """核对脚注目标、引用次数及可见正文；数学宏另由公式门禁核对。"""
    soup = BeautifulSoup(storage, 'html.parser')
    references = Counter(link.get('href') for link in
                         soup.select('sup.footnote-ref a'))
    bodies = []
    for note in soup.select('div.footnotes > ol > li'):
        identity = note.get('id')
        for link in note.select('a.footnoteBackLink, sup.footnote-ref'):
            link.decompose()
        for macro in note.find_all('ac:structured-macro'):
            name = macro.get('ac:name')
            if name in ('mathinline', 'mathblock'):
                macro.decompose()
            elif name in ('code', MERMAID_MACRO):
                body = macro.find('ac:plain-text-body')
                code = soup.new_tag('code')
                code.string = body.get_text() if body else ''
                macro.replace_with(code)
        # 预期 HTML 尚未应用 ==高亮==，只去除非代码文字中的标记。
        for text in list(note.find_all(string=True)):
            if not text.find_parent(['code', 'pre']):
                text.replace_with(re.sub(r'==([^\n]*?)==', r'\1', str(text)))
        visible = note.get_text()
        if math_marker:
            visible = visible.replace(math_marker, '')
        bodies.append({'id': identity, 'text': ''.join(visible.split())})
    return {'definitions': bodies, 'references': dict(references)}


def _review_footnotes(source, prose, issues):
    if '[^' not in prose:
        return {'definitions': [], 'references': {}}, None
    marker = '\ue000'
    while marker in source:
        marker = chr(ord(marker) + 1)
    code_marker = chr(ord(marker) + 1)
    while code_marker in source:
        code_marker = chr(ord(code_marker) + 1)
    parts, literal = [], []
    diagram_indices = {}

    def append_prose(segment):
        cursor = 0
        for _, formula in _formula_matches(segment):
            parts.extend((segment[cursor:formula.start()], marker + '\n' * formula.group().count('\n')))
            cursor = formula.end()
        parts.append(segment[cursor:])

    cursor = 0
    for kind, code in markdown_code_spans(source):
        if kind == 'latex':
            continue
        append_prose(source[cursor:code.start()])
        # Give markdown2 a harmless code span. Restore its visible text after footnote parsing.
        token = f'{code_marker}{len(literal)}{code_marker}'
        if kind == 'fenced' and fenced_code_parts(code)[0].lower() == 'mermaid':
            diagram_indices[len(literal)] = len(diagram_indices)
        parts.append((code['indent'] or '') + '`' + token + '`')
        literal.append(code['body'] if kind == 'fenced' else code['literal'])
        cursor = code.end()
    append_prose(source[cursor:])
    parser = _FootnoteMarkdown()
    rendered = parser.convert(''.join(parts))
    token_pattern = re.escape(code_marker) + r'(\d+)' + re.escape(code_marker)
    # markdown2 moves footnote diagrams to their displayed definitions at the end of the page.
    diagram_order = []

    def restore_literal(match):
        index = int(match[1])
        if index in diagram_indices:
            diagram_order.append(diagram_indices[index])
        return html.escape(literal[index], quote=False)

    rendered = re.sub(token_pattern, restore_literal, rendered)
    snapshot = _footnote_snapshot(rendered, marker)
    emitted = {item['id'] for item in snapshot['definitions']}
    seen = set()
    for label in parser.definition_labels:
        identity = re.sub(r'\W', '-', label)
        definition = re.search(r'(?m)^ {0,3}\[\^' + re.escape(label) + r'\]:', prose)
        offset = definition.start() if definition else 0
        if identity in seen:
            issues.append(_issue('FOOTNOTE_DEFINITION_DUPLICATE', 'error', source,
                                 offset, f'脚注定义重复或规范化 ID 冲突: {label}'))
        seen.add(identity)
        if 'fn-' + identity not in emitted:
            issues.append(_issue('FOOTNOTE_DEFINITION_UNUSED', 'error', source,
                                 offset, f'脚注未被正文引用，转换会丢弃定义: {label}'))
        if definition:
            lines = source[definition.end():].splitlines()
            first = lines[0] if lines else ''
            following = next((line for line in lines[1:] if line.strip()), '')
            if not first.strip() and not (
                    following.startswith(('    ', '\t')) and following.strip()):
                issues.append(_issue('FOOTNOTE_DEFINITION_EMPTY', 'error', source,
                                     offset, f'脚注定义为空或正文缺少缩进: {label}'))
    for label in parser.unresolved_references:
        offset = max(0, prose.find('[^' + label + ']'))
        issues.append(_issue('FOOTNOTE_DEFINITION_MISSING', 'error', source,
                             offset, f'脚注引用未能解析到定义: {label}'))
    return snapshot, diagram_order if diagram_indices else None


def review_markdown(source_path, artifact_dir, heading_math_mode='literal'):
    source_path = Path(source_path).resolve()
    raw = source_path.read_bytes()
    issues = []
    fixes = []
    try:
        source = raw.decode('utf-8-sig')
    except UnicodeDecodeError as exc:
        source = raw.decode('utf-8', errors='replace')
        issues.append(_issue(
            'ENCODING_NOT_UTF8', 'error', source, 0,
            f'Markdown 不是有效 UTF-8: {exc}'))
    if '\x00' in source:
        issues.append(_issue(
            'NUL_BYTE', 'error', source, source.index('\x00'),
            'Markdown 含 NUL 字符'))

    counts = {'inline': 0, 'heading_inline': 0, 'block': 0,
              'latex_fence': 0}
    compatibility = {'profile': PROFILE, 'changes': [], 'issues': [],
                     'renderer_validation': 'not_run'}
    candidate, residue = _candidate_and_residue(
        source, counts, fixes, issues, compatibility, heading_math_mode)
    _check_unmatched_delimiters(source, residue, issues)
    attachments = _check_attachments(source_path, source, residue, issues)
    footnotes, diagram_order = _review_footnotes(source, residue, issues)

    artifact_dir = Path(artifact_dir)
    review_path = artifact_dir / 'review.json'
    candidate_bytes = candidate.encode('utf-8')
    has_errors = any(item['severity'] == 'error' for item in issues)
    if has_errors:
        status = REVIEW_BLOCKED
    elif fixes or candidate_bytes != raw:
        status = REVIEW_FIXABLE
    else:
        status = REVIEW_CLEAN
    format_status = status
    compatibility['passed'] = not compatibility['issues']
    issues.extend(compatibility['issues'])
    if compatibility['issues']:
        has_errors = True
        status = REVIEW_BLOCKED
    report = {
        'schema_version': 2,
        'source_path': str(source_path),
        'source_sha256': _sha256_bytes(raw),
        'candidate_sha256': _sha256_bytes(candidate_bytes),
        'status': status,
        'format_status': format_status,
        'passed': not has_errors,
        'formula_counts': counts,
        'math_compatibility': compatibility,
        'fixes': fixes,
        'issues': issues,
        'attachments': attachments,
        'footnotes': footnotes,
        'storage_validation': None,
    }
    _atomic_write_json(review_path, report)
    return {
        'passed': report['passed'],
        'status': status,
        'source_path': source_path,
        'review_path': review_path.resolve(),
        'candidate_text': candidate,
        'mermaid_display_order': diagram_order,
        'candidate_bytes': candidate_bytes,
        'report': report,
    }


class _StorageSyntax(HTMLParser):
    """Inspect real storage tags and visible prose; CDATA and example markup are literal."""

    _void = frozenset('area base br col embed hr img input link meta param source track wbr'.split())
    _blocks = frozenset('p div h1 h2 h3 h4 h5 h6 li td th tr br hr'.split())

    def __init__(self, heading_math_mode):
        super().__init__(convert_charrefs=False)
        self.heading_literal = heading_math_mode == 'literal'
        self.frames = [('', False, False, False)]  # tag, inside code, inside math, suppress prose
        self.counts = Counter()
        self.bare_void = self.placeholder = self.residual = self.math_emphasis = False
        self.text = []

    def _check_text(self):
        if self.text:
            prose = ''.join(self.text)
            self.residual |= any(pattern.search(prose) is not None
                                 for pattern in (BLOCK_MATH_RE, INLINE_MATH_RE, LATEX_FENCE_RE))
            self.text.clear()

    def _open(self, tag, attrs, closed):
        _, code, math, suppressed = self.frames[-1]
        macro = dict(attrs).get('ac:name') if tag == 'ac:structured-macro' else None
        code = code or tag in ('code', 'pre') or macro in ('code', 'noformat', MERMAID_MACRO)
        if not code:
            if macro in ('mathinline', 'mathblock'):
                self.counts[macro] += 1
                math = True
            self.bare_void |= tag in ('br', 'hr') and not closed
            self.math_emphasis |= math and tag == 'em'
        silent = (suppressed or code or math or tag in ('ac:parameter', 'ac:plain-text-body')
                  or self.heading_literal and tag in ('h1', 'h2', 'h3', 'h4', 'h5', 'h6'))
        if silent != suppressed or tag in self._blocks:
            self._check_text()
        if not closed and tag not in self._void:
            self.frames.append((tag, code, math, silent))

    def handle_starttag(self, tag, attrs):
        self._open(tag, attrs, False)

    def handle_startendtag(self, tag, attrs):
        self._open(tag, attrs, True)

    def handle_endtag(self, tag):
        if self.frames[-1][0] == tag:
            _, _, _, silent = self.frames.pop()
            if silent != self.frames[-1][3] or tag in self._blocks:
                self._check_text()

    def handle_data(self, data):
        if not self.frames[-1][3]:
            self.text.append(data)

    def handle_entityref(self, name):
        self.handle_data('&' + name + ';')

    def handle_charref(self, name):
        self.handle_data('&#' + name + ';')

    def handle_comment(self, data):
        if not self.frames[-1][1] and re.match(r'\s*(?:MATH|LATEX|CODE|TOC)_[A-Z_]*\d+_', data):
            self.placeholder = True

    def close(self):
        super().close()
        self._check_text()


def validate_storage(result, storage_html, heading_math_mode):
    checks = []
    errors = []
    source = result.get('candidate_text', '')
    if 'mermaid' in source.lower():
        fenced = (fenced_code_parts(match) for kind, match in markdown_code_spans(source)
                  if kind == 'fenced')
        expected = [body for language, body in fenced if language.lower() == 'mermaid']
        if expected:
            try:
                order = result.get('mermaid_display_order')
                if order is not None:
                    if sorted(order) != list(range(len(expected))):
                        raise ValueError('脚注排版后 Mermaid Diagram 数量与 Markdown 不符')
                    expected = [expected[i] for i in order]
                actual = diagram_sources(storage_html)
                if actual != expected:
                    raise ValueError('Mermaid Diagram 数量、顺序或源码与 Markdown 不符')
                for number, body in enumerate(expected, 1):
                    if not body.strip():
                        raise ValueError(f'第 {number} 张 Mermaid Diagram 源码为空')
            except ValueError as exc:
                errors.append(str(exc))
            checks.append({'check': 'mermaid_source_integrity', 'passed': not errors,
                           'detail': {'expected': len(expected)}})
    footnotes = result['report'].get('footnotes')
    if footnotes and (footnotes['definitions'] or footnotes['references']):
        actual = _footnote_snapshot(storage_html)
        preserved = actual == footnotes
        checks.append({'check': 'footnote_integrity', 'passed': preserved,
                       'detail': {'expected': footnotes, 'actual': actual}})
        if not preserved:
            errors.append('脚注引用、目标或正文与源文档不一致')
    normalized, compatibility = normalize_math_storage(storage_html)
    compatible = compatibility['passed'] and normalized == storage_html
    checks.append({'check': 'known_math_compatibility', 'passed': compatible,
                   'detail': compatibility})
    if not compatible:
        errors.append('数学宏仍需兼容转换或人工复核；此检查不等同于渲染器验证')
    balanced, description = check_xhtml_balance(storage_html)
    syntax = _StorageSyntax(heading_math_mode)
    try:
        syntax.feed(storage_html)
        syntax.close()
    except (ValueError, AssertionError) as exc:
        balanced, description = False, f'无法解析 storage 标记：{exc}'
    checks.append({'check': 'xhtml_balance', 'passed': balanced,
                   'detail': description})
    if not balanced:
        errors.append(description)

    checks.append({'check': 'confluence_void_elements',
                   'passed': not syntax.bare_void})
    if syntax.bare_void:
        errors.append('Confluence storage 含未自闭合的 br/hr 标签')

    inline_macros = syntax.counts['mathinline']
    block_macros = syntax.counts['mathblock']
    counts = result['report']['formula_counts']
    expected_inline = counts['inline']
    if heading_math_mode == 'literal':
        expected_inline -= counts['heading_inline']
    expected_block = counts['block'] + counts['latex_fence']
    macro_ok = inline_macros == expected_inline and block_macros == expected_block
    checks.append({
        'check': 'math_macro_counts',
        'passed': macro_ok,
        'detail': {
            'mathinline': [inline_macros, expected_inline],
            'mathblock': [block_macros, expected_block],
        },
    })
    if not macro_ok:
        errors.append('公式数量与生成的 Confluence 数学宏数量不一致')

    checks.append({'check': 'math_residuals', 'passed': not syntax.residual})
    if syntax.residual:
        errors.append('转换后的正文仍有公式定界符残留')

    checks.append({'check': 'placeholder_residuals', 'passed': not syntax.placeholder})
    if syntax.placeholder:
        errors.append('转换后的 storage 仍有内部占位符残留')

    checks.append({'check': 'markdown_emphasis_in_math', 'passed': not syntax.math_emphasis})
    if syntax.math_emphasis:
        errors.append('数学宏内部仍含 Markdown emphasis 标签')

    result['report']['storage_validation'] = {
        'passed': not errors,
        'checks': checks,
        'errors': errors,
    }
    result['report']['passed'] = result['report']['passed'] and not errors
    result['passed'] = result['report']['passed']
    if errors:
        result['status'] = REVIEW_BLOCKED
        result['report']['status'] = REVIEW_BLOCKED
    _atomic_write_json(result['review_path'], result['report'])
    return not errors, errors


def apply_review_fixes(result, target_path):
    """把确定性候选内容写入明确的修复副本，不修改预审源文件。"""
    if result['status'] != REVIEW_FIXABLE:
        return False
    _atomic_write_bytes(Path(target_path), result['candidate_bytes'])
    return True


def block_review(result, rule_id, message):
    """把正文转换阶段的异常写回结构化报告并阻断上传。"""
    result['report']['issues'].append({
        'rule_id': rule_id,
        'severity': 'error',
        'line': 1,
        'column': 1,
        'message': message,
    })
    result['report']['status'] = REVIEW_BLOCKED
    result['report']['passed'] = False
    result['status'] = REVIEW_BLOCKED
    result['passed'] = False
    _atomic_write_json(result['review_path'], result['report'])


class PreflightRun:
    """管理一次单页或树导入的预审产物。"""

    def __init__(self, logs_root):
        self.logs_root = Path(logs_root)
        self.timestamp = datetime.datetime.now().strftime('%Y%m%d_%H%M%S')
        self.run_token = secrets.token_hex(6)
        self.run_dir = (self.logs_root / 'intermediate' / self.timestamp
                        / self.run_token)
        self.entries = []
        self.run_dir.mkdir(parents=True, exist_ok=False)
        self._write_manifest('running')

    def _write_manifest(self, status):
        payload = {
            'schema_version': 1,
            'status': status,
            'created_at': self.timestamp,
            'entries': self.entries,
        }
        _atomic_write_json(self.run_dir / 'manifest.json', payload)

    def review(self, source_path, phase='full', heading_math_mode='literal'):
        page_dir = self.run_dir / 'pages' / f'{len(self.entries) + 1:04d}'
        result = review_markdown(source_path, page_dir, heading_math_mode)
        self.entries.append({
            'source_path': str(result['source_path']),
            'review_path': str(result['review_path']),
            'phase': phase,
            'status': result['status'],
            'passed': result['passed'],
        })
        self._write_manifest('running')
        return result

    def refresh(self, result):
        for entry in self.entries:
            if entry['review_path'] == str(result['review_path']):
                entry['passed'] = result['passed']
                entry['status'] = result['status']
                break
        self._write_manifest('running')

    def finish(self, success):
        self._write_manifest('completed' if success else 'failed')
        if not success:
            return self.run_dir
        archive = self.logs_root / '_archive' / self.timestamp / self.run_token
        archive.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(self.run_dir), str(archive))
        intermediate_timestamp = self.run_dir.parent
        try:
            intermediate_timestamp.rmdir()
        except OSError:
            pass
        return archive
