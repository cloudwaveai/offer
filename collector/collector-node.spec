# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置:把采集节点打成单个 exe(带 Python 运行时,开箱即用)。

打包:在 collector 目录里执行  python build_exe.py  (它会调 PyInstaller 读本 spec)
产物:dist/collector-node.exe

要点:
- onefile(EXE 里直接塞 a.binaries/a.datas):单个文件,双击即用。
- console=True:菜单靠 input() 交互,必须是控制台程序,否则看不到菜单也没法输入。
- hiddenimports 补齐动态导入:menu.py 里用 import agent / import collect 延迟加载,
  PyInstaller 静态分析可能漏收,显式列出保证打进包。
- 【不打包】config.toml / browser_data / Chrome:配置和登录态由用户本机提供,
  分发包绝不携带密钥与登录态(安全底线)。
"""

# —— 收 py_mini_racer 的 V8 二进制(mini_racer.dll)——
# 企业线本地还原 __BOSSCOMPANY__ 靠它;运行时 py_mini_racer 从 sys._MEIPASS 找这个
# dll(见 py_mini_racer.py:_get_lib_path),所以放到 onefile 解压根目录('.')即可。
# 找不到就报错中断打包(缺了它企业线跑不了,不能静默漏收)。
import os as _os
import py_mini_racer as _pmr
_pmr_dir = _os.path.dirname(_pmr.__file__)
_dll = _os.path.join(_pmr_dir, 'mini_racer.dll')
if not _os.path.exists(_dll):
    raise SystemExit(f'[spec] 找不到 mini_racer.dll:{_dll}(请在 3.13 环境 pip install py_mini_racer)')
_mini_racer_bins = [(_dll, '.')]

a = Analysis(
    ['menu.py'],
    pathex=[],
    binaries=_mini_racer_bins,
    datas=[],
    # menu 用 import agent/collect 延迟加载,crawler 子模块也一并显式收全
    hiddenimports=[
        'agent',
        'collect',
        'crawler',
        'crawler.config',
        'crawler.node_state',
        'crawler.launcher',
        'crawler.filters',
        'crawler.parser',
        'crawler.cdp',
        'crawler.cdp_policy',
        'crawler.browser',
        'crawler.human',
        # 无 Runtime 采集架构(阶段一):browser 顶层导入 + agent 函数内延迟导入,显式收全
        'crawler.safe_session',
        'crawler.instance_lock',
        # 企业监控线(9223):agent 按 mode=company 分派时延迟 import,显式收全
        'company_collect',
        'start_company_browser',
        'crawler.company_parser',
        # 企业线本地还原 __BOSSCOMPANY__(company_collect 顶层 import),显式收全
        'crawler.bosscompany_eval',
        'crawler.bosscompany_worker',
        'py_mini_racer',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='collector-node',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,           # 菜单交互,必须留控制台
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
