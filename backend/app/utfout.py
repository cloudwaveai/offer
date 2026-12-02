"""统一把标准输出切到 UTF-8,避免 Windows GBK 终端打印中文/符号崩溃。

在脚本最顶端 `import app.utfout` 即可,副作用式生效。
"""
import sys

for stream in (sys.stdout, sys.stderr):
    try:
        stream.reconfigure(encoding="utf-8")  # Python 3.7+ 支持
    except Exception:
        pass
