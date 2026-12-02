"""本轮审查修复的归纳生命周期、匹配兼容和级联清理回归测试。"""
import json
import unittest
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import crud, match_ai, match_candidate, match_compare, startup_cleanup
from app.database import Base
from app.models import (
    Candidate, CandidatePersonLink, LeakCheck, MatchAiCache, Person,
)


class ReviewFixDatabaseTest(unittest.TestCase):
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

    def test_upload_and_reocr_invalidate_old_summary(self):
        person = Person(
            open_id="p1", name="张三", resume_status="ok",
            resume_summary='{"name":"旧简历"}', resume_summary_status="ok")
        self.db.add(person)
        self.db.commit()

        crud.mark_resume_uploaded(self.db, person, "new.pdf")
        self.assertEqual(person.resume_summary, "")
        self.assertEqual(person.resume_summary_status, "none")

        person.resume_summary = '{"name":"又一份旧归纳"}'
        person.resume_summary_status = "ok"
        self.db.commit()
        crud.set_resume_status(self.db, person, "queued")
        self.assertEqual(person.resume_summary, "")
        self.assertEqual(person.resume_summary_status, "none")

    def test_candidate_and_person_deletion_remove_new_table_orphans(self):
        cand = Candidate(geek_id="g1", name="张**", detail_json="")
        person = Person(open_id="p2", name="张三")
        self.db.add_all([cand, person])
        self.db.commit()
        self.db.add_all([
            CandidatePersonLink(geek_id="g1", person_id=person.id),
            LeakCheck(geek_id="g1", person_id=person.id, status="ok"),
            MatchAiCache(geek_id="g1", person_id=person.id, sig="s",
                         verdict="存疑", score=0, reason="测试"),
        ])
        self.db.commit()

        self.assertEqual(crud.delete_candidates_without_detail(self.db), 1)
        self.assertEqual(self.db.query(CandidatePersonLink).count(), 0)
        self.assertEqual(self.db.query(LeakCheck).count(), 0)
        self.assertEqual(self.db.query(MatchAiCache).count(), 0)

        person_id = person.id
        self.db.expunge_all()  # bulk delete 后清掉已删除 Candidate 的 identity，避免 SQLite 复用主键告警
        person = self.db.get(Person, person_id)
        cand2 = Candidate(geek_id="g2", name="李**", detail_json="{}")
        self.db.add(cand2)
        self.db.add_all([
            CandidatePersonLink(geek_id="g2", person_id=person.id),
            LeakCheck(geek_id="g2", person_id=person.id, status="pending"),
            MatchAiCache(geek_id="g2", person_id=person.id, sig="s2",
                         verdict="存疑", score=0, reason="测试"),
        ])
        self.db.commit()
        crud.delete_person(self.db, person)
        self.assertEqual(self.db.query(CandidatePersonLink).count(), 0)
        self.assertEqual(self.db.query(LeakCheck).count(), 0)
        self.assertEqual(self.db.query(MatchAiCache).count(), 0)

    def test_legacy_summary_and_precise_work_sections_are_supported(self):
        person = Person(
            open_id="legacy", name="张三",
            resume_summary=json.dumps({
                "education": ["北京大学 计算机 2020"],
                "work": [{"company": "字节跳动", "position": "研发"}],
            }, ensure_ascii=False),
            resume_summary_status="ok")
        fp = match_candidate._person_fingerprint(person)
        self.assertIn("北京大学 计算机 2020", fp["edu_lines"])
        self.assertTrue(any("字节跳动" in x for x in fp["work_lines"]))

        person.resume_summary = json.dumps({"sections": [
            {"title": "教育经历", "items": ["清华大学"]},
            {"title": "项目经历", "items": ["腾讯项目"]},
            {"title": "工作经历", "items": ["阿里巴巴 产品经理"]},
        ]}, ensure_ascii=False)
        fp = match_candidate._person_fingerprint(person)
        self.assertEqual(fp["work_lines"], ["阿里巴巴 产品经理"])

    def test_multi_school_compare_matches_when_any_value_hits(self):
        self.assertEqual(
            match_compare._cmp_any(
                {"北京大学", "复旦大学"}, ["2018-2022 北京大学 计算机本科"]),
            "same")

    def test_ai_transport_failure_is_explicit(self):
        target = {"id": "target", "schools": [], "companies": []}
        entries = [{
            "geek_id": "g", "person_id": 1,
            "profile": {"id": "candidate", "schools": [], "companies": []},
        }]
        rows = [{"geek_id": "g"}]
        with patch.object(match_ai, "_call_ai", side_effect=RuntimeError("timeout")):
            with self.assertRaises(match_ai.MatchAiError):
                match_ai._judge_incremental(
                    self.db, target, entries, rows, row_key="geek_id")

    def test_startup_cleanup_deletes_dirty_candidates_and_is_idempotent(self):
        person = Person(open_id="cleanup-person", name="王五")
        # 脏:搜索词"半糖去冰"在正文里找不到整体 → 判脏,应被删并连带清关联
        dirty = Candidate(
            geek_id="dirty", name="王**", keyword="半糖去冰",
            expect_position="Java工程师", advantage="普通后台开发",
            detail_json="{}")
        # 净:搜索词"Python"在期望职位里命中 → 保留
        normal = Candidate(
            geek_id="normal", name="李**", keyword="Python",
            expect_position="Python工程师", detail_json="{}")
        self.db.add_all([person, dirty, normal])
        self.db.commit()
        self.db.add_all([
            CandidatePersonLink(geek_id="dirty", person_id=person.id),
            LeakCheck(geek_id="dirty", person_id=person.id, status="ok"),
            MatchAiCache(geek_id="dirty", person_id=person.id, sig="cleanup",
                         verdict="存疑", score=0, reason="旧数据"),
        ])
        self.db.commit()

        result = startup_cleanup.cleanup_dirty_candidates(self.db)
        self.assertEqual(result["deleted"], 1)
        self.assertIsNone(self.db.query(Candidate).filter_by(geek_id="dirty").first())
        # 净数据保留
        self.assertIsNotNone(self.db.query(Candidate).filter_by(geek_id="normal").first())
        self.assertEqual(self.db.query(CandidatePersonLink).count(), 0)
        self.assertEqual(self.db.query(LeakCheck).count(), 0)
        self.assertEqual(self.db.query(MatchAiCache).count(), 0)

        again = startup_cleanup.cleanup_dirty_candidates(self.db)
        self.assertEqual(again["deleted"], 0)

    def test_startup_cleanup_keeps_only_one_authoritative_summary_per_person(self):
        self.db.add_all([
            Person(open_id="valid", name="有效", resume_status="ok",
                   resume_summary='{"name":"有效"}', resume_summary_status="ok"),
            Person(open_id="invalid", name="非法", resume_status="ok",
                   resume_summary="{broken", resume_summary_status="ok"),
            Person(open_id="hidden", name="隐藏", resume_status="ok",
                   resume_summary='{"name":"旧隐藏"}', resume_summary_status="none"),
            Person(open_id="pending-one", name="在途", resume_status="ok",
                   resume_summary='{"name":"旧在途"}', resume_summary_status="pending"),
            Person(open_id="new-file", name="新文件", resume_status="uploaded",
                   resume_summary='{"name":"旧文件"}', resume_summary_status="ok"),
        ])
        self.db.commit()

        result = startup_cleanup.cleanup_person_summaries(self.db)
        rows = {p.open_id: p for p in self.db.query(Person).all()}
        self.assertEqual(rows["valid"].resume_summary, '{"name":"有效"}')
        self.assertEqual(rows["valid"].resume_summary_status, "ok")
        self.assertEqual(rows["invalid"].resume_summary_status, "none")
        self.assertEqual(rows["hidden"].resume_summary, "")
        self.assertEqual(rows["pending-one"].resume_summary, "")
        self.assertEqual(rows["pending-one"].resume_summary_status, "pending")
        self.assertEqual(rows["new-file"].resume_summary_status, "none")
        self.assertEqual(result["kept"], 1)
        self.assertEqual(result["pending_to_recover"], 1)


if __name__ == "__main__":
    unittest.main()
