"""BOSS 搜索接口响应解析。

基于真实抓包结构(接口 /wapi/zpitem/web/boss/search/geeks.json):
    zpData.geeks[].geekCard  -> 每个候选人
唯一键:encryptGeekId。字段名见下方 _parse_card。
"""
import json
from typing import Any, Optional


def parse_candidates(raw_body: str, keyword: str) -> list[dict]:
    """解析 geeks.json 响应体,返回标准化候选人 dict 列表。

    只认真实结构 zpData.geeks[].geekCard;解析失败返回空列表。
    """
    try:
        data = json.loads(raw_body)
    except (json.JSONDecodeError, TypeError):
        return []

    # 兼容:有的响应直接是 zpData,有的是完整 {code,zpData}
    zp = data.get("zpData") if isinstance(data, dict) else None
    if not zp:
        return []
    geeks = zp.get("geeks")
    if not isinstance(geeks, list):
        return []

    result = []
    for g in geeks:
        card = g.get("geekCard") if isinstance(g, dict) else None
        if not isinstance(card, dict):
            continue
        parsed = _parse_card(card, keyword)
        if parsed:
            result.append(parsed)
    return result


def _parse_card(c: dict, keyword: str) -> Optional[dict]:
    """把一个 geekCard 抽取成统一字段"""
    geek_id = c.get("encryptGeekId")
    if not geek_id:
        return None

    gender = {1: "男", 0: "女", 2: "女"}.get(c.get("gender"))

    return {
        "geek_id": str(geek_id),
        "name": c.get("name"),
        "age": None,  # 接口未直接给年龄,留空
        "gender": gender,
        "work_years": c.get("workYear"),
        "degree": c.get("highestDegreeName") or c.get("degreeName"),
        "school": c.get("eduSchool"),
        "major": c.get("eduMajor"),
        "expect_position": _nested_name(c.get("expect")),
        "expect_salary": c.get("salary"),
        "city": c.get("city"),
        "active_desc": c.get("activeDesc"),   # 活跃度(原 apply_status,改名消歧义)
        "company": _nested_name(c.get("current")),
        "advantage": _nested_name(c.get("geekDesc")),
        "match_tags": _join_list(c.get("matches")),
        "job_id": c.get("encryptJobId"),
        "keyword": keyword,
        "raw_json": json.dumps(c, ensure_ascii=False)[:60000],
    }


def _nested_name(obj: Any) -> Optional[str]:
    """expect/current/geekDesc 都是 {name: "...", ...} 结构,取 name"""
    if isinstance(obj, dict):
        v = obj.get("name")
        return v.strip() if isinstance(v, str) else v
    return None


def _join_list(v: Any) -> Optional[str]:
    """matches 是字符串数组,逗号拼接"""
    if isinstance(v, list) and v:
        return ",".join(str(x) for x in v)
    return None


# —— 候选人详情解析(点开候选人才触发的 geek/info 接口) ——
# 接口结构(实测,见 probe 样本):zpData.geekDetail 下:
#   geekBaseInfo   基本信息+完整自我描述 userDescription
#   geekWorkExpList 工作经历(公司/职位/起止/职责 responsibility)
#   geekProjExpList 项目经历(名称/角色/描述/起止)
#   geekEduExpList  教育经历(学校/专业/学历/标签如"211院校"/起止)
# 顶层还有 encryptGeekId,用来和列表卡片对应上。

def parse_detail(raw_body: str) -> Optional[dict]:
    """解析 geek/info 详情响应体,返回 {geek_id, detail} 结构。

    detail 是可直接 JSON 序列化的结构化 dict。解析失败返回 None。
    """
    try:
        data = json.loads(raw_body)
    except (json.JSONDecodeError, TypeError):
        return None
    zp = data.get("zpData") if isinstance(data, dict) else None
    if not isinstance(zp, dict):
        return None
    gd = zp.get("geekDetail")
    if not isinstance(gd, dict):
        return None

    geek_id = zp.get("encryptGeekId")
    if not geek_id:
        return None

    base = gd.get("geekBaseInfo") or {}
    detail = {
        "self_desc": base.get("userDescription") or base.get("userDesc"),
        "active_time": base.get("activeTimeDesc"),
        "age_desc": base.get("ageDesc"),
        "work_year_desc": base.get("workYearDesc"),
        "apply_status": base.get("applyStatusContent"),
        "work_exp": _work_list(gd.get("geekWorkExpList")),
        "proj_exp": _proj_list(gd.get("geekProjExpList")),
        "edu_exp": _edu_list(gd.get("geekEduExpList")),
    }
    return {"geek_id": str(geek_id), "detail": detail}


def _work_list(v: Any) -> list[dict]:
    """工作经历:公司/职位/起止/职责/亮点标签"""
    if not isinstance(v, list):
        return []
    out = []
    for w in v:
        if not isinstance(w, dict):
            continue
        out.append({
            "company": w.get("company"),
            "position": w.get("positionName"),
            "department": w.get("department"),
            "start": w.get("startYearMonStr"),
            "end": w.get("endYearMonStr"),
            "responsibility": w.get("responsibility"),
            "tags": w.get("workEmphasisList") if isinstance(
                w.get("workEmphasisList"), list) else [],
        })
    return out


def _proj_list(v: Any) -> list[dict]:
    """项目经历:名称/角色/描述/起止"""
    if not isinstance(v, list):
        return []
    out = []
    for p in v:
        if not isinstance(p, dict):
            continue
        out.append({
            "name": p.get("name"),
            "role": p.get("roleName"),
            "start": p.get("startYearMonStr"),
            "end": p.get("endYearMonStr"),
            "description": p.get("description"),
            "performance": p.get("performance"),
        })
    return out


def _edu_list(v: Any) -> list[dict]:
    """教育经历:学校/专业/学历/标签(如211院校)/起止"""
    if not isinstance(v, list):
        return []
    out = []
    for e in v:
        if not isinstance(e, dict):
            continue
        out.append({
            "school": e.get("school"),
            "major": e.get("major"),
            "degree": e.get("degreeName"),
            "start": e.get("startYearStr"),
            "end": e.get("endYearStr"),
            "tags": e.get("tags") if isinstance(e.get("tags"), list) else [],
        })
    return out
