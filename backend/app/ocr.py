"""简历 PDF 文字提取(主后端侧)。

云端后端【只做文本层提取】(pdfplumber,读电子版嵌入文字,100%准确、几乎不吃内存)。
图像 OCR(扫描件/图片简历)已从云端拆走:PaddleOCR 太吃内存,4G 云机扛不住,
改由本地 OCR 节点(高配)轮询领任务识别后回传(架构同采集节点)。本地节点未接入前,
扫描件文本层为空 → 识别结果为空 → status=failed,属预期,待本地节点补齐。

保留 _merge_texts:将来本地节点回传的 OCR 文本要与文本层逐行合并去重,仍用得上。
"""


def _extract_text_layer(pdf_path: str) -> str:
    """用 pdfplumber 提取文本层(电子版 PDF 嵌入的文字)。失败或为空返回空串。"""
    import pdfplumber
    parts: list[str] = []
    with pdfplumber.open(pdf_path) as pdf:
        for page in pdf.pages:
            t = page.extract_text() or ""
            if t.strip():
                parts.append(t)
    return "\n".join(parts).strip()


def _merge_texts(*texts: str) -> str:
    """逐行合并多份文本,去空白后判重,保持顺序。补齐各自漏识别的行,不整段重复。"""
    seen = set()
    out: list[str] = []
    for text in texts:
        for line in (text or "").splitlines():
            key = "".join(line.split())
            if not key or key in seen:
                continue
            seen.add(key)
            out.append(line.strip())
    return "\n".join(out).strip()


def extract_pdf_text(pdf_path: str) -> dict:
    """对外主入口:云端只做文本层提取(电子版简历嵌入文字,pdfplumber 无损读取)。

    返回 {"layer": 文本层, "rapid": "", "paddle": "", "merged": 文本层, "flag": ...}。
    - 电子版 PDF:文本层有字 → merged 直接用它,准确率 100%,不吃内存。
    - 扫描件/图片简历:文本层为空 → merged 为空,上层记 status=failed;
      图像 OCR 交由本地 OCR 节点补(见模块 docstring),此处不再本进程跑 PaddleOCR。
    """
    try:
        layer = _extract_text_layer(pdf_path)
    except Exception:
        layer = ""

    # 文本层为空多半是扫描件:给个质量提示,提示上层/人工这份需要 OCR 节点补
    flag = "" if layer else "无文本层(疑似扫描件),待 OCR 节点识别"
    return {
        "layer": layer,
        "rapid": "",
        "paddle": "",
        "merged": layer,
        "flag": flag,
    }
