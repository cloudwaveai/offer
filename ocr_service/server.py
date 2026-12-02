"""独立 OCR 服务(CPU)。给简历 PDF 做文字提取:文本层 + PaddleOCR 双跑合并。

部署形态(本期改动):这个服务现在跑在【本地高配机】上,由本地采集节点当桥梁调用——
云端把 OCR 任务派给采集节点,节点下载 PDF、POST 给本服务、拿结果回传云端。
本机 32G/16核,双引擎全开无压力,不再需要云端那套限页/降并发/防 OOM 的憋屈配置。

两路一起跑、合并去重(用户实测文本层单抽样本少效果差,这次和 PaddleOCR 一起上):
- 文本层(pdfplumber):电子版 PDF 嵌入文字,无损、快;扫描件抽不到就空。
- PaddleOCR:图像识别,扫描件/图片简历的主力,电子版也补漏。
- 两路按行合并去重(_merge_texts),各补各的漏,merged 供搜索/归纳用。

引擎懒加载单例 + 线程锁串行推理(模型多线程并发不安全)。Semaphore 限并发。
PDF 只在内存/临时,不落盘持久化。
"""
import asyncio
import logging
import os
import threading
from contextlib import asynccontextmanager

from fastapi import FastAPI, UploadFile, File, HTTPException

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger("ocr_service")

# 并发上限:默认2(留核给系统)。真正推理被 _infer_lock 串行化。
_CONC = max(1, min(4, int(os.getenv("OCR_CONCURRENCY", "2"))))
_sem = asyncio.Semaphore(_CONC)
_infer_lock = threading.Lock()

# 单条上传字节上限,防超大 PDF 打爆内存(默认 30MB)
_MAX_BYTES = max(1, int(os.getenv("OCR_MAX_MB", "30"))) * 1024 * 1024

# 只用 PaddleOCR 一个引擎。
_paddle = None   # PaddleOCR 单例


@asynccontextmanager
async def lifespan(app: FastAPI):
    # 只用 PaddleOCR,预热它,首个请求不必等初始化
    try:
        _get_paddle()
        logger.info("PaddleOCR 预热完成")
    except Exception as e:
        logger.warning("PaddleOCR 不可用: %s", e)
    logger.info("OCR 服务就绪 (并发=%d)", _CONC)
    yield


app = FastAPI(title="offer-ocr", lifespan=lifespan)

# CORS 全放行:本服务只在本地监听(采集节点服务器到服务器调用其实不经过 CORS),
# 但放开后将来若改浏览器直调也不用再动;本地服务不暴露公网,放行风险可忽略。
from fastapi.middleware.cors import CORSMiddleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


# —— 引擎懒加载 ——

def _get_paddle():
    """PaddleOCR 3.x:中文识别强,但重,首次会下载模型。"""
    global _paddle
    if _paddle is None:
        from paddleocr import PaddleOCR
        # 关掉文档方向/去扭曲/文本行方向;enable_mkldnn=False 防新版 paddle CPU 崩溃
        _paddle = PaddleOCR(
            lang="ch",
            use_doc_orientation_classify=False,
            use_doc_unwarping=False,
            use_textline_orientation=False,
            enable_mkldnn=False,
        )
    return _paddle


# —— 文本层(电子版 PDF 嵌入文字,pdfplumber 无损读取)——

def _extract_text_layer(pdf_bytes: bytes) -> str:
    """pdfplumber 抽文本层。扫描件/图片 PDF 抽不到,返回空串。失败也返回空,不抛。"""
    import io
    try:
        import pdfplumber
        parts: list[str] = []
        with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
            for page in pdf.pages:
                t = page.extract_text() or ""
                if t.strip():
                    parts.append(t)
        return "\n".join(parts).strip()
    except Exception as e:
        logger.warning("文本层提取失败: %s", e)
        return ""


def _merge_texts(*texts: str) -> str:
    """逐行合并多份文本,去空白后判重,保持顺序。补齐各自漏的行,不整段重复。"""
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


# —— PDF → 图 ——

def _render_pages(pdf_bytes: bytes):
    """用 PyMuPDF 把 PDF 每页渲染成 numpy RGB 图。

    关键防崩:PaddleOCR 在 CPU 上吃内存,一份多页/大尺寸简历放大渲染后内存瞬时暴涨,
    进程被 OOM kill(Python try/except 接不住,容器随即被 restart 重启、重新预热)。
    所以这里:①限最多渲染 OCR_MAX_PAGES 页;②按目标宽度算缩放,单页像素封顶,不再无脑 2x。
    """
    import io
    import fitz  # PyMuPDF
    import numpy as np
    from PIL import Image

    max_pages = max(1, int(os.getenv("OCR_MAX_PAGES", "10")))
    target_w = max(800, int(os.getenv("OCR_TARGET_WIDTH", "1600")))

    imgs = []
    flags: list[str] = []   # 识别质量提示:被截断/被缩小,供上层标记人工复核
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    try:
        total = doc.page_count
        # 超过页数上限:后面的页没渲染,识别必然不全,必须标出来
        if total > max_pages:
            flags.append(f"简历共{total}页,只识别了前{max_pages}页")
        scaled_down = False
        for i, page in enumerate(doc):
            if i >= max_pages:
                break
            # 按目标宽度算缩放,封顶 2x:窄页放大提清晰度,大页缩小防内存爆
            scale = min(2.0, target_w / max(1.0, page.rect.width))
            if scale < 1.0:
                scaled_down = True   # 页面被缩小了,清晰度可能不够
            pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale))
            img = Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGB")
            imgs.append(np.array(img))
        if scaled_down:
            flags.append("页面过大已缩小,文字可能不清")
    finally:
        doc.close()
    return imgs, flags


# —— 单引擎识别(结果结构不同,分别解析)——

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


def _ocr_sync(pdf_bytes: bytes) -> dict:
    """同步识别:文本层 + PaddleOCR 双跑,按行合并去重。串行化推理(模型多线程不安全)。

    返回 {text/merged, layer, paddle, rapid(空), engines, status, flag}。
    - layer:文本层(已废弃——pdfplumber 对多数 PDF 提取碎片化,产出垃圾,见下面注释)。
    - paddle:图像识别。merged:直接用 paddle 结果(不再合并文本层)。
    - status:paddle 有字即 ok;空才 failed。
    - flag:识别质量提示(截断/缩放),供上层标记人工复核。
    """
    # 文本层已废弃:pdfplumber 提取 PDF 嵌入文字时,对大量简历排版会把字符坐标
    # 信息打散成孤立的碎片式输出(如 "m m R R Y Y nf nf C C"),合并后反而污染
    # PaddleOCR 的正常结果。2026-07-15 实测确认一坨,不再跑文本层。
    layer = ""

    # 图像 OCR:渲染每页 → PaddleOCR。串行推理。
    imgs, flags = _render_pages(pdf_bytes)
    paddle = ""
    if imgs:
        with _infer_lock:
            try:
                paddle = _run_paddle(imgs)
            except Exception as e:
                # 打完整栈,方便定位是模型问题还是数据问题
                logger.exception("PaddleOCR 识别失败(%d 页): %s", len(imgs), e)

    # 只用 PaddleOCR 结果,不再合并文本层(文本层是垃圾)
    merged = paddle

    flag = ";".join(flags)
    status = "ok" if merged else "failed"
    used = []
    if layer:
        used.append("layer")
    if paddle:
        used.append("paddle")
    logger.info("OCR 完成:文本层 %d 字 + Paddle %d 字 → 合并 %d 字%s",
                len(layer), len(paddle), len(merged),
                f" [{flag}]" if flag else "")
    return {"text": merged, "merged": merged, "layer": layer,
            "paddle": paddle, "rapid": "", "engines": used,
            "status": status, "flag": flag}


@app.get("/health")
async def health():
    return {"ok": True, "concurrency": _CONC}


@app.post("/ocr")
async def ocr(file: UploadFile = File(...)):
    """收 PDF,返回 {text, engine, status}。Semaphore 控并发,满则排队。"""
    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="空文件")
    if len(data) > _MAX_BYTES:
        raise HTTPException(status_code=413, detail="文件过大")
    async with _sem:
        # CPU 密集,丢线程池,不堵事件循环
        result = await asyncio.to_thread(_ocr_sync, data)
    return {"ok": True, **result}
