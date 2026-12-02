"""数据库操作:候选人的 upsert 与查询、用户管理"""
import json
import os
import uuid
from datetime import datetime

from sqlalchemy import case, or_, func
from sqlalchemy.orm import Session, defer

from . import dirty_check
from .config import settings
from .models import (
    Candidate, CandidateHistory, CandidatePersonLink, CollectNode,
    CollectTask, CollectTaskCandidate, LeakCheck, MatchAiCache, Person,
    ResumeInbox, User,
)

# 节点在线判定窗口(秒):最后心跳在此窗口内算在线。
# 【为什么是150】节点采完一条任务后有 45~90s 任务级冷却,冷却期间不轮询也不打心跳,
# 若窗口太小(旧值40)会把正在冷却的健康节点误判离线。150 = 冷却上限90 + 轮询15 + 余量,
# 保证冷却期间不误判(这也是 run_once 离线保护判断的依据,必须和真实节奏对齐)。
NODE_ONLINE_WINDOW = 150
from . import auth, crypto

# 采集更新时,只对这些"关键字段"的变化记录变更历史,避免无关字段刷屏
# active_desc=活跃度(原 apply_status),job_seek_status=求职状态(离职预警真正该看的)
_HISTORY_FIELDS = ("active_desc", "job_seek_status", "expect_position",
                   "expect_salary", "company", "work_years", "city")


# —— 用户 ——

def get_user(db: Session, username: str) -> User | None:
    return db.query(User).filter(User.username == username).first()


def create_user(db: Session, username: str, password: str) -> User:
    user = User(username=username, password_hash=auth.hash_password(password))
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def ensure_default_admin(db: Session):
    """确保存在初始管理员(仅当 user 表为空时创建)。

    账号口令从配置(.env 的 ADMIN_USERNAME/ADMIN_PASSWORD)读,不再硬编码。
    生产务必在 .env 配强口令,避免公网被爆破。
    """
    from .config import settings
    if db.query(User).count() == 0:
        username = (settings.admin_username or "admin").strip()
        password = settings.admin_password
        if not password.strip():
            raise ValueError("Set ADMIN_PASSWORD before creating an administrator")
        create_user(db, username, password)


def authenticate(db: Session, username: str, password: str) -> User | None:
    """校验用户名密码,成功返回 User。

    登录成功时若哈希是老 sha256(或 argon2 参数过时),顺手用新算法重哈希升级,
    实现老密码平滑迁移——用户无感,不需重置密码。
    """
    user = get_user(db, username)
    if user and auth.verify_password(password, user.password_hash):
        if auth.needs_rehash(user.password_hash):
            user.password_hash = auth.hash_password(password)
            db.commit()
        return user
    return None


# candidate 表的合法列名集合(从模型取),入库时据此过滤多余键,避免 Candidate(**it)
# 因节点推来的额外字段(模型没有的列)报 TypeError。
_CANDIDATE_COLUMNS = {c.name for c in Candidate.__table__.columns}


def _extract_job_seek_status(detail_json) -> str | None:
    """从 detail_json(字符串或已解析 dict)里取求职状态 apply_status。

    parse_detail 把 geek/info 的 applyStatusContent 存进 detail.apply_status。
    没抓详情/解析失败/无该字段 → 返回 None。"""
    if not detail_json:
        return None
    try:
        d = detail_json if isinstance(detail_json, dict) else json.loads(detail_json)
    except (json.JSONDecodeError, TypeError):
        return None
    v = d.get("apply_status") if isinstance(d, dict) else None
    return v or None


def upsert_candidates(db: Session, items: list[dict]) -> tuple[int, int, list[dict]]:
    """按 geek_id 去重写入。返回 (实际入库数, 丢弃的脏数据数, 入库人 [{geek_id,name}])。

    - 【脏数据丢弃】搜索词在正文里找不到整体(见 dirty_check)→ 不入库,只计丢弃数。
      节点侧采集时已滤过一道,这里是后端兜底(直接采集/旧节点仍可能推脏数据来)。
    - 新增:净数据直接插入。
    - 已存在:逐字段比对,只更新真正变化的字段;关键字段(_HISTORY_FIELDS)变化各记一条历史。
    - 完全没变的老记录:整条略过,不刷 updated_at、不计数(但仍算本任务采到,进第三个返回值)。
    - 第三个返回值 kept:本批真正入库(净)的人,供 ingest 建任务-候选人关联(脏的不进)。
    """
    count = 0
    dirty = 0
    kept: list[dict] = []             # 真正入库(新增或已存在)的 {geek_id, name},供建任务关联
    for it in items:
        # 入库前判脏:搜索词 vs 候选人正文。【脏数据丢弃不入库】。
        # 节点侧已在采集时滤过一道(边采边判、脏不入 collected),这里是后端兜底——
        # 直接采集(collect.py)或旧节点仍可能推脏数据来,一律拦下不入库,只计丢弃数。
        if dirty_check.is_suspect_dirty(it, it.get("keyword", "")):
            dirty += 1
            continue
        it = dict(it)                 # 不改调用方传入的原 dict
        # 兼容旧版节点:列表活跃度键 apply_status 已改名 active_desc。旧 exe 仍推
        # apply_status,这里映射过去,避免 Candidate(**it) 因未知列名 apply_status 报错
        # 导致整批入库失败(改名过渡期必须容错)。
        if "apply_status" in it:
            it.setdefault("active_desc", it.pop("apply_status"))
        # 求职状态提列:节点推来的 detail_json 里有 apply_status(applyStatusContent),
        # 提到 job_seek_status 列,列表可直接筛/展示(列表接口本身没这个字段)。
        it["job_seek_status"] = _extract_job_seek_status(it.get("detail_json"))
        # 丢弃模型没有的多余键,防止 Candidate(**it) 因未知字段报错(健壮性兜底)。
        it = {k: v for k, v in it.items() if k in _CANDIDATE_COLUMNS}
        # seen_count 由后端维护,不接受节点上报(节点不知道当前累计值):新人插 0,
        # 老人每次任务再见到 +1。剔掉节点可能带来的 seen_count,避免被覆盖。
        it.pop("seen_count", None)
        # 净数据(通过判脏)——不论新增还是已存在,都算"这条任务采到了这个人",记入 kept
        # 供建任务-候选人关联(脏数据已在上面 continue 掉,不会进关联)。
        kept.append({"geek_id": it["geek_id"], "name": it.get("name")})
        existing = db.query(Candidate).filter(Candidate.geek_id == it["geek_id"]).first()
        if existing:
            # 每次任务再见到这个人,见到次数 +1(取样节流依据)。这是内部计数,不算
            # "内容变化",不计入 count、不刷 updated_at 的语义(单独设值即可)。
            existing.seen_count = (existing.seen_count or 0) + 1
            changed = False
            for k, v in it.items():
                old = getattr(existing, k)
                if old != v:                     # 只更新值确实变了的字段
                    # 关键字段的变化留一条历史(在改值之前记 old->new)
                    if k in _HISTORY_FIELDS:
                        db.add(CandidateHistory(
                            geek_id=existing.geek_id, field=k,
                            old_value="" if old is None else str(old),
                            new_value="" if v is None else str(v),
                        ))
                    setattr(existing, k, v)
                    changed = True
            if changed:                          # 有变化才计数,否则整条略过
                count += 1
        else:
            # 新人:首次采到,seen_count=0(ORM default)。显式写 0 更直观。
            it["seen_count"] = 0
            db.add(Candidate(**it))
            count += 1
    db.commit()
    return count, dirty, kept


# 取样节流周期:每 4 次见到才复取一次详情(第5/9/13…次)。见 models.seen_count。
_SEEN_SAMPLE_CYCLE = 4


def list_known_geek_ids(db: Session, keyword: str | None = None) -> list[str]:
    """返回库里已存在的 geek_id 列表,供节点采集前拉一次做【跨任务去重】。

    keyword 给了就只返回该关键词下已采的(同词反复采才是"同一批人"的场景);
    不给则返回全库(更严格的去重,但集合可能很大)。节点缓存成 set,采集时看到已存在
    的 id 直接跳过、不判脏不计数——解决"同筛选反复采出同一批人"。
    """
    q = db.query(Candidate.geek_id)
    if keyword:
        q = q.filter(Candidate.keyword == keyword)
    return [r[0] for r in q.all()]


def plan_detail_targets(db: Session, geek_ids: list[str]) -> tuple[list[str], int]:
    """详情规划:给定本任务列表抓到的 geek_id,返回 (该跳过的老人 id 列表, 该点人数)。

    取样规则(用户定,见 models.seen_count):
      - 新人(库里没有)          → 点(取详情)
      - 库里有但没详情           → 点(补详情)
      - 库里有且已有详情:看这次将成为第几次见到 = seen_count+1
          * (seen_count+1) % 4 == 0(第5/9/13…次)→ 点(周期性复取,刷新时效)
          * 其余                                    → 跳过(省点击,护账号)
    只读查询,不改库(seen_count 的 +1 在采集完 upsert 时才落)。"""
    if not geek_ids:
        return [], 0
    rows = db.query(Candidate.geek_id, Candidate.seen_count, Candidate.detail_json) \
             .filter(Candidate.geek_id.in_(geek_ids)).all()
    known = {r[0]: (r[1], r[2]) for r in rows}
    skip: list[str] = []
    take = 0
    for gid in geek_ids:
        if gid not in known:
            take += 1                       # 新人:点
            continue
        seen, detail = known[gid]
        has_detail = bool(detail and str(detail).strip())
        if not has_detail:
            take += 1                       # 无详情:补点
            continue
        # 已有详情:按周期决定这次复不复取。seen 为空按 1 算(存量默认)。
        next_seen = (seen or 1) + 1
        if next_seen % _SEEN_SAMPLE_CYCLE == 0:
            take += 1                       # 到复取点:点
        else:
            skip.append(gid)                # 没到复取点:跳过
    return skip, take


def link_task_candidates(db: Session, task_id: int, items: list[dict]) -> int:
    """把本批采到的候选人登记到"任务-候选人"关联表(留痕这条任务采了谁)。

    - 同任务同 geek_id 已登记则跳过(靠唯一约束幂等,翻页重叠/重复推送不重复)。
    返回本次新登记的人数。task_id 缺失或 items 为空直接返回 0。
    """
    if not task_id or not items:
        return 0
    ids = [it["geek_id"] for it in items if it.get("geek_id")]
    if not ids:
        return 0
    # 本任务已登记过的 geek_id,避免重复插入
    exist_rows = db.query(CollectTaskCandidate.geek_id).filter(
        CollectTaskCandidate.task_id == task_id).all()
    already = {r[0] for r in exist_rows}
    n = 0
    for it in items:
        gid = it.get("geek_id")
        if not gid or gid in already:
            continue
        db.add(CollectTaskCandidate(
            task_id=task_id, geek_id=gid, name=it.get("name")))
        already.add(gid)
        n += 1
    db.commit()
    return n


def list_task_candidates(db: Session, task_id: int) -> list[dict]:
    """列出某条任务采到的候选人(任务详情弹窗用)。

    以关联表为准(任务采了谁),左连 candidate 补当前的期望职位/城市/活跃度。
    候选人可能已从库里删除:那种情况仍保留关联行(geek_id+快照 name),in_lib=False。
    """
    links = db.query(CollectTaskCandidate).filter(
        CollectTaskCandidate.task_id == task_id
    ).order_by(CollectTaskCandidate.id.asc()).all()
    if not links:
        return []
    gids = [ln.geek_id for ln in links]
    cand_rows = db.query(Candidate).filter(Candidate.geek_id.in_(gids)).all()
    cand_map = {c.geek_id: c for c in cand_rows}
    out = []
    for ln in links:
        c = cand_map.get(ln.geek_id)
        out.append({
            "geek_id": ln.geek_id,
            # 优先用库里现有姓名,没有(已删)则回退关联表快照
            "name": (c.name if c else None) or ln.name,
            "expect_position": c.expect_position if c else None,
            "city": c.city if c else None,
            "active_desc": c.active_desc if c else None,
            "in_lib": c is not None,
        })
    return out


def list_candidates(
    db: Session,
    keyword: str | None = None,
    degree: str | None = None,
    city: str | None = None,
    q: str | None = None,
    page: int = 1,
    size: int = 20,
    geek_id: str | None = None,
    linked: bool | None = None,
    has_detail: bool | None = None,
):
    """分页查询候选人,支持按关键词/学历/城市过滤,q 做姓名/职位/公司模糊搜索。

    linked: None 不限;True 仅已绑定简历库;False 仅未绑定。用 link 表子查询判断。
    has_detail: None 不限;True 仅有抓取详情(detail_json 非空);False 仅无详情。
    geek_id: 精确定位单条(关联跳转用),给了就只按它过滤。
    (脏数据已改为丢弃不入库,库里都是净数据,不再有脏数据筛选。)
    """
    query = db.query(Candidate)
    if geek_id:                       # 精确定位:关联跳转过来直接拉这一条
        query = query.filter(Candidate.geek_id == geek_id)
    if keyword:
        query = query.filter(Candidate.keyword == keyword)
    if degree:
        query = query.filter(Candidate.degree.like(f"%{degree}%"))
    if city:
        query = query.filter(Candidate.city.like(f"%{city}%"))
    if linked is not None:
        # 已绑定简历库的 geek_id 子查询(link 表);in_ 为已绑,not in_ 为未绑
        lsub = db.query(CandidatePersonLink.geek_id)
        query = query.filter(Candidate.geek_id.in_(lsub) if linked
                             else Candidate.geek_id.notin_(lsub))
    if has_detail is not None:
        # 有无抓取详情:detail_json 非空(且非空串)为有。无详情含 NULL 和空串两种。
        if has_detail:
            query = query.filter(Candidate.detail_json.isnot(None),
                                 Candidate.detail_json != "")
        else:
            query = query.filter(or_(Candidate.detail_json.is_(None),
                                     Candidate.detail_json == ""))
    if q:
        like = f"%{q}%"
        query = query.filter(
            or_(
                Candidate.name.like(like),
                Candidate.expect_position.like(like),
                Candidate.company.like(like),
                Candidate.school.like(like),
            )
        )
    total = query.with_entities(func.count(Candidate.id)).scalar()
    items = (
        query.options(defer(Candidate.raw_json)).order_by(Candidate.updated_at.desc())
        .offset((page - 1) * size)
        .limit(size)
        .all()
    )
    return total, items


def _purge_candidate_rows(db: Session, geek_ids: list[str]) -> None:
    """删候选人时连带清掉按 geek_id 关联的附属数据,不留孤儿:
    变更历史(candidate_history)、任务-候选人留痕(collect_task_candidate)、
    简历库关联(candidate_person_link)。分表 delete,geek_ids 为空直接返回。
    """
    if not geek_ids:
        return
    for model in (CandidateHistory, CollectTaskCandidate, CandidatePersonLink,
                  LeakCheck, MatchAiCache):
        (db.query(model)
         .filter(model.geek_id.in_(geek_ids))
         .delete(synchronize_session=False))


def delete_candidates_without_detail(db: Session) -> int:
    """批量删除"没有抓取详情"的候选人(detail_json 为 NULL 或空串)。

    连带清理其 geek_id 关联的历史/留痕/绑定,避免孤儿数据。返回删除条数。
    用途:详情才是有价值的深度数据,只有列表摘要的记录可一键清掉减噪。
    """
    rows = (db.query(Candidate)
            .filter(or_(Candidate.detail_json.is_(None),
                        Candidate.detail_json == ""))
            .all())
    if not rows:
        return 0
    geek_ids = [r.geek_id for r in rows]
    _purge_candidate_rows(db, geek_ids)
    n = (db.query(Candidate)
         .filter(Candidate.id.in_([r.id for r in rows]))
         .delete(synchronize_session=False))
    db.commit()
    return int(n or 0)


# —— 变更历史 ——

def list_candidate_history(db: Session, geek_id: str) -> list[CandidateHistory]:
    """取某候选人的变更历史,按时间倒序(最近的在前)。"""
    return (
        db.query(CandidateHistory)
        .filter(CandidateHistory.geek_id == geek_id)
        .order_by(CandidateHistory.changed_at.desc())
        .all()
    )


# —— 简历库人员 ——

def upsert_persons(db: Session, items: list[dict]) -> dict:
    """按 open_id 去重写入飞书人员,并判定在职/离职。返回 {synced, left, back}。

    在职/离职判定(全量差集):items 是这次飞书通讯录拉到的【全量】在职人员。
    - 拉到的(open_id 在 items 里):标 active,清 left_at(离职后又回来的一并复原)。
    - 库里 source=feishu 但这次没拉到:说明已从通讯录移除 = 离职,标 left 记时间。
      只判定 feishu 来源——手动添加的人(source!=feishu)没有对应飞书记录,不参与。
    安全阀:items 为空绝不执行差集(否则一次同步失败/权限丢失会把全员误标离职)。
    合规:离职只作客观展示,不触发任何自动处置(见合规红线)。
    """
    if not items:
        return {"synced": 0, "left": 0, "back": 0}
    now = datetime.now()
    live_ids = {it["open_id"] for it in items if it.get("open_id")}
    synced = back = 0
    for it in items:
        # 敏感字段入库前加密,并同步算手机号盲索引(供精确搜)
        row = dict(it)
        row["mobile_bidx"] = crypto.blind_index(row.get("mobile"))
        row["mobile"] = crypto.encrypt(row.get("mobile"))
        row["email"] = crypto.encrypt(row.get("email"))
        existing = db.query(Person).filter(Person.open_id == it["open_id"]).first()
        if existing:
            # 只更新通讯录字段,简历相关字段保持不动
            for k in ("name", "mobile", "mobile_bidx", "email", "department", "avatar"):
                if k in row:
                    setattr(existing, k, row[k])
            # 拉到=在职;若之前被判离职,现在恢复(离职→在职,清离职时间)
            if existing.employment_status == "left":
                back += 1
            existing.employment_status = "active"
            existing.left_at = None
        else:
            row["employment_status"] = "active"
            db.add(Person(**row))
        synced += 1
    # 差集:库里 feishu 来源、还没被标离职、且这次没拉到的 → 判离职
    stale = (db.query(Person)
             .filter(Person.source == "feishu",
                     Person.employment_status != "left",
                     Person.open_id.notin_(live_ids))
             .all())
    left = 0
    for p in stale:
        p.employment_status = "left"
        p.left_at = now
        left += 1
    db.commit()
    return {"synced": synced, "left": left, "back": back}


def list_persons_missing_real_name(db: Session) -> list[Person]:
    """取飞书来源、库里还没有法定姓名的人(增量补真名用)。

    只挑 source=feishu(手动添加的人没有对应飞书人事记录)且 real_name 为空的。
    """
    return (
        db.query(Person)
        .filter(Person.source == "feishu")
        .filter(or_(Person.real_name.is_(None), Person.real_name == ""))
        .all()
    )


def update_real_names(db: Session, name_map: dict[str, str]) -> int:
    """按 {open_id: real_name} 批量回填法定姓名(加密存储+盲索引),返回实际更新条数。"""
    if not name_map:
        return 0
    count = 0
    for oid, real_name in name_map.items():
        if not real_name:
            continue
        person = db.query(Person).filter(Person.open_id == oid).first()
        if not person:
            continue
        bidx = crypto.blind_index(real_name)
        # 用盲索引比对是否已是同一真名(避免拿密文和明文直接比)
        if person.real_name_bidx == bidx:
            continue
        person.real_name = crypto.encrypt(real_name)
        person.real_name_bidx = bidx
        count += 1
    db.commit()
    return count


def list_persons(db: Session, q: str | None = None, page: int = 1, size: int = 20,
                 person_id: int | None = None, linked: bool | None = None,
                 emp: str | None = None):
    """分页查询人员。

    - 花名(name)、部门(department):未加密,仍支持模糊搜(LIKE)。
    - 真名、手机号:已加密,只能整串精确搜——把输入算成盲索引做等值匹配。
    三者取并集:输入既可能是花名片段,也可能是完整真名/完整手机号。
    person_id: 精确定位单条(关联跳转用),给了就只按它过滤。
    linked: None 不限;True 仅已绑定采集候选人;False 仅未绑定。用 link 表 person_id 子查询判断。
    emp: 在职状态筛选,'active'/'left';None 不限。
    """
    query = db.query(Person)
    if person_id:                     # 精确定位:关联跳转过来直接拉这一条
        query = query.filter(Person.id == person_id)
    if linked is not None:
        # 已绑定采集候选人的 person_id 子查询(link 表);in_ 为已绑,not in_ 为未绑
        lsub = db.query(CandidatePersonLink.person_id)
        query = query.filter(Person.id.in_(lsub) if linked
                             else Person.id.notin_(lsub))
    if emp in ("active", "left"):
        query = query.filter(Person.employment_status == emp)
    if q:
        q = q.strip()
        like = f"%{q}%"
        # 完整值的盲索引(输入完整手机号/完整真名时命中)
        q_bidx = crypto.blind_index(q)
        query = query.filter(
            or_(
                Person.name.like(like),
                Person.department.like(like),
                Person.mobile_bidx == q_bidx,
                Person.real_name_bidx == q_bidx,
            )
        )
    total = query.with_entities(func.count(Person.id)).scalar()
    # 排序:上传过简历(resume_file 非空)的排前面,组内再按更新时间倒序。
    # case 里 0 排在 1 前面,所以有简历给 0、无简历给 1。
    has_resume = case(
        (or_(Person.resume_file.is_(None), Person.resume_file == ""), 1),
        else_=0,
    )
    items = (
        query.options(defer(Person.resume_text), defer(Person.resume_text_layer),
                      defer(Person.resume_text_rapid), defer(Person.resume_text_paddle),
                      defer(Person.resume_summary))
        .order_by(has_resume.asc(), Person.updated_at.desc())
        .offset((page - 1) * size)
        .limit(size)
        .all()
    )
    return total, items


def list_person_ids_filtered(db: Session, q: str | None = None,
                             linked: bool | None = None,
                             emp: str | None = None) -> list[int]:
    """按与 list_persons 相同的筛选条件返回全部命中的 person_id(不分页),供"跨页全选"用。

    只取 id、不排序不分页,轻量。筛选逻辑必须与 list_persons 保持一致,否则全选会错位。
    """
    query = db.query(Person.id)
    if linked is not None:
        lsub = db.query(CandidatePersonLink.person_id)
        query = query.filter(Person.id.in_(lsub) if linked
                             else Person.id.notin_(lsub))
    if emp in ("active", "left"):
        query = query.filter(Person.employment_status == emp)
    if q:
        q = q.strip()
        like = f"%{q}%"
        q_bidx = crypto.blind_index(q)
        query = query.filter(
            or_(
                Person.name.like(like),
                Person.department.like(like),
                Person.mobile_bidx == q_bidx,
                Person.real_name_bidx == q_bidx,
            )
        )
    return [r[0] for r in query.all()]


def get_person(db: Session, person_id: int) -> Person | None:
    return db.query(Person).filter(Person.id == person_id).first()


class PersonDisabledError(Exception):
    """对已禁用人员做被禁止的操作(识别/归纳入队等)时抛出。

    这是数据层的硬闸门:禁用=杜绝一切处理。任何代码路径想把禁用的人拉进 OCR 识别
    队列或 AI 归纳队列,都会在 crud 咽喉处撞上这个异常,绕不过去。接口层据此:
    单点操作转成友好提示,批量操作把这个人计为 skipped 跳过。"""
    def __init__(self, person_id: int = 0):
        self.person_id = person_id
        super().__init__(f"人员 {person_id} 已禁用,不参与任何处理")


def is_person_disabled(person: Person | None) -> bool:
    """判断人员是否被禁用(容错:None 视为不可用)。"""
    return bool(person and person.disabled)


def set_person_disabled(db: Session, person: Person, disabled: bool) -> Person:
    """启用/禁用人员。禁用后杜绝一切处理:不参与匹配/精判,也不能入识别/归纳队列。"""
    person.disabled = 1 if disabled else 0
    db.commit()
    db.refresh(person)
    return person


def set_resume_status(db: Session, person: Person, status: str):
    """改简历识别状态；开始新一轮 OCR 时同步使旧归纳失效。

    数据层硬闸门:把人置为 queued(=下发 OCR 识别任务)时,禁用的人一律拦下抛
    PersonDisabledError。这样无论从单点/重识别/批量/全部识别哪个入口来,禁用的人
    都进不了识别队列。其它状态流转(failed/ok/uploaded 回滚等)不拦,不影响清理逻辑。"""
    if status == "queued" and is_person_disabled(person):
        raise PersonDisabledError(person.id)
    person.resume_status = status
    if status == "queued":
        person.resume_summary = ""
        person.resume_summary_status = "none"
    db.commit()
    db.refresh(person)
    return person


def list_person_ids_by_resume_status(db: Session, statuses: list[str]) -> list[int]:
    """按识别状态取 person_id 列表,供进程重启后恢复队列。按 id 升序保序。"""
    rows = (
        db.query(Person.id)
        .filter(Person.resume_status.in_(statuses))
        .order_by(Person.id.asc())
        .all()
    )
    return [r[0] for r in rows]


def list_person_ids_need_ocr(db: Session) -> list[int]:
    """全库"待识别/识别失败且有简历文件"的 person_id:供「全部识别」一次性入队。

    已识别成功(ok)、已在队列(queued/pending)的不含在内,不重复下发。按 id 升序。
    """
    rows = (db.query(Person.id)
            .filter(Person.resume_status.in_(["uploaded", "failed"]),
                    Person.resume_file != "", Person.resume_file.isnot(None),
                    Person.disabled == 0)
            .order_by(Person.id.asc()).all())
    return [r[0] for r in rows]


def list_person_ids_need_summary(db: Session) -> list[int]:
    """Enabled people with a PDF and no completed or pending AI summary."""
    rows = (db.query(Person.id)
            .filter(Person.resume_file.isnot(None), Person.resume_file != "",
                    or_(Person.resume_summary_status.is_(None),
                        Person.resume_summary_status.notin_(["ok", "pending"])),
                    Person.disabled == 0)
            .order_by(Person.id.asc()).all())
    return [row[0] for row in rows]


def mark_resume_uploaded(db: Session, person: Person, filename: str):
    """上传只落盘,置"待识别"；新文件会同时清空旧识别与旧归纳。"""
    person.resume_file = filename
    person.resume_status = "uploaded"
    person.resume_text = ""
    person.resume_text_layer = ""
    person.resume_text_rapid = ""
    person.resume_text_paddle = ""
    person.resume_summary = ""
    person.resume_summary_status = "none"
    db.commit()
    db.refresh(person)
    return person


def mark_resume_pending(db: Session, person: Person, filename: str):
    """上传落盘后立即置为"识别中",OCR 放后台跑。清空旧识别结果。"""
    person.resume_file = filename
    person.resume_status = "pending"
    person.resume_text = ""
    person.resume_text_layer = ""
    person.resume_text_rapid = ""
    person.resume_text_paddle = ""
    person.resume_summary = ""
    person.resume_summary_status = "none"
    db.commit()
    db.refresh(person)
    return person


def set_person_resume(db: Session, person: Person, result: dict, status: str):
    """后台 OCR 完成后写回三路分开结果 + 合并文本与状态。

    result = {"layer","rapid","paddle","merged","flag"}(来自 ocr.extract_pdf_text)。
    flag=识别质量提示(截断/缩放),识别成功才有意义;失败/重识别清空旧提示。
    """
    person.resume_text = result.get("merged", "")
    person.resume_text_layer = result.get("layer", "")
    person.resume_text_rapid = result.get("rapid", "")
    person.resume_text_paddle = result.get("paddle", "")
    person.resume_status = status
    person.resume_flag = (result.get("flag", "") or "") if status == "ok" else ""
    db.commit()
    db.refresh(person)
    return person


def mark_summary_pending(db: Session, person: Person):
    """触发 AI 归纳前置为"归纳中",清空旧归纳结果。

    数据层硬闸门:归纳入队必经此函数,禁用的人一律拦下抛 PersonDisabledError。
    单点/批量/全部归纳所有入口都绕不过去。"""
    if is_person_disabled(person):
        raise PersonDisabledError(person.id)
    person.resume_summary_status = "pending"
    person.resume_summary = ""
    db.commit()
    db.refresh(person)
    return person


def list_person_ids_by_summary_status(db: Session, statuses: list[str]) -> list[int]:
    """按归纳状态取 person_id 列表,供进程重启后恢复归纳队列。按 id 升序保序。"""
    rows = (
        db.query(Person.id)
        .filter(Person.resume_summary_status.in_(statuses))
        .order_by(Person.id.asc())
        .all()
    )
    return [r[0] for r in rows]


def set_person_summary(db: Session, person: Person, summary_json: str, status: str):
    """后台归纳完成后写回 JSON 结果与状态(summary_json 为 dict 序列化后的字符串)。"""
    person.resume_summary = summary_json
    person.resume_summary_status = status
    db.commit()
    db.refresh(person)
    return person


def reset_all_resume_summaries(db: Session) -> int:
    """清除全库所有归纳结果；已识别人员统一退回“已识别待归纳”。

    不碰 OCR 文字/文件/识别状态。非已识别人员若残留旧归纳也一并删除，避免换 PDF 后
    继续参与匹配。单条 UPDATE + 单次 commit，避免逐人提交时只清一半。
    """
    has_summary = (Person.resume_summary.isnot(None) & (Person.resume_summary != ""))
    changed = (db.query(Person)
               .filter(or_(
                   Person.resume_summary_status.in_(["ok", "pending", "failed"]),
                   has_summary,
               ))
               .update({
                   Person.resume_summary: "",
                   Person.resume_summary_status: "none",
               }, synchronize_session=False))
    db.commit()
    return int(changed or 0)


def get_person_by_name(db: Session, name: str) -> Person | None:
    """按花名(明文 name)精确查人。花名唯一校验用:手动添加前查是否已存在。
    花名不脱敏、明文存,可直接比对。"""
    return db.query(Person).filter(Person.name == name).first()


def create_person(db: Session, name: str, real_name: str = "",
                  mobile: str = "", email: str = "") -> Person:
    """手动新增人员(飞书之外的人,如外部候选人)。

    name=花名(明文展示),real_name=真实姓名(加密存储+盲索引,和飞书补真名同口径)。
    伪 open_id 用 manual_ 前缀,与飞书的 ou_ 前缀不冲突,飞书同步只按真实
    open_id upsert,永远不会碰到手动添加的人(只加不删)。source=manual 标记来源。
    """
    # 手动录入的真名/手机号/邮箱同样加密入库;真名和手机号算盲索引供精确搜
    person = Person(
        open_id=f"manual_{uuid.uuid4().hex}",
        name=name,
        real_name=crypto.encrypt(real_name or ""),
        real_name_bidx=crypto.blind_index(real_name or ""),
        mobile=crypto.encrypt(mobile or ""),
        mobile_bidx=crypto.blind_index(mobile or ""),
        email=crypto.encrypt(email or ""),
        source="manual",
        resume_status="none",
    )
    db.add(person)
    db.commit()
    db.refresh(person)
    return person


def delete_person(db: Session, person: Person):
    """删除人员(飞书同步的人删了下次同步会回来;手动加的人删了就没了)。"""
    for model in (CandidatePersonLink, LeakCheck, MatchAiCache):
        (db.query(model)
         .filter(model.person_id == person.id)
         .delete(synchronize_session=False))
    db.delete(person)
    db.commit()


# —— 简历暂存区(ResumeInbox) ——

def create_inbox(db: Session, orig_filename: str, stored_file: str,
                 guess_name: str, candidate_ids: list[int], status: str,
                 file_hash: str = "") -> ResumeInbox:
    """新建一条暂存记录。candidate_ids 存 JSON 数组字符串。file_hash 供内容去重。"""
    item = ResumeInbox(
        orig_filename=orig_filename,
        stored_file=stored_file,
        file_hash=file_hash or "",
        guess_name=guess_name or "",
        candidate_ids=json.dumps(candidate_ids or []),
        match_status=status,
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    return item


def set_inbox_match(db: Session, item: ResumeInbox,
                    candidate_ids: list[int], status: str):
    """更新一条暂存记录的候选人员与匹配状态(重新匹配用)。不提交,由调用方统一 commit。"""
    item.candidate_ids = json.dumps(candidate_ids or [])
    item.match_status = status


def rematch_unbound_inbox(db: Session) -> dict:
    """拿最新人员库,对所有未绑定暂存记录重新匹配一遍(人员更新后老结果会过期)。

    匹配只认 AI 抠出的 guess_name 跟飞书真名精确等值(见 resume_match)。这里复用存好的
    guess_name 重跑,不重新读文件、不动绑定。返回 {rematched, newly_matched} 统计:
    rematched=状态有变化的条数, newly_matched=从"未匹配"变成有候选的条数。
    """
    from . import resume_match
    rows = (db.query(ResumeInbox)
            .filter(ResumeInbox.match_status != "bound").all())
    rematched = newly_matched = 0
    for r in rows:
        old_status = r.match_status or "none"
        cand_ids = resume_match.match_persons(db, r.orig_filename or "", r.guess_name or "")
        new_status = resume_match.match_status(cand_ids)
        # 候选集合或状态任一变化都算重匹配过
        if new_status != old_status or set(cand_ids) != set(inbox_candidate_ids(r)):
            set_inbox_match(db, r, cand_ids, new_status)
            rematched += 1
            if old_status == "none" and new_status != "none":
                newly_matched += 1
    if rematched:
        db.commit()
    return {"rematched": rematched, "newly_matched": newly_matched}


def get_inbox_by_hash(db: Session, file_hash: str) -> ResumeInbox | None:
    """按文件内容 hash 找已存在的暂存记录(去重用)。空 hash 不查。"""
    if not file_hash:
        return None
    return (db.query(ResumeInbox)
            .filter(ResumeInbox.file_hash == file_hash)
            .order_by(ResumeInbox.id.asc()).first())


def cleanup_missing_inbox(db: Session, inbox_dir: str) -> int:
    """清理"文件已丢失"的未绑定暂存记录:磁盘上 stored_file 不存在的 DB 记录删掉。

    只删【未绑定】的(match_status != 'bound');已绑定的简历已转正落到正式目录,
    暂存副本本就会被删,不能据此误删记录。返回清理条数。
    """
    rows = (db.query(ResumeInbox)
            .filter(ResumeInbox.match_status != "bound").all())
    removed = 0
    for r in rows:
        path = os.path.join(inbox_dir, r.stored_file)
        if not os.path.exists(path):
            db.delete(r)
            removed += 1
    if removed:
        db.commit()
    return removed


def delete_resolved_duplicate_inbox(db: Session, inbox_dir: str) -> int:
    """批量删除"候选人已有简历"的未绑定暂存记录(之前已绑过、这次重复传的多余件)。

    判定:未绑定 + 有匹配候选 + 候选人【全都】已有简历。这类再绑也是覆盖旧简历,没意义,清掉。
    只动"候选全有简历"的;无候选、或候选里还有人没简历的(可能真要绑)一律不删。
    返回删除条数。
    """
    rows = (db.query(ResumeInbox)
            .filter(ResumeInbox.match_status != "bound").all())
    removed = 0
    for r in rows:
        cand_ids = inbox_candidate_ids(r)
        if not cand_ids:
            continue   # 无候选:可能是文件名没抠到人,留着人工处理
        persons = [p for p in (get_person(db, pid) for pid in cand_ids) if p]
        if not persons:
            continue
        # 候选人全都已有简历 → 这份是重复件,删记录+磁盘文件
        if all(p.resume_file for p in persons):
            path = os.path.join(inbox_dir, r.stored_file)
            db.delete(r)
            try:
                os.remove(path)
            except OSError:
                pass
            removed += 1
    if removed:
        db.commit()
    return removed


def list_inbox(db: Session, only_unbound: bool = False) -> list[ResumeInbox]:
    """列出暂存记录,新的在前。only_unbound=True 时只看未绑定的。"""
    q = db.query(ResumeInbox)
    if only_unbound:
        q = q.filter(ResumeInbox.match_status != "bound")
    return q.order_by(ResumeInbox.created_at.desc()).all()


def get_inbox(db: Session, inbox_id: int) -> ResumeInbox | None:
    return db.query(ResumeInbox).filter(ResumeInbox.id == inbox_id).first()


def delete_inbox(db: Session, item: ResumeInbox):
    db.delete(item)
    db.commit()


def mark_inbox_bound(db: Session, item: ResumeInbox, person_id: int):
    """标记暂存记录已绑定到某人。"""
    item.match_status = "bound"
    item.bound_person_id = person_id
    db.commit()
    db.refresh(item)
    return item


def inbox_candidate_ids(item: ResumeInbox) -> list[int]:
    """解析暂存记录里的候选 person_id 列表(JSON 数组)。"""
    try:
        v = json.loads(item.candidate_ids or "[]")
        return [int(x) for x in v] if isinstance(v, list) else []
    except Exception:
        return []


# —— 采集遥控任务 ——

def create_collect_task(db: Session, keyword: str, params: dict,
                        mode: str = "search", target_node: str = "") -> CollectTask:
    """网页下发一条采集任务(pending)。params 存 JSON 字符串。

    mode:search=招聘候选人采集;company=企业岗位监控(brand_id/position_lv1 在 params)。
    target_node:指定派给哪个节点(空=任意有能力的节点都能领)。
    """
    if settings.collector_embedded_browser:
        role = {"company": "company", "ocr": "ocr"}.get(mode, "recruit")
        target_node = "desktop-" + role
    task = CollectTask(
        mode=mode or "search",
        keyword=keyword or "",
        params=json.dumps(params, ensure_ascii=False),
        status="pending",
        target_node=target_node or "",
    )
    db.add(task)
    db.commit()
    db.refresh(task)
    return task


# ============ 多节点管理:心跳 + 节点列表 ============

def _gen_unique_node_id(db: Session, hostname: str = "") -> str:
    """云端为新节点生成唯一 id:主机名前缀 + 随机短码,查库确保不撞。

    节点首次连接(本地无 id)时由云端下发,节点落盘复用。这样保证全局唯一,
    且下载的分发包里不带 id(所有人下同一个干净包)。
    """
    import uuid
    base = "".join(c for c in (hostname or "node") if c.isalnum())[:16] or "node"
    for _ in range(20):
        cand = f"{base}-{uuid.uuid4().hex[:6]}"
        if not db.query(CollectNode).filter(CollectNode.node_id == cand).first():
            return cand
    # 极端情况下(连撞 20 次)用全 uuid 兜底,几乎不可能走到
    return f"node-{uuid.uuid4().hex}"


def heartbeat_node(db: Session, node_id: str, hostname: str = "",
                   caps: str = "recruit") -> CollectNode:
    """节点心跳 upsert:存在则刷新 last_seen/caps/hostname,不存在则建。

    node_id 为空 = 节点首次连接、还没拿到 id:云端生成唯一 id 建节点并返回,
    节点据 node.node_id 落盘复用(见 collector/crawler/node_state.py)。
    """
    if not node_id:
        node_id = _gen_unique_node_id(db, hostname)
    node = db.query(CollectNode).filter(CollectNode.node_id == node_id).first()
    if node:
        node.last_seen = datetime.now()
        if hostname:
            node.hostname = hostname
        if caps:
            node.caps = caps
    else:
        node = CollectNode(node_id=node_id, hostname=hostname or node_id,
                           caps=caps or "recruit", last_seen=datetime.now())
        db.add(node)
    db.commit()
    db.refresh(node)
    return node


def list_nodes(db: Session) -> list[CollectNode]:
    """列所有注册过的采集节点(最近上报在前)。在线与否由路由层按 last_seen 判。

    注:不能用 .nullslast()——那会生成 PostgreSQL 的 'NULLS LAST' 语法,MySQL 报 1064。
    MySQL 中 DESC 排序 NULL 天然排在最后,直接 desc() 即可。
    """
    return (db.query(CollectNode)
            .order_by(CollectNode.last_seen.desc())
            .all())


def node_is_online(node: CollectNode) -> bool:
    """节点是否在线:最后心跳在窗口内。"""
    if not node.last_seen:
        return False
    return (datetime.now() - node.last_seen).total_seconds() < NODE_ONLINE_WINDOW


def _node_caps_set(db: Session, node_id: str) -> set:
    """取某节点声明的能力集合;查不到则默认 recruit(兼容未注册就领任务的老节点)。"""
    node = db.query(CollectNode).filter(CollectNode.node_id == node_id).first()
    if not node or not node.caps:
        return {"recruit"}
    return {c.strip() for c in node.caps.split(",") if c.strip()}


def list_collect_tasks(db: Session, limit: int = 200) -> list[CollectTask]:
    """列采集任务,最新在前(网页轮询用)。limit 放宽到 200,配合前端分页看更多历史。"""
    return (db.query(CollectTask)
            .order_by(CollectTask.id.desc())
            .limit(limit).all())


def collect_task_page(db: Session, page: int, size: int, mode: str = "", status: str = "") -> dict:
    query = db.query(CollectTask)
    if mode:
        query = query.filter(CollectTask.mode == mode)
    if status:
        query = query.filter(CollectTask.status == status)
    counts = dict(query.with_entities(CollectTask.status, func.count(CollectTask.id))
                  .group_by(CollectTask.status).all())
    total = sum(counts.values())
    page = min(page, max(1, (total + size - 1) // size))
    rows = query.order_by(CollectTask.id.desc()).offset((page - 1) * size).limit(size).all()
    return {"items": [collect_task_to_out(row) for row in rows], "total": total,
            "page": page, "size": size,
            "summary": {state: counts.get(state, 0) for state in ("pending", "running", "done", "failed")}}


# —— 自动采集健壮性:去重下发 / 在线节点校验 / 陈旧任务清理 ——

def has_active_company_task(db: Session, brand_id: str,
                            position_lv1: str = "") -> bool:
    """该企业是否已有【未结束】的 company 任务(pending 或 running)。

    【防堆积核心】run_once 下发前先查:已排队/在跑的不重复下发。
    一个企业只发一条任务(含所有分类轨道),所以只按 brand_id 判——不再按分类细分。
    position_lv1 参数保留兼容旧调用链,但不参与判断。
    """
    rows = (db.query(CollectTask)
            .filter(CollectTask.mode == "company",
                    CollectTask.status.in_(["pending", "running"]))
            .all())
    for t in rows:
        try:
            p = json.loads(t.params or "{}")
        except Exception:
            continue
        if (p.get("brand_id") or "") == brand_id:
            return True
    return False


def count_online_company_nodes(db: Session) -> int:
    """在线且能力含 company 的节点数。run_once 据此判断是否有节点能接任务(离线保护)。"""
    n = 0
    for node in db.query(CollectNode).all():
        if not node_is_online(node):
            continue
        caps = {c.strip() for c in (node.caps or "").split(",") if c.strip()}
        if "company" in caps:
            n += 1
    return n


def expire_stale_company_tasks(db: Session, max_pending_minutes: int = 30) -> int:
    """把滞留过久、始终没被领走的 company 任务作废(pending 超时→failed)。

    【防陈旧狂采】节点长时间离线时,即便有去重,首条 pending 也会一直挂着;节点恢复后
    会去采一个可能几天前才有意义的需求。超时作废保证"过期不候",恢复后只采新下发的。
    只动 pending(还没被领走的);running 的节点正在跑,不碰。返回作废条数。
    """
    from datetime import timedelta
    deadline = datetime.now() - timedelta(minutes=max_pending_minutes)
    rows = (db.query(CollectTask)
            .filter(CollectTask.mode == "company",
                    CollectTask.status == "pending",
                    CollectTask.created_at < deadline)
            .all())
    for t in rows:
        t.status = "failed"
        t.result_msg = f"超过 {max_pending_minutes} 分钟无节点领取,已自动作废(防陈旧狂采)"
        t.finished_at = datetime.now()
    if rows:
        db.commit()
    return len(rows)


# ============ 候选人 search 线:定时采集辅助(对称企业线) ============

def count_online_recruit_nodes(db: Session) -> int:
    """在线且能力含 recruit(招聘)的节点数。search 定时下发前据此判断有无节点能接。"""
    n = 0
    for node in db.query(CollectNode).all():
        if not node_is_online(node):
            continue
        caps = {c.strip() for c in (node.caps or "").split(",") if c.strip()}
        if "recruit" in caps:
            n += 1
    return n


def active_search_plan_ids(db: Session) -> set:
    """一次性取出所有【未结束】search 任务关联的 plan_id 集合。

    【性能】供 run_once 遍历方案前调用一次,替代对每个方案各查一遍全表
    (原 has_active_search_task_for_plan 是 O(方案数×任务数),这里 O(任务数))。
    """
    ids = set()
    rows = (db.query(CollectTask.params)
            .filter(CollectTask.mode == "search",
                    CollectTask.status.in_(["pending", "running"]))
            .all())
    for (params,) in rows:
        try:
            pid = int(json.loads(params or "{}").get("plan_id") or 0)
        except Exception:
            continue
        if pid:
            ids.add(pid)
    return ids


def expire_stale_search_tasks(db: Session, max_pending_minutes: int = 30) -> int:
    """把滞留过久没被领走的 search 任务作废(pending 超时→failed)。同企业线思路,防陈旧狂采。"""
    from datetime import timedelta
    deadline = datetime.now() - timedelta(minutes=max_pending_minutes)
    rows = (db.query(CollectTask)
            .filter(CollectTask.mode == "search",
                    CollectTask.status == "pending",
                    CollectTask.created_at < deadline)
            .all())
    for t in rows:
        t.status = "failed"
        t.result_msg = f"超过 {max_pending_minutes} 分钟无节点领取,已自动作废(防陈旧狂采)"
        t.finished_at = datetime.now()
    if rows:
        db.commit()
    return len(rows)


def list_search_plans(db: Session) -> list:
    """列所有搜索方案(按 id 升序,保持稳定顺序)。"""
    from .models import SearchPlan
    return db.query(SearchPlan).order_by(SearchPlan.id.asc()).all()


def get_search_plan(db: Session, plan_id: int):
    """按 id 取单个搜索方案,不存在返回 None。"""
    from .models import SearchPlan
    return db.query(SearchPlan).filter(SearchPlan.id == plan_id).first()


def create_search_plan(db: Session, data: dict):
    """新建搜索方案。data 已由 schema 校验;filters 存 JSON 文本。"""
    from .models import SearchPlan
    p = SearchPlan(
        name=(data.get("name") or "").strip(),
        keyword=(data.get("keyword") or "").strip(),
        target_count=max(1, min(100, int(data.get("target_count") or 20))),
        auto_detail=1 if data.get("auto_detail", True) else 0,
        unlimited_job=1 if data.get("unlimited_job", True) else 0,
        target_node=(data.get("target_node") or "").strip(),
        filters=json.dumps(data.get("filters") or {}, ensure_ascii=False),
        enabled=1 if data.get("enabled", True) else 0,
    )
    db.add(p)
    db.commit()
    db.refresh(p)
    return p


def update_search_plan(db: Session, plan_id: int, data: dict):
    """改搜索方案。只更新传入的字段(None 不动)。不存在返回 None。"""
    from .models import SearchPlan
    p = db.query(SearchPlan).filter(SearchPlan.id == plan_id).first()
    if not p:
        return None
    if data.get("name") is not None:
        p.name = (data.get("name") or "").strip()
    if data.get("keyword") is not None:
        p.keyword = (data.get("keyword") or "").strip()
    if data.get("target_count") is not None:
        p.target_count = max(1, min(100, int(data.get("target_count"))))
    if data.get("auto_detail") is not None:
        p.auto_detail = 1 if data.get("auto_detail") else 0
    if data.get("unlimited_job") is not None:
        p.unlimited_job = 1 if data.get("unlimited_job") else 0
    if data.get("target_node") is not None:
        p.target_node = (data.get("target_node") or "").strip()
    if data.get("filters") is not None:
        p.filters = json.dumps(data.get("filters") or {}, ensure_ascii=False)
    if data.get("enabled") is not None:
        p.enabled = 1 if data.get("enabled") else 0
    db.commit()
    db.refresh(p)
    return p


def delete_search_plan(db: Session, plan_id: int) -> bool:
    """删搜索方案。删了返回 True,不存在返回 False。"""
    from .models import SearchPlan
    p = db.query(SearchPlan).filter(SearchPlan.id == plan_id).first()
    if not p:
        return False
    db.delete(p)
    db.commit()
    return True


def claim_next_task(db: Session, node_id: str) -> CollectTask | None:
    """节点领取一条可执行的 pending 任务,置 running 并记领取时间/节点。

    多节点分派规则(取最老的一条满足条件的):
    1. target_node 指定了本节点 的任务 —— 只有本节点能领(优先);
    2. target_node 为空(未指定)的任务 —— 任意有对应能力的节点都能领;
    3. task.mode 必须在本节点声明的能力(caps)内,不匹配的不领
       (如只声明 recruit 的节点,不会领到 company 任务)。
    没有可领任务返回 None。
    """
    caps = _node_caps_set(db, node_id)
    # mode→需要的能力:search 需 recruit,company 需 company,ocr 需 ocr
    mode_cap = {"search": "recruit", "company": "company", "ocr": "ocr"}

    known_modes = list(mode_cap)
    modes = [mode for mode, cap in mode_cap.items() if cap in caps]
    eligible_mode = CollectTask.mode.in_(modes)
    if "recruit" in caps:
        eligible_mode = or_(eligible_mode, CollectTask.mode.is_(None), ~CollectTask.mode.in_(known_modes))
    if not modes:
        return None
    query = db.query(CollectTask.id).filter(
        CollectTask.status == "pending", eligible_mode,
        or_(func.trim(CollectTask.target_node) == node_id,
            func.trim(CollectTask.target_node) == "", CollectTask.target_node.is_(None)),
    ).order_by(case((func.trim(CollectTask.target_node) == node_id, 0), else_=1), CollectTask.id.asc())
    # 原子抢占：查询候选与改状态之间可能有另一个节点并发领取。UPDATE 必须再次带
    # status='pending' 条件，只有受影响行数为1的节点才真正拿到任务；输掉竞争就试下一条。
    # 每次只取一条 ID；竞争失败后重查，避免把整个待办队列装进内存。
    for _ in range(32):
        row = query.first()
        if row is None:
            break
        task_id = row[0]
        claimed_at = datetime.now()
        updated = (db.query(CollectTask)
                   .filter(CollectTask.id == task_id,
                           CollectTask.status == "pending")
                   .update({
                       CollectTask.status: "running",
                       CollectTask.node_id: node_id or "",
                       CollectTask.claimed_at: claimed_at,
                   }, synchronize_session=False))
        if updated != 1:
            db.rollback()
            continue
        db.commit()
        return db.query(CollectTask).filter(CollectTask.id == task_id).first()
    db.rollback()
    return None


def finish_collect_task(db: Session, task_id: int, success: bool,
                        message: str, ingested: int, node_id: str) -> CollectTask | None:
    """节点回报任务结果:置 done/failed,记报告/入库数/结束时间。"""
    task = db.query(CollectTask).filter(CollectTask.id == task_id).first()
    if not task:
        return None
    # 只接受 running 任务的回报。若已被手动终止/超时自愈判 failed(不再是 running),
    # 说明这是死任务的迟到回报 → 拒绝,不把 failed 覆盖回 done、不重复入库。
    # (入库在路由层做,这里返回 None 让路由层据此跳过入库。)
    if task.status != "running":
        return None
    task.status = "done" if success else "failed"
    task.result_msg = (message or "")[:512]
    task.ingested = int(ingested or 0)
    if node_id:
        task.node_id = node_id
    task.finished_at = datetime.now()
    db.commit()
    db.refresh(task)
    return task


# —— OCR 任务队列查询/取消(mode=ocr 的 collect_task)——

def count_pending_ocr_tasks(db: Session) -> int:
    """待处理的 OCR 任务数(pending+running):供前端显示"识别队列长度"。"""
    return (db.query(CollectTask)
            .filter(CollectTask.mode == "ocr",
                    CollectTask.status.in_(["pending", "running"]))
            .count())


def count_running_ocr_tasks(db: Session) -> int:
    """已被节点领走、正在识别的 OCR 任务数(running)。"""
    return (db.query(CollectTask)
            .filter(CollectTask.mode == "ocr", CollectTask.status == "running")
            .count())


def cancel_pending_ocr_tasks(db: Session) -> list[int]:
    """取消还没被领走的 OCR 任务(pending→failed),返回受影响的 person_id 列表。

    只取消 pending;running 的已被节点领走在识别,拦不住,不动。
    person_id 从任务 params 里解出,供上层把对应人员回滚为"待识别"。
    """
    tasks = (db.query(CollectTask)
             .filter(CollectTask.mode == "ocr", CollectTask.status == "pending")
             .all())
    pids: list[int] = []
    for t in tasks:
        try:
            p = json.loads(t.params or "{}")
            pid = int(p.get("person_id", 0))
            if pid:
                pids.append(pid)
        except Exception:
            pass
        t.status = "failed"
        t.result_msg = "用户终止识别(未被节点领走)"
        t.finished_at = datetime.now()
    db.commit()
    return pids


# OCR 单份正常几十秒到数分钟;running 超过这个时长仍没回传,基本是孤儿任务
# (节点/服务重启后节点已不在跑,但 DB 里状态永远停在 running,队列被它永久占住)。
OCR_RUNNING_STALE_MINUTES = 5


def expire_stale_ocr_tasks(db: Session,
                           max_running_minutes: int = OCR_RUNNING_STALE_MINUTES
                           ) -> list[int]:
    """清理卡死的 OCR 孤儿任务:running 超过 max_running_minutes 没回传 → 判 failed。

    返回受影响的 person_id 列表,供上层把对应人员回滚为"待识别"重新排。
    判据用 claimed_at(被节点领取的时刻);缺失就退回 created_at,避免个别老任务漏清。
    """
    from datetime import timedelta
    cutoff = datetime.now() - timedelta(minutes=int(max_running_minutes))
    tasks = (db.query(CollectTask)
             .filter(CollectTask.mode == "ocr", CollectTask.status == "running")
             .all())
    pids: list[int] = []
    for t in tasks:
        # 领取时刻:优先 claimed_at,没有则用 created_at 兜底
        ref = t.claimed_at or t.created_at
        if ref and ref > cutoff:
            continue   # 还没超时,可能真在跑,放过
        try:
            p = json.loads(t.params or "{}")
            pid = int(p.get("person_id", 0))
            if pid:
                pids.append(pid)
        except Exception:
            pass
        t.status = "failed"
        t.result_msg = f"识别超时({max_running_minutes}分钟未回传),判为节点掉线自动放行"
        t.finished_at = datetime.now()
    if tasks:
        db.commit()
    return pids


def heal_orphan_ocr(db: Session, max_running_minutes: int = OCR_RUNNING_STALE_MINUTES) -> dict:
    """OCR 自愈:清超时孤儿 + 回滚"排队中却没有活任务"的僵尸人员。定时/启动时调用。

    两类卡死,一次全治,且【不误伤】正常排队/识别中的人:
    1. running 超时孤儿:节点领走后掉线/重启,>max_running_minutes 没回传 → 判失败,
       人员回滚"待识别"。(启动自愈时传 max=0 立即清所有 running,因为进程刚起、
       不可能有节点正在向本进程回传。)
    2. 僵尸 queued/pending 人员:状态停在排队/识别中,但库里已【没有】对应的未结束
       (pending/running)OCR 任务了(任务早已 failed/done/被删)——这种永远等不到结果,
       回滚"待识别"。反之,仍有活任务的人不动(人家在正常排队)。

    返回 {expired, revived}:expired=超时孤儿任务数, revived=回滚的僵尸人员数。
    """
    # 第一步:清超时 running 孤儿,拿到受影响人员
    expired_pids = expire_stale_ocr_tasks(db, max_running_minutes=max_running_minutes)
    for pid in expired_pids:
        p = get_person(db, pid)
        if p and (p.resume_status or "") in ("queued", "pending"):
            p.resume_status = "uploaded"

    # 第二步:找出仍有活任务(pending/running)的 person_id 集合,这些人不动
    live_tasks = (db.query(CollectTask)
                  .filter(CollectTask.mode == "ocr",
                          CollectTask.status.in_(["pending", "running"]))
                  .all())
    busy_pids: set[int] = set()
    for t in live_tasks:
        try:
            pid = int(json.loads(t.params or "{}").get("person_id", 0))
            if pid:
                busy_pids.add(pid)
        except Exception:
            pass

    # 僵尸:状态 queued/pending 但已不在 busy_pids 里(没有任何活任务了)→ 回滚
    revived = 0
    zombies = (db.query(Person)
               .filter(Person.resume_status.in_(["queued", "pending"]))
               .all())
    for p in zombies:
        if p.id not in busy_pids:
            p.resume_status = "uploaded"
            revived += 1

    db.commit()
    return {"expired": len(expired_pids), "revived": revived}


def reset_stuck_queued_persons(db: Session) -> int:
    """把所有卡在"排队中/pending"的人员强制重置为"待识别"(uploaded),并作废其残留 OCR 任务。

    用于救场:人员状态停在 queued/pending,但对应 OCR 任务早已失败/被清/丢失,
    导致这些人永远显示"排队中"却不会被识别。这里一次把它们全放行:
    - 人员 resume_status: queued/pending → uploaded
    - 其未结束的 OCR 任务(pending/running): 一并置 failed,免得又被节点领走重复占位
    返回被重置的人员数。
    """
    persons = (db.query(Person)
               .filter(Person.resume_status.in_(["queued", "pending"]))
               .all())
    if not persons:
        return 0
    pids = {p.id for p in persons}
    # 作废这些人对应的未结束 OCR 任务(按 params.person_id 匹配)
    tasks = (db.query(CollectTask)
             .filter(CollectTask.mode == "ocr",
                     CollectTask.status.in_(["pending", "running"]))
             .all())
    for t in tasks:
        try:
            pid = int(json.loads(t.params or "{}").get("person_id", 0))
        except Exception:
            pid = 0
        if pid in pids:
            t.status = "failed"
            t.result_msg = "手动重置排队状态,任务作废"
            t.finished_at = datetime.now()
    for p in persons:
        p.resume_status = "uploaded"
    db.commit()
    return len(persons)


def delete_collect_task(db: Session, task_id: int) -> bool:
    """删除一条采集任务。

    只允许删【已结束或还没被领走】的任务:pending/done/failed。
    running 中的不给删(节点正在跑,删了会丢结果对不上)——返回 False,
    路由层据此提示"任务执行中,请等它结束"。
    找不到任务也返回 False。
    """
    task = db.query(CollectTask).filter(CollectTask.id == task_id).first()
    if not task:
        return False
    if task.status == "running":
        return False
    db.delete(task)
    db.commit()
    return True


# 采集(search/company)任务 running 多久没回报视为节点掉线的死任务。
# 单个采集任务含详情最长十几分钟(每人详情 24~46s + 翻页停顿),15 分钟没回报可判死。
# 注意:任务级冷却(90~180s)发生在任务【之间】,running 期间节点一直在动,不受影响。
# 采集任务兜底超长上限(分钟):正常判死看【持有节点是否掉线】(见 heal_orphan_collect),
# 不再用固定墙上时钟砍正在跑的任务。这个上限只是最后一道保险——防"节点心跳还在线、但
# 采集任务本身卡死(ws 永久 hang 等)永不回报"这种任务永远挂 running。取 120 分钟:
# 远大于任何正常任务(全量取JD最多十几到几十分钟),只兜真卡死的极端情况。
COLLECT_RUNNING_HARD_LIMIT_MINUTES = 120
# 兼容旧引用/重启自愈:重启时传 0 表示"立即清所有 running"(见 main.py 启动自愈)。
COLLECT_RUNNING_STALE_MINUTES = 15


def cancel_collect_task(db: Session, task_id: int) -> bool:
    """手动终止一条采集任务:把 running 的强制判 failed 放行(用户主动停死任务用)。

    只处理 running(正在跑或卡死的);pending/done/failed 不归这里管(pending 用删除)。
    立即判 failed 的副作用:即使节点其实还活着,它下次回报会被 finish 接口按"任务已结束"
    拒掉、不再重复入库(见 report_task_result 的状态校验),所以强制终止是安全的。
    找不到任务、或任务不是 running,返回 False。
    """
    task = db.query(CollectTask).filter(CollectTask.id == task_id).first()
    if not task or task.status != "running":
        return False
    task.status = "failed"
    task.result_msg = "用户手动终止"
    task.finished_at = datetime.now()
    db.commit()
    return True


def heal_orphan_collect(db: Session, max_running_minutes: int | None = None) -> int:
    """采集自愈:清"节点掉线/卡死"的 running 采集孤儿。只管 (search, company),不碰 ocr。

    【判死依据 = 持有节点是否还在线,不再用固定墙上时钟】(2026-07 改)。原因:全量取JD后
    单任务耗时不定(挨页翻+逐个点开取详情),固定15分钟会把【正在正常采集】的任务误杀,
    导致下轮重复下发。正确判据是"节点还活没活":
      - 任务记了持有 node_id 且该节点【在线】(150s内有心跳,见 node_is_online):
        采集正在正常进行,【绝不判死】,爱跑多久跑多久。心跳线程专为长任务保活(独立45s上报)。
      - 节点【掉线】(超窗口没心跳)或任务没记 node_id(老任务/异常):判 failed 放行。
      - 兜底:即便节点心跳还在线,任务跑过 COLLECT_RUNNING_HARD_LIMIT_MINUTES(120min)也判死,
        防"节点活着但任务本身卡死(ws永久hang)永不回报"的任务永远挂 running。

    max_running_minutes 参数:
      - None(默认,常规自愈):走上面"看节点在线"的逻辑。
      - 0(服务重启自愈,见 main.py):进程刚起不可能有节点在向本进程回传,残留 running 必是
        上次遗留的死任务,立即全清。
      - 其他正整数:兼容老调用,退回"固定墙上时钟超时"老逻辑。
    返回清理条数。
    """
    from datetime import timedelta
    tasks = (db.query(CollectTask)
             .filter(CollectTask.mode.in_(["search", "company"]),
                     CollectTask.status == "running")
             .all())
    now = datetime.now()
    hard_cutoff = now - timedelta(minutes=COLLECT_RUNNING_HARD_LIMIT_MINUTES)
    # 老兼容分支:显式传了正整数分钟 = 固定墙上时钟超时(重启传0也走这:cutoff=now,全清)
    legacy_cutoff = None
    if max_running_minutes is not None:
        legacy_cutoff = now - timedelta(minutes=int(max_running_minutes))
    healed = 0
    for t in tasks:
        ref = t.claimed_at or t.created_at          # 领取时刻,缺失用创建时刻兜底
        if legacy_cutoff is not None:
            # 老逻辑/重启自愈:纯看墙上时钟
            if int(max_running_minutes) and ref and ref > legacy_cutoff:
                continue
            reason = (f"采集超时({max_running_minutes}分钟未回报),判为节点掉线自动放行")
        else:
            # 常规自愈:看持有节点是否在线
            node = None
            if t.node_id:
                node = (db.query(CollectNode)
                        .filter(CollectNode.node_id == t.node_id).first())
            node_alive = bool(node and node_is_online(node))
            over_hard = bool(ref and ref < hard_cutoff)
            if node_alive and not over_hard:
                continue    # 节点在线且没到兜底上限 = 正在正常采集,放过
            if node_alive and over_hard:
                reason = (f"采集任务运行超 {COLLECT_RUNNING_HARD_LIMIT_MINUTES} 分钟"
                          f"(节点在线但疑似卡死),兜底放行")
            else:
                reason = "持有节点已离线(超心跳窗口无上报),判为节点掉线自动放行"
        t.status = "failed"
        t.result_msg = reason
        t.finished_at = now
        healed += 1
    if healed:
        db.commit()
    return healed


# —— 采集↔简历库 关联 ——

def create_link(db: Session, geek_id: str, person_id: int,
                score: int = 0, confirmed_by: str = "") -> CandidatePersonLink:
    """确认一条采集候选人↔简历库人员的关联。幂等:已存在则更新分数/操作人不重复插。"""
    existing = (db.query(CandidatePersonLink)
                .filter(CandidatePersonLink.geek_id == geek_id,
                        CandidatePersonLink.person_id == person_id)
                .first())
    if existing:
        existing.score = score
        existing.confirmed_by = confirmed_by or existing.confirmed_by
        db.commit()
        db.refresh(existing)
        return existing
    link = CandidatePersonLink(
        geek_id=geek_id, person_id=person_id,
        score=score, confirmed_by=confirmed_by,
    )
    db.add(link)
    db.commit()
    db.refresh(link)
    return link


def get_link(db: Session, geek_id: str, person_id: int) -> CandidatePersonLink | None:
    """取一条已确认关联。泄密重检和 worker 启动外部调用前都用它校验关系仍存在。"""
    return (db.query(CandidatePersonLink)
            .filter(CandidatePersonLink.geek_id == geek_id,
                    CandidatePersonLink.person_id == person_id)
            .first())


def delete_link(db: Session, geek_id: str, person_id: int) -> bool:
    """解除关联。删除对应行(不动候选人/人员两边记录)。不存在也不报错。"""
    row = (db.query(CandidatePersonLink)
           .filter(CandidatePersonLink.geek_id == geek_id,
                   CandidatePersonLink.person_id == person_id)
           .first())
    if row:
        db.delete(row)
    # 即使关系行已被历史代码删掉，也顺手清除可能残留的校验孤儿。
    (db.query(LeakCheck)
     .filter(LeakCheck.geek_id == geek_id,
             LeakCheck.person_id == person_id)
     .delete(synchronize_session=False))
    db.commit()
    return True


def list_links_by_person(db: Session, person_id: int) -> list[CandidatePersonLink]:
    """某简历库人员已绑定的所有采集候选人(一人可对多个 BOSS 小号)。"""
    return (db.query(CandidatePersonLink)
            .filter(CandidatePersonLink.person_id == person_id)
            .order_by(CandidatePersonLink.created_at.desc()).all())


def list_links_by_geek(db: Session, geek_id: str) -> list[CandidatePersonLink]:
    """某采集候选人已绑定的简历库人员。"""
    return (db.query(CandidatePersonLink)
            .filter(CandidatePersonLink.geek_id == geek_id)
            .order_by(CandidatePersonLink.created_at.desc()).all())


def collect_task_to_out(task: CollectTask) -> dict:
    """CollectTask 转成 CollectTaskOut 可用的 dict(params 解析回 dict)。"""
    try:
        params = json.loads(task.params or "{}")
    except Exception:
        params = {}
    return {
        "id": task.id, "mode": task.mode, "keyword": task.keyword,
        "params": params, "status": task.status, "result_msg": task.result_msg,
        "ingested": task.ingested or 0, "node_id": task.node_id,
        "target_node": task.target_node or "",
        "created_at": task.created_at, "claimed_at": task.claimed_at,
        "finished_at": task.finished_at,
    }


# ============ 泄密校验 ============

def get_candidate_by_geek_id(db: Session, geek_id: str) -> Candidate | None:
    """按 geek_id 取采集候选人(泄密校验取简历内容用)。"""
    return db.query(Candidate).filter(Candidate.geek_id == geek_id).first()


def get_leak_check(db: Session, geek_id: str, person_id: int) -> LeakCheck | None:
    """取某绑定对的泄密校验记录。"""
    return (db.query(LeakCheck)
            .filter(LeakCheck.geek_id == geek_id,
                    LeakCheck.person_id == person_id).first())


def upsert_leak_pending(db: Session, geek_id: str, person_id: int) -> LeakCheck:
    """绑定后建/重置一条校验记录为 pending(排队中)。已存在则重置状态重校验。"""
    lc = get_leak_check(db, geek_id, person_id)
    if lc:
        lc.status = "pending"
        lc.verdict = ""
        lc.hits_json = None
        lc.reason = None
        lc.source = ""
        lc.checked_at = None
    else:
        lc = LeakCheck(geek_id=geek_id, person_id=person_id, status="pending")
        db.add(lc)
    db.commit()
    db.refresh(lc)
    return lc


def set_leak_result(db: Session, geek_id: str, person_id: int, status: str,
                    verdict: str = "", hits: list | None = None,
                    reason: str = "", source: str = "") -> LeakCheck | None:
    """写回校验结果(队列 worker 用)。记录不存在则跳过(绑定可能已被删)。"""
    lc = get_leak_check(db, geek_id, person_id)
    if not lc:
        return None
    lc.status = status
    lc.verdict = verdict
    lc.hits_json = json.dumps(hits or [], ensure_ascii=False)
    lc.reason = reason
    lc.source = source
    lc.checked_at = datetime.now()
    db.commit()
    db.refresh(lc)
    return lc


def leak_check_to_out(lc: LeakCheck) -> dict:
    """LeakCheck 转 dict(hits_json 解析回列表),供接口返回。"""
    try:
        hits = json.loads(lc.hits_json or "[]")
    except Exception:
        hits = []
    return {
        "geek_id": lc.geek_id, "person_id": lc.person_id,
        "status": lc.status, "verdict": lc.verdict or "",
        "hits": hits, "reason": lc.reason or "", "source": lc.source or "",
        "checked_at": lc.checked_at,
    }


def list_pending_leak_checks(db: Session) -> list[LeakCheck]:
    """列出所有 pending 的校验记录(进程重启后恢复入队用)。"""
    return db.query(LeakCheck).filter(LeakCheck.status == "pending").all()


def list_leak_checks_by_person(db: Session, person_id: int) -> list[dict]:
    """按人员查所有关联校验结果。一个人可能绑多个 geek_id,聚合返回。

    每项含校验状态/结论 + 候选人侧的快照(name/expect_position/company/source),
    让使用者一眼看清是哪个采集记录被校验、结果如何。
    """
    rows = (db.query(LeakCheck, Candidate)
            .join(Candidate, LeakCheck.geek_id == Candidate.geek_id, isouter=True)
            .filter(LeakCheck.person_id == person_id)
            .order_by(LeakCheck.created_at.desc()).all())
    out = []
    for lc, cand in rows:
        try:
            hits = json.loads(lc.hits_json or "[]")
        except Exception:
            hits = []
        out.append({
            "geek_id": lc.geek_id, "person_id": lc.person_id,
            "status": lc.status, "verdict": lc.verdict or "",
            "hits": hits, "reason": lc.reason or "", "source": lc.source or "",
            "checked_at": lc.checked_at,
            # 采集候选人快照(和 CandidatePersonLink 无关,纯展示)
            "cand_name": (cand.name if cand else "") or "",
            "cand_expect": (cand.expect_position if cand else "") or "",
            "cand_company": (cand.company if cand else "") or "",
        })
    return out
