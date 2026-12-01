#!/usr/bin/env bash
# 파일: tools/collect_from_devices.sh
# 파이·판다에만 있던 파일을 레포로 모은다 (처음 한 번, 또는 장치에서 직접 고친 뒤).
#   사용법: bash tools/collect_from_devices.sh   (레포 어디서 실행해도 됨)
#   - 파이1: 아두이노 펌웨어 sensor_node.ino, config.h → firmware/
#   - 파이2: config.h → firmware/configs/pi-node-02.h
#   - 판다:  db.py, requirements.txt, bezzangi-api.service → server/
#            DB 구조(테이블·프로시저·이벤트) + devices 표 내용 → server/sql/schema.sql
#   비밀번호를 여러 번 묻는다 (파이1·파이2·판다 각각, 판다는 sudo 비밀번호도 한 번)
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PI1=zzang@192.168.0.3
PI2=zzang@192.168.0.4
PANDA=zzang@192.168.0.95

mkdir -p "$ROOT/firmware/sensor_node" "$ROOT/firmware/configs" "$ROOT/server/sql"

echo "== 파이1: 펌웨어"
ssh "$PI1" 'cd ~/bezzangi/firmware/sensor_node && tar cf - sensor_node.ino config.h' | tar xf - -C "$ROOT/firmware/sensor_node"
cp "$ROOT/firmware/sensor_node/config.h" "$ROOT/firmware/configs/pi-node-01.h"

echo "== 파이2: config.h"
ssh "$PI2" 'cat ~/bezzangi/firmware/sensor_node/config.h' > "$ROOT/firmware/configs/pi-node-02.h"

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
ls -l "$ROOT/firmware/sensor_node" "$ROOT/firmware/configs" "$ROOT/server" "$ROOT/server/sql"
