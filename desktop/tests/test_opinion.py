import copy
import json
from pathlib import Path
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from desktop.media_store import MediaStore
from desktop.opinion.contracts import validate_result,content_hash,input_snapshot
from desktop.opinion.service import OpinionService
from desktop.opinion.settings import OpinionSettings


def judgement(source):
    return {'relevance':'insurance','tone':'negative','is_negative':True,'risk_level':'medium','categories':['claims'],
            'summary':'存在需核实的保险理赔争议','reason':'发布者陈述理赔不满，真实性及处理过程尚需核实',
            'evidence':[source['content'][:40]],'actions':['核对理赔记录及条款'],'needs_review':True,'confidence':'medium'}


def processor(source,prompt):return judgement(source),{'model':'fixture','protocol':'openai','prompt_hash':'fixture'}


class OpinionContractTest(unittest.TestCase):
    def setUp(self):self.source={'title':'理赔争议','content':'保险理赔被拒，投诉尚未解决。'}

    def test_evidence_is_verified_against_real_input_and_not_generated_as_fact(self):
        value=judgement(self.source)
        self.assertEqual(validate_result(value,self.source)['evidence'],[self.source['content']])
        for altered in ({'evidence':['监管已经认定违法']},{'is_negative':'true'},{'evidence':[]},
                        {'risk_level':'none'},{'relevance':'unrelated'},{'confidence':.9},{'invented':'field'}):
            with self.subTest(altered=altered),self.assertRaises(ValueError):validate_result(value|altered,self.source)

    def test_uncertain_results_preserve_the_model_review_flag(self):
        value=judgement(self.source)|{'relevance':'uncertain','tone':'uncertain','is_negative':False,'risk_level':'none','evidence':[]}
        self.assertTrue(validate_result(value,self.source)['needs_review'])
        self.assertFalse(validate_result(value|{'needs_review':False},self.source)['needs_review'])

    def test_input_snapshot_is_bounded_and_content_identity_excludes_collection_time_and_images(self):
        row=self.source|{'content':'保'*25000,'crawled_at':1,'data':{'media':['private-asset'],'content_scope':'search_snippet'}}
        snapshot=input_snapshot(row)
        self.assertEqual(len(snapshot['content']),24000);self.assertTrue(snapshot['truncated'])
        self.assertEqual(snapshot['content_scope'],'search_snippet');self.assertNotIn('data',snapshot)
        self.assertEqual(content_hash(row),content_hash(row|{'crawled_at':999,'data':{}}))
        self.assertNotEqual(content_hash(row),content_hash(row|{'content':'新正文'}))

    def test_saved_image_identity_changes_the_assessment_version_without_exposing_urls(self):
        asset='a'*64+'.png'
        row=self.source|{'data':{'media':[{'status':'saved','asset_id':asset,'mime':'image/png','urls':['https://private.example/picture']} ]}}
        snapshot=input_snapshot(row)
        self.assertEqual(snapshot['images'],[{'asset_id':asset}])
        self.assertNotIn('private.example',json.dumps(snapshot))
        self.assertNotEqual(content_hash(row),content_hash(self.source))
        self.assertEqual(content_hash(row),content_hash(row|{'crawled_at':999}))

    def test_image_evidence_is_bound_to_a_transmitted_asset_without_overriding_review(self):
        asset='b'*64+'.png';source=self.source|{'images':[{'asset_id':asset}]}
        value=judgement(self.source)|{'evidence':[], 'image_evidence':[{'asset_id':asset,'description':'图片中出现理赔投诉文字'}]}
        self.assertEqual(validate_result(value,source)['image_evidence'][0]['asset_id'],asset)
        self.assertFalse(validate_result(value|{'needs_review':False},source)['needs_review'])
        with self.assertRaises(ValueError):validate_result(value|{'image_evidence':[{'asset_id':'c'*64+'.png','description':'并未传入的图片'}]},source)


class OpinionRepositoryTest(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='offer-opinion-');self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name);self.store=MediaStore(self.root/'media.sqlite3')
        self.service=OpinionService(self.store,processor)

    def collect(self,platform='weibo',keyword='保险',pid='1',content='保险理赔被拒，投诉尚未解决。'):
        task=self.store.enqueue(platform,keyword,{'strict_entity':False});self.store.claim()
        row={'platform_id':pid,'content':content,'source_url':f'https://m.weibo.cn/detail/{pid}'}
        if platform=='baidu':
            from urllib.parse import urlencode
            self.store.related.ingest_page(task['id'],{'page':0,'url':'https://www.baidu.com/s?'+urlencode({'wd':keyword}),'related_searches':[]},
                [row|{'platform_id':'https://example.org/a','source_url':'https://example.org/a','title':'理赔争议','search_rank':1,'search_offset':0}])
        else:self.store.ingest(task['id'],[row])
        self.store.finish(task['id'],'done')
        return task['id'],self.store.posts(platform,task_id=task['id'],include_duplicates=True)['items'][0]

    def enqueue(self,row,origin='manual',force=False):
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            return self.store.opinion.enqueue(db,row,origin,force)

    def test_auto_switch_only_enqueues_new_content_and_reuses_same_content(self):
        _,first=self.collect()
        self.assertFalse(self.store.opinion.summary()['counts'])
        OpinionSettings(self.root).save(True)
        _,again=self.collect(keyword='重复采集')
        self.assertEqual(first['id'],again['id'])
        self.assertEqual(self.store.opinion.summary()['counts'],{'pending':1})
        self.assertTrue(self.service.process_one())
        self.assertEqual(self.store.post(first['id'])['ai_analysis']['status'],'done')
        self.collect(keyword='再次重复')
        self.assertEqual(self.store.opinion.summary()['counts'],{'done':1})
        OpinionSettings(self.root).save(False)
        self.collect(pid='2')
        self.assertEqual(self.store.opinion.summary()['counts'],{'done':1})

    def test_manual_jobs_run_with_auto_off_and_model_failure_is_not_healthy(self):
        _,row=self.collect();self.enqueue(row)
        self.assertTrue(self.service.process_one())
        self.assertEqual(self.store.post(row['id'])['ai_analysis']['result']['risk_level'],'medium')
        self.enqueue(row,force=True)
        bad=OpinionService(self.store,lambda *_:(_ for _ in ()).throw(ValueError('bad output')))
        self.assertTrue(bad.process_one())
        current=self.store.post(row['id'])['ai_analysis']
        self.assertEqual(current['status'],'failed');self.assertIsNone(current['result']);self.assertTrue(current['error'])

    def test_inflight_rejudge_cannot_overwrite_the_new_token(self):
        _,row=self.collect();self.enqueue(row)
        old=self.store.opinion.claim(False,'old prompt')
        self.enqueue(row,force=True)
        self.assertFalse(self.store.opinion.finish(old,judgement(row),{'model':'old'}))
        self.assertFalse(self.store.opinion.set_prompt(old,'old prompt'))
        self.service.process_one()
        self.assertEqual(self.store.post(row['id'])['ai_analysis']['model']['model'],'fixture')

    def test_text_versions_keep_independent_results_and_summary_hash_uses_full_text(self):
        _,row=self.collect(content='保险理赔争议。'+'原文细节'*200)
        self.enqueue(row);self.service.process_one()
        summary=self.store.posts('weibo',summary=True)['items'][0]
        self.assertEqual(len(summary['content']),300);self.assertEqual(summary['ai_analysis']['status'],'done')
        _,changed=self.collect(keyword='新版本',content='保险理赔流程已经改变。')
        self.assertEqual(changed['ai_analysis']['status'],'done')
        self.assertTrue(changed['ai_analysis']['input_changed'])
        self.enqueue(changed,force=True);self.service.process_one()
        with self.store.connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM opinion_jobs').fetchone()[0],2)

    def test_auto_off_holds_queued_auto_work_but_explicit_backfill_can_promote_it(self):
        _,row=self.collect();self.enqueue(row,'auto')
        self.assertFalse(self.service.process_one())
        self.assertTrue(self.enqueue(row,'backfill'))
        self.assertTrue(self.service.process_one())
        self.assertEqual(self.store.post(row['id'])['ai_analysis']['status'],'done')

    def test_backfill_freezes_id_ceiling_and_uses_keyword_and_task_scope(self):
        first,row=self.collect(keyword='甲',pid='1')
        self.collect(keyword='乙',pid='2',content='保险退保扣款出现争议。')
        batch=self.service.backfill.create({'platform':'weibo','keyword':'甲','task_id':first,'q':'理赔'})
        self.assertEqual(batch['total'],1)
        self.assertEqual(self.service.backfill.create({'platform':'weibo','keyword':'甲','task_id':first,'q':'理赔'})['id'],batch['id'])
        self.collect(keyword='甲',pid='3',content='保险理赔申诉尚未处理。')
        self.assertTrue(self.service.process_one())
        self.assertEqual(self.store.opinion.summary()['counts'],{'done':1})

        self.assertEqual(self.store.opinion.summary()['batches'][0]['scanned'],1)
        self.assertEqual(self.store.post(row['id'])['ai_analysis']['status'],'done')

    def test_completed_posts_are_excluded_from_bulk_and_auto_even_when_images_or_text_change(self):
        _,row=self.collect(pid='1');self.enqueue(row);self.service.process_one()
        OpinionSettings(self.root).save(True)
        _,changed=self.collect(pid='1',keyword='新内容',content='保险投诉内容已有变化。')
        self.assertEqual(self.store.opinion.summary()['counts'],{'done':1})
        self.assertFalse(self.enqueue(changed,'backfill'))
        changed['data']['media']=[{'status':'saved','asset_id':'a'*64+'.png'}]
        self.assertFalse(self.enqueue(changed,'auto'))
        preview=self.service.backfill.preview({'platform':'weibo','post_ids':[row['id']]})
        self.assertEqual((preview['matched'],preview['total'],preview['skipped']),(1,0,1))
        self.assertEqual(self.service.backfill.create({'platform':'weibo'})['total'],0)
        self.assertEqual(self.store.opinion.summary()['batches'],[])
        self.assertTrue(self.enqueue(changed,'manual',force=True))

    def test_bulk_preview_only_counts_unanalysed_or_failed_posts(self):
        _,done=self.collect(pid='1');self.enqueue(done);self.service.process_one()
        _,failed=self.collect(pid='2',content='保险退保投诉。');self.enqueue(failed)
        job=self.store.opinion.claim(False,'');self.store.opinion.finish(job,error='fixture failure')
        _,new=self.collect(pid='3',content='保险销售投诉。')
        preview=self.service.backfill.preview({'platform':'weibo'})
        self.assertEqual((preview['matched'],preview['total'],preview['skipped']),(3,2,1))
        self.service.backfill.create({'platform':'weibo'});self.service.backfill.scan_one()
        self.assertEqual(self.store.opinion.summary()['counts'],{'done':1,'pending':2})
        self.assertEqual(self.store.post(done['id'])['ai_analysis']['status'],'done')

    def test_recognition_filter_counts_the_whole_scope_before_paging_and_reaches_backfill(self):
        first,done=self.collect(keyword='甲',pid='1');self.enqueue(done);self.service.process_one()
        _,new=self.collect(keyword='甲',pid='2',content='保险退保争议。')
        self.collect(keyword='乙',pid='3',content='保险销售投诉。')
        recognized=self.store.posts('weibo',recognition='recognized',page_size=1)
        self.assertEqual(recognized['total'],1);self.assertEqual(recognized['items'][0]['id'],done['id'])
        remaining=self.store.posts('weibo',recognition='unrecognized',page=2,page_size=1)
        self.assertEqual(remaining['total'],2);self.assertEqual(remaining['items'][0]['id'],new['id'])
        filtered=self.store.posts('weibo',recognition='unrecognized',keyword='甲')
        self.assertEqual(filtered['total'],1);self.assertEqual(filtered['items'][0]['id'],new['id'])
        self.assertEqual(self.store.posts('weibo',recognition='unrecognized',task_id=first)['total'],0)
        scope={'platform':'weibo','keyword':'甲','recognition':'unrecognized'}
        self.assertEqual(self.service.backfill.preview(scope)['matched'],1)
        self.assertEqual(self.service.backfill.create(scope)['total'],1)
        with self.assertRaises(ValueError):self.store.posts('weibo',recognition='invalid')

    def test_baidu_historical_results_share_the_same_recognition_filter(self):
        task,row=self.collect('baidu');self.enqueue(row);self.service.process_one()
        self.collect('baidu',keyword='新查询',content='保险产品摘要更新。')
        for task_id in (None,task):
            self.assertEqual(self.store.posts('baidu',task_id=task_id,recognition='recognized')['total'],1)
            self.assertEqual(self.store.posts('baidu',task_id=task_id,recognition='unrecognized')['total'],0)

    def test_legacy_queued_bulk_work_is_skipped_if_another_version_has_completed(self):
        _,row=self.collect();self.enqueue(row);old=self.store.opinion.claim(False,'')
        _,changed=self.collect(keyword='更新',content='保险投诉新内容。')
        self.enqueue(changed,'manual',force=True)
        with self.store.connect() as db:
            db.execute("UPDATE opinion_jobs SET origin='backfill' WHERE status='pending'")
        self.store.opinion.finish(old,judgement(row),{'model':'fixture'})
        self.assertIsNone(self.store.opinion.claim(False,''))
        self.assertEqual(self.store.opinion.summary()['counts'],{'done':1,'skipped':1})
        self.assertEqual(self.store.post(row['id'])['ai_analysis']['status'],'done')
        self.assertTrue(self.store.post(row['id'])['ai_analysis']['input_changed'])

    def test_backfill_selected_ids_are_scoped_and_only_the_selected_record_is_queued(self):
        _,first=self.collect(keyword='甲',pid='1')
        _,second=self.collect(keyword='甲',pid='2',content='保险退保扣费争议。')
        _,outside=self.collect(keyword='乙',pid='3',content='保险销售误导投诉。')
        scope={'platform':'weibo','keyword':'甲','post_ids':[second['id']]}
        batch=self.service.backfill.create(scope)
        self.assertEqual(batch['total'],1)
        self.service.backfill.scan_one()
        self.assertEqual(self.store.post(first['id'])['ai_analysis']['status'],'unanalysed')
        self.assertEqual(self.store.post(second['id'])['ai_analysis']['status'],'pending')
        with self.assertRaises(ValueError):self.service.backfill.create(scope|{'post_ids':[outside['id']]})
        with self.assertRaises(ValueError):self.service.backfill.create(scope|{'post_ids':[]})

    def test_failed_job_can_be_backfilled_and_recovery_never_replays_an_inflight_request(self):
        _,row=self.collect();self.enqueue(row)
        self.store.opinion.claim(False,'prompt')
        self.store.opinion.recover()
        self.assertEqual(self.store.post(row['id'])['ai_analysis']['status'],'failed')
        self.assertFalse(self.service.process_one())
        self.service.backfill.create({'platform':'weibo'})
        self.service.process_one()
        self.assertEqual(self.store.post(row['id'])['ai_analysis']['status'],'done')

    def test_baidu_keeps_the_previous_result_and_marks_it_as_historical_for_changed_content(self):
        task,old=self.collect('baidu',content='保险理赔旧摘要争议。')
        self.enqueue(old);self.service.process_one()
        self.collect('baidu',keyword='新查询',content='保险产品新摘要内容。')
        historical=self.store.posts('baidu',task_id=task,summary=True)['items'][0]
        self.assertEqual(historical['ai_analysis']['status'],'done')
        current=self.store.post(old['id'])['ai_analysis']
        self.assertEqual(current['status'],'done');self.assertTrue(current['input_changed'])
        self.assertFalse(historical['ai_analysis']['input_changed'])
        self.assertEqual(current['result']['evidence'],['保险理赔旧摘要争议。'])
        batch=self.service.backfill.create({'platform':'baidu','task_id':task})
        self.assertEqual(batch['total'],0)
        self.service.process_one()
        self.assertEqual(self.store.opinion.summary()['counts'],{'done':1})

    def test_global_backfill_covers_all_platforms_and_invalid_scope_is_rejected(self):
        first,_=self.collect('weibo');self.collect('douyin',pid='2');self.collect('toutiao',pid='3');self.collect('baidu')
        batch=self.service.backfill.create({})
        self.assertEqual(batch['total'],4)
        while self.service.process_one():pass
        self.assertEqual(self.store.opinion.summary()['counts'],{'done':4})
        with self.assertRaises(ValueError):self.service.backfill.create({'platform':'baidu','task_id':first})
        with self.assertRaises(KeyError):self.service.source(999)

    def test_backfill_scans_in_pages_and_respects_its_original_upper_bound(self):
        task=self.store.enqueue('weibo','保险',{'strict_entity':False});self.store.claim()
        self.store.ingest(task['id'],[{'platform_id':str(n),'content':f'保险理赔申诉{n}。','source_url':f'https://m.weibo.cn/detail/{n}'} for n in range(1,106)])
        self.store.finish(task['id'],'done')
        batch=self.service.backfill.create({'platform':'weibo'})
        self.assertEqual(batch['total'],105)
        self.collect(keyword='后来采集',pid='106',content='保险理赔新争议。')
        self.service.backfill.scan_one()
        self.assertEqual(self.store.opinion.summary()['batches'][0]['scanned'],100)
        self.assertEqual(self.store.opinion.summary()['counts'],{'pending':100})
        self.service.backfill.scan_one()
        summary=self.store.opinion.summary()
        self.assertEqual(summary['batches'][0]['scanned'],105)
        self.assertEqual(summary['batches'][0]['status'],'done')
        self.assertEqual(summary['counts'],{'pending':105})

    def test_concurrent_claims_do_not_send_the_same_post_to_two_workers(self):
        _,row=self.collect();self.enqueue(row)
        with ThreadPoolExecutor(max_workers=2) as pool:
            claimed=list(pool.map(lambda _:self.store.opinion.claim(False,'prompt'),range(2)))
        self.assertEqual(sum(job is not None for job in claimed),1)

    def test_auto_job_and_post_write_roll_back_together_on_database_failure(self):
        OpinionSettings(self.root).save(True)
        task=self.store.enqueue('weibo','保险',{'strict_entity':False});self.store.claim()
        with patch.object(self.store.opinion,'enqueue',side_effect=RuntimeError('controlled transaction failure')):
            with self.assertRaises(RuntimeError):
                self.store.ingest(task['id'],[{'platform_id':'1','content':'保险理赔争议。','source_url':'https://m.weibo.cn/detail/1'}])
        self.assertEqual(self.store.posts('weibo')['total'],0)
        self.assertFalse(self.store.opinion.summary()['counts'])
