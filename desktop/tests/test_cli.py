"""CLI contracts: no browser or production writes."""
import contextlib
import io
import json
from pathlib import Path
import sys
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import httpx

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / 'backend')]


class CliContractTest(unittest.TestCase):
    def invoke(self, argv, handler=None, root=None):
        from desktop.cli import main
        from desktop.cli.client import LocalClient
        output = io.StringIO()
        def client():
            return LocalClient(root=root, transport=httpx.MockTransport(handler))
        with contextlib.redirect_stdout(output):
            code = main(argv, client_factory=client)
        return code, json.loads(output.getvalue())

    def test_capabilities_and_dry_run_work_without_running_app(self):
        code, result = self.invoke(['capabilities'])
        self.assertEqual(code, 0)
        commands = result['data']['commands']
        self.assertTrue(any(c['command'] == 'boss tasks company' for c in commands))
        code, result = self.invoke(['--dry-run', 'media', 'tasks', 'create', 'weibo', '半糖', '--max-items', '10'])
        self.assertEqual(code, 0)
        self.assertEqual(result['data']['path'], '/api/desktop/media/tasks')
        self.assertEqual(result['data']['json']['options']['max_items'], 10)
        self.assertEqual(result['data']['json']['keyword'], '半糖')

    def test_baidu_uses_total_pages_and_refuses_row_limit_flags(self):
        code,result=self.invoke(['--dry-run','media','tasks','create','baidu','环平保险','--pages','3'])
        self.assertEqual(code,0)
        self.assertEqual(result['data']['json']['options'],{'max_pages':3,'strict_entity':False,'aliases':[]})
        for flags in (['--max-items','10'],['--max-scrolls','1'],['--pages','0']):
            code,_=self.invoke(['--dry-run','media','tasks','create','baidu','环平保险',*flags])
            self.assertEqual(code,2)
        code,_=self.invoke(['--dry-run','media','tasks','create','weibo','保险','--pages','2'])
        self.assertEqual(code,2)

    def test_invalid_inputs_fail_before_any_http(self):
        for argv in (
            ['media', 'tasks', 'create', 'weibo', '  '],
            ['media', 'tasks', 'create', 'weibo', 'a', '--max-items', '201'],
            ['boss', 'tasks', 'company', 'brand'],
            ['boss', 'tasks', 'company', 'brand', '--detect-only', '--position', '1'],
            ['boss', 'jobs', 'brand'],
            ['boss', 'jd', '../settings', 'job'],
            ['media', 'tasks', 'pause', '0'],
            ['platforms', 'open', 'https://evil.example'],
            ['media', 'posts', 'list', 'weibo', '--page-size', '101'],
            ['media', 'posts', 'list', 'weibo', '--sentiment', 'negative'],
        ):
            with self.subTest(argv=argv):
                code, result = self.invoke(argv)
                self.assertEqual(code, 2)
                self.assertFalse(result['ok'])
                self.assertEqual(result['error']['code'], 'invalid_arguments')

    def test_company_collection_and_cancel_keep_existing_semantics(self):
        _, result = self.invoke(['--dry-run', 'boss', 'tasks', 'company', 'brand',
                                 '--position', '100', '--position', '200', '--name', '企业'])
        self.assertEqual(result['data']['json'], dict(mode='company', brand_id='brand',
                          brand_name='企业', position_lv1_list=['100', '200'], detect_only=False))
        _, result = self.invoke(['--dry-run', 'boss', 'tasks', 'cancel', '12'])
        self.assertEqual(result['data']['path'], '/api/collect/tasks/12/cancel')

    def test_real_boss_identifier_is_accepted_without_path_interpretation(self):
        brand = '07197036decb83430XJ7296-EA~~'
        code, result = self.invoke(['--dry-run', 'boss', 'jd', brand, 'job-123~'])
        self.assertEqual(code, 0)
        self.assertEqual(result['data']['path'], f'/api/company/{brand}/job_jd')
        self.assertEqual(result['data']['params'], {'job_id': 'job-123~'})

    def test_runtime_port_validation_and_missing_session_are_read_only(self):
        from desktop.cli.client import LocalClient, CLIError
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for value in (True, '8080', 0, 65536, 'http://evil.example'):
                (root / 'runtime.json').write_text(json.dumps({'server_port': value}))
                with self.assertRaises(CLIError) as caught:
                    LocalClient(root=root)
                self.assertEqual(caught.exception.code, 'invalid_runtime')
            (root / 'runtime.json').write_text('{bad')
            with self.assertRaises(CLIError): LocalClient(root=root)
            (root / 'runtime.json').write_text('{"server_port": 12345}')
            with self.assertRaises(CLIError) as caught: LocalClient(root=root)
            self.assertEqual(caught.exception.code, 'login_required')
            self.assertEqual(sorted(p.name for p in root.iterdir()), ['runtime.json'])

    def test_authenticated_requests_and_failures_never_retry_or_leak(self):
        from desktop.cli.client import LocalClient
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'runtime.json').write_text('{"server_port": 12345}')
            for status, expected, exit_code in [(401, 'login_required', 4), (403, 'permission_denied', 4),
                   (409, 'conflict', 5), (429, 'rate_limited', 5), (503, 'service_error', 6),
                   (302, 'redirect_refused', 6), (404, 'not_found', 5), (422, 'request_rejected', 5)]:
                seen = []
                def handler(request):
                    seen.append(request)
                    return httpx.Response(status, json={'detail': 'SECRET-TOKEN'}, headers={'location':'https://evil.example'})
                with patch('desktop.cli.client.load_session', return_value='SECRET-TOKEN'):
                    code, result = self.invoke(['media', 'tasks', 'pause', '1'], handler, root)
                self.assertEqual((code, result['error']['code']), (exit_code, expected))
                self.assertEqual(len(seen), 1)
                self.assertEqual(str(seen[0].url), 'http://127.0.0.1:12345/api/desktop/media/tasks/1/pause')
                self.assertEqual(seen[0].headers['authorization'], 'Bearer SECRET-TOKEN')
                self.assertNotIn('SECRET-TOKEN', json.dumps(result))
            def success(request): return httpx.Response(200, json={'items': [], 'total': 0})
            with patch('desktop.cli.client.load_session', return_value='SECRET-TOKEN'):
                code, result = self.invoke(['media', 'posts', 'list', 'weibo', '--task-id', '9'], success, root)
            self.assertEqual((code, result['data']), (0, {'items': [], 'total': 0}))

    def test_export_refuses_overwrite_and_cleans_failed_download(self):
        from desktop.cli.client import LocalClient, CLIError
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'runtime.json').write_text('{"server_port": 12345}')
            destination = root / 'results.csv'
            def handler(request):
                return httpx.Response(200, content='平台,内容\n微博,测试\n'.encode(), headers={'content-type':'text/csv; charset=utf-8'})
            with patch('desktop.cli.client.load_session', return_value='SECRET'):
                with LocalClient(root=root, transport=httpx.MockTransport(handler)) as client:
                    client.export('/api/desktop/media/export', {'platform':'weibo'}, destination)
                    self.assertIn('微博', destination.read_text(encoding='utf-8'))
                    with self.assertRaises(CLIError): client.export('/api/desktop/media/export', {}, destination)
                destination.unlink()
                class Broken(httpx.SyncByteStream):
                    def __iter__(self):
                        yield b'partial'
                        raise httpx.ReadError('SECRET')
                with LocalClient(root=root, transport=httpx.MockTransport(lambda req: httpx.Response(
                        200, stream=Broken(), headers={'content-type':'text/csv'}))) as client:
                    with self.assertRaises(CLIError): client.export('/api/desktop/media/export', {}, destination)
            self.assertFalse(destination.exists())
            self.assertEqual(sorted(p.name for p in root.iterdir()), ['runtime.json'])

    def test_all_command_mappings_and_filters(self):
        cases = [
            (['status'], 'GET', '/api/desktop/platforms', None),
            (['auth', 'status'], 'GET', '/api/desktop/auth/me', None),
            (['platforms', 'list'], 'GET', '/api/desktop/platforms', None),
            (['platforms', 'check'], 'POST', '/api/desktop/platforms/check', None),
            (['platforms', 'open', 'boss-company'], 'POST', '/api/desktop/action/login-company', None),
            (['platforms', 'open', 'boss-recruit'], 'POST', '/api/desktop/action/login-recruit', None),
            (['platforms', 'open', 'weibo'], 'POST', '/api/desktop/action/login-weibo', None),
            (['media', 'sources'], 'GET', '/api/desktop/media/sources', None),
            (['media', 'tasks', 'list', 'douyin', '--page', '2', '--page-size', '10'], 'GET',
             '/api/desktop/media/tasks', {'platform':'douyin', 'page':2, 'page_size':10}),
            (['media', 'tasks', 'show', '13'], 'GET', '/api/desktop/media/tasks/13', None),
            (['media', 'tasks', 'results', '13'], 'GET', '/api/desktop/media/tasks/13/results', None),
            (['media', 'tasks', 'rerun', '13'], 'POST', '/api/desktop/media/tasks/13/rerun', None),
            (['media', 'posts', 'show', '13'], 'GET', '/api/desktop/media/posts/13', None),
            (['media','related','list','baidu','--task-id','9'],'GET','/api/desktop/media/related-searches',
             {'platform':'baidu','task_id':9,'page':1,'page_size':20}),
            (['media','related','export','baidu','--output','related.csv'],'GET','/api/desktop/media/related-searches/export',{'platform':'baidu'}),
            (['media', 'posts', 'list', 'baidu', '--query', '保险', '--include-duplicates'],
             'GET', '/api/desktop/media/posts', {'platform':'baidu', 'q':'保险',
             'include_duplicates':True, 'page':1, 'page_size':20}),
            (['media', 'posts', 'export', 'toutiao', '--output', 'x.csv'], 'GET', '/api/desktop/media/export',
             {'platform':'toutiao', 'include_duplicates':False}),
            (['boss', 'companies'], 'GET', '/api/company/brands', None),
            (['boss', 'positions', 'brand'], 'GET', '/api/company/brand/positions', None),
            (['boss', 'jobs', 'brand', '--position', '__ALL__'], 'GET', '/api/company/brand/jobs', {'position_lv1':'__ALL__'}),
            (['boss', 'tasks', 'list', '--mode', 'company', '--status', 'done'], 'GET', '/api/collect/tasks',
             {'page':1, 'size':20, 'mode':'company', 'status':'done'}),
            (['candidates', 'list', '--query', '销售'], 'GET', '/api/candidates', {'q':'销售', 'page':1, 'size':20}),
            (['people', 'list'], 'GET', '/api/resume/persons', {'page':1, 'size':20}),
        ]
        for argv, method, path, params in cases:
            with self.subTest(argv=argv):
                code, result = self.invoke(['--dry-run', *argv])
                self.assertEqual(code, 0)
                self.assertEqual((result['data']['method'], result['data']['path']), (method, path))
                self.assertEqual(result['data'].get('params'), params)
        _, result = self.invoke(['--dry-run', 'boss', 'tasks', 'search', '销售', '--target-count', '10',
                                 '--no-detail', '--current-position'])
        self.assertEqual(result['data']['json'], dict(mode='search', keyword='销售', target_count=10,
                                                    auto_detail=False, unlimited_job=False))
        _, result = self.invoke(['--dry-run', 'boss', 'tasks', 'company', 'brand', '--detect-only'])
        self.assertEqual(result['data']['json']['position_lv1_list'], [])
        self.assertTrue(result['data']['json']['detect_only'])
        code, _ = self.invoke(['--dry-run', 'media', 'tasks', 'create', 'weibo', 'k', *(['--alias', 'k'] * 21)])
        self.assertEqual(code, 2)

    def test_session_uses_persisted_encryption_key_and_restores_configuration(self):
        from app.config import settings
        from desktop.cli.client import load_session, CLIError
        from desktop.oa_session import OASession
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'settings.json').write_text('{"field_enc_key":"cli-fixture-key"}')
            with patch.object(settings, 'field_enc_key', 'cli-fixture-key'):
                OASession(root / 'oa-session.json').save('test-oa-token')
            previous = settings.field_enc_key
            before = {p.name:p.read_bytes() for p in root.iterdir()}
            self.assertEqual(load_session(root), 'test-oa-token')
            self.assertEqual(settings.field_enc_key, previous)
            self.assertEqual(before, {p.name:p.read_bytes() for p in root.iterdir()})
            for body in ('{"token":"plaintext"}', '{bad', '{"token":"enc:v1:invalid"}'):
                (root / 'oa-session.json').write_text(body)
                with self.assertRaises(CLIError): load_session(root)
                self.assertEqual(settings.field_enc_key, previous)

    def test_network_invalid_responses_and_interrupt_are_structured(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'runtime.json').write_text('{"server_port":12345}')
            for handler, expected in [
                (lambda req: httpx.Response(200, text='<html>SECRET</html>'), 'invalid_response'),
                (lambda req: httpx.Response(200, json='SECRET'), 'invalid_response'),
                (lambda req: (_ for _ in ()).throw(httpx.ConnectError('SECRET')), 'connection_failed'),
                (lambda req: (_ for _ in ()).throw(KeyboardInterrupt()), 'interrupted'),
                (lambda req: (_ for _ in ()).throw(RuntimeError('SECRET')), 'internal_error'),
            ]:
                with patch('desktop.cli.client.load_session', return_value='SECRET'):
                    code, result = self.invoke(['status'], handler, root)
                self.assertNotEqual(code, 0)
                self.assertEqual(result['error']['code'], expected)
                self.assertNotIn('SECRET', json.dumps(result))

    def test_export_rejects_wrong_content_and_file_creation_race(self):
        from desktop.cli.client import LocalClient, CLIError
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'runtime.json').write_text('{"server_port":12345}')
            target = root / 'out.csv'
            with patch('desktop.cli.client.load_session', return_value='SECRET'):
                with LocalClient(root=root, transport=httpx.MockTransport(lambda req: httpx.Response(200, json={}))) as client:
                    with self.assertRaises(CLIError): client.export('/api/desktop/media/export', {}, target)
                def concurrent(request):
                    target.write_text('user-data')
                    return httpx.Response(200, content=b'csv', headers={'content-type':'text/csv'})
                with LocalClient(root=root, transport=httpx.MockTransport(concurrent)) as client:
                    with self.assertRaises(CLIError) as caught: client.export('/api/desktop/media/export', {}, target)
                self.assertEqual(caught.exception.code, 'file_exists')
                self.assertEqual(target.read_text(), 'user-data')
                target.unlink()
                with LocalClient(root=root, transport=httpx.MockTransport(concurrent)) as client:
                    with self.assertRaises(CLIError) as caught:
                        client.export('/api/desktop/media/export', {}, root/'missing'/'out.csv')
                self.assertEqual(caught.exception.code, 'file_error')
            self.assertEqual(sorted(p.name for p in root.iterdir()), ['runtime.json'])

    def test_console_launchers_work_from_another_directory(self):
        with tempfile.TemporaryDirectory() as folder:
            for args in ([sys.executable, str(ROOT/'desktop'/'main.py'), '--cli', '--dry-run', 'status'],):
                process = subprocess.run(args, cwd=folder, capture_output=True, encoding='utf-8', timeout=20)
                self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
                self.assertEqual(json.loads(process.stdout)['data']['path'], '/api/desktop/platforms')
            process = subprocess.run(['cmd', '/d', '/c', str(ROOT/'offer-cli.cmd'), '--help'], cwd=folder,
                                     capture_output=True, encoding='utf-8', timeout=20)
            self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
            self.assertTrue(json.loads(process.stdout)['data']['embedded'])
            process = subprocess.run([sys.executable, '-m', 'desktop.cli', '--help'], cwd=ROOT,
                                     capture_output=True, encoding='utf-8', timeout=20)
            self.assertEqual(process.returncode, 0)
            self.assertIn('capabilities', process.stdout)


if __name__ == '__main__': unittest.main()
