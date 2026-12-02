"""本地 OCR 服务启动入口(独立进程,端口固定 8085)。

这个服务【剥离】出来单独跑,不打进采集节点 exe——采集节点只是 HTTP 调它(端口写死 8085)。
所以采集节点包很轻(不背 paddleocr/pymupdf 重依赖),OCR 重依赖只装在跑本服务的这台机器上。

首次运行前(仅一次)装依赖:
  pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple

启动:
  python run_ocr.py
或双击同目录的 start_ocr.bat。

启动后采集节点(config.toml 里 [ocr] service_url = http://127.0.0.1:8085)即可调用。
模型缓存:PaddleOCR 首次会下模型;若之前 docker 跑过、想复用已下模型,把
PADDLE_PDX_CACHE_HOME 指到原缓存目录即可(默认下到用户目录 ~/.paddlex)。
"""
import os
import sys

# 端口固定 8085(与采集节点 config 默认、config.toml.example 一致,别改)
OCR_PORT = 8085

if __name__ == "__main__":
    # 允许 python run_ocr.py 直接跑:把本文件所在目录的父级加进 path,
    # 好让 uvicorn 能 import 到 ocr_service.server
    here = os.path.dirname(os.path.abspath(__file__))
    parent = os.path.dirname(here)
    if parent not in sys.path:
        sys.path.insert(0, parent)

    import uvicorn
    # 单 worker:模型是进程内单例、推理靠锁串行,多 worker 会各自加载模型吃满内存
    uvicorn.run("ocr_service.server:app", host="127.0.0.1", port=OCR_PORT,
                workers=1, log_level="info")
