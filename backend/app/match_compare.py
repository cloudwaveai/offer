"""采集候选人 ↔ 简历库人员 的【比对视图】数据组装。

前端点「查看」打开左右两栏对照面板,一次拿全:
  - anchors: 锚点对照行(姓/学校/专业/公司/年龄/毕业年/城市/期望),逐项给
    left/right 值 + status(same 吻合 / diff 矛盾 / miss 缺失),让人一眼看异同;
  - left_full: 采集候选人完整信息(卡片字段 + detail_json 的优势/工作/项目/教育);
  - right_full: 简历库归纳全文(固定字段 + sections)。

只组装、不判定同一人——判定交给 AI 精判和人工。锚点 status 只做【机械对比】:
两值都空=miss,子串命中/集合有交集=same,都有值又对不上=diff。语义对齐(北大=北京大学)
不在这里做(那是 AI 的活),这里如实呈现两边写了什么。
"""
import json

from sqlalchemy.orm import Session

from . import crypto, match_candidate as mc
from .models import Candidate, Person


def _detail(cand: Candidate) -> dict:
    """解析 detail_json,兼容嵌套 {detail:{...}} 与平铺两种。"""
    if not cand.detail_json:
        return {}
    try:
        raw = json.loads(cand.detail_json) or {}
    except (json.JSONDecodeError, TypeError):
        return {}
    inner = raw.get("detail")
    return inner if isinstance(inner, dict) else raw


def _cand_full(cand: Candidate) -> list[dict]:
    """采集候选人完整信息,组装成 [{title, items[]}] 供左栏展示。"""
    d = _detail(cand)
    blocks: list[dict] = []
    # 基本卡片信息
    base = []
    for label, val in [
        ("性别", cand.gender), ("年龄", cand.age), ("工作年限", cand.work_years),
        ("学历", cand.degree), ("学校", cand.school), ("专业", cand.major),
        ("城市", cand.city), ("期望职位", cand.expect_position),
        ("期望薪资", cand.expect_salary), ("当前公司职位", cand.company),
        ("活跃度", cand.active_desc), ("求职状态", cand.job_seek_status),
    ]:
        if val not in (None, "", 0):
            base.append(f"{label}: {val}")
    if base:
        blocks.append({"title": "基本信息", "items": base})
    if cand.advantage:
        blocks.append({"title": "个人优势", "items": [cand.advantage]})
    if cand.match_tags:
        blocks.append({"title": "匹配标签", "items": [cand.match_tags]})
    # detail_json 深度内容
    if d.get("self_desc"):
        blocks.append({"title": "自我描述", "items": [d["self_desc"]]})
    work_items = []
    for w in (d.get("work_exp") or []):
        head = " | ".join(str(x) for x in [
            w.get("company"), w.get("position"),
            f"{w.get('start', '')}-{w.get('end', '')}".strip("-")] if x)
        resp = w.get("responsibility") or ""
        work_items.append((head + ("\n" + resp if resp else "")).strip())
    if work_items:
        blocks.append({"title": "工作经历", "items": work_items})
    proj_items = []
    for p in (d.get("proj_exp") or []):
        head = " | ".join(str(x) for x in [p.get("name"), p.get("role")] if x)
        desc = p.get("description") or ""
        proj_items.append((head + ("\n" + desc if desc else "")).strip())
    if proj_items:
        blocks.append({"title": "项目经历", "items": proj_items})
    edu_items = []
    for e in (d.get("edu_exp") or []):
        edu_items.append(" | ".join(str(x) for x in [
            e.get("school"), e.get("major"), e.get("degree"),
            f"{e.get('start', '')}-{e.get('end', '')}".strip("-")] if x))
    if edu_items:
        blocks.append({"title": "教育经历", "items": edu_items})
    return blocks


def _person_full(person: Person) -> list[dict]:
    """简历库人员归纳结果,组装成 [{title, items[]}] 供右栏展示(固定字段 + sections)。"""
    from . import summarize
    try:
        s = json.loads(person.resume_summary) if person.resume_summary else {}
    except (json.JSONDecodeError, TypeError):
        s = {}
    blocks: list[dict] = []
    base = []
    for f in summarize.FIXED_FIELDS:
        v = str(s.get(f["key"]) or "").strip()
        if v:
            base.append(f'{f["label"]}: {v}')
    if base:
        blocks.append({"title": "基本信息", "items": base})
    sections = s.get("sections") or []
    for sec in sections:
        if isinstance(sec, dict) and sec.get("title") and sec.get("items"):
            items = [str(x) for x in sec["items"] if str(x).strip()]
            if items:
                blocks.append({"title": str(sec["title"]), "items": items})
    if not sections:
        # 历史归纳结构兼容：部署新版后、全库重新归纳前仍能看到原教育/工作正文。
        for title, keys in [
            ("教育经历", ("education", "education_background", "edu_exp")),
            ("工作经历", ("work", "work_experience", "work_history", "employment")),
        ]:
            items = []
            for key in keys:
                items.extend(mc._as_lines(s.get(key)))
            if items:
                blocks.append({"title": title, "items": items})
    return blocks


def _anchor_row(label, left, right, status) -> dict:
    """一条锚点对照。status: same 吻合 / diff 矛盾 / miss 一边或两边缺。"""
    return {"label": label, "left": str(left or "") or "-",
            "right": str(right or "") or "-", "status": status}


def _cmp_text(left: str, right_lines) -> str:
    """采集侧短词是否子串命中简历侧任意整句。都空 miss,命中 same,否则 diff。"""
    lv = mc._norm(left)
    rvs = [mc._norm(x) for x in (right_lines or []) if str(x).strip()]
    if not lv and not rvs:
        return "miss"
    if not lv or not rvs:
        return "miss"   # 一边没有,无从对比,不算矛盾
    for r in rvs:
        if lv in r or r in lv:
            return "same"
    return "diff"


def _cmp_any(left_values, right_lines) -> str:
    """左侧多值逐项比较；任一学校/公司命中即算吻合，而不是先拼接后整体比较。"""
    lvs = [mc._norm(x) for x in (left_values or []) if str(x).strip()]
    rvs = [mc._norm(x) for x in (right_lines or []) if str(x).strip()]
    if not lvs or not rvs:
        return "miss"
    for lv in lvs:
        for rv in rvs:
            if lv in rv or rv in lv:
                return "same"
    return "diff"


def build_compare(db: Session, cand: Candidate, person: Person) -> dict:
    """组装比对包:锚点对照行 + 两边完整信息。"""
    cfp = mc._candidate_fingerprint(cand)
    pfp = mc._person_fingerprint(person)
    anchors = []
    # 姓
    cs, ps = cfp["surname"], pfp["surname"]
    anchors.append(_anchor_row("姓", cs, ps, "same" if (cs and cs == ps) else
                               ("miss" if not cs or not ps else "diff")))
    # 学校:采集学校集合 vs 简历教育整句
    school_txt = "、".join(sorted(cfp["schools"])) if cfp["schools"] else ""
    anchors.append(_anchor_row(
        "学校", school_txt, "；".join(pfp.get("edu_lines") or []),
        _cmp_any(cfp["schools"], pfp.get("edu_lines"))))
    # 公司:采集公司集合 vs 简历工作整句
    comp_txt = "、".join(sorted(cfp["companies"])) if cfp["companies"] else ""
    anchors.append(_anchor_row(
        "公司", comp_txt, "；".join(pfp.get("work_lines") or []),
        _cmp_any(cfp["companies"], pfp.get("work_lines"))))
    # 专业(采集专业 vs 简历求职意向兜底,弱信号)
    anchors.append(_anchor_row(
        "专业/意向", cfp["major"], pfp["major"],
        _cmp_text(cfp["major"], [pfp["major"]] if pfp["major"] else [])))
    # 毕业年:集合交集
    cy, py = cfp["grad_years"], pfp["grad_years"]
    anchors.append(_anchor_row(
        "毕业年", "、".join(sorted(cy)), "、".join(sorted(py)),
        "same" if (cy & py) else ("miss" if not cy or not py else "diff")))
    # 年龄:相差 ≤1 算 same
    ca, pa = cfp["age"], pfp["age"]
    anchors.append(_anchor_row(
        "年龄", ca, pa,
        "same" if (ca and pa and abs(ca - pa) <= 1) else
        ("miss" if not ca or not pa else "diff")))
    return {
        "anchors": anchors,
        "left_full": _cand_full(cand),
        "right_full": _person_full(person),
    }
