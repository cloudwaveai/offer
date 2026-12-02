"""飞书多维表格(Bitable)封装:一个品牌一个多维表格,岗位一行一条记录。

用途:企业在招岗位导出。相比 docx 内嵌表格,Bitable 支持增删改单条记录,
适合"一张大表持续维护"——新增岗位插记录、下架岗位改状态不删、改动更新字段。

字段设计(建表时一次性创建):
  分类(单选)、岗位(文本)、薪资(文本)、城市(文本)、经验(文本)、学历(文本)、
  JD(文本,岗位工作详情,表格主展示内容)、状态(单选:在招/新增/下架)、
  更新时间(文本)、job_id(文本,BOSS 业务主键,diff 匹配用)。

状态用单选字段承载颜色:下架=红色标签。整行红底 Bitable 做不到(单元格不支持背景色),
用红标签 + 视图按状态排序把下架岗位沉到最后,达到"下架变红且在末尾"的效果。

稳健性:所有网络调用 try/except,失败返回 None/空,不抛给上层中断导出主流程。
依赖飞书应用权限:bitable:app(建表/读写记录)、drive:drive(建文件/设可见性)。
"""
import logging

log = logging.getLogger("feishu_bitable")

# 字段名常量(建表和写记录都引用,避免散落字符串写错)
# 城市/经验/学历合并成一列"要求",不再各占一列,避免一堆窄列
F_CATEGORY = "分类"
F_JOB = "岗位"
F_SALARY = "薪资"
F_REQUIRE = "要求"      # 城市·经验·学历 合并
F_JD = "JD"
F_STATUS = "状态"
F_UPDATED = "更新时间"
F_JOB_ID = "job_id"

# 状态单选值。全量快照只有两种:本次采到=在招(排上面),表里曾有但本次没采到=失效(排下面标红)
ST_ACTIVE = "在招"
ST_REMOVED = "失效"


def _base() -> str:
    from .config import settings
    return settings.feishu_base_url.rstrip("/")


def _headers() -> dict:
    """带 tenant_token 的鉴权头。取 token 失败会抛,调用方在外层 try 兜住。"""
    from . import feishu
    return {"Authorization": f"Bearer {feishu.get_tenant_token()}"}


# 飞书 Bitable 字段类型枚举(建字段 type 值):1=文本,3=单选。
_FT_TEXT = 1
_FT_SINGLE_SELECT = 3
# 单选选项颜色索引(飞书颜色板 0~54)。下架用红色系;其余用默认(不传 color)。
_COLOR_RED = 4    # 红色调,若显示不对再调这个索引


def _status_field_def() -> dict:
    """状态单选字段定义。只有两种:在招、失效(红色)。"""
    return {
        "field_name": F_STATUS,
        "type": _FT_SINGLE_SELECT,
        "property": {"options": [
            {"name": ST_ACTIVE},
            {"name": ST_REMOVED, "color": _COLOR_RED},
        ]},
    }


def _table_fields() -> list[dict]:
    """建表字段列表。第一个是主字段(必须文本类)——用"岗位"当主字段。
    分类用【文本】不用单选:分类值随企业动态变化、建表时无法预置选项,而单选靠"写入时
    自动补选项"在部分飞书版本不成立、会导致整批写入被拒;文本 100% 可靠且照样显示中文名,
    仅损失"按分类分组筛选"这个次要体验。状态仍是单选(要红色标签)。"""
    text_fields = [F_JOB, F_CATEGORY, F_SALARY, F_REQUIRE, F_JD, F_UPDATED, F_JOB_ID]
    fields = [{"field_name": n, "type": _FT_TEXT} for n in text_fields]
    fields.append(_status_field_def())
    return fields


def close_public_share(app_token: str) -> bool:
    """关闭多维表格的链接分享(只有被加为协作者的群成员能看)。失败返回 False,不阻断。
    drive v2 permissions/public PATCH,type=bitable。"""
    import httpx
    url = _base() + f"/open-apis/drive/v2/permissions/{app_token}/public"
    try:
        with httpx.Client(timeout=15, headers=_headers()) as c:
            r = c.patch(url, params={"type": "bitable"},
                        json={"link_share_entity": "closed"})
            data = r.json()
    except Exception as e:
        log.error("关多维表格链接分享请求失败(不阻断): %s", e)
        return False
    if data.get("code") != 0:
        log.error("关多维表格链接分享被拒(不阻断): code=%s msg=%s",
                  data.get("code"), data.get("msg"))
        return False
    return True


def add_chat_members(app_token: str, chat_ids: list[str],
                     perm: str = "full_access") -> int:
    """把群加为多维表格协作者(群成员即获得权限),返回成功授权群数。
    drive v1 permissions/members,type=bitable,member_type=openchat。"""
    import httpx
    if not chat_ids:
        return 0
    url = _base() + f"/open-apis/drive/v1/permissions/{app_token}/members"
    ok = 0
    try:
        with httpx.Client(timeout=15, headers=_headers()) as c:
            for cid in chat_ids:
                body = {"member_type": "openchat", "member_id": cid, "perm": perm}
                try:
                    r = c.post(url, params={"type": "bitable"}, json=body)
                    if r.json().get("code") == 0:
                        ok += 1
                    else:
                        log.error("授权群失败(不阻断) chat=%s: %s", cid, r.text[:200])
                except Exception as e:
                    log.error("授权群请求失败(不阻断) chat=%s: %s", cid, e)
    except Exception as e:
        log.error("授权群整体失败(不阻断): %s", e)
    return ok


def create_app(name: str, folder_token: str = "") -> tuple[str, str, str] | None:
    """建一个多维表格 app,返回 (app_token, url, default_table_id)。失败返回 None。
    folder_token 空则建在应用根空间。"""
    import httpx
    url = _base() + "/open-apis/bitable/v1/apps"
    body = {"name": name}
    if folder_token:
        body["folder_token"] = folder_token
    try:
        with httpx.Client(timeout=15, headers=_headers()) as c:
            r = c.post(url, json=body)
            data = r.json()
    except Exception as e:
        log.error("建多维表格请求失败: %s", e)
        return None
    if data.get("code") != 0:
        log.error("建多维表格被拒: code=%s msg=%s(检查 bitable:app 权限)",
                  data.get("code"), data.get("msg"))
        return None
    app = (data.get("data") or {}).get("app") or {}
    token = app.get("app_token") or ""
    if not token:
        log.error("建多维表格返回无 app_token: %s", data)
        return None
    return token, app.get("url") or "", app.get("default_table_id") or ""


def app_exists(app_token: str) -> bool:
    """查多维表格文件是否还存在(用户可能在飞书里手动删了)。飞书 GET /apps/{app_token}。
    存在返回 True;已删/查不到返回 False;网络异常也返回 False(当作不可用,触发重建)。"""
    import httpx
    if not app_token:
        return False
    url = _base() + f"/open-apis/bitable/v1/apps/{app_token}"
    try:
        with httpx.Client(timeout=15, headers=_headers()) as c:
            r = c.get(url)
            data = r.json()
    except Exception as e:
        log.error("查表是否存在请求失败(当作不存在): %s", e)
        return False
    return data.get("code") == 0


def rename_app(app_token: str, name: str) -> bool:
    """改多维表格文件名(用于修已建好但名字是乱码的表)。飞书 PUT /apps/{app_token}。
    失败返回 False,不阻断。"""
    import httpx
    url = _base() + f"/open-apis/bitable/v1/apps/{app_token}"
    try:
        with httpx.Client(timeout=15, headers=_headers()) as c:
            r = c.put(url, json={"name": name})
            data = r.json()
    except Exception as e:
        log.error("改表名请求失败(不阻断): %s", e)
        return False
    if data.get("code") != 0:
        log.error("改表名被拒(不阻断): code=%s msg=%s", data.get("code"), data.get("msg"))
        return False
    return True


def create_table(app_token: str, table_name: str) -> str | None:
    """在 app 下建一张带全部字段的数据表,返回 table_id。失败返回 None。"""
    import httpx
    url = _base() + f"/open-apis/bitable/v1/apps/{app_token}/tables"
    body = {"table": {"name": table_name, "fields": _table_fields()}}
    try:
        with httpx.Client(timeout=20, headers=_headers()) as c:
            r = c.post(url, json=body)
            data = r.json()
    except Exception as e:
        log.error("建数据表请求失败: %s", e)
        return None
    if data.get("code") != 0:
        log.error("建数据表被拒: code=%s msg=%s", data.get("code"), data.get("msg"))
        return None
    tid = (data.get("data") or {}).get("table_id") or ""
    if not tid:
        log.error("建数据表返回无 table_id: %s", data)
        return None
    return tid


def _default_view_id(app_token: str, table_id: str) -> str:
    """取表的默认视图 id(建表自带一个表格视图)。失败返回空。"""
    import httpx
    url = _base() + f"/open-apis/bitable/v1/apps/{app_token}/tables/{table_id}/views"
    try:
        with httpx.Client(timeout=15, headers=_headers()) as c:
            r = c.get(url, params={"page_size": 10})
            data = r.json()
    except Exception as e:
        log.error("列视图请求失败: %s", e)
        return ""
    if data.get("code") != 0:
        log.error("列视图被拒: code=%s msg=%s", data.get("code"), data.get("msg"))
        return ""
    items = (data.get("data") or {}).get("items") or []
    return items[0].get("view_id") or "" if items else ""


def set_status_sort(app_token: str, table_id: str) -> bool:
    """给默认视图设排序:按"状态"字段升序。状态选项顺序[在招,失效],
    升序即在招在上、失效在下。失败返回 False(不阻断,只是排序没设成)。"""
    import httpx
    view_id = _default_view_id(app_token, table_id)
    if not view_id:
        return False
    url = (_base() +
           f"/open-apis/bitable/v1/apps/{app_token}/tables/{table_id}/views/{view_id}")
    # sort_info 用 field_name 指定排序字段;desc=False 升序
    body = {"property": {"sort_info": [{"field_name": F_STATUS, "desc": False}]}}
    try:
        with httpx.Client(timeout=15, headers=_headers()) as c:
            r = c.patch(url, json=body)
            data = r.json()
    except Exception as e:
        log.error("设视图排序请求失败(不阻断): %s", e)
        return False
    if data.get("code") != 0:
        log.error("设视图排序被拒(不阻断): code=%s msg=%s",
                  data.get("code"), data.get("msg"))
        return False
    return True


# 批量写记录单次上限(飞书限制每次最多 500 条,保守用 200 减小失败面)
_BATCH_SIZE = 200


def batch_create_records(app_token: str, table_id: str,
                         records: list[dict]) -> tuple[int, int]:
    """批量新建记录。records 为 [{字段名: 值}]。
    返回 (成功写入条数, 失败条数)。自动按 _BATCH_SIZE 分批,任一批失败记日志跳过
    (不中断其余批);failed>0 让调用方知道"没写全",用于决定是否安全删旧数据。"""
    import httpx
    if not records:
        return 0, 0
    url = (_base() +
           f"/open-apis/bitable/v1/apps/{app_token}/tables/{table_id}"
           "/records/batch_create")
    ok = 0
    failed = 0
    for i in range(0, len(records), _BATCH_SIZE):
        chunk = records[i:i + _BATCH_SIZE]
        body = {"records": [{"fields": r} for r in chunk]}
        try:
            with httpx.Client(timeout=30, headers=_headers()) as c:
                r = c.post(url, json=body)
                data = r.json()
        except Exception as e:
            log.error("批量建记录请求失败(跳过本批 %d 条): %s", len(chunk), e)
            failed += len(chunk)
            continue
        if data.get("code") != 0:
            log.error("批量建记录被拒(跳过本批): code=%s msg=%s",
                      data.get("code"), data.get("msg"))
            failed += len(chunk)
            continue
        ok += len(chunk)
    return ok, failed


def list_all_records(app_token: str, table_id: str) -> list[dict]:
    """列出表内全部记录,返回 [{record_id, fields}]。分页拉全。失败返回空。"""
    import httpx
    url = (_base() +
           f"/open-apis/bitable/v1/apps/{app_token}/tables/{table_id}/records")
    out = []
    page_token = ""
    try:
        with httpx.Client(timeout=30, headers=_headers()) as c:
            while True:
                params = {"page_size": 500}
                if page_token:
                    params["page_token"] = page_token
                r = c.get(url, params=params)
                data = r.json()
                if data.get("code") != 0:
                    log.error("列记录被拒: code=%s msg=%s",
                              data.get("code"), data.get("msg"))
                    break
                d = data.get("data") or {}
                for it in (d.get("items") or []):
                    out.append({"record_id": it.get("record_id") or "",
                                "fields": it.get("fields") or {}})
                if not d.get("has_more"):
                    break
                page_token = d.get("page_token") or ""
                if not page_token:
                    break
    except Exception as e:
        log.error("列记录请求失败: %s", e)
    return out


def batch_update_records(app_token: str, table_id: str,
                         updates: list[dict]) -> int:
    """批量更新记录。updates 为 [{record_id, fields}]。返回成功更新条数。
    按 _BATCH_SIZE 分批,失败批跳过。"""
    import httpx
    if not updates:
        return 0
    url = (_base() +
           f"/open-apis/bitable/v1/apps/{app_token}/tables/{table_id}"
           "/records/batch_update")
    ok = 0
    for i in range(0, len(updates), _BATCH_SIZE):
        chunk = updates[i:i + _BATCH_SIZE]
        body = {"records": [{"record_id": u["record_id"],
                             "fields": u["fields"]} for u in chunk]}
        try:
            with httpx.Client(timeout=30, headers=_headers()) as c:
                r = c.post(url, json=body)
                data = r.json()
        except Exception as e:
            log.error("批量更新记录请求失败(跳过本批 %d 条): %s", len(chunk), e)
            continue
        if data.get("code") != 0:
            log.error("批量更新记录被拒(跳过本批): code=%s msg=%s",
                      data.get("code"), data.get("msg"))
            continue
        ok += len(chunk)
    return ok


def batch_delete_records(app_token: str, table_id: str,
                         record_ids: list[str]) -> int:
    """批量删除记录。record_ids 为 [record_id]。返回成功删除条数。
    按 _BATCH_SIZE 分批,失败批跳过。全量重写时用来清掉表里旧记录。"""
    import httpx
    if not record_ids:
        return 0
    url = (_base() +
           f"/open-apis/bitable/v1/apps/{app_token}/tables/{table_id}"
           "/records/batch_delete")
    ok = 0
    for i in range(0, len(record_ids), _BATCH_SIZE):
        chunk = record_ids[i:i + _BATCH_SIZE]
        try:
            with httpx.Client(timeout=30, headers=_headers()) as c:
                r = c.post(url, json={"records": chunk})
                data = r.json()
        except Exception as e:
            log.error("批量删记录请求失败(跳过本批 %d 条): %s", len(chunk), e)
            continue
        if data.get("code") != 0:
            log.error("批量删记录被拒(跳过本批): code=%s msg=%s",
                      data.get("code"), data.get("msg"))
            continue
        ok += len(chunk)
    return ok
