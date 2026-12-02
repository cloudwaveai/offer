"""采集器轻量配置:读 collector 根目录的 config.toml。

只提供采集所需的字段,不碰数据库/飞书/AI 那些(那些是云端的事)。
crawler 里的 cdp.py / launcher.py 用 `from .config import settings` 引这里。

字段来源:config.toml(找不到就用安全默认)。node 侧配置用 toml 不用 .env,和 news 采集节点一致。
"""
import os
import sys
from pathlib import Path

try:
    import tomllib  # Python 3.11+ 自带
except ModuleNotFoundError:  # 3.10 及以下兜底(理论上要求 3.11+)
    tomllib = None


def _app_root() -> Path:
    """采集器根目录:config.toml / browser_data 都以它为基准。

    - 源码运行:crawler 的上一级(collector 根目录)。
    - PyInstaller 打包(onefile):sys.frozen 为真,此时 __file__ 指向临时
      解包目录(_MEIxxxx),绝不能拿它找配置。要用 exe 实际所在目录
      (sys.executable 的父目录),这样用户把 config.toml 放 exe 旁边才生效。
    """
    if os.environ.get("COLLECTOR_DATA_DIR"):
        return Path(os.environ["COLLECTOR_DATA_DIR"]).resolve()
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


# config.toml 放在采集器根目录(源码=crawler 上一级;打包=exe 所在目录)
_ROOT = _app_root()
# 默认读 config.toml;本地排查时可用环境变量 COLLECTOR_CONFIG 指定别的
# (如 config.local.toml,推给本地后端而非真云端):
#   Windows: set COLLECTOR_CONFIG=config.local.toml && python collect.py ...
#   bash:    COLLECTOR_CONFIG=config.local.toml python collect.py ...
_CONFIG_NAME = os.environ.get("COLLECTOR_CONFIG", "config.toml")
_CONFIG_PATH = Path(_CONFIG_NAME) if os.path.isabs(_CONFIG_NAME) else (_ROOT / _CONFIG_NAME)


class Settings:
    """采集配置。属性对齐原 backend settings 里 crawler 用到的那几个字段。"""

    def __init__(self, data: dict):
        server = data.get("server", {})
        chrome = data.get("chrome", {})
        node = data.get("node", {})

        # —— 云端推送(collect.py 用)——
        self.remote_api_url: str = server.get("remote_api_url", "")
        self.ingest_key: str = server.get("ingest_key", "")

        # —— 本地 OCR 服务地址(ocr 任务用):节点当桥梁,下载 PDF 后 POST 给它识别 ——
        # 端口写死 8085(与 OCR 服务默认一致),不放 config,省得用户填错。
        self.ocr_service_url: str = os.environ.get("OCR_SERVICE_URL", "http://127.0.0.1:8085")
        self.embedded_browser: bool = os.environ.get("COLLECTOR_EMBEDDED_BROWSER") == "1"

        # —— 节点身份 —— id 和 caps 不再从 config 读,改由 node_state 管:
        #   id  首次运行自动分配落盘,用户不用填(config 仍可显式覆盖,高级用法)。
        #   caps 由 exe 菜单切换、落盘 node_state.json。
        # 这里只读 config 里可能存在的显式覆盖值,传给 node_state 做兜底优先级判断。
        from . import node_state
        self._config_node_id: str = str(node.get("id", "")).strip()
        _cfg_caps = node.get("caps")
        if isinstance(_cfg_caps, str):
            _cfg_caps = [c.strip() for c in _cfg_caps.split(",") if c.strip()]
        self.node_id: str = node_state.get_node_id(self._config_node_id)
        self.node_caps: list = node_state.get_caps(_cfg_caps)

        # —— 本机 Chrome(crawler 用)——
        self.chrome_path: str = chrome.get(
            "chrome_path", r"C:\Program Files\Google\Chrome\Application\chrome.exe")
        self.cdp_port: int = int(chrome.get("cdp_port", 9222))
        # 企业监控线端口(和招聘线 9222 物理隔离,见记忆 cdp-fixed-port)
        self.company_cdp_port: int = int(chrome.get("company_cdp_port", 9223))
        # 登录态目录:相对路径按 collector 根目录展开成绝对路径
        raw_dir = chrome.get("user_data_dir", "./browser_data")
        self.browser_user_data_dir: str = (
            raw_dir if os.path.isabs(raw_dir) else str(_ROOT / raw_dir))
        raw_company_dir = chrome.get("company_user_data_dir", "./company_browser_data")
        self.company_browser_user_data_dir: str = (
            raw_company_dir if os.path.isabs(raw_company_dir) else str(_ROOT / raw_company_dir))
        if not all(1 <= port <= 65535 for port in (self.cdp_port, self.company_cdp_port)):
            raise ValueError("浏览器调试端口必须在 1~65535 之间")
        if self.cdp_port == self.company_cdp_port:
            raise ValueError("招聘线和企业线必须使用不同的浏览器调试端口")
        if (os.path.normcase(os.path.realpath(self.browser_user_data_dir)) ==
                os.path.normcase(os.path.realpath(self.company_browser_user_data_dir))):
            raise ValueError("招聘线和企业线必须使用不同的浏览器登录态目录")

        # —— BOSS 搜索页(launcher 打开它;固定地址,见项目记忆 boss-urls)——
        self.search_url: str = chrome.get(
            "search_url", "https://www.zhipin.com/web/chat/search")
        self.company_start_url: str = "https://www.zhipin.com/"

    @property
    def cdp_endpoint(self) -> str:
        """CDP HTTP 端点(cdp.py 探活/取 target 用)。"""
        return f"http://127.0.0.1:{self.cdp_port}"

    @property
    def company_cdp_endpoint(self) -> str:
        return f"http://127.0.0.1:{self.company_cdp_port}"

    @property
    def caps_str(self) -> str:
        """能力标签逗号串(上报云端 X-Node-Caps / 心跳用)。"""
        return ",".join(self.node_caps)


def _load() -> Settings:
    data = {}
    if _CONFIG_PATH.exists() and tomllib is not None:
        try:
            with open(_CONFIG_PATH, "rb") as f:
                data = tomllib.load(f)
        except Exception as e:
            print(f"[config] 读取 config.toml 失败,用默认值: {e}")
    return Settings(data)


# 模块级单例,和原 backend settings 用法一致
settings = _load()
