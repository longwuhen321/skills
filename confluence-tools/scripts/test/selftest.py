"""
离线自测脚本（不依赖 Confluence 服务器）

运行: python selftest.py

覆盖:
  - common:        429 限流重试、分页收集、token 环境变量覆盖
  - md_import:     人工入口、占位符保护/还原、公式/代码转换、版本号流程、标题内存匹配
  - math_upgrade:  $/$$/```latex``` 转换、旧宏升级、原生 alignment、span 限制删除、verify
  - toc_upgrade:   toc / Easy Heading 双向转换、冲突保护、参数校验、幂等性
  - md_export:     storage → Markdown（宏还原、图片引用改写、树导出结构）

所有用例 mock 掉配置与网络，不触碰真实 config.py 和服务器。
"""

import os
import re
import html
import hashlib
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest import mock
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import requests
from bs4 import BeautifulSoup
from PIL import Image

from common import (load_config, request_with_retry, collect_space_pages,
                    build_block_template)
from debug_utils import cleanup_debug
from md_import import MarkdownImporter, resolve_import_source
from md_preflight import (PreflightRun, review_markdown, validate_storage,
                          REVIEW_CLEAN, REVIEW_FIXABLE, REVIEW_BLOCKED)
from math_upgrade import ConfluenceMathUpdater
from math_compat import assess_formula, normalize_math_storage, MathCompatibilityError
from toc_upgrade import (ConfluenceTocUpdater, MacroConversionError,
                         normalize_toc_macros, validate_macro_parameters)
from md_export import ConfluenceExporter, main as export_main

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_config_sync import ConfigSyncTests
import test_regressions

MOCK_CFG = {
    'common_config': {
        'confluence_url': 'http://test:8090',
        'confluence_token': 'test-token',
        'toc_target_macro': 'easy_heading',
    },
    'manual_run_config': {'md_import_file': ''},
    'import_config': {'space': 'TEST', 'math_align': 'left',
                      'preflight_review': False,
                      'materialize_root_page': False},
    'upgrade_config': {'math_align': 'left', 'auto_update': True,
                       'ai_verify': False, 'recursive': True, 'max_depth': 0},
    'toc_upgrade_config': {
        'default_page': '', 'space': '',
        'recursive': False, 'auto_update': True, 'ai_verify': False,
        'macro_parameters': {
            'titleExpandClickable': 'true',
            'hiddenEditedFlag': 'true',
            'navigationExpandOption': 'expand-all-by-default',
            'useNavigationHiddenMode': 'true',
        },
    },
    'export_config': {'default_page': '', 'output_dir': 'confluence_export',
                      'recursive': True, 'space': ''},
    'debug_config': {'max_size_mb': 50, 'keep_recent': 20},
}


class FakeResponse:
    """最小化 requests.Response 替身"""

    def __init__(self, status_code=200, json_data=None, text='', headers=None):
        self.status_code = status_code
        self._json = json_data or {}
        self.text = text
        self.headers = headers or {}

    def json(self):
        return self._json

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}: {self.text}")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class TestMdPreflight(unittest.TestCase):

    def test_invalid_footnote_definitions_block_without_changing_source(self):
        cases = (
            ('正文[^missing]。\n', 'FOOTNOTE_DEFINITION_MISSING'),
            ('正文 ' + '\\' * 2 + '[^missing]。\n',
             'FOOTNOTE_DEFINITION_MISSING'),
            ('正文[^n]。\n\n[^n]: 第一条\n[^n]: 第二条\n',
             'FOOTNOTE_DEFINITION_DUPLICATE'),
            ('正文[^a.b] 和 [^a-b]。\n\n[^a.b]: 第一条\n[^a-b]: 第二条\n',
             'FOOTNOTE_DEFINITION_DUPLICATE'),
            ('普通正文。\n\n[^unused]: 不可静默丢失的脚注\n',
             'FOOTNOTE_DEFINITION_UNUSED'),
            ('正文[^empty]。\n\n[^empty]:\n', 'FOOTNOTE_DEFINITION_EMPTY'),
            ('正文[^empty]。\n\n[^empty]:\n\n后面的普通段落。\n',
             'FOOTNOTE_DEFINITION_EMPTY'),
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / 'footnotes.md'
            for index, (content, expected_rule) in enumerate(cases):
                with self.subTest(rule=expected_rule, content=content):
                    original = content.encode('utf-8')
                    source.write_bytes(original)
                    result = review_markdown(source, root / str(index))
                    self.assertFalse(result['passed'], result['report'])
                    self.assertEqual(result['status'], REVIEW_BLOCKED)
                    issue = next(item for item in result['report']['issues']
                                 if item['rule_id'] == expected_rule)
                    self.assertGreaterEqual(issue['line'], 1)
                    self.assertGreaterEqual(issue['column'], 1)
                    self.assertEqual(source.read_bytes(), original)

    def test_code_and_escaped_footnotes_are_not_references_or_definitions(self):
        content = ('`[^inline]` 和 ``[^double]: code``。\n\n'
                   '```text\n[^fenced]: code body\n[^missing]\n```\n\n'
                   '\\[^escaped] 和 \\[^escaped-definition]: literal\n')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / 'literals.md'
            source.write_bytes(content.encode('utf-8'))
            result = review_markdown(source, root / 'review')
            self.assertTrue(result['passed'], result['report'])
            self.assertFalse(any(item['rule_id'].startswith('FOOTNOTE_')
                                 for item in result['report']['issues']))
            self.assertEqual(result['candidate_text'], content)

    def test_odd_backslashes_keep_literal_footnotes_out_of_preflight_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / 'escaped.md'
            for count in (1, 3):
                with self.subTest(backslashes=count):
                    content = '字面引用 ' + '\\' * count + '[^literal]。\n'
                    source.write_bytes(content.encode('utf-8'))
                    result = review_markdown(source, root / str(count))
                    self.assertTrue(result['passed'], result['report'])
                    self.assertFalse(any(item['rule_id'].startswith('FOOTNOTE_')
                                         for item in result['report']['issues']))
                    self.assertEqual(result['candidate_text'], content)

    def test_spaced_formula_candidate_is_canonical_and_source_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / 'page.md'
            original = '| 公式 |\n| --- |\n| $ \\mu_{x} $ |\n'
            source.write_text(original, encoding='utf-8')
            result = review_markdown(source, root / 'artifacts')
            self.assertTrue(result['passed'], result['report'])
            self.assertEqual(result['status'], REVIEW_FIXABLE)
            self.assertEqual(source.read_text(encoding='utf-8'), original)
            self.assertIn('$\\mu_{x}$', result['candidate_text'])
            self.assertEqual(result['report']['formula_counts']['inline'], 1)

    def test_unmatched_dollar_blocks_upload(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / 'page.md'
            source.write_text('broken $ x + y\n', encoding='utf-8')
            result = review_markdown(source, root / 'artifacts')
            self.assertFalse(result['passed'])
            self.assertEqual(result['status'], REVIEW_BLOCKED)
            self.assertIn('MATH_INLINE_DELIMITER_UNMATCHED',
                          {i['rule_id'] for i in result['report']['issues']})

    def test_latex_brace_and_environment_errors_block(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / 'page.md'
            source.write_text(
                '$x_{n$\n\n$$\\begin{matrix}x$$\n', encoding='utf-8')
            result = review_markdown(source, root / 'artifacts')
            self.assertFalse(result['passed'])
            rules = {i['rule_id'] for i in result['report']['issues']}
            self.assertIn('LATEX_BRACE_UNCLOSED', rules)
            self.assertIn('LATEX_ENVIRONMENT_UNCLOSED', rules)

    def test_code_shell_currency_and_escaped_dollar_are_not_formulas(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / 'page.md'
            source.write_text(
                '`$x$`\n\n$PWD / $OLDPWD and $5 plus \\$ literal\n',
                encoding='utf-8')
            result = review_markdown(source, root / 'artifacts')
            self.assertTrue(result['passed'], result['report'])
            self.assertEqual(result['report']['formula_counts']['inline'], 0)

    def test_high_confidence_asymmetric_spacing_is_repaired_in_candidate(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / 'page.md'
            original = ('| $ \\boldsymbol{w}_{n}$ |\n'
                        '时刻 $ n - 1$ 状态\n')
            source.write_text(original, encoding='utf-8')
            result = review_markdown(source, root / 'artifacts')
            self.assertTrue(result['passed'], result['report'])
            self.assertEqual(source.read_text(encoding='utf-8'), original)
            self.assertIn('$\\boldsymbol{w}_{n}$', result['candidate_text'])
            self.assertIn('$n - 1$', result['candidate_text'])
            self.assertEqual(result['report']['formula_counts']['inline'], 2)
            self.assertEqual(
                sum(fix['count'] for fix in result['report']['fixes']
                    if fix['rule_id'] ==
                    'MATH_ASYMMETRIC_SPACING_REPAIRED'),
                2)

    def test_ambiguous_asymmetric_spacing_still_blocks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / 'page.md'
            source.write_text('$ x$ / $y $\n', encoding='utf-8')
            result = review_markdown(source, root / 'artifacts')
            self.assertFalse(result['passed'])
            self.assertIn('MATH_INLINE_DELIMITER_UNMATCHED',
                          {i['rule_id'] for i in result['report']['issues']})

    def test_missing_attachment_blocks_before_upload(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / 'page.md'
            source.write_text('![x](missing.png)\n', encoding='utf-8')
            result = review_markdown(source, root / 'artifacts')
            self.assertFalse(result['passed'])
            self.assertIn('ATTACHMENT_NOT_FOUND',
                          {i['rule_id'] for i in result['report']['issues']})

    def test_storage_validation_checks_counts_and_xhtml(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / 'page.md'
            source.write_text('$ x $\n', encoding='utf-8')
            result = review_markdown(source, root / 'artifacts')
            storage = ('<p><ac:structured-macro ac:name="mathinline">'
                       '<ac:parameter ac:name="body">x</ac:parameter>'
                       '</ac:structured-macro></p>')
            passed, errors = validate_storage(result, storage, 'literal')
            self.assertTrue(passed, errors)
            passed, errors = validate_storage(result, '<p>$x$</p>', 'literal')
            self.assertFalse(passed)

    def test_storage_validation_rejects_bare_confluence_void_element(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / 'page.md'
            source.write_text('plain\n', encoding='utf-8')
            result = review_markdown(source, root / 'artifacts')
            passed, errors = validate_storage(
                result, '<p>first<br>second</p>', 'literal')
            self.assertFalse(passed)
            self.assertTrue(any('br/hr' in error for error in errors))

    def test_successful_run_archives_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / 'page.md'
            source.write_text('$x$\n', encoding='utf-8')
            run = PreflightRun(root / 'logs')
            result = run.review(source)
            destination = run.finish(True)
            self.assertTrue((destination / 'manifest.json').is_file())
            page_dir = destination / 'pages' / '0001'
            self.assertTrue((page_dir / 'review.json').is_file())
            self.assertFalse((page_dir / 'candidate.md').exists())
            self.assertEqual(result['status'], REVIEW_CLEAN)

    def test_plain_markdown_is_clean_without_candidate_artifact(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / 'page.md'
            source.write_text('# Title\n\nplain\n', encoding='utf-8')
            result = review_markdown(source, root / 'artifacts')
            self.assertEqual(result['status'], REVIEW_CLEAN)
            self.assertEqual(result['candidate_bytes'], source.read_bytes())
            self.assertFalse((root / 'artifacts' / 'candidate.md').exists())


class TestCommon(unittest.TestCase):

    def test_retry_429_then_ok(self):
        session = mock.Mock()
        session.request.side_effect = [
            FakeResponse(429, text='rate limited', headers={'Retry-After': '0'}),
            FakeResponse(200, json_data={'ok': 1}),
        ]
        with patch('common.time.sleep') as fake_sleep:
            resp = request_with_retry(session, 'GET', 'http://x')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(session.request.call_count, 2)
        fake_sleep.assert_called_once_with(0)  # 尊重 Retry-After

    def test_retry_exhausted_returns_last(self):
        session = mock.Mock()
        session.request.side_effect = [FakeResponse(429) for _ in range(3)]
        with patch('common.time.sleep'):
            resp = request_with_retry(session, 'GET', 'http://x')
        self.assertEqual(resp.status_code, 429)
        self.assertEqual(session.request.call_count, 3)

    def test_retry_uses_backoff(self):
        session = mock.Mock()
        session.request.side_effect = [FakeResponse(429), FakeResponse(200)]
        with patch('common.time.sleep') as fake_sleep:
            request_with_retry(session, 'GET', 'http://x')
        self.assertEqual(fake_sleep.call_args[0][0], 1)  # 2**0 = 1s

    def test_get_timestamp_dirs_sorted_by_name_across_subdirs(self):
        # 跨功能子目录（import/upgrade/export）的时间戳目录必须按时间戳名排序，
        # 不能按完整路径（字母序 export < import < upgrade 会干扰"最旧优先"）
        from debug_utils import _get_timestamp_dirs
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'upgrade' / '20260801_000000').mkdir(parents=True)
            (root / 'export' / '20260804_000000').mkdir(parents=True)
            (root / 'import' / '20260802_000000').mkdir(parents=True)
            dirs = _get_timestamp_dirs(str(root))
            names = [os.path.basename(d) for d in dirs]
            self.assertEqual(names, ['20260801_000000', '20260802_000000',
                                     '20260804_000000'])

    def test_cleanup_debug_by_count_when_size_ok(self):
        # 数量超（>keep_recent）但大小未超阈值 → 也触发清理（二选一即清理）
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for i in range(5):
                d = root / f'2026080{i}_000000'
                d.mkdir()
                (d / 'a.html').write_text('x' * 100, encoding='utf-8')
            cleanup_debug(str(root), max_size_mb=50, keep_recent=2)
            remaining = [p for p in root.iterdir() if p.is_dir()]
            self.assertEqual(len(remaining), 2)  # 保留最近 2 个

    def test_cleanup_debug_keeps_min_when_count_low(self):
        # 数量少于 keep_recent 时，即使大小超标也不删（保留下限）
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            d = root / '20260801_000000'
            d.mkdir()
            (d / 'big.html').write_text('x' * 100, encoding='utf-8')
            cleanup_debug(str(root), max_size_mb=0, keep_recent=2)
            self.assertTrue(d.exists())  # 未删除

    def test_collect_space_pages_pagination(self):
        session = mock.Mock()
        session.request.side_effect = [
            FakeResponse(200, json_data={'results': [
                {'id': '1', 'title': 'A', 'version': {'number': 1}},
                {'id': '2', 'title': 'B', 'version': {'number': 2}},
            ]}),
            FakeResponse(200, json_data={'results': [
                {'id': '3', 'title': 'C', 'version': {'number': 3}},
            ]}),
            FakeResponse(200, json_data={'results': []}),
        ]
        pages = collect_space_pages(session, 'http://x', 'SP', page_size=2)
        self.assertEqual(pages, [('1', 'A', 1), ('2', 'B', 2), ('3', 'C', 3)])
        # 分页参数正确传递
        params = [c.kwargs['params']['start'] for c in session.request.call_args_list]
        self.assertEqual(params, [0, 2, 4])

    def test_env_token_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = os.path.join(tmp, 'config.py')
            with open(cfg_path, 'w', encoding='utf-8') as f:
                f.write("common_config = {'confluence_url': 'http://x',"
                        " 'confluence_token': 'file-token'}\n")
            with patch('common.CONFIG_PATH', cfg_path), \
                 patch.dict(os.environ, {'CONFLUENCE_TOKEN': 'env-token'}):
                cfg = load_config()
        self.assertEqual(cfg['common_config']['confluence_token'], 'env-token')

    def test_env_token_allows_empty_file_token(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = os.path.join(tmp, 'config.py')
            with open(cfg_path, 'w', encoding='utf-8') as f:
                f.write("common_config = {'confluence_url': 'http://x',"
                        " 'confluence_token': ''}\n")
            with patch('common.CONFIG_PATH', cfg_path), \
                 patch.dict(os.environ, {'CONFLUENCE_TOKEN': 'env-token'}):
                cfg = load_config()
        self.assertEqual(cfg['common_config']['confluence_token'], 'env-token')

    def test_env_token_not_set_uses_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = os.path.join(tmp, 'config.py')
            with open(cfg_path, 'w', encoding='utf-8') as f:
                f.write("common_config = {'confluence_url': 'http://x',"
                        " 'confluence_token': 'file-token'}\n")
            with patch('common.CONFIG_PATH', cfg_path), \
                 mock.patch.dict(os.environ, {'CONFLUENCE_TOKEN': ''}):
                cfg = load_config()
        self.assertEqual(cfg['common_config']['confluence_token'], 'file-token')

    def test_load_config_returns_page_tool_config_groups(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = os.path.join(tmp, 'config.py')
            with open(cfg_path, 'w', encoding='utf-8') as f:
                f.write("common_config = {'confluence_url': 'http://x',"
                        " 'confluence_token': 't'}\n")
                f.write("manual_run_config = {'md_import_file': 'E:/doc.md'}\n")
                f.write("export_config = {'output_dir': 'E:/out',"
                        " 'recursive': False, 'space': 'ES'}\n")
                f.write("toc_upgrade_config = {'target_macro': 'toc'}\n")
            with patch('common.CONFIG_PATH', cfg_path):
                cfg = load_config()
        self.assertEqual(cfg['export_config']['output_dir'], 'E:/out')
        self.assertEqual(cfg['export_config']['space'], 'ES')
        self.assertEqual(cfg['toc_upgrade_config']['target_macro'], 'toc')
        self.assertEqual(cfg['manual_run_config']['md_import_file'], 'E:/doc.md')


class TestManualImportSource(unittest.TestCase):

    def test_explicit_file_ignores_manual_config(self):
        with patch('md_import.load_config') as loader:
            self.assertEqual(resolve_import_source(md_file='cli.md'), ('cli.md', None))
            self.assertEqual(resolve_import_source(dir_path='tree'), (None, 'tree'))
        loader.assert_not_called()

    def test_manual_uses_existing_markdown_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'doc.md'
            source.write_text('# title\n', encoding='utf-8')
            cfg = {'manual_run_config': {'md_import_file': str(source)}}
            resolved, directory = resolve_import_source(manual=True, config=cfg)
            self.assertIsNone(directory)
        self.assertEqual(Path(resolved), source.resolve())

    def test_manual_rejects_conflicting_sources(self):
        cfg = {'manual_run_config': {'md_import_file': 'doc.md'}}
        for kwargs in ({'md_file': 'cli.md'}, {'dir_path': 'tree'},
                       {'resume_file': 'tree_plan.json'}):
            with self.subTest(kwargs=kwargs), self.assertRaisesRegex(
                    ValueError, '不能与'):
                resolve_import_source(manual=True, config=cfg, **kwargs)

    def test_manual_rejects_empty_missing_and_non_markdown_paths(self):
        cases = (
            ({'manual_run_config': {'md_import_file': ''}}, '为空'),
            ({'manual_run_config': {'md_import_file': 'missing.md'}}, '文件不存在'),
            ({'manual_run_config': {'md_import_file': __file__}}, '必须指向 .md'),
        )
        for cfg, message in cases:
            with self.subTest(message=message), self.assertRaisesRegex(
                    ValueError, message):
                resolve_import_source(manual=True, config=cfg)


    def test_manual_tree_selects_directory_and_ignores_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = {'manual_run_config': {'md_import_mode': 'tree',
                                         'md_import_dir': tmp,
                                         'md_import_file': 'missing.md'},
                   'import_config': {'tree_import': True}}
            source, directory = resolve_import_source(manual=True, config=cfg)
            self.assertIsNone(source)
            self.assertEqual(Path(directory), Path(tmp).resolve())

    def test_manual_tree_rejects_invalid_paths_and_disabled_switch(self):
        with tempfile.TemporaryDirectory() as tmp:
            for path, enabled, message in (
                    ('', True, '为空'), ('missing-dir', True, '目录不存在'),
                    (__file__, True, '不是目录'), (tmp, False, 'tree_import')):
                cfg = {'manual_run_config': {'md_import_mode': 'tree',
                                             'md_import_dir': path},
                       'import_config': {'tree_import': enabled}}
                with self.subTest(path=path), self.assertRaisesRegex(ValueError, message):
                    resolve_import_source(manual=True, config=cfg)

    def test_manual_rejects_invalid_mode(self):
        for mode in ('auto', '', None, True):
            with self.subTest(mode=mode), self.assertRaisesRegex(ValueError, 'md_import_mode'):
                resolve_import_source(manual=True, config={
                    'manual_run_config': {'md_import_mode': mode}})

    def test_manual_file_mode_ignores_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'doc.md'
            source.write_text('# title\n', encoding='utf-8')
            cfg = {'manual_run_config': {'md_import_mode': 'file',
                                         'md_import_file': str(source),
                                         'md_import_dir': 'missing-dir'}}
            self.assertEqual(resolve_import_source(manual=True, config=cfg),
                             (str(source.resolve()), None))

    def test_manual_tree_cli_dispatches_plan_and_execution(self):
        import md_import
        source = Path(md_import.__file__).read_text(encoding='utf-8')
        entry = source[source.index('if __name__ == "__main__":'):]
        with tempfile.TemporaryDirectory() as tmp:
            cfg = {'manual_run_config': {'md_import_mode': 'tree',
                                         'md_import_dir': tmp},
                   'import_config': {'tree_import': True}}
            for plan_only, success in ((True, True), (False, True), (False, False)):
                importer_class = mock.MagicMock()
                importer = importer_class.return_value.__enter__.return_value
                importer.import_tree.return_value = success
                namespace = dict(vars(md_import), __name__='__main__',
                                 MarkdownImporter=importer_class)
                argv = ['md_import.py', '--manual']
                if plan_only:
                    argv.append('--plan-only')
                with self.subTest(plan_only=plan_only, success=success), \
                        patch('md_import.load_config', return_value=cfg), \
                        patch.object(sys, 'argv', argv), \
                        self.assertRaises(SystemExit) as result:
                    exec(compile(entry, md_import.__file__, 'exec'), namespace)
                self.assertEqual(result.exception.code, 0 if success else 1)
                importer.import_tree.assert_called_once_with(
                    str(Path(tmp).resolve()), plan_only=plan_only,
                    yes=False, resume_file=None)
                importer.import_markdown.assert_not_called()


class TestMdImport(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.skill_root_patcher = patch('md_import.SKILL_ROOT', self.tmp.name)
        self.skill_root_patcher.start()
        self.load_patcher = patch('md_import.load_config', return_value=MOCK_CFG)
        self.load_patcher.start()
        self.importer = MarkdownImporter(space_key='TEST')
        self.assertEqual(Path(self.importer.debug_dir),
                         Path(self.tmp.name) / 'logs' / 'import')
        # 测试不写真实调试文件
        self.debug_patcher = patch.object(self.importer, '_save_debug_file')
        self.debug_patcher.start()
        # Routing/conversion cases below mock the writes themselves. Persistence
        # and real write/readback interaction are covered by TestVerifiedImport.
        self.publication_patcher = patch(
            'md_import.MarkdownImporter._record_deployment', autospec=True,
            side_effect=lambda importer, pid, _path: importer._deployments.setdefault(
                str(pid), {'attachments': []}))
        self.publication_patcher.start()

    def tearDown(self):
        self.publication_patcher.stop()
        self.debug_patcher.stop()
        self.load_patcher.stop()
        self.skill_root_patcher.stop()
        self.tmp.cleanup()

    def _page_snapshot(self, importer, page_id):
        record = next(r for r in importer._page_records if str(r['id']) == str(page_id))
        return {'page_id': str(page_id), 'title': record['title'],
                'version': record['version'], 'parent_id': record['parent_id'],
                'space_key': importer.space_key, 'storage': '<p>user content</p>'}

    def test_footnote_text_and_repeated_references_survive_conversion(self):
        content = ('正文[^note]，再次引用[^note]。\n\n'
                   '[^note]: 脚注正文必须完整保留。\n')
        source = Path(self.tmp.name) / 'footnote.md'
        original = content.encode('utf-8')
        source.write_bytes(original)
        result = review_markdown(source, Path(self.tmp.name) / 'review')
        storage = self.importer._convert_md_to_storage(result['candidate_text'])
        soup = BeautifulSoup(storage, 'html.parser')
        self.assertEqual(len(soup.select('sup.footnote-ref a[href="#fn-note"]')), 2)
        notes = soup.select('li[id="fn-note"]')
        self.assertEqual(len(notes), 1)
        self.assertIn('脚注正文必须完整保留。', notes[0].get_text())
        passed, errors = validate_storage(result, storage, 'literal')
        self.assertTrue(passed, errors)
        check = next(item for item in result['report']['storage_validation']['checks']
                     if item['check'] == 'footnote_integrity')
        self.assertTrue(check['passed'], check)
        self.assertEqual(source.read_bytes(), original)

    def test_multiline_footnote_preserves_text_math_and_inline_code(self):
        content = ('正文[^n]。\n\n'
                   '[^n]: 第一段 **强调内容**，行内公式 $x_{n}$。\n\n'
                   '    第二段 `flag==0` 和 `flag==1`。\n\n'
                   '    $$y=x+1$$\n')
        source = Path(self.tmp.name) / 'multiline.md'
        source.write_bytes(content.encode('utf-8'))
        result = review_markdown(source, Path(self.tmp.name) / 'review')
        self.assertTrue(result['passed'], result['report'])
        storage = self.importer._convert_md_to_storage(result['candidate_text'])
        note = BeautifulSoup(storage, 'html.parser').find('li', id='fn-n')
        self.assertIsNotNone(note)
        self.assertIn('第一段', note.get_text())
        self.assertIn('第二段', note.get_text())
        self.assertEqual(note.find('strong').get_text(), '强调内容')
        self.assertEqual([code.get_text() for code in note.find_all('code')],
                         ['flag==0', 'flag==1'])
        self.assertIn('ac:name="mathinline"', str(note))
        self.assertIn('ac:name="mathblock"', str(note))
        passed, errors = validate_storage(result, storage, 'literal')
        self.assertTrue(passed, errors)

    def test_footnotes_with_only_math_or_code_have_valid_bodies(self):
        for index, body in enumerate(('$x_{n}$', '$$y=x+1$$', '`flag==0`')):
            with self.subTest(body=body):
                source = Path(self.tmp.name) / 'body.md'
                source.write_bytes(('正文[^n]。\n\n[^n]: ' + body + '\n').encode('utf-8'))
                result = review_markdown(source, Path(self.tmp.name) / str(index))
                self.assertTrue(result['passed'], result['report'])
                storage = self.importer._convert_md_to_storage(result['candidate_text'])
                passed, errors = validate_storage(result, storage, 'literal')
                self.assertTrue(passed, errors)
                self.assertIsNotNone(BeautifulSoup(storage, 'html.parser').find('li', id='fn-n'))

    def test_footnote_code_preserves_comparisons_and_literal_backslashes(self):
        cases = (
            ('代码\n\n    ```text\n    flag==0 or flag==1\n    ```',
             'flag==0 or flag==1', 'macro'),
            ('代码\n\n    ```\n    flag==0 or flag==1\n    ```',
             'flag==0 or flag==1', 'macro'),
            (r'`\[^literal]`', r'\[^literal]', 'inline'),
        )
        source = Path(self.tmp.name) / 'footnote-code.md'
        for index, (body, expected_code, kind) in enumerate(cases):
            with self.subTest(body=body):
                content = '正文[^n]。\n\n[^n]: ' + body + '\n'
                source.write_bytes(content.encode('utf-8'))
                result = review_markdown(source, Path(self.tmp.name) / str(index))
                self.assertTrue(result['passed'], result['report'])
                storage = self.importer._convert_md_to_storage(result['candidate_text'])
                note = BeautifulSoup(storage, 'html.parser').find('li', id='fn-n')
                self.assertIsNotNone(note)
                if kind == 'inline':
                    code = note.find('code')
                else:
                    macro = note.find('ac:structured-macro', attrs={'ac:name': 'code'})
                    self.assertIsNotNone(macro)
                    code = macro.find('ac:plain-text-body')
                self.assertIsNotNone(code)
                self.assertEqual(code.get_text().strip(), expected_code)
                passed, errors = validate_storage(result, storage, 'literal')
                self.assertTrue(passed, errors)

    def test_footnote_storage_rejects_missing_body_reference_or_target(self):
        content = '正文[^n]。\n\n[^n]: 必须保留的第一句。以及第二句。\n'
        source = Path(self.tmp.name) / 'integrity.md'
        source.write_bytes(content.encode('utf-8'))
        storage = self.importer._convert_md_to_storage(content)
        self.assertIn('必须保留的第一句。以及第二句。', storage)
        for index, change in enumerate(('body', 'partial_body', 'reference', 'target')):
            with self.subTest(change=change):
                soup = BeautifulSoup(storage, 'html.parser')
                note = soup.find('li', id='fn-n')
                self.assertIsNotNone(note)
                if change in ('body', 'partial_body'):
                    text = note.find(string=lambda value: value and '必须保留的第一句。' in value)
                    self.assertIsNotNone(text)
                    removed = ('必须保留的第一句。以及第二句。'
                               if change == 'body' else '以及第二句。')
                    text.replace_with(str(text).replace(removed, ''))
                elif change == 'reference':
                    soup.select_one('sup.footnote-ref').decompose()
                else:
                    del note['id']
                result = review_markdown(source, Path(self.tmp.name) / str(index))
                passed, errors = validate_storage(result, str(soup), 'literal')
                self.assertFalse(passed, errors)
                self.assertEqual(result['status'], REVIEW_BLOCKED)
                check = next(item for item in result['report']['storage_validation']['checks']
                             if item['check'] == 'footnote_integrity')
                self.assertFalse(check['passed'], check)

    def test_unreachable_footnote_cycle_cannot_pass_preflight(self):
        content = '普通正文。\n\n[^a]: 第一条[^b]。\n[^b]: 第二条[^a]。\n'
        source = Path(self.tmp.name) / 'cycle.md'
        source.write_bytes(content.encode('utf-8'))
        result = review_markdown(source, Path(self.tmp.name) / 'review')
        if result['passed']:
            storage = self.importer._convert_md_to_storage(result['candidate_text'])
            passed, errors = validate_storage(result, storage, 'literal')
            self.assertFalse(passed, errors)
        self.assertEqual(result['status'], REVIEW_BLOCKED)

    def test_inline_code_font_in_tables_and_prose(self):
        source = ('| 参数 |\n| --- |\n| `MPC_XY_VEL_ALL` |\n\n'
                  '调用 ``set(`x`)``，比较 `a < b && c`，跨行 `soft\nwrap`。\n\n'
                  '<p><code>原生 HTML</code></p>\n\n'
                  '```bash\necho `date`\n```\n\n'
                  '    echo `date`\n')
        for config, style in (({}, 'font-family: inherit;'),
                              ({'inline_code_font': 'body'}, 'font-family: inherit;'),
                              ({'inline_code_font': 'monospace'}, None)):
            with self.subTest(config=config), patch.dict(MOCK_CFG['import_config'], config), \
                    MarkdownImporter() as importer:
                storage = importer._convert_md_to_storage(source)
                soup = BeautifulSoup(storage, 'html.parser')
                self.assertEqual(soup.select_one('td code').get_text(), 'MPC_XY_VEL_ALL')
                self.assertEqual(
                    [(tag.get_text(), tag.get('style')) for tag in soup.find_all('code')],
                    [('MPC_XY_VEL_ALL', style), ('set(`x`)', style), ('a < b && c', style),
                     ('soft\nwrap', style), ('原生 HTML', None)])
                blocks = soup.find_all('ac:structured-macro', attrs={'ac:name': 'code'})
                self.assertEqual(len(blocks), 2)
                self.assertEqual(blocks[0].find('ac:plain-text-body').get_text(), 'echo `date`\n')
                for block in blocks:
                    self.assertNotIn('font-family', str(block))

    def test_invalid_inline_code_font_fails_before_session_or_logs(self):
        for value in ('', 'Arial', True, None, []):
            with self.subTest(value=value), \
                    patch.dict(MOCK_CFG['import_config'], inline_code_font=value), \
                    patch('md_import.requests.Session') as session, \
                    patch('md_import.os.makedirs') as mkdir:
                with self.assertRaisesRegex(ValueError, 'import_config.inline_code_font'):
                    MarkdownImporter()
                session.assert_not_called()
                mkdir.assert_not_called()

    def test_inline_code_comparisons_do_not_become_highlights(self):
        content = '使用 `flag==0`、`flag==1`、`flag==2`、`flag==3`，正文 ==高亮==。'
        storage = self.importer._convert_md_to_storage(content)
        soup = BeautifulSoup(storage, 'html.parser')
        self.assertEqual([code.get_text() for code in soup.find_all('code')],
                         ['flag==0', 'flag==1', 'flag==2', 'flag==3'])
        self.assertEqual([strong.get_text() for strong in soup.find_all('strong')],
                         ['高亮'])
        self.assertTrue(all(code.find('strong') is None for code in soup.find_all('code')))

    def test_highlight_conversion_preserves_complete_html_code_regions(self):
        regions = ('<code>flag==0</code>',
                   '<code class="language-text">flag==1 ==literal==</code>',
                   '<pre>flag==2\nflag==3</pre>',
                   '<pre><code>==literal==\nflag==4</code></pre>')
        content = '<p>==高亮==</p>' + ' '.join(regions)
        converted = self.importer._convert_highlight_marks(content)
        for region in regions:
            self.assertIn(region, converted)
        self.assertEqual(converted.count('<strong>'), 1)
        self.assertIn('<strong>高亮</strong>', converted)

    def test_code_protect_restore_roundtrip(self):
        md = '```python\nprint("hi")\n```\n\nand `code` here'
        protected, spans = self.importer._protect_code_spans(md)
        self.assertIn('CODE_FENCED_1_', protected)
        self.assertIn('CODE_INLINE_', protected)
        converted = self.importer._convert_protected_code_to_html(spans)
        restored = self.importer._restore_code_spans(protected, spans, converted)
        self.assertIn('<code', restored)
        # 无占位符残留
        self.assertNotIn(self.importer._token, restored)

    def test_preflight_ignores_literal_examples_but_imports_real_images_and_math(self):
        from xml.etree import ElementTree as ET
        root = Path(self.tmp.name)
        source = root / 'examples.md'
        image = root / 'real.png'
        Image.new('RGB', (1, 1)).save(image)
        code = ('<br> <hr> $x$ $$y$$ ![示例](missing.png)\n'
                '</ac:structured-macro> ![仍是代码](missing-too.png) $z$ ]]>\n'
                '<ac:structured-macro ac:name="mathinline"><em>示例</em></ac:structured-macro>\n'
                '<!-- CODE_INLINE_9_example -->\n')
        ticks = chr(96) * 3
        for index, fence in enumerate((ticks, ticks + chr(96), '~~~~')):
            with self.subTest(fence=fence):
                document = (fence + 'text\n' + code + (ticks + '\n' if len(fence) > 3 else '')
                            + fence + '\n\n' + chr(96) + '![inline](missing-inline.png) $q$ <br>'
                            + chr(96) + '\n\n![真实](real.png) 和 $y$。\n')
                source.write_bytes(document.encode())
                result = review_markdown(source, root / str(index))
                self.assertEqual(result['status'], REVIEW_CLEAN, result['report']['issues'])
                self.assertEqual(result['candidate_bytes'], source.read_bytes())
                self.assertEqual(result['report']['attachments'], [str(image)])
                self.assertEqual(result['report']['formula_counts']['inline'], 1)
                storage = self.importer._convert_md_to_storage(result['candidate_text'])
                self.assertEqual(validate_storage(result, storage, 'literal'), (True, []))
                xml = ET.fromstring('<root xmlns:ac="urn:ac">' + storage + '</root>')
                self.assertEqual(xml.findtext('.//{urn:ac}plain-text-body'),
                                 code + (ticks + '\n' if len(fence) > 3 else ''))

    def test_preflight_reports_real_missing_image_at_original_source_column(self):
        root = Path(self.tmp.name)
        source = root / 'source.md'
        line = '正文 $ x $ 和 ' + chr(96) + '![例](literal.png)' + chr(96) + ' 后面 ![真](absent.png)'
        source.write_bytes(('前言\n' + line + '\n').encode())
        result = review_markdown(source, root / 'review')
        missing = [i for i in result['report']['issues'] if i['rule_id'] == 'ATTACHMENT_NOT_FOUND']
        self.assertEqual([(i['line'], i['column']) for i in missing], [(2, line.index('absent.png') + 1)])
        self.assertEqual(result['status'], REVIEW_BLOCKED)

    def test_preflight_storage_checks_distinguish_cdata_examples_from_real_markup(self):
        root = Path(self.tmp.name)
        source = root / 'storage.md'
        source.write_text('正文 $x$。', encoding='utf-8')
        code = ('<ac:structured-macro ac:name="code"><ac:plain-text-body><![CDATA['
                '<br> </ac:structured-macro> $fake$ <!-- CODE_INLINE_2_literal --> '
                '<ac:structured-macro ac:name="mathblock"><em>literal</em></ac:structured-macro>'
                ']]]]><![CDATA[>]]></ac:plain-text-body></ac:structured-macro>')
        real = ('<ac:structured-macro ac:name="mathinline"><ac:parameter ac:name="body">'
                'x</ac:parameter></ac:structured-macro>')
        outside = '<!-- example <br> <ac:structured-macro ac:name="mathblock"> -->'
        expand = ('<ac:structured-macro ac:name="expand"><ac:rich-text-body>{}'
                  '</ac:rich-text-body></ac:structured-macro>')
        for extra, failed_check in (('', None), ('<p>a<br>b</p>', 'confluence_void_elements'),
                                    ('<p>$q$</p>', 'math_residuals'),
                                    ('<!-- CODE_INLINE_4_real -->', 'placeholder_residuals'),
                                    (real, 'math_macro_counts'),
                                    (real.replace('>x<', '><em>x</em><'), 'markdown_emphasis_in_math')):
            with self.subTest(failed_check=failed_check):
                result = review_markdown(source, root / 'review')
                passed, errors = validate_storage(result, code + outside + expand.format(real + extra), 'literal')
                failed = {v['check'] for v in result['report']['storage_validation']['checks'] if not v['passed']}
                if failed_check:
                    self.assertFalse(passed)
                    self.assertIn(failed_check, failed)
                else:
                    self.assertTrue(passed, errors)

    def test_preflight_true_latex_and_literal_fences_share_import_boundaries(self):
        root = Path(self.tmp.name)
        source = root / 'fences.md'
        for index, fence in enumerate(('~~~~', chr(96) * 4)):
            with self.subTest(fence=fence):
                text = (fence + 'latex\nx_{1}\n' + fence + '\n\n' + fence + 'text\n' +
                        chr(96) * 3 + 'latex\n$x$ ![例](literal.png)\n' + chr(96) * 3 + '\n' +
                        fence + '\n')
                source.write_bytes(text.encode())
                result = review_markdown(source, root / str(index))
                self.assertEqual(result['status'], REVIEW_CLEAN, result['report']['issues'])
                self.assertEqual(result['report']['formula_counts']['latex_fence'], 1)
                self.assertEqual(result['report']['formula_counts']['inline'], 0)
                storage = self.importer._convert_md_to_storage(text)
                self.assertEqual(validate_storage(result, storage, 'literal'), (True, []))
                source.write_bytes(text.replace('x_{1}', 'x_{1').encode())
                blocked = review_markdown(source, root / str(index))
                self.assertIn('LATEX_BRACE_UNCLOSED', {i['rule_id'] for i in blocked['report']['issues']})

    def test_preflight_footnotes_keep_real_note_and_ignore_nested_fence_examples(self):
        root = Path(self.tmp.name)
        source = root / 'notes.md'
        text = ('参见[^real]。\n\n~~~~text\n[^fake]: literal\n[^missing]\n~~~~\n\n'
                '[^real]: 代码示例\n\n    ~~~~text\n    <br> $x$ ![例](absent.png) [^literal]\n    ~~~~\n')
        source.write_bytes(text.encode())
        result = review_markdown(source, root / 'review')
        self.assertEqual(result['status'], REVIEW_CLEAN, result['report']['issues'])
        self.assertEqual([d['id'] for d in result['report']['footnotes']['definitions']], ['fn-real'])
        self.assertEqual(validate_storage(result, self.importer._convert_md_to_storage(text), 'literal'), (True, []))

    def test_preflight_does_not_hide_prose_after_an_escaped_backtick(self):
        root = Path(self.tmp.name)
        source = root / 'escape.md'
        tick = chr(96)
        line = ('示例 ' + '\\' + tick + '普通正文 ![真](outside.png)，然后 ' + tick
                + '![例](inside.png)' + tick + '。')
        source.write_bytes((line + '\n').encode())
        result = review_markdown(source, root / 'review')
        missing = [issue for issue in result['report']['issues'] if issue['rule_id'] == 'ATTACHMENT_NOT_FOUND']
        self.assertEqual([(i['line'], i['column']) for i in missing], [(1, line.index('outside.png') + 1)])

    def test_preflight_footnote_math_separated_by_digits_is_not_a_literal_code_token(self):
        root = Path(self.tmp.name)
        source = root / 'math-note.md'
        text = '正文[^n]。\n\n[^n]: $x$2$y$ 和 ' + chr(96) + 'value' + chr(96) + '\n'
        source.write_bytes(text.encode())
        result = review_markdown(source, root / 'review')
        self.assertEqual(result['status'], REVIEW_CLEAN, result['report']['issues'])
        self.assertEqual(result['report']['footnotes']['definitions'], [{'id': 'fn-n', 'text': '2和value'}])
        self.assertEqual(validate_storage(result, self.importer._convert_md_to_storage(text), 'literal'), (True, []))

    def test_preflight_detects_an_unclosed_real_latex_fence_after_a_literal_example(self):
        root = Path(self.tmp.name)
        source = root / 'unclosed.md'
        ticks = chr(96) * 3
        text = '~~~~text\n' + ticks + 'latex\n示例\n~~~~\n\n' + ticks + 'latex\nx_1\n'
        source.write_bytes(text.encode())
        result = review_markdown(source, root / 'review')
        issues = [(i['rule_id'], i['line']) for i in result['report']['issues']]
        self.assertIn(('LATEX_FENCE_UNCLOSED', 6), issues)
        self.assertEqual(result['status'], REVIEW_BLOCKED)

    def test_fenced_code_roundtrips_source_language_and_literals(self):
        from xml.etree import ElementTree as ET
        body = ("  C:\\tools\\px4\\\n\tprintf '%s' \"$HOME\"\n\n"
                "<br> <hr> <pre><code> </ac:structured-macro> &lt; ]]> ==x==\n"
                "[toc]\n")
        for language in ('bash', 'cpp'):
            source = chr(96) * 3 + language + '\n' + body + chr(96) * 3
            storage = self.importer._convert_md_to_storage(source)
            root = ET.fromstring('<root xmlns:ac="urn:ac">' + storage + '</root>')
            macro = root.find('.//{urn:ac}structured-macro')
            self.assertEqual(macro.findtext("{urn:ac}parameter[@{urn:ac}name='language']"), language)
            self.assertEqual(macro.findtext('{urn:ac}plain-text-body'), body)
            self.assertEqual(len(root.findall('.//{urn:ac}structured-macro')), 1)

    def test_mermaid_native_fences_preserve_literal_code_and_have_independent_ids(self):
        from mermaid_diagrams import diagram_sources
        from xml.etree import ElementTree as ET
        ticks = chr(96) * 3
        graph = 'flowchart TD\n    A["$x$ & ==原样== \\\\ ]]> <hr> ![x](missing)"] --> B\n\n'
        source = ticks + 'MerMaiD\n' + graph + ticks + '\n\n~~~~mermaid\n' + graph + '~~~~'
        storage = self.importer._convert_md_to_storage(source.replace('\n', '\r\n'))
        self.assertEqual(diagram_sources(storage), [graph, graph])
        root = ET.fromstring('<root xmlns:ac="urn:ac">' + storage + '</root>')
        diagrams = root.findall(".//{urn:ac}structured-macro[@{urn:ac}name='mermaiddiagram']")
        self.assertEqual(len({d.attrib['{urn:ac}macro-id'] for d in diagrams}), 2)
        self.assertTrue(all(len(d) == 1 for d in diagrams))
        with patch.object(self.importer, '_upload_attachment') as upload:
            self.assertEqual(self.importer._convert_md_links(storage, 'test.md', 42), storage)
            upload.assert_not_called()

    def test_mermaid_preflight_checks_literal_sources_in_order(self):
        from mermaid_diagrams import diagram_macro
        source = Path(self.tmp.name) / 'mixed.md'
        a = 'flowchart LR\n A["$x$ ==lit== <br> ]]>"] --> B\n'
        b = 'sequenceDiagram\n A->>B: test\n'
        source.write_text('~~~~mermaid\n' + a + '~~~~\n\n~~~~mermaid\n' + b + '~~~~\n', encoding='utf-8')
        for label, storage, expected in (
                ('valid', diagram_macro(a) + diagram_macro(b), True),
                ('missing', diagram_macro(a), False),
                ('order', diagram_macro(b) + diagram_macro(a), False),
                ('whitespace', diagram_macro(a.lstrip().replace('\n A', '\nA')) + diagram_macro(b), False)):
            with self.subTest(label=label):
                result = review_markdown(source, Path(self.tmp.name) / label)
                self.assertTrue(result['passed'])
                valid, errors = validate_storage(result, storage, 'literal')
                self.assertEqual(valid, expected, errors)
        source.write_text('~~~mermaid\n\n~~~\n', encoding='utf-8')
        result = review_markdown(source, Path(self.tmp.name) / 'empty')
        self.assertFalse(validate_storage(result, diagram_macro('\n'), 'literal')[0])

    def test_mermaid_preview_checks_plugin_resources_and_space_or_page_context(self):
        from mermaid_diagrams import RESOURCE, diagram_sources, verify_preview
        graphs = ['flowchart LR\n A["中文 \\\\ ]]>"] --> B\n', 'sequenceDiagram\n A->>B: hi\n']
        for context in (None, '42'):
            with self.subTest(context=context), patch.object(self.importer.session, 'request') as request:
                request.return_value = FakeResponse(json_data={
                    'webresource': {'keys': [RESOURCE]}, 'value': test_regressions.mermaid_view(graphs, doubled=bool(context))})
                verify_preview(self.importer.session, 'https://test/wiki', graphs, 'TEST', context)
                request.assert_called_once()
                args, kwargs = request.call_args
                self.assertEqual(args, ('POST', 'https://test/wiki/rest/api/contentbody/convert/view'))
                self.assertEqual(kwargs['params']['spaceKeyContext'], 'TEST')
                self.assertEqual(kwargs['params'].get('contentId'), context)
                self.assertEqual(kwargs['json'].get('content', {}).get('id'), context)
                self.assertEqual(diagram_sources(kwargs['json']['value']), graphs)
        with patch.object(self.importer.session, 'request') as request:
            with self.assertRaisesRegex(ValueError, '源码为空'):
                verify_preview(self.importer.session, 'https://test', [' \n'], 'TEST')
            request.assert_not_called()

    def test_mermaid_footnote_diagram_is_verified_in_display_order(self):
        from mermaid_diagrams import diagram_sources
        source = Path(self.tmp.name) / 'footnote.md'
        source.write_text('正文[^n]。\n\n[^n]: 注解\n\n    ~~~mermaid\n    flowchart LR\n'
                          '     A["==原样== $x$ ]]>"]-->B\n    ~~~\n\n后续正文。\n\n'
                          '~~~mermaid\nflowchart TD\n C-->D\n~~~\n', encoding='utf-8')
        result = review_markdown(source, Path(self.tmp.name) / 'review')
        storage = self.importer._convert_md_to_storage(result['candidate_text'])
        self.assertEqual([s.splitlines()[0] for s in diagram_sources(storage)], ['flowchart TD', 'flowchart LR'])
        valid, errors = validate_storage(result, storage, 'literal')
        self.assertTrue(valid, errors)
        self.assertFalse(validate_storage(result, storage.replace('==原样==', '原样'), 'literal')[0])

    def test_mermaid_view_rejects_unknown_macro_mismatch_and_invalid_payload(self):
        from mermaid_diagrams import verify_view
        a, b = 'flowchart LR\n A-->B\n', 'flowchart LR\n B-->C\n'
        good = test_regressions.mermaid_view([a, b])
        for view in ('Unknown macro: mermaiddiagram', test_regressions.mermaid_view([a]),
                     test_regressions.mermaid_view([b, a]), good.replace('"2"', '"1"'),
                     good.replace('wwmc-mermaid-1', 'different'),
                     good.replace('""flowchart', 'invalid')):
            with self.subTest(view=view), self.assertRaises(ValueError):
                verify_view(view, [a, b])

    def test_mermaid_preview_failure_blocks_new_existing_and_tree_writes(self):
        source = Path(self.tmp.name) / 'source.md'
        source.write_text('~~~mermaid\nflowchart LR\n A-->B\n~~~\n', encoding='utf-8')
        plan = {'title': 'source', 'status': 'new', 'md_path': str(source),
                'source_md_sha256': hashlib.sha256(source.read_bytes()).hexdigest(),
                'parent_title': None, 'page_id': None, 'version': None, 'children': []}
        with patch.object(self.importer.session, 'request', return_value=FakeResponse(
                json_data={'value': 'Unknown macro', 'webresource': {'keys': []}})) as request, \
                patch.object(self.importer, '_create_page') as create, \
                patch.object(self.importer, '_update_page') as update, \
                patch.object(self.importer, '_upload_attachment') as upload:
            for lookup in (('NOT_FOUND', None, None), ('FOUND', '42', 1)):
                with patch.object(self.importer, '_find_page_by_title', return_value=lookup):
                    self.assertFalse(self.importer.import_markdown(source))
            self.assertEqual(self.importer._execute_plan(plan)['status'], 'failed')
            self.assertEqual(request.call_count, 3)
            create.assert_not_called()
            update.assert_not_called()
            upload.assert_not_called()

    def test_mermaid_single_import_writes_native_body_once_and_checks_storage_and_view(self):
        from mermaid_diagrams import RESOURCE, diagram_sources
        source = Path(self.tmp.name) / 'source.md'
        graph = 'flowchart LR\n A["中文"] --> B\n'
        source.write_text('~~~mermaid\n' + graph + '~~~\n', encoding='utf-8')
        for readback in ('valid', 'wrong-storage', 'wrong-view'):
            saved = {}
            def service(method, url, **kwargs):
                if method == 'POST' and url.endswith('/convert/view'):
                    self.assertEqual(diagram_sources(kwargs['json']['value']), [graph])
                    return FakeResponse(json_data={'value': test_regressions.mermaid_view([graph]),
                                                   'webresource': {'keys': [RESOURCE]}})
                if method == 'POST' and url.endswith('/rest/api/content'):
                    self.assertFalse(saved)
                    saved['storage'] = kwargs['json']['body']['storage']['value']
                    self.assertEqual(diagram_sources(saved['storage']), [graph])
                    return FakeResponse(json_data={'id': '42', 'version': {'number': 1}})
                if method == 'GET' and url.endswith('/rest/api/content/42'):
                    storage = '<p/>' if readback == 'wrong-storage' else saved['storage']
                    view = '<p/>' if readback == 'wrong-view' else test_regressions.mermaid_view([graph])
                    return FakeResponse(json_data={'id': '42', 'title': 'source', 'space': {'key': 'TEST'},
                                                   'ancestors': [], 'version': {'number': 1}, 'body': {'storage': {'value': storage},
                                                                                    'view': {'value': view}}})
                self.fail(f'Unexpected request: {method} {url}')
            with self.subTest(readback=readback), \
                    patch.object(self.importer, '_find_page_by_title', return_value=('NOT_FOUND', None, None)), \
                    patch.object(self.importer.session, 'request', side_effect=service):
                self.assertEqual(self.importer.import_markdown(source), '42' if readback == 'valid' else False)

    def test_mermaid_does_not_publish_over_a_concurrent_page_edit(self):
        source = Path(self.tmp.name) / 'source.md'
        source.write_text('~~~mermaid\nflowchart TD\n A-->B\n~~~\n', encoding='utf-8')
        with patch.object(self.importer, '_find_page_by_title', return_value=('FOUND', '42', 2)), \
                patch('md_import.verify_preview'), \
                patch('md_import.fetch_page', return_value={'title': 'source', 'version': 3, 'storage': '用户修改'}), \
                patch.object(self.importer, '_update_page') as update:
            self.assertFalse(self.importer.import_markdown(source))
            update.assert_not_called()

    def test_mermaid_semantic_comparison_keeps_code_whitespace(self):
        from mermaid_diagrams import same_storage
        before = ('<ac:structured-macro ac:name="code"><ac:parameter ac:name="theme">Confluence</ac:parameter>'
                  '<ac:parameter ac:name="language">cpp</ac:parameter>'
                  '<ac:plain-text-body><![CDATA[    x\\y]]></ac:plain-text-body></ac:structured-macro>')
        after = ('<ac:structured-macro ac:name="code" ac:schema-version="1" ac:macro-id="server-added">'
                 '<ac:parameter ac:name="language">cpp</ac:parameter>'
                 '<ac:parameter ac:name="theme">Confluence</ac:parameter>'
                 '<ac:plain-text-body><![CDATA[    x\\y]]></ac:plain-text-body></ac:structured-macro>')
        self.assertTrue(same_storage(before, after))
        self.assertFalse(same_storage(before, after.replace('    x', '   x')))

    def test_mermaid_reimport_recognizes_named_html_entities_and_literal_cdata(self):
        from mermaid_diagrams import diagram_macro, same_storage
        graph = 'flowchart LR\n A["&nbsp;"]-->B\n'
        before = '<p>A&nbsp;B</p>' + diagram_macro(graph)
        after = '<p>A\u00a0B</p>' + diagram_macro(graph)
        self.assertTrue(same_storage(before, after))
        self.assertFalse(same_storage(before, after.replace('&nbsp;', '\u00a0')))

    def test_raw_html_and_literal_nested_fences_do_not_publish_diagrams(self):
        from mermaid_diagrams import diagram_sources
        from xml.etree import ElementTree as ET
        ticks = chr(96) * 3
        source = '~~~~DemoLang\n' + ticks + 'mermaid\nflowchart TD\n A-->B\n' + ticks + '\n~~~~'
        storage = self.importer._convert_md_to_storage(source)
        macro = ET.fromstring('<root xmlns:ac="urn:ac">' + storage + '</root>').find('.//{urn:ac}structured-macro')
        self.assertEqual(macro.findtext("{urn:ac}parameter[@{urn:ac}name='title']"), 'DemoLang')
        self.assertEqual(macro.findtext('{urn:ac}plain-text-body'), source.split('\n', 1)[1][:-4])
        self.assertEqual(diagram_sources(storage), [])
        html = '<pre><code class="language-mermaid">flowchart TD\n A-->B\n</code></pre>'
        self.assertEqual(diagram_sources(self.importer._convert_code_blocks(html)), [])


    def test_math_protect_restore_roundtrip(self):
        md = '$$\nE=mc^2\n$$\n\ninline $x$ and block:\n```latex\ny=2\n```'
        protected, blocks = self.importer._protect_math_blocks(md)
        self.assertIn('MATH_BLOCK_', protected)
        self.assertIn('MATH_INLINE_', protected)
        self.assertIn('LATEX_BLOCK_', protected)
        restored = self.importer._restore_math_blocks(protected, blocks)
        self.assertEqual(restored, md)

    def test_code_collapse_configuration_and_validation(self):
        self.assertEqual(self.importer.code_collapse_threshold, 10)
        for threshold, expected in ((0, 'true'), (1, 'true'), (3, 'false'), (20, 'false')):
            with self.subTest(threshold=threshold), \
                    patch.dict(MOCK_CFG['import_config'], code_collapse_threshold=threshold):
                with MarkdownImporter(space_key='TEST') as importer:
                    result = importer._convert_code_blocks('<pre><code>a\nb\nc</code></pre>')
                    self.assertIn(f'ac:name="collapse">{expected}<', result)
        for value in (-1, True, False, '10', 10.0, None):
            with self.subTest(value=value), \
                    patch.dict(MOCK_CFG['import_config'], code_collapse_threshold=value), \
                    patch('md_import.requests.Session') as session, \
                    patch('md_import.os.makedirs') as makedirs, \
                    patch('md_import.cleanup_debug') as cleanup:
                with self.assertRaisesRegex(ValueError, 'code_collapse_threshold'):
                    MarkdownImporter(space_key='TEST')
                session.assert_not_called()
                makedirs.assert_not_called()
                cleanup.assert_not_called()

    def test_code_collapse_markdown_boundaries(self):
        for line_count, expected in ((1, 'false'), (10, 'false'), (11, 'true')):
            for language in ('', 'python'):
                with self.subTest(lines=line_count, language=language):
                    code = '\n'.join('print(1)' for _ in range(line_count))
                    result = self.importer._convert_md_to_storage(
                        f'```{language}\n{code}\n```\n')
                    self.assertEqual(result.count('ac:name="code"'), 1)
                    self.assertEqual(result.count('ac:name="collapse"'), 1)
                    self.assertIn(f'ac:name="collapse">{expected}<', result)
                    self.assertIn('ac:name="theme">Confluence<', result)
                    self.assertIn('ac:name="linenumbers">false<', result)

    def test_code_collapse_counts_blank_lines_without_changing_payload(self):
        self.importer.code_collapse_threshold = 3
        cases = (
            ('', 'false'),
            (' \n\t\n ', 'false'),
            ('\n \t\na\nb\nc\n \t\n', 'false'),
            ('\n \t\na\n\nb\nc\n \t\n', 'true'),
            ('a\n# comment\nb\nc', 'true'),
            ('x' * 2000, 'false'),
        )
        for code, expected in cases:
            for newline in ('\n', '\r\n', '\r'):
                with self.subTest(code=code[:40], newline=repr(newline)):
                    payload = code.replace('\n', newline)
                    result = self.importer._convert_code_blocks(
                        f'<pre><code>{html.escape(payload)}</code></pre>')
                    self.assertIn(f'ac:name="collapse">{expected}<', result)
                    self.assertIn(f'<![CDATA[{payload}]]>', result)
        self.importer.code_collapse_threshold = 0
        result = self.importer._convert_code_blocks('<pre><code> \n\t</code></pre>')
        self.assertIn('ac:name="collapse">false<', result)

    def test_code_collapse_counts_highlighted_text_and_entities(self):
        self.importer.code_collapse_threshold = 2
        highlighted = (
            '<span class="w"> \n</span><span class="n">&lt;span&gt;</span>\n'
            '<span class="n">second</span><span class="w">\n \t</span>')
        for content, expected in ((highlighted, 'false'),
                                  (highlighted + '&#10;third', 'true')):
            with self.subTest(expected=expected):
                result = self.importer._convert_code_blocks(
                    f'<pre><code class="language-python">{content}</code></pre>')
                self.assertIn(f'ac:name="collapse">{expected}<', result)
                self.assertIn('ac:name="language">python<', result)
                self.assertIn(f'<![CDATA[{html.unescape(content)}]]>', result)

    def test_code_collapse_leaves_inline_code_and_existing_macros_unchanged(self):
        existing = (
            '<p><code>inline</code></p>'
            '<ac:structured-macro ac:name="code">'
            '<ac:parameter ac:name="title">Original</ac:parameter>'
            '<ac:parameter ac:name="collapse">true</ac:parameter>'
            '<ac:plain-text-body><![CDATA[x]]></ac:plain-text-body>'
            '</ac:structured-macro>'
            '<ac:structured-macro ac:name="mathinline">'
            '<ac:parameter ac:name="body">x</ac:parameter></ac:structured-macro>'
            '<ac:structured-macro ac:name="mathblock">'
            '<ac:plain-text-body><![CDATA[x]]></ac:plain-text-body>'
            '</ac:structured-macro>')
        self.assertEqual(self.importer._convert_code_blocks(existing), existing)
        result = self.importer._convert_code_blocks(existing + '<pre><code>x</code></pre>')
        self.assertTrue(result.startswith(existing))
        self.assertEqual(result.count('ac:name="collapse">true<'), 1)
        self.assertEqual(result.count('ac:name="collapse">false<'), 1)

    def test_symmetric_spaced_inline_math_is_protected(self):
        md = 'table $ \\boldsymbol{x}_{n} $ and tight $y$'
        protected, blocks = self.importer._protect_math_blocks(md)
        self.assertEqual(len(blocks), 2)
        self.assertNotIn('$ \\boldsymbol{x}_{n} $', protected)
        self.assertEqual(self.importer._restore_math_blocks(protected, blocks), md)

    def test_asymmetric_space_shell_and_currency_are_not_math(self):
        md = '$ x$ / $y $ / $PWD / $OLDPWD / $5 and $10'
        protected, blocks = self.importer._protect_math_blocks(md)
        self.assertEqual(blocks, [])
        self.assertEqual(protected, md)

    def test_placeholder_no_collision(self):
        # 原文恰好包含旧格式占位符注释文本，不应被误处理
        md = '<!-- CODE_FENCED_1 -->\n\n```python\nprint(1)\n```'
        protected, spans = self.importer._protect_code_spans(md)
        self.assertIn('<!-- CODE_FENCED_1 -->', protected)
        converted = self.importer._convert_protected_code_to_html(spans)
        restored = self.importer._restore_code_spans(protected, spans, converted)
        self.assertNotIn(self.importer._token, restored)  # 新占位符全部还原
        self.assertIn('<!-- CODE_FENCED_1 -->', restored)  # 原文注释保留

    def test_inline_math_no_cross_line(self):
        md = 'text $a\nb$ text'
        protected, blocks = self.importer._protect_math_blocks(md)
        self.assertEqual(protected, md)  # 跨行 $...$ 不当作行内公式
        self.assertEqual(len(blocks), 0)

    def test_shell_variables_not_math(self):
        # bash 变量 $PWD / $OLDPWD 不应被保护层识别为公式
        md = 'echo $PWD / $OLDPWD'
        protected, blocks = self.importer._protect_math_blocks(md)
        self.assertEqual(protected, md)
        self.assertEqual(len(blocks), 0)

    def test_inline_math_inequality_protected(self):
        # LaTeX 不等式 $0<x<\pi$ 应被保护层识别（历史 bug：内容含 < > 被漏掉，
        # markdown2 转出裸 <x 导致 Confluence 400）
        md = '当 $0<x<\\pi$ 时'
        protected, blocks = self.importer._protect_math_blocks(md)
        self.assertEqual(len(blocks), 1)
        self.assertIn('MATH_INLINE_', protected)
        # HTML 阶段转换为 mathinline 宏，body 中 < 转义为 &lt;
        html = '<p>当 $0<x<\\pi$ 时</p>'
        result = self.importer._convert_math_blocks(html)
        self.assertIn('mathinline', result)
        self.assertIn('0&lt;x&lt;\\pi', result)
        self.assertNotIn('$0<x<\\pi$', result)

    def test_convert_math_blocks(self):
        html = '<p>$$E=mc^2$$</p><p>$x$</p><pre><code>$$not math$$</code></pre>'
        result = self.importer._convert_math_blocks(html)
        self.assertIn('mathblock', result)
        self.assertIn('mathinline', result)
        self.assertIn('$$not math$$', result)  # code 内受保护

    def test_convert_math_blocks_left_alignment(self):
        # 默认 left：$$ 和 ```latex``` 块级公式都带 alignment=left
        html = '<p>$$E=mc^2$$</p><p>```latex\ny=3\n```</p>'
        result = self.importer._convert_math_blocks(html)
        self.assertEqual(result.count('ac:parameter ac:name="alignment">left<'), 2)

    def test_convert_math_blocks_center_no_alignment(self):
        center_importer = MarkdownImporter(space_key='TEST', math_align='center')
        html = '<p>$$E=mc^2$$</p>'
        result = center_importer._convert_math_blocks(html)
        self.assertIn('mathblock', result)
        self.assertNotIn('alignment', result)

    def test_undefined_control_seq_star_sanitized(self):
        # \* 未定义控制序列：inline body 与 block CDATA 都应归一化为 *
        html = '<p>$q^\\* = a-bi-cj-dk$</p><p>$$x^\\*$$</p>'
        result = self.importer._convert_math_blocks(html)
        self.assertNotIn('\\*', result)
        self.assertIn('q^* = a-bi-cj-dk', result)
        self.assertIn('x^*', result)

    def test_data_uri_image_skipped(self):
        # base64 内嵌图片：保留原始引用，不当作本地文件处理、不进失败报告
        html = '<p><img alt="x" src="data:image/png;base64,AAAA" /></p>'
        result = self.importer._convert_md_links(html, 'C:/fake/dir.md', '123')
        self.assertIn('data:image/png;base64,AAAA', result)
        self.assertEqual(self.importer.failed_images, [])
        self.assertEqual(self.importer.data_images_skipped, 1)

    def test_image_width_configuration_and_validation(self):
        self.assertEqual(self.importer.image_width, 750)
        for value in (0, 750, 1000):
            with self.subTest(value=value), \
                    patch.dict(MOCK_CFG['import_config'], image_width=value):
                with MarkdownImporter(space_key='TEST') as importer:
                    self.assertEqual(importer.image_width, value)
        for value in (-1, True, False, '750', 750.0, None):
            with self.subTest(value=value), \
                    patch.dict(MOCK_CFG['import_config'], image_width=value), \
                    patch('md_import.requests.Session') as session, \
                    patch('md_import.os.makedirs') as makedirs:
                with self.assertRaisesRegex(ValueError, 'image_width'):
                    MarkdownImporter(space_key='TEST')
                session.assert_not_called()
                makedirs.assert_not_called()

    def test_image_width_applies_to_markdown_and_html_images(self):
        image = Path(self.tmp.name) / 'figure.png'
        Image.new('RGB', (482, 71)).save(image)
        original = image.read_bytes()
        md_path = str(Path(self.tmp.name) / 'page.md')
        for width in (750, 1000):
            self.importer.image_width = width
            for source in ('![figure](figure.png)',
                           '<img src="figure.png" />'):
                with self.subTest(width=width, source=source), \
                        patch.object(self.importer, '_upload_attachment',
                                     return_value='/attachment') as upload:
                    storage = self.importer._convert_md_to_storage(source)
                    result = self.importer._convert_md_links(storage, md_path, '123')
                    self.assertIn(f'ac:width="{width}"', result)
                    self.assertNotIn('ac:height=', result)
                    self.assertIn('ri:filename="figure.png"', result)
                    upload.assert_called_once_with('123', str(image))
        self.assertEqual(image.read_bytes(), original)

    def test_image_width_preserves_explicit_source_dimensions(self):
        image = Path(self.tmp.name) / 'figure.png'
        Image.new('RGB', (16, 16)).save(image)
        md_path = str(Path(self.tmp.name) / 'page.md')
        cases = (
            ('![figure](figure.png{width=320 height=160})', '320', '160'),
            ('<img src="figure.png" width="320" height="160" />', '320', '160'),
            ('<img width="320" src="figure.png" />', '320', None),
            ('<img src="figure.png" height="160" />', None, '160'),
            ('![figure](figure.png{height=160})', None, '160'),
            ('<img src="figure.png" style="width: 320px; height: 160px;" />',
             '320', '160'),
            ('<img src="figure.png" width="320" style="width: 640px" />',
             '320', None),
        )
        for source, width, height in cases:
            with self.subTest(source=source), \
                    patch.object(self.importer, '_upload_attachment',
                                 return_value='/attachment'):
                storage = self.importer._convert_md_to_storage(source)
                result = self.importer._convert_md_links(storage, md_path, '123')
                for key, value in (('width', width), ('height', height)):
                    if value is None:
                        self.assertNotIn(f'ac:{key}=', result)
                    else:
                        self.assertEqual(result.count(f'ac:{key}="{value}"'), 1)
                self.assertNotIn('ac:width="750"', result)

    def test_image_width_zero_disables_only_default_width(self):
        self.importer.image_width = 0
        image = Path(self.tmp.name) / 'figure.png'
        image.write_bytes(b'original')
        md_path = str(Path(self.tmp.name) / 'page.md')
        with patch.object(self.importer, '_upload_attachment', return_value='/attachment'), \
                patch('md_import.Image.open') as open_image:
            result = self.importer._convert_md_links(
                '<img src="figure.png" />', md_path, '123')
            self.assertNotIn('ac:width=', result)
            result = self.importer._convert_md_links(
                '<img src="figure.png" width="320" />', md_path, '123')
            self.assertIn('ac:width="320"', result)
            open_image.assert_not_called()

    def test_small_image_threshold_configuration_and_validation(self):
        self.assertEqual(self.importer.image_small_width_threshold, 200)
        for value in (0, 200, 500):
            with self.subTest(value=value), \
                    patch.dict(MOCK_CFG['import_config'], image_small_width_threshold=value):
                with MarkdownImporter(space_key='TEST') as importer:
                    self.assertEqual(importer.image_small_width_threshold, value)
        for value in (-1, True, False, '200', 200.0, None):
            with self.subTest(value=value), \
                    patch.dict(MOCK_CFG['import_config'], image_small_width_threshold=value), \
                    patch('md_import.requests.Session') as session, \
                    patch('md_import.os.makedirs') as makedirs:
                with self.assertRaisesRegex(ValueError, 'image_small_width_threshold'):
                    MarkdownImporter(space_key='TEST')
                session.assert_not_called()
                makedirs.assert_not_called()

    def test_small_image_threshold_uses_strict_original_width(self):
        md_path = str(Path(self.tmp.name) / 'page.md')
        # 高度和面积不参与判断；等于阈值时仍用统一宽度。
        for size in ((5, 3), (16, 16), (199, 800), (200, 16), (201, 16), (482, 71)):
            for extension in ('png', 'jpg', 'gif', 'webp'):
                image = Path(self.tmp.name) / f'figure.{extension}'
                Image.new('RGB', size).save(image)
                original = image.read_bytes()
                for source in (f'![figure]({image.name})', f'<img src="{image.name}" />'):
                    with self.subTest(size=size, extension=extension, source=source), \
                            patch.object(self.importer, '_upload_attachment',
                                         return_value='/attachment') as upload:
                        storage = self.importer._convert_md_to_storage(source)
                        result = self.importer._convert_md_links(storage, md_path, '123')
                        expected = size[0] if size[0] < 200 else 750
                        self.assertIn(f'ac:width="{expected}"', result)
                        self.assertNotIn('ac:height=', result)
                        upload.assert_called_once_with('123', str(image))
                        self.assertEqual(image.read_bytes(), original)

    def test_small_image_threshold_is_independent_of_default_width(self):
        image = Path(self.tmp.name) / 'figure.png'
        Image.new('RGB', (250, 20)).save(image)
        self.importer.image_width = 1000
        md_path = str(Path(self.tmp.name) / 'page.md')
        for threshold, expected in ((200, 1000), (300, 250)):
            self.importer.image_small_width_threshold = threshold
            with self.subTest(threshold=threshold), \
                    patch.object(self.importer, '_upload_attachment', return_value='/attachment'):
                result = self.importer._convert_md_links('<img src="figure.png" />', md_path, '123')
                self.assertIn(f'ac:width="{expected}"', result)

    def test_small_image_threshold_zero_restores_uniform_width(self):
        image = Path(self.tmp.name) / 'figure.png'
        Image.new('RGB', (16, 16)).save(image)
        self.importer.image_small_width_threshold = 0
        with patch.object(self.importer, '_upload_attachment', return_value='/attachment'), \
                patch('md_import.Image.open') as open_image:
            result = self.importer._convert_md_links(
                '<img src="figure.png" />', str(image.parent / 'page.md'), '123')
            self.assertIn('ac:width="750"', result)
            open_image.assert_not_called()

    def test_small_image_unknown_dimensions_warn_and_use_default_width(self):
        image = Path(self.tmp.name) / 'figure.svg'
        image.write_text('<svg xmlns="http://www.w3.org/2000/svg"/>', encoding='utf-8')
        with patch.object(self.importer, '_upload_attachment', return_value='/attachment') as upload, \
                patch('builtins.print') as output:
            result = self.importer._convert_md_links(
                '<img src="figure.svg" />', str(image.parent / 'page.md'), '123')
            self.assertIn('ac:width="750"', result)
            output.assert_called_once()
            self.assertIn('无法读取图片原始宽度', output.call_args.args[0])
            upload.assert_called_once_with('123', str(image))

    def test_image_width_leaves_external_images_code_and_macros_unchanged(self):
        source = ('<img src="https://example.invalid/figure.png" />'
                  '<img src="data:image/png;base64,AAAA" />'
                  '<code>![figure](figure.png)</code>'
                  '<ac:structured-macro ac:name="code">'
                  '<ac:plain-text-body><![CDATA[![figure](figure.png)]]>'
                  '</ac:plain-text-body></ac:structured-macro>')
        with patch.object(self.importer, '_upload_attachment') as upload, \
                patch('md_import.Image.open') as open_image:
            result = self.importer._convert_md_links(source, 'page.md', '123')
            self.assertEqual(result, source)
            upload.assert_not_called()
            open_image.assert_not_called()

    def test_md_links_ignores_macro_cdata(self):
        # mathblock 宏 CDATA 内 LaTeX \right](0) 不应被图片正则误判（历史 bug：
        # <![CDATA[ 前缀含字面 ![，与 ]( 配对把 0 当图片路径）
        html = ('<p>text</p>'
                '<ac:structured-macro ac:name="mathblock" ac:schema-version="1">'
                '<ac:parameter ac:name="alignment">left</ac:parameter>'
                '<ac:plain-text-body><![CDATA[{\\displaystyle \\mu _{n}=(-1)^{n}'
                '\\operatorname {E} \\left[e^{-sX}\\right](0).}]]></ac:plain-text-body>'
                '</ac:structured-macro>')
        result = self.importer._convert_md_links(html, 'dummy.md', '999')
        self.assertEqual(self.importer.failed_images, [])  # 不再误报
        self.assertIn('\\right](0).', result)            # CDATA 内容原样保留
        # 正常图片链接仍应被识别并记入失败报告
        html2 = '<p>![pic](missing.png)</p>'
        self.importer._convert_md_links(html2, 'dummy.md', '999')
        self.assertEqual(len(self.importer.failed_images), 1)

    def test_upload_attachment_updates_existing(self):
        # 同名附件已存在（页面更新场景）：POST 创建 400 → GET 查到 id → POST /data 更新
        from types import SimpleNamespace

        def make_resp(status, json_data=None, text=""):
            resp = SimpleNamespace(status_code=status, text=text)
            if json_data is not None:
                resp.json = lambda: json_data
            def _raise():
                if status >= 400:
                    raise Exception(f"HTTP {status}")
            resp.raise_for_status = _raise
            return resp

        page_id = '123'
        file_path = os.path.join(tempfile.gettempdir(), 'existing.png')
        with open(file_path, 'wb') as f:
            f.write(b'x')

        create_resp = make_resp(400, text='Cannot add a new attachment with same file name')
        lookup_resp = make_resp(200, json_data={'results': [{'id': '999'}]})
        update_resp = make_resp(200)

        # request_with_retry 内部走 session.request(method, url, ...)
        with mock.patch.object(self.importer.session, 'request',
                               side_effect=[create_resp, lookup_resp, update_resp]) as mreq:
            result = self.importer._upload_attachment(page_id, file_path)
        self.assertEqual(result, f'/download/attachments/{page_id}/existing.png')
        self.assertEqual(mreq.call_args_list[0][0][0], 'POST')
        self.assertIn('/child/attachment', mreq.call_args_list[0][0][1])          # 创建端点
        self.assertNotIn('/data', mreq.call_args_list[0][0][1])
        self.assertEqual(mreq.call_args_list[1][0][0], 'GET')                     # 查附件 id
        self.assertEqual(mreq.call_args_list[2][0][0], 'POST')
        self.assertIn('/child/attachment/999/data', mreq.call_args_list[2][0][1])  # 更新端点
        os.unlink(file_path)


    def test_find_page_memory_match(self):
        records = [
            {'id': '1', 'title': 'Foo Page', 'version': 3, 'parent_id': None},
            {'id': '2', 'title': 'Other', 'version': 5, 'parent_id': None},
        ]
        with patch('md_import.collect_space_page_records', return_value=records):
            state, pid, ver = self.importer._find_page_by_title('Foo Page')
            self.assertEqual((state, pid, ver), ('FOUND', '1', 3))
            # 大小写不敏感兜底
            state, pid, ver = self.importer._find_page_by_title('FOO PAGE')
            self.assertEqual((state, pid, ver), ('FOUND', '1', 3))
            state, pid, ver = self.importer._find_page_by_title('Bar')
            self.assertEqual((state, pid, ver), ('NOT_FOUND', None, None))

    def test_update_page_409_retries_once(self):
        self.importer.force = True
        source = dict(test_regressions.page_fixture(6, title='T'), page_id='123')
        latest = dict(source, version=7)
        after = dict(source, version=8, storage='<p>x</p>')
        responses = [
            FakeResponse(409, text='version conflict'),
            FakeResponse(200, json_data={'id': '123', 'version': {'number': 8}}),
        ]
        with patch.object(self.importer.session, 'request', side_effect=responses) as req, \
             patch('md_import.fetch_page', return_value=source), \
             patch('common.fetch_page', side_effect=[source, latest, latest, after]):
            pid, ver = self.importer._update_page('123', 'T', '<p>x</p>', 6)
        self.assertEqual((pid, ver), ('123', 8))
        self.assertEqual(req.call_count, 2)
        last_payload = req.call_args_list[1].kwargs['json']
        self.assertEqual(last_payload['version']['number'], 8)

    def test_import_markdown_version_flow(self):
        # 已有页面 v3 + 含图片 → 步骤6 更新 v4，步骤7 图片后更新 v5（不再硬编码 version=2）
        with tempfile.NamedTemporaryFile('w', suffix='.md', delete=False,
                                         encoding='utf-8') as f:
            f.write('# Hello\n\nplain text')
            md_path = f.name
        try:
            importer = self.importer
            with patch.object(importer, '_find_page_by_title',
                              return_value=('FOUND', '123', 3)):
                calls = []
                def fake_update(page_id, title, content, version):
                    calls.append(version)
                    return page_id, version + 1
                with patch.object(importer, '_update_page', side_effect=fake_update), \
                     patch.object(importer, '_convert_md_links',
                                  side_effect=lambda html, path, pid: html + '<ac:image/>'):
                    page_id = importer.import_markdown(md_path)
            self.assertEqual(page_id, '123')
            self.assertEqual(calls, [3, 4])
        finally:
            os.unlink(md_path)

    def test_default_parent_id_from_config(self):
        # 配置 default_parent_id：新建页面时挂到该父级下
        cfg = dict(MOCK_CFG)
        cfg['import_config'] = dict(MOCK_CFG['import_config'], default_parent_id='777')
        with tempfile.NamedTemporaryFile('w', suffix='.md', delete=False,
                                         encoding='utf-8') as f:
            f.write('# Hello\n\nplain text')
            md_path = f.name
        try:
            with patch('md_import.load_config', return_value=cfg):
                importer = MarkdownImporter(space_key='TEST')
            self.assertEqual(importer.default_parent_id, '777')
            with patch.object(importer, '_find_page_by_title',
                              return_value=('NOT_FOUND', None, None)), \
                 patch.object(importer, '_create_page', return_value=('999', 1)) as cp:
                page_id = importer.import_markdown(md_path)
            self.assertEqual(page_id, '999')
            self.assertEqual(cp.call_args[0][2], '777')  # parent_id 传给 _create_page
        finally:
            os.unlink(md_path)

    def test_default_page_name_from_config(self):
        # 配置 default_page_name：标题用它，而非 md 文件名
        cfg = dict(MOCK_CFG)
        cfg['import_config'] = dict(MOCK_CFG['import_config'], default_page_name='Config Title')
        with tempfile.NamedTemporaryFile('w', suffix='.md', delete=False,
                                         encoding='utf-8') as f:
            f.write('# Hello\n\nplain text')
            md_path = f.name
        try:
            with patch('md_import.load_config', return_value=cfg):
                importer = MarkdownImporter(space_key='TEST')
            self.assertEqual(importer.default_page_name, 'Config Title')
            with patch.object(importer, '_find_page_by_title',
                              return_value=('NOT_FOUND', None, None)), \
                 patch.object(importer, '_create_page', return_value=('999', 1)) as cp:
                importer.import_markdown(md_path)
            self.assertEqual(cp.call_args[0][0], 'Config Title')  # title 用配置值
        finally:
            os.unlink(md_path)

    def test_cli_args_override_config(self):
        # CLI 参数（--parent-id/--page-name）优先于配置默认值
        cfg = dict(MOCK_CFG)
        cfg['import_config'] = dict(MOCK_CFG['import_config'],
                                    default_parent_id='777', default_page_name='Config Title')
        with tempfile.NamedTemporaryFile('w', suffix='.md', delete=False,
                                         encoding='utf-8') as f:
            f.write('# Hello\n\nplain text')
            md_path = f.name
        try:
            with patch('md_import.load_config', return_value=cfg):
                importer = MarkdownImporter(space_key='TEST')
            with patch.object(importer, '_find_page_by_title',
                              return_value=('NOT_FOUND', None, None)), \
                 patch.object(importer, '_create_page', return_value=('999', 1)) as cp:
                importer.import_markdown(md_path, parent_id='888', page_name='CLI Title')
            self.assertEqual(cp.call_args[0][0], 'CLI Title')  # 标题被 CLI 覆盖
            self.assertEqual(cp.call_args[0][2], '888')        # 父级被 CLI 覆盖
        finally:
            os.unlink(md_path)

    # ---- --dir 树导入 ----

    def _tree_cfg(self, **kw):
        cfg = dict(MOCK_CFG)
        ic = dict(MOCK_CFG['import_config'], tree_import=True, fix_hierarchy='confirm')
        ic.update(kw)
        cfg['import_config'] = ic
        return cfg

    def _preflight_cfg(self, tree_import=False, **kw):
        cfg = dict(MOCK_CFG)
        ic = dict(MOCK_CFG['import_config'], preflight_review=True,
                  tree_import=tree_import, fix_hierarchy='off')
        ic.update(kw)
        cfg['import_config'] = ic
        return cfg

    def test_clean_single_upload_uses_original_without_repair_copy(self):
        with tempfile.TemporaryDirectory() as td:
            source = Path(td) / 'Page.md'
            source.write_text('# Page\n\nplain\n', encoding='utf-8')
            with patch('md_import.load_config',
                       return_value=self._preflight_cfg()):
                importer = MarkdownImporter(space_key='TEST')
            with patch.object(importer, '_find_page_by_title',
                              return_value=('NOT_FOUND', None, None)), \
                 patch.object(importer, '_create_page',
                              return_value=('9', 1)) as create, \
                 patch.object(importer, '_convert_md_links',
                              side_effect=lambda html, path, page_id: html):
                self.assertEqual(importer.import_markdown(source), '9')
            self.assertFalse((Path(td) / 'Page__修复.md').exists())
            self.assertEqual(create.call_args.args[0], 'Page')

    def test_fixable_single_upload_uses_repair_copy_and_keeps_title(self):
        with tempfile.TemporaryDirectory() as td:
            source = Path(td) / 'Page.md'
            original = '| x |\n| --- |\n| $ x $ |\n'
            source.write_text(original, encoding='utf-8')
            with patch('md_import.load_config',
                       return_value=self._preflight_cfg()):
                importer = MarkdownImporter(space_key='TEST')
            with patch.object(importer, '_find_page_by_title',
                              return_value=('NOT_FOUND', None, None)), \
                 patch.object(importer, '_create_page',
                              return_value=('9', 1)) as create, \
                 patch.object(importer, '_convert_md_links',
                              side_effect=lambda html, path, page_id: html):
                self.assertEqual(importer.import_markdown(source), '9')
            repair = Path(td) / 'Page__修复.md'
            self.assertTrue(repair.is_file())
            self.assertEqual(source.read_text(encoding='utf-8'), original)
            self.assertIn('$x$', repair.read_text(encoding='utf-8'))
            self.assertEqual(create.call_args.args[0], 'Page')
            self.assertTrue(importer._repair_state_path(repair).is_file())

    def test_tree_problem_copies_entire_root_before_any_remote_query(self):
        with tempfile.TemporaryDirectory() as td:
            parent = Path(td)
            source = parent / 'Course'
            source.mkdir()
            (source / 'Course.md').write_text(
                'broken $ x + y\n', encoding='utf-8')
            assets = source / 'Course.assets'
            assets.mkdir()
            (assets / 'image.bin').write_bytes(b'attachment')
            child = source / 'Child'
            child.mkdir()
            (child / 'Child.md').write_text('plain\n', encoding='utf-8')
            with patch('md_import.load_config',
                       return_value=self._preflight_cfg(tree_import=True)):
                importer = MarkdownImporter(space_key='TEST')
            with patch.object(importer, '_ensure_page_index') as index:
                self.assertFalse(importer.import_tree(source, yes=True))
            index.assert_not_called()
            repair = parent / 'Course__修复'
            self.assertEqual((repair / 'Course.md').read_text(encoding='utf-8'),
                             'broken $ x + y\n')
            self.assertEqual((repair / 'Child' / 'Child.md').read_text(
                encoding='utf-8'), 'plain\n')
            self.assertEqual((repair / 'Course.assets' / 'image.bin').read_bytes(),
                             b'attachment')

    def test_repair_resume_reviews_problem_files_before_full_tree(self):
        with tempfile.TemporaryDirectory() as td:
            parent = Path(td)
            source = parent / 'Course'
            source.mkdir()
            (source / 'Course.md').write_text(
                'broken $ x + y\n', encoding='utf-8')
            cfg = self._preflight_cfg(tree_import=True)
            with patch('md_import.load_config', return_value=cfg):
                first = MarkdownImporter(space_key='TEST')
            self.assertFalse(first.import_tree(source, yes=True))
            repair = parent / 'Course__修复'
            (repair / 'Course.md').write_text('# fixed\n', encoding='utf-8')

            with patch('md_import.load_config', return_value=cfg):
                second = MarkdownImporter(space_key='TEST')
            phases = []
            original_audit = second._audit_markdown_paths

            def record(paths, phase):
                phases.append(phase)
                return original_audit(paths, phase)

            def index():
                second._page_records = []
                return []

            with patch.object(second, '_audit_markdown_paths',
                              side_effect=record), \
                 patch.object(second, '_ensure_page_index', side_effect=index), \
                 patch.object(second, '_build_plan',
                              wraps=second._build_plan) as build:
                self.assertTrue(second.import_tree(repair, plan_only=True))
            self.assertEqual(phases[:2], ['problem-files', 'full-repair'])
            self.assertEqual(build.call_args.args[0]['name'], 'Course')

    def test_existing_repair_copy_asks_for_alternative_name(self):
        with tempfile.TemporaryDirectory() as td:
            source = Path(td) / 'Course'
            source.mkdir()
            (Path(td) / 'Course__修复').mkdir()
            with patch('builtins.input',
                       side_effect=['n', 'Course__修复_另一个']):
                chosen = self.importer._choose_repair_path(source)
            self.assertEqual(chosen, Path(td) / 'Course__修复_另一个')

    def test_repair_state_problem_path_cannot_escape_copy(self):
        with tempfile.TemporaryDirectory() as td:
            repair = Path(td) / 'Course__修复'
            repair.mkdir()
            outside = Path(td) / 'outside.md'
            outside.write_text('plain\n', encoding='utf-8')
            results, clean = self.importer._review_problem_files(
                repair, ['../outside.md'])
            self.assertEqual(results, {})
            self.assertFalse(clean)

    def test_tree_change_after_final_review_blocks_remote_write(self):
        with tempfile.TemporaryDirectory() as td:
            source = Path(td) / 'Course'
            source.mkdir()
            md = source / 'Course.md'
            md.write_text('# clean\n', encoding='utf-8')
            with patch('md_import.load_config',
                       return_value=self._preflight_cfg(tree_import=True)):
                importer = MarkdownImporter(space_key='TEST')

            def index_and_mutate():
                importer._page_records = []
                md.write_text('# changed after review\n', encoding='utf-8')
                return []

            with patch.object(importer, '_ensure_page_index',
                              side_effect=index_and_mutate), \
                 patch.object(importer, '_create_page') as create:
                self.assertFalse(importer.import_tree(source, yes=True))
            create.assert_not_called()

    def test_tree_import_disabled(self):
        # tree_import 未开启：--dir 直接报错
        importer = MarkdownImporter(space_key='TEST')  # MOCK_CFG 无 tree_import → False
        self.assertFalse(importer.tree_import)
        with self.assertRaises(SystemExit):
            importer.import_tree('C:/fake')

    def test_scan_tree_builds_hierarchy(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / 'Parent.md').write_text('# p', encoding='utf-8')
            child = root / 'Child'
            child.mkdir()
            (child / 'Child.md').write_text('# c', encoding='utf-8')
            (child / 'Child.assets').mkdir()
            importer = MarkdownImporter(space_key='TEST')
            tree = importer._scan_tree(td)
            self.assertIsNotNone(tree['md_path'])       # 根取同名 md
            self.assertEqual(len(tree['children']), 1)
            c = tree['children'][0]
            self.assertEqual(c['name'], 'Child')
            self.assertEqual(c['md_path'].name, 'Child.md')
            self.assertEqual(c['children'], [])          # .assets 不算节点

    def test_scan_tree_skips_multiple_md(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / 'A.md').write_text('a', encoding='utf-8')
            (root / 'B.md').write_text('b', encoding='utf-8')
            importer = MarkdownImporter(space_key='TEST')
            tree = importer._scan_tree(td)
            self.assertIsNone(tree['md_path'])           # 多个 md 无法确定内容
            self.assertEqual(tree['children'], [])

    def test_materialized_root_without_same_name_is_synthetic_and_keeps_files(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / 'ROS2'
            root.mkdir()
            intro = root / '课程简介.md'
            intro.write_text('# intro', encoding='utf-8')
            chapter = root / '第1章'
            chapter.mkdir()
            (chapter / '第1章.md').write_text('# chapter', encoding='utf-8')
            with patch('md_import.load_config', return_value=self._tree_cfg(
                    materialize_root_page=True)):
                importer = MarkdownImporter(space_key='TEST')
            tree = importer._scan_tree(root)
            self.assertEqual(tree['name'], 'ROS2')
            self.assertTrue(tree['synthetic'])
            self.assertIsNone(tree['md_path'])
            self.assertEqual([child['name'] for child in tree['children']],
                             ['课程简介', '第1章'])
            self.assertEqual(tree['children'][0]['md_path'], intro)
            self.assertFalse((root / 'ROS2.md').exists())

    def test_materialized_root_uses_same_name_and_keeps_other_md_as_child(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / 'Course'
            root.mkdir()
            same = root / 'Course.md'
            same.write_text('# root', encoding='utf-8')
            extra = root / 'Intro.md'
            extra.write_text('# intro', encoding='utf-8')
            with patch('md_import.load_config', return_value=self._tree_cfg(
                    materialize_root_page=True)):
                importer = MarkdownImporter(space_key='TEST')
            tree = importer._scan_tree(root)
            self.assertFalse(tree['synthetic'])
            self.assertEqual(tree['md_path'], same)
            self.assertEqual(len(tree['children']), 1)
            self.assertEqual(tree['children'][0]['name'], 'Intro')
            self.assertEqual(tree['children'][0]['md_path'], extra)

    def test_materialized_synthetic_root_creates_empty_page_before_child(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / 'Course'
            root.mkdir()
            (root / 'Intro.md').write_text('# intro', encoding='utf-8')
            with patch('md_import.load_config', return_value=self._tree_cfg(
                    materialize_root_page=True)):
                importer = MarkdownImporter(space_key='TEST')
            importer._page_records = []
            with patch.object(importer, '_create_page',
                              side_effect=[('100', 1), ('101', 1)]) as create, \
                 patch.object(importer, '_convert_md_links',
                              side_effect=lambda html, path, page_id: html):
                self.assertTrue(importer.import_tree(root, yes=True))
            self.assertEqual(create.call_args_list[0].args,
                             ('Course', '<p></p>', None))
            self.assertEqual(create.call_args_list[1].args[0], 'Intro')
            self.assertEqual(create.call_args_list[1].args[2], '100')

    def test_existing_synthetic_root_is_reused_without_erasing_content(self):
        importer = MarkdownImporter(space_key='TEST', fix_hierarchy='off')
        importer._page_records = [
            {'id': '10', 'title': 'Course', 'version': 3, 'parent_id': '77'}]
        node = {'name': 'Course', 'md_path': None, 'synthetic': True,
                'children': []}
        with patch('md_import.fetch_page', side_effect=lambda _s, _b, pid:
                   self._page_snapshot(importer, pid)), \
             patch.object(importer, '_update_page') as update, \
             patch.object(importer, '_create_page') as create:
            plan = importer._build_plan(node, target_parent_id='99')
            self.assertEqual(plan['status'], 'keep')
            result = importer._execute_plan(plan)
        self.assertEqual(result['status'], 'keep')
        update.assert_not_called()
        create.assert_not_called()

    def test_moving_synthetic_root_preserves_existing_storage(self):
        importer = MarkdownImporter(space_key='TEST', fix_hierarchy='confirm')
        importer._page_records = [
            {'id': '10', 'title': 'Course', 'version': 3, 'parent_id': '77'}]
        node = {'name': 'Course', 'md_path': None, 'synthetic': True,
                'children': []}
        with patch('md_import.fetch_page', side_effect=lambda _s, _b, pid:
                   self._page_snapshot(importer, pid)):
            plan = importer._build_plan(node, target_parent_id='99')
        self.assertEqual(plan['status'], 'move')
        current = {
            'page_id': '10', 'title': 'Course', 'version': 3,
            'space_key': 'TEST', 'storage': '<p>user content</p>',
            'parent_id': '77',
        }
        with patch('md_import.fetch_page', return_value=current), \
             patch.object(importer, '_update_page', return_value=('10', 4)) as update:
            result = importer._execute_plan(plan)
        self.assertEqual(result['status'], 'move')
        update.assert_called_once_with(
            '10', 'Course', '<p>user content</p>', 3, ancestors='99', source=plan['source'])

    def test_build_plan_statuses(self):
        importer = MarkdownImporter(space_key='TEST', fix_hierarchy='confirm')
        node = {'name': 'Parent', 'md_path': 'P.md',
                'children': [{'name': 'Child', 'md_path': 'C.md', 'children': []}]}
        importer._page_records = [
            {'id': '11', 'title': 'Parent', 'version': 3, 'parent_id': None},
            {'id': '22', 'title': 'Child', 'version': 3, 'parent_id': '99'},
        ]
        with patch('md_import.fetch_page', side_effect=lambda _s, _b, pid:
                   self._page_snapshot(importer, pid)):
            plan = importer._build_plan(node)
        self.assertEqual(plan['status'], 'update')                    # Parent 命中且在根
        self.assertEqual(plan['children'][0]['status'], 'move')        # Child 命中但父级不符

    def test_execute_plan_new_passes_parent_id(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / 'Parent.md').write_text('# p', encoding='utf-8')
            child = root / 'Child'
            child.mkdir()
            (child / 'Child.md').write_text('# c', encoding='utf-8')
            importer = None
            with patch('md_import.load_config', return_value=self._tree_cfg()):
                importer = MarkdownImporter(space_key='TEST', fix_hierarchy='confirm')
            importer._page_records = []
            with patch.object(importer, '_create_page',
                              side_effect=lambda t, c, pid: (str(len(importer._title_id_map) + 100), 1)) as cp, \
                 patch.object(importer, '_convert_md_links', side_effect=lambda h, p, pid: h):
                importer.import_tree(td, yes=True)
            # 父先建（parent_id=None），子后建（parent_id=父 id）
            self.assertEqual(cp.call_args_list[0][0][2], None)
            self.assertEqual(cp.call_args_list[1][0][2], '100')

    def test_fix_hierarchy_off_no_ancestors(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / 'Parent.md').write_text('# p', encoding='utf-8')
            with patch('md_import.load_config', return_value=self._tree_cfg()):
                importer = MarkdownImporter(space_key='TEST', fix_hierarchy='off')
            importer._page_records = [
                {'id': '11', 'title': root.name, 'version': 3, 'parent_id': '99'}]
            with patch('md_import.fetch_page', side_effect=lambda _s, _b, pid:
                       self._page_snapshot(importer, pid)), \
                 patch.object(importer, '_update_page', side_effect=lambda *a, **k: ('11', 4)) as up, \
                 patch.object(importer, '_convert_md_links', side_effect=lambda h, p, pid: h):
                importer.import_tree(td, yes=True)
            self.assertNotIn('ancestors', up.call_args.kwargs)   # off：不移动

    def test_execute_plan_move_applies_ancestors(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            parent_dir = root / 'Parent'
            parent_dir.mkdir()
            (parent_dir / 'Parent.md').write_text('# p', encoding='utf-8')
            child = parent_dir / 'Child'
            child.mkdir()
            (child / 'Child.md').write_text('# c', encoding='utf-8')
            with patch('md_import.load_config', return_value=self._tree_cfg()):
                importer = MarkdownImporter(space_key='TEST', fix_hierarchy='confirm')
            importer._page_records = [
                {'id': '111', 'title': 'Parent', 'version': 3, 'parent_id': None},
                {'id': '222', 'title': 'Child', 'version': 3, 'parent_id': '999'},
            ]
            with patch('md_import.fetch_page', side_effect=lambda _s, _b, pid:
                       self._page_snapshot(importer, pid)), \
                 patch.object(importer, '_update_page',
                              side_effect=lambda *a, **k: (a[0], a[3] + 1)) as up, \
                 patch.object(importer, '_convert_md_links', side_effect=lambda h, p, pid: h):
                importer.import_tree(str(parent_dir), yes=True)
            move_call = up.call_args_list[1]                       # 子页面移动
            self.assertEqual(move_call.kwargs.get('ancestors'), '111')  # 用父页面 id

    def test_fix_hierarchy_confirm_prompts_and_cancel(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / 'Parent.md').write_text('# p', encoding='utf-8')
            with patch('md_import.load_config', return_value=self._tree_cfg()):
                importer = MarkdownImporter(space_key='TEST', fix_hierarchy='confirm')
            importer._page_records = [
                {'id': '11', 'title': root.name, 'version': 3, 'parent_id': '99'}]
            with patch('md_import.fetch_page', side_effect=lambda _s, _b, pid:
                       self._page_snapshot(importer, pid)), \
                 patch.object(importer, '_update_page', side_effect=lambda *a, **k: ('11', 4)) as up, \
                 patch.object(importer, '_convert_md_links', side_effect=lambda h, p, pid: h):
                with patch('builtins.input', return_value='n') as inp:
                    importer.import_tree(td)
            inp.assert_called_once()     # confirm + move 触发确认
            up.assert_not_called()       # 取消后不执行写操作

    def test_plan_only_no_write(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / 'Parent.md').write_text('# p', encoding='utf-8')
            with patch('md_import.load_config', return_value=self._tree_cfg()):
                importer = MarkdownImporter(space_key='TEST')
            importer._page_records = []
            with patch.object(importer, '_create_page') as cp, \
                 patch.object(importer, '_update_page') as up:
                importer.import_tree(td, plan_only=True)
            cp.assert_not_called()
            up.assert_not_called()

    def test_toc_added_when_headings_meet_threshold(self):
        cfg = dict(MOCK_CFG)
        cfg['import_config'] = dict(MOCK_CFG['import_config'],
                                    toc_enabled=True, toc_min_headings=4)
        with patch('md_import.load_config', return_value=cfg):
            importer = MarkdownImporter(space_key='TEST')
        md = '# Title\n\n## A\n\n## B\n\n## C\n\n## D\n\n## E\n'
        html = importer._convert_md_to_storage(md)
        self.assertIn('<ac:structured-macro ac:name="easy-heading-free"', html)
        self.assertTrue(html.startswith('<ac:structured-macro'))

    def test_native_toc_target_applies_to_marker_and_auto_insert(self):
        cfg = dict(MOCK_CFG)
        cfg['common_config'] = dict(
            MOCK_CFG['common_config'], toc_target_macro='toc')
        cfg['import_config'] = dict(
            MOCK_CFG['import_config'], toc_enabled=True, toc_min_headings=4)
        with patch('md_import.load_config', return_value=cfg):
            importer = MarkdownImporter(space_key='TEST')
        marker = importer._convert_md_to_storage('[toc]\n\n## A\n')
        automatic = importer._convert_md_to_storage(
            '## A\n\n## B\n\n## C\n\n## D\n')
        self.assertEqual(marker.count('ac:name="toc"'), 1)
        self.assertNotIn('easy-heading-free', marker)
        self.assertEqual(automatic.count('ac:name="toc"'), 1)

    def test_existing_easy_heading_prevents_duplicate_auto_toc(self):
        html = ('<ac:structured-macro ac:name="easy-heading-free" '
                'ac:schema-version="1"></ac:structured-macro>'
                '<h2>A</h2><h2>B</h2><h2>C</h2><h2>D</h2>')
        self.assertEqual(self.importer._maybe_add_toc(html), html)

    def test_toc_heading_math_stays_literal_while_body_uses_macro(self):
        cfg = dict(MOCK_CFG)
        cfg['import_config'] = dict(MOCK_CFG['import_config'],
                                    toc_enabled=True, toc_min_headings=4)
        with patch('md_import.load_config', return_value=cfg):
            importer = MarkdownImporter(space_key='TEST')
        md = ('# Title\n\n## Step $0<x<\\pi$\n\n## B\n\n## C\n\n'
              '## D\n\nBody $0<x<\\pi$.\n')
        html = importer._convert_md_to_storage(md)
        heading = re.search(r'<h2>Step (.*?)</h2>', html).group(1)
        body = re.search(r'<p>Body (.*?)\.</p>', html).group(1)
        self.assertEqual(heading, '$0&lt;x&lt;\\pi$')
        self.assertNotIn('mathinline', heading)
        self.assertIn('ac:name="mathinline"', body)
        self.assertEqual(html.count('ac:name="easy-heading-free"'), 1)

    def test_heading_mathinline_mode_converts_heading_and_body(self):
        cfg = dict(MOCK_CFG)
        cfg['common_config'] = dict(MOCK_CFG['common_config'],
                                    heading_math_mode='mathinline')
        with patch('md_import.load_config', return_value=cfg):
            importer = MarkdownImporter(space_key='TEST')
        html = importer._convert_md_to_storage(
            '# Title\n\n## Step $0<x<\\pi$\n\nBody $y$.\n')
        heading = re.search(r'<h2>.*?</h2>', html).group(0)
        self.assertIn('ac:name="mathinline"', heading)
        self.assertIn('0&lt;x&lt;\\pi', heading)
        self.assertEqual(html.count('ac:name="mathinline"'), 2)

    def test_table_symmetric_spaced_math_uses_macro(self):
        md = ('| 方程 | 注释 |\n| --- | --- |\n'
              '| $ \\boldsymbol{P}_{n,n} $ | 协方差 |\n')
        html = self.importer._convert_md_to_storage(md)
        cell = re.search(r'<td>(.*?)</td>', html, re.DOTALL).group(1)
        self.assertIn('ac:name="mathinline"', cell)
        self.assertIn('\\boldsymbol{P}_{n,n}', cell)
        self.assertNotIn('$ ', cell)

    def test_nested_dollars_inside_block_are_not_converted_to_inline_macro(self):
        md = '$$\\colorbox{yellow}{$22.25$}$$\n'
        html = self.importer._convert_md_to_storage(md)
        self.assertEqual(html.count('ac:name="mathblock"'), 1)
        self.assertEqual(html.count('ac:name="mathinline"'), 0)
        self.assertIn(r'\colorbox{yellow}{$22.25$}', html)

    def test_markdown_line_break_is_confluence_xhtml_self_closing(self):
        html = self.importer._convert_md_to_storage('first<br>second\n')
        self.assertIn('<br/>', html)
        self.assertNotRegex(html, r'<br\s*>')

    def test_invalid_heading_math_mode_is_rejected_by_importer(self):
        cfg = dict(MOCK_CFG)
        cfg['common_config'] = dict(MOCK_CFG['common_config'],
                                    heading_math_mode='unknown')
        with patch('md_import.load_config', return_value=cfg):
            with self.assertRaisesRegex(ValueError, 'heading_math_mode'):
                MarkdownImporter(space_key='TEST')

    def test_invalid_common_toc_target_is_rejected_by_importer(self):
        cfg = dict(MOCK_CFG)
        cfg['common_config'] = dict(MOCK_CFG['common_config'],
                                    toc_target_macro='unknown')
        with patch('md_import.load_config', return_value=cfg):
            with self.assertRaisesRegex(ValueError, 'toc_target_macro'):
                MarkdownImporter(space_key='TEST')

    def test_context_manager_closes_session(self):
        with patch.object(self.importer.session, 'close') as close:
            with self.importer as entered:
                self.assertIs(entered, self.importer)
            close.assert_called_once_with()

    def test_resume_mode_can_preserve_checkpoint_from_startup_cleanup(self):
        with patch('md_import.cleanup_debug') as cleanup:
            importer = MarkdownImporter(space_key='TEST', cleanup_logs=False)
        try:
            cleanup.assert_not_called()
        finally:
            importer.close()

    def test_toc_not_added_below_threshold(self):
        cfg = dict(MOCK_CFG)
        cfg['import_config'] = dict(MOCK_CFG['import_config'],
                                    toc_enabled=True, toc_min_headings=4)
        with patch('md_import.load_config', return_value=cfg):
            importer = MarkdownImporter(space_key='TEST')
        md = '# Title\n\n## A\n\n## B\n\n## C\n'
        html = importer._convert_md_to_storage(md)
        self.assertNotIn('ac:name="toc"', html)
        self.assertNotIn('ac:name="easy-heading-free"', html)

    def test_toc_disabled(self):
        cfg = dict(MOCK_CFG)
        cfg['import_config'] = dict(MOCK_CFG['import_config'],
                                    toc_enabled=False, toc_min_headings=4)
        with patch('md_import.load_config', return_value=cfg):
            importer = MarkdownImporter(space_key='TEST')
        md = '# Title\n\n## A\n\n## B\n\n## C\n\n## D\n\n## E\n'
        html = importer._convert_md_to_storage(md)
        self.assertNotIn('ac:name="toc"', html)
        self.assertNotIn('ac:name="easy-heading-free"', html)

    def test_self_closing_macro_does_not_swallow_images(self):
        # 自闭合宏（toc，无 </ac:structured-macro>）后紧跟图片：保护段不应把图片吞掉。
        # 历史 bug：旧正则 .*?</ac:structured-macro> 从自闭合宏开始跨段匹配到下一个
        # 成对宏的闭合标签，中间图片被跳过转换（TECS 页面 3 张图缺失即此因）。
        html = ('<ac:structured-macro ac:name="toc" ac:schema-version="1" data-layout="default"/>'
                '<p><img src="./a.png" alt="a" /></p>'
                '<ac:structured-macro ac:name="mathinline" ac:schema-version="1">'
                '<ac:parameter ac:name="body">$x$</ac:parameter></ac:structured-macro>')
        with tempfile.TemporaryDirectory() as td:
            md_dir = Path(td)
            (md_dir / 'a.png').write_bytes(b'x')
            md_file = md_dir / 'doc.md'
            md_file.write_text('# t', encoding='utf-8')
            with patch.object(self.importer, '_upload_attachment', return_value='http://fake'):
                final = self.importer._convert_md_links(html, str(md_file), '999')
        self.assertIn('ri:filename="a.png"', final)


    def test_highlight_marks_ignore_base64_padding(self):
        # base64 内嵌图片的 data URI 以 == 结尾（base64 padding），==高亮== 正则若
        # 跨图配对会把 <strong> 写进 src 属性值 → XHTML 非法 → 导入 400
        # （Altitude Mode (Fixed-Wing) 页面实测）。修复：转换前整体保护 <img> 标签。
        html = ('<p>==真高亮==</p>'
                '<p><img src="data:image/png;base64,AAAABBBB==" alt="" title="Easy to fly" />'
                '&#160;<img src="data:image/svg+xml;base64,CCCCDDDD==" alt="" title="Manual" /></p>')
        result = self.importer._convert_highlight_marks(html)
        # 两个 img 的 src 保持完整 base64（== padding 不被吞，也无 <strong> 混入属性）
        self.assertIn('src="data:image/png;base64,AAAABBBB=="', result)
        self.assertIn('src="data:image/svg+xml;base64,CCCCDDDD=="', result)
        # 真正的 ==高亮== 仍正常转换
        self.assertIn('<strong>真高亮</strong>', result)
        # 不产生畸形结构（base64 截断 + <strong> 混入 src 属性值）
        self.assertNotIn('BBB<strong>', result)

class TestTocUpgrade(unittest.TestCase):

    TOC = '<ac:structured-macro ac:name="toc" ac:schema-version="1"/>'
    EASY = (
        '<ac:structured-macro ac:name="easy-heading-free" ac:schema-version="1">'
        '<ac:parameter ac:name="navigationTitle">现有目录</ac:parameter>'
        '</ac:structured-macro>')
    PARAMS = MOCK_CFG['toc_upgrade_config']['macro_parameters']

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.patches = [
            patch('toc_upgrade.SKILL_ROOT', self.tmp.name),
            patch('toc_upgrade.load_config', return_value=MOCK_CFG),
            patch('toc_upgrade.cleanup_debug'),
        ]
        for item in self.patches:
            item.start()
        self.updater = ConfluenceTocUpdater()

    def tearDown(self):
        self.updater.close()
        for item in reversed(self.patches):
            item.stop()
        self.tmp.cleanup()

    def test_toc_to_easy_uses_reference_defaults_and_preserves_other_bytes(self):
        before = '<p>before</p>' + self.TOC + '<h2>A</h2>'
        after, stats = normalize_toc_macros(before, 'easy_heading', self.PARAMS)
        self.assertTrue(after.startswith('<p>before</p>'))
        self.assertTrue(after.endswith('<h2>A</h2>'))
        self.assertNotIn('ac:name="toc"', after)
        self.assertIn('ac:name="easy-heading-free"', after)
        for key, value in self.PARAMS.items():
            self.assertIn(f'ac:name="{key}">{value}<', after)
        self.assertRegex(after, r'ac:macro-id="[0-9a-f-]{36}"')
        self.assertEqual(stats['action'], 'toc_to_easy_heading')

    def test_easy_to_toc(self):
        after, stats = normalize_toc_macros(
            '<p>x</p>' + self.EASY, 'toc', self.PARAMS)
        self.assertIn('ac:name="toc"', after)
        self.assertNotIn('easy-heading-free', after)
        self.assertEqual(stats['action'], 'easy_heading_to_toc')

    def test_both_keep_existing_easy_without_overwriting_parameters(self):
        before = self.TOC + '<p>middle</p>' + self.EASY
        after, stats = normalize_toc_macros(before, 'easy_heading', self.PARAMS)
        self.assertEqual(after, '<p>middle</p>' + self.EASY)
        self.assertIn('现有目录', after)
        self.assertEqual(stats['action'], 'remove_toc_keep_existing_easy')

    def test_both_keep_existing_toc(self):
        before = self.EASY + '<p>middle</p>' + self.TOC
        after, stats = normalize_toc_macros(before, 'toc', self.PARAMS)
        self.assertEqual(after, '<p>middle</p>' + self.TOC)
        self.assertEqual(stats['action'], 'remove_easy_keep_existing_toc')

    def test_neither_is_skipped_and_target_is_idempotent(self):
        plain = '<h1>Title</h1>'
        self.assertEqual(
            normalize_toc_macros(plain, 'easy_heading', self.PARAMS)[0], plain)
        self.assertEqual(
            normalize_toc_macros(self.EASY, 'easy_heading', self.PARAMS)[0],
            self.EASY)

    def test_macro_text_inside_cdata_or_comment_is_not_counted(self):
        storage = (
            '<ac:structured-macro ac:name="code"><ac:plain-text-body><![CDATA['
            + self.TOC + ']]></ac:plain-text-body></ac:structured-macro>'
            '<!-- ' + self.EASY + ' -->')
        after, stats = normalize_toc_macros(
            storage, 'easy_heading', self.PARAMS)
        self.assertEqual(after, storage)
        self.assertEqual(stats['toc_before'], 0)
        self.assertEqual(stats['easy_before'], 0)

    def test_duplicate_source_or_target_fails_without_output(self):
        with self.assertRaisesRegex(MacroConversionError, '数量存在歧义'):
            normalize_toc_macros(self.TOC + self.TOC, 'easy_heading', self.PARAMS)
        with self.assertRaisesRegex(MacroConversionError, '数量存在歧义'):
            normalize_toc_macros(self.EASY + self.EASY, 'toc', self.PARAMS)

    def test_parameter_allowlist_and_values_are_strict(self):
        with self.assertRaisesRegex(MacroConversionError, '不支持'):
            validate_macro_parameters({'unknown': 'x'})
        with self.assertRaisesRegex(MacroConversionError, '字符串'):
            validate_macro_parameters({'useNavigationHiddenMode': True})
        with self.assertRaisesRegex(MacroConversionError, 'selector'):
            validate_macro_parameters({'selector': 'h1,h1'})
        with self.assertRaisesRegex(MacroConversionError, '内部标记'):
            validate_macro_parameters({'hiddenEditedFlag': 'false'})

    def test_context_manager_closes_session(self):
        with patch.object(self.updater.session, 'close') as close:
            with self.updater as entered:
                self.assertIs(entered, self.updater)
            close.assert_called_once_with()

    def test_recursive_collects_all_depths_without_max_depth(self):
        pages = [('1', 'Root', 0), ('2', 'Child', 1), ('3', 'Deep', 8)]
        with patch('toc_upgrade.collect_page_tree', return_value=pages) as collect, \
             patch.object(self.updater, '_run_batch', return_value=True) as batch:
            self.assertTrue(self.updater.run_recursive('1'))
        collect.assert_called_once_with(
            self.updater.session, self.updater.base_url, '1')
        batch.assert_called_once_with(pages, stop_on_error=False)

    def test_space_processes_flat_page_list_once(self):
        rows = [('1', 'A', 3), ('2', 'B', 7)]
        with patch('toc_upgrade.collect_space_pages', return_value=rows), \
             patch.object(self.updater, '_run_batch', return_value=True) as batch:
            self.assertTrue(self.updater.run_space('TEST'))
        batch.assert_called_once_with(
            [('1', 'A', 0), ('2', 'B', 0)], stop_on_error=False)

    def test_confirm_rejects_stale_source_without_put(self):
        page = {
            'page_id': '9', 'title': 'T', 'version': 4,
            'space_key': 'TEST', 'storage': self.TOC,
        }
        folder = Path(self.tmp.name) / 'confirm'
        folder.mkdir()
        (folder / 'after.html').write_text(self.EASY, encoding='utf-8')
        (folder / 'info.txt').write_text(
            '页面 ID: 9\n版本: 3\n源内容 SHA256: stale\n'
            '转换后 SHA256: '
            + hashlib.sha256(self.EASY.encode()).hexdigest()
            + '\n目标宏: easy_heading\n', encoding='utf-8')
        with patch.object(self.updater, 'fetch_page', return_value=page), \
             patch.object(self.updater, 'update_page') as update:
            self.assertFalse(self.updater.confirm_update(str(folder)))
        update.assert_not_called()


class TestMathUpgrade(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.skill_root_patcher = patch('math_upgrade.SKILL_ROOT', self.tmp.name)
        self.skill_root_patcher.start()
        self.load_patcher = patch('math_upgrade.load_config', return_value=MOCK_CFG)
        self.load_patcher.start()
        self.updater = ConfluenceMathUpdater(math_align='left')
        self.assertEqual(Path(self.updater.debug_dir),
                         Path(self.tmp.name) / 'logs' / 'upgrade')

    def tearDown(self):
        self.load_patcher.stop()
        self.skill_root_patcher.stop()
        self.tmp.cleanup()

    def test_block_template_left_uses_native_alignment(self):
        left = build_block_template('left')
        self.assertIn('mathblock', left)
        self.assertIn('alignment">left<', left)
        self.assertNotIn('mathinline', left)
        center = build_block_template('center')
        self.assertIn('mathblock', center)
        self.assertNotIn('alignment', center)

    def test_convert_block_inline_latex(self):
        html = '$$E=mc^2$$\n$x^2$\n```latex\ny=3\n```'
        after, stats = self.updater.convert_math(html)
        self.assertEqual(stats['block'], 1)
        self.assertEqual(stats['latex'], 1)
        self.assertEqual(stats['inline'], 1)
        self.assertIn('mathblock', after)
        self.assertIn('mathinline', after)

    def test_convert_complex_inline_to_block(self):
        html = 'complex $a = b + c + d = e + f$'
        after, stats = self.updater.convert_math(html)
        self.assertEqual(stats['upgraded'], 1)
        self.assertIn('mathblock', after)

    def test_old_macro_upgrade(self):
        html = ('<ac:structured-macro ac:name="mathjax-inline-macro" ac:schema-version="1">'
                '<ac:parameter ac:name="equation">x^2</ac:parameter>'
                '</ac:structured-macro>')
        after, stats = self.updater.convert_math(html)
        self.assertEqual(stats['old_macro_upgraded'], 1)
        self.assertIn('mathblock', after)
        self.assertIn('alignment">left<', after)

    def test_inline_math_no_cross_line(self):
        html = '<p>$a\nb$</p>'
        after, stats = self.updater.convert_math(html)
        self.assertEqual(stats['inline'], 0)
        self.assertNotIn('mathinline', after)

    def test_shell_variables_not_math(self):
        # bash 变量 $PWD / $OLDPWD 不应被识别为公式
        html = '<p><span><span>$PWD</span><span> / </span><span>$OLDPWD</span></span></p>'
        after, stats = self.updater.convert_math(html)
        self.assertEqual(stats['inline'], 0)
        self.assertNotIn('mathinline', after)
        # 纯文本场景（无 span 包装）
        html2 = '<p>$PWD / $OLDPWD</p>'
        after2, stats2 = self.updater.convert_math(html2)
        self.assertEqual(stats2['inline'], 0)
        self.assertNotIn('mathinline', after2)
        # 单个变量 $USER 也不转换
        html3 = '<p>echo $USER</p>'
        after3, stats3 = self.updater.convert_math(html3)
        self.assertEqual(stats3['inline'], 0)

    def test_inline_math_with_spaces_still_converts(self):
        html = '<p>$x + y = z$</p>'
        after, stats = self.updater.convert_math(html)
        self.assertEqual(stats['inline'], 1)
        self.assertIn('mathinline', after)

    def test_currency_not_math(self):
        html = '<p>$5 and $10</p>'
        after, stats = self.updater.convert_math(html)
        self.assertEqual(stats['inline'], 0)
        self.assertNotIn('mathinline', after)

    def test_symmetric_spaced_inline_math_converts(self):
        html = '<table><tr><td>$ \\boldsymbol{P}_{n,n} $</td></tr></table>'
        after, stats = self.updater.convert_math(html)
        self.assertEqual(stats['inline'], 1)
        self.assertIn('ac:name="mathinline"', after)
        self.assertNotIn('$ \\boldsymbol{P}_{n,n} $', after)

    def test_spaced_formula_repairs_markdown_emphasis_damage(self):
        html = ('<table><tr><td>$ \\boldsymbol{P}<em>{n,n} = '
                'E(\\boldsymbol{e}</em>{n}) $</td></tr></table>')
        after, stats = self.updater.convert_math(html)
        self.assertEqual(stats['inline'], 1)
        self.assertIn(r'\boldsymbol{P}_{n,n} = E(\boldsymbol{e}_{n})', after)
        self.assertNotIn('<em>', after)

    def test_inline_math_inequality_converts(self):
        # storage 格式中 < 已转义为 &lt;：$0&lt;x&lt;\pi$ 应转换为 mathinline 宏。
        # body 中 & 再转义为 &amp;（XML 解析后还原为 &lt;，渲染为 <）
        html = '<p>$0&lt;x&lt;\\pi$</p>'
        after, stats = self.updater.convert_math(html)
        self.assertEqual(stats['inline'], 1)
        self.assertIn('mathinline', after)
        self.assertIn('0&amp;lt;x&amp;lt;\\pi', after)
        self.assertNotIn('$0&lt;x&lt;\\pi$', after)

    def test_heading_inline_math_is_literal_and_upgrade_is_idempotent(self):
        heading_macro = (
            '<ac:structured-macro ac:name="mathinline" ac:schema-version="1">'
            '<ac:parameter ac:name="body">0&amp;lt;x&amp;lt;\\pi</ac:parameter>'
            '</ac:structured-macro>')
        before = f'<h2>Step {heading_macro}</h2><p>Body $y$.</p>'
        after, stats = self.updater.convert_math(before)
        self.assertIn('<h2>Step $0&lt;x&lt;\\pi$</h2>', after)
        self.assertNotIn('mathinline', re.search(r'<h2>.*?</h2>', after).group(0))
        self.assertIn('ac:name="mathinline"', re.search(r'<p>.*?</p>', after).group(0))
        self.assertEqual(stats['heading_inline_restored'], 1)
        passed, report = self.updater.verify(before, after, stats)
        self.assertTrue(passed, report)

        second, second_stats = self.updater.convert_math(after)
        self.assertEqual(second, after)
        self.assertEqual(sum(v for v in second_stats.values() if isinstance(v, int)), 0)
        self.assertEqual(second_stats['math_compatibility']['changed_formulas'], 0)

    def test_heading_mathinline_mode_converts_literal_and_legacy_macro(self):
        cfg = dict(MOCK_CFG)
        cfg['common_config'] = dict(MOCK_CFG['common_config'],
                                    heading_math_mode='mathinline')
        with patch('math_upgrade.load_config', return_value=cfg):
            updater = ConfluenceMathUpdater(math_align='left')
        legacy = (
            '<ac:structured-macro ac:name="mathjax-inline-macro">'
            '<ac:parameter ac:name="equation">z^2</ac:parameter>'
            '</ac:structured-macro>')
        before = f'<h2>Step $0&lt;x&lt;\\pi$ and {legacy}</h2><p>$y$</p>'
        after, stats = updater.convert_math(before)
        heading = re.search(r'<h2>.*?</h2>', after).group(0)
        self.assertEqual(heading.count('ac:name="mathinline"'), 2)
        self.assertNotIn('mathjax-inline-macro', heading)
        self.assertNotIn('mathblock', heading)
        self.assertNotIn('$0&lt;x&lt;\\pi$', heading)
        passed, report = updater.verify(before, after, stats)
        self.assertTrue(passed, report)

        second, second_stats = updater.convert_math(after)
        self.assertEqual(second, after)
        self.assertEqual(sum(v for v in second_stats.values() if isinstance(v, int)), 0)
        self.assertEqual(second_stats['math_compatibility']['changed_formulas'], 0)

    def test_invalid_heading_math_mode_is_rejected_by_updater(self):
        cfg = dict(MOCK_CFG)
        cfg['common_config'] = dict(MOCK_CFG['common_config'],
                                    heading_math_mode='unknown')
        with patch('math_upgrade.load_config', return_value=cfg):
            with self.assertRaisesRegex(ValueError, 'heading_math_mode'):
                ConfluenceMathUpdater(math_align='left')

    def test_context_manager_closes_session(self):
        with patch.object(self.updater.session, 'close') as close:
            with self.updater as entered:
                self.assertIs(entered, self.updater)
            close.assert_called_once_with()

    def test_verify_ignores_intentional_heading_literal_math(self):
        after = '<h2>Step $x$</h2><p>plain</p>'
        stats = {'inline': 0, 'block': 0, 'latex': 0,
                 'heading_inline_restored': 0}
        passed, report = self.updater.verify(after, after, stats)
        self.assertTrue(passed, report)


    def test_undefined_control_seq_star_sanitized(self):
        # \* 是未定义控制序列（MathJax 报错），转换时应归一化为 *
        html = '<p>$q^\\* = a-bi-cj-dk$</p>'
        after, stats = self.updater.convert_math(html)
        self.assertEqual(stats['inline'], 1)
        self.assertIn('q^* = a-bi-cj-dk', after)
        self.assertNotIn('\\*', after)
        # 块级公式同样清理
        html2 = '<p>$$a^\\* + b^\\*$$</p>'
        after2, stats2 = self.updater.convert_math(html2)
        self.assertNotIn('\\*', after2)
        self.assertIn('a^* + b^*', after2)

    def test_span_only_math_class_removed(self):
        html = '<span class="math-inline">$x$</span><span>keep me</span>'
        after, stats = self.updater.convert_math(html)
        self.assertNotIn('math-inline', after)
        self.assertIn('keep me', after)
        self.assertEqual(stats['span_removed'], 1)
        # 剥壳保留内容：$x$ 后续被转成宏，公式不丢
        self.assertIn('mathinline', after)
        # 转换后 XHTML 必须配对（防 PUT 400）
        balanced, _ = self.updater._check_xhtml_balance(after)
        self.assertTrue(balanced)

    def test_nested_math_span_kept_balanced(self):
        # 嵌套 math span：不剥壳（保结构完整），不产生孤立标签
        html = '<td><span class="math-inline"><span>$x$</span></span></td>'
        after, stats = self.updater.convert_math(html)
        self.assertEqual(stats['span_removed'], 0)
        balanced, report = self.updater._check_xhtml_balance(after)
        self.assertTrue(balanced, report)
        self.assertIn('mathinline', after)

    def test_xhtml_balance_checker(self):
        ok, _ = self.updater._check_xhtml_balance('<p><b>x</b></p><ac:image><ri:attachment /></ac:image>')
        self.assertTrue(ok)
        ok, _ = self.updater._check_xhtml_balance('<p>a<br>b<img src="x" /></p>')
        self.assertTrue(ok)
        ok, report = self.updater._check_xhtml_balance('<p><span>x</span></span></p>')
        self.assertFalse(ok)
        ok, report = self.updater._check_xhtml_balance('<p><span>x</p>')
        self.assertFalse(ok)
        ok, report = self.updater._check_xhtml_balance('<p>a &lt; b &amp; c</p>')
        self.assertTrue(ok)

    def test_xhtml_balance_ignores_cdata_and_comments(self):
        # CDATA 内的 <mmc::Irlock> 类代码文本不是标签，不应污染配对检查（历史误报根因）
        html = ('<ac:structured-macro ac:name="code"><ac:plain-text-body>'
                '<![CDATA[uavcan::ReceivedDataStructure<mmc::Irlock> &msg)'
                'if (x < y && a > b) {}]]></ac:plain-text-body></ac:structured-macro>')
        ok, report = self.updater._check_xhtml_balance(html)
        self.assertTrue(ok, report)
        # 注释内含 <tag> 样文本同样忽略
        html2 = '<!-- if (a < b) --><p>x</p>'
        ok, report = self.updater._check_xhtml_balance(html2)
        self.assertTrue(ok, report)

    def test_apply_alignment_left(self):
        html = ('<ac:structured-macro ac:name="mathblock" ac:schema-version="1">'
                '<ac:plain-text-body><![CDATA[x]]></ac:plain-text-body>'
                '</ac:structured-macro>')
        result, count = self.updater._apply_alignment(html)
        self.assertEqual(count, 1)
        self.assertIn('alignment">left<', result)

    def test_apply_alignment_idempotent_when_already_left(self):
        # 已是 alignment=left 的宏：跳过不重写（防版本号虚涨）
        html = ('<ac:structured-macro ac:name="mathblock" ac:schema-version="1">'
                '<ac:parameter ac:name="alignment">left</ac:parameter>'
                '<ac:plain-text-body><![CDATA[x]]></ac:plain-text-body>'
                '</ac:structured-macro>')
        result, count = self.updater._apply_alignment(html)
        self.assertEqual(count, 0)
        self.assertEqual(result, html)  # 内容字节不变

    def test_apply_alignment_overrides_center(self):
        html = ('<ac:structured-macro ac:name="mathblock" ac:schema-version="1">'
                '<ac:parameter ac:name="alignment">center</ac:parameter>'
                '<ac:plain-text-body><![CDATA[x]]></ac:plain-text-body>'
                '</ac:structured-macro>')
        result, count = self.updater._apply_alignment(html)
        self.assertEqual(count, 1)
        self.assertNotIn('center', result)
        self.assertIn('alignment">left<', result)

    def test_apply_alignment_center_mode_skips(self):
        center_updater = ConfluenceMathUpdater(math_align='center')
        html = ('<ac:structured-macro ac:name="mathblock" ac:schema-version="1">'
                '<ac:plain-text-body><![CDATA[x]]></ac:plain-text-body>'
                '</ac:structured-macro>')
        result, count = center_updater._apply_alignment(html)
        self.assertEqual(count, 0)
        self.assertIn('mathblock', result)

    def test_verify_passes(self):
        before = '<p>$x^2$</p>'
        after, stats = self.updater.convert_math(before)
        passed, report = self.updater.verify(before, after, stats)
        self.assertTrue(passed)

    def test_run_batch_continues_on_error(self):
        with patch.object(self.updater, 'process_single',
                          side_effect=[(True, 'ok'), (False, 'fail'), (True, 'ok2')]) as ps, \
             patch('builtins.print'):
            self.updater._run_batch([(1, 'a', 0), (2, 'b', 0), (3, 'c', 0)])
        self.assertEqual(ps.call_count, 3)

    def test_run_batch_stop_on_error(self):
        with patch.object(self.updater, 'process_single',
                          side_effect=[(True, 'ok'), (False, 'fail'), (True, 'ok2')]) as ps, \
             patch('builtins.print'):
            self.updater._run_batch([(1, 'a', 0), (2, 'b', 0), (3, 'c', 0)],
                                    stop_on_error=True)
        self.assertEqual(ps.call_count, 2)


class TestMdExport(unittest.TestCase):

    def setUp(self):
        self.load_patcher = patch('md_export.load_config', return_value=MOCK_CFG)
        self.load_patcher.start()
        self.tmp = tempfile.TemporaryDirectory()
        # 隔离 debug 目录：SKILL_ROOT 指向临时目录，避免测试写真实 skill 的 debug/
        self.skill_root_patcher = patch('md_export.SKILL_ROOT', self.tmp.name)
        self.skill_root_patcher.start()
        self.exporter = ConfluenceExporter(output_dir=self.tmp.name)
        self.assertEqual(Path(self.exporter.debug_dir),
                         Path(self.tmp.name) / 'logs' / 'export')
        self.att_patcher = patch.object(self.exporter, 'fetch_attachments',
                                        return_value=[])
        self.att_patcher.start()

    def tearDown(self):
        self.att_patcher.stop()
        self.skill_root_patcher.stop()
        self.load_patcher.stop()
        self.tmp.cleanup()

    def _convert(self, storage_html, page_name='测试页', page_id='1'):
        return self.exporter._convert_storage_to_markdown(
            storage_html, Path(self.tmp.name) / page_name, page_id)

    def _mathblock(self, content):
        return ('<ac:structured-macro ac:name="mathblock" ac:schema-version="1">'
                f'<ac:parameter ac:name="alignment">left</ac:parameter>'
                f'<ac:plain-text-body><![CDATA[{content}]]></ac:plain-text-body>'
                '</ac:structured-macro>')

    def test_mathblock_to_block_math(self):
        md = self._convert(self._mathblock('E=mc^2'))
        self.assertIn('$$E=mc^2$$', md)

    def test_mathblock_multiline_cdata_stripped(self):
        md = self._convert(self._mathblock('\nE = mc^2\n'))
        self.assertIn('$$E = mc^2$$', md)

    def test_mathinline_unescape_to_inline_math(self):
        html = ('<ac:structured-macro ac:name="mathinline" ac:schema-version="1">'
                '<ac:parameter ac:name="body">a &lt; b</ac:parameter>'
                '</ac:structured-macro>')
        md = self._convert(html)
        self.assertIn('$a < b$', md)

    def test_literal_heading_math_survives_export(self):
        md = self._convert('<h2>Step $0&lt;x&lt;\\pi$</h2>')
        self.assertIn('## Step $0<x<\\pi$', md)

    def test_old_mathjax_macros_compat(self):
        html = ('<ac:structured-macro ac:name="mathjax-inline-macro" ac:schema-version="1">'
                '<ac:parameter ac:name="equation">x^2</ac:parameter>'
                '</ac:structured-macro>')
        md = self._convert(html)
        self.assertIn('$x^2$', md)

    def test_context_manager_closes_session(self):
        with patch.object(self.exporter.session, 'close') as close:
            with self.exporter as entered:
                self.assertIs(entered, self.exporter)
            close.assert_called_once_with()

    def test_default_page_loaded_from_config(self):
        cfg = dict(MOCK_CFG)
        cfg['export_config'] = dict(MOCK_CFG['export_config'], default_page='123')
        with patch('md_export.load_config', return_value=cfg):
            exporter = ConfluenceExporter(output_dir=self.tmp.name)
        try:
            self.assertEqual(exporter.default_page, '123')
        finally:
            exporter.close()

    def test_main_exports_configured_default_page(self):
        exporter = mock.MagicMock()
        exporter.default_page = '123'
        exporter.space_key = ''
        exporter.failed_pages = []
        exporter.unresolved_links = []
        exporter.stats = {'failed_images': 0}
        exporter.__enter__.return_value = exporter
        exporter.__exit__.return_value = False
        with patch('md_export.ConfluenceExporter', return_value=exporter):
            self.assertEqual(export_main([]), 0)
        exporter.export_page.assert_called_once_with('123')

    def test_main_cli_page_overrides_configured_space(self):
        exporter = mock.MagicMock()
        exporter.default_page = '123'
        exporter.space_key = ''
        exporter.failed_pages = []
        exporter.unresolved_links = []
        exporter.stats = {'failed_images': 0}
        exporter.__enter__.return_value = exporter
        exporter.__exit__.return_value = False
        with patch('md_export.ConfluenceExporter', return_value=exporter) as create:
            self.assertEqual(export_main(['--page-id', '456']), 0)
        self.assertEqual(create.call_args.kwargs['space_key'], '')
        exporter.export_page.assert_called_once_with('456')

    def test_main_rejects_missing_default_range(self):
        exporter = mock.MagicMock()
        exporter.default_page = None
        exporter.space_key = ''
        exporter.__enter__.return_value = exporter
        exporter.__exit__.return_value = False
        with patch('md_export.ConfluenceExporter', return_value=exporter), \
                self.assertRaises(SystemExit):
            export_main([])
        exporter.export_page.assert_not_called()
        exporter.export_space.assert_not_called()

    def test_code_macro_to_fence(self):
        html = ('<ac:structured-macro ac:name="code" ac:schema-version="1">'
                '<ac:parameter ac:name="language">python</ac:parameter>'
                '<ac:plain-text-body><![CDATA[print("hi")]]></ac:plain-text-body>'
                '</ac:structured-macro>')
        md = self._convert(html)
        self.assertIn('```python', md)
        self.assertIn('print("hi")', md)

    def test_toc_macro_is_omitted(self):
        html = '<ac:structured-macro ac:name="toc" ac:schema-version="1" data-layout="default"/>'
        md = self._convert(html)
        self.assertNotIn('[toc]', md)
        self.assertNotIn('ac:structured-macro', md)

    def test_toc_inside_h1_is_omitted_but_heading_remains(self):
        html = ('<h1><ac:structured-macro ac:name="toc" ac:schema-version="1"/>'
                '<br/>前提：</h1><p>正文</p>')
        md = self._convert(html)
        self.assertNotIn('[toc]', md)
        self.assertIn('# 前提：', md)
        self.assertIn('正文', md)

    def test_easy_heading_macro_is_omitted(self):
        html = (
            '<h1><ac:structured-macro ac:name="easy-heading-free" '
            'ac:schema-version="1">'
            '<ac:parameter ac:name="titleExpandClickable">true</ac:parameter>'
            '<ac:parameter ac:name="navigationExpandOption">'
            'expand-all-by-default</ac:parameter>'
            '</ac:structured-macro><br/>系统启动流程</h1><p>正文</p>')
        md = self._convert(html)
        self.assertNotIn('easy-heading-free', md)
        self.assertNotIn('未处理的宏', md)
        self.assertIn('# 系统启动流程', md)
        self.assertIn('正文', md)

    def test_empty_pre_dropped_no_empty_fence(self):
        # 页面留白用的空 <pre><br/></pre> 不应导出为空代码围栏
        html = '<p>文字</p><pre><br/></pre><pre>   </pre><p>更多</p>'
        md = self._convert(html)
        self.assertNotIn('```', md)

    def test_ac_link_page_with_id_to_markdown_link(self):
        html = ('<p>查看：<ac:link><ri:page ri:content-id="12345" '
                'ri:content-title="rcS脚本解读"/></ac:link>。</p>')
        md = self._convert(html)
        self.assertIn('[rcS脚本解读](http://test:8090/pages/viewpage.action?pageId=12345)', md)

    def test_ac_link_page_without_id_keeps_title(self):
        # 无 content-id 的内链无法构造 URL：至少保留页面标题文本，不丢内容
        html = ('<p>参数详情可查看 <ac:link>'
                '<ri:page ri:content-title="控制分配(Control Allocation) 相关参数"/>'
                '</ac:link>，</p>')
        md = self._convert(html)
        self.assertIn('控制分配(Control Allocation) 相关参数', md)
        self.assertNotIn('ac:link', md)

    def test_ac_link_url_with_body_to_markdown_link(self):
        html = ('<p><ac:link><ri:url ri:value="https://example.com/a"/>'
                '<ac:link-body>示例</ac:link-body></ac:link></p>')
        md = self._convert(html)
        self.assertIn('[示例](https://example.com/a)', md)

    def test_note_macro_to_blockquote(self):
        html = ('<ac:structured-macro ac:name="note" ac:schema-version="1">'
                '<ac:rich-text-body><p>注意内容</p></ac:rich-text-body>'
                '</ac:structured-macro>')
        md = self._convert(html)
        self.assertIn('> 注意内容', md)

    def test_unknown_macro_to_comment(self):
        html = ('<ac:structured-macro ac:name="unknown-macro" ac:schema-version="1">'
                '<ac:parameter ac:name="x">1</ac:parameter>'
                '</ac:structured-macro>')
        md = self._convert(html)
        self.assertIn('<!-- 未处理的宏: unknown-macro', md)
        self.assertIn('原始 Confluence XHTML:', md)
        self.assertIn('&lt;ac:structured-macro', md)
        self.assertIn('unknown-macro', self.exporter.stats['skipped_macros'])

    def test_image_download_rewrites_reference(self):
        html = ('<ac:image><ri:attachment ri:filename="pic.png" '
                'ri:version-at-save="1"/></ac:image>')
        attachments = [{'id': '1', 'title': 'pic.png',
                        '_links': {'download': '/download/attachments/5/pic.png'}}]
        with patch.object(self.exporter, 'fetch_attachments',
                          return_value=attachments), \
             patch.object(self.exporter, '_download_attachment',
                          return_value='1_pic.png') as dl:
            md = self._convert(html, page_name='测试页', page_id='5')
        self.assertIn('![pic.png](./测试页.assets/1_pic.png)', md)
        dl.assert_called_once()

    def test_no_assets_dir_without_images(self):
        page_dir = Path(self.tmp.name) / '无图页'
        md = self._convert('<p>hello</p>', page_name='无图页')
        self.assertNotIn('![', md)
        self.assertFalse((page_dir / '无图页.assets').exists())

    def test_inline_code_font_roundtrip_keeps_markdown_backticks(self):
        source = '| 参数 |\n| --- |\n| `MPC_XY_VEL_ALL` |\n\n调用 `set()`。\n'
        exports = {}
        with patch('md_import.SKILL_ROOT', self.tmp.name), \
                patch('md_import.load_config', return_value=MOCK_CFG):
            for mode in ('body', 'monospace'):
                with self.subTest(mode=mode), \
                        patch.dict(MOCK_CFG['import_config'], inline_code_font=mode), \
                        MarkdownImporter() as importer:
                    md = self._convert(importer._convert_md_to_storage(source))
                    exports[mode] = md
                    self.assertEqual(md.count('`MPC_XY_VEL_ALL`'), 1)
                    self.assertIn('调用 `set()`。', md)
        self.assertEqual(exports['body'], exports['monospace'])

    def test_table_to_markdown_table(self):
        html = ('<table><tbody><tr><th>H1</th><th>H2</th></tr>'
                '<tr><td>a</td><td>b</td></tr></tbody></table>')
        md = self._convert(html)
        self.assertIn('| H1 | H2 |', md)
        self.assertIn('| --- | --- |', md)
        self.assertIn('| a | b |', md)

    def test_multi_column_code_table_expands_vertically(self):
        # 多列代码表纵向展开，不能保留会被 Typora 打散的 HTML 表格。
        html = ('<table><tbody><tr><th>代码</th><th>说明</th></tr>'
                '<tr><td><pre><code>if (a || b) {\n  x();\n}</code></pre></td>'
                '<td>条件判断</td></tr></tbody></table>')
        md = self._convert(html)
        self.assertNotIn('<table', md)
        self.assertNotIn('</code>', md)
        self.assertIn('if (a || b)', md)
        self.assertNotIn('| 代码 |', md)
        self.assertIn('**代码**', md)
        self.assertIn('**说明**', md)
        self.assertIn('条件判断', md)

    def test_single_column_code_macro_table_preserves_order_and_shell_text(self):
        def macro(body):
            return ('<ac:structured-macro ac:name="code">'
                    '<ac:parameter ac:name="language">c</ac:parameter>'
                    f'<ac:plain-text-body><![CDATA[{body}]]></ac:plain-text-body>'
                    '</ac:structured-macro>')

        html = ('<table><tbody><tr><td>' + macro('set +e') + '</td></tr>'
                '<tr><td>' + macro('if [ -f $FRC ]\nthen\n  . $FRC\nfi')
                + '</td></tr></tbody></table>')
        md = self._convert(html)
        self.assertNotIn('<table', md)
        self.assertNotIn('</code>', md)
        self.assertEqual(md.count('```c'), 2)
        self.assertLess(md.index('set +e'), md.index('if [ -f $FRC ]'))
        self.assertIn('$FRC', md)
        self.assertNotIn('⟦', md)

    def test_irregular_code_table_flattens_without_losing_cells(self):
        html = ('<table><tbody><tr><td colspan="2"><pre><code>x</code></pre></td></tr>'
                '<tr><td>left</td><td><pre><code>y</code></pre></td></tr>'
                '</tbody></table>')
        md = self._convert(html)
        self.assertNotIn('<table', md)
        self.assertIn('x', md)
        self.assertIn('left', md)
        self.assertIn('y', md)
        self.assertEqual(self.exporter.stats['code_tables_irregular'], 1)

    def test_code_table_summary_reports_conversions_and_warnings(self):
        self.exporter.stats['code_tables_single'] = 1
        self.exporter.stats['code_tables_multi'] = 2
        self.exporter.table_warnings = [{'page_id': '9', 'table': 3}]
        with patch('builtins.print') as output:
            self.exporter._print_summary()
        rendered = '\n'.join(str(call.args[0]) for call in output.call_args_list)
        self.assertIn('单列代码表 1 个', rendered)
        self.assertIn('多列/混合表 2 个', rendered)
        self.assertIn('不规则含代码表格: 1 个', rendered)
        self.assertIn('页面 9, 第 3 个表格', rendered)

    def test_table_pipe_escaped_in_gfm(self):
        # 纯文本表格单元格内的 | 需转义，防止被当成列分隔
        html = ('<table><tbody><tr><th>H</th></tr>'
                '<tr><td>a|b</td></tr></tbody></table>')
        md = self._convert(html)
        self.assertIn(r'a\|b', md)

    def test_heading_and_list_conversion(self):
        html = '<h1>标题</h1><ul><li>甲</li><li>乙</li></ul>'
        md = self._convert(html)
        self.assertIn('# 标题', md)
        self.assertIn('- 甲', md)
        self.assertIn('- 乙', md)

    def test_front_matter_title_escaped(self):
        page = {'title': 'A: B',
                'raw': {'version': {'when': '2026-01-01T00:00:00.000Z'}}}
        fm = self.exporter._front_matter(page)
        self.assertIn('title: "A: B"', fm)
        self.assertIn('date: 2026-01-01T00:00:00.000Z', fm)
        self.assertIn('math: true', fm)

    def test_export_page_creates_structure(self):
        page = {'page_id': '5', 'title': '测试页', 'version': 3, 'space_key': 'TEST',
                'storage': '<p>hello $x$</p>',
                'raw': {'version': {'when': '2026-01-01T00:00:00.000Z'}}}
        with patch.object(self.exporter, 'fetch_page', return_value=page), \
             patch.object(self.exporter, 'get_child_pages', return_value=[]):
            md_path = self.exporter.export_page('5')
        md_path = Path(self.tmp.name) / '测试页' / '测试页.md'
        self.assertTrue(md_path.exists())
        text = md_path.read_text(encoding='utf-8')
        self.assertIn('title: "测试页"', text)
        self.assertIn('math: true', text)
        self.assertIn('hello', text)

    def test_export_saves_storage_debug(self):
        # 导出时每页原始 storage 保存到 logs/export/<时间戳>/<page_id>_<标题>.html
        page = {'page_id': '5', 'title': '测试页', 'version': 3, 'space_key': 'TEST',
                'storage': '<p>原始内容</p>',
                'raw': {'version': {'when': '2026-01-01T00:00:00.000Z'}}}
        with patch.object(self.exporter, 'fetch_page', return_value=page), \
             patch.object(self.exporter, 'get_child_pages', return_value=[]):
            self.exporter.export_page('5')
        export_dir = Path(self.tmp.name) / 'logs' / 'export'
        self.assertTrue(export_dir.exists())
        files = list(export_dir.glob('*/*.html'))
        self.assertEqual(len(files), 1)
        self.assertIn('5_测试页.html', files[0].name)
        self.assertIn('原始内容', files[0].read_text(encoding='utf-8'))

    def test_recursive_off_skips_children(self):
        page = {'page_id': '5', 'title': '父页', 'version': 1, 'space_key': 'TEST',
                'storage': '<p>parent</p>', 'raw': {'version': {'when': ''}}}
        with patch.object(self.exporter, 'recursive', False), \
             patch.object(self.exporter, 'fetch_page', return_value=page), \
             patch.object(self.exporter, 'get_child_pages') as gc:
            self.exporter.export_page('5')
        gc.assert_not_called()

    def test_recursive_on_exports_children(self):
        page1 = {'page_id': '5', 'title': '父页', 'version': 1, 'space_key': 'TEST',
                 'storage': '<p>parent</p>', 'raw': {'version': {'when': ''}}}
        page2 = {'page_id': '6', 'title': '子页', 'version': 1, 'space_key': 'TEST',
                 'storage': '<p>child</p>', 'raw': {'version': {'when': ''}}}
        with patch.object(self.exporter, 'fetch_page', side_effect=[page1, page2]), \
             patch.object(self.exporter, 'get_child_pages',
                          side_effect=[[('6', '子页')], []]):
            self.exporter.export_page('5')
        root = Path(self.tmp.name)
        self.assertTrue((root / '父页' / '父页.md').exists())
        self.assertTrue((root / '父页' / '子页' / '子页.md').exists())

    def test_recursive_duplicate_sibling_titles_use_page_id_prefix(self):
        parent = {'page_id': '5', 'title': '父页', 'version': 1,
                  'space_key': 'TEST', 'storage': '<p>parent</p>',
                  'raw': {'version': {'when': ''}}}
        child1 = {'page_id': '6', 'title': '同名', 'version': 1,
                  'space_key': 'TEST', 'storage': '<p>one</p>',
                  'raw': {'version': {'when': ''}}}
        child2 = {'page_id': '7', 'title': '同名', 'version': 1,
                  'space_key': 'TEST', 'storage': '<p>two</p>',
                  'raw': {'version': {'when': ''}}}
        with patch.object(self.exporter, 'fetch_page',
                          side_effect=[parent, child1, child2]), \
             patch.object(self.exporter, 'get_child_pages',
                          side_effect=[[('6', '同名'), ('7', '同名')], [], []]):
            self.exporter.export_page('5')
        root = Path(self.tmp.name) / '父页'
        self.assertTrue((root / '6_同名' / '同名.md').exists())
        self.assertTrue((root / '7_同名' / '同名.md').exists())
        self.assertFalse((root / '同名').exists())
        self.assertEqual(len(self.exporter.name_conflicts), 1)

    def test_name_conflicts_are_printed_in_summary(self):
        self.exporter.name_conflicts = [{
            'title': '同名', 'page_ids': ('6', '7'),
            'parent': Path(self.tmp.name),
        }]
        with patch('builtins.print') as output:
            self.exporter._print_summary()
        rendered = '\n'.join(str(call.args[0]) for call in output.call_args_list)
        self.assertIn('目录重名: 1 组', rendered)
        self.assertIn('6, 7', rendered)

    def test_space_duplicate_titles_all_use_page_id_prefix(self):
        page1 = {'page_id': '6', 'title': '同名', 'version': 1,
                 'space_key': 'TEST', 'storage': '<p>one</p>',
                 'raw': {'version': {'when': ''}}}
        page2 = {'page_id': '7', 'title': '同名', 'version': 1,
                 'space_key': 'TEST', 'storage': '<p>two</p>',
                 'raw': {'version': {'when': ''}}}
        with patch('md_export.collect_space_pages', return_value=[
                ('6', '同名', 1), ('7', '同名', 1)]), \
             patch.object(self.exporter, 'fetch_page',
                          side_effect=[page1, page2]):
            self.assertTrue(self.exporter.export_space('TEST'))
        root = Path(self.tmp.name)
        self.assertTrue((root / '6_同名' / '同名.md').exists())
        self.assertTrue((root / '7_同名' / '同名.md').exists())
        self.assertFalse((root / '同名').exists())
        self.assertEqual(len(self.exporter.name_conflicts), 1)

    def test_sanitized_title_collision_uses_page_id_prefix(self):
        plans = self.exporter._plan_page_directories(
            [('6', 'A/B'), ('7', 'AB')], Path(self.tmp.name))
        self.assertEqual(plans, {'6': '6_AB', '7': '7_AB'})
        self.assertEqual(self.exporter.name_conflicts[0]['page_ids'], ('6', '7'))


class TestMathCompatibilityIntegration(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patches = ExitStack()
        self.addCleanup(patches.close)
        for module in ('md_import', 'math_upgrade'):
            patches.enter_context(patch(module + '.load_config', return_value=MOCK_CFG))
            patches.enter_context(patch(module + '.SKILL_ROOT', self.tmp.name))
        self.importer = MarkdownImporter()
        self.updater = ConfluenceMathUpdater()
        self.addCleanup(self.importer.close)
        self.addCleanup(self.updater.close)

    def test_color_argument_risk_blocks_all_shared_conversion_paths(self):
        source = Path(self.tmp.name) / 'color.md'
        content = br'${\color{blue}\tilde x}$'
        source.write_bytes(content)
        self.assertEqual(review_markdown(source, source.parent / 'review')['status'], REVIEW_BLOCKED)
        with self.assertRaises(MathCompatibilityError):
            self.importer._convert_md_to_storage(content.decode('utf-8'))
        before = build_block_template('left').format(content=r'{\color{blue}\tilde x}')
        after, stats = self.updater.convert_math(before)
        self.assertFalse(self.updater.verify(before, after, stats)[0])
        self.assertEqual(source.read_bytes(), content)

    def test_expanded_dependencies_share_preflight_import_and_native_upgrade(self):
        tex = r'a\geqq b'
        environment = r'\begin{smallmatrix}a&b\\c&d\end{smallmatrix}'
        content = ('$' + tex + '$\n\n$$\n' + environment + '\n$$\n').encode('utf-8')
        source = Path(self.tmp.name) / 'extensions.md'
        source.write_bytes(content)
        review = review_markdown(source, source.parent / 'review')
        self.assertEqual(review['status'], REVIEW_CLEAN)
        self.assertEqual(review['candidate_bytes'], content)
        self.assertTrue(review['report']['math_compatibility']['changes'])
        storage = self.importer._convert_md_to_storage(content.decode('utf-8'))
        self.assertIn(r'\require{AMSsymbols} ' + tex, storage)
        self.assertIn('<![CDATA[' + r'\require{AMSmath} ' + environment + ']]>', storage)
        self.assertTrue(validate_storage(review, storage, 'literal')[0])
        self.assertEqual(source.read_bytes(), content)
        before = build_block_template('left').format(content=environment)
        after, stats = self.updater.convert_math(before)
        self.assertIn(r'\require{AMSmath} ' + environment, after)
        self.assertTrue(self.updater.verify(before, after, stats)[0])
        self.assertEqual(self.updater.convert_math(after)[0], after)

    def test_complex_columns_block_preflight_and_single_import(self):
        source = Path(self.tmp.name) / 'columns.md'
        content = br'$$\begin{array}[t]{p{2cm}r}a&b\end{array}$$'
        source.write_bytes(content)
        review = review_markdown(source, source.parent / 'review')
        self.assertEqual(review['status'], REVIEW_BLOCKED)
        self.assertEqual(source.read_bytes(), content)
        self.importer.preflight_review = False
        with patch.object(self.importer, '_find_page_by_title') as lookup, \
             patch.object(self.importer, '_create_page') as create, \
             patch.object(self.importer, '_update_page') as update:
            self.assertFalse(self.importer.import_markdown(source))
        lookup.assert_not_called()
        create.assert_not_called()
        update.assert_not_called()

    def test_late_environment_declaration_blocks_tree_before_writes(self):
        root = Path(self.tmp.name) / 'Book'
        child = root / 'Child'
        child.mkdir(parents=True)
        (root / 'Book.md').write_bytes(br'$a\geqq b$')
        (child / 'Child.md').write_bytes(
            br'$$\begin{CD}A @>f>> B\end{CD}\require{AMScd}$$')
        self.importer.tree_import = True
        self.importer._page_records = []
        with patch.object(self.importer, '_execute_plan') as execute:
            self.assertFalse(self.importer.import_tree(root, yes=True))
        execute.assert_not_called()

    def test_new_review_rule_blocks_native_upgrade_and_confirmation(self):
        before = build_block_template('left').format(content=r'\underbracket{a+b}')
        page = {'page_id': '7', 'title': 'T', 'version': 4, 'storage': before}
        with patch.object(self.updater, 'fetch_page', return_value=page), \
             patch.object(self.updater, 'update_page') as update:
            self.assertFalse(self.updater.process_single('7')[0])
        update.assert_not_called()
        after, stats = self.updater.convert_math(before)
        folder = self.updater.save_debug(page, before, after, stats)
        with patch.object(self.updater, 'fetch_page', return_value=page), \
             patch.object(self.updater, 'update_page') as update:
            self.assertFalse(self.updater.confirm_update(folder))
        update.assert_not_called()

    def test_import_normalizes_formula_payload_without_changing_source(self):
        source = r'$\dfrac{1}{2}+\operatorname{rank}A$'
        storage = self.importer._convert_md_to_storage(source)
        self.assertNotIn(r'\dfrac', storage)
        self.assertIn(r'{\displaystyle\frac{1}{2}}', storage)
        self.assertIn(r'\mathop{\mathrm{rank}}\nolimits A', storage)
        self.assertEqual(source, r'$\dfrac{1}{2}+\operatorname{rank}A$')


    def test_matrix_brace_preflight_import_upgrade_share_rule_without_source_edits(self):
        tex = r'\left\{\begin{matrix}a\\b\end{matrix}\right.'
        fixed_tex = r'\left\lbrace\begin{matrix}a\\b\end{matrix}\right.'
        source = Path(self.tmp.name) / 'matrix-brace.md'
        content = ('# T\n\n$$\n' + tex + '\n$$\n').encode('utf-8')
        source.write_bytes(content)
        review = review_markdown(source, source.parent / 'review')
        self.assertEqual(review['status'], REVIEW_CLEAN)
        self.assertEqual(review['candidate_bytes'], content)
        self.assertTrue(review['report']['math_compatibility']['changes'])
        storage = self.importer._convert_md_to_storage(content.decode('utf-8'))
        self.assertIn(fixed_tex, storage)
        self.assertNotIn(tex, storage)
        self.importer.preflight_review = True
        prepared = self.importer._prepare_upload_target(source)
        self.assertEqual(Path(prepared[0]), source)
        self.assertEqual(source.read_bytes(), content)
        self.assertFalse((source.parent / 'matrix-brace__修复.md').exists())
        native = build_block_template('left').format(content=tex)
        after, stats = self.updater.convert_math(native)
        self.assertIn(fixed_tex, after)
        self.assertTrue(self.updater.verify(native, after, stats)[0])
        self.assertEqual(self.updater.convert_math(after)[0], after)

    def test_matrix_brace_storage_validation_rejects_unconverted_payload(self):
        tex = r'\left\{\begin{matrix}a\\b\end{matrix}\right.'
        source = Path(self.tmp.name) / 'matrix-brace.md'
        source.write_bytes(('$$' + tex + '$$').encode('utf-8'))
        review = review_markdown(source, source.parent / 'review')
        native = build_block_template('left').format(content=tex)
        self.assertFalse(validate_storage(review, native, 'literal')[0])
        review = review_markdown(source, source.parent / 'review')
        fixed, report = normalize_math_storage(native)
        self.assertTrue(report['passed'])
        self.assertTrue(validate_storage(review, fixed, 'literal')[0])

    def test_upgrade_repairs_existing_native_macro_and_is_idempotent(self):
        source = build_block_template('left').format(content=r'\dfrac{a}{b}')
        after, stats = self.updater.convert_math(source)
        self.assertNotIn(r'\dfrac', after)
        self.assertTrue(self.updater.verify(source, after, stats)[0])
        again, _stats = self.updater.convert_math(after)
        self.assertEqual(again, after)

    def test_preflight_reports_special_matrix_without_rewriting_markdown(self):
        source = Path(self.tmp.name) / 'matrix.md'
        content = 'Matrix\n\n$$\\begin{array}{cc}\n\\multicolumn{2}{c}{x}\\\\\ny&z\\end{array}$$\n'
        source.write_bytes(content.encode('utf-8'))
        result = review_markdown(source, Path(self.tmp.name) / 'review')
        self.assertFalse(result['passed'])
        self.assertEqual(result['candidate_text'], content)
        self.assertEqual(source.read_text(encoding='utf-8'), content)
        issue = next(i for i in result['report']['issues']
                     if i['rule_id'] == 'MATH_COMPAT_REVIEW_REQUIRED')
        self.assertEqual((issue['line'], issue['column']), (4, 1))

    def test_safe_compatibility_does_not_trigger_a_repair_copy(self):
        source = Path(self.tmp.name) / 'clean.md'
        content = br'$\dfrac{1}{2}+\geqslant x$'
        source.write_bytes(content)
        self.importer.preflight_review = True
        prepared = self.importer._prepare_upload_target(source)
        self.assertEqual(Path(prepared[0]), source)
        self.assertEqual(source.read_bytes(), content)
        self.assertFalse((source.parent / 'clean__修复.md').exists())
        review = review_markdown(source, source.parent / 'review')
        self.assertEqual(review['status'], REVIEW_CLEAN)
        self.assertEqual(review['report']['format_status'], REVIEW_CLEAN)
        self.assertTrue(review['report']['math_compatibility']['changes'])
        self.assertEqual(review['report']['math_compatibility']['renderer_validation'], 'not_run')

    def test_literal_heading_and_code_are_not_formula_payloads(self):
        source = '# Title $\\dfrac12$\n\n`$\\dfrac12$`\n\n$\\dfrac12$'
        storage = self.importer._convert_md_to_storage(source)
        self.assertIn(r'$\dfrac12$', storage)
        self.assertEqual(storage.count(r'{\displaystyle\frac12}'), 1)
        self.importer.heading_math_mode = 'mathinline'
        storage = self.importer._convert_md_to_storage(source)
        self.assertEqual(storage.count(r'{\displaystyle\frac12}'), 2)

    def test_preflight_heading_mode_matches_conversion(self):
        source = Path(self.tmp.name) / 'heading.md'
        source.write_bytes(br'# Title $\wideparen{a+b}$')
        literal = review_markdown(source, source.parent / 'literal')
        self.assertTrue(literal['passed'])
        native = review_markdown(source, source.parent / 'native', 'mathinline')
        self.assertFalse(native['passed'])
        self.importer.heading_math_mode = 'mathinline'
        with self.assertRaises(MathCompatibilityError):
            self.importer._convert_md_to_storage(source.read_text(encoding='utf-8'))

    def test_preflight_reports_original_column_after_spaced_delimiter(self):
        source = Path(self.tmp.name) / 'spaced.md'
        source.write_bytes(b'Example\n\ntext $  \\cline{1-2} $')
        result = review_markdown(source, source.parent / 'review')
        issue = result['report']['math_compatibility']['issues'][0]
        self.assertEqual((issue['line'], issue['column']), (3, 9))

    def test_storage_validation_rejects_unconverted_known_command(self):
        source = Path(self.tmp.name) / 'clean.md'
        source.write_bytes(br'$$\dfrac12$$')
        result = review_markdown(source, source.parent / 'review')
        old = build_block_template('left').format(content=r'\dfrac12')
        self.assertFalse(validate_storage(result, old, 'literal')[0])
        result = review_markdown(source, source.parent / 'review')
        fixed, _ = normalize_math_storage(old)
        self.assertTrue(validate_storage(result, fixed, 'literal')[0])

    def test_compatibility_location_uses_source_before_emphasis_repair(self):
        source = Path(self.tmp.name) / 'emphasis.md'
        content = r'$a<em>b</em>+\cline{1-2}$'
        source.write_bytes(content.encode('utf-8'))
        result = review_markdown(source, source.parent / 'review')
        issue = result['report']['math_compatibility']['issues'][0]
        self.assertEqual((issue['line'], issue['column']),
                         (1, content.index(r'\cline') + 1))
        self.assertEqual(source.read_text(encoding='utf-8'), content)

    def test_single_import_blocks_before_network_when_preflight_is_off(self):
        source = Path(self.tmp.name) / 'bad.md'
        source.write_bytes(br'$$\multicolumn{2}{c}{x}$$')
        with patch.object(self.importer, '_find_page_by_title') as lookup, \
             patch.object(self.importer, '_create_page') as create, \
             patch.object(self.importer, '_update_page') as update:
            self.assertFalse(self.importer.import_markdown(source))
        lookup.assert_not_called()
        create.assert_not_called()
        update.assert_not_called()

    def test_tree_preconversion_blocks_all_writes_when_child_is_unsupported(self):
        root = Path(self.tmp.name) / 'Book'
        child = root / 'Child'
        child.mkdir(parents=True)
        (root / 'Book.md').write_bytes(br'$$\dfrac12$$')
        (child / 'Child.md').write_bytes(br'$$\cline{1-2}$$')
        self.importer.tree_import = True
        self.importer._page_records = []
        with patch.object(self.importer, '_execute_plan') as execute:
            self.assertFalse(self.importer.import_tree(root, yes=True))
        execute.assert_not_called()

    def test_native_upgrade_updates_once_and_then_skips(self):
        before = build_block_template('left').format(content=r'\operatorname{rank}A')
        page = {'page_id': '7', 'title': 'T', 'version': 4,
                'space_key': 'TEST', 'storage': before}
        with patch.object(self.updater, 'fetch_page', return_value=page), \
             patch.object(self.updater, 'update_page', return_value=5) as update:
            self.assertTrue(self.updater.process_single('7')[0])
            page.update(storage=update.call_args.args[1], version=5)
            self.assertTrue(self.updater.process_single('7')[0])
        self.assertEqual(update.call_count, 1)

    def test_unsupported_native_macro_cannot_skip_verification(self):
        before = build_block_template('left').format(content=r'\cline{1-2}')
        page = {'page_id': '7', 'title': 'T', 'version': 4, 'storage': before}
        with patch.object(self.updater, 'fetch_page', return_value=page), \
             patch.object(self.updater, 'update_page') as update:
            passed, report = self.updater.process_single('7')
        self.assertFalse(passed)
        self.assertIn('人工复核', report)
        update.assert_not_called()

    def test_confirmation_rejects_unconverted_debug_candidate(self):
        before = build_block_template('left').format(content=r'\dfrac12')
        page = {'page_id': '7', 'title': 'T', 'version': 4, 'storage': before}
        after, stats = self.updater.convert_math(before)
        folder = self.updater.save_debug(page, before, after, stats)
        (Path(folder) / 'after.html').write_bytes(before.encode('utf-8'))
        with patch.object(self.updater, 'fetch_page', return_value=page), \
             patch.object(self.updater, 'update_page') as update:
            self.assertFalse(self.updater.confirm_update(folder))
        update.assert_not_called()


class TestMathCompatibilityRules(unittest.TestCase):

    def test_ams_symbol_dependencies_keep_distinct_inequality_glyphs(self):
        for source in (r'a\geqq b', r'a\leqq b', r'a\lesssim b',
                       r'\nexists x', r'a\ngeq b', r'\therefore x',
                       r'\checkmark', r'\ulcorner x\urcorner', r'\Box+\Diamond'):
            with self.subTest(source=source):
                expected = r'\require{AMSsymbols} ' + source
                result = assess_formula(source)
                self.assertEqual(result['text'], expected)
                self.assertFalse(result['issues'])
                self.assertEqual(assess_formula(expected)['text'], expected)
                self.assertFalse(assess_formula(expected)['changes'])
        core = r'a\geq b+a\leq b+A\rightleftharpoons B'
        self.assertEqual(assess_formula(core)['text'], core)

    def test_added_extension_families_keep_formula_payload(self):
        cases = (
            ('AMSmath', r'\tfrac12+\cfrac{1}{x}+\genfrac{(}{)}{0pt}{}{n}{k}'),
            ('AMSmath', r'\tbinom{n}{k}+\dbinom{n}{k}+A\xleftarrow[f]{g}B'),
            ('AMSmath', r'\iiiint_V f+\idotsint_V g+\sideset{_1^2}{_3^4}\sum x'),
            ('AMSmath', r'\injlim_n A+\projlim_n B+\varliminf_n x+\varlimsup_n y'),
            ('AMSmath', r'\varinjlim_n A+\varprojlim_n B+a\nobreakspace b'
                        r'+a\negmedspace b+a\negthickspace b'),
            ('cancel', r'\bcancel{x}+\xcancel{y}+\cancelto{0}{z}'),
            ('extpfeil', r'A\xtwoheadrightarrow{f}B\xtwoheadleftarrow{g}C'
                         r'\xmapsto{h}D\xlongequal{k}E\xtofrom{m}F'),
            ('enclose', r'\enclose{circle}{x}'),
            ('AMScd', r'\minCDarrowwidth{3em}\minCDarrowheight{2em}'
                      r'\begin{CD}A @>f>> B\end{CD}'),
        )
        for extension, source in cases:
            with self.subTest(extension=extension, source=source):
                expected = r'\require{' + extension + '} ' + source
                result = assess_formula(source)
                self.assertEqual(result['text'], expected)
                self.assertFalse(result['issues'])
                self.assertFalse(assess_formula(expected)['changes'])

    def test_environment_dependencies_are_declared_once(self):
        for extension, source in (
                ('AMSmath', r'\begin{smallmatrix}a&b\\c&d\end{smallmatrix}'),
                ('AMSmath', r'\sum_{\begin{subarray}{c}i\\j\end{subarray}}a_{ij}'),
                ('AMScd', '\\begin % note\n{CD}A @>f>> B\\end{CD}')):
            with self.subTest(source=source):
                expected = r'\require{' + extension + '} ' + source
                result = assess_formula(source)
                self.assertEqual(result['text'], expected)
                self.assertFalse(result['issues'])
                self.assertEqual(assess_formula(expected)['text'], expected)
        source = (r'\begin{smallmatrix}a\end{smallmatrix}'
                  r'+\begin{subarray}{c}b\end{subarray}')
        self.assertEqual(assess_formula(source)['text'].count(r'\require{AMSmath}'), 1)

    def test_added_dependency_scan_preserves_comments_escapes_and_prefixes(self):
        source = ('% \\geqq \\begin{CD}\n'
                  + r'\\geqq+\geqqSuffix+\\begin{CD}'
                  + r'+\begin{smallmatrixExtra}x\end{smallmatrixExtra}')
        result = assess_formula(source)
        self.assertEqual(result['text'], source)
        self.assertFalse(result['issues'])
        commented_declaration = '% \\require{AMSsymbols}\n' + r'a\geqq b'
        self.assertEqual(assess_formula(commented_declaration)['text'],
                         r'\require{AMSsymbols} ' + commented_declaration)

    def test_late_declarations_block_and_report_original_offsets(self):
        sources = (
            r'\dfrac12+\geqq\require{AMSsymbols}',
            r'\begin{smallmatrix}x\end{smallmatrix}\require{AMSmath}',
            r'\begin{CD}A @>f>> B\end{CD}\require{AMScd}',
            r'\vline\require{AMSmath}\require{mediawiki-texvc}',
        )
        for source in sources:
            with self.subTest(source=source):
                result = assess_formula(source)
                self.assertTrue(result['issues'])
                self.assertEqual(result['text'], source)
                self.assertFalse(result['changes'])
                for issue in result['issues']:
                    self.assertTrue(source[issue['offset']:].startswith(r'\require'))
                    self.assertIn('首次使用', issue['message'])
        source = sources[0]
        result = assess_formula(source)
        self.assertTrue(result['issues'])
        self.assertEqual(result['issues'][0]['offset'], source.index(r'\require'))

    def test_leading_duplicate_and_nested_declarations_are_preserved(self):
        for source in (
                r'\require{AMSsymbols}a\geqq b\require{AMSsymbols}',
                r'\require{{AMSsymbols}}a\geqq b',
                '\\require % note\n{AMSsymbols}a\\geqq b',
                r'\require{AMSmath}\begin{smallmatrix}x\end{smallmatrix}'):
            with self.subTest(source=source):
                result = assess_formula(source)
                self.assertEqual(result['text'], source)
                self.assertFalse(result['issues'])
                self.assertFalse(result['changes'])
        source = r'\operatorname{rank}\require{AMSmath}\operatorname{a-b}'
        expected = r'\mathop{\mathrm{rank}}\nolimits \require{AMSmath}\operatorname{a-b}'
        result = assess_formula(source)
        self.assertEqual(result['text'], expected)
        self.assertFalse(result['issues'])

    def test_complex_array_columns_block_without_partial_rewrites(self):
        for alignment, columns in (('', 'p{2cm}c'), ('[t]', 'c@{+}r'),
                                   ('[b]', '*{2}{lr}'), ('[c]', '@{}cc@{}'),
                                   ('', '*2{c}'), ('[t]', 'c@x r'), ('', r'c@\,r')):
            source = (r'\dfrac12+\begin{array}' + alignment + '{' + columns
                      + r'}a&b\\c&d\end{array}')
            with self.subTest(source=source):
                result = assess_formula(source)
                self.assertTrue(result['issues'])
                self.assertEqual(result['text'], source)
                self.assertFalse(result['changes'])
                self.assertEqual(result['issues'][0]['offset'],
                                 source.index('{' + columns + '}'))

    def test_simple_array_columns_keep_comments_and_optional_alignment(self):
        for source in (
                r'\begin{array}{c|r:l}a&b&c\end{array}',
                r'\begin{array}[t]{lr}a&b\end{array}',
                '\\begin % p{bad}\n{array} % @{}\n[b]{l% *{2}{c}\nr}a&b\\end{array}'):
            with self.subTest(source=source):
                result = assess_formula(source)
                self.assertEqual(result['text'], source)
                self.assertFalse(result['issues'])
        for source in (r'\begin{array}[t', r'\begin{array}{p{2cm}c'):
            with self.subTest(source=source):
                result = assess_formula(source)
                self.assertTrue(result['issues'])
                self.assertEqual(result['text'], source)

    def test_verified_unsupported_commands_and_custom_environments_need_review(self):
        for command in (
                r'\multirow{2}{*}{x}', r'\underbracket{a+b}', r'\mathbbm{R}',
                r'\documentclass{article}', r'\usepackage{amsmath}',
                r'\newenvironment{foo}{}{}', r'\renewenvironment{foo}{}{}'):
            source = r'\dfrac12+' + command
            with self.subTest(source=source):
                result = assess_formula(source)
                self.assertTrue(result['issues'])
                self.assertEqual(result['text'], source)
                self.assertFalse(result['changes'])
                self.assertEqual(result['issues'][0]['offset'], source.index(command))

    def test_review_commands_in_comments_and_escaped_controls_are_ignored(self):
        source = ('% \\multirow \\newenvironment \\begin{array}{p{2cm}}\n'
                  + r'\\multirow+\multirowExtra+\\newenvironment'
                  + r'+\\begin{array}{p{2cm}}')
        result = assess_formula(source)
        self.assertEqual(result['text'], source)
        self.assertFalse(result['issues'])

    def test_mediawiki_declaration_reports_condition_without_claiming_rendered(self):
        for source in (r'\oiint_C f', r'a\vline b'):
            with self.subTest(source=source):
                result = assess_formula(source)
                self.assertIn(r'\require{mediawiki-texvc}', result['text'])
                self.assertFalse(result['issues'])
                message = ' '.join(c['message'] for c in result['changes'])
                self.assertIn('预载', message)
                self.assertIn('Safe', message)
                self.assertEqual(result['renderer_validation'], 'not_run')
                again = assess_formula(result['text'])
                self.assertEqual(again['text'], result['text'])
                self.assertFalse(again['changes'])
                self.assertEqual(again['renderer_validation'], 'not_run')

    def test_supported_autoload_plugin_aliases_and_color_are_not_rewritten(self):
        for source in (r'\boldsymbol{x}+\verb|x_y|', r'\bm{x}+\qty(x)',
                       r'\SI{12}{\metre}+\num{1e4}', r'x\coloneqq y',
                       r'\color{red}{x}+y', r'\textcolor{blue}{x}'):
            with self.subTest(source=source):
                result = assess_formula(source)
                self.assertEqual(result['text'], source)
                self.assertFalse(result['changes'])
                self.assertFalse(result['issues'])
                self.assertEqual(result['renderer_validation'], 'not_run')

    def test_new_dependency_storage_preserves_identity_and_xml_encoding(self):
        tex = r'a\geqq b+&amp;+]]>'
        encoded = html.escape(tex, quote=False)
        cdata = '<![CDATA[' + tex.replace(']]>', ']]]]><![CDATA[>') + ']]>'
        inline = ('<ac:structured-macro ac:name="mathinline" ac:macro-id="inline-id">'
                  '<ac:parameter ac:name="body">' + encoded + '</ac:parameter>'
                  '</ac:structured-macro>')
        block = ('<ac:structured-macro ac:name="mathblock" ac:macro-id="block-id">'
                 '<ac:parameter ac:name="alignment">left</ac:parameter>'
                 '<ac:plain-text-body>' + cdata + '</ac:plain-text-body>'
                 '</ac:structured-macro>')
        prefix, suffix = '<p>Keep &amp; x</p><!-- ' + inline + ' -->', '<hr/>'
        source = prefix + inline + block + suffix
        expected = (prefix + inline.replace(encoded, r'\require{AMSsymbols} ' + encoded)
                    + block.replace('<![CDATA[', '<![CDATA[' + r'\require{AMSsymbols} ', 1)
                    + suffix)
        fixed, report = normalize_math_storage(source)
        self.assertEqual(fixed, expected)
        self.assertEqual(report['changed_formulas'], 2)
        self.assertTrue(report['passed'])
        self.assertEqual(normalize_math_storage(fixed)[0], fixed)

    def test_rule_document_is_directly_routed_for_import_upgrade_and_maintenance(self):
        root = Path(__file__).resolve().parents[2]
        entry = (root / 'SKILL.md').read_text(encoding='utf-8')
        rule_path = 'references/math-compatibility-rules.md'
        row = next(line for line in entry.splitlines() if rule_path in line)
        for required in ('Markdown 导入', '公式升级', '维护', '不受预审开关影响'):
            self.assertIn(required, row)
        rules = (root / rule_path).read_text(encoding='utf-8')
        self.assertIn('强制读取条件', rules)
        self.assertIn('完整读取', rules)
        self.assertIn('renderer_validation=not_run', rules)


    def test_matrix_brace_workaround_preserves_real_coefficient_formula(self):
        source = (
            r'\left\{\begin{matrix}\overline{C}_n^m\\\overline{S}_n^m\end{matrix}\right.'
            + '\n' + r'=\sqrt{\frac{(1+\delta_m)(n+m)!}{2(2n+1)(n-m)!}}'
            + '\n' + r'\left\{\begin{matrix}C_n^m\\S_n^m\end{matrix}\right.')
        expected = (
            r'\left\lbrace\begin{matrix}\overline{C}_n^m\\\overline{S}_n^m\end{matrix}\right.'
            + '\n' + r'=\sqrt{\frac{(1+\delta_m)(n+m)!}{2(2n+1)(n-m)!}}'
            + '\n' + r'\left\lbrace\begin{matrix}C_n^m\\S_n^m\end{matrix}\right.')
        result = assess_formula(source)
        self.assertEqual(result['text'], expected)
        self.assertFalse(result['issues'])
        self.assertEqual([c['rule_id'] for c in result['changes']],
                         ['MATH_COMPAT_MATRIX_LBRACE'] * 2)
        self.assertEqual([c['offset'] for c in result['changes']],
                         [0, source.rindex(r'\left')])
        again = assess_formula(expected)
        self.assertEqual(again['text'], expected)
        self.assertFalse(again['changes'])
        self.assertEqual(again['renderer_validation'], 'not_run')

    def test_matrix_brace_matches_nested_environment_scope(self):
        cases = {
            r'\left\{\begin{matrix}\left\{\begin{matrix}a\\b\end{matrix}\right.\\c\end{matrix}\right.':
                r'\left\lbrace\begin{matrix}\left\lbrace\begin{matrix}a\\b\end{matrix}\right.\\c\end{matrix}\right.',
            r'\left\{\begin{matrix}\begin{array}{c}a\\b\end{array}\\c\end{matrix}\right.':
                r'\left\lbrace\begin{matrix}\begin{array}{c}a\\b\end{array}\\c\end{matrix}\right.',
        }
        for source, expected in cases.items():
            with self.subTest(source=source):
                self.assertEqual(assess_formula(source)['text'], expected)

    def test_matrix_brace_leaves_other_delimiters_and_environments_unchanged(self):
        for source in (
                r'\left\{x\right.',
                r'\left\{\begin{matrix}a\\b\end{matrix}\right\}',
                r'\left\{\begin{array}{c}a\\b\end{array}\right.',
                r'\left\lbrace\begin{matrix}a\\b\end{matrix}\right.',
                r'\leftover\{\begin{matrix}a\\b\end{matrix}\right.'):
            with self.subTest(source=source):
                result = assess_formula(source)
                self.assertEqual(result['text'], source)
                self.assertFalse(result['changes'])

    def test_matrix_brace_skips_comments_and_escaped_controls(self):
        literal = r'\left\{\begin{matrix}a\\b\end{matrix}\right.'
        prefix = '% ' + literal + '\n' + r'\\left\{\begin{matrix}a\\b\end{matrix}\right.' + '\n'
        active = ('\\left % keep\n\\{\\begin{matrix}a% \\end{matrix}\\right.\n'
                  '\\\\b\\end{matrix}\\right.')
        expected = ('\\left % keep\n\\lbrace\\begin{matrix}a% \\end{matrix}\\right.\n'
                    '\\\\b\\end{matrix}\\right.')
        self.assertEqual(assess_formula(prefix + active)['text'], prefix + expected)

    def test_matrix_brace_nested_in_fraction_keeps_displaystyle_scope(self):
        source = r'\dfrac{\left\{\begin{matrix}a\\b\end{matrix}\right.}{c}+d'
        expected = r'{\displaystyle\frac{\left\lbrace\begin{matrix}a\\b\end{matrix}\right.}{c}}+d'
        self.assertEqual(assess_formula(source)['text'], expected)

    def test_matrix_brace_unresolved_structures_keep_whole_formula(self):
        for source in (
                r'\left\{\begin{matrix}a\\b',
                r'\left\{\begin{matrix}a\\b\end{pmatrix}\right.',
                r'\left\{\begin{matrix}\multicolumn{2}{c}{a}\end{matrix}\right.',
                r'\def\lbrace{x}\left\{\begin{matrix}a\end{matrix}\right.'):
            with self.subTest(source=source):
                result = assess_formula(source)
                self.assertTrue(result['issues'])
                self.assertEqual(result['text'], source)
                self.assertFalse(result['changes'])

    def test_matrix_brace_storage_changes_only_native_math_payloads(self):
        tex = r'\left\{\begin{matrix}a\\b\end{matrix}\right.'
        fixed_tex = r'\left\lbrace\begin{matrix}a\\b\end{matrix}\right.'
        block = ('<ac:structured-macro ac:name="mathblock" ac:macro-id="stable-block">'
                 '<ac:parameter ac:name="alignment">left</ac:parameter>'
                 '<ac:plain-text-body><![CDATA[' + tex + ']]></ac:plain-text-body>'
                 '</ac:structured-macro>')
        inline = ('<ac:structured-macro ac:name="mathinline" ac:macro-id="stable-inline">'
                  '<ac:parameter ac:name="body">' + tex + '</ac:parameter>'
                  '</ac:structured-macro>')
        prefix = ('<p>' + tex + '</p><!-- ' + block + ' -->'
                  '<ac:structured-macro ac:name="code"><ac:plain-text-body><![CDATA['
                  + block.replace(']]>', ']]]]><![CDATA[>')
                  + ']]></ac:plain-text-body></ac:structured-macro>'
                  '<ac:structured-macro ac:name="expand"><ac:rich-text-body>')
        suffix = '</ac:rich-text-body></ac:structured-macro><hr/>'
        source = prefix + block + inline + suffix
        fixed, report = normalize_math_storage(source)
        self.assertEqual(fixed, prefix + block.replace(tex, fixed_tex)
                         + inline.replace(tex, fixed_tex) + suffix)
        self.assertEqual(report['formulas'], 2)
        self.assertEqual(report['changed_formulas'], 2)
        self.assertTrue(report['passed'])
        self.assertEqual(normalize_math_storage(fixed)[0], fixed)

    def test_nested_and_unbraced_fractions_keep_scope(self):
        cases = {
            r'\dfrac{1}{\dfrac23}+x': r'{\displaystyle\frac{1}{{\displaystyle\frac23}}}+x',
            r'\dfrac\alpha\beta+x': r'{\displaystyle\frac\alpha\beta}+x',
            r'\dfrac ab+x': r'{\displaystyle\frac ab}+x',
        }
        for source, expected in cases.items():
            with self.subTest(source=source):
                result = assess_formula(source)
                self.assertEqual(result['text'], expected)
                self.assertFalse(result['issues'])

    def test_operator_boundary_star_and_accent(self):
        cases = {
            r'\operatorname{rank}A': r'\mathop{\mathrm{rank}}\nolimits A',
            r'\operatorname*{argmax}_{x}': r'\mathop{\mathrm{argmax}} _{x}',
            r'\operatorname{B\acute{e}zier}': r'\mathop{\mathrm{B\acute{e}zier}}\nolimits ',
        }
        for source, expected in cases.items():
            with self.subTest(source=source):
                self.assertEqual(assess_formula(source)['text'], expected)

    def test_complex_operator_and_explicit_limits_keep_ams_semantics(self):
        for source in (r'\operatorname{a-b}', r'\operatorname{rank}\limits_A',
                       r'\operatorname*{foo}\nolimits_A'):
            with self.subTest(source=source):
                self.assertEqual(assess_formula(source)['text'], r'\require{AMSmath} ' + source)

    def test_extensions_are_explicit_and_idempotent(self):
        source = r'\lVert x\rVert+\geqslant y+\oiint x+\vline+\cancel{x}'
        fixed = assess_formula(source)['text']
        for name in ('AMSmath', 'AMSsymbols', 'mediawiki-texvc', 'cancel'):
            self.assertEqual(fixed.count(r'\require{' + name + '}'), 1)
        self.assertEqual(assess_formula(fixed)['text'], fixed)
        present = r'\require {AMSmath}\lVert x\rVert'
        self.assertEqual(assess_formula(present)['text'], present)

    def test_comments_escapes_and_command_prefixes_are_not_rewritten(self):
        source = '% \\dfrac12 \\multicolumn{x}\n' + r'\\dfrac12+\dfracfoo+\% x'
        result = assess_formula(source)
        self.assertEqual(result['text'], source)
        self.assertFalse(result['issues'])
        source = '% \\require{AMSsymbols}\n\\geqslant'
        self.assertTrue(assess_formula(source)['text'].startswith(r'\require{AMSsymbols}'))

    def test_comments_between_fraction_arguments_are_retained(self):
        source = '\\dfrac% comment\n{a}% comment\n{b}+x'
        self.assertEqual(assess_formula(source)['text'],
                         '{\\displaystyle\\frac% comment\n{a}% comment\n{b}}+x')

    def test_known_symbol_replacements_preserve_meaning(self):
        result = assess_formula(r'\wideparen{AOB}+\iddots')
        self.assertEqual(result['text'],
                         r'\overset{\mmlToken{mo}[stretchy=true]{⏜}}{AOB}+\mathinner{⋰}')
        self.assertFalse(result['issues'])

    def test_special_structures_malformed_arguments_and_custom_macros_block(self):
        for source in (r'\multicolumn{2}{c}{x}', r'\cline{1-2}', r'\dfrac{a}',
                       r'\wideparen{a+b}', r'\def\dfrac{foo}\dfrac12',
                       r'\newcommand{\foo}{x}\dfrac12'):
            with self.subTest(source=source):
                result = assess_formula(source)
                self.assertTrue(result['issues'])
                self.assertEqual(result['text'], source)
                self.assertFalse(result['changes'])

    def test_unknown_command_is_not_guessed_or_claimed_rendered(self):
        result = assess_formula(r'\applicationSpecific{x}')
        self.assertEqual(result['text'], r'\applicationSpecific{x}')
        self.assertEqual(result['renderer_validation'], 'not_run')

    def test_storage_edits_only_math_payload_even_inside_expand(self):
        macro = ('<ac:structured-macro ac:name="mathinline" ac:macro-id="stable">'
                 '<ac:parameter ac:name="body">\\dfrac{a&amp;b}{c&lt;d}</ac:parameter>'
                 '</ac:structured-macro>')
        prefix = ('<p>原文 $\\dfrac12$ &amp; &lt;keep&gt;</p>'
                  '<ac:structured-macro ac:name="expand"><ac:rich-text-body>')
        suffix = '</ac:rich-text-body></ac:structured-macro><hr/>'
        source = prefix + macro + suffix
        fixed, report = normalize_math_storage(source)
        expected = source.replace(r'\dfrac{a&amp;b}{c&lt;d}',
                                  r'{\displaystyle\frac{a&amp;b}{c&lt;d}}')
        self.assertEqual(fixed, expected)
        self.assertEqual(report['changed_formulas'], 1)
        self.assertEqual(normalize_math_storage(fixed)[0], fixed)

    def test_code_comments_and_cdata_are_not_interpreted_as_macro_markup(self):
        fake = build_block_template('left').format(content=r'\dfrac12')
        source = ('<!-- ' + fake + ' -->' + '<pre>' + fake + '</pre>'
                  '<code>' + fake + '</code><ac:structured-macro ac:name="code">'
                  '<ac:plain-text-body><![CDATA[' + fake.replace(']]>', ']]]]><![CDATA[>')
                  + ']]></ac:plain-text-body></ac:structured-macro>')
        fixed, report = normalize_math_storage(source)
        self.assertEqual(fixed, source)
        self.assertEqual(report['formulas'], 0)

    def test_cdata_is_decoded_once_and_escaped_safely(self):
        macro = ('<ac:structured-macro ac:name="mathblock">'
                 '<ac:plain-text-body><![CDATA[\\dfrac12+&amp;+]]]]><![CDATA[>]]>'
                 '</ac:plain-text-body></ac:structured-macro>')
        fixed, report = normalize_math_storage(macro)
        self.assertIn(r'{\displaystyle\frac12}+&amp;+', fixed)
        self.assertIn(']]]]><![CDATA[>', fixed)
        self.assertTrue(report['passed'])
        self.assertEqual(normalize_math_storage(fixed)[0], fixed)

    def test_invalid_math_body_markup_blocks_without_loss(self):
        macro = ('<ac:structured-macro ac:name="mathinline">'
                 '<ac:parameter ac:name="body"><em>x</em></ac:parameter>'
                 '</ac:structured-macro>')
        fixed, report = normalize_math_storage(macro)
        self.assertEqual(fixed, macro)
        self.assertFalse(report['passed'])


if __name__ == '__main__':
    loader = unittest.TestLoader()
    suite = loader.loadTestsFromModule(sys.modules[__name__])
    suite.addTests(loader.loadTestsFromModule(test_regressions))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    sys.exit(0 if result.wasSuccessful() else 1)
