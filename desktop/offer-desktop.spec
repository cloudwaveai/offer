# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path
from PyInstaller.utils.hooks import collect_submodules
import py_mini_racer

root = Path(SPECPATH).parent
pmr = Path(py_mini_racer.__file__).parent
binaries = [(str(pmr / 'mini_racer.dll'), '.')]
datas = [(str(root / 'frontend' / 'dist'), 'frontend')]
datas += [(str(root / 'desktop' / 'platforms.json'), 'desktop')]
datas += [(str(root / 'desktop' / name), 'desktop') for name in ('storage-contract.json', 'package.json')]
datas += [(str(root / 'desktop' / 'migrations' / 'mysql'), 'desktop/migrations/mysql')]
datas += [(str(root / 'desktop' / 'migrations' / 'sqlite'), 'desktop/migrations/sqlite')]
datas += [(str(root / 'desktop' / 'cli' / name), 'desktop/cli') for name in ('offer-cli.cmd', 'offer-cli.ps1')]
# 只带公共筛选参考数据，排除企业关注清单等业务种子。
datas += [(str(root / 'backend' / name), '.') for name in ('city_dict.json', 'more_opts_184400.json')]
hidden = collect_submodules('app') + collect_submodules('crawler') + collect_submodules(
    'desktop', filter=lambda name:not name.startswith(('desktop.tests','desktop.qa')))
hidden = [name for name in hidden if name not in ('app.ocr_local', 'desktop.build')]
hidden += ['agent', 'company_collect', 'uvicorn.logging',
           'uvicorn.loops.asyncio', 'uvicorn.protocols.http.h11_impl', 'uvicorn.protocols.websockets.websockets_impl',
           'uvicorn.lifespan.on', 'py_mini_racer', 'argon2', 'pdfplumber', 'openpyxl',
           'apscheduler.triggers.cron', 'apscheduler.triggers.interval']
a = Analysis([str(root / 'desktop' / 'main.py')],
             pathex=[str(root), str(root / 'backend'), str(root / 'collector')],
             binaries=binaries, datas=datas, hiddenimports=hidden,
             hookspath=[], hooksconfig={}, runtime_hooks=[],
             excludes=['app.ocr_local', 'pandas', 'scipy', 'matplotlib', 'paddle', 'paddleocr',
                       'torch', 'onnxruntime', 'cv2', 'webview', 'pythonnet', 'clr', 'clr_loader'], noarchive=False)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, a.binaries, a.datas, [], name='offer-service',
          debug=False, bootloader_ignore_signals=False, strip=False, upx=False,
          console=False, disable_windowed_traceback=False)
