"""Repeated search hits refer to one saved content body, never another copy."""
import json
import sqlite3
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path[:0]=[str(Path(__file__).resolve().parents[2]/'backend'),str(Path(__file__).resolve().parents[2]/'collector')]
from desktop.media_store import MediaStore


class BaiduContentStorageTest(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory(prefix='offer-baidu-content-')
        self.addCleanup(folder.cleanup)
        self.path=Path(folder.name)/'media.sqlite3'
        self.store=MediaStore(self.path)

    def collect(self,keyword,content,moment):
        task=self.store.enqueue('baidu',keyword,{'strict_entity':False})
        self.store.claim()
        with patch('desktop.baidu_store.time.time',return_value=moment):
            self.store.related.ingest_page(task['id'],dict(page=0,url='https://www.baidu.com/s?wd='+keyword),[
                dict(title='保险资讯',content=content,source_url='https://example.com/insurance',search_rank=1)])
        self.store.finish(task['id'],'done')
        return task['id']

    def test_three_searches_save_one_content_and_three_time_stamped_references(self):
        content='这份保险资讯正文只应存储一次'
        tasks=[self.collect(keyword,content,moment) for keyword,moment in [('保险',100),('公司',200),('保险',300)]]
        post=self.store.posts('baidu')['items'][0]
        self.assertEqual(self.store.posts('baidu')['total'],1)
        self.assertEqual(post['content'],content)
        history=self.store.baidu.occurrences(post['id'])
        self.assertEqual(history['total'],3)
        self.assertEqual([row['captured_at'] for row in history['items']],[300,200,100])
        self.assertEqual([row['keyword'] for row in history['items']],['保险','公司','保险'])
        self.assertEqual(post['dedup']['seen_count'],3)
        with self.store.connect() as db:
            self.assertEqual(db.execute('SELECT content FROM baidu_versions').fetchall()[0][0],content)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM baidu_versions').fetchone()[0],1)
            self.assertEqual(db.execute('SELECT content FROM posts').fetchone()[0],'')
            for table,column in [('posts','data'),('baidu_occurrences','data'),('baidu_page_results','records_json')]:
                for row in db.execute('SELECT '+column+' FROM '+table):
                    self.assertNotIn(content,row[0],table+' must store references, not body copies')
        for task_id in tasks:
            self.assertEqual(self.store.baidu_results.read(task_id)['results'][0]['content'],content)
            self.assertEqual(self.store.posts('baidu',task_id=task_id,q='正文')['total'],1)
            self.assertEqual(self.store.baidu_results.post(task_id,post['id'])['data']['content'],content)

    def test_changed_content_keeps_one_copy_per_distinct_version_and_old_task_readback(self):
        first=self.collect('保险','最初的内容',100)
        second=self.collect('保险','真正更新的内容',200)
        self.collect('公司','真正更新的内容',300)
        with self.store.connect() as db:
            self.assertEqual([r[0] for r in db.execute('SELECT content FROM baidu_versions ORDER BY id')],['最初的内容','真正更新的内容'])
        self.assertEqual(self.store.post(1)['content'],'真正更新的内容')
        self.assertEqual(self.store.baidu_results.read(first)['results'][0]['content'],'最初的内容')
        self.assertEqual(self.store.baidu_results.read(second)['results'][0]['content'],'真正更新的内容')
        self.assertTrue(self.store.baidu_results.read(first)['snapshot_complete'])

    def legacy_storage(self):
        task_id=self.collect('保险','升级前的正文',100)
        item=self.store.baidu_results.read(task_id)['results'][0]
        raw=json.dumps([item],ensure_ascii=False)
        with self.store.connect() as db:
            db.execute('DROP VIEW media_post_records')
            db.execute('DROP VIEW baidu_snapshot_records')
            db.execute("DELETE FROM media_schema_migrations WHERE version='baidu-content-references-v1'")
            db.execute('UPDATE posts SET title=?,content=?,data=?',(item['title'],item['content'],json.dumps(item['data'],ensure_ascii=False)))
            db.execute('UPDATE baidu_occurrences SET data=?',(json.dumps(item['data'],ensure_ascii=False),))
            db.execute('UPDATE baidu_page_results SET records_json=?',(raw,))
        return task_id,raw

    def test_existing_storage_compacts_copies_without_changing_legacy_snapshots_or_content(self):
        task_id,raw=self.legacy_storage()
        self.store=MediaStore(self.path)
        self.assertEqual(self.store.post(1)['content'],'升级前的正文')
        self.assertEqual(self.store.baidu.occurrences(1)['items'][0]['content'],'升级前的正文')
        self.assertEqual(self.store.baidu_results.read(task_id)['results'][0]['content'],'升级前的正文')
        with self.store.connect() as db:
            self.assertEqual(db.execute('SELECT content FROM posts').fetchone()[0],'')
            self.assertNotIn('升级前的正文',db.execute('SELECT data FROM baidu_occurrences').fetchone()[0])
            self.assertEqual(db.execute('SELECT records_json FROM baidu_page_results').fetchone()[0],raw)
            self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(),[])
        self.collect('公司','升级前的正文',200)
        self.assertEqual(MediaStore(self.path).baidu.occurrences(1)['total'],2)
        with self.store.connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM baidu_versions').fetchone()[0],1)

    def test_failed_compaction_rolls_back_bodies_views_and_marker(self):
        _,raw=self.legacy_storage()
        with self.store.connect() as db:
            db.execute("CREATE TRIGGER reject_compaction BEFORE UPDATE ON posts BEGIN SELECT RAISE(ABORT,'fixture'); END")
        with self.assertRaises(sqlite3.IntegrityError):MediaStore(self.path)
        with self.store.connect() as db:
            self.assertEqual(db.execute('SELECT content FROM posts').fetchone()[0],'升级前的正文')
            self.assertIn('升级前的正文',db.execute('SELECT data FROM baidu_occurrences').fetchone()[0])
            self.assertEqual(db.execute('SELECT records_json FROM baidu_page_results').fetchone()[0],raw)
            self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name='media_post_records'").fetchone())
            self.assertIsNone(db.execute("SELECT 1 FROM media_schema_migrations WHERE version='baidu-content-references-v1'").fetchone())


if __name__=='__main__':unittest.main()
