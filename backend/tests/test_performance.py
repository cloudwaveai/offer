"""分页、任务匹配和批量统计回归；只用内存 SQLite。"""
from datetime import datetime, timedelta
import unittest
from unittest.mock import patch

from sqlalchemy import create_engine, event, inspect
from sqlalchemy.orm import sessionmaker

from app import crud, company_crud, startup_cleanup, schemas
from app.database import Base
from app.models import CollectTask, CollectNode, CompanyWatch, CompanyJobSnapshot, CompanySnapshotBatch, Person, Candidate
from app.config import settings


class PerformanceTest(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def test_desktop_tasks_always_use_the_owned_internal_role(self):
        with patch.object(settings, 'collector_embedded_browser', True):
            for mode, target in [('search', 'desktop-recruit'), ('company', 'desktop-company'), ('ocr', 'desktop-ocr')]:
                task = crud.create_collect_task(self.db, 'local', {'preserved': True}, mode, 'other-computer')
                self.assertEqual(task.target_node, target)
                self.assertEqual(task.mode, mode)
                self.assertEqual(task.params, '{"preserved": true}')
        with patch.object(settings, 'collector_embedded_browser', False):
            task = crud.create_collect_task(self.db, 'legacy', {}, 'search', 'existing-node')
            self.assertEqual(task.target_node, 'existing-node')

    def test_person_list_omits_large_text_reads_without_lazy_fetches_during_serialization(self):
        text = 'large resume body ' * 10000
        self.db.add(Person(open_id='list-person', name='sample', department='sales', resume_status='ok',
                           resume_text=text, resume_text_layer=text, resume_text_rapid=text,
                           resume_text_paddle=text, resume_summary='{"body":"' + text + '"}'))
        self.db.commit(); self.db.expunge_all()
        queries = []
        def capture(_connection, _cursor, statement, *_args): queries.append(statement)
        event.listen(self.engine, 'before_cursor_execute', capture)
        try:
            total, items = crud.list_persons(self.db, q='sample')
            payload = schemas.PersonListResp(total=total, items=items).model_dump(mode='json')
        finally:
            event.remove(self.engine, 'before_cursor_execute', capture)
        self.assertEqual(payload['total'], 1)
        self.assertEqual(payload['items'][0]['name'], 'sample')
        self.assertEqual(payload['items'][0]['department'], 'sales')
        self.assertEqual(payload['items'][0]['resume_status'], 'ok')
        self.assertEqual(len(queries), 2)
        self.assertFalse(any('resume_text' in query or 'person.resume_summary AS' in query for query in queries))
        self.assertEqual(items[0].resume_text, text)
        self.assertEqual(items[0].resume_text_paddle, text)

    def test_candidate_list_skips_raw_backup_but_preserves_full_detail_contract(self):
        self.db.add(Candidate(geek_id='list-geek', name='sample', city='北京', raw_json='backup' * 10000,
                              detail_json='{"experience":[{"company":"sample-company"}]}'))
        self.db.commit(); self.db.expunge_all()
        queries = []
        def capture(_connection, _cursor, statement, *_args): queries.append(statement)
        event.listen(self.engine, 'before_cursor_execute', capture)
        try:
            total, items = crud.list_candidates(self.db, city='北京')
            payload = schemas.CandidateListResp(total=total, items=items).model_dump(mode='json')
        finally:
            event.remove(self.engine, 'before_cursor_execute', capture)
        self.assertEqual(payload['total'], 1)
        self.assertEqual(payload['items'][0]['geek_id'], 'list-geek')
        self.assertEqual(payload['items'][0]['detail_json'], {'experience': [{'company': 'sample-company'}]})
        self.assertEqual(len(queries), 2)
        self.assertFalse(any('raw_json' in query for query in queries))
        self.assertEqual(items[0].raw_json, 'backup' * 10000)

    def test_startup_summary_repair_does_not_load_or_modify_large_ocr_columns(self):
        text='保留原始简历正文'*10000
        self.db.add(Person(open_id='perf-summary',resume_status='ok',resume_summary_status='ok',
                           resume_summary='{"valid":true}',resume_text=text,resume_text_rapid=text))
        self.db.commit();self.db.expunge_all()
        statements=[]
        def capture(_connection,_cursor,statement,*_args): statements.append(statement)
        event.listen(self.engine,'before_cursor_execute',capture)
        try: result=startup_cleanup.cleanup_person_summaries(self.db)
        finally: event.remove(self.engine,'before_cursor_execute',capture)
        self.assertEqual(result['kept'],1)
        self.assertFalse(any('resume_text' in statement for statement in statements))
        self.assertEqual(self.db.query(Person).one().resume_text,text)

    def test_task_pagination_counts_all_history_and_clamps_deleted_pages(self):
        statuses = ["pending", "running", "done", "failed"]
        for index in range(240):
            self.db.add(CollectTask(keyword=str(index), mode="ocr", status=statuses[index % 4]))
        self.db.commit()
        page = crud.collect_task_page(self.db, 2, 10)
        self.assertEqual(page["total"], 240)
        self.assertEqual(len(page["items"]), 10)
        self.assertEqual(page["summary"], dict.fromkeys(statuses, 60))
        self.assertEqual(page["items"][0]["keyword"], "229")
        filtered = crud.collect_task_page(self.db, 100, 10, "ocr", "failed")
        self.assertEqual(filtered["page"], 6)
        self.assertEqual(filtered["total"], 60)
        self.assertTrue(all(item["status"] == "failed" for item in filtered["items"]))

    def test_claim_filters_capability_and_preserves_target_priority(self):
        self.db.add(CollectNode(node_id="node", caps="ocr"))
        self.db.add_all([
            CollectTask(mode="company", keyword="wrong-role"),
            CollectTask(mode="ocr", keyword="other-target", target_node="other"),
            CollectTask(mode="ocr", keyword="unassigned"),
            CollectTask(mode="ocr", keyword="mine", target_node="node"),
        ])
        self.db.commit()
        self.assertEqual(crud.claim_next_task(self.db, "node").keyword, "mine")
        self.assertEqual(crud.claim_next_task(self.db, "node").keyword, "unassigned")
        self.assertIsNone(crud.claim_next_task(self.db, "node"))
        self.assertEqual(self.db.query(CollectTask).filter(CollectTask.status == "pending").count(), 2)

    def test_query_count_does_not_grow_per_company_or_track(self):
        now = datetime.now()
        for index in range(40):
            brand = str(index)
            self.db.add(CompanyWatch(brand_id=brand, brand_name=brand))
            for position in ("tech", "sales"):
                company_crud.save_snapshot(self.db, brand, brand, [{"job_id": position}], position)
        self.db.commit()
        queries = []
        def record(_connection, _cursor, statement, _parameters, _context, _many):
            queries.append(statement)
        event.listen(self.engine, "before_cursor_execute", record)
        try:
            brands = company_crud.list_watch_brands(self.db)
        finally:
            event.remove(self.engine, "before_cursor_execute", record)
        self.assertEqual(len(brands), 40)
        self.assertTrue(all(brand["last_job_count"] == 2 for brand in brands))
        self.assertLessEqual(len(queries), 4)

    def test_batch_statistics_preserve_empty_latest_batch_and_legacy_data(self):
        now = datetime.now()
        self.db.add(CompanyJobSnapshot(brand_id="legacy", position_lv1="tech", batch_id="202001", job_id="old", collected_at=now))
        self.db.commit()
        self.assertEqual(company_crud.brand_job_stats(self.db, "legacy")["job_count"], 1)
        company_crud.save_snapshot(self.db, "legacy", "legacy", [], "tech")
        self.assertEqual(company_crud.brand_job_stats(self.db, "legacy")["job_count"], 0)
        self.assertEqual(company_crud.track_live_counts(self.db, "legacy"), {"tech": 0})
        self.assertEqual(company_crud.track_live_counts(self.db, "missing"), {})

    def test_task_query_indexes_are_registered(self):
        names = {index["name"] for index in inspect(self.engine).get_indexes("collect_task")}
        self.assertTrue({"ix_collect_task_status_mode_id", "ix_collect_task_node_status"} <= names)

    def test_expired_jobs_keep_latest_details_without_reading_all_history(self):
        company_crud.save_snapshot(self.db, "brand", "brand", [
            {"job_id": "old", "job_name": "first"}, {"job_id": "live"}], "tech")
        company_crud.save_snapshot(self.db, "brand", "brand", [
            {"job_id": "old", "job_name": "last"}, {"job_id": "live"}], "tech")
        company_crud.save_snapshot(self.db, "brand", "brand", [{"job_id": "live"}], "tech")
        expired = company_crud.expired_jobs_full(self.db, "brand", "tech")
        self.assertEqual(len(expired), 1)
        self.assertEqual(expired[0]["job_name"], "last")
        self.assertEqual(expired[0]["job_id"], "old")


if __name__ == "__main__":
    unittest.main()
