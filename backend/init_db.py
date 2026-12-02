"""数据库初始化与校验脚本。

用法:
    python init_db.py          # 建库建表 + 校验
    python init_db.py --seed   # 建库建表 + 灌企业监控关注清单种子 + 校验
    python init_db.py --check  # 仅校验(不改动)

做三件事:
1. 建库(不存在则创建)
2. 建表(SQLAlchemy 按模型创建缺失的表)
3. 校验:比对实际表结构与模型定义,报告缺失的表/字段
带 --seed 时额外从 seed_company_watch.json 灌企业监控关注轨道(幂等)。
"""
import sys

from sqlalchemy import inspect

from app.config import settings
from app.database import engine, ensure_database, Base
from app import models  # noqa: F401  导入以注册模型


def create_all():
    """建库 + 建缺失的表"""
    ensure_database()
    print(f"[OK] 数据库 `{settings.db_name}` 已就绪")
    Base.metadata.create_all(bind=engine)
    print("[OK] 建表完成(create_all)")


def seed_company_watch():
    """灌企业监控关注清单种子(seed_company_watch.json → company_watch 表)。
    幂等:同 (brand_id, position_lv1) 已存在则更新名称/备注,不重复建。
    只灌关注轨道,不含岗位——岗位由采集节点重新采集回填。"""
    import json
    import os
    from app.database import SessionLocal
    from app import company_crud

    path = os.path.join(os.path.dirname(__file__), "seed_company_watch.json")
    if not os.path.exists(path):
        print(f"[跳过] 无种子文件 {path}")
        return
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    watches = data.get("watches") or []
    if not watches:
        print("[跳过] 种子里没有 watches")
        return

    db = SessionLocal()
    try:
        n = 0
        for w in watches:
            bid = (w.get("brand_id") or "").strip()
            if not bid:
                continue
            company_crud.add_watch(
                db, brand_id=bid, position_lv1=w.get("position_lv1", "") or "",
                position_name=w.get("position_name", ""),
                brand_name=w.get("brand_name", ""), note=w.get("note", ""))
            n += 1
        print(f"[OK] 关注清单种子已灌入:{n} 条轨道")
    finally:
        db.close()


def verify() -> bool:
    """校验实际库结构与模型是否一致。返回 True=完整。"""
    inspector = inspect(engine)
    actual_tables = set(inspector.get_table_names())
    ok = True

    for table_name, table in Base.metadata.tables.items():
        if table_name not in actual_tables:
            print(f"[缺失] 表 `{table_name}` 不存在")
            ok = False
            continue

        actual_cols = {c["name"] for c in inspector.get_columns(table_name)}
        model_cols = {c.name for c in table.columns}

        missing = model_cols - actual_cols
        extra = actual_cols - model_cols
        if missing:
            print(f"[缺失] 表 `{table_name}` 缺少字段: {sorted(missing)}")
            ok = False
        if extra:
            # 多出的字段只提示,不算错误(可能是历史遗留)
            print(f"[提示] 表 `{table_name}` 有模型外字段: {sorted(extra)}")
        if not missing:
            print(f"[OK] 表 `{table_name}` 字段完整({len(model_cols)} 个)")

    return ok


def main():
    check_only = "--check" in sys.argv
    do_seed = "--seed" in sys.argv
    try:
        if not check_only:
            create_all()
            if do_seed:
                seed_company_watch()  # 建表后灌关注清单种子
        else:
            ensure_database()
        print("-" * 40)
        if verify():
            print("=" * 40)
            print("[通过] 表和字段完整性校验通过")
        else:
            print("=" * 40)
            print("[失败] 校验发现问题,请检查上方输出")
            sys.exit(1)
    except Exception as e:
        print(f"[错误] 初始化失败: {e!r}")
        print("请确认:MySQL 已启动,backend/.env 中 DB_PASSWORD 正确")
        sys.exit(1)


if __name__ == "__main__":
    main()
