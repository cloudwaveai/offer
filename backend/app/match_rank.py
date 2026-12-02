"""匹配候选的排序。

match_candidate.py 负责"两个指纹命中哪些项",这里负责"遍历对面库、按命中项
数量降序列出候选"。不打分、不调 AI——只把像的摆出来,由人工在页面确认。
"""
from sqlalchemy.orm import Session

from . import match_candidate as mc
from .models import Candidate, Person

# 单次最多返回的候选数(命中项降序取前 N)
_TOP_N = 30

# 只要同姓就列出(命中项 ≥ 1,姓一致即占 1 项)。
# 不要求"完整匹配":一边资料常残缺(没点详情/没跑归纳),硬要多项命中会漏掉真人,
# 宁可多列一些,靠命中项数量排序把最像的顶到前面,由人工判断。
_MIN_HITS = 1


def _surname_prefilter_candidates(db: Session, surname: str):
    """按姓粗筛采集候选人,缩小比对范围。采集姓名形如 '张**',用 LIKE '张%'。"""
    if not surname:
        return db.query(Candidate).all()
    return db.query(Candidate).filter(Candidate.name.like(f"{surname}%")).all()


def rank_candidates_for_person(db: Session, person: Person) -> list[dict]:
    """给一个简历库人员,在采集库里列候选。返回命中项数量降序的明细列表。"""
    pfp = mc._person_fingerprint(person)
    surname = pfp["surname"]
    out = []
    for cand in _surname_prefilter_candidates(db, surname):
        cfp = mc._candidate_fingerprint(cand)
        hits = mc.match_hits(cfp, pfp)
        if len(hits) < _MIN_HITS:
            continue
        out.append({
            "geek_id": cand.geek_id,
            "name": cand.name,
            "school": cand.school,
            "company": cand.company,
            "city": cand.city,
            "hits": hits,
        })
    out.sort(key=lambda x: len(x["hits"]), reverse=True)
    return out[:_TOP_N]


def rank_persons_for_candidate(db: Session, cand: Candidate) -> list[dict]:
    """给一个采集候选人,在简历库里列候选。返回命中项数量降序的明细列表。"""
    cfp = mc._candidate_fingerprint(cand)
    out = []
    # 简历库人不多,直接全表比对(姓的粗筛在 match_hits 内部:姓不一致返回空)。
    # 只比对【已识别已归纳】的人:没归纳的人指纹全空,只会命中"姓一致"当噪声,列出来没意义。
    # 禁用的人(测试账号等)也不参与。
    for person in db.query(Person).filter(
            Person.disabled == 0,
            Person.resume_summary_status == "ok").all():
        pfp = mc._person_fingerprint(person)
        hits = mc.match_hits(cfp, pfp)
        if len(hits) < _MIN_HITS:
            continue
        out.append({
            "person_id": person.id,
            "name": person.name,
            "department": person.department,
            "hits": hits,
        })
    out.sort(key=lambda x: len(x["hits"]), reverse=True)
    return out[:_TOP_N]
