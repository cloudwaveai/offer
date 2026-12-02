"""搜索筛选维度定义 + 生成"模拟点击筛选控件"的 JS。

【方案】(见记忆 boss-filter-dom)
搜索页筛选区在同源 iframe(/web/frame/search/)里。用户已手动搜好关键词,
本模块负责:在"更多筛选"弹层里,按前端勾选的条件逐个 element.click(),
最后点"确定",让 BOSS 自己的前端去构造并发送 geeks.json。我们只点控件,
不构造任何请求(最克制,不易触发风控)。

FILTER_GROUPS: 每个维度定义 {行容器 class, 选项元素 selector, 是否多选, 合法选项}。
build_apply_js(conditions): 生成一段在页面执行的 JS,返回点击执行报告。
"""
import json

# 每个筛选维度的 DOM 定位(全部实测确认,见 more_opts dump)。
# key 为前端/后端统一使用的字段名;
#   row:    该维度在"更多筛选"弹层里的行容器 class(用于把点击限定在本行,避免误点同名)
#   item:   行内可点击选项元素的 class
#   multi:  是否多选(院校要求可多选,其余单选)
#   options: 合法选项文字(前端下拉/复选就用这些,后端校验也用这些)
FILTER_GROUPS = {
    "degree": {  # 学历要求
        "row": "degree-ui",
        "item": "degree-item",
        "multi": False,
        "options": ["本科及以上", "硕士及以上", "博士"],
    },
    "school": {  # 院校要求(多选)
        "row": "school-ui",
        "item": "checkbox-text",
        "multi": True,
        "options": ["统招本科", "双一流院校", "211院校", "985院校",
                    "留学生", "QS 100", "QS 500"],
    },
    "experience": {  # 经验要求
        "row": "exp-list-ui",
        "item": "exp-item",
        "multi": False,
        "options": ["在校/应届", "25年毕业", "26年毕业", "26年后毕业",
                    "1-3年", "3-5年", "5-10年"],
    },
    "age": {  # 年龄要求
        "row": "age-select",
        "item": "age-item",
        "multi": False,
        "options": ["20-25", "25-30", "30-35", "35-40", "40-50", "50以上"],
    },
    "gender": {  # 性别要求
        "row": "gender-select-ui",
        "item": "gender-item",
        "multi": False,
        "options": ["男", "女"],
    },
    "active": {  # 活跃度
        "row": "active-select-ui",
        "item": "active-item",
        "multi": False,
        "options": ["刚刚活跃", "今日活跃", "3日内活跃",
                    "近一周活跃", "近一个月活跃"],
    },
    "job_hop": {  # 跳槽频率
        "row": "work-year-select-ui",
        "item": "work-year-item",
        "multi": False,
        "options": ["5年少于3份", "时间≥1年"],
    },
    "apply_status": {  # 求职状态
        "row": "apply-status-select-ui",
        "item": "apply-status-item",
        "multi": False,
        "options": ["离职-随时到岗", "在职-暂不考虑",
                    "在职-考虑机会", "在职-月内到岗"],
    },
    "job_require": {  # 职位要求
        "row": "job-require-select-ui",
        "item": "job-require-item",
        "multi": False,
        "options": ["仅从事过此职位", "最近从事此职位", "牛人期望此职位"],
    },
}


def normalize_conditions(raw: dict) -> dict:
    """把请求里的条件筛成合法子集:未知维度、非法选项直接丢弃。

    单选维度取单个字符串,多选维度取字符串列表。空/不限一律忽略。
    """
    out: dict = {}
    for key, spec in FILTER_GROUPS.items():
        val = raw.get(key)
        if val in (None, "", "不限", []):
            continue
        valid = set(spec["options"])
        if spec["multi"]:
            picked = [v for v in (val if isinstance(val, list) else [val])
                      if v in valid]
            if picked:
                out[key] = picked
        else:
            v = val[0] if isinstance(val, list) and val else val
            if v in valid:
                out[key] = v
    return out


# JS 里用到的 helper(进 iframe、按行容器+文字找选项、点击),见 build_apply_js
_JS_HELPERS = r"""
  function pickDoc() {
    var frames = document.querySelectorAll('iframe');
    for (var i = 0; i < frames.length; i++) {
      try {
        var d = frames[i].contentDocument;
        if (d && d.body && (d.body.innerText || '').indexOf('学历要求') >= 0) return d;
      } catch (e) {}
    }
    return document;
  }
  // 定位【搜索框所在文档】:BOSS 改版后 .search-input 从主文档搬进了 iframe
  // (/web/frame/search/)。pickDoc 靠"学历要求"文本判断,但刚搜索时结果 iframe
  // 正重建、筛选区文字还没渲染,pickDoc 会误回退到主文档 → 主文档已无搜索框 →
  // 报 no input(2026-07-15 实测的失效根因)。故搜索框定位改用本函数:直接找
  // 哪个文档真有 .search-input(主文档或任意 iframe),不依赖筛选区是否渲染完。
  function pickSearchDoc() {
    if (document.querySelector('.search-input')) return document;
    var frames = document.querySelectorAll('iframe');
    for (var i = 0; i < frames.length; i++) {
      try {
        var d = frames[i].contentDocument;
        if (d && d.querySelector('.search-input')) return d;
      } catch (e) {}
    }
    return document;
  }
  // 在指定行容器内,找"文字等于 text"的选项元素并点击
  function clickOption(doc, rowClass, itemClass, text) {
    var rows = doc.getElementsByClassName(rowClass);
    for (var r = 0; r < rows.length; r++) {
      var items = rows[r].getElementsByClassName(itemClass);
      for (var i = 0; i < items.length; i++) {
        if ((items[i].textContent || '').trim() === text) {
          items[i].click();
          return true;
        }
      }
    }
    return false;
  }
  // 算元素中心点在【顶层页面视口】的坐标(供 CDP Input.dispatchMouseEvent 用)。
  // 关键:CDP 真实鼠标事件的坐标是相对顶层页面视口的;而元素可能在同源 iframe 里,
  // getBoundingClientRect 只给"相对自身文档视口"的坐标,必须逐层加上各级 iframe
  // 元素的偏移,换算到顶层视口。frameElement 在同源下可访问,跨源会抛异常(break)。
  function topViewportCenter(el) {
    var r = el.getBoundingClientRect();
    var x = r.left + r.width / 2, y = r.top + r.height / 2;
    var win = el.ownerDocument.defaultView;
    while (win && win !== win.parent) {
      try {
        var fe = win.frameElement;
        if (!fe) break;
        var fr = fe.getBoundingClientRect();
        x += fr.left; y += fr.top;
        win = win.parent;
      } catch (e) { break; }
    }
    return { x: Math.round(x), y: Math.round(y) };
  }
"""


# 点"加载更多"翻页的 JS:在 iframe 里找文字含"加载更多"的可点元素并点击。
# 返回 {clicked, exists}:exists 表示按钮还在(还能继续翻),clicked 表示这次点到了。
LOAD_MORE_JS = r"""
(function () {
%s
  var doc = pickDoc();
  // 先滚到底,让"加载更多"按钮进入视口(有的按钮不在视口不响应点击)
  try { doc.defaultView.scrollTo(0, doc.body.scrollHeight); } catch (e) {}
  var all = doc.querySelectorAll('body *');
  var btn = null;
  for (var i = 0; i < all.length; i++) {
    var el = all[i];
    if (el.children.length > 0) continue;              // 叶子节点
    var t = (el.textContent || '').trim();
    if (t === '点击加载更多' || t === '加载更多') { btn = el; break; }
  }
  if (!btn) return JSON.stringify({ exists: false, clicked: false });
  // 点可点击祖先(按钮文字常包在 span 里,点 span 也能冒泡,但优先点按钮)
  var target = btn.closest('button, a, [class*="more"]') || btn;
  target.click();
  return JSON.stringify({ exists: true, clicked: true });
})();
""" % _JS_HELPERS


# 无筛选时"重新触发首屏 geeks.json"的 JS(实测 DOM)。
# 背景:自动搜索用独立短连接,搜完即断;首屏 geeks.json 在"建采集监听之前"就返回,
#   会漏抓。无筛选又没有"点确定"去重发请求。这里点一个【非当前选中】的排序 tab
#   (综合排序/活跃优先/匹配度优先,容器 .my-list-sort,tab 为 span.search-label,
#    选中项带 active),排序切换会让 BOSS 重新请求首屏 geeks.json,且不重建 iframe,
#   连接安全 → 首屏数据落在监听窗口内。
# 返回 {retriggered, clickedTab}。
RETRIGGER_JS = r"""
(function () {
%s
  var doc = pickDoc();
  var box = doc.querySelector('.my-list-sort');
  if (!box) return JSON.stringify({ retriggered: false, reason: 'no sort box' });
  var tabs = box.querySelectorAll('.search-label');
  var target = null;
  for (var i = 0; i < tabs.length; i++) {
    // 点第一个"未选中"的 tab(改变排序必然重发请求)
    if ((tabs[i].className || '').indexOf('active') < 0) { target = tabs[i]; break; }
  }
  if (!target) return JSON.stringify({ retriggered: false, reason: 'no inactive tab' });
  var text = (target.textContent || '').trim();
  target.click();
  return JSON.stringify({ retriggered: true, clickedTab: text });
})();
""" % _JS_HELPERS


def build_search_js(unlimited_job: bool = True) -> str:
    """生成"只返回各元素坐标"的定位 JS —— 【一个合成事件都不派发】。

    【崩溃根因,2026-07-17 三次实测锁定】任何 isTrusted=false 的合成操作,只要碰
    "会改变搜索条件"的路径,都被 BOSS 反自动化当成"脚本发起的导航"→ 销毁 page
    target 重建 → 调试 ws 被 Chrome 关闭(no close frame / WinError 10061),采到 0 人:
      · element.click() 点搜索按钮 / 点"不限职位"选项  → 崩(第1次)
      · JS 设 input.value + 派发 change 事件,在【已有结果的页面】上会触发 change
        处理器自动重搜 → 崩(第3次;初始空页面不触发,故第2次侥幸成)
    对照:真人真实鼠标点、真实键盘打,isTrusted=true,走 SPA 局部刷新,target 不销毁。
    故【输入关键词、点不限职位、点搜索全部改由 browser.py 用真实鼠标/键盘完成】,
    本 JS 退化为纯坐标定位器,绝不碰 value、绝不派发事件。

    坐标(实测):
    - 搜索框 input.search-input:供真实鼠标点它聚焦 + 三击选中旧词,再真实键盘输入。
    - "不限职位"下拉:li 收起时尺寸为 0 取不到坐标,只返回触发器 jobLabelXY,
      展开后再用 build_locate_job_js 定位 li。unlimited_job=False 时返回 null。
    - 搜索按钮 i.icon-search:位置固定,先取坐标,后续操作不改变它。
    返回 JSON:{ok, reason, wantUnlimited, inputXY:{x,y}, jobLabelXY:{x,y}|null, searchXY:{x,y}}。
    """
    want_unlimited = "true" if unlimited_job else "false"
    return r"""
(function () {
%s
  // 搜索框与"不限职位"下拉同在搜索 iframe,用 pickSearchDoc 直接按 .search-input 定位,
  // 不用 pickDoc(它靠筛选区文字,刚搜索时未渲染会误回退主文档,导致 no input)。
  var doc = pickSearchDoc();
  var wantUnlimited = %s;
  var input = doc.querySelector('.search-input');
  if (!input) return JSON.stringify({ ok: false, reason: 'no input' });
  var inputXY = topViewportCenter(input);
  // 返回"不限职位"下拉触发器坐标(供真实鼠标点开下拉);关掉不限职位时返回 null
  var jobLabelXY = null;
  if (wantUnlimited) {
    var jobBox = doc.querySelector('.search-job-list-C');
    if (jobBox) {
      var label = jobBox.querySelector('.ui-dropmenu-label');
      if (label) jobLabelXY = topViewportCenter(label);
    }
  }
  // 搜索按钮坐标(供真实鼠标点搜索)
  var btn = doc.querySelector('.icon-search');
  var searchXY = null;
  if (btn) {
    var target = btn.closest('button, a, [class*="search"]') || btn;
    searchXY = topViewportCenter(target);
  }
  return JSON.stringify({ ok: true, wantUnlimited: wantUnlimited, inputXY: inputXY,
                         jobLabelXY: jobLabelXY, searchXY: searchXY });
})();
""" % (_JS_HELPERS, want_unlimited)


def build_locate_job_js() -> str:
    """下拉展开后,定位"不限职位"选项 li 在顶层视口的坐标(供真实鼠标点选)。

    职位下拉容器 .search-job-list-C,选项 li[ka="search_select_job"]。下拉已被真实
    鼠标点开、li 已可见(有真实尺寸),这里读文字含"不限职位"那项的中心坐标返回。
    返回 JSON:{found, jobXY:{x,y}|null}。找不到 found=false(调用方跳过不点)。
    """
    return r"""
(function () {
%s
  var doc = pickSearchDoc();
  var jobBox = doc.querySelector('.search-job-list-C');
  if (!jobBox) return JSON.stringify({ found: false, reason: 'no jobBox' });
  var lis = jobBox.querySelectorAll('li[ka="search_select_job"]');
  for (var j = 0; j < lis.length; j++) {
    if ((lis[j].textContent || '').indexOf('不限职位') >= 0) {
      return JSON.stringify({ found: true, jobXY: topViewportCenter(lis[j]) });
    }
  }
  return JSON.stringify({ found: false, reason: 'no 不限职位 li' });
})();
""" % _JS_HELPERS


def build_apply_js(conditions: dict) -> str:
    """生成在页面执行的应用筛选 JS。

    步骤:进 iframe → 确保"更多筛选"面板打开 → 逐条 clickOption →
    点"确定"(.more-options-footer 里文字为"确定"的按钮)。
    返回 JSON 字符串报告:{opened, applied:[{key,text,ok}], confirmed}。
    conditions 已经过 normalize,值为字符串或字符串列表。
    """
    # 把 conditions 拍平成 [(key, rowClass, itemClass, text), ...]
    flat = []
    for key, val in conditions.items():
        spec = FILTER_GROUPS[key]
        texts = val if isinstance(val, list) else [val]
        for t in texts:
            flat.append([key, spec["row"], spec["item"], t])

    plan_json = json.dumps(flat, ensure_ascii=False)

    return r"""
(function () {
%s
  var doc = pickDoc();
  var report = { opened: false, applied: [], confirmed: false };

  // 打开"更多筛选"面板(若未打开)
  var body = doc.querySelector('.more-options-body');
  if (!body) {
    var trigger = doc.querySelector('.more-options-trigger');
    if (trigger) trigger.click();
  }
  report.opened = !!doc.querySelector('.more-options-body') || !!doc.querySelector('.more-options-trigger');

  var PLAN = %s;
  for (var i = 0; i < PLAN.length; i++) {
    var p = PLAN[i];  // [key, rowClass, itemClass, text]
    var ok = clickOption(doc, p[1], p[2], p[3]);
    report.applied.push({ key: p[0], text: p[3], ok: ok });
  }

  // 找"确定"按钮,只返回它在【顶层视口】的坐标,由调用方用真实鼠标点(同搜索按钮)。
  // 不在 JS 里 element.click:确定会触发结果重建+发 geeks.json,用不可信点击有被
  // 当整页导航销毁 target 的风险,统一走真实鼠标最稳。confirmXY=null 表示没找到确定钮。
  var confirmXY = null;
  var footer = doc.querySelector('.more-options-footer');
  if (footer) {
    var btns = footer.querySelectorAll('*');
    for (var b = 0; b < btns.length; b++) {
      if ((btns[b].textContent || '').trim() === '确定' && btns[b].children.length === 0) {
        confirmXY = topViewportCenter(btns[b]);
        break;
      }
    }
  }
  report.confirmXY = confirmXY;
  return JSON.stringify(report);
})();
""" % (_JS_HELPERS, plan_json)


# —— 详情抓取相关 JS ——
# 结果列表卡片(实测):在含 .card-inner 的结果 iframe 内,每个候选人一张 .card-inner,
#   点这张卡片会滑出右侧详情面板并触发 geek/info 接口(见截图验证)。
# 关键:结果列表 iframe 和筛选 iframe 不是同一个,这里单独用 pickListDoc 定位。
_LIST_HELPERS = r"""
  // 找含候选人卡片(.card-inner)的结果 iframe;找不到回退到主文档
  function pickListDoc() {
    var frames = document.querySelectorAll('iframe');
    for (var i = 0; i < frames.length; i++) {
      try {
        var d = frames[i].contentDocument;
        if (d && d.querySelector('.card-inner')) return d;
      } catch (e) {}
    }
    return document;
  }
  function listScroller(doc) {
    var card = doc.querySelector('.card-inner');
    var el = card ? card.parentElement : null;
    while (el && el !== doc.body) {
      try {
        var st = doc.defaultView.getComputedStyle(el);
        var oy = st.overflowY || '';
        if (el.scrollHeight > el.clientHeight + 80 &&
            (oy === 'auto' || oy === 'scroll')) return el;
      } catch (e) {}
      el = el.parentElement;
    }
    return doc.scrollingElement || doc.documentElement || doc.body;
  }
  // 虚拟列表会复用 DOM 节点，不能把“已处理”状态写在节点属性上。优先使用卡片/链接
  // 自带的稳定属性，兜底用当前完整可见文本；节点复用后内容变了，key 也会跟着变。
  function cardStableKey(card) {
    var parts = [];
    var attrs = ['data-geek-id', 'data-geekid', 'data-id', 'data-key',
                 'data-url', 'data-securityid', 'ka'];
    for (var i = 0; i < attrs.length; i++) {
      var v = card.getAttribute(attrs[i]);
      if (v) parts.push(attrs[i] + '=' + v);
    }
    var a = card.querySelector('a[href]');
    if (a) parts.push('href=' + (a.getAttribute('href') || ''));
    var text = (card.textContent || '').replace(/\s+/g, ' ').trim();
    parts.push('text=' + text.slice(0, 600));
    return parts.join('|');
  }
"""

# 数当前结果 iframe 里有多少张候选人卡片。返回 {count}。
COUNT_CARDS_JS = r"""
(function () {
%s
  var doc = pickListDoc();
  var cards = doc.querySelectorAll('.card-inner');
  return JSON.stringify({ count: cards.length });
})();
""" % _LIST_HELPERS

# 详情抓取开始前回到列表顶部，并重置“稳定卡片 key”集合。
RESET_DETAIL_SCAN_JS = r"""
(function () {
%s
  var doc = pickListDoc();
  var win = doc.defaultView;
  win.__dtSeenKeys = Object.create(null);
  win.__dtCur = null;
  win.__dtCurKey = '';
  var scroller = listScroller(doc);
  try { scroller.scrollTo({ top: 0, behavior: 'auto' }); }
  catch (e) { try { scroller.scrollTop = 0; } catch (e2) {} }
  return JSON.stringify({ reset: true, top: scroller.scrollTop || 0 });
})();
""" % _LIST_HELPERS

# 找"下一张还没处理过的"卡片。已处理集合存在 iframe window 上，按稳定内容 key 去重，
# 不在 DOM 节点写属性，因此虚拟列表复用同一个节点展示新人时不会被旧标记污染。
# 平滑滚动(behavior:smooth)模拟真人往下滑。返回 {found, name, total, seen}。
PICK_NEXT_CARD_JS = r"""
(function () {
%s
  var doc = pickListDoc();
  var win = doc.defaultView;
  var seenMap = win.__dtSeenKeys || (win.__dtSeenKeys = Object.create(null));
  var cards = doc.querySelectorAll('.card-inner');
  var seen = 0;
  for (var i = 0; i < cards.length; i++) {
    var key = cardStableKey(cards[i]);
    if (seenMap[key]) { seen++; continue; }
    var name = (cards[i].textContent || '').trim().slice(0, 16);
    try { cards[i].scrollIntoView({ behavior: 'smooth', block: 'center' }); } catch (e) {}
    win.__dtCur = cards[i];
    win.__dtCurKey = key;
    return JSON.stringify({ found: true, key: key, name: name,
                            total: cards.length, seen: seen });
  }
  return JSON.stringify({ found: false, total: cards.length, seen: seen });
})();
""" % _LIST_HELPERS

# 点击"当前卡片"(上一步 PICK 记下的那张)。分两步(先滚后点)是为了模拟真人:
# 滚到位、停顿"看一眼",再点开。返回 {ok, name}。
CLICK_CUR_CARD_JS = r"""
(function () {
%s
  var doc = pickListDoc();
  var card = null;
  try { card = doc.defaultView.__dtCur; } catch (e) {}
  if (!card) return JSON.stringify({ ok: false, reason: 'no-cur' });
  var key = cardStableKey(card);
  if (!key || key !== (doc.defaultView.__dtCurKey || ''))
    return JSON.stringify({ ok: false, reason: 'stale-cur' });
  var name = (card.textContent || '').trim().slice(0, 16);
  try { card.click(); } catch (e) { return JSON.stringify({ ok: false, reason: String(e) }); }
  var seenMap = doc.defaultView.__dtSeenKeys ||
                (doc.defaultView.__dtSeenKeys = Object.create(null));
  seenMap[key] = true;
  return JSON.stringify({ ok: true, key: key, name: name });
})();
""" % _LIST_HELPERS

# 当前卡片点开后若连续超时，可撤销一次 seen 让调用方重试；点击本身失败时从未标记。
UNSEE_CUR_CARD_JS = r"""
(function () {
%s
  var doc = pickListDoc();
  var win = doc.defaultView;
  var key = win.__dtCurKey || '';
  if (key && win.__dtSeenKeys) delete win.__dtSeenKeys[key];
  return JSON.stringify({ ok: !!key, key: key });
})();
""" % _LIST_HELPERS

# 向下滚一屏,触发底部卡片加载/进入 DOM(应对虚拟滚动:底部卡片可能还没渲染)。
# 返回滚动前后的可见卡片数,调用方据此判断"是否真的没有更多了"。
SCROLL_DOWN_JS = r"""
(function () {
%s
  var doc = pickListDoc();
  var scroller = listScroller(doc);
  var before = doc.querySelectorAll('.card-inner').length;
  var delta = Math.round((scroller.clientHeight || doc.defaultView.innerHeight || 700) * 0.85);
  try { scroller.scrollBy({ top: delta, behavior: 'smooth' }); } catch (e) {
    try { scroller.scrollTop += delta; } catch (e2) {}
  }
  return JSON.stringify({ before: before, top: scroller.scrollTop || 0 });
})();
""" % _LIST_HELPERS

# 关闭右侧详情面板。多重兜底:优先点关闭按钮(.icon-close / [class*=close]),
# 都没有则派发 ESC 键。返回 {closed, how}。
CLOSE_DETAIL_JS = r"""
(function () {
%s
  var doc = pickListDoc();
  // 详情面板的关闭按钮可能在结果 iframe,也可能在主文档,两处都找
  var docs = [doc, document];
  for (var k = 0; k < docs.length; k++) {
    var d = docs[k];
    var btn = d.querySelector('.icon-close') ||
              d.querySelector('[class*="close"]') ||
              d.querySelector('.boss-popup__close');
    if (btn) { try { btn.click(); return JSON.stringify({ closed: true, how: 'btn' }); } catch (e) {} }
  }
  // 兜底:派发 ESC 到结果 iframe 的 window
  try {
    var ev = new doc.defaultView.KeyboardEvent('keydown',
      { key: 'Escape', keyCode: 27, which: 27, bubbles: true });
    doc.dispatchEvent(ev);
    return JSON.stringify({ closed: true, how: 'esc' });
  } catch (e) {}
  return JSON.stringify({ closed: false });
})();
""" % _LIST_HELPERS


# —— 翻页(虚拟列表滚动加载版) ——
# 【为什么不用"加载更多"按钮】实测(2026-07-17 trace):BOSS 搜索结果是虚拟列表,
#   根本没有"点击加载更多"按钮,靠往下滚动触发加载下一批。旧 LOAD_MORE_JS 找不到
#   按钮直接返回 exists:false → 翻页一页都没走,只拿到首屏。
# 本 JS:把结果列表滚到当前底部,触发虚拟列表加载下一批候选人(新批次会发 geeks.json,
#   被 browser.py 的监听原生抓到)。返回滚动前卡片数 + 当前 URL(供调用方判断是否
#   还在搜索结果页,没被 BOSS 跳到 recommend 等其它页)。
SCROLL_PAGE_JS = r"""
(function () {
%s
  var doc = pickListDoc();
  var win = doc.defaultView;
  var before = doc.querySelectorAll('.card-inner').length;
  // 滚到列表底部,触发虚拟列表加载下一批(smooth 模拟真人;不支持则瞬时兜底)
  try { win.scrollTo({ top: doc.body.scrollHeight, behavior: 'smooth' }); }
  catch (e) { try { win.scrollTo(0, doc.body.scrollHeight); } catch (e2) {} }
  var url = '';
  try { url = win.location.href; } catch (e) {}
  return JSON.stringify({ before: before, url: url });
})();
""" % _LIST_HELPERS


# 说明:旧的 build_click_card_js(按 index 点)已废弃。
# 详情抓取改用 window 内的稳定内容 key 集合，不给 DOM 节点打标；节点复用后 key 随内容
# 改变，新候选不会继承旧人的 seen 状态。底部不够用 SCROLL_DOWN_JS 往下滚加载。
