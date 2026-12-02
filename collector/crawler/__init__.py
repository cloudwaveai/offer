__all__ = ["crawler"]


def __getattr__(name):
    # 解析子进程只导入 worker，不应因此加载浏览器、网络或节点配置。
    if name == "crawler":
        from .browser import crawler
        globals()[name] = crawler
        return crawler
    raise AttributeError(name)
