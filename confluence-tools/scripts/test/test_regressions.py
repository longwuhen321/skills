import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from unittest.mock import patch

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import common
from math_compat import assess_formula
from common import collect_paginated_results
from config_parser import ConfigParseError, parse_config_text
from dependency_check import missing_dependencies
from md_export import ConfluenceExporter
from md_import import (LOOKUP_ERROR, LOOKUP_FOUND, LOOKUP_NOT_FOUND,
                       MarkdownImporter)
from math_upgrade import ConfluenceMathUpdater
from mermaid_diagrams import RESOURCE, diagram_sources
from package_check import inspect_package


MOCK_CFG = {
    'common_config': {
        'confluence_url': 'http://test.invalid:8090',
        'confluence_token': 'fixture-token',
        'toc_target_macro': 'easy_heading',
    },
    'import_config': {
        'space': 'TEST', 'math_align': 'left', 'tree_import': True,
        'fix_hierarchy': 'confirm', 'toc_enabled': True,
        'toc_min_headings': 4, 'preflight_review': False,
        'materialize_root_page': False,
    },
    'upgrade_config': {
        'math_align': 'left', 'auto_update': True, 'ai_verify': False,
        'recursive': True, 'max_depth': 0,
    },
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
    'export_config': {
        'default_page': '', 'output_dir': 'confluence_export',
        'recursive': True, 'space': '',
    },
    'debug_config': {'max_size_mb': 50, 'keep_recent': 20},
}


class FakeResponse:
    def __init__(self, status_code=200, json_data=None, text='', headers=None,
                 chunks=None):
        self.status_code = status_code
        self._json = {} if json_data is None else json_data
        self.text = text
        self.headers = headers or {}
        self.ok = status_code < 400
        self._chunks = chunks or []

    def json(self):
        return self._json

    def raise_for_status(self):
        if self.status_code >= 400:
            err = requests.HTTPError(f'HTTP {self.status_code}: {self.text}')
            err.response = self
            raise err

    def iter_content(self, chunk_size=8192):
        yield from self._chunks


def mermaid_view(sources, doubled=True):
    blocks = []
    for number, source in enumerate(sources, 1):
        payload = json.dumps(source, ensure_ascii=False).replace('<', r'\u003c')
        if doubled:
            payload = '"' + payload + '"'
        blocks.append(f'<div class="conf-macro" data-macro-name="mermaiddiagram">'
                      f'<div class="wwmc-mermaid" id="wwmc-mermaid-{number}"></div>'
                      f'<script type="application/json" class="wwmc-code" data-uuid="{number}">'
                      f'//<![CDATA[\n{payload}\n//]]>\n</script></div>')
    return ''.join(blocks)


def page_fixture(version=3, storage='<p>before</p>', parent='10', title='Page'):
    return {'page_id': '1', 'title': title, 'version': version,
            'space_key': 'TEST', 'parent_id': parent, 'storage': storage,
            'raw': {'ancestors': [{'id': parent}] if parent else []}}


class TestVerifiedWrites(unittest.TestCase):
    def run_write(self, reads, response=None, source=None, content='<p>after</p>'):
        session = mock.Mock()
        if isinstance(response, Exception):
            session.request.side_effect = response
        else:
            session.request.return_value = response or FakeResponse()
        with patch('common.fetch_page', side_effect=reads) as read:
            result = common.update_page_storage(
                session, 'http://test.invalid', source or page_fixture(), content)
        self.assertEqual(read.call_count, len(reads))
        return result, session

    def test_success_requires_readback(self):
        result, session = self.run_write(
            [page_fixture(), page_fixture(4, '<p>after</p>')])
        self.assertEqual(result, 4)
        self.assertEqual(session.request.call_count, 1)

    def test_timeout_after_commit_is_reconciled_without_second_put(self):
        result, session = self.run_write(
            [page_fixture(), page_fixture(4, '<p>after</p>')], requests.Timeout())
        self.assertEqual(result, 4)
        self.assertEqual(session.request.call_count, 1)

    def test_500_after_commit_is_reconciled(self):
        result, session = self.run_write(
            [page_fixture(), page_fixture(4, '<p>after</p>')], FakeResponse(500))
        self.assertEqual(result, 4)
        self.assertEqual(session.request.call_count, 1)

    def test_success_response_with_wrong_body_is_not_completed(self):
        with self.assertRaises(common.PageWriteError) as error:
            self.run_write([page_fixture(), page_fixture(4, '<p>unexpected</p>')])
        self.assertEqual(error.exception.state, 'conflict')

    def test_timeout_without_commit_is_not_retried(self):
        with self.assertRaises(common.PageWriteError) as error:
            self.run_write([page_fixture(), page_fixture()], requests.Timeout())
        self.assertEqual(error.exception.state, 'not_committed')

    def test_failed_readback_remains_uncertain(self):
        with self.assertRaises(common.PageWriteError) as error:
            self.run_write([page_fixture(), requests.ConnectionError()])
        self.assertEqual(error.exception.state, 'uncertain')

    def test_changed_source_rejects_before_put(self):
        for current in (page_fixture(4), page_fixture(storage='<p>edited</p>'),
                        page_fixture(parent='20'), page_fixture(title='Renamed')):
            with self.subTest(current=current), patch('common.fetch_page', return_value=current):
                session = mock.Mock()
                with self.assertRaises(common.PageWriteError):
                    common.update_page_storage(session, 'http://test.invalid',
                                               page_fixture(), '<p>after</p>')
                session.request.assert_not_called()

    def test_unchanged_storage_does_not_increment_version(self):
        result, session = self.run_write([page_fixture()], content='<p>before</p>')
        self.assertEqual(result, 3)
        session.request.assert_not_called()

    def test_only_bounded_storage_equivalence_is_accepted(self):
        a = '<p><ac:link><ri:page ri:space-key="TEST" ri:content-title="T" /></ac:link></p>\n'
        b = '<p><ac:link><ri:page ri:content-title="T"></ri:page></ac:link></p>'
        self.assertTrue(common.storage_equivalent(a, b, 'TEST'))
        self.assertFalse(common.storage_equivalent(a, b.replace('"T"', '"Other"'), 'TEST'))
        self.assertFalse(common.storage_equivalent('<pre>a\n b</pre>', '<pre>a b</pre>', 'TEST'))
        self.assertFalse(common.storage_equivalent('<p>x<!--keep--></p>', '<p>x</p>', 'TEST'))
        self.assertFalse(common.storage_equivalent('<p>a</p>\n<p>b</p>', '<p>a</p><p>b</p>', 'TEST'))
        self.assertFalse(common.storage_equivalent('<pre><![CDATA[&amp;]]></pre>',
                                                  '<pre><![CDATA[&#38;]]></pre>', 'TEST'))
        self.assertFalse(common.storage_equivalent('literal >\n', 'literal >', 'TEST'))


class TestColorArgumentDiagnostics(unittest.TestCase):
    def test_argument_consuming_commands_after_color_require_review(self):
        for tex in (r'{\color{blue}\tilde x}', r'\color{blue}\text{Step}\hat x',
                    r'{\color{blue}\dot{\tilde x}}'):
            result = assess_formula(tex)
            self.assertTrue(result['issues'])
            self.assertEqual(result['text'], tex)
            self.assertFalse(result['changes'])
            self.assertEqual(result['issues'][0]['offset'], tex.index(r'\color'))

    def test_explicit_color_groups_and_unrelated_commands_are_unchanged(self):
        for tex in (r'{\color{blue}{\tilde x}}', r'\color{red}{x}+y',
                    r'\textcolor{blue}{x}', r'\color{blue}x',
                    '% \\color{blue}\\tilde x\n' + r'x', r'\\color{blue}\tilde x'):
            self.assertFalse(assess_formula(tex)['issues'], tex)

    def test_color_diagnostic_rolls_back_other_compatibility_edits(self):
        tex = r'\dfrac{1}{2}+{\color{blue}\tilde x}'
        result = assess_formula(tex)
        self.assertEqual(result['text'], tex)
        self.assertFalse(result['changes'])


class TestSafeConfigAndPackaging(unittest.TestCase):
    def test_config_parser_accepts_only_literal_group_dicts(self):
        parsed = parse_config_text(
            "common_config = {'url': 'x', 'enabled': False}\n"
            "import_config = {'count': 2}\n")
        self.assertEqual(parsed['common_config']['enabled'], False)
        self.assertEqual(parsed['import_config']['count'], 2)

    def test_config_parser_rejects_import_call_and_side_effect(self):
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / 'executed.txt'
            payload = (
                "import pathlib\n"
                f"pathlib.Path({str(marker)!r}).write_text('bad')\n"
                "common_config = {}\n"
            )
            with self.assertRaises(ConfigParseError):
                parse_config_text(payload)
            self.assertFalse(marker.exists())

    def test_package_check_rejects_banned_name_before_reading_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'scripts').mkdir()
            (root / 'scripts' / 'config.py').write_text(
                "confluence_token = '" + 'must-not-be-read' + "'\n",
                encoding='utf-8')
            with patch.object(Path, 'read_text', side_effect=AssertionError('read')):
                forbidden, suspicious = inspect_package(root)
            self.assertTrue(any('scripts/config.py' in p for p in forbidden))
            self.assertEqual(suspicious, [])

    def test_package_check_rejects_banned_name_before_stat(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            entry = mock.Mock()
            entry.path = str(root / 'config.py')
            entry.name = 'config.py'
            with patch('package_check.os.scandir', return_value=[entry]):
                forbidden, suspicious = inspect_package(root)
            self.assertEqual(forbidden, ['config.py'])
            self.assertEqual(suspicious, [])
            entry.stat.assert_not_called()
            entry.is_symlink.assert_not_called()

    def test_package_check_scans_allowed_text_for_suspected_token(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'SKILL.md').write_text(
                'Authorization: Bearer ' + ('a' * 32) + '\n',
                encoding='utf-8')
            forbidden, suspicious = inspect_package(root)
            self.assertEqual(forbidden, [])
            self.assertTrue(any('SKILL.md' in p for p in suspicious))

    def test_package_check_detects_unquoted_token_assignment(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'settings.yaml').write_text(
                'tok' + 'en: ' + ('a' * 32) + '\n', encoding='utf-8')
            forbidden, suspicious = inspect_package(root)
            self.assertEqual(forbidden, [])
            self.assertTrue(any('settings.yaml' in p for p in suspicious))

    def test_package_check_detects_token_inside_single_line_dict(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'settings.py').write_text(
                'common_config = {"confluence_' + 'token": "'
                + ('a' * 32) + '"}\n',
                encoding='utf-8')
            forbidden, suspicious = inspect_package(root)
            self.assertEqual(forbidden, [])
            self.assertTrue(any('settings.py' in p for p in suspicious))

    def test_package_check_rejects_reparse_point_without_entering(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            entry = mock.Mock()
            entry.path = str(root / 'junction')
            entry.name = 'junction'
            entry.is_symlink.return_value = False
            entry.stat.return_value = mock.Mock(st_file_attributes=0x400)
            with patch('package_check.os.scandir', return_value=[entry]):
                forbidden, suspicious = inspect_package(root)
            self.assertTrue(any('reparse point/junction' in p for p in forbidden))
            self.assertEqual(suspicious, [])
            entry.is_dir.assert_not_called()

    def test_package_check_rejects_env_and_common_caches_before_reading_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / '.env').write_text('api_token=' + ('a' * 32), encoding='utf-8')
            (root / '.pytest_cache').mkdir()
            (root / 'README.md').write_text('safe', encoding='utf-8')
            with patch.object(Path, 'read_text', side_effect=AssertionError('read')):
                forbidden, suspicious = inspect_package(root)
            self.assertIn('.env', forbidden)
            self.assertIn('.pytest_cache/', forbidden)
            self.assertEqual(suspicious, [])

    def test_package_check_detects_common_token_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'settings.yaml').write_text(
                '\n'.join(
                    f'{key}: {key}-' + ('a' * 32)
                    for key in ('api_token', 'auth_token', 'access_token')),
                encoding='utf-8')
            forbidden, suspicious = inspect_package(root)
            self.assertEqual(forbidden, [])
            self.assertEqual(len(suspicious), 3)

    def test_package_check_python_scanner_ignores_regex_and_built_fixture(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'scanner_test.py').write_text(
                "TOKEN_RE = re.compile(r'api_token\\s*=')\n"
                "FORMAT_RE = re.compile(r'sk-proj-[A-Za-z0-9_-]{20,}')\n"
                "fixture = 'api_token=' + ('a' * 32)\n"
                "token_fixture = 'sk-proj-' + ('a' * 32)\n",
                encoding='utf-8')
            self.assertEqual(inspect_package(root), ([], []))

    def test_package_check_ignores_atlassian_upload_control_header(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'client.py').write_text(
                "headers = {'X-Atlassian-Token': 'no-check'}\n",
                encoding='utf-8')
            self.assertEqual(inspect_package(root), ([], []))
            (root / 'client.py').write_text(
                "headers = {'X-Atlassian-Token': '" + ('a' * 32) + "'}\n",
                encoding='utf-8')
            forbidden, suspicious = inspect_package(root)
            self.assertEqual(forbidden, [])
            self.assertEqual(len(suspicious), 1)

    def test_package_check_rejects_env_variants_cache_names_and_sensitive_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ('.env.local', '.env.production',
                         'credentials.bin', 'api-token.txt'):
                (root / name).write_text('must-not-be-read', encoding='utf-8')
            (root / 'cache').mkdir()
            (root / 'foo_cache').mkdir()
            (root / 'README.md').write_text('safe', encoding='utf-8')
            with patch.object(Path, 'read_text', side_effect=AssertionError('read')):
                forbidden, suspicious = inspect_package(root)
            self.assertEqual(suspicious, [])
            for expected in (
                    '.env.local', '.env.production', 'cache/', 'foo_cache/',
                    'credentials.bin', 'api-token.txt'):
                self.assertIn(expected, forbidden)

    def test_package_check_shared_sensitive_keys_cover_yaml_and_python_dicts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            keys = ('jira_token', 'token_backup', 'my_api_key')
            (root / 'settings.yaml').write_text(
                '\n'.join(f'{key}: {key}-' + ('a' * 32) for key in keys),
                encoding='utf-8')
            (root / 'settings.py').write_text(
                'settings = {'
                + ', '.join(repr(key) + ': ' + repr(key + '-' + ('b' * 32))
                            for key in keys)
                + '}\n',
                encoding='utf-8')
            forbidden, suspicious = inspect_package(root)
            self.assertEqual(forbidden, [])
            self.assertEqual(len(suspicious), 6)

    def test_package_check_detects_standalone_known_token_formats(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            jwt = ('eyJ' + ('a' * 20) + '.' + ('b' * 20)
                   + '.' + ('c' * 20))
            (root / 'README.md').write_text(
                'OpenAI: sk-proj-' + ('a' * 32) + '\n'
                'GitHub: ghp_' + ('b' * 36) + '\n'
                'JWT: ' + jwt + '\n',
                encoding='utf-8')
            forbidden, suspicious = inspect_package(root)
            self.assertEqual(forbidden, [])
            self.assertEqual(len(suspicious), 3)

    def test_dependency_check_reports_all_five_missing_in_stable_order(self):
        with patch('dependency_check.importlib.import_module',
                   side_effect=ImportError('missing')) as import_module:
            self.assertEqual(
                missing_dependencies(),
                ['requests', 'markdown2', 'beautifulsoup4', 'markdownify', 'Pillow'])
        self.assertEqual(
            [call.args[0] for call in import_module.call_args_list],
            ['requests', 'markdown2', 'bs4', 'markdownify', 'PIL.Image'])

    def test_dependency_check_treats_broken_import_as_missing(self):
        with patch('dependency_check.importlib.import_module', side_effect=[
                object(), ImportError('broken markdown2'), object(),
                OSError('broken extension'), object()]):
            self.assertEqual(
                missing_dependencies(), ['markdown2', 'markdownify'])


class TestCommonPagination(unittest.TestCase):
    def test_public_paginator_follows_next_link(self):
        session = mock.Mock()
        session.request.side_effect = [
            FakeResponse(json_data={
                'results': [{'id': '1'}],
                '_links': {'next': '/rest/api/content?start=1&limit=1'},
            }),
            FakeResponse(json_data={'results': [{'id': '2'}], '_links': {}}),
        ]
        rows = collect_paginated_results(
            session, 'http://test.invalid/rest/api/content',
            base_url='http://test.invalid', params={'limit': 1})
        self.assertEqual([r['id'] for r in rows], ['1', '2'])
        self.assertEqual(session.request.call_count, 2)

    def test_public_paginator_propagates_http_error(self):
        session = mock.Mock()
        session.request.return_value = FakeResponse(503, text='offline')
        with patch('common.time.sleep'), self.assertRaises(requests.HTTPError):
            collect_paginated_results(
                session, 'http://test.invalid/rest/api/content',
                base_url='http://test.invalid', params={'limit': 1})


class ImporterCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.stack = [
            patch('md_import.SKILL_ROOT', self.tmp.name),
            patch('md_import.load_config', return_value=MOCK_CFG),
        ]
        for p in self.stack:
            p.start()
        self.importer = MarkdownImporter(space_key='TEST')
        self.importer.session = mock.Mock()
        p = patch.object(self.importer, '_save_debug_file')
        p.start()
        self.stack.append(p)

    def tearDown(self):
        for p in reversed(self.stack):
            p.stop()
        self.tmp.cleanup()


class TestVerifiedImport(ImporterCase):
    def setUp(self):
        super().setUp()
        self.remote = page_fixture()
        self.attachments = []
        self.methods = []
        self.readback_view = None
        self.importer.session.request.side_effect = self.server

    def server(self, method, _url, **kwargs):
        if method == 'POST' and _url.endswith('/contentbody/convert/view'):
            sources = diagram_sources(kwargs['json']['value'])
            return FakeResponse(json_data={'value': mermaid_view(sources),
                                           'webresource': {'keys': [RESOURCE]}})
        self.methods.append(method)
        if method == 'GET' and '/child/attachment' in _url:
            return FakeResponse(json_data={'results': self.attachments, '_links': {}})
        if method == 'PUT':
            payload = kwargs['json']
            self.remote.update(version=payload['version']['number'], title=payload['title'],
                               storage=payload['body']['storage']['value'])
            if 'ancestors' in payload:
                self.remote['parent_id'] = (payload['ancestors'][-1]['id']
                                            if payload['ancestors'] else None)
        elif method == 'POST':
            payload = kwargs['json']
            self.remote = page_fixture(1, payload['body']['storage']['value'],
                parent=(payload['ancestors'][-1]['id'] if payload.get('ancestors') else None),
                title=payload['title'])
        p = self.remote
        view = self.readback_view
        if view is None:
            view = mermaid_view(diagram_sources(p['storage']))
        return FakeResponse(json_data={
            'id': p['page_id'], 'title': p['title'], 'type': 'page',
            'space': {'key': p['space_key']}, 'version': {'number': p['version']},
            'ancestors': [{'id': p['parent_id']}] if p['parent_id'] else [],
            'body': {'storage': {'value': p['storage']},
                     'view': {'value': view}}})

    def test_verified_update_persists_actual_revision_and_source_hash(self):
        source = Path(self.tmp.name) / 'source.md'
        source.write_text('source', encoding='utf-8')
        self.assertEqual(self.importer._update_page('1', 'Page', '<p>new</p>', 3), ('1', 4))
        self.importer._record_deployment('1', source)
        record = json.loads(self.importer._deployment_path.read_text(encoding='utf-8'))['1']
        self.assertEqual(record['remote'], common.page_revision(self.remote))
        self.assertEqual(record['source_md_sha256'], hashlib.sha256(b'source').hexdigest())
        self.assertEqual(self.methods, ['GET', 'GET', 'PUT', 'GET'])

    def test_custom_publication_or_remote_drift_blocks_full_import(self):
        for record in ({'requires_review': True},
                       {'remote': common.page_revision(dict(self.remote, version=2))}):
            with self.subTest(record=record):
                self.importer._deployments = {'1': record}
                self.assertEqual(self.importer._update_page('1', 'Page', '<p>new</p>', 3),
                                 (None, None))
        self.assertNotIn('PUT', self.methods)

    def test_tree_plan_rejects_source_change_without_version_change(self):
        path = Path(self.tmp.name) / 'Page.md'
        path.write_text('new', encoding='utf-8')
        self.importer._page_records = [{'id': '1', 'title': 'Page', 'version': 3, 'parent_id': '10'}]
        plan = self.importer._build_plan({'name': 'Page', 'md_path': path, 'children': []},
                                         target_parent_id='10')
        self.remote['storage'] = '<p>changed</p>'
        result = self.importer._execute_plan(plan)
        self.assertEqual(result['status'], 'failed')
        self.assertFalse(plan['completed'])
        self.assertNotIn('PUT', self.methods)

    def test_pending_create_never_blindly_retries(self):
        path = Path(self.tmp.name) / 'Page.md'
        path.write_text('new', encoding='utf-8')
        plan = {'title': 'New', 'md_path': str(path), 'status': 'new', 'page_id': None,
                'version': None, 'children': [], 'completed': False,
                'source_md_sha256': hashlib.sha256(b'new').hexdigest()}
        self.importer.session.request.side_effect = requests.Timeout('lost response')
        result = self.importer._execute_plan(plan, checkpoint=mock.Mock())
        self.assertEqual(result['status'], 'failed')
        self.assertTrue(plan['creation_pending'])
        count = self.importer.session.request.call_count
        result = self.importer._execute_plan(plan, checkpoint=mock.Mock())
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(self.importer.session.request.call_count, count)

    def test_resume_checks_completed_page_and_markdown_hash(self):
        path = Path(self.tmp.name) / 'Page.md'
        path.write_text('new', encoding='utf-8')
        plan = {'title': 'Page', 'md_path': str(path), 'status': 'update', 'page_id': '1',
                'version': 3, 'children': [], 'completed': True,
                'verified': common.page_revision(self.remote),
                'source_md_sha256': hashlib.sha256(b'new').hexdigest()}
        self.remote['storage'] = '<p>changed</p>'
        self.assertEqual(self.importer._execute_plan(plan)['status'], 'failed')
        path.write_text('changed', encoding='utf-8')
        self.assertEqual(self.importer._execute_plan(plan)['status'], 'failed')
        self.assertNotIn('PUT', self.methods)

    def test_new_page_is_not_completed_before_readback(self):
        self.assertEqual(self.importer._create_page('New', '<p>new</p>', '10'), ('1', 1))
        self.assertEqual(self.methods, ['POST', 'GET'])
        self.assertEqual(self.importer._deployments['1']['remote'], common.page_revision(self.remote))

    def test_legacy_update_plan_without_hash_is_rejected(self):
        path = Path(self.tmp.name) / 'Page.md'
        path.write_text('new', encoding='utf-8')
        plan = {'title': 'Page', 'md_path': str(path), 'status': 'update', 'page_id': '1',
                'version': 3, 'children': [], 'completed': False}
        self.assertEqual(self.importer._execute_plan(plan)['status'], 'failed')
        self.assertNotIn('PUT', self.methods)

    def test_resume_rejects_changed_local_asset_before_any_request(self):
        root = Path(self.tmp.name) / 'docs'
        root.mkdir()
        (root / 'Page.md').write_text('page', encoding='utf-8')
        asset = root / 'image.png'
        asset.write_bytes(b'original')
        checkpoint, _ = self.importer._new_tree_checkpoint(root, {'title': 'Page'})
        asset.write_bytes(b'changed')
        self.importer.tree_import = True
        self.assertFalse(self.importer.import_tree(resume_file=checkpoint, yes=True))
        self.assertFalse(self.methods)

    def test_completed_resume_rejects_attachment_version_drift(self):
        self.remote['storage'] = '<ac:image><ri:attachment ri:filename="image.png"/></ac:image>'
        self.attachments = [{'id': '90', 'title': 'image.png', 'version': {'number': 1},
                             'extensions': {'fileSize': 8}}]
        plan = {'title': 'Page', 'md_path': None, 'status': 'update', 'page_id': '1',
                'version': 3, 'children': [], 'completed': True,
                'verified': common.page_revision(self.remote),
                'verified_attachments': self.importer._remote_attachment_state(self.remote)}
        self.attachments[0]['version']['number'] = 2
        self.assertEqual(self.importer._execute_plan(plan)['status'], 'failed')
        self.assertNotIn('PUT', self.methods)

    def _mermaid_plan(self, *, new=False):
        path = Path(self.tmp.name) / 'Page.md'
        path.write_text('```mermaid\nflowchart TD\n A-->B\n```', encoding='utf-8')
        self.importer._page_records = [] if new else [
            {'id': '1', 'title': 'Page', 'version': 3, 'parent_id': '10'}]
        plan = self.importer._build_plan(
            {'name': 'Page', 'md_path': path, 'children': []}, target_parent_id='10')
        storage = self.importer._convert_md_to_storage(path.read_text(encoding='utf-8'))
        return plan, storage

    def test_mermaid_resume_reuses_page_after_failed_readback(self):
        plan, _ = self._mermaid_plan(new=True)
        self.readback_view = '<p/>'
        self.assertEqual(self.importer._execute_plan(plan)['status'], 'failed')
        self.assertEqual((plan['page_id'], plan['version']), ('1', 1))
        self.assertFalse(plan['completed'])
        self.readback_view = None
        self.assertEqual(self.importer._execute_plan(plan)['status'], 'update')
        self.assertTrue(plan['completed'])
        self.assertEqual(plan['version'], 1)
        self.assertEqual(self.methods.count('POST'), 1)
        self.assertNotIn('PUT', self.methods)

    def test_mermaid_checkpoint_with_gliffy_body_updates_once(self):
        self.remote['storage'] = '<ac:structured-macro ac:name="gliffy"/>'
        plan, expected = self._mermaid_plan()
        self.assertEqual(self.importer._execute_plan(plan)['status'], 'update')
        self.assertEqual(diagram_sources(self.remote['storage']), diagram_sources(expected))
        plan['completed'] = False
        self.assertEqual(self.importer._execute_plan(plan)['status'], 'update')
        self.assertTrue(plan['completed'])
        self.assertEqual(plan['version'], 4)
        self.assertEqual(self.methods.count('PUT'), 1)
        self.assertNotIn('POST', self.methods)

    def test_mermaid_deferred_plan_checks_original_body_before_assets(self):
        plan, _ = self._mermaid_plan()
        self.remote['storage'] = '<p>concurrent change without version change</p>'
        with patch.object(self.importer, '_convert_md_links') as assets:
            result = self.importer._execute_plan(plan)
        self.assertEqual(result['status'], 'failed')
        self.assertFalse(plan['completed'])
        assets.assert_not_called()
        self.assertNotIn('PUT', self.methods)

    def test_mermaid_deferred_import_checks_publication_review_before_assets(self):
        plan, _ = self._mermaid_plan()
        self.importer._deployments['1'] = {'requires_review': True}
        with patch.object(self.importer, '_convert_md_links') as assets, \
                patch.object(self.importer, '_find_page_by_title',
                             return_value=(LOOKUP_FOUND, '1', 3)):
            result = self.importer.import_markdown(plan['md_path'])
        self.assertFalse(result)
        assets.assert_not_called()
        self.assertNotIn('PUT', self.methods)

    def test_mermaid_deferred_move_records_verified_parent_and_version(self):
        plan, _ = self._mermaid_plan()
        plan.update(status='move', target_parent_id='20')
        result = self.importer._execute_plan(plan)
        self.assertEqual(result['status'], 'move')
        self.assertTrue(plan['completed'])
        self.assertEqual((plan['version'], self.remote['parent_id']), (4, '20'))
        self.assertEqual(plan['verified'], common.page_revision(self.remote))
        self.assertEqual(self.importer._deployments['1']['remote'], plan['verified'])
        self.assertEqual(self.methods.count('PUT'), 1)

    def test_mermaid_force_retains_single_version_conflict_retry(self):
        plan, _ = self._mermaid_plan()
        self.importer.force = True
        self.remote.update(version=4, storage='<p>new revision</p>')
        result = self.importer._execute_plan(plan)
        self.assertEqual(result['status'], 'update')
        self.assertTrue(plan['completed'])
        self.assertEqual(plan['version'], 5)
        self.assertEqual(plan['verified'], common.page_revision(self.remote))
        self.assertEqual(self.methods.count('PUT'), 1)

    def test_mermaid_unchanged_body_records_verification_without_put(self):
        plan, macro = self._mermaid_plan()
        self.remote['storage'] = macro
        plan['source'] = common.page_revision(self.remote)
        result = self.importer._execute_plan(plan)
        self.assertEqual(result['status'], 'update')
        self.assertTrue(plan['completed'])
        self.assertEqual(plan['version'], 3)
        self.assertEqual(plan['verified'], common.page_revision(self.remote))
        self.assertEqual(plan['write_result']['state'], 'verified')
        self.assertNotIn('PUT', self.methods)

    def test_mermaid_failed_view_check_preserves_committed_checkpoint_for_resume(self):
        plan, _ = self._mermaid_plan()
        checkpoint = mock.Mock()
        self.readback_view = '<p/>'
        result = self.importer._execute_plan(plan, checkpoint=checkpoint)
        self.assertEqual(result['status'], 'failed')
        self.assertFalse(plan['completed'])
        self.assertEqual(plan['version'], 4)
        self.assertEqual(plan['verified'], common.page_revision(self.remote))
        self.assertEqual(plan['write_result']['state'], 'verified')
        self.assertTrue(checkpoint.called)
        self.readback_view = None
        result = self.importer._execute_plan(plan)
        self.assertEqual(result['status'], 'update')
        self.assertTrue(plan['completed'])
        self.assertEqual(self.methods.count('PUT'), 1)

    def test_mermaid_noop_rechecks_body_after_asset_processing(self):
        plan, macro = self._mermaid_plan()
        self.remote['storage'] = macro
        plan['source'] = common.page_revision(self.remote)
        def change_remote(storage, *_args):
            self.remote['storage'] = '<p>concurrent edit</p>'
            return storage
        with patch.object(self.importer, '_convert_md_links', side_effect=change_remote):
            result = self.importer._execute_plan(plan)
        self.assertEqual(result['status'], 'failed')
        self.assertFalse(plan['completed'])
        self.assertNotIn('PUT', self.methods)


class TestNativeChildren(unittest.TestCase):
    def test_typed_parent_reference_and_unique_identity(self):
        import xml.etree.ElementTree as ET
        def parse(value):
            return ET.fromstring('<root xmlns:ac="urn:ac" xmlns:ri="urn:ri">' + value + '</root>')[0]
        first = parse(common.build_children_macro('TEST', 'A & <B>'))
        second = parse(common.build_children_macro('TEST', 'A & <B>'))
        page = first.find('.//{urn:ri}page')
        self.assertEqual(page.get('{urn:ri}content-title'), 'A & <B>')
        self.assertEqual(page.get('{urn:ri}space-key'), 'TEST')
        self.assertNotEqual(first.get('{urn:ac}macro-id'), second.get('{urn:ac}macro-id'))
        with self.assertRaises(ValueError):
            common.build_children_macro('', 'Title')


class TestImportLookupAndConflict(ImporterCase):
    def test_lookup_requires_disambiguation_for_duplicate_titles(self):
        self.importer._page_records = [
            {'id': '1', 'title': 'Same', 'version': 2, 'parent_id': '10'},
            {'id': '2', 'title': 'Same', 'version': 3, 'parent_id': '20'},
        ]
        self.assertEqual(self.importer._find_page_by_title('Same')[0], LOOKUP_ERROR)
        self.assertEqual(
            self.importer._find_page_by_title('Same', parent_id='20'),
            (LOOKUP_FOUND, '2', 3))
        self.assertEqual(
            self.importer._find_page_by_title('Other')[0], LOOKUP_NOT_FOUND)

    def test_lookup_page_id_is_exact_selector(self):
        self.importer._page_records = [
            {'id': '1', 'title': 'Same', 'version': 2, 'parent_id': '10'},
            {'id': '2', 'title': 'Same', 'version': 3, 'parent_id': '20'},
        ]
        self.assertEqual(
            self.importer._find_page_by_title('Ignored', page_id='2'),
            (LOOKUP_FOUND, '2', 3))

    def test_lookup_collection_failure_is_error_not_not_found(self):
        self.importer._page_records = None
        with patch('md_import.collect_space_page_records',
                   side_effect=requests.ConnectionError('offline')):
            self.assertEqual(
                self.importer._find_page_by_title('Anything')[0], LOOKUP_ERROR)

    def test_update_409_does_not_overwrite_without_force(self):
        self.importer.force = False
        self.importer.session.request.return_value = FakeResponse(409)
        source = page_fixture(title='T')
        with patch('md_import.fetch_page', return_value=source), \
                patch('common.fetch_page', side_effect=[source, dict(source, version=9)]):
            result = self.importer._update_page('1', 'T', '<p>x</p>', 3)
        self.assertEqual(result, (None, None))
        self.assertEqual(self.importer.session.request.call_count, 1)

    def test_update_409_force_retries_from_latest_version(self):
        self.importer.force = True
        self.importer.session.request.side_effect = [
            FakeResponse(409), FakeResponse(200, {'id': '1'}),
        ]
        source = page_fixture(title='T')
        latest = dict(source, version=9)
        after = dict(source, version=10, storage='<p>x</p>')
        with patch('md_import.fetch_page', return_value=source), \
                patch('common.fetch_page', side_effect=[source, latest, latest, after]):
            result = self.importer._update_page('1', 'T', '<p>x</p>', 3)
        self.assertEqual(result, ('1', 10))
        payload = self.importer.session.request.call_args_list[-1].kwargs['json']
        self.assertEqual(payload['version']['number'], 10)

    def test_toc_marker_round_trips_to_single_macro(self):
        storage = self.importer._convert_md_to_storage('[toc]\n\n## One\n')
        self.assertEqual(storage.count('ac:name="easy-heading-free"'), 1)

    def test_single_import_attachment_failure_returns_false(self):
        with tempfile.NamedTemporaryFile(
                'w', suffix='.md', delete=False, encoding='utf-8') as handle:
            handle.write('![missing](missing.png)')
            md_path = handle.name
        try:
            def fail_image(content, _path, _page_id):
                self.importer.failed_images.append('missing.png')
                return content

            with patch.object(self.importer, '_convert_md_to_storage',
                              return_value='<p>image</p>'), \
                    patch.object(self.importer, '_find_page_by_title',
                                 return_value=(LOOKUP_NOT_FOUND, None, None)), \
                    patch.object(self.importer, '_create_page',
                                 return_value=('1', 1)), \
                    patch.object(self.importer, '_convert_md_links',
                                 side_effect=fail_image):
                self.assertFalse(self.importer.import_markdown(md_path))
        finally:
            os.unlink(md_path)


class TestTreePlanAndResume(ImporterCase):
    def test_tree_plan_uses_one_index_and_carries_id_version(self):
        node = {
            'name': 'Parent', 'md_path': 'parent.md',
            'children': [{'name': 'Child', 'md_path': 'child.md', 'children': []}],
        }
        records = [
            {'id': '1', 'title': 'Parent', 'version': 4, 'parent_id': None},
            {'id': '2', 'title': 'Child', 'version': 7, 'parent_id': '1'},
        ]
        self.importer._page_records = records
        def read(_session, _base, page_id):
            row = next(r for r in records if r['id'] == page_id)
            return dict(page_fixture(row['version'], parent=row['parent_id'], title=row['title']),
                        page_id=page_id)
        with patch('md_import.fetch_page', side_effect=read):
            plan = self.importer._build_plan(node)
        self.assertNotEqual(plan['status'], 'error')
        self.assertEqual(len(plan['source']['storage_sha256']), 64)
        self.assertEqual((plan['page_id'], plan['version']), ('1', 4))
        self.assertEqual(
            (plan['children'][0]['page_id'], plan['children'][0]['version']),
            ('2', 7))

    def test_resume_skips_completed_parent_and_continues_child(self):
        with tempfile.TemporaryDirectory() as docs:
            parent_md = Path(docs) / 'parent.md'
            parent_md.write_text('parent', encoding='utf-8')
            child_md = Path(docs) / 'child.md'
            child_md.write_text('child', encoding='utf-8')
            plan = {
                'title': 'Parent', 'md_path': str(parent_md), 'status': 'update',
                'source_md_sha256': hashlib.sha256(b'parent').hexdigest(),
                'page_id': '1', 'version': 4, 'parent_title': None,
                'target_parent_id': None, 'depth': 0, 'completed': True,
                'children': [{
                    'title': 'Child', 'md_path': str(child_md), 'status': 'new',
                    'source_md_sha256': hashlib.sha256(b'child').hexdigest(),
                    'page_id': None, 'version': None, 'parent_title': 'Parent',
                    'target_parent_id': '1', 'depth': 1, 'completed': False,
                    'children': [],
                }],
            }
            parent = page_fixture(4, title='Parent', parent=None)
            plan['verified'] = common.page_revision(parent)
            with patch('md_import.fetch_page', return_value=parent), \
                    patch.object(self.importer, '_record_deployment', side_effect=lambda pid, _path:
                                 self.importer._deployments.setdefault(str(pid), {'attachments': []})), \
                    patch.object(self.importer, '_create_page', return_value=('2', 1)) as create, \
                    patch.object(self.importer, '_convert_md_to_storage', return_value='<p>x</p>'), \
                    patch.object(self.importer, '_convert_md_links', side_effect=lambda x, *_: x):
                result = self.importer._execute_plan(plan, checkpoint=lambda: None)
            create.assert_called_once()
            self.assertEqual(result['children'][0]['page_id'], '2')

    def test_tree_plan_never_assigns_one_page_id_to_two_nodes(self):
        self.importer._page_records = [
            {'id': '9', 'title': 'Shared', 'version': 2, 'parent_id': 'old'},
        ]
        tree = {
            'name': 'root', 'md_path': None,
            'children': [
                {'name': 'A', 'md_path': 'a.md', 'children': [
                    {'name': 'Shared', 'md_path': 'shared-a.md', 'children': []},
                ]},
                {'name': 'B', 'md_path': 'b.md', 'children': [
                    {'name': 'Shared', 'md_path': 'shared-b.md', 'children': []},
                ]},
            ],
        }
        plan = self.importer._build_plan(tree)
        first = plan['children'][0]['children'][0]
        second = plan['children'][1]['children'][0]
        self.assertEqual(first['page_id'], '9')
        self.assertEqual(second['status'], 'error')
        self.assertIsNone(second['page_id'])
        self.assertTrue(self.importer._plan_has_error(plan))

    def test_resume_rejects_checkpoint_with_duplicate_page_ids(self):
        with tempfile.TemporaryDirectory() as tmp:
            checkpoint = Path(tmp) / 'tree_plan.json'
            node = {
                'title': 'A', 'md_path': 'a.md', 'status': 'update',
                'page_id': '9', 'version': 2, 'parent_title': None,
                'target_parent_id': None, 'depth': 0, 'completed': False,
                'children': [{
                    'title': 'B', 'md_path': 'b.md', 'status': 'update',
                    'page_id': '9', 'version': 2, 'parent_title': 'A',
                    'target_parent_id': '9', 'depth': 1, 'completed': False,
                    'children': [],
                }],
            }
            checkpoint.write_text(json.dumps({
                'format_version': 2,
                'space_key': 'TEST',
                'root_dir': tmp,
                'plan': node,
            }), encoding='utf-8')
            with patch.object(self.importer, '_execute_plan') as execute:
                ok = self.importer.import_tree(resume_file=str(checkpoint), yes=True)
            self.assertFalse(ok)
            execute.assert_not_called()

    def test_tree_attachment_failure_keeps_node_resumable(self):
        with tempfile.TemporaryDirectory() as tmp:
            md_path = Path(tmp) / 'page.md'
            md_path.write_text('![missing](missing.png)', encoding='utf-8')
            plan = {
                'title': 'Page', 'md_path': str(md_path), 'status': 'new',
                'source_md_sha256': hashlib.sha256(md_path.read_bytes()).hexdigest(),
                'page_id': None, 'version': None, 'parent_title': None,
                'target_parent_id': None, 'depth': 0, 'completed': False,
                'children': [],
            }

            def fail_image(content, _path, _page_id):
                self.importer.failed_images.append('missing.png')
                return content + '<ac:image />'

            checkpoint = mock.Mock()
            with patch.object(self.importer, '_convert_md_to_storage',
                              return_value='<p>image</p>'), \
                    patch.object(self.importer, '_create_page',
                                 return_value=('7', 1)), \
                    patch.object(self.importer, '_update_page',
                                 return_value=('7', 2)), \
                    patch.object(self.importer, '_convert_md_links',
                                 side_effect=fail_image):
                result = self.importer._execute_plan(
                    plan, checkpoint=checkpoint)
            self.assertEqual(result['status'], 'failed')
            self.assertEqual(plan['page_id'], '7')
            self.assertEqual(plan['version'], 2)
            self.assertFalse(plan['completed'])
        self.assertEqual(checkpoint.call_count, 3)  # Includes pre-create uncertainty checkpoint.


class UpdaterCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.patches = [
            patch('math_upgrade.SKILL_ROOT', self.tmp.name),
            patch('math_upgrade.load_config', return_value=MOCK_CFG),
        ]
        for p in self.patches:
            p.start()
        self.updater = ConfluenceMathUpdater(space_key='TEST')

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()


class TestMathSafety(UpdaterCase):
    def test_center_removes_existing_alignment(self):
        self.updater.math_align = 'center'
        html = (
            '<ac:structured-macro ac:schema-version="1" ac:name="mathblock">'
            '<ac:parameter ac:name="alignment">left</ac:parameter>'
            '<ac:plain-text-body><![CDATA[x]]></ac:plain-text-body>'
            '</ac:structured-macro>')
        updated, count = self.updater._apply_alignment(html)
        self.assertEqual(count, 1)
        self.assertNotIn('ac:name="alignment"', updated)

    def test_verify_rejects_one_residual_and_reports_position(self):
        self.updater.allow_math_residuals = False
        passed, report = self.updater.verify(
            '<p>$x$</p>', '<p>line one</p>\n<p>$x$</p>',
            {'inline': 0, 'block': 0, 'latex': 0})
        self.assertFalse(passed)
        self.assertRegex(report, r'inline@2:\d+')

    def test_verify_allows_residual_only_when_explicit(self):
        self.updater.allow_math_residuals = True
        passed, _ = self.updater.verify(
            '<p>$x$</p>', '<p>$x$</p>',
            {'inline': 0, 'block': 0, 'latex': 0})
        self.assertTrue(passed)

    def test_confirm_rejects_stale_source_version(self):
        folder = Path(self.tmp.name) / 'confirm'
        folder.mkdir()
        after = '<p>converted</p>'
        source = '<p>source</p>'
        (folder / 'after.html').write_text(after, encoding='utf-8')
        (folder / 'info.txt').write_text(
            '页面 ID: 1\n版本: 3\n源内容 SHA256: '
            + hashlib.sha256(source.encode()).hexdigest() + '\n', encoding='utf-8')
        current = {'page_id': '1', 'title': 'T', 'version': 4,
                   'space_key': 'TEST', 'storage': source}
        with patch.object(self.updater, 'fetch_page', return_value=current), \
                patch.object(self.updater, 'update_page') as update:
            ok = self.updater.confirm_update(str(folder))
        self.assertFalse(ok)
        update.assert_not_called()

    def test_confirm_rejects_stale_source_content(self):
        folder = Path(self.tmp.name) / 'confirm-content-change'
        folder.mkdir()
        after = '<p>converted</p>'
        source = '<p>source</p>'
        (folder / 'after.html').write_text(after, encoding='utf-8')
        (folder / 'info.txt').write_text(
            '页面 ID: 1\n版本: 3\n源内容 SHA256: '
            + hashlib.sha256(source.encode()).hexdigest() + '\n', encoding='utf-8')
        current = {'page_id': '1', 'title': 'T', 'version': 3,
                   'space_key': 'TEST', 'storage': '<p>changed</p>'}
        with patch.object(self.updater, 'fetch_page', return_value=current) as fetch, \
                patch.object(self.updater, 'update_page') as update:
            ok = self.updater.confirm_update(str(folder))
        self.assertFalse(ok)
        fetch.assert_called_once_with('1')
        update.assert_not_called()

    def test_ai_verify_still_requires_mechanical_zero_residual_gate(self):
        self.updater.ai_verify = True
        page = {'page_id': '1', 'title': 'T', 'version': 3,
                'space_key': 'TEST', 'storage': '<p>$x$</p>'}
        stats = {'inline': 1, 'block': 0, 'latex': 0,
                 'old_macro_upgraded': 0}
        with patch.object(self.updater, 'fetch_page', return_value=page), \
                patch.object(self.updater, 'convert_math',
                             return_value=('<p>$x$</p>', stats)), \
                patch.object(self.updater, 'save_debug'), \
                patch.object(self.updater, 'update_page') as update:
            ok, message = self.updater.process_single('1')
        self.assertFalse(ok)
        self.assertIn('验证未通过', message)
        update.assert_not_called()

    def test_batch_failure_returns_false(self):
        with patch.object(self.updater, 'process_single',
                          side_effect=[(True, 'ok'), (False, 'bad')]):
            self.assertFalse(self.updater._run_batch([('1', 'A', 0), ('2', 'B', 0)]))


class ExporterCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.patches = [
            patch('md_export.SKILL_ROOT', self.tmp.name),
            patch('md_export.load_config', return_value=MOCK_CFG),
        ]
        for p in self.patches:
            p.start()
        self.exporter = ConfluenceExporter(output_dir=self.tmp.name)
        self.exporter.session = mock.Mock()
        p = patch.object(self.exporter, 'fetch_attachments', return_value=[])
        p.start()
        self.patches.append(p)

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()


class TestExportSafety(ExporterCase):
    def test_foreign_attachment_uses_owner_page_not_current_same_name(self):
        source = ('<ac:image><ri:attachment ri:filename="diagram.png">'
                  '<ri:page ri:content-id="200" ri:content-title="Source"/>'
                  '</ri:attachment></ac:image>')
        row = {'id': '900', 'title': 'diagram.png', 'version': {'number': 1},
               'extensions': {'fileSize': 4}, '_links': {'download': '/download/200/diagram.png'}}
        self.exporter.session.request.return_value = FakeResponse(chunks=[b'blue'])
        with patch.object(self.exporter, 'fetch_attachments', return_value=[row]) as attachments:
            text = self.exporter._convert_storage_to_markdown(
                source, Path(self.tmp.name) / 'page', '100')
        attachments.assert_called_once_with('200')
        self.assertIn('900_diagram.png', text)
        self.assertEqual(self.exporter.attachment_checks[-1]['page_id'], '200')
        self.assertEqual(Path(self.exporter.attachment_checks[-1]['path']).read_bytes(), b'blue')

    def test_title_only_attachment_owner_must_resolve_uniquely(self):
        reference = {'ri:content-title': 'Source', 'ri:space-key': 'OTHER'}
        with patch('common.collect_space_page_records', return_value=[
                {'id': '200', 'title': 'Source'}]):
            self.assertEqual(common.resolve_attachment_owner(
                mock.Mock(), 'http://test.invalid', '100', 'TEST', reference), '200')
        with patch('common.collect_space_page_records', return_value=[]):
            with self.assertRaises(ValueError):
                common.resolve_attachment_owner(mock.Mock(), 'http://test.invalid',
                                                 '100', 'TEST', reference)

    def test_second_directory_collision_is_rejected_before_page_writes(self):
        with self.assertRaisesRegex(ValueError, '仍重名'):
            self.exporter._plan_page_directories(
                [('1', 'x'), ('2', 'x'), ('3', '1_x'), ('4', '3_1_x')], self.tmp.name)

    def convert_link(self, storage, view=''):
        return self.exporter._convert_storage_to_markdown(
            storage, Path(self.tmp.name) / 'page', '1', rendered_html=view)

    def test_plain_text_link_body_preserves_cdata_literal(self):
        text = self.convert_link('<p><ac:link><ri:page ri:content-id="2" '
            'ri:content-title="Chapter"/><ac:plain-text-link-body>'
            '<![CDATA[Custom <T> & label]]></ac:plain-text-link-body></ac:link></p>')
        self.assertIn('Custom', text)
        self.assertIn('&amp; label', text)
        self.assertIn('&lt;T&gt;', text)
        self.assertNotIn('<T>', text)
        self.assertIn('pageId=2', text)
        self.assertNotIn('[Chapter]', text)

    def test_cross_page_anchor_uses_verified_rendered_id(self):
        source = ('<ac:link ac:anchor="Section"><ri:page ri:content-id="2" '
            'ri:content-title="Chapter"/><ac:plain-text-link-body>'
            '<![CDATA[Details]]></ac:plain-text-link-body></ac:link>')
        view = '<a data-linked-resource-id="2" href="/pages/viewpage.action?pageId=2#Chapter-Section">Details</a>'
        target = {'raw': {'body': {'view': {'value': '<h2 id="Chapter-Section">Section</h2>'}}}}
        with patch.object(self.exporter, 'fetch_page', return_value=target):
            text = self.convert_link(source, view)
        self.assertIn('pageId=2#Chapter-Section', text)
        self.assertIn('[Details]', text)

    def test_same_page_anchor_is_not_deleted(self):
        source = ('<ac:link ac:anchor="Section"><ac:plain-text-link-body>'
            '<![CDATA[Local section]]></ac:plain-text-link-body></ac:link>')
        view = '<a href="#Page-Section">Local section</a><h2 id="Page-Section">Section</h2>'
        text = self.convert_link(source, view)
        self.assertIn('pageId=1#Page-Section', text)
        self.assertIn('[Local section]', text)

    def test_unresolved_anchor_keeps_label_and_reports_failure(self):
        source = ('<ac:link ac:anchor="Missing"><ac:plain-text-link-body>'
            '<![CDATA[Keep this label]]></ac:plain-text-link-body></ac:link>')
        text = self.convert_link(source)
        self.assertIn('Keep this label', text)
        self.assertIn('Missing', text)
        self.assertEqual(len(self.exporter.unresolved_links), 1)

    def test_original_download_preserves_version_and_records_sha(self):
        assets = Path(self.tmp.name) / 'original.assets'
        assets.mkdir()
        self.exporter.session.request.return_value = FakeResponse(chunks=[b'original'])
        saved = self.exporter._download_attachment({
            'id': '7', 'title': 'cover.jpg', 'version': {'number': 3},
            'extensions': {'fileSize': 8},
            '_links': {'download': '/download/7?version=3&download=false'}}, assets)
        url = self.exporter.session.request.call_args.args[1]
        self.assertIn('version=3', url)
        self.assertIn('download=true', url)
        self.assertNotIn('download=false', url)
        evidence = self.exporter.attachment_checks[-1]
        self.assertEqual(evidence['sha256'], hashlib.sha256(b'original').hexdigest())
        self.assertEqual(evidence['version'], 3)
        self.assertTrue((assets / saved).is_file())

    def test_space_export_disables_recursive_reentry_and_aggregates_failure(self):
        with patch('md_export.collect_space_pages', return_value=[
                ('1', 'A', 1), ('2', 'B', 1)]), \
                patch.object(self.exporter, 'export_page',
                             side_effect=[Path('ok.md'), RuntimeError('bad')]) as export:
            ok = self.exporter.export_space('TEST')
        self.assertFalse(ok)
        self.assertEqual(export.call_args_list[0].kwargs['recursive'], False)
        self.assertEqual(export.call_args_list[1].kwargs['recursive'], False)

    def test_code_payload_blank_lines_survive_normalization(self):
        storage = (
            '<ac:structured-macro ac:name="code">'
            '<ac:parameter ac:name="language">python</ac:parameter>'
            '<ac:plain-text-body><![CDATA[first\n\n\nsecond]]></ac:plain-text-body>'
            '</ac:structured-macro>')
        text = self.exporter._convert_storage_to_markdown(
            storage, Path(self.tmp.name) / 'page', '1')
        self.assertIn('first\n\n\nsecond', text)

    def test_unique_export_directory_uses_page_title(self):
        page = {'page_id': '42', 'title': 'Same', 'version': 1,
                'space_key': 'TEST', 'storage': '<p>x</p>', 'raw': {}}
        with patch.object(self.exporter, 'fetch_page', return_value=page), \
                patch.object(self.exporter, '_save_storage_debug'), \
                patch.object(self.exporter, '_convert_storage_to_markdown', return_value='x\n'):
            path = self.exporter.export_page('42', recursive=False)
        self.assertEqual(path.parent.name, 'Same')
        self.assertEqual(path.name, 'Same.md')

    def test_windows_reserved_page_title_is_prefixed(self):
        page = {'page_id': '5', 'title': 'CON', 'version': 1,
                'space_key': 'TEST', 'storage': '<p>x</p>',
                'raw': {'version': {'when': ''}}}
        with patch.object(self.exporter, 'fetch_page', return_value=page), \
                patch.object(self.exporter, '_save_storage_debug'):
            path = self.exporter.export_page('5', recursive=False)
        self.assertEqual(path.name, '_CON.md')
        self.assertEqual(path.parent.name, '_CON')

    def test_attachment_filename_is_basename_and_contained(self):
        assets = Path(self.tmp.name) / 'safe.assets'
        assets.mkdir()
        self.exporter.session.request.return_value = FakeResponse(chunks=[b'x'])
        saved = self.exporter._download_attachment({
            'id': '7', 'title': '../../outside.txt',
            '_links': {'download': '/download/7'},
        }, assets)
        self.assertEqual(saved, '7_outside.txt')
        self.assertTrue((assets / saved).is_file())
        self.assertFalse((Path(self.tmp.name) / 'outside.txt').exists())

    def test_unknown_macro_keeps_body_and_standalone_ri_url(self):
        storage = (
            '<ac:structured-macro ac:name="custom--macro">'
            '<ac:rich-text-body><p>Keep me</p>'
            '<ri:url ri:value="https://example.invalid/doc" />'
            '</ac:rich-text-body></ac:structured-macro>')
        text = self.exporter._convert_storage_to_markdown(
            storage, Path(self.tmp.name) / 'page', '1')
        self.assertIn('Keep me', text)
        self.assertIn('https://example.invalid/doc', text)
        self.assertIn('未处理的宏: custom-macro', text)
        self.assertIn('原始 Confluence XHTML', text)
        self.assertIn('&lt;ac:structured-macro', text)
        self.assertIn('custom&#45;&#45;macro', text)

    def test_external_image_url_is_preserved(self):
        storage = (
            '<ac:image><ac:parameter ac:name="alt">Remote</ac:parameter>'
            '<ri:url ri:value="https://example.invalid/image.png" />'
            '</ac:image>')
        text = self.exporter._convert_storage_to_markdown(
            storage, Path(self.tmp.name) / 'page', '1')
        self.assertIn('![Remote](https://example.invalid/image.png)', text)
        self.assertEqual(self.exporter.stats['failed_images'], 0)

    def test_attachment_download_failure_makes_space_export_fail(self):
        with patch('md_export.collect_space_pages',
                   return_value=[('1', 'A', 1)]), \
                patch.object(self.exporter, 'export_page',
                             return_value=Path('a.md')):
            self.exporter.stats['failed_images'] = 1
            self.assertFalse(self.exporter.export_space('TEST'))


class TestCliSurface(unittest.TestCase):
    def test_all_page_entry_help_commands_use_utf8_and_exit_zero(self):
        scripts_dir = Path(__file__).resolve().parent.parent
        env = os.environ.copy()
        env['PYTHONDONTWRITEBYTECODE'] = '1'
        for script_name in ('md_import.py', 'md_export.py', 'math_upgrade.py',
                            'toc_upgrade.py'):
            result = subprocess.run(
                [sys.executable, '-X', 'utf8', str(scripts_dir / script_name),
                 '--help'],
                capture_output=True, text=True, encoding='utf-8', env=env)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn('usage:', result.stdout.lower())


class TestSkillDocumentationRoutes(unittest.TestCase):
    SKILL_ROOT = Path(__file__).resolve().parents[2]

    def test_skill_entry_is_compact_and_keeps_mandatory_route_gate(self):
        text = (self.SKILL_ROOT / 'SKILL.md').read_text(encoding='utf-8')
        line_count = len(text.splitlines())
        self.assertGreaterEqual(line_count, 180)
        self.assertLessEqual(line_count, 240)
        self.assertIn('在调用页面脚本、修改文件或连接服务器之前', text)
        self.assertIn('完整读取路由表列出的全部文件', text)
        self.assertIn('读取后先向用户公开回执', text)

    def test_every_direct_route_exists_and_requires_complete_read(self):
        expected = (
            'configuration-guide.md',
            'md-import-workflow.md',
            'md-import-preflight-rules.md',
            'math-upgrade-workflow.md',
            'toc-upgrade-workflow.md',
            'md-export-workflow.md',
            'page-tree-update-workflow.md',
            'maintenance-rules.md',
            'script-development-rules.md',
        )
        skill_text = (self.SKILL_ROOT / 'SKILL.md').read_text(encoding='utf-8')
        for name in expected:
            with self.subTest(name=name):
                reference = self.SKILL_ROOT / 'references' / name
                self.assertTrue(reference.is_file(), f'缺少路由文件: {name}')
                self.assertIn(name, skill_text, f'SKILL.md 未直接路由: {name}')
        for name in expected:
            with self.subTest(mandatory=name):
                text = (self.SKILL_ROOT / 'references' / name).read_text(
                    encoding='utf-8')
                self.assertIn('强制读取条件', text)
                self.assertIn('必须', text)
                self.assertIn('完整读取', text)

    def test_core_safety_redlines_remain_in_skill_entry(self):
        text = (self.SKILL_ROOT / 'SKILL.md').read_text(encoding='utf-8')
        for redline in (
                '范围不猜测', '写入前验证', '批量不误报', '并发不覆盖',
                '凭据不泄漏', 'XHTML 不破坏', '真实测试最小化',
                '权限不扩大', '临时产物清理'):
            with self.subTest(redline=redline):
                self.assertIn(redline, text)

    def test_parent_modification_standard_route_exists(self):
        standard = self.SKILL_ROOT.parent / 'SKILL_MODIFICATION_STANDARD.md'
        self.assertTrue(standard.is_file())
        skill_text = (self.SKILL_ROOT / 'SKILL.md').read_text(encoding='utf-8')
        self.assertIn('../SKILL_MODIFICATION_STANDARD.md', skill_text)


if __name__ == '__main__':
    unittest.main()
