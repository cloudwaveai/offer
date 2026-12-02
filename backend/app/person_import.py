"""人员批量导入:Excel 模板生成 + 上传解析。

四个字段:花名(必填)、真实姓名(必填)、手机(选填)、邮箱(选填)。
解析只做"读表 + 逐行校验",不碰数据库;查重/入库在 main.py 接口里做
(那里有 db 会话)。这样本模块纯函数、好测。
"""
import io

from openpyxl import Workbook, load_workbook

# 表头顺序即列顺序;导入时按这个顺序认列(不认列名位置,避免用户改表头名出错)
COLUMNS = ["花名", "真实姓名", "手机", "邮箱"]
# 内部字段名,和 PersonCreate 对齐
FIELDS = ["name", "real_name", "mobile", "email"]
MAX_ROWS = 500  # 单次导入行数上限,防超大文件拖垮解析


def build_template() -> bytes:
    """生成只含表头 + 一行示例的 xlsx 模板,返回字节流。"""
    wb = Workbook()
    ws = wb.active
    ws.title = "人员导入"
    ws.append(COLUMNS)
    # 一行示例,提示格式(花名/真名必填,手机邮箱可空)
    ws.append(["张三丰", "张君宝", "13800138000", "zhang@example.com"])
    # 列宽调宽点,好看
    for i, w in enumerate([16, 16, 20, 26], start=1):
        ws.column_dimensions[chr(64 + i)].width = w
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _cell_str(v) -> str:
    """单元格值转干净字符串:None->空,数字手机号去掉 .0 尾巴。"""
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        return str(int(v))  # 手机号被 Excel 存成 float 时还原成整数串
    return str(v).strip()


def parse_rows(data: bytes) -> list[dict]:
    """解析上传的 xlsx,返回每行 {name, real_name, mobile, email}(已 strip)。

    只读第一个 sheet,跳过表头行。空行(四列全空)跳过。超过 MAX_ROWS 截断。
    解析失败(非 xlsx/损坏)抛 ValueError,上层转成 400。
    """
    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as e:
        raise ValueError(f"无法解析 Excel 文件:{e}")
    ws = wb.active
    rows: list[dict] = []
    for idx, row in enumerate(ws.iter_rows(values_only=True)):
        if idx == 0:
            continue  # 表头
        if not row:
            continue
        # 按列位置取前 4 列(不足补空)
        vals = [_cell_str(row[i]) if i < len(row) else "" for i in range(4)]
        if not any(vals):
            continue  # 整行空,跳过
        rows.append(dict(zip(FIELDS, vals)))
        if len(rows) >= MAX_ROWS:
            break
    return rows
