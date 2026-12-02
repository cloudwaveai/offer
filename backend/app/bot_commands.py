"""飞书机器人指令路由。

同构自 sync 项目 app/commands.py 的分发方式:按消息首词匹配指令,返回要回传的文本。
现阶段先搭骨架——具体业务指令待定,但保留"加指令"的口子:
  - 在 _READONLY / 写指令处登记指令名;
  - 在 route() 里加一个 if 分支实现它。

只读指令:任何群成员可发。写指令:main 里已做发送者管理员鉴权,这里只管执行。
"""
import logging

log = logging.getLogger("bot_commands")

# 只读指令白名单(不改数据,任何群成员可发)。写指令由 main 侧做管理员鉴权。
READONLY_CMDS = frozenset({"帮助", "help", "?", "ping"})

_HELP_TEXT = (
    "招聘机器人已连接。可用指令:\n"
    "  帮助 / help — 显示本说明\n"
    "  ping — 连通性测试(回 pong)\n"
    "\n(更多指令陆续接入)"
)


def is_readonly(text: str) -> bool:
    """首词是否只读指令。空/未知一律视为写操作(fail-closed)。"""
    head = (text or "").strip().split()[:1]
    return bool(head) and head[0] in READONLY_CMDS


def route(text: str, db=None) -> str:
    """指令分发:按首词匹配,返回要回传群里的文本。

    db 预留给将来查库类指令(如"节点列表""采集记录")。现阶段用不到。
    """
    text = (text or "").strip()
    if not text:
        return ""
    head = text.split()[0]

    if head in ("帮助", "help", "?"):
        return _HELP_TEXT
    if head == "ping":
        return "pong"

    # 未知指令:回显 + 提示帮助。保证"至少能回传消息"。
    return f"收到:{text}\n(暂无此指令,发「帮助」看可用指令)"
