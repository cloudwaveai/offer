FROM python:3.12-slim

# 时区 + 不缓冲日志(docker logs 实时可见)
ENV TZ=Asia/Shanghai \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

# 先装依赖(利用层缓存)。构建上下文 = 仓库根,requirements 在 backend/ 下
COPY backend/requirements.txt ./backend/requirements.txt
RUN pip install --no-cache-dir -r backend/requirements.txt \
    -i https://pypi.tuna.tsinghua.edu.cn/simple

COPY backend/ ./backend/
# 采集节点源码:供网页"下载采集节点"接口现打包成 zip(见 app/collector_pack.py)
COPY collector/ ./collector/

# 启动脚本:校验必填项 + 等 MySQL 就绪
COPY docker/entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

WORKDIR /app/backend
EXPOSE 8000

# 单 worker:限流/去重等护栏是进程内状态,多进程会失效(同 news 后端约定)
ENTRYPOINT ["/entrypoint.sh"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*"]
