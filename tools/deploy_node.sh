#!/usr/bin/env bash
# 파일: tools/deploy_node.sh
# 맥(또는 같은 공유기의 컴퓨터)에서 파이 한 대에 수집기를 배포하고 재시작한다.
#   사용법: bash tools/deploy_node.sh <1|2|3|4>
#   - 레포의 node/ 파일을 파이 ~/bezzangi/collector/ 에 복사 (config는 config.yaml 로 이름 바꿈)
#   - 문법 확인 → 서비스 파일 설치 → 재시작 → 상태·최근 로그 출력
#   - .env(API 키)는 건드리지 않음
#   비밀번호를 두 번 묻는다 (scp 한 번, ssh 한 번). ssh-copy-id zzang@<IP> 로 키를 등록하면 묻지 않음
set -euo pipefail

N="${1:-}"
case "$N" in
  1) IP=192.168.0.3; KIND=serial ;;
  2) IP=192.168.0.4; KIND=serial ;;
  3) IP=192.168.0.5; KIND=pir ;;
  4) IP=192.168.0.6; KIND=dht11 ;;
  *) echo "사용법: bash tools/deploy_node.sh <1|2|3|4>"; exit 1 ;;
esac

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT

cp "$ROOT/node/$KIND/collector.py"           "$STAGE/collector.py"
cp "$ROOT/node/sender.py"                    "$STAGE/sender.py"
cp "$ROOT/node/config/pi-node-0$N.yaml"      "$STAGE/config.yaml"
cp "$ROOT/node/bezzangi-collector.service"   "$STAGE/bezzangi-collector.service"

echo "== pi-node-0$N ($IP) 에 복사 ($KIND)"
ssh_target="zzang@$IP"
scp "$STAGE"/collector.py "$STAGE"/sender.py "$STAGE"/config.yaml "$STAGE"/bezzangi-collector.service \
    "$ssh_target:bezzangi/collector/"

echo "== 문법 확인 · 서비스 설치 · 재시작"
ssh -t "$ssh_target" '
  set -e
  cd ~/bezzangi/collector
  ~/bezzangi-venv/bin/python -m py_compile collector.py sender.py
  sudo cp bezzangi-collector.service /etc/systemd/system/
  sudo systemctl daemon-reload
  sudo systemctl enable bezzangi-collector >/dev/null 2>&1
  sudo systemctl restart bezzangi-collector
  sleep 8
  systemctl is-active bezzangi-collector
  journalctl -u bezzangi-collector -n 5 --no-pager
'
