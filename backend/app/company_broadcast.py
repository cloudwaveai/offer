"""企业监控变动播报:把 diff 结果格式化成飞书卡片文案,发到机器人所在的所有群。

采集线每采完一个分类轨道入库后,后端自动跑 diff_latest,有变动就按配置播报。
复用 feishu_bot.broadcast_to_all_chats(泄密通报同款,红头卡片)。

播报由 company_schedule 配置控制(2026-07简化,固定单一路径):
  broadcast=False   不发
  broadcast=True    整轮采完后同企业变动聚合(stage_track暂存→静默后flush),发【简要
                    提醒+飞书文档】。broadcast_doc=False 时降级为发完整汇总卡片。
"""
import logging

from sqlalchemy.orm import Session

from . import company_crud, feishu_bot

log = logging.getLogger("company_broadcast")


def _fmt_job_line(j: dict) -> str:
    """单个岗位摘要行:岗位名 + 薪资 + 城市。"""
    name = j.get("job_name") or "(无名)"
    salary = j.get("salary_desc") or ""
    city = j.get("city_name") or ""
    tail = " · ".join(x for x in (salary, city) if x)
    return f"{name}（{tail}）" if tail else name


# 单类变动最多展示的条数:飞书 lark_md 卡片有大小上限(约30KB),变动几十上百条
# 会超限发送失败或显示异常。每类只列前 N 条,其余折叠成"等共 X 个"。
MAX_LINES_PER_KIND = 15


def _loc_text(j: dict) -> str:
    """城市(含区·商圈)拼一格。"""
    city = j.get("city_name") or ""
    area = j.get("area_district") or ""
    biz = j.get("business_district") or ""
    return city + (f"·{area}" if area else "") + (f"·{biz}" if biz else "")


def _change_note_blocks(c: dict) -> list[dict]:
    """改动岗位 → "变化"列的文本块:前→后对比(薪资/经验/学历/技能,只列真变了的),
    每个变化一行。都没变则一行"内容有更新"。"""
    from . import feishu_doc as fd
    b = c.get("before") or {}
    a = c.get("after") or {}
    fields = [("薪资", "salary_desc"), ("经验", "experience"),
              ("学历", "degree"), ("技能", "skills")]
    out = []
    for label, key in fields:
        bv = (b.get(key) or "").strip()
        av = (a.get(key) or "").strip()
        if bv != av:
            bv = bv.replace(",", "、") if key == "skills" else bv
            av = av.replace(",", "、") if key == "skills" else av
            out.append(fd.text_line(f"{label}：{bv or '（空）'} → {av or '（空）'}"))
    if not out:
        out.append(fd.text_line("内容有更新"))
    return out


def _jd_blocks(jd: str) -> list[dict]:
    """JD 正文 → 单元格内的多行文本块(逐行一块,保留换行)。空则返回空列表。"""
    from . import feishu_doc as fd
    out = []
    for ln in (jd or "").split("\n"):
        ln = ln.rstrip()
        if ln:
            out.append(fd.text_line(ln))
    return out


# 表格列头(顺序即列序):类型/岗位/薪资/城市/经验·学历/JD或变化。
# JD 只对新增岗位有(放最后一列);改动岗位最后一列放"前→后"变化;下架岗位最后一列空。
_TABLE_HEADERS = ["类型", "岗位", "薪资", "城市", "经验·学历", "JD / 变化"]

# 各列像素宽:前5列内容短(类型2字/薪资数字/经验学历短语),给够显示够就行,
# 剩余空间全让给最后一列——JD正文/变化对比是这张表的核心信息,内容量最大,
# 之前不传宽度飞书按等宽分配,导致JD挤成窄条、前面几列却空出大片空白。
_TABLE_COL_WIDTHS = [70, 160, 90, 90, 110, 420]


def build_track_items(db: Session, brand_id: str, position_lv1: str,
                      pos_name: str, diff: dict) -> list[dict]:
    """详细版变动 → 【混合元素序列】(一个分类轨道):分类名标题块 + 一张变动表格。
    返回 prepend_mixed 用的 items:[{"kind":"block"/"table",...}]。无变动返回空列表。

    表格一行一个岗位,带"类型"列(新增/改动/下架)。列见 _TABLE_HEADERS。
    JD 正文只放新增岗位行的最后一列(下架不带,改动放前→后对比)。与精简版
    build_track_text(群卡片用)并存,互不影响。"""
    from . import feishu_doc as fd
    added = diff.get("added") or []
    removed = diff.get("removed") or []
    changed = diff.get("changed") or []
    if not (added or removed or changed):
        return []
    # 新增岗位的 JD 正文:一次性按轨道取全,内存 join(避免逐个查库)
    jd_map = {}
    if added:
        try:
            jd_map = company_crud.get_job_jds(db, brand_id, position_lv1)
        except Exception:
            jd_map = {}

    # 表头行(加粗)
    rows = [[[fd.bold_line(h)] for h in _TABLE_HEADERS]]
    # 新增:JD 放最后一列
    for j in added:
        jd = jd_map.get(j.get("job_id"), "")
        rows.append([
            [fd.label_line("新增", fd.COLOR_GREEN)],
            [fd.text_line(j.get("job_name") or "(无名)")],
            [fd.text_line(j.get("salary_desc") or "")],
            [fd.text_line(_loc_text(j))],
            [fd.text_line(" · ".join(x for x in (j.get("experience") or "",
                                                 j.get("degree") or "") if x))],
            _jd_blocks(jd) or [fd.text_line("")],
        ])
    # 改动:最后一列放"前→后"变化
    for c in changed:
        rows.append([
            [fd.label_line("改动", fd.COLOR_ORANGE)],
            [fd.text_line(c.get("job_name") or "(无名)")],
            [fd.text_line((c.get("after") or {}).get("salary_desc") or "")],
            [fd.text_line("")],
            [fd.text_line("")],
            _change_note_blocks(c),
        ])
    # 下架:最后一列空
    for j in removed:
        rows.append([
            [fd.label_line("下架", fd.COLOR_RED)],
            [fd.text_line(j.get("job_name") or "(无名)")],
            [fd.text_line(j.get("salary_desc") or "")],
            [fd.text_line(_loc_text(j))],
            [fd.text_line("")],
            [fd.text_line("")],
        ])
    # 按飞书 9 行上限拆多个表格块(每块带表头),整表一次提交超限会被拒
    table_items = fd.build_tables(rows, col_widths=_TABLE_COL_WIDTHS)
    return [
        {"kind": "block", "block": fd.heading4(f"分类：{pos_name}")},
    ] + table_items


def build_track_text(brand_name: str, pos_name: str, diff: dict) -> str:
    """把一个分类轨道的变动 diff 拼成飞书 lark_md 文案。无变动返回空串(不发)。

    每类变动限 MAX_LINES_PER_KIND 条,超出显示"等共 X 个",防卡片超限。
    """
    added = diff.get("added") or []
    removed = diff.get("removed") or []
    changed = diff.get("changed") or []
    if not (added or removed or changed):
        return ""
    head = f"**{brand_name}** · {pos_name}"
    lines = [head, ""]
    if added:
        lines.append(f"**新增 {len(added)} 个岗位**")
        lines += _capped([f"+ {_fmt_job_line(j)}" for j in added], len(added))
        lines.append("")
    if removed:
        lines.append(f"**下架 {len(removed)} 个岗位**")
        lines += _capped([f"- {_fmt_job_line(j)}" for j in removed], len(removed))
        lines.append("")
    if changed:
        lines.append(f"**改动 {len(changed)} 个岗位**")
        rows = []
        for c in changed:
            nm = c.get("job_name") or "(无名)"
            b = c.get("before") or {}
            a = c.get("after") or {}
            bs = b.get("salary_desc") or ""
            as_ = a.get("salary_desc") or ""
            if bs != as_:
                rows.append(f"~ {nm}：薪资 {bs} → {as_}")
            else:
                rows.append(f"~ {nm}：要求变动")
        lines += _capped(rows, len(changed))
        lines.append("")
    return "\n".join(lines).strip()


def _capped(rows: list[str], total: int) -> list[str]:
    """限长:超过 MAX_LINES_PER_KIND 条只留前 N,末尾补"…等共 total 个"。"""
    if len(rows) <= MAX_LINES_PER_KIND:
        return rows
    return rows[:MAX_LINES_PER_KIND] + [f"…等共 {total} 个"]


# 下架比例超过这个阈值,判为异常(残缺批漏网/大规模异动),抑制正常播报改发告警,
# 提醒人工复核,避免把误报的"批量下架"当真发出去。
ABNORMAL_REMOVED_RATIO = 0.5


def _target_chats(cfg: dict) -> list[str] | None:
    """据配置解析目标群列表。返回 None 表示"发所有群",返回列表表示定向发。"""
    raw = (cfg.get("broadcast_chats") or "").strip()
    if not raw:
        return None
    ids = [x.strip() for x in raw.split(",") if x.strip()]
    return ids or None


def stage_track(db: Session, brand_id: str, position_lv1: str,
                brand_name: str = "") -> bool:
    """round_summary 模式:采完一个分类不立刻发,把变动登记到暂存区(按企业聚合),
    并把该企业的汇总截止时间往后推。企业静默期过后由 flush_due_summaries 汇总发一张卡。

    下架比例异常的分类【也进暂存区】(标记 abnormal=True),不再绕过汇总立即发告警——
    必须等整轮所有轨道采完才能判断"疑似批量下架"是真下架还是本轮还没采到(采集顺序问题)。
    flush 时按 abnormal 标记单独拼告警段落,正常分类拼变动明细。
    无变动的分类不登记(不占位、不触发空汇总)。
    """
    from . import company_schedule
    cfg = company_schedule.get_config(db)
    diff = company_crud.diff_latest(db, brand_id, position_lv1)
    pos_name = _pos_name(db, brand_id, position_lv1)
    bname = brand_name or _brand_name(db, brand_id) or brand_id
    src_name = f"{bname} · {pos_name}"

    # 判定异常:下架比例 > 50%。异常分类【也进暂存区】,不立即单独发(避免中途误报),
    # 等整轮采完一起发,flush 时按 abnormal 标记渲染告警文案。
    is_abnormal = _removed_ratio_abnormal(diff)
    if is_abnormal:
        # 拼异常告警文案(作为该分类的 segment),不算正常变动数(n_added/removed/changed)
        n_rm = len(diff.get("removed") or [])
        segment = (f"**{pos_name}**\n\n检测到 {n_rm} 个岗位疑似批量下架"
                   f"(下架比例异常),请复核是否属实。")
        import json
        detail_items = [{"kind": "block", "block": {"tag": "text",
            "text": f"{pos_name}：检测到 {n_rm} 个岗位疑似批量下架(下架比例异常),请人工复核。"}}]
        segment_detail = json.dumps(detail_items, ensure_ascii=False)
        company_crud.upsert_pending_broadcast(
            db, brand_id=brand_id, brand_name=bname, position_lv1=position_lv1,
            segment=segment, segment_detail=segment_detail,
            n_added=0, n_removed=n_rm, n_changed=0,
            quiet_minutes=int(cfg.get("round_quiet_minutes", 8)),
            abnormal=True)
        log.info("暂存异常分类(下架比例异常) brand=%s pos=%s,等整轮采完后汇总发告警",
                 brand_id, position_lv1)
        return True

    segment = build_track_text(bname, pos_name, diff)
    if not segment:
        return False   # 无变动,不进汇总
    # 详细版(文档追写用):产出【混合元素序列】(分类标题 + 变动表格),JSON 存 segment_detail,
    # flush 时拼进文档。此刻 JD 已随本批入库,可 join。存元素序列(而非纯文本)才能在文档里
    # 还原成表格。
    import json
    detail_items = build_track_items(db, brand_id, position_lv1, pos_name, diff)
    segment_detail = json.dumps(detail_items, ensure_ascii=False)
    company_crud.upsert_pending_broadcast(
        db, brand_id=brand_id, brand_name=bname, position_lv1=position_lv1,
        segment=segment, segment_detail=segment_detail,
        n_added=len(diff.get("added") or []),
        n_removed=len(diff.get("removed") or []),
        n_changed=len(diff.get("changed") or []),
        quiet_minutes=int(cfg.get("round_quiet_minutes", 8)))
    log.info("暂存整轮汇总 brand=%s pos=%s(等企业静默后合并发送)", brand_id, position_lv1)
    return True


def flush_due_summaries(db: Session) -> int:
    """把本次已过静默期的企业变动【整理成一个条目追写飞书文档】,群里发精简提醒+链接。
    返回本次覆盖的企业数(0=没有到期的)。由调度器每分钟调。

    与旧版(每企业发一张完整卡片)的区别:本次到期的所有企业合成一个"整轮条目",追写到
    同一份持续文档的【最上面】(最新在顶,带时间戳,上下分割线)。群里只发精简提醒
    (各企业变动条数 + 文档链接),不再刷屏完整变动明细。

    降级:配置 broadcast_doc 关、或文档追写失败(权限没开/接口错),回退到旧行为——
    每企业发一张完整汇总卡片,绝不丢变动信息。
    """
    from . import company_schedule
    cfg = company_schedule.get_config(db)
    chats = _target_chats(cfg)
    brands = company_crud.due_pending_brands(db)
    if not brands:
        return 0

    # 先把本次到期的企业变动全取出来(取出即从暂存区删除),按企业聚合
    entries = []   # [{brand_id, bname, rows, ta, tr, tc}] 正常变动
    alerts = []    # [{brand_id, bname, rows}] 异常告警(下架比例异常)
    for brand_id in brands:
        rows = company_crud.take_pending_for_brand(db, brand_id)
        if not rows:
            continue
        # 拆分:abnormal=True 的进告警,其余进正常汇总
        normal = [r for r in rows if not r.get("abnormal")]
        abnormal = [r for r in rows if r.get("abnormal")]
        if normal:
            entries.append({
                "brand_id": brand_id,
                "bname": normal[0]["brand_name"] or brand_id,
                "rows": normal,
                "ta": sum(r["n_added"] for r in normal),
                "tr": sum(r["n_removed"] for r in normal),
                "tc": sum(r["n_changed"] for r in normal),
            })
        if abnormal:
            alerts.append({
                "brand_id": brand_id,
                "bname": abnormal[0]["brand_name"] or brand_id,
                "rows": abnormal,
            })
    # 异常告警单独发一张红卡(整轮采完后才发,此时"批量下架"才有判断意义)
    if alerts:
        _flush_alerts(db, chats, alerts)

    if not entries:
        return len(alerts)

    # 启用文档追写且成功 → 发精简提醒;否则降级发完整卡片
    if cfg.get("broadcast_doc", True):
        if _flush_to_doc(db, chats, entries):
            return len(entries)
        log.warning("文档追写失败,降级为发完整汇总卡片")
    _flush_as_cards(db, chats, entries)
    return len(entries)


def _flush_alerts(db: Session, chats, alerts: list[dict]) -> None:
    """整轮采完后,把本轮所有"下架比例异常"的分类聚成一张红卡发出去。

    为什么放到整轮之后:单个分类采完时看到"下架过半"往往是假象——本轮该企业其它轨道
    还没采,或该分类页面异动。整轮结束再发,人工复核时看到的是完整一轮的结果。
    """
    lines = []
    n_pos = 0
    for a in alerts:
        lines.append(f"**{a['bname']}**")
        for r in a["rows"]:
            seg = (r.get("segment") or "").replace("**", "").strip()
            if seg:
                lines.append(seg.replace("\n\n", "："))
            n_pos += 1
        lines.append("")
    text = ("\n".join(lines).strip() +
            "\n\n已抑制这些分类的自动播报,请人工到「岗位变动」页复核是否属实。")
    src = "、".join(a["bname"] for a in alerts[:3])
    sent = _send(db, chats, text, title="岗位变动告警", template="red",
                 source="alert", source_brand=alerts[0]["brand_id"] if len(alerts) == 1 else "",
                 source_pos="", source_name=f"{src} 等 {n_pos} 个分类" if len(alerts) > 1 else src)
    log.info("整轮异常告警已发:%d 家企业 %d 个分类,发送 %d 群", len(alerts), n_pos, sent)


def _flush_to_doc(db: Session, chats, entries: list[dict]) -> bool:
    """把本轮所有企业变动作为一个条目追写文档,成功后群发精简提醒+链接。返回是否成功。

    条目标题带时间戳(最新在顶靠 feishu_doc 头部插入实现)。每企业一段:企业名+概要+明细。
    追写失败返回 False(上层降级);追写成功但群提醒发送失败不算失败(文档已记录,提醒是附加)。
    """
    import json
    from datetime import datetime
    from . import feishu_doc as fd

    ts = datetime.now().strftime("%Y-%m-%d %H:%M")
    # 组装整条目【混合元素序列】(从上到下):分割线 → 时间戳大标题(heading2) → 各企业
    # (企业名 heading3 + 概要 + 该企业各分类的"分类标题+表格")。明细从 segment_detail
    # (JSON,存的是 build_track_items 的元素序列)反序列化取回。
    items = [
        {"kind": "block", "block": fd.divider()},
        {"kind": "block", "block": fd.heading2(f"{ts} 企业岗位变动 · {len(entries)} 家")},
    ]
    # 本轮总览清单:多家企业时,标题下先列一份"哪几家+各自变动数",方便快速定位后再往下看
    # 各家明细。单家没必要(下面紧跟就是它),不加。
    if len(entries) > 1:
        items.append({"kind": "block", "block": fd.bold_line("本轮总览")})
        for e in entries:
            items.append({"kind": "block", "block": fd.text_line(
                f"· {e['bname']}：新增 {e['ta']} · 下架 {e['tr']} · 改动 {e['tc']}")})
    for e in entries:
        items.append({"kind": "block", "block": fd.heading3(f"{e['bname']}")})
        items.append({"kind": "block", "block": fd.text_line(
            f"本轮 {len(e['rows'])} 个分类有变动"
            f"（新增 {e['ta']} · 下架 {e['tr']} · 改动 {e['tc']}）")})
        for r in e["rows"]:
            raw = r.get("segment_detail") or ""
            if not raw:
                continue
            try:
                loaded = json.loads(raw)
                # 新数据:元素序列(每项带 kind);老数据:纯 block 列表,包一层 kind=block
                for x in loaded:
                    if isinstance(x, dict) and "kind" in x:
                        items.append(x)
                    else:
                        items.append({"kind": "block", "block": x})
            except Exception:
                # 老数据/损坏:回退用精简 segment 拼个纯文本块,不至于空白
                seg = r.get("segment") or ""
                if seg:
                    items.append({"kind": "block", "block": fd.text_line(seg)})

    # 文档授权目标群:定向发就是这几个群;发所有群(chats=None)则展开成机器人当前所在群列表。
    # 只有这些群的成员能看/管理文档(新建当周文档时授权,复用则沿用建时的授权)。
    doc_chats = chats if chats is not None else feishu_bot.list_bot_chats()
    url = fd.prepend_mixed(db, items, chat_ids=doc_chats)
    if not url:
        return False

    # 群精简提醒:总概要 + 文档链接(不含明细,明细在文档里)
    ta = sum(e["ta"] for e in entries)
    tr = sum(e["tr"] for e in entries)
    tc = sum(e["tc"] for e in entries)
    names = "、".join(e["bname"] for e in entries[:5])
    more = f" 等 {len(entries)} 家" if len(entries) > 5 else ""
    # 直接贴裸链接,飞书 lark_md 会自动解析成可点卡片,不用 [文字](url) 包一层
    text = (f"本轮 **{len(entries)}** 家企业有岗位变动"
            f"（新增 {ta} · 下架 {tr} · 改动 {tc}）\n"
            f"{names}{more}\n\n{url}")
    _send(db, chats, text, title="企业岗位变动汇总", template="orange",
          source="company", source_brand="", source_pos="",
          source_name=f"整轮 {len(entries)} 家")
    log.info("整轮汇总已追写文档,群发提醒,覆盖 %d 家企业", len(entries))
    return True


def _flush_as_cards(db: Session, chats, entries: list[dict]) -> None:
    """降级路径:每企业发一张完整汇总卡片(旧行为)。文档追写不可用时用,不丢变动信息。"""
    for e in entries:
        head = (f"**{e['bname']}** · 本轮 {len(e['rows'])} 个分类有变动"
                f"（新增 {e['ta']} · 下架 {e['tr']} · 改动 {e['tc']}）")
        body = "\n\n".join(r["segment"] for r in e["rows"] if r["segment"])
        text = f"{head}\n\n{body}"
        sent = _send(db, chats, text, title="企业岗位变动（整轮汇总）",
                     template="orange", source="company",
                     source_brand=e["brand_id"], source_pos="",
                     source_name=e["bname"])
        log.info("整轮汇总(降级卡片) brand=%s 覆盖 %d 分类,发送 %d 群",
                 e["brand_id"], len(e["rows"]), sent)


def _removed_ratio_abnormal(diff: dict) -> bool:
    """下架比例是否异常:removed / 上一批岗位总数 > 阈值。上批样本太小(<5)不判。

    prev_count 来自 diff_latest(上一批真实岗位数),精确。上批越大、下架占比越高越可疑
    (正常增删是零星的,一次性下架过半基本是残缺批漏网或页面异动)。
    """
    removed = len(diff.get("removed") or [])
    prev_total = int(diff.get("prev_count") or 0)
    if removed == 0 or prev_total < 5:
        return False   # 无下架 / 小样本波动大,不误判
    return removed / prev_total > ABNORMAL_REMOVED_RATIO


def _send(db: Session, chats, text: str, title: str, template: str,
          source: str = "company", source_brand: str = "", source_pos: str = "",
          source_name: str = "") -> int:
    """发送 + 记日志:chats 为 None 发所有群,否则定向发。失败吞异常返回 0。

    无论成功失败都记一条播报日志(留痕、可重发)。发 0 个群也记(标记失败),
    这样前端能看到"发过但没发出去",而不是查无此事。
    """
    sent = 0
    try:
        if chats is None:
            sent = feishu_bot.broadcast_to_all_chats(text, title=title, template=template)
        else:
            sent = feishu_bot.send_card_to_chats(chats, text, title=title, template=template)
    except Exception as e:
        log.error("播报发送失败: %s", e)
        sent = 0
    # 记日志(独立 try,记失败不影响主流程)
    try:
        chats_str = ",".join(chats) if chats else ""
        company_crud.save_broadcast_log(
            db, title=title, text=text, template=template, target_chats=chats_str,
            sent_count=sent, source=source, source_brand=source_brand,
            source_pos=source_pos, source_name=source_name)
    except Exception as e:
        log.error("记播报日志失败: %s", e)
    return sent


def _pos_name(db: Session, brand_id: str, position_lv1: str) -> str:
    """取分类中文名:先查关注轨道,再查 brand_position,都没有用 code。"""
    w = company_crud.get_watch(db, brand_id, position_lv1)
    if w and w.position_name:
        return w.position_name
    from .models import BrandPosition
    bp = (db.query(BrandPosition)
          .filter(BrandPosition.brand_id == brand_id,
                  BrandPosition.position_code == position_lv1).first())
    return (bp.position_name if bp and bp.position_name else position_lv1) or "全部"


def _brand_name(db: Session, brand_id: str) -> str:
    """取企业名:任一关注轨道有名字就用。"""
    w = (db.query(company_crud.CompanyWatch)
         .filter(company_crud.CompanyWatch.brand_id == brand_id,
                 company_crud.CompanyWatch.brand_name != "").first())
    return w.brand_name if w else ""


def resend_log(db: Session, log_id: int) -> dict:
    """重发某条历史播报:取原文案+原目标群,原样再发一次(记为 source=resend)。

    返回 {ok, sent, message}。找不到日志返回 ok=False。
    """
    row = company_crud.get_broadcast_log(db, log_id)
    if not row:
        return {"ok": False, "sent": 0, "message": "找不到该播报记录"}
    # 原目标群:空串=发所有群(None),否则按原 chat_id 列表定向发
    chats = None
    if row.target_chats:
        chats = [x.strip() for x in row.target_chats.split(",") if x.strip()]
    sent = _send(db, chats, row.text, title=row.title or "企业岗位变动",
                 template=row.template or "orange", source="resend",
                 source_brand=row.source_brand, source_pos=row.source_pos,
                 source_name=row.source_name)
    return {"ok": sent > 0, "sent": sent,
            "message": f"已重发到 {sent} 个群" if sent else "重发失败,未发到任何群"}


def send_test(db: Session) -> dict:
    """测试发送:按当前配置的目标群发一条测试卡片,验证飞书通道/群配置是否通。

    发到 broadcast_chats 配的群(空=所有群),记为 source=test。返回 {ok, sent, message}。
    """
    from . import company_schedule
    cfg = company_schedule.get_config(db)
    chats = _target_chats(cfg)
    text = ("**播报测试**\n\n这是一条来自企业监控·自动采集的测试消息。\n"
            "收到说明飞书群播报通道正常。")
    sent = _send(db, chats, text, title="播报测试", template="blue", source="test")
    if sent:
        return {"ok": True, "sent": sent, "message": f"测试消息已发到 {sent} 个群"}
    scope = "配置的目标群" if chats else "机器人所在的群"
    return {"ok": False, "sent": 0,
            "message": f"未发到任何群。请确认机器人已加入{scope}、飞书凭证已配置。"}
