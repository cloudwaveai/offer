"""清空所有人员的简历【识别】与【归纳】状态,回到"待识别(uploaded)"重新来过。

用途:换了 OCR 方案(云端拆图像 OCR、待接本地 OCR 节点),想把之前那批识别结果
作废、干净重跑。用户确认此前【未做过任何归纳】,故归纳字段一并归零、状态一致。

做什么:
  - 有 resume_file(上传过 PDF)的人:resume_status -> uploaded(可在人员页重新点识别)
  - 没上传过 PDF 的人:resume_status 保持 none(没东西可识别)
  - 清空识别文本:resume_text / _layer / _rapid / _paddle
  - 清空识别质量提示:resume_flag
  - 清空归纳:resume_summary + resume_summary_status -> none
不做什么:
  - 【不删 PDF 文件】。只清数据库里的识别结果,PDF 还在,重识别直接用。
  - 不动人员本身(姓名/手机/open_id 等)、不动简历暂存区(resume_inbox)。

用法(在 backend/ 目录下):
  python reset_resume_status.py           # 先干跑(dry-run),只统计不改库
  python reset_resume_status.py --yes     # 真正执行清空
"""
import io
import sys

# Windows 终端默认 GBK,中文输出会乱码;强制 UTF-8 包一层,日志才看得清
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

from app.database import SessionLocal
from app.models import Person


def main():
    do_it = "--yes" in sys.argv   # 没带 --yes 就只统计不落库,防手滑

    db = SessionLocal()
    try:
        persons = db.query(Person).all()
        total = len(persons)

        # 统计:有 PDF 的(要回 uploaded)、没 PDF 的(保持 none)、原本已识别 ok 的
        has_file = [p for p in persons if (p.resume_file or "").strip()]
        no_file = total - len(has_file)
        was_ok = sum(1 for p in persons if (p.resume_status or "") == "ok")
        had_summary = sum(1 for p in persons
                          if (p.resume_summary_status or "none") != "none")

        print(f"人员总数: {total}")
        print(f"  有简历 PDF(将置 uploaded 待重识别): {len(has_file)}")
        print(f"  无简历 PDF(保持 none): {no_file}")
        print(f"  其中原本已识别(ok): {was_ok}")
        print(f"  其中有归纳状态(将清零): {had_summary}")

        if not do_it:
            print("\n[dry-run] 未改动数据库。确认无误后加 --yes 执行:")
            print("  python reset_resume_status.py --yes")
            return

        # —— 真正清空 ——
        changed = 0
        for p in persons:
            # 识别文本三路 + 合并 + 质量提示,全清
            p.resume_text = ""
            p.resume_text_layer = ""
            p.resume_text_rapid = ""
            p.resume_text_paddle = ""
            p.resume_flag = ""
            # 归纳一并归零(用户确认未做过归纳)
            p.resume_summary = ""
            p.resume_summary_status = "none"
            # 识别状态:有 PDF 的回 uploaded 待重识别,没 PDF 的回 none
            if (p.resume_file or "").strip():
                p.resume_status = "uploaded"
            else:
                p.resume_status = "none"
            changed += 1

        db.commit()
        print(f"\n[完成] 已重置 {changed} 人。有 PDF 的现在是 uploaded,"
              f"到人员页点识别即可走新 OCR 流程。PDF 文件未删。")
    finally:
        db.close()


if __name__ == "__main__":
    main()
