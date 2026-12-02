"""数据库连接:SQLAlchemy engine + session,以及自动建库建表"""
import pymysql
from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.orm import sessionmaker, declarative_base

from .config import settings

_sqlite = bool(settings.sqlite_path)
engine = create_engine(
    settings.database_url, pool_pre_ping=True, echo=False,
    **({"connect_args": {"check_same_thread": False, "timeout": 30}} if _sqlite else {}),
)
if _sqlite:
    @event.listens_for(engine, "connect")
    def _sqlite_connection(connection, record):
        cursor = connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=30000")
        cursor.close()
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


def ensure_database():
    """连接 MySQL(不指定库),若目标库不存在则创建。避免首次启动报错。"""
    if _sqlite:
        from pathlib import Path
        Path(settings.sqlite_path).resolve().parent.mkdir(parents=True, exist_ok=True)
        return
    conn = pymysql.connect(
        host=settings.db_host,
        port=settings.db_port,
        user=settings.db_user,
        password=settings.db_password,
        charset="utf8mb4",
    )
    try:
        with conn.cursor() as cur:
            cur.execute(
                f"CREATE DATABASE IF NOT EXISTS `{settings.db_name}` "
                f"DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
            )
        conn.commit()
    finally:
        conn.close()


# person 表后加的列:create_all 不会给已存在的表补列,这里启动时按需 ALTER。
# 列名 -> 建列 SQL 片段。新增字段往这里加即可,幂等(已存在则跳过)。
_PERSON_ADDED_COLUMNS = {
    "resume_summary": "ADD COLUMN resume_summary TEXT COMMENT '归纳结构化信息(JSON)'",
    "resume_summary_status": "ADD COLUMN resume_summary_status VARCHAR(16) DEFAULT 'none' COMMENT '归纳状态'",
    "real_name": "ADD COLUMN real_name VARCHAR(256) COMMENT '法定姓名密文'",
    # 盲索引列:加密字段没法 LIKE,用 HMAC 整串等值匹配做精确搜
    "real_name_bidx": "ADD COLUMN real_name_bidx VARCHAR(64) COMMENT '真名盲索引'",
    "mobile_bidx": "ADD COLUMN mobile_bidx VARCHAR(64) COMMENT '手机号盲索引'",
    # 禁用标记:测试账号等不参与匹配。默认 0(不禁用)
    "disabled": "ADD COLUMN disabled INT DEFAULT 0 COMMENT '是否禁用(1=禁用,不参与匹配)'",
    # 识别质量提示:简历被截断/缩放等,识别成功但可能不全,标出来供人工复核
    "resume_flag": "ADD COLUMN resume_flag VARCHAR(128) DEFAULT '' COMMENT '识别质量提示(空=正常)'",
    # 在职状态:飞书全量同步时判定,这次没拉到=离职。已有行默认 active(在职)。
    "employment_status": "ADD COLUMN employment_status VARCHAR(16) DEFAULT 'active' COMMENT '在职状态:active/left'",
    "left_at": "ADD COLUMN left_at DATETIME NULL COMMENT '判定离职的时间(重新在职则清空)'",
}

# 已存在的列需放宽长度以容纳密文(base64 比原文长)。MODIFY 幂等,重复执行无害。
_PERSON_WIDEN_COLUMNS = {
    "mobile": "MODIFY COLUMN mobile VARCHAR(256) COMMENT '手机号密文'",
    "email": "MODIFY COLUMN email VARCHAR(256) COMMENT '邮箱密文'",
    "real_name": "MODIFY COLUMN real_name VARCHAR(256) COMMENT '法定姓名密文'",
}


def _ensure_person_columns():
    """给已存在的 person 表补齐后加的列(自愈,避免手动跑 ALTER)。"""
    from sqlalchemy import text
    with engine.begin() as conn:
        rows = conn.execute(text(
            "SELECT COLUMN_NAME FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA=:db AND TABLE_NAME='person'"
        ), {"db": settings.db_name}).fetchall()
        existing = {r[0] for r in rows}
        for col, ddl in _PERSON_ADDED_COLUMNS.items():
            if col not in existing:
                conn.execute(text(f"ALTER TABLE person {ddl}"))
        # 放宽已有列长度以容纳密文(只对已存在的列执行)
        for col, ddl in _PERSON_WIDEN_COLUMNS.items():
            if col in existing:
                conn.execute(text(f"ALTER TABLE person {ddl}"))


# candidate 表后加的列(同 person 的自愈思路)。detail_json 存点开详情才有的深度内容。
# job_seek_status:求职状态(离职-随时到岗/在职-考虑机会等),来自详情 applyStatusContent,
#   从 detail_json 里提出来单独成列,方便列表直接筛选/展示(列表接口本身没有这个字段)。
_CANDIDATE_ADDED_COLUMNS = {
    "detail_json": "ADD COLUMN detail_json TEXT COMMENT '详情结构化JSON(工作/项目/教育经历)'",
    "job_seek_status": "ADD COLUMN job_seek_status VARCHAR(32) COMMENT '求职状态(离职-随时到岗等,来自详情applyStatusContent)'",
    # 见到次数(去重取样节流)。DEFAULT 1:MySQL 加列时把存量老行全填 1(用户要求
    # "库里默认是一"),新人由 ORM 显式插 0("第一次见到的是0")。取样规则见 models。
    "seen_count": "ADD COLUMN seen_count INT DEFAULT 1 COMMENT '被采到次数(0=首采;取样节流用)'",
}


def _ensure_candidate_columns():
    """给已存在的 candidate 表补齐后加的列(自愈)。老库已有数据也能平滑加列。

    另含一次性列改名:老列 apply_status 名不副实(实存活跃度 activeDesc),改名为
    active_desc 消除歧义(求职状态另用 job_seek_status 列)。改名幂等:只有当老列
    还在、新列还没有时才 RENAME,已改过的库跳过。保留列内数据不丢。
    """
    from sqlalchemy import text
    with engine.begin() as conn:
        rows = conn.execute(text(
            "SELECT COLUMN_NAME FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA=:db AND TABLE_NAME='candidate'"
        ), {"db": settings.db_name}).fetchall()
        existing = {r[0] for r in rows}
        # 先做改名(apply_status→active_desc),再补新列,顺序不能反(否则新列判断会错)
        if "apply_status" in existing and "active_desc" not in existing:
            conn.execute(text(
                "ALTER TABLE candidate CHANGE COLUMN apply_status active_desc "
                "VARCHAR(32) COMMENT '活跃度(activeDesc,如今日活跃)'"))
            existing.discard("apply_status")
            existing.add("active_desc")
        for col, ddl in _CANDIDATE_ADDED_COLUMNS.items():
            if col not in existing:
                conn.execute(text(f"ALTER TABLE candidate {ddl}"))
        # 一次性删列:suspect_dirty 已废弃(脏数据改为丢弃不入库,不再标注)。
        # 存在才 DROP,幂等——删过的库跳过,不报错。
        if "suspect_dirty" in existing:
            conn.execute(text("ALTER TABLE candidate DROP COLUMN suspect_dirty"))


# collect_task 表后加的列(多节点管理:指定派给哪个节点)。
_COLLECT_TASK_ADDED_COLUMNS = {
    "target_node": "ADD COLUMN target_node VARCHAR(64) DEFAULT '' COMMENT '指定派给哪个节点(空=不指定)'",
}


def _ensure_collect_task_columns():
    """给已存在的 collect_task 表补 target_node 列(自愈)。"""
    from sqlalchemy import text
    with engine.begin() as conn:
        rows = conn.execute(text(
            "SELECT COLUMN_NAME FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA=:db AND TABLE_NAME='collect_task'"
        ), {"db": settings.db_name}).fetchall()
        existing = {r[0] for r in rows}
        for col, ddl in _COLLECT_TASK_ADDED_COLUMNS.items():
            if col not in existing:
                conn.execute(text(f"ALTER TABLE collect_task {ddl}"))


# pending_broadcast 表后加的列(详细版文案,文档追写用;精简版仍在 segment)。
_PENDING_BROADCAST_ADDED_COLUMNS = {
    "segment_detail": "ADD COLUMN segment_detail TEXT COMMENT '详细变动文案(含JD/前后对比,文档追写用)'",
    "abnormal": "ADD COLUMN abnormal INT DEFAULT 0 COMMENT '1=下架比例异常,需人工复核'",
}


def _ensure_pending_broadcast_columns():
    """给已存在的 pending_broadcast 表补 segment_detail 列(自愈)。"""
    from sqlalchemy import text
    with engine.begin() as conn:
        rows = conn.execute(text(
            "SELECT COLUMN_NAME FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA=:db AND TABLE_NAME='pending_broadcast'"
        ), {"db": settings.db_name}).fetchall()
        existing = {r[0] for r in rows}
        for col, ddl in _PENDING_BROADCAST_ADDED_COLUMNS.items():
            if col not in existing:
                conn.execute(text(f"ALTER TABLE pending_broadcast {ddl}"))


# company_job_jd 表后加的列(空岗位止损:天生无 JD 正文的岗位记账,达阈值不再重点)。
_COMPANY_JOB_JD_ADDED_COLUMNS = {
    "probe_count": "ADD COLUMN probe_count INT DEFAULT 0 COMMENT '点开取JD却没拿到正文的累计次数(空岗位止损)'",
}


def _ensure_company_job_jd_columns():
    """给已存在的 company_job_jd 表补 probe_count 列(自愈)。老库平滑加列,存量行填 0。"""
    from sqlalchemy import text
    with engine.begin() as conn:
        rows = conn.execute(text(
            "SELECT COLUMN_NAME FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA=:db AND TABLE_NAME='company_job_jd'"
        ), {"db": settings.db_name}).fetchall()
        existing = {r[0] for r in rows}
        for col, ddl in _COMPANY_JOB_JD_ADDED_COLUMNS.items():
            if col not in existing:
                conn.execute(text(f"ALTER TABLE company_job_jd {ddl}"))


# resume_inbox 表后加的列(内容去重用文件 hash)。
_RESUME_INBOX_ADDED_COLUMNS = {
    "file_hash": "ADD COLUMN file_hash VARCHAR(64) DEFAULT '' COMMENT 'PDF内容SHA-256(去重用)'",
}


def _ensure_resume_inbox_columns():
    """给已存在的 resume_inbox 表补 file_hash 列(自愈)。"""
    from sqlalchemy import text
    with engine.begin() as conn:
        rows = conn.execute(text(
            "SELECT COLUMN_NAME FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA=:db AND TABLE_NAME='resume_inbox'"
        ), {"db": settings.db_name}).fetchall()
        existing = {r[0] for r in rows}
        for col, ddl in _RESUME_INBOX_ADDED_COLUMNS.items():
            if col not in existing:
                conn.execute(text(f"ALTER TABLE resume_inbox {ddl}"))


def _ensure_sqlite_columns():
    """桌面库升级时补新字段，标量默认值回填旧记录。"""
    from sqlalchemy.schema import CreateColumn
    existing = inspect(engine)
    with engine.begin() as conn:
        for table in Base.metadata.sorted_tables:
            names = {column["name"] for column in existing.get_columns(table.name)}
            for column in table.columns:
                if column.name in names:
                    continue
                if column.primary_key:
                    raise RuntimeError(f"本地数据库缺少主键: {table.name}.{column.name}")
                ddl = str(CreateColumn(column).compile(dialect=engine.dialect))
                # SQLite 的已有表新增 NOT NULL 字段需要 server default。
                if column.server_default is None:
                    ddl = ddl.replace(" NOT NULL", "")
                conn.execute(text(f'ALTER TABLE "{table.name}" ADD COLUMN {ddl}'))
                if column.default is not None and column.default.is_scalar:
                    conn.execute(text(
                        f'UPDATE "{table.name}" SET "{column.name}"=:value '
                        f'WHERE "{column.name}" IS NULL'), {"value": column.default.arg})


def init_db():
    """建库 + 建表。启动时调用一次。"""
    ensure_database()
    # 导入模型以注册到 Base.metadata
    from . import models  # noqa: F401
    Base.metadata.create_all(bind=engine)
    if _sqlite:
        _ensure_sqlite_columns()
        _ensure_query_indexes()
        return
    _ensure_person_columns()  # 给已有 person 表补后加的列
    _ensure_candidate_columns()  # 给已有 candidate 表补 detail_json 列
    _ensure_collect_task_columns()  # 给已有 collect_task 表补 target_node 列
    _ensure_company_job_jd_columns()  # 给已有 company_job_jd 表补 probe_count 列
    _ensure_pending_broadcast_columns()  # 给已有 pending_broadcast 表补 segment_detail 列
    _ensure_resume_inbox_columns()  # 给已有 resume_inbox 表补 file_hash 列
    _ensure_query_indexes()


def _ensure_query_indexes():
    """create_all 不给已有表补索引；只补本次新增的查询索引。"""
    from .models import CollectTask
    for index in CollectTask.__table__.indexes:
        if index.name in ("ix_collect_task_status_mode_id", "ix_collect_task_node_status"):
            index.create(bind=engine, checkfirst=True)


def get_db():
    """FastAPI 依赖:每个请求一个 session"""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
