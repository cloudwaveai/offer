"""采集流程时间线追踪器(排查专用)。

目的:把"我(脚本)做了什么"和"浏览器(BOSS 页面)发生了什么"按时间顺序
记到同一个文件里,用来定位"采集时页面被刷新/条件被冲掉"到底是谁触发的。

设计:
- 单例式全局 tracer,任何模块 import 后直接 trace.log(...) 记一行。
- 每行带【自采集开始的相对毫秒】,方便看事件先后与间隔。
- 记录落到 collector/logs/collect_trace_<时间戳>.log,同时打印到控制台。
- 只写日志,绝不发任何 CDP 命令、绝不碰浏览器(纯旁路,零副作用)。

关注的关键事件(浏览器侧,由 session 的读循环喂进来):
- Page.frameStartedLoading / frameNavigated / frameStoppedLoading:帧导航
- Page.frameScheduledNavigation:有代码安排了一次导航(能抓到"谁要刷新")
- 主 frame 的 navigated:整页跳转/刷新(这是最想抓的"元凶")
- Network geeks.json 的 请求发出 / 响应到达 / 响应体拿到
"""
import os
import time
from datetime import datetime


class Tracer:
    """全局时间线记录器。start() 开一个新会话文件,log() 记一行。"""

    def __init__(self):
        self._fp = None
        self._t0 = None
        self._path = None

    def start(self, tag: str = "") -> str:
        """开始一次采集的追踪,返回日志文件路径。重复 start 会先收尾旧的。"""
        self.stop()
        # 日志目录:collector/logs(相对本文件往上两级)
        log_dir = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "logs")
        os.makedirs(log_dir, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        self._path = os.path.join(log_dir, f"collect_trace_{ts}.log")
        self._t0 = time.monotonic()
        try:
            self._fp = open(self._path, "a", encoding="utf-8")
        except Exception:
            self._fp = None
        self.log("TRACE", f"==== 采集追踪开始 {tag} ====")
        return self._path

    def stop(self):
        """收尾:关文件。"""
        if self._fp:
            try:
                self.log("TRACE", "==== 采集追踪结束 ====")
                self._fp.close()
            except Exception:
                pass
        self._fp = None
        self._t0 = None

    def _ms(self) -> int:
        """自 start 起的相对毫秒。"""
        if self._t0 is None:
            return 0
        return int((time.monotonic() - self._t0) * 1000)

    def log(self, kind: str, msg: str):
        """记一行。kind 是分类标签(ACT=我的动作 / PAGE=页面事件 / NET=网络 / STATE=状态)。"""
        line = f"[{self._ms():>7}ms][{kind:<5}] {msg}"
        # 控制台(乱码不影响,主要看文件)
        try:
            print(line)
        except Exception:
            pass
        if self._fp:
            try:
                self._fp.write(line + "\n")
                self._fp.flush()  # 立即落盘:崩了也不丢最后几行
            except Exception:
                pass

    # —— 语义化快捷方法,调用处更清晰 ——
    def act(self, msg: str):
        """记录脚本主动做的动作(点搜索、点筛选、翻页…)。"""
        self.log("ACT", msg)

    def page(self, msg: str):
        """记录浏览器页面事件(帧导航、整页刷新…)。"""
        self.log("PAGE", msg)

    def net(self, msg: str):
        """记录网络事件(geeks.json 请求/响应)。"""
        self.log("NET", msg)

    def state(self, msg: str):
        """记录状态快照(当前 URL、已采人数…)。"""
        self.log("STATE", msg)


# 全局单例:各模块直接 from .trace import tracer 使用
tracer = Tracer()
