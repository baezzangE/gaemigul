#!/usr/bin/env bash
set -euo pipefail

if [[ $# != 1 ]]; then
  echo "사용법: bash tools/deploy_node.sh <Pi IP 또는 호스트명>"
  exit 1
fi
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
ssh_target="zzang@$1"
ssh "$ssh_target" 'mkdir -p ~/bezzangi/collector'
cd "$ROOT/raspberrypi"
tar cf - main.py usb_serial.py pir.py dht11.py sender.py \
  config.yaml bezzangi-collector.service requirements.txt | \
  ssh "$ssh_target" 'cd ~/bezzangi/collector && tar xf -'

ssh -t "$ssh_target" '
  set -e
  cd ~/bezzangi/collector
  ~/bezzangi-venv/bin/python -m py_compile main.py usb_serial.py pir.py dht11.py sender.py
  ~/bezzangi-venv/bin/python -c "import main; main.load_config(main.Path(\"config.yaml\"))"
  sudo cp bezzangi-collector.service /etc/systemd/system/
  sudo systemctl daemon-reload
  sudo systemctl enable bezzangi-collector >/dev/null 2>&1
  sudo systemctl restart bezzangi-collector
  sleep 8
  systemctl is-active bezzangi-collector
  journalctl -u bezzangi-collector -n 5 --no-pager
'
