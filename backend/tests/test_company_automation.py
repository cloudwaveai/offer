"""企业自动采集关键回归测试。

只使用内存 SQLite，不访问生产 MySQL、浏览器或飞书。
"""
from datetime import datetime, timedelta
import unittest

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import company_crud, company_schedule, crud, schemas
from app.database import Base
from app.models import CollectNode, CollectTask, CompanyWatch


class CompanyAutomationTest(unittest.TestCase):
    def test_manual_company_table_export_actions_are_unavailable(self):
        from fastapi.testclient import TestClient
        from app.main import app
        path = '/api/company/test-brand/export-jobs'
        client = TestClient(app)
        self.addCleanup(client.close)
        for method, url in [('POST', path), ('POST', path + '/stop'), ('DELETE', path)]:
            with self.subTest(method=method, url=url):
                self.assertEqual(client.request(method, url).status_code, 404)

    def setUp(self):
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine, autoflush=False)
        self.db = self.Session()

    def tearDown(self):
        self.db.close()
        Base.metadata.drop_all(self.engine)
        self.engine.dispose()

    def test_schedule_config_keeps_all_frontend_fields(self):
        payload = {
            "enabled": True,
            "mode": "interval",
            "hour": 3,
            "minute": 15,
            "interval_days": 3,
            "interval_hours": 6,
            "broadcast": True,
            "broadcast_doc": True,
            "max_per_round": 123,
            "broadcast_chats": "oc_a,oc_b",
            "stale_pending_minutes": 90,
            "round_quiet_minutes": 8,
        }
        dumped = schemas.CompanyScheduleConfig(**payload).model_dump()
        self.assertEqual(dumped, payload)
        saved = company_schedule.save_config(self.db, dumped)
        loaded = company_schedule.get_config(self.db)
        self.assertEqual(saved, payload)
        self.assertEqual(loaded, payload)

    def test_broadcast_doc_default_on(self):
        # 播报固定"整轮汇总→简要+文档",broadcast_doc 默认开
        cfg = dict(company_schedule.DEFAULT_CONFIG)
        self.assertTrue(company_schedule._sanitize(cfg)["broadcast_doc"])

    def test_schedule_prioritizes_never_and_oldest_collected_tracks(self):
        now = datetime.now()
        rows = [
            CompanyWatch(brand_id="base", position_lv1="", brand_name="base"),
            CompanyWatch(brand_id="recent", position_lv1="100", last_collect_at=now),
            CompanyWatch(brand_id="never", position_lv1="200", last_collect_at=None),
            CompanyWatch(brand_id="old", position_lv1="300",
                         last_collect_at=now - timedelta(days=2)),
        ]
        self.db.add_all(rows)
        self.db.commit()

        ordered = company_crud.list_watches_for_schedule(self.db)
        self.assertEqual([w.brand_id for w in ordered], ["never", "old", "recent"])

        # 即便 never 这条执行失败，只要已经下发过就应移到未下发轨道后面，避免霸占名额。
        self.db.add(CollectTask(
            mode="company", keyword="never",
            params='{"brand_id":"never","position_lv1":"200"}',
            status="failed", created_at=now + timedelta(minutes=1)))
        self.db.commit()
        ordered = company_crud.list_watches_for_schedule(self.db)
        self.assertEqual([w.brand_id for w in ordered], ["old", "recent", "never"])

    def test_complete_zero_job_batch_is_recorded_and_diffed(self):
        self.db.add(CompanyWatch(
            brand_id="brand", position_lv1="100", brand_name="示例企业"))
        self.db.commit()
        first = company_crud.save_snapshot(
            self.db, "brand", "示例企业",
            [{"job_id": "j1", "job_name": "岗位1"},
             {"job_id": "j2", "job_name": "岗位2"}],
            "100",
        )
        second = company_crud.save_snapshot(
            self.db, "brand", "示例企业", [], "100")

        self.assertNotEqual(first, second)
        self.assertEqual(company_crud.list_batches(self.db, "brand", "100", 2),
                         [second, first])
        diff = company_crud.diff_latest(self.db, "brand", "100")
        self.assertEqual(diff["cur_count"], 0)
        self.assertEqual(diff["prev_count"], 2)
        self.assertEqual({j["job_id"] for j in diff["removed"]}, {"j1", "j2"})
        latest = company_crud.latest_jobs_full(self.db, "brand", "100")
        self.assertEqual(latest["batch_id"], second)
        self.assertEqual(latest["jobs"], [])
        self.assertTrue(latest["collected_at"])
        stats = company_crud.brand_job_stats(self.db, "brand")
        self.assertEqual(stats["job_count"], 0)
        self.assertIsNotNone(stats["last_collect_at"])

    def test_claim_changes_status_before_another_session_can_claim(self):
        self.db.add(CollectNode(node_id="node-a", caps="company",
                                last_seen=datetime.now()))
        self.db.add(CollectNode(node_id="node-b", caps="company",
                                last_seen=datetime.now()))
        self.db.add(CollectTask(mode="company", keyword="x", params="{}",
                                status="pending", target_node=""))
        self.db.commit()

        db2 = self.Session()
        try:
            first = crud.claim_next_task(self.db, "node-a")
            second = crud.claim_next_task(db2, "node-b")
        finally:
            db2.close()
        self.assertIsNotNone(first)
        self.assertIsNone(second)
        self.assertEqual(first.status, "running")
        self.assertEqual(first.node_id, "node-a")

    def test_page_jd_check_splits_have_and_need(self):
        # 逐页校验判据:已有正文的算 have(不点),缺 JD 的算 need(点)。
        # 直接测底层 jd_job_ids(端点就是它 + 本页取交集)。
        company_crud.save_job_jds(
            self.db, "brand", "100",
            [{"job_id": "j1", "post_description": "有正文的JD"},
             {"job_id": "j2", "post_description": ""}])  # j2 无正文不入表
        known = set(company_crud.jd_job_ids(self.db, "brand", "100"))
        page_ids = ["j1", "j2", "j3"]
        have = [j for j in page_ids if j in known]
        need = [j for j in page_ids if j not in known]
        self.assertEqual(have, ["j1"])          # j1 有 JD → 不点
        self.assertEqual(need, ["j2", "j3"])    # j2/j3 缺 JD → 需点开

    def test_page_jd_check_empty_probe_counts_as_have(self):
        # 空探测达阈值(点满 JD_EMPTY_PROBE_LIMIT 次仍空)的岗位算 have,不再重点(空岗位止损)。
        for _ in range(company_crud.JD_EMPTY_PROBE_LIMIT):
            company_crud.save_job_jds(
                self.db, "brand", "100",
                [{"job_id": "empty1", "jd_probed_empty": True}])
        known = set(company_crud.jd_job_ids(self.db, "brand", "100"))
        self.assertIn("empty1", known)          # 空岗位达阈值 → 归入 have,不再点

    def _stage(self, brand_id, pos, quiet=60):
        # 往暂存区登记一条变动(brand_name 随便给),flush_after = now+quiet
        company_crud.upsert_pending_broadcast(
            self.db, brand_id=brand_id, brand_name=brand_id, position_lv1=pos,
            segment="有变动", segment_detail="[]",
            n_added=1, n_removed=0, n_changed=0, quiet_minutes=quiet)

    def test_broadcast_waits_until_all_tracks_done(self):
        # 企业开了两个轨道 100/200。只有一个轨道采完(另一个还在 running)→ 不该发。
        self.db.add(CompanyWatch(brand_id="b1", position_lv1="100", brand_name="b1"))
        self.db.add(CompanyWatch(brand_id="b1", position_lv1="200", brand_name="b1"))
        # 200 轨道还有 running 任务(未采完)
        self.db.add(CollectTask(
            mode="company", keyword="x", status="running",
            params='{"brand_id":"b1","position_lv1":"200"}'))
        self.db.commit()
        self._stage("b1", "100")               # 100 采完并登记了变动
        # 200 未完 且 未到兜底超时 → 不在 due 列表
        self.assertNotIn("b1", company_crud.due_pending_brands(self.db))

    def test_broadcast_fires_when_all_tracks_done(self):
        # 两个轨道都无 active 任务(全采完)→ 即便没到兜底超时也该发。
        self.db.add(CompanyWatch(brand_id="b2", position_lv1="100", brand_name="b2"))
        self.db.add(CompanyWatch(brand_id="b2", position_lv1="200", brand_name="b2"))
        self.db.commit()
        self._stage("b2", "100")
        self._stage("b2", "200")
        self.assertIn("b2", company_crud.due_pending_brands(self.db))

    def test_broadcast_fallback_timeout_fires_even_if_not_done(self):
        # 有轨道卡在 running(永远差一个没完成),但已过兜底超时 → 强制发,不积压。
        self.db.add(CompanyWatch(brand_id="b3", position_lv1="100", brand_name="b3"))
        self.db.add(CompanyWatch(brand_id="b3", position_lv1="200", brand_name="b3"))
        self.db.add(CollectTask(
            mode="company", keyword="x", status="running",
            params='{"brand_id":"b3","position_lv1":"200"}'))
        self.db.commit()
        self._stage("b3", "100")
        # 手动把 flush_after 拨到过去,模拟"已过兜底超时"
        from app.models import PendingBroadcast
        self.db.query(PendingBroadcast).filter(
            PendingBroadcast.brand_id == "b3").update(
            {PendingBroadcast.flush_after: datetime.now() - timedelta(minutes=1)})
        self.db.commit()
        self.assertIn("b3", company_crud.due_pending_brands(self.db))

    def test_track_live_counts_uses_ingested_not_probe(self):
        # 分类下拉的数字应取【实际入库有效数】(最新批次真实行数),而非探测静态 count。
        # 探测存的是 6,实际采到 10 → track_live_counts 返回 10,positions 接口据此覆盖。
        from app.models import BrandPosition
        self.db.add(BrandPosition(brand_id="b1", position_code="jr",
                                  position_name="金融", job_count=6))
        self.db.commit()
        jobs = [{"job_id": f"j{i}", "job_name": f"岗{i}"} for i in range(10)]
        company_crud.save_snapshot(self.db, "b1", "元保数科", jobs, position_lv1="jr")
        live = company_crud.track_live_counts(self.db, "b1")
        self.assertEqual(live.get("jr"), 10)

    def test_track_live_counts_absent_when_never_collected(self):
        # 探测出分类但从未采集:track_live_counts 不含该轨道,接口回退探测值(不误报 0)。
        from app.models import BrandPosition
        self.db.add(BrandPosition(brand_id="b2", position_code="it",
                                  position_name="技术", job_count=5))
        self.db.commit()
        live = company_crud.track_live_counts(self.db, "b2")
        self.assertNotIn("it", live)

    def test_track_expired_counts_and_live_switch(self):
        # 第一批 3 个岗位;第二批只剩 1 个(另 2 个下架)→ 在招 1、已失效 2。
        b, pos = "be", "jr"
        first = [{"job_id": f"j{i}", "job_name": f"岗{i}"} for i in range(3)]
        company_crud.save_snapshot(self.db, b, "企业", first, position_lv1=pos)
        second = [{"job_id": "j0", "job_name": "岗0"}]
        company_crud.save_snapshot(self.db, b, "企业", second, position_lv1=pos)
        self.assertEqual(company_crud.track_live_counts(self.db, b).get(pos), 1)
        self.assertEqual(company_crud.track_expired_counts(self.db, b).get(pos), 2)

    def test_job_jd_on_demand_and_has_jd_flag(self):
        # 列表带 has_jd 标记(不带正文);单岗位 JD 接口按需取到正文。
        b, pos = "bj", "jr"
        jobs = [{"job_id": "jA", "job_name": "岗A", "post_description": "岗位职责若干",
                 "jd_fingerprint": "fp1"},
                {"job_id": "jB", "job_name": "岗B"}]
        company_crud.save_snapshot(self.db, b, "企业", jobs, position_lv1=pos)
        company_crud.save_job_jds(self.db, b, pos, jobs)   # 只有 jA 有正文
        full = company_crud.latest_jobs_full(self.db, b, pos)
        by_id = {j["job_id"]: j for j in full["jobs"]}
        self.assertTrue(by_id["jA"]["has_jd"])
        self.assertFalse(by_id["jB"]["has_jd"])
        self.assertNotIn("post_description", by_id["jA"])  # 列表不再全量带正文
        self.assertEqual(company_crud.job_jd(self.db, b, "jA"), "岗位职责若干")
        self.assertEqual(company_crud.job_jd(self.db, b, "jB"), "")

    def test_build_table_two_step_structure(self):
        # 两步法结构:骨架块 table(31) 只带 property;cell_contents 行优先、数量=行×列。
        from app import feishu_doc as fd
        rows = [
            [[fd.bold_line("类型")], [fd.bold_line("岗位")]],
            [[fd.label_line("新增", fd.COLOR_GREEN)],
             [fd.text_line("岗A"), fd.text_line("JD行2")]],
        ]
        t = fd.build_table(rows)
        sk = t["skeleton"]
        self.assertEqual(sk["block_type"], 31)
        self.assertEqual(sk["table"]["property"]["row_size"], 2)
        self.assertEqual(sk["table"]["property"]["column_size"], 2)
        # 骨架不带 cells(那套 descendant 引用会被飞书判 open schema mismatch)
        self.assertNotIn("cells", sk["table"])
        self.assertEqual(t["n_rows"], 2)
        self.assertEqual(t["n_cols"], 2)
        # 行优先 4 个单元格;有两个文本块的那格内容保留 2 块
        self.assertEqual(len(t["cell_contents"]), 4)
        self.assertEqual(len(t["cell_contents"][3]), 2)  # 最后一格:岗A + JD行2

    def test_build_tables_split_over_row_limit(self):
        # 超过飞书 9 行上限要拆多张表,每张 row_size≤9,数据行总数守恒且每张带表头。
        from app import feishu_doc as fd
        head = [[fd.bold_line("A")], [fd.bold_line("B")]]
        body = [[[fd.text_line(f"r{i}")], [fd.text_line("x")]] for i in range(20)]
        items = fd.build_tables([head] + body)
        sizes = [it["table"]["skeleton"]["table"]["property"]["row_size"] for it in items]
        self.assertTrue(all(s <= 9 for s in sizes))
        # 每张扣掉表头后的数据行加起来 = 20
        self.assertEqual(sum(s - 1 for s in sizes), 20)
        self.assertEqual(sizes, [9, 9, 5])

    def test_build_track_items_table_shape(self):
        # 变动 → 分类标题块 + 一张表格;表格行数 = 表头 + 各类变动数之和。
        from app import company_broadcast as cb
        diff = {
            "added": [{"job_id": "a1", "job_name": "新岗", "salary_desc": "20-30K"}],
            "changed": [{"job_id": "c1", "job_name": "改岗",
                         "before": {"salary_desc": "10K"}, "after": {"salary_desc": "15K"}}],
            "removed": [{"job_id": "r1", "job_name": "撤岗"}],
        }
        items = cb.build_track_items(self.db, "b", "jr", "金融", diff)
        self.assertEqual(items[0]["kind"], "block")   # 分类标题
        self.assertEqual(items[1]["kind"], "table")
        prop = items[1]["table"]["skeleton"]["table"]["property"]
        # 表头 1 行 + 新增1 + 改动1 + 下架1 = 4 行(≤9 不拆表)
        self.assertEqual(prop["row_size"], 4)
        self.assertEqual(prop["column_size"], len(cb._TABLE_HEADERS))

    def test_build_track_items_empty_when_no_change(self):
        from app import company_broadcast as cb
        items = cb.build_track_items(
            self.db, "b", "jr", "金融",
            {"added": [], "changed": [], "removed": []})
        self.assertEqual(items, [])


if __name__ == "__main__":
    unittest.main()
