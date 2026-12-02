"""Page-based Baidu tasks, with unchanged row limits on other platforms."""
from pathlib import Path
import sys
import tempfile
import unittest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path[:0]=[str(Path(__file__).resolve().parents[2]/'backend'),str(Path(__file__).resolve().parents[2]/'collector')]
from desktop.media_store import MediaStore
from desktop.media_api import create_router
from desktop.media_options import baidu_page_count


class BaiduPagesTest(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory(prefix='offer-baidu-pages-');self.addCleanup(folder.cleanup)
        self.store=MediaStore(Path(folder.name)/'media.sqlite3')
        app=FastAPI(docs_url=None,redoc_url=None,openapi_url=None)
        app.include_router(create_router(lambda:'member',lambda:self.store))
        self.client=TestClient(app);self.addCleanup(self.client.close)

    def test_new_task_stores_pages_and_has_no_row_or_scroll_limits(self):
        response=self.client.post('/api/desktop/media/tasks',json={'platform':'baidu','keyword':'保险','options':{'max_pages':3}})
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.json()['options'],{'max_pages':3,'strict_entity':False,'aliases':[]})
        default=self.client.post('/api/desktop/media/tasks',json={'platform':'baidu','keyword':'默认'})
        self.assertEqual(default.json()['options']['max_pages'],1)

    def test_legacy_rerun_and_plan_convert_flip_count_without_mutating_history(self):
        task=self.store.enqueue('baidu','旧任务',{})
        import json
        legacy={'max_items':1,'max_scrolls':2,'strict_entity':False}
        with self.store.connect() as db:
            db.execute("UPDATE tasks SET options=?,status='done' WHERE id=?",(json.dumps(legacy),task['id']))
        response=self.client.post(f'/api/desktop/media/tasks/{task["id"]}/rerun')
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.json()['options']['max_pages'],3)
        self.assertNotIn('max_items',response.json()['options'])
        self.assertEqual(self.store.get_task(task['id'])['options'],legacy)
        plan=self.client.post('/api/desktop/media/plans',json={'platform':'baidu','keyword':'计划','options':{'max_pages':2}})
        self.assertEqual(plan.status_code,200,plan.text)
        self.assertEqual(plan.json()['options']['max_pages'],2)
        changed=self.client.put(f'/api/desktop/media/plans/{plan.json()["id"]}',json={'platform':'baidu','keyword':'计划','options':{'max_pages':4}})
        self.assertEqual(changed.json()['options']['max_pages'],4)

    def test_page_bounds_and_other_platform_contracts(self):
        for value in (0,11,True):
            response=self.client.post('/api/desktop/media/tasks',json={'platform':'baidu','keyword':'无效','options':{'max_pages':value}})
            self.assertEqual(response.status_code,422)
        wrong=self.client.post('/api/desktop/media/tasks',json={'platform':'weibo','keyword':'无效','options':{'max_pages':2}})
        self.assertEqual(wrong.status_code,422)
        other=self.client.post('/api/desktop/media/tasks',json={'platform':'weibo','keyword':'保险'})
        self.assertEqual(other.json()['options']['max_items'],40)
        self.assertEqual(other.json()['options']['max_scrolls'],2)
        self.assertNotIn('max_pages',other.json()['options'])
        self.assertEqual(baidu_page_count({'max_scrolls':0}),1)
        self.assertEqual(baidu_page_count({'max_scrolls':9}),10)
        for value in (0,11,True):
            with self.assertRaises(ValueError):baidu_page_count({'max_pages':value})
