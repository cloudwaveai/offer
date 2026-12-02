#!/usr/bin/env bash
# 服务器端部署脚本:加载镜像 -> 重启容器 -> 清理旧镜像
# 使用: bash docker/deploy.sh [镜像tar文件]
# 默认: offer-app-latest.tar
#
# 固化"docker load 后必须清理旧镜像"的纪律——反复 load 不清理会撑爆系统盘。
# 云端只有 backend+web 两个业务容器(图像 OCR 已拆到本地节点),本脚本管这两个。
set -e

TAR="${1:-offer-app-latest.tar}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

if [ ! -f "$TAR" ]; then
  echo "[deploy] 找不到镜像文件: $TAR"
  exit 1
fi

if [ ! -f .env ]; then
  echo "[deploy] 缺少 .env(含 SECRET_KEY/FIELD_ENC_KEY/INGEST_KEY 等),请放到项目根目录"
  exit 1
fi

echo "[deploy] 部署前磁盘占用:"
df -h / | tail -1

echo "[deploy] 加载镜像 $TAR ..."
docker load -i "$TAR"

echo "[deploy] 重启业务容器(backend + web)..."
# --no-deps:只动 backend+web(compose 里也只剩这两个服务了)。
docker compose up -d --no-deps backend web

echo "[deploy] 清理悬空旧镜像(防止磁盘被撑满)..."
docker image prune -f

echo "[deploy] 部署后磁盘占用:"
df -h / | tail -1

echo "[deploy] 容器状态:"
docker ps --filter "name=offer-" --format "table {{.Names}}\t{{.Status}}"

echo
echo "[deploy] 完成。查看启动日志:"
echo "  docker logs --tail 30 offer-backend"
echo "  docker logs --tail 30 offer-web"
