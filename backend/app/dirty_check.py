"""疑似脏数据判定:采集入库时判断候选人是否与搜索词相关。

做减法思路:不规定搜索词"必须出现在哪个字段",而是排除掉结构上【绝不可能】含搜索词的
枚举字段(姓名/性别/年龄/学历/薪资/城市/活跃度/各种ID/搜索词本身/原始JSON),
把【剩下的所有正文字段】拼成一大段去找搜索词。找不到 → 判疑似脏数据(suspect_dirty=1)。

为什么排除 raw_json:里面通常带了 keyword 本身,算进去会永远"匹配上",判定就失效了。

匹配用【绝对匹配】:搜索词必须作为完整子串整体出现,不拆片段。
  例:搜"半糖去冰",正文里只有"半糖""去冰"分开出现不算,必须连着"半糖去冰"才算相关。
  只做大小写归一 + 去空白,除此之外一字不差。
"""
import re

# 参与匹配的正文字段(其余字段一律不看)。列在这里 = "可能体现搜索词相关性"的内容。
# expect_position 期望职位 / company 当前公司·职位 / match_tags 匹配标签 /
# advantage 个人优势 / major 专业 / school 学校 / detail_json 详情(工作/项目/教育/自我描述)
_MATCH_FIELDS = [
    "expect_position", "company", "match_tags",
    "advantage", "major", "school", "detail_json",
]


def _normalize(s: str) -> str:
    """归一化:转小写、去所有空白。子串比较前两边都过一遍,消除大小写/空格差异。"""
    if not s:
        return ""
    return re.sub(r"\s+", "", str(s)).lower()


def is_suspect_dirty(item: dict, keyword: str) -> bool:
    """判断一条候选人数据是否与搜索词无关(疑似脏数据)。

    item: 候选人字段 dict(upsert 入库前的那份)。keyword: 本次采集的搜索关键词。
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
