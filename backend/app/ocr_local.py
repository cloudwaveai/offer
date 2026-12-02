"""本地进程内 OCR:PyMuPDF 渲染 PDF → PaddleOCR 识别。

供本地开发用(OCR_SERVICE_URL 为空时)。逻辑与独立 ocr_service 一致:只用 PaddleOCR。

依赖(pip 装,见 ocr_service/requirements.txt 同款):
  pymupdf pillow numpy paddleocr paddlepaddle
引擎懒加载单例。
"""
import threading

_paddle = None
_lock = threading.Lock()  # 模型多线程不安全,推理串行


def _get_paddle():
    global _paddle
    if _paddle is None:
        from paddleocr import PaddleOCR
        # PaddleOCR 3.x:关掉文档方向/去扭曲/文本行方向,只做检测+识别(轻量)。
        # enable_mkldnn=False 关键:新版 paddle CPU 上 mkldnn 会崩(onednn 指令不兼容)。
        _paddle = PaddleOCR(
            lang="ch",
            use_doc_orientation_classify=False,
            use_doc_unwarping=False,
            use_textline_orientation=False,
            enable_mkldnn=False,
        )
    return _paddle


def _render_pages(pdf_path: str):
    """PyMuPDF 把每页渲染成 numpy RGB 图(2x 放大提清晰度)。"""
    import io
    import fitz  # PyMuPDF
    import numpy as np
    from PIL import Image

    imgs = []
    doc = fitz.open(pdf_path)
    try:
        for page in doc:
            pix = page.get_pixmap(matrix=fitz.Matrix(2, 2))
            img = Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGB")
            imgs.append(np.array(img))
    finally:
        doc.close()
    return imgs


def _run_paddle(imgs) -> str:
    ocr = _get_paddle()
    parts: list[str] = []
    for arr in imgs:
        # PaddleOCR 3.x:predict 返回 [dict],文字在 dict['rec_texts'](按行)
        result = ocr.predict(arr)
        for r in result or []:
            for t in (r.get("rec_texts") if hasattr(r, "get") else None) or []:
                if t:
                    parts.append(t)
    return "\n".join(parts).strip()


def ocr_pdf(pdf_path: str) -> dict:
    """跑 PaddleOCR。返回 {"rapid":"", "paddle":str, "flag":""}。
    本地路径不做限页/缩放,故 flag 恒空(质量标记只在独立 ocr 服务侧产生)。"""
    imgs = _render_pages(pdf_path)
    if not imgs:
        return {"rapid": "", "paddle": "", "flag": ""}
    with _lock:
        try:
            paddle = _run_paddle(imgs)
        except Exception:
            paddle = ""
    return {"rapid": "", "paddle": paddle, "flag": ""}
