"""采集节点统一入口:双击 exe 弹出菜单,不用敲命令。

打包成单个 exe(见 build_exe.py / collector-node.spec)后,双击运行就是这个菜单。
菜单按【准备→运行→工具】三段分组(不再按招聘线/企业线分,那样让人误以为
守护只管招聘;其实守护一条按能力通吃招聘/企业/OCR):
  准备:1 登录招聘号  2 登录企业号  3 设置本机能力
  运行:4 守护采集(核心,轮询云端任务队列,三类活通吃)
  工具:5 被动采集(不连云端)
  0 退出
底层复用现成的路,不重写采集逻辑:
  launch_chrome() / start_company_browser / agent.main() / collect passive

设计要点:
- Chrome 不打进 exe:采集连的是你本机【已登录】的 Chrome,登录态只在本机
  browser_data,分发包绝不携带(安全底线,见项目记忆 crawl-restraint)。
- 菜单靠 input() 交互,所以打包必须是控制台程序(console=True)。
- 每个动作跑完回到菜单,方便连续操作;守护是常驻的,Ctrl+C 回菜单。
"""
import sys

# 打包后的解析子进程先分派，不加载节点配置、显示菜单或启动采集。
if __name__ == "__main__" and sys.argv[1:] == ["--bosscompany-parser-worker"]:
    from crawler.bosscompany_worker import worker_main
    raise SystemExit(worker_main())

from crawler.config import settings


def _pause():
    """停一下,让用户看清输出再回菜单(双击场景窗口不会一闪而过)。"""
    try:
        input("\n按回车返回菜单...")
    except EOFError:
        pass


from crawler import node_state

# 能力标签的中文名(菜单显示用)
_CAP_LABEL = {"recruit": "招聘采集", "company": "企业监控", "ocr": "简历识别"}


def _caps_text(caps: list) -> str:
    return "、".join(_CAP_LABEL.get(c, c) for c in caps) or "(无)"


def _show_config():
    """开菜单前先亮一下当前配置,让用户知道连的是哪个云端、密钥填没填、本机能力。"""
    base = settings.remote_api_url or "(未配置)"
    key_ok = "已填" if settings.ingest_key else "【未填!云端会拒收】"
    # 节点 id 由云端首次连接时下发;还没连过就显示未分配。caps 本地状态读,菜单可切换。
    caps = node_state.get_caps()
    nid = node_state.get_node_id(settings._config_node_id)
    print(f"  云端地址: {base}")
    print(f"  推送密钥: {key_ok}")
    print(f"  节点 id : {nid or '(首次连云端时自动分配)'}")
    print(f"  本机能力: {_caps_text(caps)}")
    print(f"  CDP 端口: {settings.cdp_port}  登录态目录: {settings.browser_user_data_dir}")


def _do_switch_caps():
    """切换本机能力:招聘采集 / 企业监控 / 简历识别,可多选。落盘 node_state.json。"""
    order = ["recruit", "company", "ocr"]
    cur = set(node_state.get_caps())
    print("=" * 56)
    print("切换本机能力(云端按能力派任务,只领你勾选的活):")
    for i, c in enumerate(order, 1):
        mark = "√" if c in cur else " "
        print(f"  {i} [{mark}] {_CAP_LABEL[c]}")
    print("  ocr 需本机先起 OCR 服务(见 ocr_service),端口固定 8085。")
    print("输入要开启的编号,多个用空格/逗号分隔(如 1 3);直接回车不改。")
    raw = input("能力: ").strip()
    if not raw:
        print("未改动。")
        _pause()
        return
    picked = []
    for tok in raw.replace(",", " ").replace("，", " ").split():
        if tok.isdigit() and 1 <= int(tok) <= len(order):
            picked.append(order[int(tok) - 1])
    if not picked:
        print("没识别到有效编号,未改动。")
        _pause()
        return
    saved = node_state.set_caps(picked)
    # 关键:settings 是进程启动时加载的单例,只写磁盘不改内存,守护(agent)拿到的
    # 还是老 caps_str,上报云端就是旧能力(前端按 caps 筛节点会漏)。这里同步刷内存。
    settings.node_caps = list(saved)
    print(f"[OK] 本机能力已设为: {_caps_text(saved)}")
    print("已即时生效;若守护(菜单4)正在跑,Ctrl+C 停掉重开一次以按新能力上报。")
    _pause()


def _do_launch():
    """起浏览器登录 BOSS。"""
    from crawler.launcher import launch_chrome
    ok, msg = launch_chrome()
    print(("[OK] " if ok else "[错误] ") + msg)
    if ok:
        print("请在弹出的 Chrome 窗口里扫码登录 BOSS(已登录会直接进搜索页)。")
        print("登录后回到菜单:确认菜单3勾了「招聘采集」,再开菜单4守护即可。")
    _pause()


def _do_agent():
    """守护采集:常驻轮询云端任务队列,配合云端网页遥控。"""
    import agent
    print("=" * 56)
    print("守护采集启动:盯着云端任务队列,你在云端网页下发就自动采。")
    print("Ctrl+C 停止并返回菜单。")
    print("=" * 56)
    # agent.main() 用 argparse 读 sys.argv;菜单模式下清空成默认参数即可
    sys.argv = ["agent"]
    try:
        agent.main()
    except KeyboardInterrupt:
        print("\n[守护] 已停止,返回菜单。")
    _pause()


def _do_passive():
    """被动采集:你自己在 Chrome 里搜/翻页,脚本被动收 N 秒后推送。"""
    import collect
    keyword = input("本批关键词标签(可留空): ").strip()
    raw = input("收集秒数(5~600,默认60): ").strip()
    seconds = raw if raw.isdigit() else "60"
    print(f"\n开始被动采集 {seconds} 秒,请切到 Chrome 手动搜索、往下翻页...")
    # 复用 collect.py 的 passive 分支,不重写采集逻辑
    sys.argv = ["collect", "passive", "--keyword", keyword, "--seconds", seconds]
    try:
        collect.main()
    except SystemExit:
        pass  # collect 内部出错会 sys.exit,吞掉别让菜单跟着退
    except KeyboardInterrupt:
        print("\n[被动] 已中断。")
    _pause()


def _do_company_browser():
    """起企业监控浏览器(9223,和招聘线 9222 物理隔离)。"""
    import start_company_browser
    print("=" * 56)
    print("起企业监控浏览器(端口 9223,独立登录态目录)。")
    print("和招聘号(9222)完全隔离,不会影响招聘账号。")
    print("=" * 56)
    try:
        start_company_browser.main()
    except SystemExit:
        pass
    except Exception as e:
        print(f"[错误] {e}")
    print("请在弹出的窗口登录 BOSS(可用另一个号,不必是招聘号)。")
    print("登录后:确认菜单3勾了「企业监控」,再开菜单4守护即可自动领企业任务。")
    _pause()


_MENU = """
============================================================
              BOSS 采集节点  (双击即用)
============================================================
{config}
------------------------------------------------------------
怎么用:先做一次【准备】(登录浏览器+勾能力),再挂【运行】的守护。
之后招聘采集 / 企业监控 / 简历识别,全由守护按你勾的能力自动从云端
领活——你只在云端网页点一下就采,不用回来回切菜单。
------------------------------------------------------------
【准备】首次或换号时做一次
  1  登录招聘号浏览器    要做「招聘采集」就登(端口9222)
  2  登录企业号浏览器    要做「企业监控」就登(端口9223,与招聘号隔离)
  3  设置本机能力        勾这台机干哪几种活(招聘/企业/简历识别)
------------------------------------------------------------
【运行】平时就开着它
  4  启动守护采集  ★     按你勾的能力,自动领云端任务(招聘+企业+OCR通吃)
------------------------------------------------------------
【工具】平时用不到,特殊情况才用
  5  被动采集            不连云端,自己在招聘窗口翻页,脚本默默收到本地
------------------------------------------------------------
  0  退出
------------------------------------------------------------
简历识别(OCR)怎么触发:菜单3勾上「简历识别」+ 本机双击 start_ocr 起
  服务,识别任务照样走守护(菜单4)。云端点批量识别,这台机就自动识。
采集要克制:别高频猛翻,BOSS 有风控,采太猛会掉号。
"""


def main():
    while True:
        # 每轮重读配置显示(用户可能中途改了 config.toml 再回来)
        import io
        buf = io.StringIO()
        _old = sys.stdout
        sys.stdout = buf
        _show_config()
        sys.stdout = _old
        print(_MENU.format(config=buf.getvalue().rstrip()))
        try:
            choice = input("选择(0-5): ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\n再见。")
            return
        if choice == "1":
            _do_launch()          # 准备:登录招聘号浏览器
        elif choice == "2":
            _do_company_browser()  # 准备:登录企业号浏览器
        elif choice == "3":
            _do_switch_caps()      # 准备:设置本机能力
        elif choice == "4":
            _do_agent()            # 运行:守护采集(核心,三类任务通吃)
        elif choice == "5":
            _do_passive()          # 工具:被动采集(不连云端)
        elif choice == "0":
            print("再见。")
            return
        else:
            print("请输入 0-5。")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(f"[致命错误] {e}")
        input("按回车退出...")
        sys.exit(1)
