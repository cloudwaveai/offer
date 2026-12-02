"""疑似脏数据判定(节点侧副本,与 backend/app/dirty_check.py 保持一致)。

为什么节点侧要有一份:新采集逻辑是"边采边判脏"——够数/超脏比例就停,判断必须在
节点采集循环里实时做,不能等推到后端才判。这份是后端版本的纯函数副本,逻辑一字不差,
两边同时改要同步(改动少、无外部依赖,复制成本低)。

做减法思路:不规定搜索词"必须出现在哪个字段",而是排除掉结构上【绝不可能】含搜索词的
枚举字段,把【剩下的所有正文字段】拼成一大段去找搜索词。找不到 → 判疑似脏数据。

匹配用【绝对匹配】:搜索词必须作为完整子串整体出现,不拆片段。
  例:搜"半糖去冰",正文里只有"半糖""去冰"分开出现不算,必须连着"半糖去冰"才算相关。
  只做大小写归一 + 去空白,除此之外一字不差。
"""
import re

# 参与匹配的正文字段(其余字段一律不看)。列在这里 = "可能体现搜索词相关性"的内容。
# expect_position 期望职位 / company 当前公司·职位 / match_tags 匹配标签 /
# advantage 个人优势 / major 专业 / school 学校 / detail_json 详情(工作/项目/教育/自我描述)
# 注意:节点侧列表阶段 detail_json 通常还没有(详情后采),判脏主要靠列表字段;
# 这与"脏数据不入库、不进详情"的取舍一致——列表就对不上的直接丢,不浪费详情点击。
_MATCH_FIELDS = [
    "expect_position", "company", "match_tags",
    "advantage", "major", "school", "detail_json",
]


def _normalize(s) -> str:
    """归一化:转小写、去所有空白。子串比较前两边都过一遍,消除大小写/空格差异。"""
    if not s:
        return ""
    return re.sub(r"\s+", "", str(s)).lower()


def is_suspect_dirty(item: dict, keyword: str) -> bool:
    """判断一条候选人数据是否与搜索词无关(疑似脏数据)。

    item: 候选人字段 dict。keyword: 本次采集的搜索关键词。
    返回 True=疑似脏数据(正文里找不到搜索词整体)。keyword 为空时不判(返回 False)。
    绝对匹配:归一化后搜索词必须作为完整子串出现,不拆片段。
    """
    kw = _normalize(keyword)
    if not kw:
        return False   # 没有搜索词无从判定,一律不标脏
    # 拼接所有参与匹配的正文字段
    blob = _normalize("".join(str(item.get(f, "") or "") for f in _MATCH_FIELDS))
    if not blob:
        return True    # 正文一片空白,又有搜索词 → 显然对不上,判脏
    # 搜索词整体命中即相关,否则疑似脏数据
    return kw not in blob
