"""项目启动时的数据清理。

每次启动都执行，操作幂等：
1. 用当前 dirty_check 规则重新判定历史候选人，直接删除疑似脏数据及其附属记录；
2. 修复 person 上的归纳状态，确保一人只有本行唯一、状态合法的一份 resume_summary；
3. pending 只保留空结果和 pending 状态，随后由 summary_queue 按 person_id 去重恢复。

这里不调用 init_db，调用方必须先完成建库/补列。命令行脚本 cleanup_legacy_data.py
负责先 init_db，再调用本模块。
"""
import json

from sqlalchemy.orm import Session, load_only

from . import crud, dirty_check
from .database import SessionLocal
from .models import Candidate, Person


_BATCH_SIZE = 500


def cleanup_dirty_candidates(db: Session) -> dict:
    """用当前判脏规则重算历史候选人,删掉脏的(脏数据现在丢弃不入库,历史遗留的一并清)。
    按批处理,避免超长 IN 和一次加载全表。suspect_dirty 列已删,不再有"重置标注"一说。"""
    scanned = deleted = 0
    last_id = 0
    while True:
        rows = (
            db.query(
                Candidate.id, Candidate.geek_id, Candidate.keyword,
                Candidate.expect_position, Candidate.company, Candidate.match_tags,
                Candidate.advantage, Candidate.major, Candidate.school,
                Candidate.detail_json,
            )
            .filter(Candidate.id > last_id)
            .order_by(Candidate.id.asc())
            .limit(_BATCH_SIZE)
            .all()
        )
        if not rows:
            break
        last_id = rows[-1].id
        scanned += len(rows)
        dirty_gids: list[str] = []
        for row in rows:
            item = {
                "keyword": row.keyword,
                "expect_position": row.expect_position,
                "company": row.company,
                "match_tags": row.match_tags,
                "advantage": row.advantage,
                "major": row.major,
                "school": row.school,
                "detail_json": row.detail_json,
            }
            if dirty_check.is_suspect_dirty(item, row.keyword or ""):
                dirty_gids.append(row.geek_id)

        if dirty_gids:
            crud._purge_candidate_rows(db, dirty_gids)
            deleted += int(
                db.query(Candidate)
                .filter(Candidate.geek_id.in_(dirty_gids))
                .delete(synchronize_session=False) or 0)
        db.commit()
    return {"scanned": scanned, "deleted": deleted}


def _valid_summary(raw: str | None) -> bool:
    if not raw or not raw.strip():
        return False
    try:
        return isinstance(json.loads(raw), dict)
    except (json.JSONDecodeError, TypeError, ValueError):
        return False


def cleanup_person_summaries(db: Session) -> dict:
    """修复归纳字段，使每个 person 只有一份权威归纳或一个待恢复 pending 任务。

    resume_summary 本来就是 person 表单列，不会生成多行；这里进一步消除历史不一致：
    - 没有 PDF 且没有历史识别成功结果：不能保留归纳；禁用人员不恢复任务；
    - pending：清空任何旧 JSON，启动后只恢复一个该 person_id 的任务；
    - ok：只保留合法 JSON 对象；非法结果退回 none；
    - none/failed/未知状态：不允许暗藏旧 JSON。
    """
    scanned = kept = cleared = fixed = pending = 0
    last_id = 0
    while True:
        people = (
            db.query(Person)
            .options(load_only(Person.id, Person.resume_status, Person.resume_file, Person.disabled,
                               Person.resume_summary_status, Person.resume_summary))
            .filter(Person.id > last_id)
            .order_by(Person.id.asc())
            .limit(_BATCH_SIZE)
            .all()
        )
        if not people:
            break
        last_id = people[-1].id
        scanned += len(people)
        for person in people:
            resume_status = person.resume_status or "none"
            summary_status = person.resume_summary_status or "none"
            raw = person.resume_summary or ""
            old = (raw, summary_status)

            if resume_status != "ok" and not person.resume_file:
                person.resume_summary = ""
                person.resume_summary_status = "none"
            elif summary_status == "pending":
                # 上次进程退出时的唯一在途任务：结果清空，稍后按 person_id 恢复一次。
                person.resume_summary = ""
                person.resume_summary_status = "none" if person.disabled else "pending"
                pending += not person.disabled
            elif summary_status == "ok" and _valid_summary(raw):
                kept += 1
                continue
            elif summary_status == "failed":
                person.resume_summary = ""
                person.resume_summary_status = "failed"
            else:
                person.resume_summary = ""
                person.resume_summary_status = "none"

            new = (person.resume_summary or "", person.resume_summary_status or "none")
            if old != new:
                fixed += 1
                if old[0]:
                    cleared += 1
        db.commit()
        db.expunge_all()
    return {
        "scanned": scanned,
        "kept": kept,
        "cleared": cleared,
        "fixed": fixed,
        "pending_to_recover": pending,
    }


def cleanup_dirty_brand_positions(db: Session) -> dict:
    """清掉 brand_position 表里的脏分类,自愈历史遗留。

    背景:早期诊断版本误把 positionGroup(BOSS 全站职位大类字典,21 个 count=0 的固定
    大类)存进了 brand_position,导致弹框里出现一堆"技术(0)/产品(0)"假分类。现在
    save_brand_positions 已是覆盖式且只写 count>0,但那批脏数据只有重新探测对应企业
    才会被覆盖——用户删企业重加也带不走(delete_brand 现已连带清,但已存的仍需清)。

    清理规则(与 save_brand_positions 的入库门槛一致):
    - job_count <= 0 :这家公司该分类没岗位,不该存(全站字典大类的典型特征)
    - position_code 为空 / "0" :"全部"伪码,不该单独占一行
    幂等:每次启动都跑,清干净后再跑删 0 条。
    """
    from .models import BrandPosition
    deleted = int(
        db.query(BrandPosition)
        .filter((BrandPosition.job_count <= 0) |
                (BrandPosition.position_code.in_(["", "0"])))
        .delete(synchronize_session=False) or 0)
    db.commit()
    return {"deleted": deleted}


def run_startup_cleanup() -> dict:
    """在一个独立 DB session 中执行完整启动清理。异常向上抛，避免带脏状态启动。"""
    db = SessionLocal()
    try:
        dirty = cleanup_dirty_candidates(db)
        summaries = cleanup_person_summaries(db)
        brand_pos = cleanup_dirty_brand_positions(db)
        return {"dirty_candidates": dirty, "person_summaries": summaries,
                "brand_positions": brand_pos}
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
