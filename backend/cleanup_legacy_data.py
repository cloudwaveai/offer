r"""手动执行启动清理。

用法（backend 目录）：
    .venv\Scripts\python.exe cleanup_legacy_data.py

后端每次启动也会自动执行同一套逻辑；本脚本用于部署前手动跑或查看清理统计。
"""
import json

from app.database import init_db
from app.startup_cleanup import run_startup_cleanup


def main():
    init_db()
    result = run_startup_cleanup()
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
