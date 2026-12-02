"""实体匹配：确认内容确实提及目标公司，过滤同名干扰。"""


def match_company(text: str, term: str, aliases: list[str]) -> bool:
    """文本是否命中关键词或其别名。

    雏形为字面包含匹配；后续可升级为分词+消歧。
    """
    if not text:
        return False
    candidates = [term] + (aliases or [])
    for c in candidates:
        c = c.strip()
        if c and c in text:
            return True
    return False
