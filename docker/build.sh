#!/usr/bin/env bash
# 构建业务镜像(backend + web)并导出 tar。OCR 镜像单独用 build-ocr.sh 打。
# 构建上下文 = 仓库根(backend/Dockerfile 里 COPY backend/、docker/)。
# 使用: bash docker/build.sh [tag]   默认 latest
set -e

TAG="${1:-latest}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

echo "[build] 构建后端镜像 offer-backend:$TAG ..."
docker build -t "offer-backend:${TAG}" -f backend/Dockerfile .

echo "[build] 构建前端镜像 offer-web:$TAG ..."
# 前端构建上下文 = frontend/(Dockerfile 里 COPY . 与 nginx.conf 都在该目录)
docker build -t "offer-web:${TAG}" -f frontend/Dockerfile frontend

OUT="offer-app-${TAG}.tar"
echo "[build] 导出镜像到 $OUT ..."
docker save -o "$OUT" "offer-backend:${TAG}" "offer-web:${TAG}"

SIZE=$(du -h "$OUT" | awk '{print $1}')
echo "[build] 完成: $OUT ($SIZE)"
echo
echo "上传服务器后:"
echo "  docker load -i $OUT"
echo "  docker compose up -d backend web"
