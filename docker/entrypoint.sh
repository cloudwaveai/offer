#!/bin/sh
set -e

# 数据库连接信息(默认连宿主机 MySQL)
DB_HOST="${DB_HOST:-host.docker.internal}"
DB_PORT="${DB_PORT:-3306}"
export DB_HOST DB_PORT

# ===== 等待 MySQL 就绪(最多 60s)=====
echo "[entrypoint] 等待 MySQL $DB_HOST:$DB_PORT 就绪..."
i=0
while ! python -c "import socket; s=socket.socket(); s.settimeout(2); s.connect(('$DB_HOST', $DB_PORT)); s.close()" 2>/dev/null; do
  i=$((i + 1))
  if [ "$i" -ge 30 ]; then
    echo "[entrypoint] 等待 MySQL 超时(60s),仍尝试启动(建库建表在应用启动时重试)"
    break
  fi
  sleep 2
done
[ "$i" -lt 30 ] && echo "[entrypoint] MySQL 已就绪"

# 建库/建表由应用 startup 自动完成(init_db),此处不重复
echo "[entrypoint] 启动后端: $@"
exec "$@"
