"""Stable data identity and local snapshots before a different application version opens data."""
from datetime import datetime, timezone
from contextlib import closing
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import tempfile
import time

CONTRACT = json.loads(Path(__file__).with_name('storage-contract.json').read_text(encoding='utf-8'))


def application_version():
    return json.loads(Path(__file__).with_name('package.json').read_text(encoding='utf-8'))['version']


def prepare_storage(root):
    from .state import read_json, write_json
    marker = root / 'storage-state.json'
    previous = read_json(marker)
    version = application_version()
    if marker.exists():
        if (previous.get('app_id') != CONTRACT['app_id'] or
                type(previous.get('format_version')) is not int or
                previous['format_version'] != CONTRACT['format_version']):
            raise RuntimeError('本地数据版本不兼容，请使用匹配的软件版本；未修改已有配置和数据')
        if previous.get('application_version') == version:
            return
    files = [root / name for name in ('settings.json', 'ai-prompts.json', 'config.toml', 'node_state.json',
                                      'storage-state.json', 'media-attention.json', *CONTRACT['databases'])]
    existing = [file for file in files if file.is_file()]
    snapshot = ''
    if existing:
        directory = root / 'backups'
        directory.mkdir(exist_ok=True)
        temporary = Path(tempfile.mkdtemp(prefix='.pre-upgrade-', dir=directory))
        try:
            entries = {}
            config=read_json(root/'settings.json')
            if config.get('database',{}).get('mode')=='mysql':
                from .database_config import connection_settings
                from .mysql_backup import snapshot as mysql_snapshot
                target=temporary/'mysql.sql'
                mysql_snapshot(connection_settings(config),target)
                with target.open('rb') as stream:digest=hashlib.file_digest(stream,'sha256').hexdigest()
                entries['mysql.sql']={'bytes':target.stat().st_size,'sha256':digest}
            for source in existing:
                target = temporary / source.name
                if source.name in CONTRACT['databases']:
                    # SQLite backup includes committed WAL content; a raw file copy does not.
                    source_db = sqlite3.connect(source.resolve().as_uri() + '?mode=ro', uri=True, timeout=15)
                    try:
                        with closing(sqlite3.connect(target)) as target_db:
                            deadline = time.monotonic() + 30
                            def progress(*_args):
                                if time.monotonic() > deadline:
                                    raise TimeoutError('升级前数据库备份超时，已停止启动')
                            source_db.backup(target_db, pages=256, progress=progress)
                            if target_db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                                raise RuntimeError('升级前数据库备份校验失败')
                    finally:
                        source_db.close()
                else:
                    shutil.copy2(source, target)
                with target.open('rb') as stream:
                    digest = hashlib.file_digest(stream, 'sha256').hexdigest()
                entries[source.name] = {'bytes': target.stat().st_size, 'sha256': digest}
            write_json(temporary / 'manifest.json', {
                'from_version': previous.get('application_version', 'legacy'),
                'to_version': version, 'files': entries,
            })
            stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
            target_directory = directory / ('pre-upgrade-' + stamp)
            temporary.rename(target_directory)
            snapshot = str(target_directory.relative_to(root))
        except BaseException:
            shutil.rmtree(temporary)
            raise
    write_json(marker, {'app_id': CONTRACT['app_id'], 'format_version': CONTRACT['format_version'],
                        'application_version': version, 'pre_upgrade_backup': snapshot})
