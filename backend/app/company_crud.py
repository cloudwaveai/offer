"""企业岗位监控:关注企业增删查 + 岗位快照入库 + 变动 diff。

独立模块(不塞进 crud.py,和候选人那条线分开)。数据流:
  采集线 POST 一批岗位 -> save_snapshot 存成一个 batch 的完整快照
  -> diff_latest 取最近两批对比 -> 新增/下架/薪资JD改动。
"""
from datetime import datetime
import json
import uuid

from sqlalchemy import distinct, func, tuple_
from sqlalchemy.orm import Session, aliased

from .models import (
    CompanyWatch, CompanyJobSnapshot, CompanySnapshotBatch, BrandPosition,
    BroadcastLog, CollectTask, PendingBroadcast, CompanyJobJD,
)


# —— 关注企业 ——

def list_watches(db: Session) -> list[CompanyWatch]:
    """所有关注的企业轨道,新加的在前(内部用/兼容)。"""
    return db.query(CompanyWatch).order_by(CompanyWatch.id.desc()).all()


def list_watches_for_schedule(db: Session) -> list[CompanyWatch]:
    """调度专用轨道顺序：从未下发过的优先，其次最久未下发的优先。

    不直接用 list_watches 的“最新添加优先”，否则轨道数超过单轮上限时，每一轮都会
    重复选择同一批新轨道，排在后面的旧轨道会永久饿死。这里以任务历史中的最近下发
    时间做轮转依据，所以某轨道即便采集失败也会移到队尾，不会因“从未成功”反复霸占
    前 N 个名额。Python 排序同时兼容 MySQL 与测试用 SQLite 的 NULL 排序差异。
    """
    rows = (db.query(CompanyWatch)
            .filter(CompanyWatch.position_lv1 != "")
            .all())
    last_dispatch: dict[tuple[str, str], datetime] = {}
    task_rows = (db.query(CollectTask.params, CollectTask.created_at)
                 .filter(CollectTask.mode == "company")
                 .order_by(CollectTask.created_at.desc(), CollectTask.id.desc())
                 .all())
    for raw_params, created_at in task_rows:
        try:
            params = json.loads(raw_params or "{}")
        except (TypeError, json.JSONDecodeError):
            continue
        bid = (params.get("brand_id") or "").strip()
        if not bid:
            continue
        # 新格式:params.tracks=[{position_lv1,...}]。旧格式:params.position_lv1 顶层。
        tracks = params.get("tracks") or []
        if tracks:
            for tr in tracks:
                pos = (tr.get("position_lv1") or "").strip()
                key = (bid, pos)
                if pos and key not in last_dispatch:
                    last_dispatch[key] = created_at or datetime.min
        else:
            pos = (params.get("position_lv1") or "").strip()
            key = (bid, pos)
            if pos and key not in last_dispatch:
                last_dispatch[key] = created_at or datetime.min

    def _sort_key(w: CompanyWatch):
        dispatched_at = last_dispatch.get((w.brand_id, w.position_lv1 or ""))
        return (
            dispatched_at is not None,
            dispatched_at or datetime.min,
            w.last_collect_at is not None,
            w.last_collect_at or datetime.min,
            w.id or 0,
        )

    return sorted(
        rows,
        key=_sort_key,
    )


def list_watch_brands(db: Session) -> list[dict]:
    """按企业(brand_id)聚合的关注列表 —— 前端一企业一行。

    每个企业:基础信息取 ""(全部)轨道;enabled_positions 列出该企业已开的
    具体职类轨道(position_lv1 非空的)。没有 "" 轨道也归一个企业(容错)。
    """
    rows = db.query(CompanyWatch).order_by(CompanyWatch.id.desc()).all()
    brands: dict[str, dict] = {}
    for w in rows:
        b = brands.get(w.brand_id)
        if b is None:
            b = {"brand_id": w.brand_id, "brand_name": "", "note": "",
                 "last_collect_at": None, "last_job_count": 0,
                 "enabled_positions": []}
            brands[w.brand_id] = b
        if not (w.position_lv1 or ""):
            # "" = 企业本身那条:基础信息以它为准(岗位数/采集时间下面实时算,不用回填值)
            b["brand_name"] = w.brand_name or b["brand_name"]
            b["note"] = w.note or b["note"]
        else:
            # 具体职类轨道 = 已开的分类监控。带上该轨道最近采到的岗位数(展示在标签上)
            b["enabled_positions"].append(
                {"code": w.position_lv1, "name": w.position_name or w.position_lv1,
                 "count": w.last_job_count or 0})
        # 企业名兜底:任一轨道有名字就先用上(避免只在职类轨道回填了名字)
        if not b["brand_name"] and w.brand_name:
            b["brand_name"] = w.brand_name
    # 已知岗位数 + 最近采集时间:实时从岗位快照算,清空快照后自然归零(避免残留回填值)
    statistics = brand_job_statistics(db, list(brands))
    for bid, b in brands.items():
        stats = statistics[bid]
        b["last_job_count"] = stats["job_count"]
        b["last_collect_at"] = stats["last_collect_at"]
    return list(brands.values())


def get_watch(db: Session, brand_id: str, position_lv1: str = "") -> CompanyWatch | None:
    """按 (品牌, 职位类型) 取关注轨道。position_lv1 空=全部那条。"""
    return db.query(CompanyWatch).filter(
        CompanyWatch.brand_id == brand_id,
        CompanyWatch.position_lv1 == (position_lv1 or "")).first()


def add_watch(db: Session, brand_id: str, position_lv1: str = "",
              position_name: str = "", brand_name: str = "",
              note: str = "") -> CompanyWatch:
    """加关注轨道((品牌,职位类型) 已存在则更新名称/备注,不重复建)。"""
    w = get_watch(db, brand_id, position_lv1)
    if w:
        if brand_name:
            w.brand_name = brand_name
        if note:
            w.note = note
        if position_name:
            w.position_name = position_name
    else:
        w = CompanyWatch(brand_id=brand_id, position_lv1=(position_lv1 or ""),
                         position_name=position_name, brand_name=brand_name,
                         note=note)
        db.add(w)
    db.commit()
    db.refresh(w)
    return w


def delete_watch(db: Session, brand_id: str, position_lv1: str = "") -> bool:
    """取消某条监控轨道。快照历史保留(以后重新关注还能看)。"""
    w = get_watch(db, brand_id, position_lv1)
    if not w:
        return False
    db.delete(w)
    db.commit()
    return True


def delete_brand(db: Session, brand_id: str) -> int:
    """取消关注整个企业:删掉该企业【所有】轨道("" 和各职类)。返回删除条数。

    连带清空该企业的 brand_position(探测到的真实分类)。否则同一 brand_id
    删了重新关注时,弹框会读到上次残留的旧分类(含历史脏分类),看着像"没删干净"。
    快照历史(CompanySnapshotBatch/CompanyJobSnapshot)仍保留,重新关注还能看。
    """
    rows = db.query(CompanyWatch).filter(CompanyWatch.brand_id == brand_id).all()
    n = len(rows)
    for w in rows:
        db.delete(w)
    # 连带清分类字典,避免重加时读到旧脏分类
    db.query(BrandPosition).filter(
        BrandPosition.brand_id == brand_id).delete(synchronize_session=False)
    db.commit()
    return n


def set_brand_positions_watch(db: Session, brand_id: str, codes: list[str],
                              name_map: dict[str, str] | None = None) -> dict:
    """设置某企业开启监控的【职类轨道】,按勾选的 codes 同步:
    - codes 里新的 -> 建职类轨道(position_lv1=code)
    - 已有但不在 codes 里的职类轨道 -> 删除
    - "" (全部)轨道不动(那是企业本身,取消关注企业才删)

    name_map: code->职类名(从 brand_position 表来),建轨道时写上展示名。
    返回 {added, removed, kept}。
    """
    name_map = name_map or {}
    codes = [c for c in {(c or "").strip() for c in codes} if c and c != "0"]
    # 现有的职类轨道(不含 "" 全部轨道)
    existing = (db.query(CompanyWatch)
                .filter(CompanyWatch.brand_id == brand_id,
                        CompanyWatch.position_lv1 != "").all())
    existing_codes = {w.position_lv1 for w in existing}
    want = set(codes)
    # 企业名兜底:从 "" 轨道拿,建新职类轨道时带上
    base = get_watch(db, brand_id, "")
    brand_name = base.brand_name if base else ""

    added = removed = 0
    for w in existing:
        if w.position_lv1 not in want:
            db.delete(w)          # 取消勾选 -> 删轨道(快照历史保留)
            removed += 1
    for code in want - existing_codes:
        # 哨兵 __ALL__ 轨道展示名固定为"全部"(无细分分类公司的整体轨道)
        pname = "全部" if code == "__ALL__" else name_map.get(code, code)
        db.add(CompanyWatch(brand_id=brand_id, position_lv1=code,
                            position_name=pname, brand_name=brand_name))
        added += 1
    db.commit()
    return {"added": added, "removed": removed, "kept": len(want & existing_codes)}


# —— 岗位快照入库 ——

def save_snapshot(db: Session, brand_id: str, brand_name: str,
                  jobs: list[dict], position_lv1: str = "") -> str:
    """把一批岗位存成一个完整快照,返回 batch_id。

    batch_id 用时间戳串(同一次采集共用)。position_lv1 标记这批是哪个
    职位类型轨道(空=全部)。顺带回填对应关注轨道的最近采集时间和岗位数。
    空 jobs 也会建“批次元数据”但不建岗位明细，用于表达完整采集后的真实零岗位状态。
    是否完整由 ingest 层先判断；残缺批不会调用本函数。
    """
    position_lv1 = position_lv1 or ""
    now = datetime.now()
    # 微秒时间前缀保证字符串排序就是时间顺序；随机后缀防极端同微秒碰撞。
    batch_id = now.strftime("%Y%m%d%H%M%S%f") + uuid.uuid4().hex[:8]
    db.add(CompanySnapshotBatch(
        brand_id=brand_id, position_lv1=position_lv1, batch_id=batch_id,
        brand_name=brand_name or "", job_count=len(jobs), collected_at=now,
    ))
    for j in jobs:
        db.add(CompanyJobSnapshot(
            brand_id=brand_id, position_lv1=position_lv1, batch_id=batch_id,
            job_id=j.get("job_id", ""), job_name=j.get("job_name", ""),
            salary_desc=j.get("salary_desc", ""), city_name=j.get("city_name", ""),
            area_district=j.get("area_district", ""),
            business_district=j.get("business_district", ""),
            experience=j.get("experience", ""), degree=j.get("degree", ""),
            labels=j.get("labels", ""), skills=j.get("skills", ""),
            welfare=j.get("welfare", ""), boss_id=j.get("boss_id", ""),
            boss_name=j.get("boss_name", ""), boss_title=j.get("boss_title", ""),
            jd_fingerprint=j.get("jd_fingerprint", ""), collected_at=now,
        ))
    # 回填对应监控轨道(若在关注列表里)
    w = get_watch(db, brand_id, position_lv1)
    if w:
        w.last_collect_at = now
        w.last_job_count = len(jobs)
        if brand_name and not w.brand_name:
            w.brand_name = brand_name
    db.commit()
    return batch_id


def save_job_jds(db: Session, brand_id: str, position_lv1: str,
                 jobs: list[dict]) -> int:
    """把本批岗位的 JD 正文 upsert 进 company_job_jd(按 job_id 只存一份)。

    两类岗位入表:
    ①【带正文】(post_description 非空):正常 upsert,probe_count 归 0(它有 JD 了)。
    ②【探过是空】(采集端标 jd_probed_empty=True:点开了、页面也回了详情、但正文空 =
      天生无 JD 正文的岗位):写一条空正文占位并 probe_count+1。达阈值后 jd_job_ids 把它
      算作 known 不再重点,避免恒定全量取 JD 时每轮白点这些空岗位(空岗位止损)。
    其余岗位(这次没点/滚不到,既无正文也没探空标记):跳过,不动 JD 表,留待下轮补点。
    指纹没变(且非空探测)则不动,避免无谓写。返回实际写入/更新的条数。
    """
    position_lv1 = position_lv1 or ""
    n = 0
    for j in jobs:
        jid = j.get("job_id", "")
        if not jid:
            continue
        pd = (j.get("post_description") or "").strip()
        if not pd:
            # 没正文:只有【采集端明确探过是空】的才记账止损;这次单纯没点/没取到的跳过
            if j.get("jd_probed_empty"):
                n += _bump_empty_probe(db, brand_id, position_lv1, jid)
            continue
        fp = j.get("jd_fingerprint", "") or ""
        row = (db.query(CompanyJobJD)
               .filter(CompanyJobJD.brand_id == brand_id,
                       CompanyJobJD.position_lv1 == position_lv1,
                       CompanyJobJD.job_id == jid)
               .first())
        if row is None:
            db.add(CompanyJobJD(
                brand_id=brand_id, position_lv1=position_lv1, job_id=jid,
                post_description=pd, jd_fingerprint=fp, probe_count=0,
                updated_at=datetime.now()))
            n += 1
        elif row.jd_fingerprint != fp or (row.post_description or "") != pd:
            # 指纹变了(或正文实际变了)才更新,顺带刷新时间
            row.post_description = pd
            row.jd_fingerprint = fp
            row.probe_count = 0   # 之前是空探测占位、这次拿到正文了,计数归零
            row.updated_at = datetime.now()
            n += 1
        elif (row.probe_count or 0) != 0:
            # 曾被记为空探测(占位),这次终于拿到正文:清零止损计数,恢复正常有JD状态
            row.probe_count = 0
            row.updated_at = datetime.now()
            n += 1
        # 指纹相同、正文相同且非空探测占位:什么都不做(省写)
    if n:
        db.commit()
    return n


# 空探测阈值:点开取过这么多次仍无正文,就认定该岗位天生无 JD,jd_job_ids 纳入 known 不再点。
# 取 2:给一次网络抖动/渲染延迟的容错(第1次没取到可能是偶发),第2次还空基本坐实是空岗位。
JD_EMPTY_PROBE_LIMIT = 2


def _bump_empty_probe(db: Session, brand_id: str, position_lv1: str,
                      jid: str) -> int:
    """给"点开了却没拿到正文"的岗位记一次空探测:无记录则建空正文占位 probe_count=1,
    有记录且当前无正文则 probe_count+1。已有正文的岗位不动(它不是空岗位)。返回写了几条。"""
    row = (db.query(CompanyJobJD)
           .filter(CompanyJobJD.brand_id == brand_id,
                   CompanyJobJD.position_lv1 == position_lv1,
                   CompanyJobJD.job_id == jid)
           .first())
    if row is None:
        db.add(CompanyJobJD(
            brand_id=brand_id, position_lv1=position_lv1, job_id=jid,
            post_description="", jd_fingerprint="", probe_count=1,
            updated_at=datetime.now()))
        return 1
    # 已有正文的行不该被空探测覆盖(正常情况采集端不会对已有JD的岗位再点,双保险)
    if (row.post_description or "").strip():
        return 0
    row.probe_count = (row.probe_count or 0) + 1
    row.updated_at = datetime.now()
    return 1


def get_job_jds(db: Session, brand_id: str, position_lv1: str = "") -> dict:
    """取某轨道全部已存 JD 正文,返回 {job_id: post_description}。

    只返回【真有正文】的:空探测占位行(probe_count>0、正文为空的空岗位止损记录)不返回,
    否则会给展示出口回填空 JD。展示层只关心真有内容的岗位。"""
    rows = (db.query(CompanyJobJD.job_id, CompanyJobJD.post_description)
            .filter(CompanyJobJD.brand_id == brand_id,
                    CompanyJobJD.position_lv1 == (position_lv1 or ""))
            .all())
    return {r[0]: (r[1] or "") for r in rows if (r[1] or "").strip()}


def jd_job_ids(db: Session, brand_id: str, position_lv1: str = "") -> list[str]:
    """取某轨道【不用再点】的岗位 job_id 列表(只查 id 不拉正文,轻量)。下发采集任务时
    告诉采集端"这些别再点开取JD了"。两类算"不用再点":
      ①已存 JD 正文(post_description 非空)——已经有 JD 了;
      ②空探测达阈值(probe_count>=JD_EMPTY_PROBE_LIMIT)——天生无正文的空岗位,点也白点。
    据此实现"恒定全量取JD"的收敛:每轮只点真正缺 JD 又没被判定为空的岗位,几轮后集合清空。

    基线是【JD表状态】而非"上一批快照"——常规采集早把岗位写进快照,用快照当基线会导致
    现存岗位全被当老岗位跳过、JD一条都采不到(已修的老bug)。
    """
    rows = (db.query(CompanyJobJD.job_id,
                     CompanyJobJD.post_description,
                     CompanyJobJD.probe_count)
            .filter(CompanyJobJD.brand_id == brand_id,
                    CompanyJobJD.position_lv1 == (position_lv1 or ""))
            .all())
    known = []
    for jid, pd, pc in rows:
        if not jid:
            continue
        if (pd or "").strip() or (pc or 0) >= JD_EMPTY_PROBE_LIMIT:
            known.append(jid)
    return known


def save_brand_positions(db: Session, brand_id: str, position_list: list[dict]) -> int:
    """存/刷新某企业的真实职类(探测到的、这家公司真有岗位的分类)。

    【覆盖式】先删该 brand 的旧记录,再写当前探测到的。这样上一版本存进的脏分类
    (如早期误存的一堆 count=0 全站大类)会被彻底清掉,不会残留在弹框里。
    只写 count>0 的真分类(count<=0=这家公司该分类没岗位,不存)。
    返回写入条数。空列表也会执行删除(把该企业分类清空,回退"全部"轨道)。
    """
    brand_id = (brand_id or "").strip()
    if not brand_id:
        return 0
    # 覆盖式:先清旧,再写新。彻底消除历史脏分类。
    db.query(BrandPosition).filter(
        BrandPosition.brand_id == brand_id).delete(synchronize_session=False)
    n = 0
    for p in (position_list or []):
        code = str(p.get("code") or "").strip()
        cnt = int(p.get("count") or 0)
        if not code or code == "0" or cnt <= 0:   # 空/全部/无岗位分类都不存
            continue
        db.add(BrandPosition(
            brand_id=brand_id, position_code=code,
            position_name=p.get("name") or "", job_count=cnt))
        n += 1
    db.commit()
    return n


def list_brand_positions(db: Session, brand_id: str) -> list[BrandPosition]:
    """某企业的真实职类,按岗位数降序(多的在前,方便选)。"""
    return (db.query(BrandPosition)
            .filter(BrandPosition.brand_id == brand_id)
            .order_by(BrandPosition.job_count.desc())
            .all())


def reconcile_watch_with_positions(db: Session, brand_id: str,
                                   all_codes=None) -> dict:
    """探测分类回来后,把【已监控的职类轨道】跟对方最新真实分类对账同步。

    对方在 BOSS 上的岗位分类是会变的(新增/删除/改名)。探测只覆盖刷新了
    BrandPosition(可选清单),但用户勾选记忆的监控轨道 CompanyWatch 不会自己跟着变,
    于是会出现"监控着对方已经没有的分类"(幽灵轨道:标签一直挂着、采集也采不到)。

    【宽松对账】(用户选定策略):只删对方【彻底消失】的分类,不误删"临时没岗位"的。
    判据来自采集端上报的 all_codes(对方 positionList 完整分类 code,含 count=0):
      - 轨道 code 在 all_codes 里    -> 分类还在(哪怕 count=0),保留;有改名则同步展示名
      - 轨道 code 不在 all_codes 里  -> 对方真删了 -> 删幽灵轨道
      - all_codes 为空(老采集端/没探到)-> 无从判真消失,一律不删,只改名(宽松兜底)
      - 哨兵 __ALL__(无细分公司整体轨道)-> 不是真分类,永远跳过
      - "" 全部轨道 -> 企业本身,不动;新增分类不自动监控(由用户勾)
    返回 {removed, renamed}。
    """
    brand_id = (brand_id or "").strip()
    if not brand_id:
        return {"removed": 0, "renamed": 0}
    # 对方最新真实分类(count>0):code -> name,用于改名同步
    latest = {bp.position_code: (bp.position_name or "")
              for bp in list_brand_positions(db, brand_id)}
    # 完整分类集合(含 count=0):判"是否真消失"的唯一依据。过滤非法值(__ALL__ 哨兵、
    # 空串、"0"全部分类),防止采集端 bug 或脏数据污染对账逻辑。
    all_set = {str(c).strip() for c in (all_codes or [])
               if str(c).strip() and str(c).strip() not in ("__ALL__", "0")}
    # have_full_list 只认采集端【显式上报】的清单:老采集端不带 all_codes 时恒为 False,
    # 一律不删(宽松兜底)。不能用 all_set 并上 latest 来判,否则 count=0 正常轨道会被误删。
    have_full_list = bool(all_set)
    all_set |= set(latest.keys())   # 成员判断时并上 count>0 做双保险(改名/仍在都算还在)
    # 已监控的职类轨道(排除 "" 全部轨道)
    tracks = (db.query(CompanyWatch)
              .filter(CompanyWatch.brand_id == brand_id,
                      CompanyWatch.position_lv1 != "").all())
    removed = 0
    renamed = 0
    for w in tracks:
        code = w.position_lv1 or ""
        # 哨兵 __ALL__(无细分分类公司的"全部"整体轨道)不是真分类,不参与对账:
        # 它永远不会出现在 BrandPosition(真分类清单)里,若不跳过会被误当幽灵轨道删掉,
        # 导致无细分公司探测一次监控就被清空。
        if code == "__ALL__":
            continue
        # 【宽松】只有拿到完整分类清单、且该 code 确实不在清单里,才算真消失可删。
        # 没清单(all_codes 为空)一律不删,防止"临时 count=0 被过滤"误杀正常监控。
        if have_full_list and code not in all_set:
            db.delete(w)
            removed += 1
            continue
        new_name = latest.get(code, "")      # count=0 分类不在 latest,拿不到新名就不改
        if new_name and new_name != (w.position_name or ""):
            w.position_name = new_name       # 分类改名了,展示名跟对方同步
            renamed += 1
    if removed or renamed:
        db.commit()
    return {"removed": removed, "renamed": renamed}


def track_live_counts(db: Session, brand_id: str) -> dict[str, int]:
    """某企业【各分类轨道当前实际入库有效数】= 该轨道最新批次的真实岗位行数。

    分类下拉展示的 (count) 原本用 brand_position 表里探测那一刻 BOSS 给的静态分类计数,
    采集后不会更新、且 BOSS 分类计数本身常不准(实测"金融(6)"实际入库 10 条)。这里改用
    最新批次真实行数,保证下拉数字 = 用户在岗位列表里真正看到的条数。
    返回 {position_lv1: live_count};没有任何快照的轨道不出现在字典里(前端回退探测值)。
    """
    return {position: track["count"]
            for (_, position), track in latest_track_statistics(db, [brand_id]).items()}


def latest_track_statistics(db: Session, brand_ids: list[str]) -> dict:
    """批量统计各企业分类的最新批次，兼容旧快照和零岗位批次。"""
    if not brand_ids:
        return {}
    latest_meta = db.query(
        CompanySnapshotBatch.brand_id.label("brand"),
        CompanySnapshotBatch.position_lv1.label("position"),
        CompanySnapshotBatch.batch_id.label("batch"),
        CompanySnapshotBatch.collected_at.label("collected"),
        func.row_number().over(partition_by=[CompanySnapshotBatch.brand_id, CompanySnapshotBatch.position_lv1],
            order_by=[CompanySnapshotBatch.collected_at.desc(), CompanySnapshotBatch.id.desc()]).label("rank"),
    ).filter(CompanySnapshotBatch.brand_id.in_(brand_ids)).subquery()
    meta = db.query(latest_meta).filter(latest_meta.c.rank == 1).all()
    legacy = db.query(CompanyJobSnapshot.brand_id, CompanyJobSnapshot.position_lv1,
        func.max(CompanyJobSnapshot.batch_id), func.max(CompanyJobSnapshot.collected_at)
    ).filter(CompanyJobSnapshot.brand_id.in_(brand_ids)).group_by(
        CompanyJobSnapshot.brand_id, CompanyJobSnapshot.position_lv1).all()
    tracks = {(brand, position or ""): {"batch_id": batch, "count": 0, "last_collect_at": collected}
              for brand, position, batch, collected in legacy}
    for brand, position, batch, collected, _ in meta:
        previous = tracks.get((brand, position or ""), {}).get("last_collect_at")
        dates = [date for date in (previous, collected) if date]
        tracks[(brand, position or "")] = {"batch_id": batch, "count": 0,
                                         "last_collect_at": max(dates) if dates else None}
    keys = [(brand, position, data["batch_id"]) for (brand, position), data in tracks.items()]
    # 分块查询最新批次，控制 SQLite 和 MySQL 的绑定参数数量。
    for offset in range(0, len(keys), 250):
        counts = db.query(CompanyJobSnapshot.brand_id, CompanyJobSnapshot.position_lv1,
            func.count(CompanyJobSnapshot.id)).filter(tuple_(CompanyJobSnapshot.brand_id,
                CompanyJobSnapshot.position_lv1, CompanyJobSnapshot.batch_id).in_(keys[offset:offset + 250])
            ).group_by(CompanyJobSnapshot.brand_id, CompanyJobSnapshot.position_lv1).all()
        for brand, position, count in counts:
            tracks[(brand, position or "")]["count"] = count
    return tracks


def brand_job_statistics(db: Session, brand_ids: list[str]) -> dict:
    statistics = {brand: {"job_count": 0, "last_collect_at": None} for brand in brand_ids}
    for (brand, _), track in latest_track_statistics(db, brand_ids).items():
        result = statistics[brand]
        result["job_count"] += track["count"]
        dates = [date for date in (result["last_collect_at"], track["last_collect_at"]) if date]
        result["last_collect_at"] = max(dates) if dates else None
    return statistics


def brand_job_stats(db: Session, brand_id: str) -> dict:
    return brand_job_statistics(db, [brand_id])[brand_id]


def list_batches(db: Session, brand_id: str, position_lv1: str = "",
                 limit: int = 20) -> list[str]:
    """某轨道的采集批次，最近在前；兼容新元数据批次与升级前旧明细批次。"""
    pos = position_lv1 or ""
    meta_rows = (db.query(CompanySnapshotBatch.batch_id)
                 .filter(CompanySnapshotBatch.brand_id == brand_id,
                         CompanySnapshotBatch.position_lv1 == pos)
                 .order_by(CompanySnapshotBatch.collected_at.desc(),
                           CompanySnapshotBatch.id.desc())
                 .limit(limit).all())
    # 旧批次没有元数据。旧 batch_id 以时间戳开头，可按字符串倒序兼容读取。
    detail_rows = (db.query(distinct(CompanyJobSnapshot.batch_id))
                   .filter(CompanyJobSnapshot.brand_id == brand_id,
                           CompanyJobSnapshot.position_lv1 == pos)
                   .order_by(CompanyJobSnapshot.batch_id.desc())
                   .limit(limit).all())
    meta_ids = [r[0] for r in meta_rows]
    legacy_ids = [r[0] for r in detail_rows if r[0] not in set(meta_ids)]
    # 新元数据均产生于升级之后，排在旧历史之前；同类内部已分别按时间倒序。
    return (meta_ids + legacy_ids)[:limit]


def _batch_jobs(db: Session, brand_id: str, position_lv1: str,
                batch_id: str) -> dict[str, CompanyJobSnapshot]:
    """取某批快照,返回 {job_id: 快照行}。"""
    rows = (db.query(CompanyJobSnapshot)
            .filter(CompanyJobSnapshot.brand_id == brand_id,
                    CompanyJobSnapshot.position_lv1 == (position_lv1 or ""),
                    CompanyJobSnapshot.batch_id == batch_id).all())
    return {r.job_id: r for r in rows}


def _row_brief(r: CompanyJobSnapshot) -> dict:
    """快照行转成 dict(前端列表 + 文档详细文案共用)。带全字段,文档详细版按需取用;
    前端只挑要的字段,多带无害。JD 正文另在 CompanyJobJD 表,不在快照行,由调用方按需 join。"""
    return {
        "job_id": r.job_id, "job_name": r.job_name,
        "salary_desc": r.salary_desc, "city_name": r.city_name,
        "area_district": r.area_district, "business_district": r.business_district,
        "experience": r.experience, "degree": r.degree,
        "labels": r.labels, "skills": r.skills, "welfare": r.welfare,
        "boss_name": r.boss_name, "boss_title": r.boss_title,
    }


def _diff_two(cur_jobs: dict, prev_jobs: dict) -> dict:
    """对比两批岗位(都是 {job_id: 快照行}),产出 added/removed/changed。
    纯计算,不碰库——供 diff_latest 和 change_history 复用。
      added   本批有、上批没有 = 新增岗位(扩招/开新线)
      removed 上批有、本批没有 = 岗位下架(招满/砍编制)
      changed 两批都有但 jd_fingerprint 变了 = 薪资/JD改动(带 before/after)
    """
    added, removed, changed = [], [], []
    for jid, row in cur_jobs.items():
        if jid not in prev_jobs:
            added.append(_row_brief(row))
        elif row.jd_fingerprint != prev_jobs[jid].jd_fingerprint:
            # 岗位还在,但内容(薪资/JD)变了
            changed.append({
                "job_id": jid, "job_name": row.job_name,
                "before": {"salary_desc": prev_jobs[jid].salary_desc,
                           "experience": prev_jobs[jid].experience,
                           "degree": prev_jobs[jid].degree,
                           "skills": prev_jobs[jid].skills},
                "after": {"salary_desc": row.salary_desc,
                          "experience": row.experience,
                          "degree": row.degree, "skills": row.skills},
            })
    for jid, row in prev_jobs.items():
        if jid not in cur_jobs:
            removed.append(_row_brief(row))
    return {"added": added, "removed": removed, "changed": changed}


def diff_latest(db: Session, brand_id: str, position_lv1: str = "") -> dict:
    """对比某轨道最近两批快照,产出变动。
    返回 {cur_batch, prev_batch, added[], removed[], changed[]}。
    只有一批(首次采集)时 added/removed/changed 均空,只回 cur_batch。
    """
    batches = list_batches(db, brand_id, position_lv1, limit=2)
    if not batches:
        return {"cur_batch": "", "prev_batch": "",
                "added": [], "removed": [], "changed": []}
    cur = batches[0]
    cur_jobs = _batch_jobs(db, brand_id, position_lv1, cur)
    if len(batches) < 2:
        # 首次采集,没有可对比的上一批
        return {"cur_batch": cur, "prev_batch": "",
                "added": [], "removed": [], "changed": []}
    prev = batches[1]
    prev_jobs = _batch_jobs(db, brand_id, position_lv1, prev)
    d = _diff_two(cur_jobs, prev_jobs)
    # cur_count/prev_count:两批各自岗位总数,供播报层判断"下架比例是否异常"(防误报)
    return {"cur_batch": cur, "prev_batch": prev,
            "cur_count": len(cur_jobs), "prev_count": len(prev_jobs), **d}


def _batch_time(db: Session, brand_id: str, position_lv1: str,
                batch_id: str) -> str:
    """取某批采集时间；优先批次元数据，旧批次回退岗位明细。"""
    meta = (db.query(CompanySnapshotBatch.collected_at)
            .filter(CompanySnapshotBatch.brand_id == brand_id,
                    CompanySnapshotBatch.position_lv1 == (position_lv1 or ""),
                    CompanySnapshotBatch.batch_id == batch_id).first())
    if meta and meta[0]:
        return meta[0].strftime("%Y-%m-%d %H:%M:%S")
    r = (db.query(CompanyJobSnapshot.collected_at)
         .filter(CompanyJobSnapshot.brand_id == brand_id,
                 CompanyJobSnapshot.position_lv1 == (position_lv1 or ""),
                 CompanyJobSnapshot.batch_id == batch_id).first())
    t = r[0] if r else None
    return t.strftime("%Y-%m-%d %H:%M:%S") if t else ""


def change_history(db: Session, brand_id: str, position_lv1: str = "",
                   limit: int = 50) -> list[dict]:
    """某轨道的【完整变动历史】:遍历所有相邻批次对,从最新往回,
    每一次采集相对它上一次产出一条变动记录,能一条条往回翻。

    返回列表(最新在前),每条:
      {cur_batch, prev_batch, cur_time, prev_time, added[], removed[], changed[]}
    最早那批(首次采集)没有上一批可比,不产生变动条目——它是历史的起点。
    limit 限制对比多少个批次(默认50,防历史过长一次拉太多)。
    """
    batches = list_batches(db, brand_id, position_lv1, limit=limit)
    if len(batches) < 2:
        return []   # 不足两批,还没有可对比的变动
    # batches 已按 batch_id 倒序(最新在前)。相邻两批 (cur=较新, prev=较旧) 逐对比。
    out = []
    for i in range(len(batches) - 1):
        cur, prev = batches[i], batches[i + 1]
        cur_jobs = _batch_jobs(db, brand_id, position_lv1, cur)
        prev_jobs = _batch_jobs(db, brand_id, position_lv1, prev)
        d = _diff_two(cur_jobs, prev_jobs)
        out.append({
            "cur_batch": cur, "prev_batch": prev,
            "cur_time": _batch_time(db, brand_id, position_lv1, cur),
            "prev_time": _batch_time(db, brand_id, position_lv1, prev),
            **d,
        })
    return out


def latest_jobs(db: Session, brand_id: str, position_lv1: str = "") -> list[dict]:
    """某轨道最近一批的全部在招岗位(用于展示当前岗位列表)。"""
    batches = list_batches(db, brand_id, position_lv1, limit=1)
    if not batches:
        return []
    rows = _batch_jobs(db, brand_id, position_lv1, batches[0])
    return [_row_brief(r) for r in rows.values()]


def _row_full(r: CompanyJobSnapshot) -> dict:
    """快照行转成完整 dict(岗位专页展示用,比 _row_brief 全)。
    labels/skills/welfare 库里是逗号分隔字符串,这里拆成数组给前端画标签。"""
    def _split(s):
        return [x for x in (s or "").split(",") if x.strip()]
    return {
        "job_id": r.job_id, "job_name": r.job_name,
        "salary_desc": r.salary_desc, "city_name": r.city_name,
        "area_district": r.area_district, "business_district": r.business_district,
        "experience": r.experience, "degree": r.degree,
        "labels": _split(r.labels), "skills": _split(r.skills),
        "welfare": _split(r.welfare),
        "boss_name": r.boss_name, "boss_title": r.boss_title,
        "collected_at": r.collected_at.strftime("%Y-%m-%d %H:%M:%S")
        if r.collected_at else "",
    }


def jd_available_ids(db: Session, brand_id: str, position_lv1: str = "") -> set[str]:
    """某轨道【有 JD 正文】的 job_id 集合(只查 id,不拉正文文本,轻量)。
    列表接口只需知道"这个岗位点开有没有 JD"来决定是否显示展开提示,正文点开时才单独取。
    """
    rows = (db.query(CompanyJobJD.job_id)
            .filter(CompanyJobJD.brand_id == brand_id,
                    CompanyJobJD.position_lv1 == (position_lv1 or ""),
                    CompanyJobJD.post_description != "")
            .all())
    return {r[0] for r in rows if r[0]}


def job_jd(db: Session, brand_id: str, job_id: str) -> str:
    """取单个岗位的 JD 正文(点击展开时按需调用)。跨该企业所有分类轨道找——
    job_id 在 BOSS 全局唯一,不必带 position_lv1(聚合"全部"视图里岗位也不带轨道信息)。
    只返回真有正文的;没有则空串。"""
    job_id = (job_id or "").strip()
    if not job_id:
        return ""
    rows = (db.query(CompanyJobJD.post_description)
            .filter(CompanyJobJD.brand_id == brand_id,
                    CompanyJobJD.job_id == job_id)
            .all())
    for r in rows:
        if (r[0] or "").strip():
            return r[0]
    return ""


def latest_jobs_full(db: Session, brand_id: str, position_lv1: str = "") -> dict:
    """某轨道最近一批的完整在招岗位 + 批次信息(岗位专页用)。
    返回 {batch_id, collected_at, jobs:[完整字段]}。没采过则 batch_id 空、jobs 空。

    【不再全量回填 JD 正文】:列表只带 has_jd 标记(轻量查有正文的 id 集合),
    正文由前端点开某行时单独调 /job_jd 取,避免一次把整轨道 JD 文本全塞进列表响应。"""
    batches = list_batches(db, brand_id, position_lv1, limit=1)
    if not batches:
        return {"batch_id": "", "collected_at": "", "jobs": []}
    rows = list(_batch_jobs(db, brand_id, position_lv1, batches[0]).values())
    # 零岗位批次没有明细行，采集时间必须从批次元数据取。
    collected_at = _batch_time(db, brand_id, position_lv1, batches[0])
    has_jd = jd_available_ids(db, brand_id, position_lv1)  # 轻量:只查 id 不拉正文
    out = []
    for r in rows:
        j = _row_full(r)
        j["has_jd"] = r.job_id in has_jd   # 前端据此显示"展开看JD",正文点开再取
        out.append(j)
    return {"batch_id": batches[0], "collected_at": collected_at, "jobs": out}


def expired_jobs_full(db: Session, brand_id: str, position_lv1: str = "") -> list[dict]:
    """某轨道【已失效】岗位:历史上采到过、但最新批次里已经没有的岗位(下架/招满)。

    累积口径(不是只看最近两批):遍历该轨道所有历史快照,每个 job_id 取【最后一次
    出现】的那条记录,再排除掉仍在最新批次里的——剩下的就是"曾经有、现在没了"。
    每条的 collected_at = 该岗位最后一次被采到的时间,即"最后见到"。
    没采过或没有失效岗位则返回空。
    """
    batches = list_batches(db, brand_id, position_lv1, limit=1)
    if not batches:
        return []
    latest_rows = db.query(CompanyJobSnapshot.id.label("id"),
        func.row_number().over(partition_by=CompanyJobSnapshot.job_id,
            order_by=[CompanyJobSnapshot.collected_at.desc(), CompanyJobSnapshot.id.desc()]).label("rank")
    ).filter(CompanyJobSnapshot.brand_id == brand_id,
             CompanyJobSnapshot.position_lv1 == (position_lv1 or "")).subquery()
    current = aliased(CompanyJobSnapshot)
    still_live = db.query(current.id).filter(current.brand_id == brand_id,
        current.position_lv1 == (position_lv1 or ""), current.batch_id == batches[0],
        current.job_id == CompanyJobSnapshot.job_id).exists()
    expired = db.query(CompanyJobSnapshot).join(latest_rows,
        latest_rows.c.id == CompanyJobSnapshot.id).filter(latest_rows.c.rank == 1, ~still_live
    ).order_by(CompanyJobSnapshot.collected_at.desc(), CompanyJobSnapshot.id.desc()).all()
    has_jd = jd_available_ids(db, brand_id, position_lv1)  # 已失效岗位也可能有历史JD
    out = []
    for r in expired:
        j = _row_full(r)
        j["has_jd"] = r.job_id in has_jd   # 正文点开再单独取,不在列表里全带
        out.append(j)
    return out


def track_expired_counts(db: Session, brand_id: str) -> dict[str, int]:
    """某企业【各分类轨道当前已失效岗位数】= 全历史出现过的 job_id 减去最新批次仍在的。

    分类下拉切到"已失效"视图时,数字要跟着变成各分类的已失效数(而非在招数)。
    与 expired_jobs_full 同口径,但只算个数不拉明细,供下拉快速展示。
    没有任何快照的轨道不出现在字典里。
    """
    tracks = (db.query(distinct(CompanyJobSnapshot.position_lv1))
              .filter(CompanyJobSnapshot.brand_id == brand_id).all())
    out: dict[str, int] = {}
    for r in tracks:
        pos = r[0] or ""
        batches = list_batches(db, brand_id, pos, limit=1)
        if not batches:
            continue
        cur_ids = set(_batch_jobs(db, brand_id, pos, batches[0]).keys())
        all_ids = {row[0] for row in
                   (db.query(distinct(CompanyJobSnapshot.job_id))
                    .filter(CompanyJobSnapshot.brand_id == brand_id,
                            CompanyJobSnapshot.position_lv1 == pos).all())
                   if row[0]}
        out[pos] = len(all_ids - cur_ids)
    return out


# —— 群播报日志:留痕 + 供前端查历史/重发 ——

def save_broadcast_log(db: Session, title: str, text: str, template: str,
                       target_chats: str, sent_count: int, source: str = "company",
                       source_brand: str = "", source_pos: str = "",
                       source_name: str = "") -> BroadcastLog:
    """记一条播报日志。sent_count>0 视为成功(至少发到一个群)。"""
    row = BroadcastLog(
        title=title or "", text=text or "", template=template or "orange",
        target_chats=target_chats or "", sent_count=int(sent_count or 0),
        ok=1 if sent_count and sent_count > 0 else 0,
        source=source or "company", source_brand=source_brand or "",
        source_pos=source_pos or "", source_name=source_name or "")
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def list_broadcast_logs(db: Session, limit: int = 100) -> list[BroadcastLog]:
    """列播报日志,最新在前。"""
    return (db.query(BroadcastLog)
            .order_by(BroadcastLog.id.desc())
            .limit(limit).all())


def get_broadcast_log(db: Session, log_id: int) -> BroadcastLog | None:
    return db.query(BroadcastLog).filter(BroadcastLog.id == log_id).first()


# —— 整轮汇总播报暂存区(round_summary 模式) ——

def upsert_pending_broadcast(db: Session, brand_id: str, brand_name: str,
                             position_lv1: str, segment: str, n_added: int,
                             n_removed: int, n_changed: int,
                             quiet_minutes: int,
                             segment_detail: str = "", abnormal: bool = False) -> None:
    """登记/更新某企业某分类的待汇总变动,并把该企业的【兜底超时上限】往后推。

    同(企业,分类)已存在则覆盖(本轮重复采只留最新一次)。flush_after 语义已改:不再是
    "静默窗",而是"最晚必须发出去的兜底时刻"(now+quiet_minutes,quiet 现为兜底分钟)。
    正常播报由 due_pending_brands 靠"整轮所有轨道采完"触发;flush_after 只在某轨道任务
    卡死/节点掉线、导致整轮永远差一个轨道时兜底强制发,不让变动永久积压。每有新分类入库
    就把兜底时刻顺延,保证正常情况下不会在整轮采完前被兜底提前打断。
    abnormal=True:标记该分类下架比例异常(需人工复核),flush 时单独拼告警段落,不计入
    正常变动汇总。异常分类也进暂存区(不立即单独发),等整轮采完再一起发,避免中途误报。
    """
    from datetime import timedelta
    now = datetime.now()
    flush_after = now + timedelta(minutes=int(quiet_minutes))
    row = (db.query(PendingBroadcast)
           .filter(PendingBroadcast.brand_id == brand_id,
                   PendingBroadcast.position_lv1 == position_lv1).first())
    if row:
        row.segment = segment or ""
        row.segment_detail = segment_detail or ""
        row.n_added = int(n_added or 0)
        row.n_removed = int(n_removed or 0)
        row.n_changed = int(n_changed or 0)
        row.abnormal = 1 if abnormal else 0
        row.brand_name = brand_name or row.brand_name
    else:
        row = PendingBroadcast(
            brand_id=brand_id, brand_name=brand_name or "",
            position_lv1=position_lv1, segment=segment or "",
            segment_detail=segment_detail or "",
            n_added=int(n_added or 0), n_removed=int(n_removed or 0),
            n_changed=int(n_changed or 0), abnormal=1 if abnormal else 0,
            flush_after=flush_after)
        db.add(row)
    # 把该企业所有待汇总行的 flush_after 统一推后(含刚插入的这行)
    db.flush()
    (db.query(PendingBroadcast)
     .filter(PendingBroadcast.brand_id == brand_id)
     .update({PendingBroadcast.flush_after: flush_after}))
    db.commit()


def brand_all_tracks_done(db: Session, brand_id: str) -> bool:
    """该企业是否已无 active(pending/running)企业任务。
    整轮采完判据:一条任务覆盖所有轨道,所以只查有没有 active 任务就行。"""
    from . import crud
    return not crud.has_active_company_task(db, brand_id)


def due_pending_brands(db: Session) -> list[str]:
    """返回【本轮可汇总播报】的 brand_id 列表,去重。

    触发条件(满足其一即可发):
      1. 正常:该企业有暂存变动 且 名下所有轨道都已采完(brand_all_tracks_done)——
         整轮真正结束才发,不再靠"静默 N 分钟"猜(慢采时会误判提前发)。
      2. 兜底超时:flush_after 已到(now 之后)。防某轨道任务卡死/节点掉线,导致
         "永远差一个轨道没完成"而汇总卡永远发不出去。此时到点也强制发,不丢变动。
    flush_after 语义已从"静默窗"改成"兜底上限"(见 upsert_pending_broadcast)。
    """
    now = datetime.now()
    brand_ids = [r[0] for r in db.query(distinct(PendingBroadcast.brand_id)).all()]
    due = []
    for bid in brand_ids:
        if brand_all_tracks_done(db, bid):
            due.append(bid)
            continue
        # 兜底:到了 flush_after 上限,即便还有轨道没采完也强制发(防卡死)
        row = (db.query(PendingBroadcast)
               .filter(PendingBroadcast.brand_id == bid,
                       PendingBroadcast.flush_after <= now).first())
        if row:
            due.append(bid)
    return due


def take_pending_for_brand(db: Session, brand_id: str) -> list[dict]:
    """取出某企业的全部待汇总行(取完即删,避免重复发送),返回纯 dict 列表。

    按分类 code 稳定排序。先把字段读成 dict 再删行——删除+commit 后 ORM 对象会失效,
    返回 dict 才能安全给上层用。
    """
    rows = (db.query(PendingBroadcast)
            .filter(PendingBroadcast.brand_id == brand_id)
            .order_by(PendingBroadcast.position_lv1.asc()).all())
    data = [{"brand_id": r.brand_id, "brand_name": r.brand_name,
             "position_lv1": r.position_lv1, "segment": r.segment or "",
             "segment_detail": r.segment_detail or "",
             "n_added": r.n_added or 0, "n_removed": r.n_removed or 0,
             "n_changed": r.n_changed or 0,
             "abnormal": bool(r.abnormal or 0)} for r in rows]
    for r in rows:
        db.delete(r)
    db.commit()
    return data
