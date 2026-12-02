"""Explicit, verified SQLite -> MySQL migration; source databases stay intact."""
import argparse
from contextlib import closing
from datetime import date,datetime
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import time

import pymysql
from sqlalchemy import create_engine,MetaData,select,DateTime,Text,String
from sqlalchemy.dialects.mysql import DATETIME,LONGTEXT

from .database_config import connection_settings,identifier,mysql_url

MEDIA_ORDER=('plans','tasks','posts','task_posts','platform_state','worker_state','safety_state','safety_actions',
             'baidu_search_pages','baidu_page_results','baidu_result_archives','baidu_versions','baidu_articles',
             'baidu_keys','baidu_aliases','baidu_merges','baidu_fingerprint_blocks','baidu_occurrences','media_schema_migrations')


def admin(config):
    return pymysql.connect(host=config['host'],port=config['port'],user=config['user'],password=config['password'],
                           charset='utf8mb4',autocommit=True,connect_timeout=5,read_timeout=30,write_timeout=30)


def create_targets(config):
    names=[identifier(config['name']),identifier(config['media_name'])]
    if len(set(names))!=2:raise ValueError('业务库和舆情库必须使用不同数据库')
    with admin(config) as db,db.cursor() as cur:
        for name in names:
            cur.execute('SELECT COUNT(*) FROM information_schema.schemata WHERE schema_name=%s',(name,))
            if cur.fetchone()[0]:raise ValueError('目标数据库已存在，拒绝覆盖: '+name)
        created=[]
        try:
            for name in names:
                cur.execute('CREATE DATABASE `'+name+'` CHARACTER SET utf8mb4 COLLATE utf8mb4_bin')
                created.append(name)
        except BaseException:
            for name in created:cur.execute('DROP DATABASE `'+name+'`')
            raise


def drop_targets(config):
    from .media_mysql import engine_for
    engine_for(mysql_url(config,media=True)).dispose()
    with admin(config) as db,db.cursor() as cur:
        for name in (config['media_name'],config['name']):
            cur.execute('DROP DATABASE `'+identifier(name)+'`')
            cur.execute('SELECT COUNT(*) FROM information_schema.schemata WHERE schema_name=%s',(name,))
            if cur.fetchone()[0]:raise RuntimeError('迁移目标清理未完成: '+name)


def backup(root):
    directory=root/'backups'/('mysql-migration-'+datetime.now().strftime('%Y%m%d-%H%M%S-%f'))
    directory.mkdir(parents=True,exist_ok=False)
    for name in ('offer.sqlite3','media.sqlite3'):
        path=root/name
        if not path.is_file():raise FileNotFoundError('源数据库缺失: '+name)
        with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=15)) as source,closing(sqlite3.connect(directory/name)) as dest:
            deadline=time.monotonic()+30
            def progress(*_):
                if time.monotonic()>deadline:raise TimeoutError('SQLite 一致性备份超时')
            source.backup(dest,pages=256,progress=progress)
            if dest.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise RuntimeError('源备份校验失败')
    settings=root/'settings.json'
    if settings.exists():(directory/'settings.json').write_bytes(settings.read_bytes())
    return directory


def digest(rows):
    def value(item):
        if isinstance(item,(datetime,date)):return item.isoformat(sep=' ') if isinstance(item,datetime) else item.isoformat()
        if isinstance(item,bytes):return item.hex()
        return item
    records=[json.dumps([value(item) for item in row],ensure_ascii=False,separators=(',',':')) for row in rows]
    return hashlib.sha256('\n'.join(sorted(records)).encode()).hexdigest()


def copy_business(source_path,config):
    backend=str(Path(__file__).resolve().parents[1]/'backend')
    if backend not in sys.path:sys.path.insert(0,backend)
    from app.database import Base
    from app import models  # register the existing business contract
    source=create_engine('sqlite:///'+str(source_path))
    target=create_engine(mysql_url(config),connect_args={'connect_timeout':5,'read_timeout':30,'write_timeout':30})
    source_schema=MetaData();target_schema=MetaData()
    try:
        source_schema.reflect(source)
        for table in Base.metadata.sorted_tables:table.to_metadata(target_schema)
        for table in source_schema.sorted_tables:
            if table.name not in target_schema.tables:table.to_metadata(target_schema)
        for table in target_schema.tables.values():
            for column in table.columns:
                if isinstance(column.type,DateTime):column.type=DATETIME(fsp=6)
                elif isinstance(column.type,Text):column.type=LONGTEXT()
                elif isinstance(column.type,String) and not column.type.length:column.type=String(1024)
        target_schema.create_all(target)
        counts={}
        with source.connect() as src,target.begin() as dest:
            for table in source_schema.sorted_tables:
                dest_table=target_schema.tables[table.name]
                rows=[dict(row) for row in src.execute(select(table)).mappings()]
                for start in range(0,len(rows),200):dest.execute(dest_table.insert(),rows[start:start+200])
                columns=[column.name for column in table.columns]
                expected=[tuple(row[name] for name in columns) for row in rows]
                actual=dest.execute(select(*(dest_table.c[name] for name in columns))).all()
                if digest(expected)!=digest(actual):raise RuntimeError('业务数据核对失败: '+table.name)
                counts[table.name]=len(rows)
        return counts
    finally:source.dispose();target.dispose()


def copy_media(source_path,config):
    from .media_mysql_schema import initialize
    from .media_mysql import connect
    initialize(config)
    counts={}
    with closing(sqlite3.connect(source_path)) as src,connect(config) as dest:
        dest.execute('BEGIN IMMEDIATE')
        dest.execute("DELETE FROM media_schema_migrations WHERE version<>'mysql-media-001'")
        for table in MEDIA_ORDER:
            columns=[row[1] for row in src.execute('PRAGMA table_info('+table+')')]
            rows=[list(row) for row in src.execute('SELECT * FROM '+table)]
            if table=='baidu_keys':
                for row in rows:row[columns.index('key')]=hashlib.sha256(row[columns.index('key')].encode()).hexdigest()
            projection=','.join('`'+column+'`' for column in columns)
            statement='INSERT INTO '+table+' ('+projection+') VALUES ('+','.join('?' for _ in columns)+')'
            for start in range(0,len(rows),200):dest.executemany(statement,rows[start:start+200])
            where=" WHERE version<>'mysql-media-001'" if table=='media_schema_migrations' else ''
            actual=[tuple(row.values()) for row in dest.execute('SELECT '+projection+' FROM '+table+where)]
            if digest(rows)!=digest(actual):raise RuntimeError('舆情数据核对失败: '+table)
            counts[table]=len(rows)
    return counts


def migrate(root,config,activate=False):
    root=Path(root).resolve();directory=backup(root);created=False;activated=False
    original=(root/'settings.json').read_bytes() if (root/'settings.json').exists() else None
    try:
        # Upgrade only the backup copy if it predates the latest SQLite schema.
        from .media_store import MediaStore
        MediaStore(directory/'media.sqlite3')
        create_targets(config);created=True
        counts={'business':copy_business(directory/'offer.sqlite3',config),
                'media':copy_media(directory/'media.sqlite3',config)}
        report={'status':'verified','database':config['name'],'media_database':config['media_name'],
                'tables':counts,'source_preserved':True,'activated':False}
        report_path=directory/'migration-report.json'
        report_path.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
        if activate:
            if original is None or (root/'settings.json').read_bytes()!=original:raise RuntimeError('配置在迁移期间发生变化，未切换')
            values=json.loads(original)
            values['database']={'mode':'mysql','db_host':config['host'],'db_port':config['port'],
                'db_user':config['user'],'db_password':config['password'],'db_name':config['name'],
                'media_db_name':config['media_name']}
            from .state import write_json
            write_json(root/'settings.json',values);report['activated']=True;activated=True
            try:report_path.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
            except OSError:report['warning']='配置已切换，报告状态写入失败；已保留 MySQL 数据库，请以实际配置为准'
        return report
    except BaseException:
        if created and not activated:drop_targets(config)
        raise


def main():
    parser=argparse.ArgumentParser(description='备份并迁移桌面 SQLite 数据到新的 MySQL 库；请先关闭软件')
    parser.add_argument('--data-directory',required=True)
    parser.add_argument('--database',required=True)
    parser.add_argument('--media-database',required=True)
    parser.add_argument('--apply',action='store_true')
    args=parser.parse_args()
    if not args.apply:parser.error('请先关闭软件，再显式传入 --apply 执行迁移')
    config=connection_settings();config.update(mode='mysql',name=identifier(args.database),media_name=identifier(args.media_database))
    print(json.dumps(migrate(args.data_directory,config,activate=True),ensure_ascii=False))


if __name__=='__main__':main()
