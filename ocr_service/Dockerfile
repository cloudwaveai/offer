FROM python:3.12-slim

ENV TZ=Asia/Shanghai \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    # PaddleOCR 3.x 底层是 PaddleX,模型缓存只认 PADDLE_PDX_CACHE_HOME(默认 ~/.paddlex)。
    # 必须指到挂了 volume 的 /models,否则模型下到 /root/.paddlex 不进卷,每次重启重下。
    PADDLE_PDX_CACHE_HOME=/models

WORKDIR /app

# apt 换清华 debian 镜像源,装 OCR/图像处理常见系统库(libgl 等给 opencv/paddle 用)
RUN sed -i 's@deb.debian.org@mirrors.tuna.tsinghua.edu.cn@g; s@security.debian.org@mirrors.tuna.tsinghua.edu.cn@g' \
        /etc/apt/sources.list.d/debian.sources 2>/dev/null; \
    apt-get update && apt-get install -y --no-install-recommends \
        libgl1 libglib2.0-0 libgomp1 \
    && rm -rf /var/lib/apt/lists/*

# 依赖单独一层(利用缓存)。pip 走清华镜像
COPY ocr_service/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt \
    -i https://pypi.tuna.tsinghua.edu.cn/simple

COPY ocr_service/ ./ocr_service/

# 模型缓存挂 volume:PaddleOCR 首次下模型到此,重建容器不重下
VOLUME ["/models"]

EXPOSE 8100
# 只内网监听;并发由 OCR_CONCURRENCY 控制(默认2)
CMD ["uvicorn", "ocr_service.server:app", "--host", "0.0.0.0", "--port", "8100"]
