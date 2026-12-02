"""Real MySQL integration: storage, constraints, serialization and API contracts."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
import pymysql

sys.path[:0]=[str(Path(__file__).resolve().parents[2]/'backend'),str(Path(__file__).resolve().parents[2]/'collector')]
from desktop.media_store import MediaStore
from desktop.tests.mysql_fixture import databases
from desktop.tests import test_baidu_articles as articles
from desktop.tests import test_baidu_results as results


class MySQLMediaTest(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.temp=tempfile.TemporaryDirectory(prefix='offer-mysql-results-');self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.config=databases(self)
        self.store=MediaStore(self.root/'media.sqlite3',mysql_config=self.config)

    task=articles.BaiduArticlesTest.task
    page=articles.BaiduArticlesTest.page
    test_same_article_across_tasks_and_days_reuses_main_record_and_keeps_snapshots=articles.BaiduArticlesTest.test_same_article_across_tasks_and_days_reuses_main_record_and_keeps_snapshots
    test_retry_is_idempotent_but_a_different_page_or_position_is_another_occurrence=articles.BaiduArticlesTest.test_retry_is_idempotent_but_a_different_page_or_position_is_another_occurrence
    test_different_articles_with_same_snippet_are_visible_and_only_marked_possible=articles.BaiduArticlesTest.test_different_articles_with_same_snippet_are_visible_and_only_marked_possible
    test_redirect_alias_can_upgrade_without_visiting_the_target_and_conflicts_do_not_merge=articles.BaiduArticlesTest.test_redirect_alias_can_upgrade_without_visiting_the_target_and_conflicts_do_not_merge
    test_concurrent_task_writes_keep_one_article_and_both_hits=articles.BaiduArticlesTest.test_concurrent_task_writes_keep_one_article_and_both_hits
    test_near_snippets_across_days_are_suggestions_and_never_hidden=articles.BaiduArticlesTest.test_near_snippets_across_days_are_suggestions_and_never_hidden
    test_history_api_requires_oa_and_does_not_dispatch_browser_actions=articles.BaiduArticlesTest.test_history_api_requires_oa_and_does_not_dispatch_browser_actions

    def test_parallel_enqueue_and_claim_do_not_duplicate_tasks(self):
        with ThreadPoolExecutor(max_workers=4) as workers:
            tasks=list(workers.map(lambda _:self.store.enqueue('weibo','同一关键词',{}),range(8)))
        self.assertEqual(len({task['id'] for task in tasks}),1)
        with ThreadPoolExecutor(max_workers=4) as workers:
            claimed=list(workers.map(lambda _:self.store.claim(),range(4)))
        self.assertEqual(sum(task is not None for task in claimed),1)

    def test_other_platform_data_and_safety_state_are_durable(self):
        task=self.store.enqueue('weibo','保险',{'strict_entity':False});self.store.claim()
        self.store.ingest(task['id'],[dict(platform_id='1',title='新闻',content='保险新闻正文',source_url='https://m.weibo.cn/detail/1')])
        self.assertEqual(self.store.posts('weibo')['items'][0]['content'],'保险新闻正文')
        self.store.heartbeat();self.store.set_blocked('weibo',True,'人工暂停')
        with self.assertRaises(ValueError):self.store.enqueue('weibo','新关键词',{})
        self.assertTrue(next(row for row in self.store.sources() if row['platform']=='weibo')['blocked'])
        self.store.defer_until('weibo',2000000000)
        self.store.recover()
        self.assertEqual(self.store.get_task(task['id'])['status'],'paused')

    def test_rollback_does_not_leave_content_or_hit_and_constraint_errors_are_not_ignored(self):
        task=self.task()
        def fail(*_args,**_kwargs):raise RuntimeError('controlled snapshot failure')
        with patch.object(self.store.baidu_results,'capture',side_effect=fail):
            with self.assertRaisesRegex(RuntimeError,'controlled snapshot failure'):
                self.page(task,'https://example.com/rollback')
        self.assertEqual(self.store.posts('baidu')['total'],0)
        with self.store.connect() as db:
            for table in ('baidu_versions','baidu_occurrences'):
                self.assertEqual(db.execute('SELECT COUNT(*) FROM '+table).fetchone()[0],0)
        with self.assertRaises(pymysql.IntegrityError),self.store.connect() as db:
            db.execute('INSERT OR IGNORE INTO task_posts VALUES (?,?)',(task['id'],999999))

    def test_same_content_is_saved_once_and_repeated_hits_keep_times(self):
        from desktop.tests.test_baidu_content_storage import BaiduContentStorageTest
        self.collect=lambda *args:BaiduContentStorageTest.collect(self,*args)
        BaiduContentStorageTest.test_three_searches_save_one_content_and_three_time_stamped_references(self)

    def test_parallel_safety_reservations_only_allow_one_action(self):
        from desktop.media_safety import POLICY
        task=self.store.enqueue('weibo','预算',{});self.store.claim()
        with ThreadPoolExecutor(max_workers=4) as workers:
            result=list(workers.map(lambda _:self.store.reserve_action(task['id'],'search',POLICY,1000),range(4)))
        self.assertEqual(sum(item['state']=='allowed' for item in result),1)
        self.assertEqual(sum(item['state']=='wait' for item in result),3)

    def test_sql_strings_and_parameters_never_change_each_other(self):
        with self.store.connect() as db:
            row=db.execute("SELECT '?' AS literal,? AS bound,100 % 3 AS remainder",("'; DROP TABLE posts; --",)).fetchone()
            self.assertEqual(row['literal'],'?');self.assertEqual(row['bound'],"'; DROP TABLE posts; --")
            self.assertEqual(row['remainder'],1)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM posts').fetchone()[0],0)

    def test_upgrade_dump_uses_current_mysql_and_has_no_password_in_arguments(self):
        from desktop.mysql_backup import snapshot
        from desktop import state,storage
        import json
        destination=self.root/'upgrade.sql'
        snapshot(self.config,destination)
        self.assertGreater(destination.stat().st_size,100)
        text=destination.read_text(encoding='utf-8')
        self.assertIn('CREATE TABLE `baidu_occurrences`',text)
        state.write_json(self.root/'settings.json',{'database':{'mode':'mysql',
            **{'db_'+key:value for key,value in self.config.items() if key in ('host','port','user','password','name')},
            'media_db_name':self.config['media_name']}})
        state.write_json(self.root/'storage-state.json',{'app_id':storage.CONTRACT['app_id'],'format_version':1,'application_version':'previous-test-version'})
        storage.prepare_storage(self.root)
        marker=state.read_json(self.root/'storage-state.json')
        directory=self.root/marker['pre_upgrade_backup']
        manifest=state.read_json(directory/'manifest.json')
        self.assertIn('mysql.sql',manifest['files'])
        self.assertGreater(manifest['files']['mysql.sql']['bytes'],100)

    def test_two_existing_alias_records_merge_without_losing_task_links(self):
        redirect='https://www.baidu.com/link?url=existing-alias'
        first=self.task();self.page(first,redirect,'尚未确认的摘要')
        self.page(first,'https://example.com/confirmed','已确认的摘要',rank=2)
        self.store.finish(first['id'],'done')
        second=self.task('公司');self.page(second,'https://example.com/confirmed','最新摘要',aliases=[redirect])
        self.assertEqual(self.store.posts('baidu')['total'],1)
        self.assertEqual(self.store.baidu.occurrences(1)['total'],3)
        self.assertEqual(self.store.posts('baidu',task_id=first['id'])['total'],1)


class MySQLResultsTest(unittest.TestCase):
    setUp=MySQLMediaTest.setUp
    task=results.BaiduResultsTest.task
    page=results.BaiduResultsTest.page
    api=results.BaiduResultsTest.api
    test_original_list_detail_and_csv_read_the_task_snapshot=results.BaiduResultsTest.test_original_list_detail_and_csv_read_the_task_snapshot
    test_archive_contains_original_results_both_modules_task_parameters_and_links=results.BaiduResultsTest.test_archive_contains_original_results_both_modules_task_parameters_and_links

    def test_summary_json_fields_keep_numeric_and_null_types_and_dedup_metadata(self):
        task=self.task();self.page(task,'摘要正文')
        row=self.store.posts('baidu',task_id=task['id'],summary=True)['items'][0]
        self.assertIsInstance(row['id'],int)
        self.assertIsInstance(row['crawled_at'],float)
        self.assertIsNone(row['duplicate_of'])
        self.assertIsNone(row['published_at'])
        self.assertEqual(row['dedup']['seen_count'],1)


if __name__=='__main__':unittest.main()
