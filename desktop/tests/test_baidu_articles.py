import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path[:0]=[str(Path(__file__).resolve().parents[2]/'backend'),str(Path(__file__).resolve().parents[2]/'collector')]
from desktop.media_store import MediaStore


class BaiduArticlesTest(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='offer-baidu-identity-');self.addCleanup(self.temp.cleanup)
        self.path=Path(self.temp.name)/'media.sqlite3';self.store=MediaStore(self.path)

    def task(self,keyword='保险'):
        task=self.store.enqueue('baidu',keyword,{'strict_entity':False});self.store.claim();return task

    def page(self,task,url,text='一段真实的搜索摘要',offset=0,rank=1,aliases=None):
        from urllib.parse import urlencode
        self.store.related.ingest_page(task['id'],{'page':offset,'url':'https://www.baidu.com/s?'+urlencode({'wd':task['keyword'],'pn':offset}),
            'related_searches':[]},[dict(platform_id=url,title='文章标题',content=text,source_url=url,
            search_rank=rank,search_offset=offset,url_aliases=aliases or [])])

    def test_same_article_across_tasks_and_days_reuses_main_record_and_keeps_snapshots(self):
        first=self.task('保险');self.page(first,'https://baijiahao.baidu.com/s?id=123&wfr=spider','首次摘要')
        post=self.store.posts('baidu')['items'][0];self.store.finish(first['id'],'done')
        with patch('desktop.media_store.time.time',return_value=2000000000):
            second=self.task('公司');self.page(second,'https://baijiahao.baidu.com/s?id=123&wfr=search','第二次摘要')
        current=self.store.posts('baidu')
        self.assertEqual(current['total'],1)
        self.assertEqual(current['items'][0]['id'],post['id'])
        self.assertEqual(self.store.posts('baidu',task_id=first['id'])['items'][0]['content'],'首次摘要')
        self.assertEqual(self.store.posts('baidu',task_id=second['id'])['items'][0]['content'],'第二次摘要')
        detail=self.store.post(post['id'])
        self.assertEqual(detail['dedup']['seen_count'],2)
        self.assertEqual(detail['dedup']['identity_kind'],'article')
        history=self.store.baidu.occurrences(post['id'],1,20)
        self.assertEqual({row['keyword'] for row in history['items']},{'保险','公司'})
        self.assertEqual(history['total'],2)

    def test_retry_is_idempotent_but_a_different_page_or_position_is_another_occurrence(self):
        task=self.task();url='https://example.com/article?utm_source=baidu'
        self.page(task,url);self.page(task,url)
        self.page(task,'https://example.com/article?utm_source=other',offset=10,rank=3)
        self.assertEqual(self.store.posts('baidu')['total'],1)
        post=self.store.posts('baidu')['items'][0]
        self.assertEqual(self.store.post(post['id'])['dedup']['seen_count'],2)
        history=self.store.baidu.occurrences(post['id'],1,1)
        self.assertEqual((history['total'],history['page'],len(history['items'])),(2,1,1))
        self.assertEqual(history['items'][0]['position'],3)
        self.assertEqual(self.store.get_task(task['id'])['collected'],1)

    def test_different_articles_with_same_snippet_are_visible_and_only_marked_possible(self):
        text='这是一段足够长的保险行业新闻摘要，用来验证相同摘要只建立疑似关系，不能合并两家来源。'
        task=self.task();self.page(task,'https://example.com/one',text)
        self.store.finish(task['id'],'done')
        with patch('desktop.media_store.time.time',return_value=2000000000):
            second=self.task();self.page(second,'https://example.com/two',text)
        rows=self.store.posts('baidu')['items'];self.assertEqual(len(rows),2)
        self.assertEqual(rows[0]['possible_duplicate_of'],rows[1]['id'])
        self.assertTrue(all(row['duplicate_of'] is None for row in rows))

    def test_redirect_alias_can_upgrade_without_visiting_the_target_and_conflicts_do_not_merge(self):
        redirect='https://www.baidu.com/link?url=opaque'
        task=self.task();self.page(task,redirect)
        self.store.finish(task['id'],'done');second=self.task()
        self.page(second,'https://baijiahao.baidu.com/s?id=123','确认摘要',aliases=[redirect])
        self.assertEqual(self.store.posts('baidu')['total'],1)
        self.page(second,'https://baijiahao.baidu.com/s?id=124','另一文章',rank=2,aliases=[redirect])
        self.assertEqual(self.store.posts('baidu')['total'],2)
        self.assertEqual(self.store.baidu.occurrences(self.store.posts('baidu')['items'][0]['id'],1,20)['total'],1)
        self.page(second,redirect,'再次看到跳转链接',offset=10)
        target=self.store.post(1)
        self.assertEqual(target['source_url'],'https://baijiahao.baidu.com/s?id=123')

    def test_page_failure_rolls_back_identity_versions_and_occurrences(self):
        with self.store.connect() as db:
            db.execute("CREATE TRIGGER reject_new_snapshot BEFORE INSERT ON baidu_page_results BEGIN SELECT RAISE(ABORT,'fixture'); END")
        task=self.task()
        import sqlite3
        with self.assertRaises(sqlite3.IntegrityError):self.page(task,'https://example.com/one')
        self.assertEqual(self.store.posts('baidu')['total'],0)
        with self.store.connect() as db:
            for table in ['baidu_articles','baidu_keys','baidu_versions','baidu_occurrences']:
                self.assertEqual(db.execute('SELECT COUNT(*) FROM '+table).fetchone()[0],0)

    def test_concurrent_task_writes_keep_one_article_and_both_hits(self):
        from concurrent.futures import ThreadPoolExecutor
        tasks=[self.task('保险'),self.task('公司')]
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(lambda task:self.page(task,'https://baijiahao.baidu.com/s?id=123'),tasks))
        self.assertEqual(self.store.posts('baidu')['total'],1)
        post=self.store.posts('baidu')['items'][0]
        self.assertEqual(self.store.post(post['id'])['dedup']['seen_count'],2)

    def test_near_snippets_across_days_are_suggestions_and_never_hidden(self):
        base='保险业务经营信息披露与客户服务管理规范，企业持续推进服务流程及理赔效率改善。'*12
        task=self.task();self.page(task,'https://example.com/one',base+'今日公开')
        self.store.finish(task['id'],'done')
        with patch('desktop.media_store.time.time',return_value=2000000000):
            task=self.task();self.page(task,'https://example.com/two',base+'昨日公开')
        rows=self.store.posts('baidu')['items']
        self.assertEqual(len(rows),2);self.assertEqual(rows[0]['possible_duplicate_of'],rows[1]['id'])
        self.assertEqual(rows[0]['similarity_kind'],'similar_snippet')

    def test_history_api_requires_oa_and_does_not_dispatch_browser_actions(self):
        from fastapi import FastAPI,Header,HTTPException
        from fastapi.testclient import TestClient
        from desktop.media_api import create_router
        task=self.task();self.page(task,'https://example.com/one')
        post=self.store.posts('baidu')['items'][0]
        def user(authorization:str=Header('')):
            if authorization!='Bearer member':raise HTTPException(401)
        def no_browser(*args):self.fail('History must not operate the browser')
        app=FastAPI(docs_url=None,redoc_url=None,openapi_url=None)
        app.include_router(create_router(user,lambda:self.store,no_browser))
        with TestClient(app) as client:
            url=f"/api/desktop/media/posts/{post['id']}/occurrences"
            self.assertEqual(client.get(url).status_code,401)
            client.headers['Authorization']='Bearer member'
            data=client.get(url,params={'page':999,'page_size':1}).json()
            self.assertEqual((data['total'],data['page'],data['items'][0]['keyword']),(1,1,'保险'))
            self.assertEqual(client.get('/api/desktop/media/posts/999/occurrences').status_code,404)
            self.assertEqual(client.get(url,params={'page_size':101}).status_code,422)

    def test_exact_history_match_is_not_truncated_to_the_first_5000_posts(self):
        for start in range(0,5001,200):
            task=self.store.enqueue('baidu',f'历史{start}',{'strict_entity':False,'max_items':200,'max_scrolls':1})
            self.store.claim()
            records=[dict(platform_id=f'history-{index}',title=f'记录{index}',content=f'摘要{index}',
                source_url=f'https://example.com/history/{index}',search_offset=10 if index-start>=100 else 0,
                search_rank=(index-start)%100+1) for index in range(start,min(start+200,5001))]
            for offset in range(0,len(records),100):self.store.ingest(task['id'],records[offset:offset+100])
            self.store.finish(task['id'],'done')
        original=self.store.posts('baidu',page_size=1)['items'][0]
        task=self.task('复查')
        self.store.ingest(task['id'],[dict(platform_id='copy',title='记录5000',content='摘要5000',source_url='https://example.com/copy')])
        latest=self.store.posts('baidu',page_size=1)['items'][0]
        self.assertEqual(latest['possible_duplicate_of'],original['id'])
        self.assertEqual(latest['similarity_kind'],'exact_snippet')
        self.assertEqual(self.store.posts('baidu')['total'],5002)


if __name__=='__main__':unittest.main()
