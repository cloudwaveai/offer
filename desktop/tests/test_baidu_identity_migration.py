import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

sys.path[:0]=[str(Path(__file__).resolve().parents[2]/'backend'),str(Path(__file__).resolve().parents[2]/'collector')]
from desktop.media_store import MediaStore


class BaiduMigrationTest(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='offer-baidu-migration-');self.addCleanup(self.temp.cleanup)
        self.path=Path(self.temp.name)/'media.sqlite3';self.store=MediaStore(self.path)
        self.tasks=[];self.snapshots=[]
        for index in range(2):
            task=self.store.enqueue('baidu','保险'+str(index),{'strict_entity':False});self.store.claim();self.store.finish(task['id'],'done')
            self.tasks.append(task)
        with self.store.connect() as db:
            for table in ('baidu_occurrences','baidu_fingerprint_blocks','baidu_keys','baidu_aliases','baidu_merges','baidu_articles','baidu_versions'):
                db.execute('DROP TABLE '+table)
            db.execute("DELETE FROM media_schema_migrations WHERE version='baidu-identity-v1'")
            for index,task in enumerate(self.tasks,1):
                url=f'https://baijiahao.baidu.com/s?id=123&wfr={index}'
                row=dict(id=index,platform='baidu',platform_id=str(index),title='文章',content='历史摘要'+str(index),
                    author='来源',source_url=url,published_at=None,crawled_at=1700000000+index,duplicate_of=None,data={})
                db.execute('''INSERT INTO posts(id,platform,platform_id,title,content,author,source_url,crawled_at,
                    sentiment,sentiment_score,fingerprint,data) VALUES (?,'baidu',?,?,?,?,?,?,'',0,'0000000000000000','{}')''',
                    (index,str(index),row['title'],row['content'],row['author'],url,row['crawled_at']))
                db.execute('INSERT INTO task_posts VALUES (?,?)',(task['id'],index))
                db.execute('INSERT INTO baidu_search_pages VALUES (?,?,?,?,?,?)',(task['id'],0,task['keyword'],'https://www.baidu.com/s?wd=x',row['crawled_at'],'[]'))
                raw=json.dumps([row],ensure_ascii=False);self.snapshots.append(raw)
                db.execute('INSERT INTO baidu_page_results VALUES (?,?,?,?)',(task['id'],0,raw,row['crawled_at']))

    def test_upgrade_keeps_old_ids_snapshots_and_unknown_positions_and_is_idempotent(self):
        upgraded=MediaStore(self.path)
        self.assertEqual(upgraded.posts('baidu')['total'],1)
        self.assertEqual(upgraded.posts('baidu')['items'][0]['content'],'历史摘要2')
        self.assertEqual(upgraded.posts('baidu',task_id=self.tasks[1]['id'])['items'][0]['content'],'历史摘要2')
        self.assertEqual(upgraded.post(2)['dedup']['canonical_post_id'],1)
        history=upgraded.baidu.occurrences(1)
        self.assertEqual(history['total'],2)
        self.assertTrue(all(row['position'] is None for row in history['items']))
        for task in self.tasks:self.assertTrue(upgraded.baidu_results.read(task['id'])['snapshot_complete'])
        with upgraded.connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM posts').fetchone()[0],2)
            self.assertEqual([row[0] for row in db.execute('SELECT records_json FROM baidu_page_results ORDER BY task_id')],self.snapshots)
            self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(),[])
        self.assertEqual(MediaStore(self.path).baidu.occurrences(1)['total'],2)

    def test_migration_failure_rolls_back_schema_marker_and_legacy_changes(self):
        with self.store.connect() as db:
            db.execute("CREATE TRIGGER reject_upgrade BEFORE UPDATE ON posts BEGIN SELECT RAISE(ABORT,'fixture'); END")
        with self.assertRaises(sqlite3.IntegrityError):MediaStore(self.path)
        with self.store.connect() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name='baidu_articles'").fetchone())
            self.assertIsNone(db.execute("SELECT 1 FROM media_schema_migrations WHERE version='baidu-identity-v1'").fetchone())
            self.assertEqual([row[0] for row in db.execute('SELECT records_json FROM baidu_page_results ORDER BY task_id')],self.snapshots)

    def test_legacy_links_without_snapshots_do_not_invent_capture_time_or_position(self):
        with self.store.connect() as db:
            db.execute('DELETE FROM baidu_page_results');db.execute('DELETE FROM baidu_search_pages')
        upgraded=MediaStore(self.path)
        history=upgraded.baidu.occurrences(1)
        self.assertEqual(history['total'],2)
        self.assertTrue(all(row['legacy'] and row['captured_at'] is None and row['position'] is None
                            and row['page_offset']==-1 for row in history['items']))
        result=upgraded.baidu_results.read(self.tasks[1]['id'])
        self.assertFalse(result['snapshot_complete']);self.assertEqual(result['snapshot_source'],'legacy_current_records')
