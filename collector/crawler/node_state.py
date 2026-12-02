"""节点本地状态:node_id 自动分配 + caps 能力可切换,存 exe 旁边的 node_state.json。

为什么要它(不塞进 config.toml 让用户填):
- node_id 不该让用户手填。首次运行自动生成一个短码,落盘复用,云端据此认这台机、
  按 id 派任务。换机器/删文件会重新生成,天然不串。
- caps(这台机能干的活:招聘/企业/OCR)在菜单里切换,写这个文件,不用手改 config。

存放位置:exe 所在目录(和 config.toml 同级),绝不打进 exe——打进去所有分发副本
会共用同一个 id,云端就分不清谁是谁。逻辑同 config.py 的 _app_root。
"""
import json
import os
import sys
from pathlib import Path

# 合法能力标签(与云端 mode_cap 对齐:recruit=招聘采集 company=企业监控 ocr=简历识别)
VALID_CAPS = ("recruit", "company", "ocr")
_STATE_NAME = "node_state.json"


def _app_root() -> Path:
    """状态文件的基准目录:源码=collector 根;打包=exe 所在目录。逻辑同 config._app_root。"""
    if os.environ.get("COLLECTOR_DATA_DIR"):
        return Path(os.environ["COLLECTOR_DATA_DIR"]).resolve()
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def _state_path() -> Path:
    return _app_root() / _STATE_NAME


def _load() -> dict:
    p = _state_path()
    if p.exists():
        try:
            with open(p, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
        except Exception:
            pass  # 文件坏了就当空,下面会重建
    return {}


def _save(data: dict) -> None:
    """写状态文件。写失败不抛(比如目录只读),只是下次再生成。"""
    try:
        with open(_state_path(), "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"[node_state] 保存失败(不影响运行): {e}")


def get_node_id(config_id: str = "") -> str:
    """取本机已知的节点 id:config.toml 显式配了就用配的(高级用法);
    否则读本地落盘的 id;都没有返回空串——空串表示还没注册,由 agent 首次心跳时
    向云端要一个(云端生成唯一 id 下发),再调 save_node_id 落盘。

    id 存在单独的 node_state.json,不受用户替换 config.toml 影响。
    """
    if config_id and config_id.strip():
        return config_id.strip()
    data = _load()
    return str(data.get("node_id", "")).strip()


def save_node_id(node_id: str) -> None:
    """把云端下发的 node_id 落盘复用。空值不写。"""
    node_id = (node_id or "").strip()
    if not node_id:
        return
    data = _load()
    data["node_id"] = node_id
    _save(data)
    print(f"[node_state] 已保存云端分配的节点 id: {node_id}")


def get_caps(config_caps: list | None = None) -> list:
    """取能力标签:优先本地状态(菜单切换的);没有则用 config 传入;再没有默认 recruit。"""
    data = _load()
    caps = data.get("caps")
    if isinstance(caps, list) and caps:
        return [c for c in caps if c in VALID_CAPS] or ["recruit"]
    if config_caps:
        return [c for c in config_caps if c in VALID_CAPS] or ["recruit"]
    return ["recruit"]


def set_caps(caps: list) -> list:
    """菜单切换能力时调用:校验、去重、落盘。返回落盘后的 caps。"""
    clean = []
    for c in caps:
        c = str(c).strip()
        if c in VALID_CAPS and c not in clean:
            clean.append(c)
    if not clean:
        clean = ["recruit"]
    data = _load()
    data["caps"] = clean
    _save(data)
    return clean
