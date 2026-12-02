"""采集允许的页面命令，限制后续维护时意外引入脚本执行或请求改写。"""

PAGE_COMMANDS = frozenset({
    "Network.enable", "Network.getResponseBody",
    "DOM.enable", "DOM.getDocument", "DOM.performSearch", "DOM.getSearchResults",
    "DOM.discardSearchResults", "DOM.getOuterHTML", "DOM.getBoxModel",
    "Page.enable", "Page.getLayoutMetrics",
    "Input.dispatchMouseEvent", "Input.dispatchKeyEvent", "Input.insertText",
})


def check_page_command(method: str, *, allow_navigation: bool = False):
    if method not in PAGE_COMMANDS and not (allow_navigation and method == "Page.navigate"):
        raise ValueError(f"采集器不支持页面命令: {method}")
