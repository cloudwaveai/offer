"""泄密校验:候选人绑定简历库人员后,AI 校验其采集到的简历里是否【同时】出现了
我方相关企业名(半糖去冰/环平/叮咚/海力/鼎盛/云启星)与行业词「保险」——两者
同时出现才视为泄密(会暴露"某企业是保险公司"这层不宜公开的关系);只出现一边不算。

复用 summarize.py 的 DeepSeek 调用方式(OpenAI 兼容、JSON 输出、只从 settings
读凭证)。校验对象:优先详细内容(Candidate.detail_json 里的自我描述/工作/项目
经历),没详情就退回简要字段(advantage 个人优势 + 期望职位等卡片字段)。

结论分三档:
    leak    任一企业名 与「保险」同时出现 → 判泄密(leak_queue 会通报所有群)
    suspect 两者都在但某个隐约提及、无法确定,需人工复核
    clean   只出现企业名、或只出现「保险」、或都没出现
config.leak_keywords 可追加额外敏感词,一并核查。
"""
import json

import httpx

from .config import settings

# —— 校验目标 —— 我方相关企业名 + 行业词「保险」不能一起出现。
# 背景:下列企业都是我方相关公司,我们不希望外界知道它们其实是做保险行业的。
# 所以员工简历里一旦出现【任一企业名】+【保险】的组合,就等于把"某企业=保险公司"
# 这层关系暴露了,构成泄密,须报警通报。单独出现企业名、或单独出现「保险」都不算。
_COMPANY_KEYWORDS = ("半糖去冰", "环平", "叮咚", "海力", "鼎盛", "云启星")
_INDUSTRY_KEYWORD = "保险"


def _build_prompt(content: str) -> tuple[str, str]:
    """构造 system / user 两段提示。返回 (system, user)。

    核心任务:检测简历里是否【同时】出现任一企业名 + 行业词「保险」。
    额外的 leak_keywords(config 配的)一并作为敏感词核查。
    """
    company_set = set(_COMPANY_KEYWORDS) | {_INDUSTRY_KEYWORD}
    extra = [k for k in settings.leak_keyword_list if k not in company_set]
    extra_hint = ""
    if extra:
        extra_hint = ("\n此外,以下敏感词出现也要在 hits 中列出并判为泄密:\n"
                      + "、".join(extra) + "\n")
    company_line = "、".join(f"「{k}」" for k in _COMPANY_KEYWORDS)
    system = (
        "你是企业信息安全审计助手,负责甄别员工简历是否泄露了公司的敏感信息。\n"
        f"下列企业都是我方相关公司:{company_line}。我们不希望外界知道它们其实是"
        "做保险行业的。\n"
        "因此,你的核心任务是检查这份简历里是否【同时】出现了:\n"
        f"  (A) 上述任意一个企业名(含明显的变体/简称/同义写法),以及\n"
        f"  (B) 行业词「{_INDUSTRY_KEYWORD}」(含明显的变体/同义写法,如保险公司、"
        "寿险、财险、保险经纪等)。\n"
        "只有当 (A) 和 (B) 【都】出现时,才意味着把\"该企业是保险公司\"这层关系"
        "暴露了,判定为泄露。只出现企业名、或只出现「保险」,都不算泄露。\n"
        + extra_hint +
        "\n判定规则:\n"
        "1. 任一企业名 与「保险」同时出现 → verdict = \"leak\"。\n"
        "2. 两者都出现,但其中某个只是隐约提及、无法确定 → verdict = \"suspect\"。\n"
        "3. 只出现企业名、或只出现「保险」、或都没出现 → verdict = \"clean\"。\n"
        "输出规则:\n"
        "1. 严格只输出 JSON,不要任何解释、不要 markdown 代码块标记。\n"
        "2. hits 是字符串数组,逐条列出命中的企业名和「保险」及其出现的上下文原文;"
        "没有就空数组。不要编造原文没有的内容。\n"
        "3. reason 用一段中文说明判断依据(命中了哪个企业名、哪里出现「保险」)。\n"
        "输出 JSON 结构:\n"
        "{\n"
        '  "verdict": "leak|suspect|clean",\n'
        '  "hits": ["命中的关键词及上下文"],\n'
        '  "reason": "判定理由"\n'
        "}"
    )
    user = f"以下是待审查的简历内容:\n\n{content}"
    return system, user


def build_candidate_content(cand) -> tuple[str, str]:
    """从采集候选人组装待校验文本。返回 (content, source)。

    source: "detail"=用了详细内容(detail_json),"brief"=只有简要字段。
    优先详细:详情里的自我描述、工作经历职责、项目描述与业绩,是泄密高发区。
    """
    detail = {}
    if cand.detail_json:
        try:
            detail = json.loads(cand.detail_json) or {}
        except (json.JSONDecodeError, TypeError):
            detail = {}
    d = detail.get("detail") if isinstance(detail.get("detail"), dict) else detail

    parts: list[str] = []
    used_detail = False
    if d:
        if d.get("self_desc"):
            parts.append(f"【自我描述】\n{d['self_desc']}")
            used_detail = True
        for w in (d.get("work_exp") or []):
            seg = "、".join(str(x) for x in [
                w.get("company"), w.get("department"), w.get("position"),
                w.get("start"), w.get("end")] if x)
            resp = w.get("responsibility") or ""
            tags = "、".join(w.get("tags") or [])
            block = f"【工作经历】{seg}"
            if resp:
                block += f"\n职责:{resp}"
            if tags:
                block += f"\n亮点:{tags}"
            parts.append(block)
            used_detail = True
        for p in (d.get("proj_exp") or []):
            seg = "、".join(str(x) for x in [
                p.get("name"), p.get("role"), p.get("start"), p.get("end")] if x)
            desc = p.get("description") or ""
            perf = p.get("performance") or ""
            block = f"【项目经历】{seg}"
            if desc:
                block += f"\n描述:{desc}"
            if perf:
                block += f"\n业绩:{perf}"
            parts.append(block)
            used_detail = True

    if used_detail:
        return "\n\n".join(parts), "detail"

    # 没详情:退回简要字段(卡片信息)
    brief = []
    if cand.company:
        brief.append(f"当前公司·职位:{cand.company}")
    if cand.expect_position:
        brief.append(f"期望职位:{cand.expect_position}")
    if cand.advantage:
        brief.append(f"个人优势:{cand.advantage}")
    if cand.match_tags:
        brief.append(f"标签:{cand.match_tags}")
    return "\n".join(brief), "brief"


def check_leak(content: str) -> dict:
    """调 DeepSeek 做泄密校验。返回 {verdict, hits, reason}。

    未配 API key 或调用失败会抛异常,由调用方(队列)捕获置 failed。
    """
    text = (content or "").strip()
    if not text:
        raise ValueError("待校验内容为空")
    if not settings.deepseek_api_key:
        raise RuntimeError("未配置 DEEPSEEK_API_KEY,无法调用 AI 校验")

    system, user = _build_prompt(text)
    from .ai_client import generate_json
    parsed = generate_json(system, user, max_tokens=10000, timeout=120, scene='leak_check')
    return _normalize(parsed)


def _parse_json_loose(s: str) -> dict:
    """宽松解析模型返回的 JSON:先直接 parse,失败则剥掉 markdown 代码块围栏再试,
    再失败就从首个 { 到末个 } 截取。都失败抛异常并带上原文片段,便于排查。"""
    s = (s or "").strip()
    if not s:
        raise ValueError("AI 返回内容为空(可能被内容审核拦截或模型异常)")
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        pass
    # 剥掉 ```json ... ``` 或 ``` ... ``` 围栏
    t = s
    if t.startswith("```"):
        t = t.split("\n", 1)[-1]        # 去掉首行 ```json
        if t.endswith("```"):
            t = t[:-3]
        t = t.strip()
        try:
            return json.loads(t)
        except json.JSONDecodeError:
            pass
    # 最后尝试:截取第一个 { 到最后一个 }
    i, j = s.find("{"), s.rfind("}")
    if i >= 0 and j > i:
        try:
            return json.loads(s[i:j + 1])
        except json.JSONDecodeError:
            pass
    raise ValueError(f"AI 返回非 JSON,无法解析:{s[:200]}")


def _normalize(data: dict) -> dict:
    """规整 AI 返回:verdict 收敛到三档,hits 转字符串数组,reason 转字符串。"""
    verdict = str(data.get("verdict", "")).strip().lower()
    if verdict not in ("leak", "suspect", "clean"):
        verdict = "suspect"   # 模型给了意外值,保守当存疑,交人工看
    raw_hits = data.get("hits")
    if isinstance(raw_hits, list):
        hits = [str(x).strip() for x in raw_hits if str(x).strip()]
    elif isinstance(raw_hits, str) and raw_hits.strip():
        hits = [raw_hits.strip()]
    else:
        hits = []
    reason = str(data.get("reason", "")).strip()
    return {"verdict": verdict, "hits": hits, "reason": reason}
