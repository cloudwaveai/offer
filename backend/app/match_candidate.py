"""采集候选人 ↔ 简历库人员 的内容指纹匹配。

背景(实证):BOSS 的 encryptGeekId 会话相关、不稳定,且采集到的姓名是脱敏的
"张**"(只有姓)。所以不能靠 id、也不能只靠姓名匹配,必须用"内容指纹"——
姓 + 学校 + 专业 + 毕业年 + 公司 + 年龄 组合起来近乎唯一。

简化后的做法(不打分、不调 AI,交给人工看):
1. 两边各抽一个指纹 dict(_candidate_fingerprint / _person_fingerprint);
2. match_hits() 列出两者命中的项(姓一致是必要门槛),命中越多越可能同一人;
3. rank_* 遍历对面库,按命中项数量降序列出候选。
最终是否关联完全由人工在页面确认,本模块只把"像的"摆出来。
"""
import json
import re

from sqlalchemy.orm import Session

from . import crypto
from .models import Candidate, Person


def _norm(s) -> str:
    """归一化:转字符串、去首尾空白、转小写。用于宽松比较。"""
    if not s:
        return ""
    return str(s).strip().lower()


def _year(s) -> str:
    """从任意字符串里抠 4 位年份(毕业年、起止年用)。抠不到返回空串。"""
    m = re.search(r"(19|20)\d{2}", str(s or ""))
    return m.group(0) if m else ""


def _age_num(s) -> int:
    """从 '26岁' / 26 / '26' 里抠年龄整数。抠不到返回 0。"""
    if s is None:
        return 0
    m = re.search(r"\d{1,2}", str(s))
    return int(m.group(0)) if m else 0


def _surname(name: str) -> str:
    """取姓氏:采集侧是 '张**' 取首字;简历侧真名取首字。复姓暂按单字(够用)。"""
    n = (name or "").strip()
    if not n:
        return ""
    # 去掉脱敏星号后取第一个汉字
    n = n.replace("*", "").replace("＊", "")
    return n[0] if n else ""


def _detail(cand: Candidate) -> dict:
    """解析 Candidate.detail_json(点开详情才有,结构见 parser.parse_detail)。"""
    if not cand.detail_json:
        return {}
    try:
        return json.loads(cand.detail_json) or {}
    except (json.JSONDecodeError, TypeError):
        return {}


def _candidate_fingerprint(cand: Candidate) -> dict:
    """从采集候选人抽指纹。学校/公司用集合(列表+详情经历合并),便于交集匹配。"""
    d = _detail(cand)
    # 学校:卡片 school + 详情教育经历里所有学校
    schools = set()
    if cand.school:
        schools.add(_norm(cand.school))
    grad_years = set()
    for e in (d.get("edu_exp") or []):
        if e.get("school"):
            schools.add(_norm(e["school"]))
        if e.get("end"):
            y = _year(e["end"])
            if y:
                grad_years.add(y)
    # 公司:卡片 company(含"公司·职位",取公司段) + 详情工作经历公司
    companies = set()
    if cand.company:
        companies.add(_norm(cand.company.split("·")[0]))
    for w in (d.get("work_exp") or []):
        if w.get("company"):
            companies.add(_norm(w["company"]))
    # 年龄:卡片 age(采集常为空)或详情 age_desc
    age = cand.age or _age_num(d.get("age_desc"))
    return {
        "surname": _surname(cand.name),
        "schools": {s for s in schools if s},
        "major": _norm(cand.major),
        "companies": {c for c in companies if c},
        "grad_years": grad_years,
        "age": age,
    }


def _summary(person: Person) -> dict:
    """解析 Person.resume_summary(DeepSeek 归纳出的结构化 JSON 字符串)。"""
    if not person.resume_summary:
        return {}
    try:
        return json.loads(person.resume_summary) or {}
    except (json.JSONDecodeError, TypeError):
        return {}


def _person_real_name(person: Person) -> str:
    """解密真名;失败或没有则回退花名。"""
    try:
        rn = crypto.decrypt(person.real_name) if person.real_name else ""
    except Exception:
        rn = ""
    return rn or (person.name or "")


def _as_lines(value) -> list[str]:
    """把历史归纳字段的字符串/数组/对象稳妥展开成可匹配文本行。"""
    if value in (None, "", [], {}):
        return []
    if isinstance(value, str):
        return [value] if value.strip() else []
    if isinstance(value, list):
        out = []
        for item in value:
            out.extend(_as_lines(item))
        return out
    if isinstance(value, dict):
        # 旧版经历常是一条 dict；把非空值拼成一行，保留学校/公司/时间等锚点。
        vals = [str(v).strip() for v in value.values()
                if v not in (None, "", [], {}) and str(v).strip()]
        return [" | ".join(vals)] if vals else []
    return [str(value).strip()] if str(value).strip() else []


def _section_items(s: dict, *keywords, legacy_keys=()) -> list[str]:
    """从新版 sections 里挑出标题含任一关键词的段,合并其 items。

    新结构 summary 不再有固定的 education/work 字段,内容都在 sections=[{title,items}]。
    这里按标题关键词(如"教育""学校"/"工作""经历")归拢出对应内容行,供指纹匹配用。
    """
    out: list[str] = []
    for sec in (s.get("sections") or []):
        if not isinstance(sec, dict):
            continue
        title = str(sec.get("title") or "")
        if any(k in title for k in keywords):
            for it in (sec.get("items") or []):
                if str(it).strip():
                    out.append(str(it))
    # 新结构上线前的记录仍可能使用固定 education/work 等字段。兼容读取，避免部署后
    # 在用户手动全库重归纳前学校/公司锚点突然全部消失。
    for key in legacy_keys:
        out.extend(_as_lines(s.get(key)))
    return out


def _person_fingerprint(person: Person) -> dict:
    """从简历库人员抽指纹。姓取真名首字;学校/公司/年龄从 resume_summary 里抽。"""
    s = _summary(person)
    edu_lines = _section_items(
        s, "教育", "学校", "学历",
        legacy_keys=("education", "education_background", "edu_exp"))
    # 不再用过宽的“经历”：它会把教育经历、项目经历都误当成工作经历。
    work_lines = _section_items(
        s, "工作", "任职", "职业", "就业", "实习",
        legacy_keys=("work", "work_experience", "work_history", "employment"))
    # 教育背景:每条整句里含学校名,做集合匹配时用整句 + 抠年份
    schools = set()
    grad_years = set()
    for line in edu_lines:
        schools.add(_norm(line))
        y = _year(line)
        if y:
            grad_years.add(y)
    # 工作经历:每条整句含公司名
    companies = set()
    for line in work_lines:
        companies.add(_norm(line))
    return {
        "surname": _surname(_person_real_name(person)),
        "schools": {s for s in schools if s},
        "major": _norm(s.get("job_intention")),  # 简历专业无独立字段,弱用求职意向兜底
        "companies": {c for c in companies if c},
        "grad_years": grad_years,
        "age": _age_num(s.get("age")),
        "edu_lines": edu_lines,   # 供 school 子串匹配用原文(来自 sections)
        "work_lines": work_lines,
    }


def _set_hit(cand_set: set, person_lines) -> bool:
    """采集侧的短词(学校名/公司名)是否作为子串出现在简历侧的整句里。

    简历侧 resume_summary 的 education/work 是整句(含学校/公司+其它),采集侧是
    干净的学校名/公司名,所以用"采集短词 ⊂ 简历整句"判断,比精确相等更稳。
    """
    lines = [_norm(x) for x in (person_lines or [])]
    for c in cand_set:
        if not c:
            continue
        for ln in lines:
            if c in ln or ln.find(c) >= 0:
                return True
    return False


def match_hits(cand_fp: dict, person_fp: dict) -> list[str]:
    """列出两个指纹命中的项(中文明细)。姓不一致直接返回空(不是候选)。

    不打分:命中项越多,越可能是同一人,排序时按命中数量降序即可。
    人工看命中了哪些项来决定绑不绑,比一个笼统的分数更好判断。
    """
    hits: list[str] = []
    cs, ps = cand_fp["surname"], person_fp["surname"]
    if not cs or not ps or cs != ps:
        return hits          # 姓不同,不作为候选
    hits.append(f"姓一致({cs})")
    # 学校:采集学校名 作为子串命中简历教育整句
    if _set_hit(cand_fp["schools"], person_fp.get("edu_lines")):
        hits.append("学校匹配")
    # 专业:采集专业子串命中简历求职意向(弱信号,聊胜于无)
    if cand_fp["major"] and person_fp["major"] and (
            cand_fp["major"] in person_fp["major"]
            or person_fp["major"] in cand_fp["major"]):
        hits.append("专业匹配")
    # 公司:采集公司名 作为子串命中简历工作整句
    if _set_hit(cand_fp["companies"], person_fp.get("work_lines")):
        hits.append("公司匹配")
    # 毕业年:两边年份集合有交集
    if cand_fp["grad_years"] & person_fp["grad_years"]:
        hits.append("毕业年一致")
    # 年龄:两边都有且相差 ≤1
    if cand_fp["age"] and person_fp["age"] and abs(cand_fp["age"] - person_fp["age"]) <= 1:
        hits.append("年龄相近")
    return hits
