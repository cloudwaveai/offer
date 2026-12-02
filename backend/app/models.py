"""ORM 模型:候选人表"""
from datetime import datetime
from sqlalchemy import (
    Column, Integer, String, Text, DateTime, UniqueConstraint, Index,
)

from .database import Base


class Candidate(Base):
    """从 BOSS 搜索接口抓取到的候选人。geek_id 做唯一键,重复抓取时去重更新。"""
    __tablename__ = "candidate"

    id = Column(Integer, primary_key=True, autoincrement=True)
    geek_id = Column(String(128), nullable=False, comment="BOSS 候选人唯一标识(encryptGeekId)")
    name = Column(String(64), comment="姓名")
    age = Column(Integer, comment="年龄")
    gender = Column(String(8), comment="性别")
    work_years = Column(String(32), comment="工作年限")
    degree = Column(String(32), comment="学历")
    school = Column(String(128), comment="学校")
    major = Column(String(128), comment="专业(eduMajor)")
    expect_position = Column(String(128), comment="期望职位(expect.name)")
    expect_salary = Column(String(64), comment="期望薪资(salary)")
    city = Column(String(64), comment="所在城市")
    active_desc = Column(String(32), comment="活跃度(activeDesc,如'今日活跃')")
    # 求职状态(离职-随时到岗/在职-考虑机会等):列表接口没有,只有点开详情的
    # applyStatusContent 才有,由 parse_detail 提取、入库时写入。没抓详情则为空。
    job_seek_status = Column(String(32), comment="求职状态(来自详情applyStatusContent)")
    company = Column(String(256), comment="当前公司·职位(current.name)")
    advantage = Column(Text, comment="个人优势描述(geekDesc.name)")
    match_tags = Column(String(512), comment="匹配标签(matches,逗号分隔)")
    job_id = Column(String(128), comment="关联的招聘职位ID(encryptJobId)")
    keyword = Column(String(64), comment="抓取时使用的搜索关键词")
    # 见到次数:去重取样用。第一次采到=0(取详情),之后每次任务再见到+1;满足
    # (seen_count+1)%4==0 时(第5/9/13…次见到)才重新取一次详情,其余只累加计数、
    # 跳过详情——避免重复搜同批人时反复点详情触发风控。存量老数据 DEFAULT=1。
    seen_count = Column(Integer, default=0, comment="被采到次数(0=首采;取样节流用)")
    raw_json = Column(Text, comment="原始 JSON 备份")
    # 点开候选人详情面板才有的深度内容(工作/项目/教育经历、完整自我描述),
    # 由 parse_detail 解析 geek/info 接口后存的结构化 JSON 字符串;没抓到详情则为空。
    detail_json = Column(Text, comment="详情结构化JSON(工作/项目/教育经历等,来自geek/info)")
    created_at = Column(DateTime, default=datetime.now)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now)

    __table_args__ = (
        UniqueConstraint("geek_id", name="uq_geek_id"),
    )


# 说明:原 Blacklist(采集黑名单)、Featured(重点标记)两个模型已移除。库里遗留的
# blacklist/featured 表不物理 drop(数据无损、可逆),仅不再被代码引用。
# 脏数据现在【丢弃不入库】(见 crud.upsert_candidates),不再有 suspect_dirty 标注列。


class CandidatePersonLink(Base):
    """采集候选人 ↔ 简历库人员的已确认关联。

    为什么单独一张表(不在两边加列):geek_id 是会话相关加密串、不稳定,且一个
    简历库的人可能对应多个 BOSS 小号(一对多);两边记录也各自独立维护。关联做成
    独立表最灵活——双向可查、可撤销、支持一人多号,删关联不动两边。
    确认全靠人工:系统只给"内容指纹"打分候选,人点确认才落一行。
    """
    __tablename__ = "candidate_person_link"

    id = Column(Integer, primary_key=True, autoincrement=True)
    geek_id = Column(String(128), nullable=False, index=True, comment="采集候选人唯一标识")
    person_id = Column(Integer, nullable=False, index=True, comment="简历库人员 id")
    score = Column(Integer, comment="确认时的匹配分(0-100,留痕便于回看当时依据)")
    confirmed_by = Column(String(64), comment="确认关联的操作人(登录用户名)")
    created_at = Column(DateTime, default=datetime.now)

    __table_args__ = (
        # 同一对 geek_id+person_id 只允许一条,重复确认幂等
        UniqueConstraint("geek_id", "person_id", name="uq_cand_person_link"),
    )


class CandidateHistory(Base):
    """候选人关键字段的变更历史。采集更新时,某关键字段值变了就记一条。

    只记关键字段(活跃度/期望职位/期望薪资/当前公司/工作年限/城市),噪声小。
    按 geek_id 关联,changed_at 倒序即时间线。
    """
    __tablename__ = "candidate_history"

    id = Column(Integer, primary_key=True, autoincrement=True)
    geek_id = Column(String(128), nullable=False, index=True, comment="候选人唯一标识")
    field = Column(String(32), nullable=False, comment="变更的字段名(如 apply_status)")
    old_value = Column(Text, comment="变更前的值")
    new_value = Column(Text, comment="变更后的值")
    changed_at = Column(DateTime, default=datetime.now, comment="变更发生时间")


class Person(Base):
    """简历库人员。从飞书通讯录拉取,open_id 做唯一键;可为每人绑定一份 PDF 简历。"""
    __tablename__ = "person"

    id = Column(Integer, primary_key=True, autoincrement=True)
    open_id = Column(String(128), nullable=False, comment="飞书用户 open_id(唯一键)")
    name = Column(String(64), comment="姓名(通讯录显示名,多为花名;不加密,支持模糊搜)")
    # 敏感字段一律 AES-GCM 密文入库(String 放宽到 256 容纳 base64 密文),API 输出先解密再脱敏。
    # 法定姓名来自飞书人事(CoreHR),与通讯录 open_id 同键关联。
    real_name = Column(String(256), comment="法定姓名密文(飞书人事 legal_name)")
    real_name_bidx = Column(String(64), index=True, comment="真名盲索引(HMAC,精确搜用)")
    mobile = Column(String(256), comment="手机号密文")
    mobile_bidx = Column(String(64), index=True, comment="手机号盲索引(HMAC,精确搜用)")
    email = Column(String(256), comment="邮箱密文")
    department = Column(String(256), comment="所属部门(名称,逗号分隔)")
    avatar = Column(String(512), comment="头像 URL")
    resume_file = Column(String(256), comment="简历 PDF 存储文件名(相对 resume_upload_dir)")
    resume_text = Column(Text, comment="三份合并去重后的完整文字")
    # 三路来源分开存,便于前端对比哪路识别更准
    resume_text_layer = Column(Text, comment="文本层提取(pdfplumber,电子版嵌入文字)")
    resume_text_rapid = Column(Text, comment="RapidOCR 识别结果")
    resume_text_paddle = Column(Text, comment="PaddleOCR 识别结果")
    resume_status = Column(String(16), default="none",
                           comment="简历状态:none 未上传/pending 识别中/ok 已识别/failed 未识别")
    # 识别质量标记:识别成功但可能不完整(简历超页数上限被截断、页面被缩放)时置为提示文字,
    # 供前端标黄让人工复核。空=无问题。仅提示,不影响状态流转。
    resume_flag = Column(String(128), default="", comment="识别质量提示(截断/缩放等,空=正常)")
    # AI 归纳:把 OCR 文字交给 DeepSeek 抽成结构化字段,整体存 JSON 字符串
    resume_summary = Column(Text, comment="DeepSeek 归纳出的结构化简历信息(JSON 字符串)")
    resume_summary_status = Column(String(16), default="none",
                                   comment="归纳状态:none 未归纳/pending 归纳中/ok 已归纳/failed 归纳失败")
    source = Column(String(16), default="feishu", comment="来源:feishu")
    # 在职状态:每次飞书全量同步时判定——这次拉到(open_id 在飞书通讯录里)=在职 active;
    # 库里 source=feishu 但这次没拉到=已从通讯录移除=离职 left。仅作客观展示,不做任何
    # 自动处置(合规红线:离职判定不得用于处罚/调岗/解雇,只标记供人工参考)。
    employment_status = Column(String(16), default="active",
                               comment="在职状态:active 在职/left 离职(飞书通讯录已移除)")
    left_at = Column(DateTime, comment="判定为离职的时间(某次同步没拉到时记;重新在职则清空)")
    # 禁用标记:测试账号等不想参与业务的人置 1。禁用后不进简历匹配、不进采集台数据匹配。
    # 人本身保留(仍在列表可见,可再启用),只是被所有匹配逻辑跳过。
    disabled = Column(Integer, default=0, comment="是否禁用(1=禁用,不参与任何匹配)")
    created_at = Column(DateTime, default=datetime.now)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now)

    __table_args__ = (
        UniqueConstraint("open_id", name="uq_open_id"),
    )


class ResumeInbox(Base):
    """简历暂存区(收件箱)。上传的 PDF 先进这里,系统按文件名抠姓名反向匹配库里人员,
    给出匹配建议;用户在页面上逐条确认绑定到某个 Person。绑定后本条标记 bound 并落地正式简历。

    为什么单独一张表:上传和绑定解耦——匹配不到/同名的先存着不丢,人工再处理。
    """
    __tablename__ = "resume_inbox"

    id = Column(Integer, primary_key=True, autoincrement=True)
    orig_filename = Column(String(256), comment="用户上传时的原始文件名(展示用)")
    stored_file = Column(String(256), nullable=False, comment="暂存 PDF 文件名(相对 resume_inbox_dir)")
    # 文件内容 SHA-256:同一份 PDF 重复上传时据此去重跳过(内容级,改名也认得出)
    file_hash = Column(String(64), default="", index=True, comment="PDF内容SHA-256(去重用)")
    guess_name = Column(String(64), comment="从文件名抠出的姓名(可能为空)")
    # 匹配状态:none 未匹配到 / one 唯一匹配 / many 多个候选(同名) / bound 已绑定
    match_status = Column(String(16), default="none", comment="匹配状态:none/one/many/bound")
    # 候选人员 id 列表(JSON 数组字符串),前端据此展示建议;唯一匹配时只有一个
    candidate_ids = Column(Text, comment="匹配到的候选 person_id 列表(JSON 数组)")
    bound_person_id = Column(Integer, comment="已绑定到的 person_id(match_status=bound 时有效)")
    created_at = Column(DateTime, default=datetime.now)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now)


class CollectTask(Base):
    """采集遥控任务。云端网页下发一条任务,本地采集节点常驻轮询领取并执行。

    为什么放云端:云端本身无爬虫、碰不到 BOSS 登录态,采集只能本地节点干。
    这张表就是两边的中转——网页写任务,节点领任务、干活、回报结果。
    只支持 search(可自动化)模式;passive 需人工翻页,仍走本地命令行。
    """
    __tablename__ = "collect_task"
    __table_args__ = (
        Index("ix_collect_task_status_mode_id", "status", "mode", "id"),
        Index("ix_collect_task_node_status", "node_id", "status"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    # 采集模式:search=招聘候选人采集;company=企业岗位监控(brand_id/position_lv1 存 params)
    mode = Column(String(16), default="search", comment="采集模式:search/company")
    keyword = Column(String(64), comment="搜索关键词")
    # 采集参数存 JSON 字符串:pages/auto_detail/degree/experience/age/active 等。
    # 筛选条件的 normalize 放本地节点做(云端已无 crawler.filters),这里只存原始值。
    params = Column(Text, comment="采集参数 JSON(pages、auto_detail、学历/经验/年龄/活跃度)")
    # 状态流转:pending(待领)->running(节点执行中)->done/failed(结束)
    status = Column(String(16), default="pending", index=True, comment="pending/running/done/failed")
    result_msg = Column(String(512), comment="执行结果/报告(节点回报)")
    ingested = Column(Integer, default=0, comment="本次入库候选人数(节点回报)")
    node_id = Column(String(64), comment="执行该任务的节点标识(节点自报)")
    # 指定执行节点:空=任意有能力的节点都能领(兼容旧行为);非空=只有该节点能领
    target_node = Column(String(64), default="", comment="指定派给哪个节点(空=不指定)")
    created_at = Column(DateTime, default=datetime.now)
    claimed_at = Column(DateTime, comment="被节点领取的时间")
    finished_at = Column(DateTime, comment="执行结束时间")


class CollectTaskCandidate(Base):
    """采集任务 ↔ 本次采到的候选人(留痕:这条任务到底采了哪些人)。

    为什么单独一张表、而不在 candidate 上加 task_id:candidate 按 geek_id 去重,
    同一个人可能被多条任务反复采到,一对多。把"任务采了谁"做成关联表,既不破坏
    去重、也能如实记录每条任务各自的采集清单(哪怕这批人早已在库)。
    name 存姓名快照,纯为列表展示省一次 join;真详情仍去 candidate 表按 geek_id 取。
    """
    __tablename__ = "collect_task_candidate"

    id = Column(Integer, primary_key=True, autoincrement=True)
    task_id = Column(Integer, nullable=False, index=True, comment="采集任务 id")
    geek_id = Column(String(128), nullable=False, comment="采到的候选人唯一标识")
    name = Column(String(64), comment="采集时的姓名快照(便于列表直接展示)")
    created_at = Column(DateTime, default=datetime.now)

    __table_args__ = (
        # 同一任务里同一个人只记一行,重复推送/翻页重叠不产生重复
        UniqueConstraint("task_id", "geek_id", name="uq_task_candidate"),
    )


class SearchPlan(Base):
    """候选人(search 线)定时轮采的"搜索方案":存一套搜索条件供调度器到点自动下发。

    对标企业线的 CompanyWatch(关注列表)——企业线到点遍历关注企业下发 company 任务;
    候选人线到点遍历 enabled 的搜索方案下发 search 任务。字段对齐 CollectTaskCreate 的
    search 参数,filters 存 9 个筛选维度(collectFilters 结构)的 JSON。
    """
    __tablename__ = "search_plan"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String(64), default="", comment="方案名(展示用)")
    keyword = Column(String(64), nullable=False, comment="搜索关键词(必填)")
    # 目标净人数(结果驱动),对齐下发表单
    target_count = Column(Integer, default=20, comment="目标净人数(采够即停)")
    auto_detail = Column(Integer, default=1, comment="是否抓详情(1=开)")
    unlimited_job = Column(Integer, default=1, comment="是否不限职位(1=开,搜全量)")
    target_node = Column(String(64), default="", comment="指定派给哪个节点(空=不指定)")
    # 9 个筛选维度存 JSON:{degree, school, experience, age, gender, active,
    #   job_hop, apply_status, job_require};空/未选的不占位
    filters = Column(Text, comment="筛选维度 JSON(学历/院校/经验/年龄等)")
    # 单方案开关:enabled 的才参与定时轮采(总开关另在 app_setting)
    enabled = Column(Integer, default=1, comment="是否参与定时轮采(1=参与)")
    created_at = Column(DateTime, default=datetime.now)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now)


class User(Base):
    """系统登录用户。密码存哈希(sha256+盐),不存明文。"""
    __tablename__ = "user"

    id = Column(Integer, primary_key=True, autoincrement=True)
    username = Column(String(64), nullable=False, comment="用户名")
    password_hash = Column(String(128), nullable=False, comment="密码哈希(salt$hash)")
    created_at = Column(DateTime, default=datetime.now)

    __table_args__ = (
        UniqueConstraint("username", name="uq_username"),
    )


class CompanyWatch(Base):
    """关注的企业(品牌)。brand_id 唯一,采集线按这个列表逐个拉在招岗位。"""
    __tablename__ = "company_watch"

    id = Column(Integer, primary_key=True, autoincrement=True)
    brand_id = Column(String(128), nullable=False, comment="品牌唯一标识(encryptBrandId)")
    # 监控轨道:同一公司可分别监控"全部"和某个职位类型。""=全部。
    position_lv1 = Column(String(16), default="", comment="职位类型code(空=全部)")
    position_name = Column(String(32), default="", comment="职位类型名(展示用,如'技术')")
    brand_name = Column(String(256), comment="企业名(采集回填,加关注时可先留空)")
    note = Column(String(256), comment="备注(自己标的,如'重点竞对')")
    last_collect_at = Column(DateTime, comment="最近一次成功采集时间")
    last_job_count = Column(Integer, default=0, comment="最近一次采到的在招岗位数")
    created_at = Column(DateTime, default=datetime.now)

    __table_args__ = (
        # (品牌,职位类型)唯一:同一公司可有多条监控轨道
        UniqueConstraint("brand_id", "position_lv1", name="uq_company_brand_pos"),
    )


class CompanyJobSnapshot(Base):
    """企业岗位快照:每次采集把该品牌当时的每个在招岗位存一行。

    diff 的原料——同一 brand_id 取最近两个 batch_id 的快照对比,得出
    新增/下架/薪资JD改动。不做去重更新(每批都是完整快照,历史留痕)。
    """
    __tablename__ = "company_job_snapshot"

    id = Column(Integer, primary_key=True, autoincrement=True)
    brand_id = Column(String(128), nullable=False, comment="品牌标识")
    # 职位类型 code(positionLv1):""=全部,100000=技术等。监控"技术"和"全部"
    # 是两条独立轨道,diff 必须按 (brand_id, position_lv1) 隔离,否则只拉技术岗
    # 却和全部快照比会误判其他类型全下架。
    position_lv1 = Column(String(16), default="", comment="职位类型code(空=全部)")
    batch_id = Column(String(64), nullable=False, comment="采集批次(同一次采集共用,时间戳串)")
    job_id = Column(String(128), nullable=False, comment="岗位唯一标识(encryptJobId)")
    job_name = Column(String(256), comment="岗位名")
    salary_desc = Column(String(128), comment="薪资(如 18-30K·16薪)")
    city_name = Column(String(64), comment="城市")
    area_district = Column(String(64), comment="区")
    business_district = Column(String(64), comment="商圈")
    experience = Column(String(32), comment="经验要求")
    degree = Column(String(32), comment="学历要求")
    labels = Column(String(512), comment="岗位标签(逗号分隔)")
    skills = Column(String(512), comment="技能要求(逗号分隔)")
    welfare = Column(String(512), comment="福利(逗号分隔)")
    boss_id = Column(String(128), comment="招聘 HR 标识")
    boss_name = Column(String(64), comment="HR 名")
    boss_title = Column(String(64), comment="HR 职位")
    jd_fingerprint = Column(String(32), comment="JD 内容指纹,变了=薪资/JD改动")
    collected_at = Column(DateTime, default=datetime.now, comment="采集时间")

    __table_args__ = (
        # 查快照/批次都带 position_lv1 维度(监控轨道隔离)。
        Index("ix_snapshot_brand_pos_batch", "brand_id", "position_lv1", "batch_id"),
        Index("ix_snapshot_brand_job", "brand_id", "job_id"),
    )


class CompanySnapshotBatch(Base):
    """企业岗位采集批次元数据。

    岗位明细表无法表达“完整采集成功、但当前岗位数为 0”的批次，因此批次本身必须
    单独落一行。非空批次也同步记录，方便按真实采集时间排序；历史上只有明细、没有
    元数据的旧批次由查询层兼容读取。
    """
    __tablename__ = "company_snapshot_batch"

    id = Column(Integer, primary_key=True, autoincrement=True)
    brand_id = Column(String(128), nullable=False, comment="品牌标识")
    position_lv1 = Column(String(16), default="", comment="职位类型code(空=全部)")
    batch_id = Column(String(64), nullable=False, comment="采集批次唯一标识")
    brand_name = Column(String(256), default="", comment="采集时企业名快照")
    job_count = Column(Integer, default=0, comment="本批完整岗位数(允许为0)")
    collected_at = Column(DateTime, default=datetime.now, comment="批次采集完成时间")

    __table_args__ = (
        UniqueConstraint("brand_id", "position_lv1", "batch_id",
                         name="uq_company_snapshot_batch"),
        Index("ix_company_batch_track_time", "brand_id", "position_lv1", "collected_at"),
    )


class CompanyJobJD(Base):
    """企业岗位 JD 正文表:按 (brand_id, position_lv1, job_id) 唯一存一份 JD 正文。

    为什么单独建表(不塞进 company_job_snapshot):快照每批都完整留痕(历史多行),
    JD 正文长且极少变,跟着每批复制太浪费。这里按岗位只存一份,内容变了才更新——
    采集端"只取新增"时,老岗位不用重采 JD(这里已存着)。指纹用于判正文是否变化。
    """
    __tablename__ = "company_job_jd"

    id = Column(Integer, primary_key=True, autoincrement=True)
    brand_id = Column(String(128), nullable=False, comment="品牌标识")
    position_lv1 = Column(String(16), default="", comment="职位类型code(空=全部)")
    job_id = Column(String(128), nullable=False, comment="岗位唯一标识(encryptJobId)")
    post_description = Column(Text, comment="JD 正文")
    # 指纹:跟着岗位内容走(和快照同源),正文/薪资等变了指纹变→触发更新
    jd_fingerprint = Column(String(32), default="", comment="内容指纹,变了才更新正文")
    # 探测计数:某些岗位【天生就没有 JD 正文】(BOSS 上描述为空)。点开取过一次没拿到
    # 正文就 +1。达到阈值(见 jd_job_ids)就纳入"不再点",避免每轮白点这些空岗位——
    # 否则"缺 JD 集合"永远清不空,恒定全量取 JD 会每轮重复点它们。有正文的岗位此列保持 0。
    probe_count = Column(Integer, default=0, comment="点开取JD却没拿到正文的累计次数(空岗位止损)")
    updated_at = Column(DateTime, default=datetime.now, comment="最后更新时间")

    __table_args__ = (
        # 同一轨道同一岗位只存一份(upsert 键)
        UniqueConstraint("brand_id", "position_lv1", "job_id",
                         name="uq_company_job_jd"),
    )


class CollectNode(Base):
    """采集节点注册表。多节点管理:每台采集机常驻上报心跳,云端据此列出
    所有节点、显示在线/离线、按能力(caps)派任务。

    为什么建表(而非旧的单个 _node_last_seen 全局变量):一对一时只需记
    "有没有节点在线";多节点要区分是哪几台、各自能干什么(招聘/企业)、
    谁在线,才能在网页上把任务派给指定节点。
    """
    __tablename__ = "collect_node"

    id = Column(Integer, primary_key=True, autoincrement=True)
    node_id = Column(String(64), unique=True, nullable=False, comment="节点标识(节点自报,通常主机名)")
    hostname = Column(String(128), comment="主机名(展示用)")
    # 能力标签,逗号分隔:recruit=招聘候选人采集,company=企业岗位监控。
    # 云端据此过滤:只把某类任务派给声明了对应能力的节点。
    caps = Column(String(128), default="recruit", comment="能力标签(逗号分隔:recruit,company)")
    note = Column(String(128), comment="备注(可网页编辑,标注这台机干嘛的)")
    last_seen = Column(DateTime, comment="最后一次心跳时间(判在线)")
    created_at = Column(DateTime, default=datetime.now)


class LeakCheck(Base):
    """泄密校验:候选人绑定简历库人员后,AI 校验其采集到的简历信息是否泄露
    半糖去冰的关键信息(项目/产品/技术/客户等)。

    为什么按 geek_id + person_id 关联:校验对象是"这个采集候选人的简历内容",
    绑定确认了他就是我司某人后才校验(自己人跳槽简历里写了内部机密才叫泄密)。
    一条绑定对应一条校验记录;重新校验就地更新。
    """
    __tablename__ = "leak_check"

    id = Column(Integer, primary_key=True, autoincrement=True)
    geek_id = Column(String(128), nullable=False, index=True, comment="采集候选人唯一标识")
    person_id = Column(Integer, nullable=False, index=True, comment="简历库人员 id")
    # 校验状态:pending=排队/校验中,ok=校验完成(看 verdict),failed=校验出错
    status = Column(String(16), default="pending", comment="校验状态(pending/ok/failed)")
    # 结论:leak=判定泄露,suspect=存疑需人工看,clean=未发现泄露;空=还没出结果
    verdict = Column(String(16), default="", comment="结论(leak/suspect/clean)")
    # 命中的敏感点(AI 列出的、简历里涉及半糖去冰的具体内容),JSON 字符串数组
    hits_json = Column(Text, comment="命中的敏感信息点(JSON 数组)")
    # AI 给出的整体理由/说明(便于人工复核判断为何这么定)
    reason = Column(Text, comment="AI 判定理由说明")
    # 校验用了哪部分内容:detail=详细(detail_json),brief=简要字段
    source = Column(String(16), default="", comment="校验依据来源(detail/brief)")
    checked_at = Column(DateTime, comment="校验完成时间")
    created_at = Column(DateTime, default=datetime.now)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now)

    __table_args__ = (
        # 一对绑定只留一条校验记录,重复校验幂等更新
        UniqueConstraint("geek_id", "person_id", name="uq_leak_check"),
    )


class BrandPosition(Base):
    """企业(品牌)的【真实职位分类】—— 来自接口 querylist.json 的 positionList。

    为什么要它:前端原来写死 BOSS 全站 12 类职位让用户选,但那是全站分类,
    不是这个企业实际招的。接口响应本就带 positionList(该企业真实职类+每类岗位数),
    采集时顺手存下来,加关注选职类时按 brand_id 拉真实的,显示"技术(97)"这种。

    每次采集按 brand_id 覆盖刷新(job_count 会变)。code="0" 是"全部",不单独存。
    """
    __tablename__ = "brand_position"

    id = Column(Integer, primary_key=True, autoincrement=True)
    brand_id = Column(String(128), nullable=False, index=True, comment="品牌标识(encryptBrandId)")
    position_code = Column(String(16), nullable=False, comment="职位类型code(如100000)")
    position_name = Column(String(64), default="", comment="职位类型名(如'技术')")
    job_count = Column(Integer, default=0, comment="该职类在招岗位数(采集时的快照)")
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now)

    __table_args__ = (
        # (品牌,职类)唯一:同一企业每个职类一行,重采覆盖
        UniqueConstraint("brand_id", "position_code", name="uq_brand_position"),
    )


class AppSetting(Base):
    """通用单行 KV 配置表:key 唯一,value 存 JSON 字符串。

    为什么用 KV 而非专用表:配置项以后会加(企业自动采集、别的模块),
    每加一项就建表/迁移太重。KV 一张表通吃,value 里塞 JSON,读时解析。
    目前用于:企业监控自动采集调度配置(key='company_schedule')。
    """
    __tablename__ = "app_setting"

    id = Column(Integer, primary_key=True, autoincrement=True)
    key = Column(String(64), nullable=False, unique=True, comment="配置键(唯一)")
    value = Column(Text, comment="配置值(JSON 字符串)")
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now)


class PendingBroadcast(Base):
    """整轮汇总播报的暂存区(播报固定走整轮汇总→简要+文档)。

    逐轨道(brand+分类)采完是异步、彼此间隔冷却的,没法在单个轨道入库时就知道"整轮采完了"。
    于是每个分类采完先把它的变动摘要登记到这里(按企业聚合),并把该企业的 flush 截止时间
    往后推;企业安静一段时间(不再有新分类入库)后,汇总它名下所有分类的变动发一张企业卡片。
    颗粒度=企业:一个企业一张卡,内含该企业本轮各分类的新增/下架/改动。
    """
    __tablename__ = "pending_broadcast"

    id = Column(Integer, primary_key=True, autoincrement=True)
    brand_id = Column(String(128), nullable=False, index=True, comment="企业brand_id")
    brand_name = Column(String(128), default="", comment="企业名(展示用)")
    position_lv1 = Column(String(16), nullable=False, comment="分类code")
    # 该分类这次采完拼好的变动文案片段(精简版 build_track_text 产出);空=无变动不占位。
    # 供【降级卡片】用(群里发,保持精简)。
    segment = Column(Text, comment="该分类的变动文案片段(精简,降级卡片用)")
    # 详细版文案(build_track_detail 产出:新增列全字段+JD正文,改动列前→后)。供【文档追写】用。
    # 和 segment 分开存:文档要详细、群卡片要精简,两份互不干扰。
    segment_detail = Column(Text, comment="详细变动文案(含JD/前后对比,文档追写用)")
    # 该分类的变动计数(汇总卡标题用):新增/下架/改动
    n_added = Column(Integer, default=0)
    n_removed = Column(Integer, default=0)
    n_changed = Column(Integer, default=0)
    # 下架比例异常标记(1=疑似批量下架,需人工复核)。异常分类【也进暂存区】而不是立即
    # 单独发告警:必须等整轮所有轨道采完再一起发,否则半途发的"批量下架"往往只是本轮
    # 还没采到那些岗位(采集顺序造成的假象)。flush 时按此标记把该分类渲染成告警段落。
    abnormal = Column(Integer, default=0, comment="1=下架比例异常,需人工复核")
    # flush 截止时间:每次同企业有新分类入库就往后推,过了这个点还没新入库就发汇总
    flush_after = Column(DateTime, nullable=False, index=True, comment="到这个时刻可汇总发送")
    created_at = Column(DateTime, default=datetime.now)

    __table_args__ = (
        # (企业,分类)唯一:同企业同分类本轮重复采只保留最新一次的变动
        UniqueConstraint("brand_id", "position_lv1", name="uq_pending_brand_pos"),
    )


class BroadcastLog(Base):
    """群播报日志:每次发飞书群(岗位变动/告警/测试/重发)记一条,供前端查历史、重发。

    为什么留痕:原来播报发完即忘,出问题(没发到/发错群)无从追溯,也没法重发。
    这张表让播报可管理——看历史、重发某条、测试发送验证配置。
    """
    __tablename__ = "broadcast_log"

    id = Column(Integer, primary_key=True, autoincrement=True)
    title = Column(String(64), comment="卡片标题(如'企业岗位变动')")
    text = Column(Text, comment="卡片正文(lark_md)")
    template = Column(String(16), default="orange", comment="卡片头色(orange/red)")
    target_chats = Column(String(512), default="", comment="目标群chat_id(逗号分隔,空=所有群)")
    sent_count = Column(Integer, default=0, comment="实际成功发送的群数")
    ok = Column(Integer, default=0, comment="是否发送成功(1=至少发到1个群)")
    # 来源:company(岗位变动)/alert(告警)/test(测试)/resend(重发)。供前端分类看
    source = Column(String(16), default="company", comment="来源类型")
    source_brand = Column(String(128), default="", comment="来源企业brand_id(岗位变动才有)")
    source_pos = Column(String(16), default="", comment="来源分类code(岗位变动才有)")
    source_name = Column(String(256), default="", comment="来源企业名·分类名(展示用)")
    created_at = Column(DateTime, default=datetime.now, index=True)


class MatchAiCache(Base):
    """AI 精判结果缓存:一条 = 一对(采集候选人, 简历库人员)的判定。

    目的:判过一次就存下来,同一对且双方画像没变就直接读缓存,不再调 AI(省钱省时)。
    失效靠 sig(双方身份锚点画像的哈希):画像变了 sig 就变,自动重判;没变永不重判。
    """
    __tablename__ = "match_ai_cache"
    __table_args__ = (
        UniqueConstraint("geek_id", "person_id", name="uq_match_ai_pair"),
        Index("idx_match_ai_geek", "geek_id"),
        Index("idx_match_ai_person", "person_id"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    geek_id = Column(String(128), nullable=False, comment="采集候选人 geek_id")
    person_id = Column(Integer, nullable=False, comment="简历库人员 id")
    sig = Column(String(64), nullable=False, comment="双方画像哈希,变了即缓存失效")
    verdict = Column(String(16), comment="档位:高度可能/可能/存疑/排除")
    score = Column(Integer, default=0, comment="相似度分 0-100")
    reason = Column(String(128), default="", comment="一句话理由")
    created_at = Column(DateTime, default=datetime.now)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now)
