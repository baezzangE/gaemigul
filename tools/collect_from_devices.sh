#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PI="zzang@${1:?Pi IP 또는 호스트명 필요}"
PANDA=zzang@192.168.0.95
mkdir -p "$ROOT/firmware/sensor_node" "$ROOT/server/sql"
ssh "$PI" 'cd ~/bezzangi/firmware/sensor_node && tar cf - sensor_node.ino config.h' | tar xf - -C "$ROOT/firmware/sensor_node"

echo "== 판다: DB 구조 덤프 (sudo 비밀번호)"
ssh -t "$PANDA" '
  set -e
  { sudo mysqldump --no-data --skip-dump-date --routines --events bezzangi | sed -E "s/ AUTO_INCREMENT=[0-9]+//"
    sudo mysqldump --no-create-info --skip-dump-date --skip-extended-insert bezzangi devices
  } > ~/Team_IoT/server/schema.sql
  wc -l ~/Team_IoT/server/schema.sql
'

echo "== 판다: 서버 파일"
ssh "$PANDA" 'cd ~/Team_IoT/server && tar cf - db.py requirements.txt bezzangi-api.service schema.sql' | tar xf - -C "$ROOT/server"
mv "$ROOT/server/schema.sql" "$ROOT/server/sql/schema.sql"

echo "== 완료. 모은 파일:"
ls -l "$ROOT/firmware/sensor_node" "$ROOT/server" "$ROOT/server/sql"
