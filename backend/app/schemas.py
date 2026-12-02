"""Pydantic 模型:请求/响应结构"""
from datetime import datetime
from typing import Optional
from pydantic import BaseModel, Field, field_serializer

from . import crypto


def mask_name(name: str | None) -> str:
    """姓名脱敏:保留姓氏,名字部分打星。库里存明文,仅 API 输出脱敏。

    两字名(王洁)-> 王*;三字及以上(王皎鹏)-> 王**;单字或空则原样/空。
    复姓无法准确判断,统一按"保留首字"处理。
    """
    n = (name or "").strip()
    if len(n) <= 1:
        return n
    return n[0] + "*" * (len(n) - 1)


def mask_email(email: str | None) -> str:
    """邮箱脱敏:本地部分保留首字符其余打星,域名保留。库存密文,仅 API 输出脱敏。

    baomi@example.com -> b****@example.com;本地部分只有1字符则整体打星。
    """
    e = (email or "").strip()
    if "@" not in e:
        return e
    local, domain = e.split("@", 1)
    if len(local) <= 1:
        masked = "*" * len(local)
    else:
        masked = local[0] + "*" * (len(local) - 1)
    return f"{masked}@{domain}"


def mask_mobile(mobile: str | None) -> str:
    """手机号脱敏:去掉 +86 前缀,保留前三后四,中间用星号。

    库里存明文,仅 API 输出时脱敏。位数不够(<8)则整体打星,避免暴露。
    """
    m = (mobile or "").strip()
    if m.startswith("+86"):
        m = m[3:]
    m = m.strip()
    if not m:
        return ""
    if len(m) < 8:
        return "*" * len(m)
    return m[:3] + "*" * (len(m) - 7) + m[-4:]


class CandidateOut(BaseModel):
    id: int
    geek_id: str
    name: Optional[str] = None
    age: Optional[int] = None
    gender: Optional[str] = None
    work_years: Optional[str] = None
    degree: Optional[str] = None
    school: Optional[str] = None
    major: Optional[str] = None
    expect_position: Optional[str] = None
    expect_salary: Optional[str] = None
    city: Optional[str] = None
    active_desc: Optional[str] = None        # 活跃度(原 apply_status,改名消歧义)
    job_seek_status: Optional[str] = None    # 求职状态(来自详情,离职-随时到岗等)
    company: Optional[str] = None
    advantage: Optional[str] = None
    match_tags: Optional[str] = None
    job_id: Optional[str] = None
    keyword: Optional[str] = None
    # 详情:库里 detail_json 存的是 JSON 字符串,输出时解析成 dict 给前端直接用。
    # 没抓到详情则为 None。字段结构见 parser.parse_detail。
    detail_json: Optional[str] = None
    # 被采到次数(取样节流用):0=首采,存量老数据=1,每次任务再见到+1。
    seen_count: int = 1
    created_at: Optional[datetime] = None

    model_config = {"from_attributes": True}

    @field_serializer("detail_json")
    def _parse_detail(self, v: str | None):
        """把库里的 detail_json 字符串解析成 dict 输出;空或损坏则返回 None。"""
        if not v:
            return None
        try:
            import json
            return json.loads(v)
        except (json.JSONDecodeError, TypeError):
            return None


class CandidateListResp(BaseModel):
    total: int
    items: list[CandidateOut]


class DeleteNoDetailResp(BaseModel):
    """删除无详情候选人的结果:deleted=实际删除条数。"""
    success: bool
    message: str
    deleted: int = 0


class IngestReq(BaseModel):
    """本地采集器推送候选人数据的请求体。

    items 是爬虫解析出的候选人 dict 列表(字段见 parser.parse_candidates),
    结构宽松,交给 crud.upsert_candidates 处理去重/黑名单/入库。
    """
    keyword: str = ""                       # 本批数据的关键词标签
    items: list[dict]                       # 候选人字典列表
    # 遥控任务采集时带上任务 id,后端据此把本批人写进任务-候选人关联表(留痕采了谁)。
    # 本地命令行手动采集不走任务、不带此字段,则不建关联。
    task_id: Optional[int] = None


class IngestResp(BaseModel):
    success: bool
    message: str
    ingested: int = 0                       # 实际入库(新增/更新)数
    skipped: int = 0                        # 被黑名单拦截数


class CollectTaskCreate(BaseModel):
    """网页下发采集任务的入参。筛选维度与 crawler.filters.FILTER_GROUPS 一一对应,
    值传原始选项文字(如"本科及以上"),节点侧 normalize_conditions 再校验成合法子集。
    """
    keyword: str = ""                       # 搜索关键词
    mode: str = "search"                    # 采集模式:search=招聘 / company=企业监控
    target_node: str = ""                   # 指定派给哪个节点(空=不指定)
    # —— company 模式参数(企业监控)——
    brand_id: str = ""                      # 企业品牌ID
    position_lv1: str = ""                  # 【旧】职位类型code,单个分类(兼容保留)
    position_lv1_list: Optional[list[str]] = None  # 多分类勾选(用户手动"保存并采集"传这个):
                                             # 一次下发就是一条任务,节点侧内部循环逐分类采,
                                             # 不再是"每勾一个分类就单独建一条任务"。
    brand_name: str = ""                    # 企业名(展示/回填)
    detect_only: bool = False               # 探测分类:只拿第1页真实分类,不翻页不收岗位
    # 目标净人数:结果驱动采集的主参数(取代 pages)。采够这么多【净数据入库】就停,
    # 或脏比例≥50%(最小起算24)熔断。节点侧硬上限见 agent。
    target_count: int = 20
    pages: int = 3                          # 【旧】翻页数;保留兼容,target_count>0 时不再用
    auto_detail: bool = True                # 是否逐个点开抓详情
    unlimited_job: bool = True              # 搜索前点"不限职位"(默认开,搜全量)
    degree: Optional[str] = None            # 学历要求(单选)
    school: Optional[list[str]] = None      # 院校要求(多选)
    experience: Optional[str] = None        # 经验要求(单选)
    age: Optional[str] = None               # 年龄范围(单选)
    gender: Optional[str] = None            # 性别要求(单选)
    active: Optional[str] = None            # 活跃度(单选)
    job_hop: Optional[str] = None           # 跳槽频率(单选)
    apply_status: Optional[str] = None      # 求职状态(单选)
    job_require: Optional[str] = None       # 职位要求(单选)


class CollectTaskOut(BaseModel):
    """采集任务详情(网页列表 + 节点领取都用)"""
    id: int
    mode: str
    keyword: Optional[str] = None
    params: Optional[dict] = None           # 出参已解析成 dict(入库存 JSON 字符串)
    status: str
    result_msg: Optional[str] = None
    ingested: int = 0
    node_id: Optional[str] = None
    target_node: Optional[str] = None       # 指定执行节点(空=不指定)
    created_at: Optional[datetime] = None
    claimed_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None


class CollectTaskListResp(BaseModel):
    items: list[CollectTaskOut]
    total: int = 0
    page: int = 1
    size: int = 200
    summary: dict[str, int] = Field(default_factory=dict)


class TaskCandidateOut(BaseModel):
    """某条采集任务采到的一个候选人(任务详情弹窗用)。

    姓名快照来自关联表;期望职位/城市/活跃度从 candidate 表按 geek_id 现取,
    候选人可能已被删则这些为 None,geek_id/name 仍在(留痕不丢)。
    """
    geek_id: str
    name: Optional[str] = None
    expect_position: Optional[str] = None
    city: Optional[str] = None
    active_desc: Optional[str] = None        # 活跃度(原 apply_status,改名消歧义)
    in_lib: bool = False                     # 该 geek_id 当前是否还在候选人库

    model_config = {"from_attributes": True}


class TaskCandidateListResp(BaseModel):
    task_id: int
    total: int
    items: list[TaskCandidateOut]


class ClaimResp(BaseModel):
    """节点领任务的返回。task 为空表示当前没有待办任务。"""
    task: Optional[CollectTaskOut] = None


class TaskResultReq(BaseModel):
    """节点回报任务执行结果的入参"""
    success: bool                           # 采集是否成功
    message: str = ""                       # 结果/报告(存 result_msg)
    ingested: int = 0                       # 本次入库数
    node_id: str = ""                       # 节点标识


class DetailPlanReq(BaseModel):
    """节点详情阶段前的规划请求:上报本任务列表抓到的全部 geek_id,
    问后端按 seen_count 取样规则,哪些人该跳过(已有详情且没到复取点)。"""
    geek_ids: list[str] = []                # 本任务列表已抓到的候选人 geek_id


class DetailPlanResp(BaseModel):
    """详情规划返回。skip_ids:该跳过的老人(不必再点详情);
    take_count:该点详情的人数(新人 + 无详情 + 到取样点的老人),仅供日志。"""
    skip_ids: list[str] = []
    take_count: int = 0


class PageJdCheckReq(BaseModel):
    """企业采集逐页校验请求:节点采完【本页】岗位列表后,把本页所有 job_id 上报,
    问后端"这些岗位里哪些已有 JD(或已判空,不用再点)"。据此本页只点缺 JD 的,
    点完再翻下一页——保证一页不漏 JD。"""
    brand_id: str = ""                      # 企业品牌标识
    position_lv1: str = ""                  # 分类 code(轨道)
    job_ids: list[str] = []                 # 本页抓到的全部岗位 job_id


class PageJdCheckResp(BaseModel):
    """逐页校验返回。have_ids:已有 JD 或已判空的岗位(本页不用再点);
    need_ids:缺 JD、需本页点开取的岗位。节点据此只点 need_ids。"""
    have_ids: list[str] = []
    need_ids: list[str] = []


class KnownIdsReq(BaseModel):
    """节点采集前拉已存在 geek_id(跨任务去重)。keyword 给了只返回该词下已采的。"""
    keyword: str = ""


class KnownIdsResp(BaseModel):
    """已存在 geek_id 集合。节点缓存成 set,采集时看到已存在的直接跳过。"""
    geek_ids: list[str] = []


class NodeStatusResp(BaseModel):
    """采集节点在线状态(网页顶部指示灯用,单节点兼容)"""
    online: bool                            # 最近是否有节点来领过任务
    last_seen: Optional[datetime] = None    # 最后一次领任务时间


class HeartbeatReq(BaseModel):
    """节点心跳上报入参(机器对机器,密钥鉴权)"""
    node_id: str = ""                       # 节点标识;空=首次连接,由云端下发
    hostname: str = ""                      # 主机名(展示 + 生成 id 的前缀)
    caps: str = "recruit"                   # 能力标签(逗号分隔:recruit,company,ocr)


class HeartbeatResp(BaseModel):
    """心跳响应:回传节点 id。首次连接(请求 node_id 空)时这里带的是云端新分配的 id,
    节点收到后落盘复用。"""
    success: bool = True
    node_id: str                            # 云端确认/分配的节点 id


class CollectNodeOut(BaseModel):
    """采集节点(网页节点列表用)"""
    node_id: str
    hostname: Optional[str] = None
    caps: str = "recruit"
    note: Optional[str] = None
    online: bool = False                    # 由路由层按 last_seen 判定
    last_seen: Optional[datetime] = None


class CollectNodeListResp(BaseModel):
    items: list[CollectNodeOut]


class CandidateHistoryOut(BaseModel):
    """候选人某字段的一次变更(前端变更历史时间线用)"""
    field: str                              # 字段名(如 apply_status)
    old_value: Optional[str] = None
    new_value: Optional[str] = None
    changed_at: Optional[datetime] = None

    model_config = {"from_attributes": True}


class HistoryListResp(BaseModel):
    items: list[CandidateHistoryOut]


# 说明:原 BlacklistReq/FeaturedReq 已移除(黑名单、重点标记功能不再使用)。


# —— 简历库 / 飞书 ——

class PersonOut(BaseModel):
    id: int
    open_id: str
    name: Optional[str] = None
    real_name: Optional[str] = None               # 法定姓名(输出时脱敏)
    mobile: Optional[str] = None
    email: Optional[str] = None
    department: Optional[str] = None
    avatar: Optional[str] = None
    resume_file: Optional[str] = None
    resume_status: Optional[str] = None
    resume_summary_status: Optional[str] = None   # AI 归纳状态(前端按钮态用)
    resume_flag: Optional[str] = None             # 识别质量提示(截断/缩放),空=正常
    source: Optional[str] = None
    disabled: bool = False                         # 是否禁用(前端标灰/切换用)
    employment_status: Optional[str] = "active"    # 在职状态:active 在职/left 离职
    left_at: Optional[datetime] = None             # 判定离职的时间(离职时有)
    created_at: Optional[datetime] = None

    model_config = {"from_attributes": True}

    # 敏感字段库里存 AES 密文,输出时先解密还原明文,再脱敏。绝不向前端吐明文或密文。
    # 手机号脱敏:前三后四保留,中间用星号
    @field_serializer("mobile")
    def _mask_mobile(self, v: str | None) -> str:
        return mask_mobile(crypto.decrypt(v))

    # 姓名脱敏:保留姓氏,名字打星
    @field_serializer("real_name")
    def _mask_real_name(self, v: str | None) -> str:
        return mask_name(crypto.decrypt(v))

    # 邮箱脱敏:本地部分保留首字符,域名保留(如 b***@example.com)
    @field_serializer("email")
    def _mask_email(self, v: str | None) -> str:
        return mask_email(crypto.decrypt(v))


class PersonListResp(BaseModel):
    total: int
    items: list[PersonOut]


class PersonCreate(BaseModel):
    """手动新增人员入参。name=花名(展示名),real_name=真实姓名(加密存储+脱敏输出)。
    花名和真实姓名都必填,手机/邮箱可选。"""
    name: str                          # 花名(必填)
    real_name: str                     # 真实姓名(必填,加密入库)
    mobile: Optional[str] = ""
    email: Optional[str] = ""


class NameExistsResp(BaseModel):
    """花名占用查询结果(手动添加实时校验用)。"""
    name: str = ""
    exists: bool = False


class ImportRow(BaseModel):
    """批量导入预览的一行。status:ok=可导入 / dup=花名已占用 /
    missing=缺必填 / repeat=文件内花名重复。reason 给前端展示原因。"""
    row_no: int = 0            # 在 Excel 里的行号(从 2 起,含表头偏移),便于用户对照
    name: str = ""
    real_name: str = ""
    mobile: str = ""
    email: str = ""
    status: str = "ok"
    reason: str = ""


class ImportPreviewResp(BaseModel):
    """上传解析后的预览:所有行 + 可导入数,不入库。"""
    total: int = 0
    importable: int = 0
    rows: list[ImportRow] = []


class ImportConfirmReq(BaseModel):
    """确认导入:前端把勾选要导入的行回传(只带四字段,后端再查重兜底)。"""
    rows: list[PersonCreate] = []


class ImportConfirmResp(BaseModel):
    added: int = 0
    skipped: int = 0
    message: str = ""


class PersonDisabledReq(BaseModel):
    """启用/禁用人员入参"""
    disabled: bool


class FeishuSyncResp(BaseModel):
    success: bool
    message: str
    synced: int = 0        # 本次同步(新增/更新)人数


class ResumeUploadResp(BaseModel):
    success: bool
    message: str
    resume_status: str = "none"
    text_len: int = 0       # 提取到的文字长度(0 说明没识别出内容)


class InboxCandidate(BaseModel):
    """暂存记录的一个匹配候选人员(供前端展示选择)。"""
    person_id: int
    name: str = ""          # 花名
    real_name: str = ""     # 脱敏后的真名
    has_resume: bool = False  # 该人是否已有简历(提示会覆盖)


class InboxItem(BaseModel):
    """一条暂存简历记录。"""
    id: int
    orig_filename: str = ""
    guess_name: str = ""
    match_status: str = "none"   # none/one/many/bound
    bound_person_id: int | None = None
    candidates: list[InboxCandidate] = []


class InboxListResp(BaseModel):
    items: list[InboxItem] = []
    total: int = 0


class InboxUploadResp(BaseModel):
    """上传到暂存区的结果(可批量)。"""
    success: bool
    message: str
    created: int = 0        # 成功入暂存的文件数
    matched_one: int = 0    # 其中唯一匹配数
    matched_many: int = 0   # 多候选数
    unmatched: int = 0      # 未匹配数
    dup_skipped: int = 0    # 内容重复被跳过的文件数


class InboxBindReq(BaseModel):
    """确认绑定:把某条暂存简历绑到某个人员。"""
    person_id: int


class BindUniqueResp(BaseModel):
    """一键绑定唯一匹配的结果。"""
    success: bool
    message: str
    bound: int = 0                # 本次自动绑上的份数
    skipped_has_resume: int = 0   # 唯一匹配但目标已有旧简历、跳过留人工确认的份数


class OcrBatchReq(BaseModel):
    """批量入队请求:一批 person_id。

    force=True 表示"重新识别/重新归纳"(单选场景),允许对已 ok 的重跑;
    force=False(默认,多选/全选)跳过已识别成功的,不重复消耗资源。
    """
    person_ids: list[int] = []
    force: bool = False


class OcrBatchResp(BaseModel):
    """批量入队结果。"""
    success: bool
    message: str
    enqueued: int = 0       # 实际入队数
    skipped: int = 0        # 跳过数(无文件/已在队列)
    queue_size: int = 0     # 当前队列总长(排队+处理中)


class OcrQueueResp(BaseModel):
    """队列状态查询。"""
    queue_size: int = 0


class OcrResultIngest(BaseModel):
    """OCR 节点回传的识别结果(写回人员简历字段)。"""
    person_id: int
    layer: str = ""      # 文本层
    paddle: str = ""     # PaddleOCR
    merged: str = ""     # 两路合并去重(供搜索/归纳)
    flag: str = ""       # 识别质量提示


class PersonIdsResp(BaseModel):
    """跨页全选:当前筛选命中的全部 person_id。"""
    ids: list[int] = []


class QueueClearResp(BaseModel):
    """清空队列结果:cleared=被清理数;running=仍在处理、等待自然结束的任务数。"""
    success: bool
    message: str
    cleared: int = 0
    running: int = 0


class ResumeTextsResp(BaseModel):
    """三路识别内容,前端分栏对比用"""
    resume_status: str = "none"
    text_layer: str = ""    # 文本层(pdfplumber)
    text_rapid: str = ""    # RapidOCR
    text_paddle: str = ""   # PaddleOCR


class ResumeSummaryResp(BaseModel):
    """AI 归纳结果。fields 给前端渲染卡片的字段定义,summary 为归纳出的数据。"""
    summary_status: str = "none"
    fields: list[dict] = []          # [{key,label,type}],来自 summarize.SUMMARY_FIELDS
    summary: dict = {}               # {key: 值},text 为字符串,list 为字符串数组


class LoginRequest(BaseModel):
    username: str
    password: str


class LoginResp(BaseModel):
    success: bool
    message: str
    token: str = ""
    username: str = ""


# —— 采集↔简历库 关联匹配 ——

class MatchAiJudge(BaseModel):
    """AI 精判结果:档位 + 相似度分 + 一句话理由。只有点了「AI 精判」才有。"""
    verdict: str = "存疑"            # 高度可能 | 可能 | 存疑 | 排除
    score: int = 0                   # 0~100 相似度
    reason: str = ""                 # 一句话:像在哪/矛盾在哪


class MatchPersonItem(BaseModel):
    """给某采集候选人列出的简历库人员候选(命中项,供人工确认)。"""
    person_id: int
    name: Optional[str] = None
    department: Optional[str] = None
    hits: list[str] = []             # 命中项中文明细(姓一致/学校匹配...),越多越像
    linked: bool = False             # 是否已确认关联
    ai: Optional[MatchAiJudge] = None  # AI 精判结果(未精判时为 None)


class MatchCandidateItem(BaseModel):
    """给某简历库人员列出的采集候选人候选。"""
    geek_id: str
    name: Optional[str] = None
    school: Optional[str] = None
    company: Optional[str] = None
    city: Optional[str] = None
    hits: list[str] = []
    linked: bool = False
    ai: Optional[MatchAiJudge] = None  # AI 精判结果(未精判时为 None)


class CompareBlock(BaseModel):
    """比对面板里的一段内容(标题 + 多条)。左右两栏各若干段。"""
    title: str
    items: list[str] = []


class CompareAnchor(BaseModel):
    """一条锚点对照:标签 + 左右值 + 状态(same 吻合/diff 矛盾/miss 缺失)。"""
    label: str
    left: str = "-"
    right: str = "-"
    status: str = "miss"


class CompareResp(BaseModel):
    """比对包:锚点对照 + 两边完整信息。left=采集候选人,right=简历库人员。"""
    left_name: str = ""
    right_name: str = ""
    anchors: list[CompareAnchor] = []
    left_full: list[CompareBlock] = []
    right_full: list[CompareBlock] = []


class MatchForPersonResp(BaseModel):
    """某简历库人员的采集库候选列表 + 已绑定关系。"""
    items: list[MatchCandidateItem] = []


class MatchForCandidateResp(BaseModel):
    """某采集候选人的简历库候选列表 + 已绑定关系。"""
    items: list[MatchPersonItem] = []


class LinkReq(BaseModel):
    """确认/解除关联的入参。"""
    geek_id: str
    person_id: int


class LinkResp(BaseModel):
    success: bool
    message: str = ""


class LeakCheckOut(BaseModel):
    """泄密校验结果(网页展示 + 查询接口用)。"""
    geek_id: str
    person_id: int
    status: str = "pending"                 # pending/ok/failed
    verdict: str = ""                       # leak/suspect/clean
    hits: list[str] = []                    # 命中的敏感信息点
    reason: str = ""                        # AI 判定理由
    source: str = ""                        # 校验依据来源 detail/brief
    checked_at: Optional[datetime] = None
    cand_name: str = ""                     # 采集候选人姓名快照(聚合时附带)
    cand_expect: str = ""                   # 采集候选人期望职位
    cand_company: str = ""                  # 采集候选人当前公司
    # 前端辅助字段:status==pending 或 ok 但 verdict 未出时为检查中


class LeakCheckListResp(BaseModel):
    """按 person_id 聚合的所有校验结果。"""
    items: list[LeakCheckOut] = []


# —— 企业岗位监控 ——

class CompanyJobsIngestReq(BaseModel):
    """采集线推送某品牌一批在招岗位。字段见 company_parser.parse_jobs。"""
    brand_id: str
    brand_name: str = ""
    position_lv1: str = ""      # 职位类型 code(空=全部);监控轨道隔离
    jobs: list[dict]
    # 该企业真实职类 [{code,name,count}],后端存 brand_position 供前端选真实职类
    position_list: list[dict] = []
    # 本批是否完整采完(采到 totalCount/末页)。False=残缺(风控中断等),不参与 diff 播报
    complete: bool = True
    expected_total: int = 0     # 页面声称的岗位总数,做健全性校验用


class CompanyJobsIngestResp(BaseModel):
    success: bool
    message: str = ""
    batch_id: str = ""
    saved: int = 0


class CompanyPositionsIngestReq(BaseModel):
    """探测分类轻量回传:只刷新该企业真实分类,不带任何岗位快照。"""
    brand_id: str
    brand_name: str = ""
    position_list: list[dict] = []  # [{code,name,count}] 只含 count>0(存 BrandPosition 供选)
    # 完整分类 code(含 count=0):对账 reconcile 用它判"分类是否真被对方删除",
    # 避免把"临时没岗位(count=0)但分类仍在"的监控轨道误删。兼容本 PR 之前版本
    # 的采集端不带此字段,此时 reconcile 回退到宽松模式(不删,只改名),同样不误删。
    all_position_codes: list[str] = []


class BrandPositionOut(BaseModel):
    """企业真实职类(带岗位数),前端加关注选职类用。"""
    code: str
    name: str = ""
    count: int = 0            # 在招:实际入库有效数(最新批次真实行数),没采过回退探测值
    expired_count: int = 0    # 已失效:全历史出现过但最新批次没了的岗位数


class BrandPositionListResp(BaseModel):
    brand_id: str
    items: list[BrandPositionOut] = []


class WatchAddReq(BaseModel):
    """加关注企业。brand_id 从公司主页 URL 拿;名称可留空,采集回填。

    position_lv1 空=监控全部职位;传 code(如 100000=技术)则只监控该类型。
    同一公司可加多条不同职位类型的监控轨道。
    """
    brand_id: str
    brand_name: str = ""
    position_lv1: str = ""
    position_name: str = ""
    note: str = ""


class CompanyWatchOut(BaseModel):
    brand_id: str
    brand_name: Optional[str] = None
    position_lv1: Optional[str] = ""
    position_name: Optional[str] = ""
    note: Optional[str] = None
    last_collect_at: Optional[datetime] = None
    last_job_count: Optional[int] = 0

    class Config:
        from_attributes = True


class EnabledPosition(BaseModel):
    """企业已开启监控的一个职类轨道。"""
    code: str
    name: str = ""
    # count = 该轨道"上次真正采集"时采到的岗位数。已不在前端展示:它是历史快照值,
    # 探测分类(detect_only 不收岗位)不会刷新它,与"目前岗位数"(实时快照)来源不同,
    # 一起显示会误导。保留字段仅为兼容,前端不再渲染(见 CompanyWatch.vue)。
    count: int = 0


class WatchBrandOut(BaseModel):
    """按企业聚合的关注项(前端一企业一行)。"""
    brand_id: str
    brand_name: str = ""
    note: str = ""
    last_collect_at: Optional[datetime] = None
    last_job_count: int = 0
    enabled_positions: list[EnabledPosition] = []


class WatchBrandListResp(BaseModel):
    items: list[WatchBrandOut] = []


class SetPositionsReq(BaseModel):
    """设置某企业开启监控哪些职类(勾选后同步)。codes 为空=只留全部轨道。"""
    codes: list[str] = []


class DeleteBrandReq(BaseModel):
    """按 brand_id 取消关注整个企业。用请求体传,兼容含特殊字符(/?#)的脏 brand_id
    ——那种值当 URL 路径段会 404,只能走请求体。"""
    brand_id: str


class CompanyWatchListResp(BaseModel):
    items: list[CompanyWatchOut] = []


class CompanyChangesResp(BaseModel):
    """某企业某监控轨道最近两批的岗位变动。"""
    brand_id: str
    position_lv1: str = ""
    cur_batch: str = ""
    prev_batch: str = ""
    added: list[dict] = []
    removed: list[dict] = []
    changed: list[dict] = []
    latest_jobs: list[dict] = []


class CompanyChangeHistoryResp(BaseModel):
    """某企业某监控轨道的【完整变动历史】:每次采集相对上次的变动,最新在前。"""
    brand_id: str
    position_lv1: str = ""
    history: list[dict] = []


class CompanyJobsResp(BaseModel):
    """某企业某轨道的岗位(岗位专页用):目前在招 + 已失效。"""
    brand_id: str
    position_lv1: str = ""
    batch_id: str = ""
    collected_at: str = ""
    jobs: list[dict] = []       # 目前在招(最新批次还在的)
    expired: list[dict] = []    # 已失效(历史有、最新批次没了)


class CompanyScheduleConfig(BaseModel):
    """企业监控自动采集调度配置(前端配置页读写)。字段含义见 company_schedule.DEFAULT_CONFIG。"""
    enabled: bool = False
    mode: str = "daily"            # daily=每天固定时刻 / every_days=每N天固定时刻 / interval=每N小时
    hour: int = 2                  # daily/every_days:每天几点
    minute: int = 0                # daily/every_days:几分
    interval_days: int = 3         # every_days:每几天
    interval_hours: int = 12       # interval:每几小时
    broadcast: bool = True         # 变动播报总开关
    broadcast_doc: bool = True     # 追写飞书文档(默认开;关=降级直接发汇总卡片)
    max_per_round: int = 50        # 单轮最多下发多少条任务
    broadcast_chats: str = ""      # 目标群chat_id,逗号分隔;空=所有群
    stale_pending_minutes: int = 30  # pending 多久未领取自动作废
    round_quiet_minutes: int = 8   # round_summary:同企业静默多久后汇总发送


class CompanyScheduleConfigResp(BaseModel):
    """读配置的响应:配置本体 + 下次运行时间(展示用)。"""
    config: CompanyScheduleConfig
    next_run_at: str = ""          # 下次自动采集时间,未启用为空


class ScheduleRunResp(BaseModel):
    """立即跑一轮的响应:下发了多少任务、覆盖多少企业。"""
    success: bool = True
    dispatched: int = 0            # 下发的采集任务数
    brands: int = 0                # 覆盖的企业数
    message: str = ""


class SearchScheduleConfig(BaseModel):
    """候选人 search 线定时采集调度配置。比企业线精简:无播报相关字段。"""
    enabled: bool = False
    mode: str = "daily"            # daily / every_days / interval
    hour: int = 3                  # daily/every_days:每天几点(默认凌晨低峰)
    minute: int = 0
    interval_days: int = 1
    interval_hours: int = 12
    max_per_round: int = 20        # 单轮最多下发多少条 search 任务
    stale_pending_minutes: int = 30


class SearchScheduleConfigResp(BaseModel):
    """读 search 调度配置的响应:配置本体 + 下次运行时间。"""
    config: SearchScheduleConfig
    next_run_at: str = ""


class SearchPlanCreate(BaseModel):
    """新建/编辑搜索方案。filters 为 9 个筛选维度的字典(空/未选省略)。"""
    name: str = ""
    keyword: str = ""
    target_count: int = 20
    auto_detail: bool = True
    unlimited_job: bool = True
    target_node: str = ""
    filters: dict = {}
    enabled: bool = True


class SearchPlanOut(BaseModel):
    """一个搜索方案(前端方案列表用)。filters 由后端从 JSON 解析回 dict。"""
    id: int
    name: str = ""
    keyword: str = ""
    target_count: int = 20
    auto_detail: bool = True
    unlimited_job: bool = True
    target_node: str = ""
    filters: dict = {}
    enabled: bool = True
    created_at: str = ""
    updated_at: str = ""


class SearchPlanListResp(BaseModel):
    items: list[SearchPlanOut] = []


class BroadcastLogOut(BaseModel):
    """一条群播报日志(前端播报记录列表用)。created_at 由后端转成字符串。"""
    id: int
    title: str = ""
    text: str = ""
    template: str = "orange"
    target_chats: str = ""         # 目标群chat_id(逗号分隔,空=所有群)
    sent_count: int = 0            # 成功发送的群数
    ok: int = 0                    # 1=至少发到1个群
    source: str = "company"        # company/alert/test/resend
    source_name: str = ""          # 来源企业名·分类名(展示用)
    created_at: str = ""


class BroadcastLogListResp(BaseModel):
    items: list[BroadcastLogOut] = []


class BroadcastActionResp(BaseModel):
    """重发/测试的响应。"""
    ok: bool = False
    sent: int = 0                  # 成功发送的群数
    message: str = ""


class BotChatOut(BaseModel):
    """机器人所在的一个飞书群(供勾选播报目标)。"""
    chat_id: str
    name: str = ""
    avatar: str = ""


class BotChatListResp(BaseModel):
    """机器人当前所在群列表 + 配置里已选但机器人已退出的失效群。

    selected  当前配置勾选的 chat_id(可能含已退出的群)。
    stale     selected 里机器人已不在的 chat_id(前端标红提示清理)。
    """
    items: list[BotChatOut] = []
    selected: list[str] = []
    stale: list[str] = []


class ScheduleOverviewResp(BaseModel):
    """自动采集仪表盘概况数字。"""
    enabled: bool = False
    online_company_nodes: int = 0  # 在线企业监控节点数
    watch_brands: int = 0          # 监控的企业数
    watch_tracks: int = 0          # 监控的分类轨道数
    pending_tasks: int = 0         # 待领取的采集任务数
    running_tasks: int = 0         # 正在执行的采集任务数
    today_tasks: int = 0           # 今日下发的采集任务数
    today_broadcasts: int = 0      # 今日播报条数
    next_run_at: str = ""          # 下次自动运行时间(未启用为空)
    doc_url: str = ""              # 本周变动飞书文档链接(本周还没建过则为空)
    doc_week_start: str = ""       # 本周文档周期起(周一日期)
    doc_week_end: str = ""         # 本周文档周期止(周日日期)


class WeekDocOut(BaseModel):
    """一周的变动飞书文档(独立文档页列表用)。"""
    url: str = ""                  # 文档链接
    week_start: str = ""           # 周期起(周一日期)
    week_end: str = ""             # 周期止(周日日期)
    created_at: str = ""           # 文档建立时间(存进 AppSetting 时记录)


class WeekDocListResp(BaseModel):
    """历史周变动文档列表(最新周在前)。"""
    items: list[WeekDocOut] = []


