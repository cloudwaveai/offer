"""Upgrade real temporary SQLite/WAL data without touching installed user data."""
import hashlib
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from desktop import state, storage


class StorageUpgradeTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix='offer-upgrade-test-')
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.environment = patch.dict(os.environ, {'OFFER_DESKTOP_DATA': str(self.root)})
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def test_storage_identity_is_frozen_across_product_changes(self):
        self.assertEqual(storage.CONTRACT, {
            'app_id': 'local.offer.desktop', 'data_directory': 'OfferDesktop',
            'browser_directory': ['browser', 'electron'], 'settings_file': 'settings.json',
            'databases': ['offer.sqlite3', 'media.sqlite3'], 'format_version': 1,
            'required_secrets': ['secret_key', 'ingest_key', 'field_enc_key', 'admin_password'],
            'partitions': {role: 'persist:' + role for role in
                           ('manage', 'recruit', 'company', 'douyin', 'weibo', 'toutiao', 'baidu')},
        })

    def test_restarting_keeps_settings_bytes_unknown_fields_and_node_identity(self):
        settings = state.initialize()
        settings.update(ocr_service_url='http://127.0.0.1:5678', deepseek_model='custom-model',
                        future_setting={'keep': True})
        settings.pop('feishu_base_url')  # Missing defaults are applied in memory only.
        state.write_json(self.root / 'settings.json', settings)
        (self.root / 'config.toml').write_text('# existing user config\n', encoding='utf-8')
        state.write_json(self.root / 'node_state.json', {'node_id': 'keep-id', 'caps': ['ocr'], 'keep': 1})
        before = {name: (self.root / name).read_bytes() for name in
                  ('settings.json', 'config.toml', 'node_state.json')}
        for _ in range(2):
            state.create_runtime()
        for name, content in before.items():
            self.assertEqual((self.root / name).read_bytes(), content)
        self.assertEqual(state.load_settings()['deepseek_model'], 'custom-model')
        self.assertEqual(state.load_settings()['feishu_base_url'], 'https://open.feishu.cn')
        self.assertEqual(state.worker_environment()['COLLECTOR_CONFIG'], str(self.root / 'collector-runtime.toml'))

    def test_upgrade_snapshot_includes_wal_rows_and_keeps_settings_and_cookies(self):
        state.initialize()
        cookie = self.root / 'browser/electron/Partitions/company/Network/Cookies'
        cookie.parent.mkdir(parents=True)
        cookie.write_bytes(b'existing-cookie-file')
        attention={'version':1,'roles':{'toutiao':{'blocked':True,'code':'verification_frame'}}}
        state.write_json(self.root/'media-attention.json',attention)
        prompts={'items':[{'id':'saved','name':'业务提示词','scene':'resume_summary','content':'保留时间'}],
                 'bindings':{'resume_summary':'saved'}}
        state.write_json(self.root/'ai-prompts.json',prompts)
        settings_before = (self.root / 'settings.json').read_bytes()
        with closing(sqlite3.connect(self.root / 'offer.sqlite3')) as database:
            database.execute('PRAGMA journal_mode=WAL')
            database.execute('CREATE TABLE original (value TEXT)')
            database.execute('INSERT INTO original VALUES (?)', ('original encrypted content',))
            database.commit()
            with patch('desktop.storage.application_version', return_value='1.1.0'):
                state.initialize()
                state.initialize()
            snapshots = list((self.root / 'backups').glob('pre-upgrade-*'))
            self.assertEqual(len(snapshots), 1)
            with closing(sqlite3.connect(snapshots[0] / 'offer.sqlite3')) as backup:
                self.assertEqual(backup.execute('SELECT value FROM original').fetchone()[0], 'original encrypted content')
            manifest = state.read_json(snapshots[0] / 'manifest.json')
            self.assertEqual(state.read_json(snapshots[0]/'media-attention.json'),attention)
            self.assertEqual(state.read_json(snapshots[0]/'ai-prompts.json'),prompts)
            for name, entry in manifest['files'].items():
                self.assertEqual(hashlib.sha256((snapshots[0] / name).read_bytes()).hexdigest(), entry['sha256'])
            self.assertEqual(database.execute('SELECT count(*) FROM original').fetchone()[0], 1)
        self.assertEqual((self.root / 'settings.json').read_bytes(), settings_before)
        self.assertEqual(cookie.read_bytes(), b'existing-cookie-file')
        self.assertEqual(state.read_json(self.root/'ai-prompts.json'),prompts)

    def test_missing_secrets_and_invalid_settings_never_get_reinitialized(self):
        config = state.initialize()
        for key in storage.CONTRACT['required_secrets']:
            broken = {name: value for name, value in config.items() if name != key}
            state.write_json(self.root / 'settings.json', broken)
            before = (self.root / 'settings.json').read_bytes()
            with self.assertRaisesRegex(RuntimeError, '不会自动重置'):
                state.initialize()
            self.assertEqual((self.root / 'settings.json').read_bytes(), before)
        (self.root / 'settings.json').write_text('{broken', encoding='utf-8')
        with self.assertRaises(json.JSONDecodeError):
            state.initialize()
        self.assertEqual((self.root / 'settings.json').read_text(), '{broken')

    def test_newer_data_format_and_failed_backup_leave_original_files_unchanged(self):
        state.initialize()
        marker = self.root / 'storage-state.json'
        original_marker = marker.read_bytes()
        settings = (self.root / 'settings.json').read_bytes()
        state.write_json(marker, {'app_id': storage.CONTRACT['app_id'], 'format_version': 2})
        future_marker = marker.read_bytes()
        with self.assertRaisesRegex(RuntimeError, '不兼容'):
            state.initialize()
        self.assertEqual(marker.read_bytes(), future_marker)
        marker.write_bytes(original_marker)
        with patch('desktop.storage.application_version', return_value='1.1.0'), \
                patch('desktop.storage.shutil.copy2', side_effect=OSError('disk full')):
            with self.assertRaisesRegex(OSError, 'disk full'):
                state.initialize()
        self.assertEqual(marker.read_bytes(), original_marker)
        self.assertEqual((self.root / 'settings.json').read_bytes(), settings)
        self.assertEqual(list((self.root / 'backups').iterdir()), [])


if __name__ == '__main__':
    unittest.main()
