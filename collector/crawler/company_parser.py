"""BOSS 企业(品牌)在招岗位接口解析。

基于真实抓包结构(接口 /wapi/zpgeek/brand/job/querylist.json):
    zpData.jobList[]   -> 每个在招岗位
    zpData.hasMore     -> 是否还有下一页(翻页终止判据)
    zpData.jobCount    -> 该品牌真实在招岗位总数(实测和页面显示一致)
唯一键:encryptJobId。品牌唯一键:encryptBrandId(从公司主页 URL 拿)。

这条线是【企业视角】,和候选人采集(parser.py 的 geeks.json)是两条独立数据线。
只认真实结构,解析失败返回空,绝不凭空造字段。
"""
import hashlib
import json
from typing import Any, Optional

# 职位类型(positionLv1)分类表(实测,对应公司主页"职位类型"那一行)。
# 传给接口 positionLv1 参数即可只拉该类型岗位。code="0"/"" = 全部。
# 数量会随时间变,这里只固定 名称->code 的映射(code 是稳定的)。
POSITION_TYPES = {
    "技术": "100000",
    "产品": "110000",
    "设计": "120000",
    "客服/运营": "130000",
    "市场/公关/广告": "140000",
    "人力/财务/行政": "150000",
    "销售": "160000",
    "直播/影视/传媒": "170000",
    "金融": "180000",
    "教育培训": "190000",
    "其他": "200000",
    "医疗健康": "210000",
    "房地产/建筑": "220000",
    "供应链/物流": "240000",
    "采购/贸易": "250000",
    "咨询/翻译/法律": "260000",
    "旅游": "280000",
    "服务业": "290000",
    "生产制造": "300000",
    "高级管理": "310000",
    "农/林/牧/渔": "400000",
}


def resolve_position(v: str) -> str:
    """把用户传的职位类型(中文名或 code)统一成 positionLv1 的 code。

    空 / "全部" / "0" -> "" (不筛,拉全部)。中文名查表;已是数字 code 原样返回。
    """
    v = (v or "").strip()
    if not v or v in ("全部", "0"):
        return ""
    if v in POSITION_TYPES:
        return POSITION_TYPES[v]
    return v  # 认为已是 code


def parse_jobs_from_state(state_body: str) -> Optional[dict]:
    """解析页面全局变量 __BOSSCOMPANY__.data[0](SSR 直出的岗位数据)。

    实测(2026-07-16):企业招聘页是服务端直出,岗位数据不走 querylist.json,而在
    window.__BOSSCOMPANY__.data[0] 里:jobList(岗位数组,字段名与接口一致)、
    totalCount(该分类总岗位数)、currentPage(当前页)。字段结构和 _parse_job 完全
    兼容。这是新的唯一采集入口(导航到分类 URL → 读这个变量)。

    传入 eval 取回的 data[0] 的 JSON 串。返回结构同 parse_jobs,失败返回 None。
    """
    try:
        d = json.loads(state_body)
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(d, dict):
        return None
    raw_list = d.get("jobList")
    if not isinstance(raw_list, list):
        return None
    jobs, brand_id, brand_name = [], "", ""
    for j in raw_list:
        parsed = _parse_job(j)
        if parsed:
            jobs.append(parsed)
            if not brand_id:
                brand_id, brand_name = parsed["brand_id"], parsed["brand_name"]
    total = int(d.get("totalCount") or 0)
    cur_page = int(d.get("currentPage") or 1)
    return {
        "jobs": jobs,
        "job_count": total,
        "current_page": cur_page,
        "brand_id": brand_id,
        "brand_name": brand_name,
    }


def parse_jobs_from_data0(d0: dict) -> Optional[dict]:
    """解析本地还原出的 data[0](见 bosscompany_eval)。这是【新的唯一入口】。

    实测数据地图(2026-07-20):岗位/分类/分页都在 data[0].brandJobInfo 下:
      brandJobInfo.jobList      岗位数组(字段名与 _parse_job 兼容)
      brandJobInfo.positionList 该公司真实分类(name/code/count,准确)
      brandJobInfo.jobCount/totalCount/hasMore/… 分页与总数
    顶层也有 jobList(等同 brandJobInfo.jobList),但分类/总数只在 brandJobInfo 下,
    所以统一从 brandJobInfo 取,避免读到顶层没有的字段(老 bug:positionList 读空)。

    JD 正文在 data[0].jobDetail.jobInfo.postDescription,但只含【当前选中岗位】一条,
    这里把它回填到 jobList 里 encryptJobId 匹配的那条(顺带白捡一条 JD)。

    返回结构同 parse_jobs,失败返回 None。
    """
    if not isinstance(d0, dict):
        return None
    bji = d0.get("brandJobInfo")
    if not isinstance(bji, dict):
        return None
    raw_list = bji.get("jobList")
    if not isinstance(raw_list, list):
        return None
    jobs, brand_id, brand_name = [], "", ""
    for j in raw_list:
        parsed = _parse_job(j)
        if parsed:
            jobs.append(parsed)
            if not brand_id:
                brand_id, brand_name = parsed["brand_id"], parsed["brand_name"]
    # 白捡当前选中岗位的 JD 正文,回填到对应岗位
    _backfill_current_jd(jobs, d0)
    return {
        "jobs": jobs,
        "has_more": bool(bji.get("hasMore")),
        "job_count": int(bji.get("jobCount") or bji.get("totalCount") or 0),
        "current_page": int(d0.get("currentPage") or 1),
        "brand_id": brand_id,
        "brand_name": brand_name,
        "position_list": _parse_position_list(bji.get("positionList")),
    }


def _backfill_current_jd(jobs: list, d0: dict) -> None:
    """把 data[0].jobDetail.jobInfo.postDescription 回填到匹配的岗位(白捡一条 JD)。

    列表页只带当前选中岗位的详情,靠 encryptId 匹配 jobList 里的 job_id。
    没匹配上就算了(不硬塞),采详情阶段再逐个补齐。
    """
    ji = ((d0.get("jobDetail") or {}).get("jobInfo") or {})
    pd = ji.get("postDescription")
    if not pd:
        return
    jid = str(ji.get("encryptId") or ji.get("encryptJobId") or "")
    if not jid:
        return
    for jb in jobs:
        if jb.get("job_id") == jid:
            jb["post_description"] = pd
            break


def parse_jobs(raw_body: str) -> Optional[dict]:
    """解析 brand/job/querylist.json 响应体。

    返回 {jobs: [...], has_more: bool, job_count: int, brand_id, brand_name},
    解析失败返回 None。上层据此判断是否翻下一页。
    """
    try:
        data = json.loads(raw_body)
    except (json.JSONDecodeError, TypeError):
        return None
    zp = data.get("zpData") if isinstance(data, dict) else None
    if not isinstance(zp, dict):
        return None
    raw_list = zp.get("jobList")
    if not isinstance(raw_list, list):
        return None

    jobs = []
    brand_id = ""
    brand_name = ""
    for j in raw_list:
        parsed = _parse_job(j)
        if parsed:
            jobs.append(parsed)
            # 品牌信息挂在每条岗位上,取第一条即可(同品牌下都一样)
            if not brand_id:
                brand_id = parsed["brand_id"]
                brand_name = parsed["brand_name"]

    return {
        "jobs": jobs,
        "has_more": bool(zp.get("hasMore")),
        "job_count": zp.get("jobCount") or 0,
        "brand_id": brand_id,
        "brand_name": brand_name,
        # 该企业真实职位分类(带每类岗位数),给前端加关注时选真实职类用。
        # 第一页就是全量分类,后续页一样,上层取第一页的即可。
        "position_list": _parse_position_list(zp.get("positionList")),
    }


def _parse_position_list(raw: Any) -> list:
    """解析 positionList 成 [{code, name, count}]。

    过滤掉 code="0"(全部,前端自己有"全部"选项,不用存)和无 code 的。
    子分类 subLevelModelList 暂不用,只取一级职类。
    """
    if not isinstance(raw, list):
        return []
    out = []
    for p in raw:
        if not isinstance(p, dict):
            continue
        code = str(p.get("code") or "").strip()
        if not code or code == "0":  # "0"=全部,跳过
            continue
        out.append({
            "code": code,
            "name": p.get("name") or "",
            "count": int(p.get("count") or 0),
        })
    return out


def _parse_job(j: Any) -> Optional[dict]:
    """把一条 jobList 元素抽成统一字段。encryptJobId 缺失则跳过。"""
    if not isinstance(j, dict):
        return None
    job_id = j.get("encryptJobId")
    if not job_id:
        return None

    labels = _join_list(j.get("jobLabels"))
    skills = _join_list(j.get("skills"))
    welfare = _join_list(j.get("welfareList"))

    item = {
        "job_id": str(job_id),
        "job_name": j.get("jobName") or "",
        "salary_desc": j.get("salaryDesc") or "",
        "city_name": j.get("cityName") or "",
        "area_district": j.get("areaDistrict") or "",
        "business_district": j.get("businessDistrict") or "",
        "experience": j.get("jobExperience") or "",
        "degree": j.get("jobDegree") or "",
        "labels": labels,
        "skills": skills,
        "welfare": welfare,
        "boss_id": j.get("encryptBossId") or "",
        "boss_name": j.get("bossName") or "",
        "boss_title": j.get("bossTitle") or "",
        "valid_status": j.get("jobValidStatus"),
        "brand_id": str(j.get("encryptBrandId") or ""),
        "brand_name": j.get("brandName") or "",
        # 拼详情页 URL / 后续采 JD 正文要用(列表元素自带,详情阶段据此导航)
        "security_id": j.get("securityId") or "",
        "lid": j.get("lid") or "",
        # JD 正文:列表页多数为空(只有当前选中岗位在 jobDetail 里带),
        # 采详情阶段回填。有就带上,没有留空串。
        "post_description": j.get("postDescription") or "",
    }
    # JD 指纹:薪资/经验/学历/标签/技能/福利 拼起来做哈希。
    # diff 时用它判"薪资或JD改动"——指纹变了就是这个岗位内容改了。
    item["jd_fingerprint"] = _fingerprint(item)
    return item


def _fingerprint(item: dict) -> str:
    """把决定"岗位内容"的字段拼成稳定指纹(SHA1 前16位)。

    只纳入内容型字段(薪资/经验/学历/标签/技能/福利/岗位名),
    不纳入 boss(HR 换人单独看)、不纳入 city(城市极少变)。
    """
    key = "|".join([
        item["job_name"], item["salary_desc"], item["experience"],
        item["degree"], item["labels"], item["skills"], item["welfare"],
    ])
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]


def _join_list(v: Any) -> str:
    """字符串数组用逗号拼接;非数组返回空串。"""
    if isinstance(v, list) and v:
        return ",".join(str(x) for x in v)
    return ""
