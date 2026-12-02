"""AI 归纳并发队列、清除语义和外部调用参数回归测试。"""
import json
from threading import Event, Lock
import unittest
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import crud, summarize, ai_client
from app.config import Settings, settings
from app.database import Base
from app.models import Person
from app.summary_queue import SummaryTaskQueue


class SummaryQueueTest(unittest.TestCase):
    def test_config_defaults_keep_ten_workers_without_invented_model_or_output_limit(self):
        self.assertEqual(Settings.model_fields["summary_concurrency"].default, 10)
        self.assertIsNone(Settings.model_fields["deepseek_max_tokens"].default)
        self.assertEqual(Settings.model_fields["deepseek_model"].default, "")

    def test_queue_runs_ten_external_tasks_concurrently(self):
        lock = Lock()
        all_started = Event()
        release = Event()
        active = 0
        max_active = 0

        def processor(_person_id, _token):
            nonlocal active, max_active
            with lock:
                active += 1
                max_active = max(max_active, active)
                if active == 10:
                    all_started.set()
            release.wait(timeout=3)
            with lock:
                active -= 1

        manager = SummaryTaskQueue(10, processor)
        manager.start()
        try:
            for pid in range(1, 11):
                self.assertTrue(manager.enqueue(pid))
            self.assertTrue(all_started.wait(timeout=3), "10 个 worker 未能同时启动任务")
            self.assertEqual(max_active, 10)
            release.set()
            manager.join()
            self.assertEqual(manager.queue_size(), 0)
        finally:
            release.set()
            manager.stop()

    def test_invalidate_all_makes_running_result_stale(self):
        started = Event()
        release = Event()
        current_flags = []
        manager = None

        def processor(_person_id, token):
            started.set()
            release.wait(timeout=3)
            current_flags.append(manager.is_current(token))

        manager = SummaryTaskQueue(1, processor)
        manager.start()
        try:
            manager.enqueue(1)
            self.assertTrue(started.wait(timeout=3))
            with manager.mutation_guard():
                stats = manager.invalidate_all()
            self.assertEqual(stats["running"], 1)
            release.set()
            manager.join()
            self.assertEqual(current_flags, [False])
        finally:
            release.set()
            manager.stop()

    def test_invalidate_person_allows_new_task_without_old_finally_removing_it(self):
        started = Event()
        release = Event()
        tokens = []

        def processor(_person_id, token):
            tokens.append(token)
            if len(tokens) == 1:
                started.set()
                release.wait(timeout=3)

        manager = SummaryTaskQueue(1, processor)
        manager.start()
        try:
            self.assertTrue(manager.enqueue(7))
            self.assertTrue(started.wait(timeout=3))
            old_token = tokens[0]
            self.assertTrue(manager.invalidate_person(7))
            self.assertFalse(manager.is_current(old_token))
            self.assertTrue(manager.enqueue(7))
            release.set()
            manager.join()
            self.assertEqual(len(tokens), 2)
            self.assertTrue(manager.is_current(tokens[1]))
            self.assertEqual(manager.queue_size(), 0)
        finally:
            release.set()
            manager.stop()

    def test_deepseek_retry_and_max_tokens_payload(self):
        calls = []

        class FakeResponse:
            def __init__(self, status_code, data=None):
                self.status_code = status_code
                self.headers = {}
                self._data = data or {}

            def raise_for_status(self):
                if self.status_code >= 400:
                    raise RuntimeError(f"HTTP {self.status_code}")

            def json(self):
                return self._data

        class FakeClient:
            def __init__(self, timeout, **_kwargs):
                self.timeout = timeout

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def post(self, _url, json=None, headers=None):
                calls.append({"json": json, "headers": headers})
                if len(calls) == 1:
                    return FakeResponse(429)
                return FakeResponse(200, {
                    "choices": [{"finish_reason": "stop", "message": {
                        "content": json_module.dumps({"name": "张三"}, ensure_ascii=False)
                    }}]
                })

        # 避免形参 json 遮住模块名，单独保留引用。
        json_module = json
        with patch.object(settings, "deepseek_api_key", "test-key"), \
             patch.object(settings, "deepseek_model", "test-model"), \
             patch.object(settings, "deepseek_base_url", "https://gateway.example/v1"), \
             patch.object(settings, "deepseek_max_tokens", 50000), \
             patch.object(ai_client.httpx, "Client", FakeClient), \
             patch.object(ai_client.time, "sleep", lambda _seconds: None):
            result = summarize.summarize_resume("张三的简历文字")

        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[-1]["json"]["max_tokens"], 50000)
        self.assertEqual(result["name"], "张三")


class SummaryResetDatabaseTest(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://", connect_args={"check_same_thread": False},
            poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine, autoflush=False)
        self.db = self.Session()

    def tearDown(self):
        self.db.close()
        Base.metadata.drop_all(self.engine)
        self.engine.dispose()

    def test_reset_all_summaries_keeps_ocr_data(self):
        self.db.add_all([
            Person(open_id="ok", name="已归纳", resume_status="ok",
                   resume_text="OCR-A", resume_summary='{"name":"A"}',
                   resume_summary_status="ok"),
            Person(open_id="pending", name="归纳中", resume_status="ok",
                   resume_text="OCR-B", resume_summary="",
                   resume_summary_status="pending"),
            Person(open_id="uploaded", name="未识别", resume_status="uploaded",
                   resume_text="", resume_summary='{"name":"旧"}',
                   resume_summary_status="ok"),
            Person(open_id="none", name="待归纳", resume_status="ok",
                   resume_text="OCR-C", resume_summary="",
                   resume_summary_status="none"),
        ])
        self.db.commit()

        changed = crud.reset_all_resume_summaries(self.db)
        self.assertEqual(changed, 3)
        rows = {p.open_id: p for p in self.db.query(Person).all()}
        self.assertEqual(rows["ok"].resume_summary, "")
        self.assertEqual(rows["ok"].resume_summary_status, "none")
        self.assertEqual(rows["ok"].resume_text, "OCR-A")
        self.assertEqual(rows["pending"].resume_summary_status, "none")
        # “清除全部”也要删除未识别人员残留的旧归纳，避免换 PDF 后继续参与匹配。
        self.assertEqual(rows["uploaded"].resume_summary, "")
        self.assertEqual(rows["uploaded"].resume_summary_status, "none")
        self.assertEqual(rows["none"].resume_summary_status, "none")


if __name__ == "__main__":
    unittest.main()
