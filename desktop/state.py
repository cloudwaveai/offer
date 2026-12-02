"""桌面软件的持久化配置与进程运行信息。"""
import json
import os
from pathlib import Path
import secrets
import socket
import threading
import tempfile
from .storage import CONTRACT, prepare_storage

_write_lock = threading.Lock()
WORKER_ROLES = ("recruit", "company")


def worker_node_id(role):
    if role not in WORKER_ROLES:
        raise ValueError("未知采集角色")
    return "desktop-" + role


def refresh_collector_settings(settings):
    settings.ocr_service_url = load_settings()["ocr_service_url"]

SERVICE_FIELDS = (
    "ocr_service_url", "deepseek_api_key", "deepseek_base_url", "deepseek_model",
    "ai_api_format", "deepseek_max_tokens", "deepseek_timeout_seconds",
    "feishu_app_id", "feishu_app_secret", "feishu_base_url", "feishu_encrypt_key",
    "feishu_verification_token", "feishu_admin_ids", "feishu_bot_open_id", "feishu_bot_name",
    "leak_keywords",
)
SECRET_FIELDS = frozenset({"deepseek_api_key", "feishu_app_secret", "feishu_encrypt_key",
                           "feishu_verification_token"})
DEFAULT_SERVICE_VALUES = {
    "ocr_service_url": "http://127.0.0.1:8085", "deepseek_base_url": "",
    "deepseek_model": "", "feishu_base_url": "https://open.feishu.cn",
    "ai_api_format": "openai", "deepseek_max_tokens": None, "deepseek_timeout_seconds": None,
}


def data_root() -> Path:
    override = os.environ.get("OFFER_DESKTOP_DATA")
    if override:
        return Path(override).resolve()
    return Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / CONTRACT['data_directory']


def read_json(path: Path) -> dict:
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"配置格式错误: {path.name}")
    return data


def write_json(path: Path, data: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    with _write_lock:
        descriptor, name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
        temporary = Path(name)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                json.dump(data, stream, ensure_ascii=False, indent=2)
                stream.flush()
                os.fsync(stream.fileno())
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def load_settings() -> dict:
    return {**DEFAULT_SERVICE_VALUES, **read_json(data_root() / CONTRACT['settings_file'])}


def initialize() -> dict:
    root = data_root()
    root.mkdir(parents=True, exist_ok=True)
    path = root / CONTRACT['settings_file']
    config = read_json(path)
    existing = path.exists() or any((root / name).exists() for name in CONTRACT['databases'])
    for field in CONTRACT['required_secrets']:
        if not isinstance(config.get(field), str) or not config[field].strip():
            if existing:
                raise RuntimeError("已有数据或配置，但关键凭据/加密配置缺失，请恢复 settings.json；不会自动重置")
            config[field] = secrets.token_urlsafe(32)
    config = {**DEFAULT_SERVICE_VALUES, **config}
    prepare_storage(root)
    if not path.exists():
        write_json(path, config)
    return config


def free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def create_runtime() -> dict:
    config = initialize()
    # The host owns every page; desktop collectors never discover debugger ports.
    server_port = free_port()
    runtime = {"server_port": server_port, "recruit_port": None, "company_port": None,
               "platform_ports": {}, "browser_transport":"electron-native",
               "bootstrap_token": secrets.token_urlsafe(32)}
    write_json(data_root() / "runtime.json", runtime)
    collector = (
        "[server]\n"
        f'remote_api_url = "http://127.0.0.1:{server_port}"\n'
        f'ingest_key = "{config["ingest_key"]}"\n\n'
        "[chrome]\n"
        # Legacy CLI config fields are retained for schema compatibility, never bound by the desktop.
        "cdp_port = 9222\ncompany_cdp_port = 9223\n"
        'user_data_dir = "./browser/recruit"\n'
        'company_user_data_dir = "./browser/company"\n'
    )
    (data_root() / "collector-runtime.toml").write_text(collector, encoding="utf-8")
    if not (data_root() / "node_state.json").exists():
        write_json(data_root() / "node_state.json", {"node_id": "desktop", "caps": list(WORKER_ROLES)})
    return runtime


def worker_environment() -> dict:
    config = load_settings()
    env = dict(os.environ)
    root = data_root()
    env.update({"OFFER_DESKTOP_DATA": str(root), "COLLECTOR_DATA_DIR": str(root),
                "COLLECTOR_CONFIG": str(root / "collector-runtime.toml"),
                "COLLECTOR_EMBEDDED_BROWSER": "1", "PYTHONIOENCODING": "utf-8",
                "RESUME_UPLOAD_DIR": str(root / "uploads" / "resume"),
                "RESUME_INBOX_DIR": str(root / "uploads" / "inbox"),
                "SUMMARY_CONCURRENCY": "2", "ADMIN_USERNAME": "admin"})
    env["NO_PROXY"] = env.get("NO_PROXY", "") + ",127.0.0.1,localhost"
    env['AI_PROMPTS_PATH'] = str(root / 'ai-prompts.json')
    env['AI_SETTINGS_PATH'] = str(root / 'settings.json')
    from .database_config import environment
    env.update(environment(config,root))
    for field in SERVICE_FIELDS + ("secret_key", "ingest_key", "field_enc_key", "admin_password", "ai_openai_transport"):
        if field in config and config[field] is not None:
            env[field.upper()] = str(config[field])
        else:
            env.pop(field.upper(), None)
    return env
