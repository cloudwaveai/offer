"""企业岗位历史多维表格的只读链接。"""
import json

from sqlalchemy.orm import Session

DOC_KEY_PREFIX = "company_job_doc"


def get_bitable_url(db: Session, brand_id: str) -> str:
    """只读取该品牌已关联的多维表格链接,不存在/未导出过则返回空串。
    纯读,绝不建表——前端常驻展示链接用,没导出过就不该无意义建一张空表。"""
    from .models import AppSetting
    key = f"{DOC_KEY_PREFIX}_{brand_id}"
    row = db.query(AppSetting).filter(AppSetting.key == key).first()
    if not row or not row.value:
        return ""
    try:
        d = json.loads(row.value)
        if d.get("app_token") and d.get("table_id"):
            return d.get("url") or ""
    except Exception:
        pass
    return ""
