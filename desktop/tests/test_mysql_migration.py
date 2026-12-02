"""Migration exercises actual MySQL, with exact source preservation and cleanup."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from sqlalchemy import create_engine,select

sys.path[:0]=[str(Path(__file__).resolve().parents[2]/'backend'),str(Path(__file__).resolve().parents[2]/'collector')]
from desktop.tests.mysql_fixture import databases,admin
from desktop.migrate_mysql import migrate
from desktop.media_store import MediaStore
from desktop.database_config import mysql_url,environment


class MySQLMigrationTest(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory(prefix='offer-mysql-migration-');self.addCleanup(folder.cleanup)
        self.root=Path(folder.name)
        self.config=databases(self,create=False)
        self.values={'secret_key':'keep-secret','field_enc_key':'keep-encryption','custom':'keep-configuration'}
        (self.root/'settings.json').write_text(json.dumps(self.values),encoding='utf-8')
        from app.database import Base
        from app.models import Candidate
        engine=create_engine('sqlite:///'+str(self.root/'offer.sqlite3'))
        try:
            Base.metadata.create_all(engine)
            with engine.begin() as db:db.execute(Candidate.__table__.insert(),dict(id=71,geek_id='original-geek',name='原姓名',seen_count=3))
        finally:engine.dispose()
        self.store=MediaStore(self.root/'media.sqlite3')
        for keyword in ('保险','公司'):
            task=self.store.enqueue('baidu',keyword,{'strict_entity':False});self.store.claim()
            self.store.related.ingest_page(task['id'],dict(page=0,url='https://www.baidu.com/s?wd='+keyword),[
                dict(title='原有标题',content='正文仅存一份',source_url='https://example.com/article',search_rank=1)])
            self.store.finish(task['id'],'done')
        self.original={name:(self.root/name).read_bytes() for name in ('offer.sqlite3','settings.json')}

    def test_verified_migration_activates_mysql_without_changing_secrets_or_source(self):
        report=migrate(self.root,self.config,activate=True)
        self.assertTrue(report['activated']);self.assertEqual(report['status'],'verified')
        values=json.loads((self.root/'settings.json').read_text(encoding='utf-8'))
        self.assertEqual({key:values[key] for key in self.values},self.values)
        env=environment(values,self.root)
        self.assertEqual(env['SQLITE_PATH'],'');self.assertEqual(env['DB_NAME'],self.config['name'])
        engine=create_engine(mysql_url(self.config))
        try:
            from app.models import Candidate
            with engine.connect() as db:
                row=db.execute(select(Candidate.__table__).where(Candidate.id==71)).mappings().one()
                self.assertEqual((row['geek_id'],row['name'],row['seen_count']),('original-geek','原姓名',3))
        finally:engine.dispose()
        restored=MediaStore(self.root/'media.sqlite3',mysql_config=self.config)
        self.assertEqual(restored.posts('baidu')['total'],1)
        self.assertEqual(restored.post(1)['content'],'正文仅存一份')
        self.assertEqual(restored.baidu.occurrences(1)['total'],2)
        with restored.connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM baidu_versions').fetchone()[0],1)
        self.assertEqual((self.root/'offer.sqlite3').read_bytes(),self.original['offer.sqlite3'])

    def test_failure_removes_only_new_targets_and_keeps_original_settings(self):
        with patch('desktop.migrate_mysql.copy_media',side_effect=RuntimeError('controlled failure')):
            with self.assertRaisesRegex(RuntimeError,'controlled failure'):migrate(self.root,self.config,activate=True)
        self.assertEqual((self.root/'settings.json').read_bytes(),self.original['settings.json'])
        with admin(self.config) as db,db.cursor() as cur:
            for name in (self.config['name'],self.config['media_name']):
                cur.execute('SELECT COUNT(*) FROM information_schema.schemata WHERE schema_name=%s',(name,))
                self.assertEqual(cur.fetchone()[0],0)

    def test_existing_database_is_never_overwritten_or_deleted(self):
        with admin(self.config) as db,db.cursor() as cur:
            cur.execute('CREATE DATABASE `'+self.config['name']+'`')
            cur.execute('CREATE TABLE `'+self.config['name']+'`.preserved(value INT)')
            cur.execute('INSERT INTO `'+self.config['name']+'`.preserved VALUES (42)')
        with self.assertRaisesRegex(ValueError,'目标数据库已存在'):migrate(self.root,self.config)
        with admin(self.config) as db,db.cursor() as cur:
            cur.execute('SELECT value FROM `'+self.config['name']+'`.preserved')
            self.assertEqual(cur.fetchone()[0],42)

    def test_report_write_failure_after_activation_never_deletes_the_live_database(self):
        original=Path.write_text;writes=[]
        def fail_report(path,*args,**kwargs):
            if path.name=='migration-report.json':
                writes.append(1)
                if len(writes)==2:raise OSError('controlled report failure')
            return original(path,*args,**kwargs)
        with patch.object(Path,'write_text',fail_report):report=migrate(self.root,self.config,activate=True)
        self.assertTrue(report['activated']);self.assertIn('warning',report)
        with admin(self.config) as db,db.cursor() as cur:
            cur.execute('SELECT COUNT(*) FROM `'+self.config['name']+'`.candidate')
            self.assertEqual(cur.fetchone()[0],1)


if __name__=='__main__':unittest.main()
