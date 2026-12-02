"""简历文件名 → 姓名 → 人员匹配。

姓名解析走 AI(整批文件名一次交给 DeepSeek,返回等长姓名数组),AI 不可用时回退
到正则版 guess_name_from_filename。文件名常混职位/括号编号/薪资/地点/年限等噪声
(如"【产品运营(A51518)】井女士+2年.pdf"),正则容易把职位当姓名,AI 更准。

拿到姓名后 match_persons 做匹配:
- 姓名走真名盲索引精确查——重名会一次命中多个,便于当场发现问题;
- 再拿库里人员真名/花名反向在原始文件名里找子串,作稳健兜底。
匹配结果分三档:0 个(none)、1 个(one)、多个(many,通常同名)。
"""
import json
import re

from sqlalchemy.orm import Session

from . import crypto
from .config import settings
from .models import Person

# 文件名里常见的与姓名无关的噪声词,抠姓名前先去掉(小写比较)
_NOISE_WORDS = [
    "简历", "求职", "应聘", "招聘", "个人", "最新", "更新", "定稿", "版",
    "resume", "cv", "的简历", "岗位", "职位",
]

# 中文姓名一般 2-4 字(含少数复姓/少数民族更长,放宽到 5)
_CN_NAME_RE = re.compile(r"[一-龥]{2,5}")


def guess_name_from_filename(filename: str) -> str:
    """从文件名抠出最可能的中文姓名。抠不到返回空串。

    思路:去扩展名 → 去噪声词 → 去英文/数字/符号 → 取第一段 2-5 字中文当姓名。
    取"第一段"是因为姓名多在文件名开头(张三-xxx),噪声词已提前清掉。
    """
    if not filename:
        return ""
    # 去掉扩展名
    name = re.sub(r"\.[a-zA-Z0-9]+$", "", filename).strip()
    # 去噪声词(不分大小写)
    low = name
    for w in _NOISE_WORDS:
        low = re.sub(re.escape(w), " ", low, flags=re.IGNORECASE)
    # 提取所有中文片段,取第一个 2-5 字的当姓名
    for seg in _CN_NAME_RE.findall(low):
        # 剥掉残留的结构助词"的"(如"王五的"→"王五";噪声词"简历"被去掉后可能留下"的")
        seg = seg.strip("的")
        if len(seg) >= 2:
            return seg
    return ""


# AI 单次请求最多处理的文件名数量:太多会拉长单请求耗时、也易让模型串行漏项,
# 分批既控制单请求规模,又便于单批失败只回退那一批。
_AI_BATCH_SIZE = 10


def guess_names_ai(filenames: list[str]) -> list[str]:
    """整批文件名交给 AI,解析出各自的姓名。返回与输入等长的姓名数组。

    每批最多 _AI_BATCH_SIZE 个,分批调用。任何异常(未配 key/网络/格式)都回退到
    正则版——单批失败只回退那一批,保证调用方永远拿到等长结果,不会整体卡死。
    """
    if not filenames:
        return []
    # 没配 key 直接走正则,不白发请求
    if not settings.deepseek_api_key:
        return [guess_name_from_filename(fn or "") for fn in filenames]

    out: list[str] = []
    for i in range(0, len(filenames), _AI_BATCH_SIZE):
        batch = filenames[i:i + _AI_BATCH_SIZE]
        try:
            out.extend(_guess_names_ai_call(batch))
        except Exception:
            # 单批 AI 不可用时,只把这一批逐个回退正则,不牵连其它批
            out.extend(guess_name_from_filename(fn or "") for fn in batch)
    return out


# —— AI 从文件名抠姓名的提示词 ——
# 要点:文件名混杂【职位】、括号编号、薪资、地点、年限,只要中文人名(2-4 字),
# 抠不出留空串。输出定长数组,靠下标和输入对齐。
_NAME_SYS = (
    "你是简历文件名解析助手。用户给你一个 JSON 数组,每个元素是一份简历的文件名。"
    "文件名里常混有职位名、括号里的编号、薪资(如11-20K)、城市、工作年限(如2年)、"
    "称谓(女士/先生)等噪声。请你逐个判断其中的求职者中文姓名(一般 2-4 个汉字)。\n"
    "规则:\n"
    "1. 只输出 JSON,格式为 {\"names\": [...]},names 数组长度必须和输入数组完全一致,一一对应。\n"
    "2. 能看出完整姓名(姓+名)就输出完整姓名,如\"张三先生\"→\"张三\"。\n"
    "3. 有些文件名只有姓氏+称谓、看不到名字(如\"马小姐\"\"井女士\"\"王先生\"),这很常见、"
    "不是真实全名也没关系,照常把它【原样识别出来】,如\"马小姐\"就输出\"马小姐\"、\"井女士\"输出\"井女士\","
    "后续系统匹配不上真名会自动交人工处理。不要因为它不是完整全名就输出空。\n"
    "4. 【】()里通常是职位/城市/编号,绝不是姓名(如\"广告中台产品经理\"整段都不是人名),不要当姓名取。\n"
    "5. 确实一点姓名线索都没有(整个文件名全是职位/城市/编号)才输出空字符串\"\","
    "不要编造、不要拿职位/城市/岗位顶替。"
)


def _guess_names_ai_call(filenames: list[str]) -> list[str]:
    """真正调 DeepSeek。失败抛异常由 guess_names_ai 兜底。"""
    from .ai_client import generate_json
    names = generate_json(_NAME_SYS, json.dumps(filenames, ensure_ascii=False),
                          max_tokens=4096, timeout=60, scene='resume_names').get("names", [])
    # 长度对不齐时按下标补齐/截断,并对每个值兜底成 str
    out = []
    for i in range(len(filenames)):
        v = names[i] if i < len(names) else ""
        out.append((v or "").strip() if isinstance(v, str) else "")
    return out


def match_persons(db: Session, filename: str, guess_name: str) -> list[int]:
    """匹配:【只拿 AI 抠出的姓名 guess_name,跟飞书真名做精确等值】。别的一律不做。

    ★ 唯一规则:AI 名字 == 飞书真名,精确匹配。匹配不上 → 空 → 人工。★
      不做花名匹配、不做文件名子串搜索、不做任何模糊/兜底。
      (子串匹配曾把花名"中台"命中"广告中台产品经理",绑错人;花名/兜底同样会误绑。)

    真名在库里是密文,精确等值靠盲索引:对 guess_name 算盲索引,查 real_name_bidx 相等
    的人(排除禁用人员)。像"马小姐""井女士"这种没有完整名字的,盲索引查不到 → 人工。
    guess_name 为空(AI 没抠出)时直接返回空,绝不猜测。
    """
    gname = (guess_name or "").strip()
    if not gname:
        return []   # AI 没抠出姓名,不猜,交人工

    # AI 名字算盲索引,与飞书真名精确等值查(排除禁用人员)。这是唯一匹配途径。
    bidx = crypto.blind_index(gname)
    rows = db.query(Person.id).filter(
        Person.real_name_bidx == bidx, Person.disabled == 0).all()
    return sorted({pid for (pid,) in rows})


def match_status(candidate_ids: list[int]) -> str:
    """按候选数量给匹配状态:0→none,1→one,多个→many。"""
    n = len(candidate_ids)
    if n == 0:
        return "none"
    if n == 1:
        return "one"
    return "many"


