"""Pi 한 대에서 USB, PIR, DHT11을 수집해 하나의 전송 큐에 넣는다."""

import argparse
import logging
import signal
import subprocess
import threading
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path

import yaml

import dht11
import pir
import usb_serial
from sender import SENDER_DEFAULTS, Sender


def load_config(path):
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    upload = {**SENDER_DEFAULTS, **raw["upload"]}
    upload["env_file"] = str(Path(upload["env_file"]).expanduser())
    usb = usb_serial.load_config(raw["arduino"])
    motion = pir.load_config(raw["pir"])
    climate = dht11.load_config(raw["dht11"])
    ids = [*usb["device_ids"].values(), motion["device_id"], climate["device_id"]]
    if any(not isinstance(value, str) or not value.strip() for value in ids) or len(set(ids)) != 4:
        raise ValueError("센서별 device_id는 서로 다른 문자열이어야 합니다")
    if not upload.get("api_url"):
        raise ValueError("upload.api_url이 필요합니다")
    workers = [(usb_serial, usb), (pir, motion), (dht11, climate)]
    require_time_sync = raw.get("require_time_sync", True)
    if not isinstance(require_time_sync, bool):
        raise ValueError("require_time_sync는 true 또는 false여야 합니다")
    return upload, workers, require_time_sync


def time_synced():
    if Path("/run/systemd/timesync/synchronized").exists():
        return True
    try:
        result = subprocess.run(
            ["timedatectl", "show", "-p", "NTPSynchronized", "--value"],
            capture_output=True, text=True, timeout=5,
        )
        return result.stdout.strip() == "yes"
    except (OSError, subprocess.SubprocessError):
        return False


def wait_for_clock(stop):
    if time_synced():
        return
    logging.info("NTP 동기화 대기 중")
    while not stop.wait(2):
        if time_synced():
            logging.info("NTP 동기화 확인")
            return


def run(workers, sender, stop):
    sender.start()
    try:
        with ThreadPoolExecutor(max_workers=len(workers)) as pool:
            try:
                tasks = [
                    pool.submit(module.run, cfg, sender, stop)
                    for module, cfg in workers
                ]
                done, _ = wait(tasks, return_when=FIRST_COMPLETED)
                for task in done:
                    task.result()
                if not stop.is_set():
                    raise RuntimeError("수집 루프가 예기치 않게 종료됐습니다")
            finally:
                stop.set()
    finally:
        sender.shutdown(wait_sec=5)


def main():
    parser = argparse.ArgumentParser(description="Raspberry Pi 통합 센서 수집기")
    parser.add_argument("--config", type=Path, default=Path(__file__).with_name("config.yaml"))
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(threadName)s %(message)s")
    upload, workers, require_time_sync = load_config(args.config)
    stop = threading.Event()

    def shutdown(signum, frame):
        stop.set()

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    if require_time_sync:
        wait_for_clock(stop)
    if not stop.is_set():
        run(workers, Sender(upload), stop)


if __name__ == "__main__":
    main()
