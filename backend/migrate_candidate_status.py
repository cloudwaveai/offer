"""一次性迁移 + 数据体检脚本:candidate 表求职状态/活跃度字段规整。

在【后端所在机器】上跑一次即可(复用 app 的数据库配置,连的就是后端那个库):
    cd backend && python migrate_candidate_status.py

做三件事(全部幂等,可重复跑):
  1) 体检:打印候选人总数、有 detail_json 的条数、各求职状态分布,确认数据在不在库。
  2) 迁移列:apply_status(实存活跃度)改名 active_desc;新增 job_seek_status 列。
     (这步其实后端启动 init_db 也会自动做,这里再跑一遍保证,单跑脚本也能迁移。)
  3) 回填:把已有 detail_json 里的求职状态(apply_status)提取写入 job_seek_status 列,
     这样历史采集的数据不用重采,也能在列表看到"离职-随时到岗"等状态。
"""
import json
import sys

# 复用后端配置(DB 连接、engine)
from app.database import engine, init_db
from sqlalchemy import text


def checkup():
    """体检:数据到底在不在库、detail_json 有没有值。"""
    with engine.begin() as conn:
        total = conn.execute(text("SELECT COUNT(*) FROM candidate")).scalar()
        with_detail = conn.execute(text(
            "SELECT COUNT(*) FROM candidate "
            "WHERE detail_json IS NOT NULL AND detail_json <> ''")).scalar()
        print(f"[体检] 候选人总数={total},其中有详情(detail_json 非空)={with_detail}")
        # 最近入库的 10 条,看 detail_json 长度
        rows = conn.execute(text(
            "SELECT name, "
            "CASE WHEN detail_json IS NULL OR detail_json='' THEN 0 "
            "ELSE CHAR_LENGTH(detail_json) END AS dlen "
            "FROM candidate ORDER BY id DESC LIMIT 10")).fetchall()
        print("[体检] 最近10条 (姓名, detail_json字节):")
        for name, dlen in rows:
            print(f"    {name}  detail={dlen}字" if dlen else f"    {name}  detail=空")
        # seen_count 分布:确认取样节流列已就位(存量老数据应为1,首采新人为0)
        try:
            sc = conn.execute(text(
                "SELECT COALESCE(seen_count,-1) s, COUNT(*) c FROM candidate "
                "GROUP BY s ORDER BY s")).fetchall()
            print("[体检] seen_count 分布(存量应=1,首采新人=0):",
                  {int(s): c for s, c in sc})
        except Exception:
            print("[体检] seen_count 列尚未创建(迁移后应出现)")
    return total, with_detail


def main():
    print("=== candidate 状态字段迁移 + 体检 ===")
    # 迁移前先体检一次
    print("\n--- 迁移前 ---")
    checkup()

    # 迁移列:直接调后端的 init_db(内含改名 apply_status→active_desc + 加 job_seek_status)
    print("\n--- 执行列迁移(init_db 自愈) ---")
    init_db()
    print("[迁移] 列结构已就绪(active_desc / job_seek_status)")

    # 回填 job_seek_status:从 detail_json 提 apply_status
    print("\n--- 回填求职状态 ---")
    backfill()

    print("\n--- 迁移后 ---")
    checkup()
    show_seek_dist()
    print("\n=== 完成 ===")


def backfill():
    """把 detail_json 里的求职状态提取到 job_seek_status 列。仅回填当前为空的行。"""
    updated = 0
    scanned = 0
    with engine.begin() as conn:
        rows = conn.execute(text(
            "SELECT id, detail_json FROM candidate "
            "WHERE detail_json IS NOT NULL AND detail_json <> '' "
            "AND (job_seek_status IS NULL OR job_seek_status='')")).fetchall()
        for cid, dj in rows:
            scanned += 1
            try:
                d = json.loads(dj)
            except (json.JSONDecodeError, TypeError):
                continue
            seek = (d or {}).get("apply_status") if isinstance(d, dict) else None
            if seek:
                conn.execute(text(
                    "UPDATE candidate SET job_seek_status=:s WHERE id=:i"),
                    {"s": seek[:32], "i": cid})
                updated += 1
    print(f"[回填] 扫描 {scanned} 条有详情且状态为空的记录,回填 {updated} 条求职状态")


def show_seek_dist():
    """打印求职状态分布。"""
    with engine.begin() as conn:
        rows = conn.execute(text(
            "SELECT COALESCE(NULLIF(job_seek_status,''),'(空)') AS s, COUNT(*) c "
            "FROM candidate GROUP BY s ORDER BY c DESC")).fetchall()
        print("[分布] 求职状态:")
        for s, c in rows:
            print(f"    {s}: {c}")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(f"[错误] 迁移失败:{e}")
        sys.exit(1)
