#!/usr/bin/env bash
# 单独构建 OCR 镜像(offer-ocr)并导出 tar。
# 注:图像 OCR 已从云端拆除,此镜像现供【本地 OCR 节点】用(本地高配机跑,识别后回传云端)。
# OCR 依赖重(paddleocr+pymupdf+模型),但代码极少变 → 单独打,平时不用动。
# 构建上下文 = 仓库根(Dockerfile 里 COPY ocr_service/)。
# 使用: bash docker/build-ocr.sh [tag]   默认 latest
set -e

TAG="${1:-latest}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

IMAGE="offer-ocr:${TAG}"

echo "[build-ocr] 构建 OCR 镜像 $IMAGE(paddleocr,较大较慢)..."
docker build -t "$IMAGE" -f ocr_service/Dockerfile .

OUT="offer-ocr-${TAG}.tar"
echo "[build-ocr] 导出镜像到 $OUT ..."
docker save -o "$OUT" "$IMAGE"

SIZE=$(du -h "$OUT" | awk '{print $1}')
echo "[build-ocr] 完成: $OUT ($SIZE)"
echo
echo "上传服务器后:"
echo "  docker load -i $OUT"
echo "  docker compose up -d ocr   # 仅起/更新 ocr 服务"
echo "注:首次识别扫描件时 PaddleOCR 会下模型到 ocr-models 卷,需联网+耐心。"
