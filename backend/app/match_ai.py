"""采集候选人 ↔ 简历库人员 的 AI 精判。

分工:match_candidate/match_rank 用死规则做【同姓粗筛】,把范围缩到十几个候选;
本模块把【目标画像 + 这批候选画像】一次性交给 DeepSeek,让它做语义判定——
北大=北京大学、字节=字节跳动、职责表述差异这类,规则对不上但 AI 一眼能认。

只喂【身份锚点】(学校/公司/年龄/专业/求职意向/城市),不喂大段职责,省 token。
AI 对每个候选返回:档位 + 相似度分 + 一句话理由。最终是否关联仍由人工确认,
AI 不自动绑。粗筛已保证同姓,AI 只判"同姓的这些里哪个最可能是同一人"。
"""
import hashlib
import json

import httpx
from sqlalchemy.orm import Session

from . import crypto, match_candidate as mc
from .config import settings
from .models import Candidate, MatchAiCache, Person

# 档位取值(与前端上色对应):高度可能 > 可能 > 存疑 > 排除
_VERDICTS = {"高度可能", "可能", "存疑", "排除"}


class MatchAiError(RuntimeError):
    """AI 精判未完成。显式抛给接口层，不能伪装成“存疑 0 分”。"""


def _cand_profile(cand: Candidate) -> dict:
    """采集候选人的身份锚点画像(喂 AI 用,精简)。"""
    fp = mc._candidate_fingerprint(cand)
    return {
        "id": cand.geek_id,
        "name": cand.name,                       # 脱敏"张**"
        "schools": sorted(fp["schools"]),        # 归一化后的学校集合
        "major": fp["major"],
        "companies": sorted(fp["companies"]),
        "grad_years": sorted(fp["grad_years"]),
        "age": fp["age"] or "",
        "city": mc._norm(cand.city),
    }


def _person_profile(person: Person) -> dict:
    """简历库人员的身份锚点画像(喂 AI 用,精简)。真名脱敏成姓,不外泄全名。"""
    fp = mc._person_fingerprint(person)
    return {
        "name": mc._surname(mc._person_real_name(person)) + "**",  # 只给姓,与采集侧同口径
        # 教育/工作用归纳出的整句(含学校/公司名),让 AI 自己从里面认
        "edu_lines": fp.get("edu_lines") or [],
        "work_lines": fp.get("work_lines") or [],
        "major_hint": fp["major"],               # 弱信号:求职意向兜底
        "grad_years": sorted(fp["grad_years"]),
        "age": fp["age"] or "",
    }


# —— AI 精判提示词 ——
# 要点:目标 + 一批候选,逐个判档位/分/理由;同姓已由粗筛保证,不因同姓就算像;
# 语义对齐(简称/全称/子公司)交给 AI;拿不准给"存疑"而不是硬判。
_SYS = (
    "你是招聘简历比对专家。用户给你一个【目标人】和一批【候选人】,他们已经同姓,"
    "你要判断每个候选人和目标人【是不是同一个真实的人】。\n"
    "数据来源:目标来自内部简历库(教育/工作是整句描述),候选来自 BOSS 直聘采集"
    "(姓名脱敏成\"张**\",只有姓)。所以【不能靠姓名判断】,要靠学校、公司、专业、"
    "毕业年份、年龄这些身份锚点是否吻合。\n"
    "判断规则:\n"
    "1. 语义对齐要做:\"北大\"=\"北京大学\"、\"字节\"=\"字节跳动\"、\"腾讯\"=\"腾讯科技(深圳)\"、"
    "\"人大\"=\"中国人民大学\",简称/全称/带地域后缀视为同一个;专业和职责表述不同但意思一致也算吻合。\n"
    "2. 锚点越多吻合越可能是同一人;出现【硬矛盾】(如毕业年份差很多、年龄差很多、"
    "学校完全无关)要往下压档位。\n"
    "3. 资料残缺很常见(一边没学校/没年龄),缺失不等于矛盾,别因为缺就判排除,按现有能对上的判。\n"
    "4. 拿不准就给\"存疑\",不要硬凑\"高度可能\"。真的毫无共同点就\"排除\"。\n"
    "输出严格 JSON:{\"results\":[{\"id\":\"候选人id\",\"verdict\":\"高度可能|可能|存疑|排除\","
    "\"score\":0到100整数,\"reason\":\"一句话说明像在哪/矛盾在哪,20字内\"}]}。"
    "results 必须覆盖每个候选人,id 原样回填,不要漏、不要编造 id。"
)


def _call_ai(target: dict, candidates: list[dict]) -> dict:
    """调 DeepSeek 做精判。失败抛异常由调用方兜底。返回 {id: {verdict,score,reason}}。"""
    user = json.dumps({"target": target, "candidates": candidates}, ensure_ascii=False)
    from .ai_client import generate_json
    results = generate_json(_SYS, user, max_tokens=8192,
                            timeout=90, scene='person_match').get("results", [])
    out: dict[str, dict] = {}
    for r in results:
        if not isinstance(r, dict):
            continue
        rid = str(r.get("id") or "").strip()
        if not rid:
            continue
        verdict = str(r.get("verdict") or "").strip()
        if verdict not in _VERDICTS:
            verdict = "存疑"
        try:
            score = max(0, min(100, int(r.get("score") or 0)))
        except (TypeError, ValueError):
            score = 0
        out[rid] = {"verdict": verdict, "score": score,
                    "reason": str(r.get("reason") or "").strip()[:40]}
    return out


# 档位排序权重:AI 没覆盖到的候选兜底为"存疑"、分 0
_VERDICT_ORDER = {"高度可能": 3, "可能": 2, "存疑": 1, "排除": 0}


def _sig(target: dict, cand: dict) -> str:
    """算一对(目标画像, 候选画像)的签名。画像变了签名就变,缓存据此失效。

    只把参与判定的锚点纳入哈希,id 之类的标识不算(id 不变但内容变要失效,内容不变但
    换个 id 不该失效——这里两边都是同一对,直接对内容排序序列化)。
    """
    def norm(d: dict) -> str:
        # 去掉 id/name 这类不影响判定的键,其余按 key 排序稳定序列化
        clean = {k: v for k, v in d.items() if k not in ("id", "name")}
        return json.dumps(clean, ensure_ascii=False, sort_keys=True, default=list)
    # 两个画像排序后拼接,使 sig 与"谁是 target"无关:同一对无论从哪个方向判,
    # 只要双方画像不变,sig 就一致,缓存可跨方向复用。
    parts = sorted([norm(target), norm(cand)])
    blob = parts[0] + "||" + parts[1]
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:32]


def _cache_get(db: Session, geek_id: str, person_id: int) -> MatchAiCache | None:
    return db.query(MatchAiCache).filter(
        MatchAiCache.geek_id == geek_id,
        MatchAiCache.person_id == person_id).first()


def _cache_put(db: Session, geek_id: str, person_id: int, sig: str, j: dict):
    """写入/更新一对的判定缓存(sig + 结果)。"""
    row = _cache_get(db, geek_id, person_id)
    if row:
        row.sig = sig
        row.verdict = j["verdict"]
        row.score = j["score"]
        row.reason = j["reason"]
    else:
        db.add(MatchAiCache(geek_id=geek_id, person_id=person_id, sig=sig,
                            verdict=j["verdict"], score=j["score"], reason=j["reason"]))
    db.commit()


def _judge_incremental(db: Session, target: dict, entries: list[dict],
                       rows: list[dict], row_key: str, force: bool = False) -> list[dict]:
    """增量判定核心:命中缓存(sig 一致)的直接用,只把新增/失效的发 AI,判完写回。

    entries: [{"geek_id":..,"person_id":..,"profile":{...}}],已含供 AI 的画像和这对的两个 id。
    rows/row_key: 用于把结果回填到 rows 并重排。force=True 时无视缓存全部重判。
    """
    judged: dict[str, dict] = {}       # profile_id -> 判定结果
    to_ask: list[dict] = []            # 缓存未命中/失效,需要发 AI 的画像
    sig_map: dict[str, tuple] = {}     # profile_id -> (geek_id, person_id, sig)
    for e in entries:
        pid = str(e["profile"]["id"])
        sig = _sig(target, e["profile"])
        sig_map[pid] = (e["geek_id"], e["person_id"], sig)
        cached = None if force else _cache_get(db, e["geek_id"], e["person_id"])
        if cached and cached.sig == sig:
            # 画像没变,直接用缓存,不再问 AI
            judged[pid] = {"verdict": cached.verdict or "存疑",
                           "score": cached.score or 0, "reason": cached.reason or ""}
        else:
            to_ask.append(e["profile"])
    # 只把没缓存/失效的发给 AI
    if to_ask:
        try:
            fresh = _call_ai(target, to_ask)
        except Exception as e:
            raise MatchAiError(f"AI 精判调用失败:{e}") from e
        expected = {str(p["id"]) for p in to_ask}
        missing = sorted(expected - set(fresh))
        if missing:
            raise MatchAiError(
                f"AI 精判返回不完整，缺少 {len(missing)} 个候选结果，请重试")
        for pid, j in fresh.items():
            judged[pid] = j
            if pid in sig_map:
                gid, per, sig = sig_map[pid]
                _cache_put(db, gid, per, sig, j)   # 新判定写回缓存
    return _apply_and_sort(rows, judged, key=row_key)


def ai_judge_for_person(db: Session, person: Person, rows: list[dict],
                        force: bool = False) -> list[dict]:
    """给简历库人员的一批同姓采集候选(rank 出的 rows)做 AI 精判,带缓存,回填并重排。

    rows 是 match_rank.rank_candidates_for_person 的结果(含 geek_id)。
    未配 key 时原样返回 rows;判过且画像没变的候选直接读缓存,只有新增/画像变的才问 AI。
    force=True 无视缓存全部重判。
    """
    if not rows:
        return rows
    if not settings.deepseek_api_key:
        raise MatchAiError("未配置 DEEPSEEK_API_KEY，无法执行 AI 精判")
    target = _person_profile(person)
    cand_map = {c.geek_id: c for c in db.query(Candidate).filter(
        Candidate.geek_id.in_([r["geek_id"] for r in rows])).all()}
    entries = []
    for r in rows:
        c = cand_map.get(r["geek_id"])
        if not c:
            continue
        prof = _cand_profile(c)          # profile["id"] 即 geek_id
        entries.append({"geek_id": r["geek_id"], "person_id": person.id, "profile": prof})
    return _judge_incremental(db, target, entries, rows, row_key="geek_id", force=force)


def ai_judge_for_candidate(db: Session, cand: Candidate, rows: list[dict],
                           force: bool = False) -> list[dict]:
    """给采集候选人的一批同姓简历库候选(rank 出的 rows)做 AI 精判,带缓存,回填并重排。

    rows 是 match_rank.rank_persons_for_candidate 的结果(含 person_id)。force=True 无视缓存。
    """
    if not rows:
        return rows
    if not settings.deepseek_api_key:
        raise MatchAiError("未配置 DEEPSEEK_API_KEY，无法执行 AI 精判")
    target = _cand_profile(cand)
    pmap = {p.id: p for p in db.query(Person).filter(
        Person.id.in_([r["person_id"] for r in rows])).all()}
    entries = []
    for r in rows:
        p = pmap.get(r["person_id"])
        if not p:
            continue
        prof = _person_profile(p)
        prof["id"] = str(p.id)           # profile["id"] 用 person_id 对齐回填
        entries.append({"geek_id": cand.geek_id, "person_id": p.id, "profile": prof})
    return _judge_incremental(db, target, entries, rows, row_key="person_id", force=force)


def attach_cached_for_person(db: Session, person: Person, rows: list[dict]) -> list[dict]:
    """【只读回填】给简历库人员的候选 rows,把已有的 AI 精判缓存填进 ai 字段并重排。

    不调 AI、不写库、不校验 sig:只要这对判过就把旧档位显示出来。用于普通打开匹配
    对话框时,让"已精判过的记录"直接显示历史档位,不必再点一次精判(你反馈的问题)。
    没判过的候选 ai 保持 None,前端显示空白;要刷新结果由用户点"重新精判"(force)。"""
    if not rows:
        return rows
    gids = [r["geek_id"] for r in rows]
    cached = {c.geek_id: c for c in db.query(MatchAiCache).filter(
        MatchAiCache.person_id == person.id,
        MatchAiCache.geek_id.in_(gids)).all()}
    judged = {}
    for r in rows:
        c = cached.get(r["geek_id"])
        if c:
            judged[str(r["geek_id"])] = {
                "verdict": c.verdict or "存疑", "score": c.score or 0,
                "reason": c.reason or ""}
    return _apply_and_sort_keep_none(rows, judged, key="geek_id")


def attach_cached_for_candidate(db: Session, cand: Candidate, rows: list[dict]) -> list[dict]:
    """【只读回填】给采集候选人的简历库候选 rows,把已有 AI 精判缓存填进 ai 字段并重排。
    语义同 attach_cached_for_person,方向相反(按 person_id 对齐)。"""
    if not rows:
        return rows
    pids = [r["person_id"] for r in rows]
    cached = {c.person_id: c for c in db.query(MatchAiCache).filter(
        MatchAiCache.geek_id == cand.geek_id,
        MatchAiCache.person_id.in_(pids)).all()}
    judged = {}
    for r in rows:
        c = cached.get(r["person_id"])
        if c:
            judged[str(r["person_id"])] = {
                "verdict": c.verdict or "存疑", "score": c.score or 0,
                "reason": c.reason or ""}
    return _apply_and_sort_keep_none(rows, judged, key="person_id")


def _apply_and_sort_keep_none(rows: list[dict], judged: dict, key: str) -> list[dict]:
    """回填 + 重排,但【未命中缓存的保持 ai=None】(区别于 _apply_and_sort 兜底为存疑)。

    只读回填场景要能区分"判过存疑"和"根本没判":前者显示存疑档位,后者显示空白。
    重排:判过的按(档位,分)降序排前,没判过的(ai=None)按原命中项顺序排在其后。"""
    for r in rows:
        j = judged.get(str(r[key]))
        r["ai"] = j if j else None
    # 判过的排前(有档位),没判过的维持相对顺序排后。用 (是否判过, 档位, 分) 排。
    rows.sort(key=lambda x: (
        1 if x.get("ai") else 0,
        _VERDICT_ORDER.get(x["ai"]["verdict"], 1) if x.get("ai") else -1,
        x["ai"]["score"] if x.get("ai") else -1), reverse=True)
    return rows


def _apply_and_sort(rows: list[dict], judged: dict, key: str) -> list[dict]:
    """把 AI 判定回填到每行的 ai 字段,再按(档位,分)降序重排。"""
    for r in rows:
        rid = str(r[key])
        j = judged.get(rid)
        if j:
            r["ai"] = j
        else:
            r["ai"] = {"verdict": "存疑", "score": 0, "reason": "AI 未覆盖"}
    rows.sort(key=lambda x: (_VERDICT_ORDER.get(x["ai"]["verdict"], 1),
                             x["ai"]["score"]), reverse=True)
    return rows
