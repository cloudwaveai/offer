"""Apply explicit MySQL schema migrations, serialized across application workers."""
from pathlib import Path
import hashlib
import time
from .media_mysql import engine_for
from .database_config import mysql_url

VERSION='mysql-media-001'


def initialize(config):
    raw=engine_for(mysql_url(config,media=True)).raw_connection()
    lock='offer-media-schema:'+hashlib.sha256(config['media_name'].encode()).hexdigest()[:40]
    locked=False
    try:
        with raw.cursor() as cur:
            cur.execute('SELECT GET_LOCK(%s,15)',(lock,))
            locked=cur.fetchone()[0]==1
            if not locked:raise TimeoutError('舆情库迁移正在进行，未启动')
            cur.execute("SELECT COUNT(*) FROM information_schema.tables WHERE table_schema=%s AND table_name='media_schema_migrations'",(config['media_name'],))
            applied=set()
            if cur.fetchone()[0]:
                cur.execute('SELECT version FROM media_schema_migrations')
                applied={row[0] for row in cur.fetchall()}
            # MySQL DDL commits implicitly. Every statement is restartable;
            # the marker is written only after all tables and views succeed.
            directory=Path(__file__).with_name('migrations')/'mysql'
            for version,filename in ((VERSION,'001_media.sql'),('mysql-opinion-001','002_opinion.sql')):
                if version in applied:continue
                for statement in (directory/filename).read_text(encoding='utf-8').split(';'):
                    if statement.strip():cur.execute(statement)
                markers=('baidu-related-v1','baidu-results-v1','baidu-identity-v1','baidu-content-references-v1',version) if version==VERSION else (version,)
                for marker in markers:
                    cur.execute('INSERT INTO media_schema_migrations(version,applied_at) VALUES (%s,%s) ON DUPLICATE KEY UPDATE version=version',(marker,time.time()))
    finally:
        try:
            if locked:
                with raw.cursor() as cur:cur.execute('SELECT RELEASE_LOCK(%s)',(lock,))
        finally:raw.close()
