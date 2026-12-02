"""Bounded PDF validation and storage reads, without OCR or text extraction."""
from io import BytesIO
from pathlib import Path

import pdfplumber
from pdfminer.pdfpage import PDFPage

MAX_PDF_BYTES = 20 * 1024 * 1024
MAX_PDF_PAGES = 100


def validate_pdf(content: bytes) -> bytes:
    if not content or len(content) > MAX_PDF_BYTES:
        raise ValueError('PDF 不能为空且不能超过 20 MiB')
    if not content.startswith(b'%PDF-'):
        raise ValueError('文件不是有效 PDF')
    try:
        with pdfplumber.open(BytesIO(content)) as document:
            encrypted = bool(document.doc.encryption)
            count = 0
            for count, _page in enumerate(PDFPage.create_pages(document.doc), 1):
                if count > MAX_PDF_PAGES:
                    break
    except Exception as error:
        raise ValueError('PDF 无法读取或已加密') from error
    if encrypted:
        raise ValueError('不支持加密 PDF，请先解密')
    if not 1 <= count <= MAX_PDF_PAGES:
        raise ValueError('PDF 必须为 1 至 100 页')
    return content


def read_resume_pdf(directory, filename) -> bytes:
    root = Path(directory).resolve()
    path = (root / filename).resolve()
    if not filename or path.parent != root or path.suffix.lower() != '.pdf':
        raise ValueError('简历 PDF 路径无效')
    try:
        with path.open('rb') as stream:
            content = stream.read(MAX_PDF_BYTES + 1)
    except OSError as error:
        raise ValueError('简历 PDF 不存在或无法读取，请重新上传') from error
    return validate_pdf(content)
