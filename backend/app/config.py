"""应用配置:从 .env 读取,pydantic-settings 统一管理"""
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    db_host: str = "localhost"
    db_port: int = 3306
    db_user: str = "root"
    db_password: str = ""
    db_name: str = "boss_recruit"
    sqlite_path: str = ""
    collector_embedded_browser: bool = False

    api_port: int = 8000

    # 采集已下放本地采集节点(collector/),后端不再连浏览器,故删去
    # browser/cdp/chrome/url 等本机浏览器配置。

    # 鉴权
    secret_key: str  # Set SECRET_KEY in the environment or .env
    token_expire_hours: int = 24 * 7  # token 有效期

    # 初始管理员账号:仅 user 表为空时创建。生产必须在 .env 配强口令,别用默认。
    admin_username: str = "admin"
    admin_password: str  # Required: ADMIN_PASSWORD

    # 采集数据推送共享密钥:本地采集节点(collector/)与本后端填同一个长随机串(32+字节)。
    # 采集节点带此密钥 POST /api/ingest/candidates,后端据此校验来源。
    # 生成:python -c "import secrets;print(secrets.token_urlsafe(32))"
    ingest_key: str = ""

    # 字段级加密主密钥(手机号/真名/邮箱 AES-256-GCM 加密用)。
    # 生产必须在 .env 配一个随机值:python -c "import secrets;print(secrets.token_urlsafe(32))"
    # 警告:此密钥一旦丢失,所有加密字段永久无法解密。留空则由 secret_key 派生(仅兜底,不安全)。
    field_enc_key: str = ""

    # 飞书自建应用(简历库拉取通讯录人员用)。真实值写到 .env,不入库不硬编码
    feishu_app_id: str = ""
    feishu_app_secret: str = ""
    feishu_base_url: str = "https://open.feishu.cn"  # 国内版;海外版改 open.larksuite.com

    # —— 飞书机器人(事件订阅:群里 @机器人 发指令,回传消息)——
    # Encrypt Key:飞书后台「事件订阅」开启加密后填这里,body 走 AES 解密。留空=明文模式。
    feishu_encrypt_key: str = ""
    # Verification Token:飞书后台事件订阅页的校验 token,防伪造(明文模式下唯一防线)。
    feishu_verification_token: str = ""
    # 管理员 id 名单(逗号分隔 open_id/user_id):写操作指令仅限名单内的人。
    # 空名单=没人能发写指令(fail-closed),只读指令任何人可发。
    feishu_admin_ids: str = ""
    # 机器人身份,用于群消息判断"是不是艾特了机器人本人"。两者都留空时,信任飞书平台
    # 已只推@机器人的消息(需在飞书后台把机器人「消息接收范围」设为默认"仅@机器人")。
    # 若后台开了"接收群里所有消息",则必须配下面之一,否则@别人也会误触发回复。
    feishu_bot_open_id: str = ""   # 机器人 open_id(ou_ 开头),最精确
    feishu_bot_name: str = ""      # 机器人显示名(如"人事管理"),没 open_id 时按名兜底

    @property
    def feishu_admin_id_set(self) -> set:
        """管理员 id 集合(去空白)。写指令鉴权用。"""
        return {x.strip() for x in (self.feishu_admin_ids or "").split(",") if x.strip()}

    # 简历 PDF 本地存储目录(不用 docker,直接落磁盘)
    resume_upload_dir: str = "./uploads/resume"
    # 简历暂存区目录:上传先进这里,确认绑定后再转入正式简历目录
    resume_inbox_dir: str = "./uploads/inbox"

    # 图像 OCR 已从云端拆走(改由本地 OCR 节点轮询处理),后端只做文本层提取,
    # 故删去 ocr_service_url。将来接本地 OCR 节点走 ingest 密钥,不需要此配置。

    # Storage/environment keys are retained for compatibility; no provider/model is preselected.
    deepseek_api_key: str = ""
    deepseek_base_url: str = ""
    deepseek_model: str = ""
    ai_api_format: str = "openai"
    ai_openai_transport: str = ""  # Internal compatibility for existing Responses configurations.
    ai_prompts_path: str = ""
    ai_settings_path: str = ""
    deepseek_max_tokens: int | None = None
    summary_concurrency: int = 10
    deepseek_timeout_seconds: int | None = None

    # —— 泄密校验 —— 候选人绑定简历库人员后,AI 校验其简历是否泄露半糖去冰关键信息。
    # leak_keywords:半糖去冰敏感词清单(逗号分隔,可空)。作为 AI 判断的辅助信号,
    #   命中即强提示;留空则完全靠 AI 按业务语义判断。随时可在 .env 配,不改代码。
    leak_keywords: str = ""

    @property
    def leak_keyword_list(self) -> list:
        """敏感词清单(去空白去重)。泄密校验 prompt 里带上,命中即强提示。"""
        seen = []
        for x in (self.leak_keywords or "").split(","):
            x = x.strip()
            if x and x not in seen:
                seen.append(x)
        return seen

    @property
    def database_url(self) -> str:
        if self.sqlite_path:
            from sqlalchemy.engine import URL
            return URL.create("sqlite", database=self.sqlite_path)
        # pymysql 驱动;charset 用 utf8mb4 支持 emoji
        # 用户名/密码必须 URL 编码:密码含 @ : / # ? 等特殊字符时,
        # 直接拼进 URL 会破坏 user:pass@host 结构(如密码 xx@2026 会把 host 解析错)。
        from urllib.parse import quote_plus
        user = quote_plus(self.db_user)
        pwd = quote_plus(self.db_password)
        return (
            f"mysql+pymysql://{user}:{pwd}"
            f"@{self.db_host}:{self.db_port}/{self.db_name}?charset=utf8mb4"
        )


settings = Settings()
