"""飞书文档(docx v1)追写:把企业岗位变动整理成一份持续追写的飞书文档。

用途:整轮采集完成后,由 company_broadcast.flush_due_summaries 调用,把本轮所有企业的
变动作为"一个条目"插到文档【最上面】(最新在顶),每条目带时间戳、上下用分割线隔开。
群里只发精简提醒 + 文档链接,不再刷屏完整变动。

设计要点:
- 按自然周分文档:每个自然周(周一~周日)一份文档,document_id 按周存 AppSetting
  (key=company_broadcast_doc_<本周一日期>)。本周已有则追加,没有则新建;跨周自动换新。
- 组织内可读:建完文档设成"组织内获得链接可阅读",群成员点链接能打开(否则 tenant
  建的文档默认只有应用能看,群成员 403)。
- 头部插入:docx 插块接口 index=0 = 插到文档最前;children 数组内部保持正序,
  整组插在最前,于是"最新条目在最上面"。
- 稳健性铁律:所有网络调用 try/except 包裹,任何失败都返回 None/空,【绝不让文档写入
  失败影响采集主流程或阻断群提醒降级】。上层据返回值决定是否降级发完整卡片。

依赖飞书应用权限(需后台开通并发布版本):docx:document(建/编辑文档)、
drive:drive(云空间管理、设可见性)。权限没开时接口返回非 0 code,这里记日志并返回 None。
"""
import logging

from sqlalchemy.orm import Session

log = logging.getLogger("feishu_doc")

# 文档 ID 存 AppSetting 的键【前缀】(通用 KV 表,见 models.AppSetting)。
# 【按周分文档】:每个自然周(周一~周日)一份文档,key 拼上本周周一日期,如
# company_broadcast_doc_2026-07-20。本周已有则追加,没有则新建并存。跨周自动换新文档。
DOC_SETTING_KEY_PREFIX = "company_broadcast_doc"

# docx 块类型(飞书 docx v1 固定枚举)
_BLOCK_TEXT = 2       # 正文文本块
_BLOCK_HEADING3 = 5   # 三级标题(条目标题,带时间戳)
_BLOCK_DIVIDER = 22   # 分割线
_BLOCK_TABLE = 31     # 表格块(嵌套:table→table_cell→文本,必须走 descendant 接口插)
_BLOCK_TABLE_CELL = 32  # 表格单元格块

# 单个文本块内容上限(飞书对单块文本有长度限制,过长拆分/截断,防插入被拒)
_MAX_TEXT_LEN = 1800


def _week_range(now=None) -> tuple[str, str, str]:
    """算当前自然周(周一~周日)。返回 (周一日期, 周日日期, AppSetting键)。

    周一日期同时用作文档的唯一周标识(存进 AppSetting 的 key)。例:今天 2026-07-21(周二)
    → 周一 2026-07-20、周日 2026-07-26、key=company_broadcast_doc_2026-07-20。
    """
    from datetime import datetime, timedelta
    now = now or datetime.now()
    monday = now - timedelta(days=now.weekday())   # weekday(): 周一=0
    sunday = monday + timedelta(days=6)
    mon_s = monday.strftime("%Y-%m-%d")
    sun_s = sunday.strftime("%Y-%m-%d")
    return mon_s, sun_s, f"{DOC_SETTING_KEY_PREFIX}_{mon_s}"


def _base() -> str:
    from .config import settings
    return settings.feishu_base_url.rstrip("/")


def _headers() -> dict:
    """带 tenant_token 的鉴权头。取 token 失败会抛,调用方在外层 try 兜住。"""
    from . import feishu
    return {"Authorization": f"Bearer {feishu.get_tenant_token()}"}


def _create_document(title: str) -> tuple[str, str] | None:
    """新建一份 docx 文档,返回 (document_id, url)。失败返回 None。

    tenant_token 建的文档归应用所有;可见性另行设置(关链接分享 + 授权群,见 ensure_doc)。
    """
    import httpx
    url = _base() + "/open-apis/docx/v1/documents"
    try:
        with httpx.Client(timeout=15, headers=_headers()) as c:
            r = c.post(url, json={"title": title})
            data = r.json()
    except Exception as e:
        log.error("建文档请求失败: %s", e)
        return None
    if data.get("code") != 0:
        log.error("建文档被拒: code=%s msg=%s(检查 docx:document 权限是否开通并发布)",
                  data.get("code"), data.get("msg"))
        return None
    doc = (data.get("data") or {}).get("document") or {}
    doc_id = doc.get("document_id") or ""
    if not doc_id:
        log.error("建文档返回无 document_id: %s", data)
        return None
    doc_url = f"https://feishu.cn/docx/{doc_id}"
    return doc_id, doc_url


def _close_public_share(doc_id: str) -> bool:
    """关闭文档的"链接分享":拿到链接的人也打不开,只有被显式加为协作者的(群成员)能访问。
    失败返回 False(不阻断)。用 drive v2 permissions/public PATCH:link_share_entity=closed。"""
    import httpx
    url = _base() + f"/open-apis/drive/v2/permissions/{doc_id}/public"
    params = {"type": "docx"}
    body = {"link_share_entity": "closed"}
    try:
        with httpx.Client(timeout=15, headers=_headers()) as c:
            r = c.patch(url, params=params, json=body)
            data = r.json()
    except Exception as e:
        log.error("关闭文档链接分享请求失败(不阻断): %s", e)
        return False
    if data.get("code") != 0:
        log.error("关闭文档链接分享被拒(不阻断): code=%s msg=%s",
                  data.get("code"), data.get("msg"))
        return False
    return True


def _add_chat_members(doc_id: str, chat_ids: list[str],
                      perm: str = "full_access") -> int:
    """把播报目标群加为文档协作者(群成员即获得权限),返回成功授权的群数。

    member_type=openchat(飞书群),perm=full_access(可管理:看+编辑+再分享)。
    只有这些群的成员能看/管理文档,其他人拿链接打不开(配合 _close_public_share)。
    单群失败不影响其它群。需 drive 协作者管理权限(如 drive:drive)。
    """
    import httpx
    if not chat_ids:
        return 0
    url = _base() + f"/open-apis/drive/v1/permissions/{doc_id}/members"
    params = {"type": "docx", "need_notification": "false"}
    ok = 0
    try:
        with httpx.Client(timeout=15, headers=_headers()) as c:
            for cid in chat_ids:
                body = {"member_type": "openchat", "member_id": cid, "perm": perm}
                try:
                    r = c.post(url, params=params, json=body)
                    data = r.json()
                except Exception as e:
                    log.error("加群协作者请求失败 chat=%s: %s", cid, e)
                    continue
                # code=0 成功;已是协作者飞书返回特定 code,也视作已授权(幂等)
                if data.get("code") == 0:
                    ok += 1
                else:
                    log.error("加群协作者被拒 chat=%s: code=%s msg=%s",
                              cid, data.get("code"), data.get("msg"))
    except Exception as e:
        log.error("加群协作者整体失败: %s", e)
    return ok


def _load_doc(db: Session, key: str) -> tuple[str, str] | None:
    """按周 key 从 AppSetting 读已存的 (document_id, url)。本周没建过返回 None。"""
    import json
    from .models import AppSetting
    row = db.query(AppSetting).filter(AppSetting.key == key).first()
    if not row or not row.value:
        return None
    try:
        d = json.loads(row.value)
        doc_id = d.get("document_id") or ""
        if doc_id:
            return doc_id, d.get("url") or f"https://feishu.cn/docx/{doc_id}"
    except Exception:
        pass
    return None


def _save_doc(db: Session, key: str, doc_id: str, url: str) -> None:
    """把本周的 (document_id, url) 存进 AppSetting(按周 key upsert)。"""
    import json
    from datetime import datetime
    from .models import AppSetting
    val = json.dumps({"document_id": doc_id, "url": url,
                      "created_at": datetime.now().isoformat()}, ensure_ascii=False)
    row = db.query(AppSetting).filter(AppSetting.key == key).first()
    if row:
        row.value = val
    else:
        db.add(AppSetting(key=key, value=val))
    db.commit()


def ensure_doc(db: Session, chat_ids: list[str] | None = None
               ) -> tuple[str, str] | None:
    """确保【本周】有一份可追写的文档,返回 (document_id, url)。

    按自然周(周一~周日)分文档:本周已建过(库里按周 key 存了)则复用;没有则新建当周一份。
    跨到下一周自动换新文档,不再往上周的写。全程失败返回 None(上层降级)。

    可见范围收紧:新建时【关闭链接分享】+ 把 chat_ids(播报目标群)加为协作者(可管理)——
    只有这些群的成员能看/管理,其他人拿链接打不开。chat_ids 为空/None 时不加协作者
    (调用方应传具体群;发全部群的场景由调用方展开成群列表再传进来)。
    复用已存在文档时不再重复设权限(建时已设,群成员固定跟着群走)。
    """
    mon_s, sun_s, key = _week_range()
    existing = _load_doc(db, key)
    if existing:
        return existing
    title = f"企业岗位变动播报 {mon_s} ~ {sun_s}"
    created = _create_document(title)
    if not created:
        return None
    doc_id, url = created
    _close_public_share(doc_id)                 # 关链接分享,失败不阻断
    if chat_ids:
        n = _add_chat_members(doc_id, chat_ids)  # 授权目标群(可管理)
        log.info("新周文档授权 %d/%d 个群可访问", n, len(chat_ids))
    try:
        _save_doc(db, key, doc_id, url)
    except Exception as e:
        log.error("保存 document_id 到库失败: %s", e)
        # 存库失败:这次能追写,但下次会重复建文档。仍返回,不丢本次
    return doc_id, url


def current_week_doc(db: Session) -> dict | None:
    """【只读】返回本周文档信息,给网页展示链接用。绝不新建(不调 ensure_doc)。

    本周库里存过就返回 {"url","week_start","week_end"},没存过返回 None
    (前端据此显示"本周还没有变动文档")。纯查 AppSetting,不碰任何飞书接口。
    """
    mon_s, sun_s, key = _week_range()
    existing = _load_doc(db, key)
    if not existing:
        return None
    _doc_id, url = existing
    return {"url": url, "week_start": mon_s, "week_end": sun_s}


def list_week_docs(db: Session) -> list[dict]:
    """【只读】列出所有历史周变动文档,最新周在前。给独立文档页用,绝不新建。

    文档按自然周存 AppSetting(key=company_broadcast_doc_<周一日期>),这里扫该前缀的
    所有行,解出每周的链接与起止日期。周一日期从 key 尾部截取(建 key 时就是它),据此
    算周日并排序。纯查 AppSetting,不碰任何飞书接口。
    每条:{"url","week_start","week_end","created_at"}。
    """
    import json
    from datetime import datetime, timedelta
    from .models import AppSetting
    prefix = DOC_SETTING_KEY_PREFIX + "_"
    rows = (db.query(AppSetting)
            .filter(AppSetting.key.like(prefix + "%")).all())
    out = []
    for row in rows:
        mon_s = row.key[len(prefix):]           # key 尾部即周一日期
        try:
            monday = datetime.strptime(mon_s, "%Y-%m-%d")
        except ValueError:
            continue                            # key 格式异常的跳过,不让脏数据搞挂
        sun_s = (monday + timedelta(days=6)).strftime("%Y-%m-%d")
        url = ""
        created_at = ""
        try:
            d = json.loads(row.value or "{}")
            doc_id = d.get("document_id") or ""
            url = d.get("url") or (f"https://feishu.cn/docx/{doc_id}" if doc_id else "")
            created_at = d.get("created_at") or ""
        except Exception:
            pass
        if not url:
            continue
        out.append({"url": url, "week_start": mon_s, "week_end": sun_s,
                    "created_at": created_at})
    out.sort(key=lambda x: x["week_start"], reverse=True)   # 最新周在前
    return out


def _elem(content: str, bold: bool = False, color: int = 0) -> dict:
    """构造一个 text_run 文字片段。bold=加粗;color=飞书 text_color 枚举(0=默认不设)。
    飞书 text_color 取值 1~7(1红 2橙 3黄 4绿 5蓝 6紫 7灰),非法值会被拒,故 0 时不带。"""
    style = {}
    if bold:
        style["bold"] = True
    if color:
        style["text_color"] = color
    run = {"content": (content or "")[:_MAX_TEXT_LEN]}
    if style:
        run["text_element_style"] = style
    return {"text_run": run}


def _block(block_type: int, elements: list[dict]) -> dict:
    """按块类型包裹 elements。text/heading 系列结构一致,只是外层 key 不同。"""
    key = {2: "text", 4: "heading2", 5: "heading3", 6: "heading4"}.get(
        block_type, "text")
    return {"block_type": block_type,
            key: {"elements": elements, "style": {}}}


# —— 对外块构造(company_broadcast 拼详细文案时直接调,产出带层级/加粗/颜色的块)——

def heading2(content: str) -> dict:
    """二级标题:条目大标题(时间戳那行,最醒目)。"""
    return _block(4, [_elem(content, bold=True)])


def heading3(content: str) -> dict:
    """三级标题:企业名(次醒目)。"""
    return _block(5, [_elem(content, bold=True)])


def heading4(content: str) -> dict:
    """四级标题:分类名。"""
    return _block(6, [_elem(content, bold=True)])


def label_line(content: str, color: int) -> dict:
    """彩色加粗标签行:新增(绿4)/改动(橙2)/下架(红1)分组标题,一眼分清类别。"""
    return _block(2, [_elem(content, bold=True, color=color)])


def bold_line(content: str) -> dict:
    """加粗文本行:岗位名(在分组下醒目)。"""
    return _block(2, [_elem(content, bold=True)])


def text_line(content: str) -> dict:
    """普通文本行:薪资/技能/JD 正文等明细。"""
    return _block(2, [_elem(content)])


def kv_line(key: str, value: str) -> dict:
    """键值行:键加粗、值普通(如 薪资：18-30K → 22-38K)。"""
    return _block(2, [_elem(key, bold=True), _elem(value)])


def divider() -> dict:
    """分割线块(条目之间隔断)。"""
    return {"block_type": _BLOCK_DIVIDER, "divider": {}}


# —— 表格块(嵌套结构,必须走 descendant 接口) ——
#
# 飞书 docx 表格是三层嵌套块:
#   table(block_type=31,property 带 row_size/column_size/column_width,cells=单元格块id数组)
#     └ table_cell(block_type=32,children=单元格内的文本块id数组)
#         └ text(普通文本块,单元格里的内容)
# /children 接口只能插一层平铺块,插不了嵌套;必须用
#   POST /docx/v1/documents/{doc}/blocks/{block}/descendants
# 一次性提交【整棵子树】:descendants=所有后代块(每块自带临时 block_id,靠 children/cells
# 里引用这些 id 建立父子关系),children_id=挂到父块下的顶层块 id 列表,index=插入位置。


def build_table(rows: list[list[list[dict]]],
                col_widths: list[int] | None = None) -> dict:
    """构造一个表格的【两步法结构】,返回 {"skeleton","cell_contents","n_rows","n_cols"}。
    skeleton=只带 property 的 table 骨架块;cell_contents=行优先每格的文本块列表。
    写入见 _write_mixed_to_doc(先建骨架再逐格填,飞书不认 descendant 的 cells 引用)。

    rows: 二维单元格,rows[r][c] = 该单元格内的文本块列表(用 text_line/bold_line 等构造)。
          每行列数必须一致(取第一行列数为准)。表头行也是普通单元格(可用 bold_line 加粗)。
    col_widths: 各列像素宽(可选);不传飞书自适应。
    """
    n_rows = len(rows)
    n_cols = len(rows[0]) if rows else 0
    # 两步法结构:
    #   skeleton = 只带 property 的 table 骨架块,飞书按 row/col 自动生成空单元格
    #   cell_contents = 行优先的每个单元格内的文本块列表(建完骨架后逐格填)
    # 不再拼 cells id 引用 + descendants——那套被飞书判 open schema mismatch(code 1770041)。
    prop: dict = {"row_size": n_rows, "column_size": n_cols}
    if col_widths:
        prop["column_width"] = col_widths
    skeleton = {"block_type": _BLOCK_TABLE, "table": {"property": prop}}
    cell_contents: list[list[dict]] = []
    for r in range(n_rows):
        for c in range(n_cols):
            cell_blocks = rows[r][c] if c < len(rows[r]) else []
            # 空单元格留空列表:飞书骨架 cell 默认就是空的,不用再填空文本块。
            # 这样能省掉大量无效 /children 调用(初次全量导出时薪资/城市等常有空值)。
            kept = [dict(b) for b in cell_blocks if not _is_blank_text(b)]
            cell_contents.append(kept)
    return {"skeleton": skeleton, "cell_contents": cell_contents,
            "n_rows": n_rows, "n_cols": n_cols}


def _is_blank_text(block: dict) -> bool:
    """判断是不是"空文本块"(text 类型且所有 element 内容都是空白)。空块不用填,跳过省调用。"""
    if not isinstance(block, dict) or block.get("block_type") != _BLOCK_TEXT:
        return False
    elems = (block.get("text") or {}).get("elements") or []
    for e in elems:
        content = ((e.get("text_run") or {}).get("content") or "")
        if content.strip():
            return False
    return True


# 飞书单次创建 Table Block 的行数上限(实测:整表一次提交超过此值会被拒,追写失败)。
# 参考成熟实现 feishu-docx 的硬编码 9 行——含表头,所以实际数据行按 8 行/块切。
_MAX_TABLE_ROWS = 9

# 写接口频控退避:最多重试次数 + 首次退避秒数(指数增长:0.8→1.6→3.2...)
_RATE_RETRY = 4
_RATE_BACKOFF = 0.8

# 逐个单元格填内容时的格间基础间隔(秒),避让飞书写接口 QPS。初次全量导出格子多,靠它匀速。
_CELL_FILL_INTERVAL = 0.15


def build_tables(rows: list[list[list[dict]]],
                 col_widths: list[int] | None = None,
                 header_row: bool = True) -> list[dict]:
    """把一个逻辑表格按飞书行数上限拆成【多个表格元素】,返回 items 列表
    (每项 {"kind":"table","table":<build_table结果>}),可直接拼进 _write_mixed_to_doc 的 items。

    rows: 同 build_table。header_row=True 时 rows[0] 视为表头,每个拆出的子表都复制一份表头,
    这样翻到第二块表格也能看懂列义。行数≤上限时只返回一个表格,行为等价于旧的单表。
    """
    if not rows:
        return []
    if header_row:
        head = rows[0]
        body = rows[1:]
        chunk_body = _MAX_TABLE_ROWS - 1   # 每块留一行给表头
    else:
        head = None
        body = rows
        chunk_body = _MAX_TABLE_ROWS
    if not body:
        # 只有表头(无数据行):照旧出一个表
        return [{"kind": "table", "table": build_table(rows, col_widths)}]
    items = []
    for i in range(0, len(body), chunk_body):
        seg = body[i:i + chunk_body]
        sub_rows = ([head] + seg) if head is not None else seg
        items.append({"kind": "table", "table": build_table(sub_rows, col_widths)})
    return items


# 颜色枚举常量(飞书 text_color),给 company_broadcast 用,避免散落魔法数字
COLOR_GREEN = 4    # 新增
COLOR_ORANGE = 2   # 改动
COLOR_RED = 1      # 下架(醒目警示)


def _insert_children(doc_id: str, blocks: list[dict], index: int = 0) -> bool:
    """把块数组插到文档根块的 index 位置(index=0=文档最前)。失败返回 False。

    根块 block_id == document_id。children 内部保持传入顺序,整组插在 index 处。
    飞书对单次插入块数有上限(约50),超了截断——条目正常不会那么多行。
    """
    import httpx
    if not blocks:
        return True
    # 分批由调用方(prepend_entry)保证每批≤50,这里不再截断
    url = _base() + f"/open-apis/docx/v1/documents/{doc_id}/blocks/{doc_id}/children"
    body = {"index": index, "children": blocks}
    try:
        with httpx.Client(timeout=20, headers=_headers()) as c:
            r = c.post(url, json=body)
            data = r.json()
    except Exception as e:
        log.error("插入文档块请求失败: %s", e)
        return False
    if data.get("code") != 0:
        log.error("插入文档块被拒: code=%s msg=%s", data.get("code"), data.get("msg"))
        return False
    return True


def _create_children_in(doc_id: str, parent_id: str, children: list[dict],
                        index: int | None = None) -> list[dict] | None:
    """往【指定父块 parent_id】下插一批平铺块,返回飞书创建后的块列表(每块带真实 block_id)。
    失败返回 None。parent_id==doc_id 即插到文档根;index=None 表示追加到末尾。

    走 /children 接口——飞书对表格块只认这个两步法:先建 table 骨架(自动生成空 cell),
    再拿 cell 的真实 id 逐个填内容。descendant 接口的 cells 引用结构会被判 open schema mismatch。
    """
    import httpx
    import time
    if not children:
        return []
    url = _base() + f"/open-apis/docx/v1/documents/{doc_id}/blocks/{parent_id}/children"
    body: dict = {"children": children}
    if index is not None:
        body["index"] = index
    # 遇飞书频控(HTTP 429 或 code 99991400)时指数退避重试,避免初次全量导出被限流打断
    for attempt in range(_RATE_RETRY):
        try:
            with httpx.Client(timeout=25, headers=_headers()) as c:
                r = c.post(url, json=body)
                data = r.json()
        except Exception as e:
            log.error("创建子块请求失败: %s", e)
            return None
        code = data.get("code")
        if code == 0:
            return (data.get("data") or {}).get("children") or []
        if r.status_code == 429 or code == 99991400:
            wait = _RATE_BACKOFF * (2 ** attempt)
            log.warning("创建子块被频控,退避 %.1fs 重试(第%d次)", wait, attempt + 1)
            time.sleep(wait)
            continue
        log.error("创建子块被拒: code=%s msg=%s", code, data.get("msg"))
        return None
    log.error("创建子块多次频控仍失败,放弃")
    return None


def _get_children(doc_id: str, parent_id: str) -> list[dict] | None:
    """拿某个块 parent_id 的直接子块列表(每块带真实 block_id)。失败返回 None。
    建完 table 骨架后用它拿各 cell 的真实 id,再往 cell 里填文本。"""
    import httpx
    url = _base() + f"/open-apis/docx/v1/documents/{doc_id}/blocks/{parent_id}/children"
    items: list[dict] = []
    page_token = ""
    try:
        with httpx.Client(timeout=25, headers=_headers()) as c:
            while True:
                params = {"page_size": 500}
                if page_token:
                    params["page_token"] = page_token
                r = c.get(url, params=params)
                data = r.json()
                if data.get("code") != 0:
                    log.error("拿子块被拒: code=%s msg=%s", data.get("code"), data.get("msg"))
                    return None
                d = data.get("data") or {}
                items += d.get("items") or []
                if not d.get("has_more"):
                    break
                page_token = d.get("page_token") or ""
    except Exception as e:
        log.error("拿子块请求失败: %s", e)
        return None
    return items


def prepend_entry(db: Session, blocks: list[dict],
                  chat_ids: list[str] | None = None) -> str | None:
    """把一个条目(已构造好的块列表)追写到本周文档【最上面】,返回文档 url。
    失败返回 None(上层降级)。

    blocks:调用方(company_broadcast)用本模块的 heading2/label_line/... 构造好的完整块序列
    (含分割线+标题+各企业明细),正序=从上到下。
    chat_ids:本次播报目标群。新建当周文档时授权给这些群(只有群成员能看/管理);复用已有
    文档时不再改权限(建时已设)。
    流程:ensure_doc 拿本周文档 → 分批插到根块 index=0 起(飞书单次≤50块,超了分批且保持
    顺序:第1批 index=0,第2批 index=50,依次,整条目落在文档最前且顺序正确)。
    任一批失败返回 None,让上层降级发卡片,绝不吞掉变动信息。
    """
    if not blocks:
        return None
    doc = ensure_doc(db, chat_ids=chat_ids)
    if not doc:
        return None
    doc_id, url = doc
    # 分批插入:每批 ≤50 块,index 依次后移,保证整条目顺序正确且都在文档最前
    batch = 50
    for i in range(0, len(blocks), batch):
        chunk = blocks[i:i + batch]
        if not _insert_children(doc_id, chunk, index=i):
            return None
    return url


def _write_mixed_to_doc(doc_id: str, url: str, items: list[dict]) -> str | None:
    """把混合元素序列写入指定文档(已知 doc_id),返回 url。失败返回 None。

    prepend_mixed 和 job_export 共用此底层逻辑——前者传周文档 id,后者传品牌文档 id。

    表格用【两步法】:先插 table 骨架(飞书按 row/col 自动生成空单元格),拿回真实 cell id,
    再逐个 cell 填文本块。这是实战验证过的路子;descendant 的 cells 引用结构会被飞书判
    open schema mismatch(code 1770041)。
    平铺块(分割线/标题/文本)直接批量插到文档根。所有块按出现顺序追加到文档 index 递增处,
    整条目落在文档【最前】且内部顺序正确。任一步失败返回 None,让上层降级。
    """
    import time
    top_index = 0            # 文档根块的插入位置,随已插的顶层块数递增
    buf_blocks: list[dict] = []   # 攒着的平铺块,遇到表格或结束时一次性冲入

    def _flush_blocks() -> bool:
        nonlocal buf_blocks, top_index
        if not buf_blocks:
            return True
        created = _create_children_in(doc_id, doc_id, buf_blocks, index=top_index)
        if created is None:
            return False
        top_index += len(buf_blocks)
        buf_blocks = []
        return True

    for it in items:
        if it.get("kind") != "table":
            buf_blocks.append(dict(it["block"]))
            continue
        # 遇到表格:先把前面攒的平铺块落盘,保证顺序
        if not _flush_blocks():
            return None
        t = it["table"]
        # 第一步:插 table 骨架到文档根 index=top_index,拿回飞书生成的 table block_id
        created = _create_children_in(doc_id, doc_id, [t["skeleton"]], index=top_index)
        if created is None or not created:
            return None
        top_index += 1
        table_bid = created[0].get("block_id")
        if not table_bid:
            log.error("建表骨架未返回 block_id")
            return None
        # 第二步:拿这张表的单元格真实 id(行优先)。建骨架若已返回 children 就直接用,
        # 否则再 GET 一次(飞书两种行为都兼容)。
        cells = created[0].get("children")
        if not cells:
            got = _get_children(doc_id, table_bid)
            if got is None:
                return None
            cells = got
        cell_ids = [(b.get("block_id") if isinstance(b, dict) else b) for b in cells]
        cell_ids = [x for x in cell_ids if x]
        contents = t["cell_contents"]
        if len(cell_ids) != len(contents):
            log.error("表格单元格数量不匹配:飞书 %d 期望 %d", len(cell_ids), len(contents))
        # 逐格填:每格一次 /children。只填非空格(空格骨架已是空的),格间匀速避让限流。
        for cid, blocks in zip(cell_ids, contents):
            if not blocks:
                continue
            if _create_children_in(doc_id, cid, blocks) is None:
                return None
            time.sleep(_CELL_FILL_INTERVAL)
    if not _flush_blocks():
        return None
    return url


def prepend_mixed(db: Session, items: list[dict],
                  chat_ids: list[str] | None = None) -> str | None:
    """把一个【含表格的混合条目】追写到本周文档最上面,返回 url。失败 None(上层降级)。

    items: 有序元素列表,每项二选一:
      {"kind": "block", "block": <普通块dict>}      —— 分割线/标题/文本等平铺块
      {"kind": "table", "table": <build_table结果>}  —— 一个表格(两步法建)
    """
    if not items:
        return None
    doc = ensure_doc(db, chat_ids=chat_ids)
    if not doc:
        return None
    doc_id, url = doc
    return _write_mixed_to_doc(doc_id, url, items)
