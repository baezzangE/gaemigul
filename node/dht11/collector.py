# 파일: ~/bezzangi/collector/collector.py
"""
배짱이 파이4(pi-node-04) 수집기 v2 - DHT11 온습도, 파이 GPIO 직결 (커널 dht11 오버레이)

v2 변경 (명세 v2)
- 파이 디스크에 센서 데이터를 저장하지 않음 (jsonl·업로더 없음)
  측정한 줄은 RAM 큐 → 판다 API로 바로 보냄 (sender.py, 파이1~3과 같은 코드)
  판다·네트워크가 끊기면 최대 24시간치 RAM 보관 후 순서대로 재전송
- 보내는 필드: device_id, seq, measured_at(밀리초), temperature, humidity
- seq: 수집기가 시작할 때 0부터 1씩 증가 (파일이 없으니 이어받지 않음)

동작
- interval_sec(10초)마다 1회 측정. 주기는 monotonic 시계 기준이라 밀리지 않음
  (align_to_wall_clock: 처음에 벽시계 10초 경계에 맞춰 시작하고, 조금씩 어긋나면 보정)
- 시작할 때 예열 읽기 1회 (값은 버림): DHT11은 '직전 요청 때 측정해 둔 값'을 보내므로
  오래 쉬었거나 막 켜진 뒤의 첫 값은 틀림 (v2에서 추가)
- 읽기 실패(EIO, 타임아웃 등) -> 같은 주기 안에서 retry_interval_sec 간격으로 재시도
  끝내 실패하면 temperature/humidity = null + 로그 "dht:"
- 범위 검사: 벗어난 값만 null + 로그 "range:"
- NTP 동기화 전에는 측정/전송하지 않음 (require_time_sync)
- 센서 오류가 나도 죽지 않고 계속 동작
실행: ~/bezzangi-venv/bin/python ~/bezzangi/collector/collector.py --config ~/bezzangi/collector/config.yaml
"""

import argparse
import errno
import glob
import json
import logging
import os
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import yaml

from sender import SENDER_DEFAULTS, Sender

KST = ZoneInfo("Asia/Seoul")
IIO_NAME_GLOB = "/sys/bus/iio/devices/iio:device*/name"
WARMUP_MAX_ATTEMPTS = 3  # 예열 읽기: 한 번 성공할 때까지 최대 3번

DEFAULTS = {
    "device_id": None,
    "sensor": {
        "iio_name_prefix": "dht11",
        "gpio_pin": 4,
        "retry_interval_sec": 2.1,
        "read_deadline_margin_sec": 1.5,
    },
    "collector": {
        "interval_sec": 10,
        "require_time_sync": True,
        "align_to_wall_clock": True,
        "summary_every_sec": 600,
    },
    "ranges": {
        "temperature": [-10, 60],
        "humidity": [0, 100],
    },
    "upload": dict(SENDER_DEFAULTS, api_url=None, env_file="~/bezzangi/collector/.env"),
}

log = logging.getLogger("collector")
stop_event = threading.Event()


# ---------------------------------------------------------------- 설정
def load_config(path):
    with open(path, encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}
    cfg = {}
    for key, default in DEFAULTS.items():
        if isinstance(default, dict):
            merged = dict(default)
            merged.update(raw.get(key) or {})
            cfg[key] = merged
        else:
            cfg[key] = raw.get(key, default)
    if not cfg["device_id"]:
        raise SystemExit("config.yaml 에 device_id 가 없습니다")
    if not cfg["upload"]["api_url"]:
        raise SystemExit("config.yaml 의 upload.api_url 이 없습니다")
    cfg["upload"]["env_file"] = os.path.expanduser(cfg["upload"]["env_file"])
    return cfg


# ---------------------------------------------------------------- 시간
def time_synced():
    """NTP 동기화 여부 (systemd-timesyncd)"""
    if os.path.exists("/run/systemd/timesync/synchronized"):
        return True
    try:
        out = subprocess.run(
            ["timedatectl", "show", "-p", "NTPSynchronized", "--value"],
            capture_output=True, text=True, timeout=5,
        )
        return out.stdout.strip() == "yes"
    except (OSError, subprocess.SubprocessError):
        return False


# ---------------------------------------------------------------- 센서
def describe_error(e):
    if isinstance(e, OSError) and e.errno is not None:
        return f"{errno.errorcode.get(e.errno, e.errno)}: {e.strerror}"
    return f"{type(e).__name__}: {e}"


def read_milli(path):
    """커널 값(1/1000 단위 정수) -> 실수. 예: 23000 -> 23.0"""
    with open(path) as f:
        return int(f.read().strip()) / 1000.0


class DHT11:
    def __init__(self, name_prefix):
        self.name_prefix = name_prefix
        self.dev_dir = None

    def _find(self):
        for name_file in sorted(glob.glob(IIO_NAME_GLOB)):
            try:
                with open(name_file) as f:
                    name = f.read().strip()
            except OSError:
                continue
            if name.startswith(self.name_prefix):
                return os.path.dirname(name_file)
        return None

    def read_once(self):
        """(온도, 습도) 반환. 실패하면 OSError/ValueError"""
        if self.dev_dir is None or not os.path.isdir(self.dev_dir):
            self.dev_dir = self._find()
            if self.dev_dir is None:
                raise FileNotFoundError(
                    f"'{self.name_prefix}' IIO 장치 없음 (config.txt 의 dtoverlay=dht11 확인)")
            log.info("sensor: 장치 사용 %s", self.dev_dir)
        # 커널이 한 번 측정한 값을 2초간 기억하므로 온도 -> 습도를 바로 읽으면 같은 측정값
        temp = read_milli(os.path.join(self.dev_dir, "in_temp_input"))
        hum = read_milli(os.path.join(self.dev_dir, "in_humidityrelative_input"))
        return temp, hum


def warmup(sensor, retry_interval):
    """예열: 한 번 읽어서 센서에 남아 있던 옛 값을 버리고, 새 측정을 시킴.
    성공하든 실패하든 retry_interval 만큼 쉬어서 커널 2초 캐시가 지나가게 함.
    중간에 종료 신호를 받으면 False"""
    for attempt in range(1, WARMUP_MAX_ATTEMPTS + 1):
        try:
            temp, hum = sensor.read_once()
            log.info("sensor: 예열 읽기 버림 (%.1f C, %.1f %%) - 남아 있던 옛 값", temp, hum)
            return not stop_event.wait(retry_interval)
        except (OSError, ValueError) as e:
            log.info("sensor: 예열 읽기 %d/%d 실패 (%s)", attempt, WARMUP_MAX_ATTEMPTS, describe_error(e))
            if stop_event.wait(retry_interval):
                return False
    log.warning("sensor: 예열 읽기 %d번 모두 실패 -> 그대로 측정 시작", WARMUP_MAX_ATTEMPTS)
    return True


def read_with_retry(sensor, retry_interval, deadline):
    """deadline(monotonic) 전까지 재시도. (온도, 습도, 시도 횟수, 마지막 오류)"""
    attempts = 0
    last_err = None
    while True:
        attempts += 1
        try:
            temp, hum = sensor.read_once()
            return temp, hum, attempts, None
        except (OSError, ValueError) as e:
            last_err = describe_error(e)
        if time.monotonic() + retry_interval >= deadline or stop_event.is_set():
            return None, None, attempts, last_err
        if stop_event.wait(retry_interval):
            return None, None, attempts, last_err


def check_range(name, value, bounds):
    if value is None:
        return None
    lo, hi = bounds
    if lo <= value <= hi:
        return round(value, 1)
    log.warning("range: %s=%s 허용 범위(%s~%s) 밖 -> null", name, value, lo, hi)
    return None


# ---------------------------------------------------------------- 메인
def handle_signal(signum, _frame):
    log.info("종료 신호(%s) 받음 -> 정리 후 종료", signal.Signals(signum).name)
    stop_event.set()


def main():
    parser = argparse.ArgumentParser(description="배짱이 파이4 DHT11 수집기 v2")
    parser.add_argument(
        "--config",
        default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.yaml"),
    )
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s", stream=sys.stdout)
    signal.signal(signal.SIGTERM, handle_signal)
    signal.signal(signal.SIGINT, handle_signal)

    cfg = load_config(args.config)
    log.info("수집기 v2 시작: device_id=%s, 주기 %.0f초, api=%s, 버퍼=%s시간",
             cfg["device_id"], float(cfg["collector"]["interval_sec"]),
             cfg["upload"]["api_url"], cfg["upload"]["buffer_hours"])

    sender = Sender(cfg["upload"])
    sender.start()
    try:
        run(cfg, sender)
    finally:
        sender.shutdown(wait_sec=5)
        log.info("수집기 종료")


def run(cfg, sender):
    device_id = cfg["device_id"]
    scfg, ccfg, ranges = cfg["sensor"], cfg["collector"], cfg["ranges"]
    interval = float(ccfg["interval_sec"])
    retry_interval = float(scfg["retry_interval_sec"])
    seq = 0

    sensor = DHT11(scfg["iio_name_prefix"])

    # 1) NTP 동기화 대기 (RTC 가 없어서 동기화 전 시간은 틀릴 수 있음)
    if ccfg["require_time_sync"]:
        last_wait_log = None
        while not stop_event.is_set() and not time_synced():
            now_m = time.monotonic()
            if last_wait_log is None or now_m - last_wait_log >= 60:
                log.info("time: NTP 동기화 대기 중 (전송 안 함)")
                last_wait_log = now_m
            stop_event.wait(2)
        if stop_event.is_set():
            return
        log.info("time: NTP 동기화 확인 -> 측정 시작")

    # 2) 예열 읽기 (값은 버림)
    if not warmup(sensor, retry_interval):
        return

    # 3) 첫 주기를 10초 경계에 맞춤 (예열 뒤라서 커널 캐시 2초는 이미 지남)
    if ccfg["align_to_wall_clock"]:
        if stop_event.wait(interval - (time.time() % interval)):
            return
    next_tick = time.monotonic()

    stats = {"rows": 0, "dht_fail": 0, "retry_ok": 0}
    last_summary = time.monotonic()
    last_measured = None
    last_line = None
    first_sent = False

    while not stop_event.is_set():
        tick = next_tick
        wall = time.time()
        measured_dt = datetime.fromtimestamp(wall, tz=KST)

        if last_measured is not None and measured_dt <= last_measured:
            log.warning("time: 시계가 뒤로 감 (%s <= %s) -> 이번 측정 건너뜀",
                        measured_dt.isoformat(), last_measured.isoformat())
        else:
            deadline = tick + interval - float(scfg["read_deadline_margin_sec"])
            temp, hum, attempts, err = read_with_retry(sensor, retry_interval, deadline)
            if err is not None:
                stats["dht_fail"] += 1
                log.warning("dht: %d회 시도 모두 실패 (%s) -> null 저장", attempts, err)
            elif attempts > 1:
                stats["retry_ok"] += 1

            record = {
                "device_id": device_id,
                "seq": seq,
                "measured_at": measured_dt.isoformat(timespec="milliseconds"),
                "temperature": check_range("temperature", temp, ranges["temperature"]),
                "humidity": check_range("humidity", hum, ranges["humidity"]),
            }
            sender.put(record)
            seq += 1
            last_measured = measured_dt
            stats["rows"] += 1
            last_line = json.dumps(record, ensure_ascii=False, separators=(",", ":"))
            if not first_sent:
                log.info("첫 줄: %s", last_line)
                first_sent = True

        # 요약 로그
        if time.monotonic() - last_summary >= float(ccfg["summary_every_sec"]):
            log.info("summary: 최근 %.0f분 측정 %d줄, dht 실패 %d회, 재시도 후 성공 %d회, 마지막 줄 %s",
                     (time.monotonic() - last_summary) / 60, stats["rows"], stats["dht_fail"],
                     stats["retry_ok"], last_line)
            stats = {"rows": 0, "dht_fail": 0, "retry_ok": 0}
            last_summary = time.monotonic()

        # 다음 주기 계산
        next_tick += interval
        if ccfg["align_to_wall_clock"]:
            # 벽시계 10초 경계에서 어긋난 만큼 조금씩 보정
            phase = wall % interval
            drift = phase if phase < interval / 2 else phase - interval
            if abs(drift) > 0.05:
                next_tick -= drift
        now_m = time.monotonic()
        if now_m > next_tick:  # 시스템이 멈췄다 깨어나는 등으로 밀렸으면 건너뜀
            missed = int((now_m - next_tick) // interval) + 1
            next_tick += missed * interval
            log.warning("loop: 주기가 밀려 %d회 건너뜀", missed)
        stop_event.wait(max(0.0, next_tick - time.monotonic()))

    log.info("측정 종료: 마지막 seq=%d", seq - 1)


if __name__ == "__main__":
    main()
