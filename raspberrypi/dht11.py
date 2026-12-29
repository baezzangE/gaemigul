"""커널 IIO 인터페이스에서 DHT11 온습도를 읽고 실패하면 재시도한다."""

import errno
import glob
import json
import logging
import os
import time
from datetime import datetime
from zoneinfo import ZoneInfo


KST = ZoneInfo("Asia/Seoul")
IIO_NAME_GLOB = "/sys/bus/iio/devices/iio:device*/name"
WARMUP_MAX_ATTEMPTS = 3  # 예열 읽기: 한 번 성공할 때까지 최대 3번

DEFAULTS = {
    "device_id": None,
    "sensor": {
        "iio_name_prefix": "dht11",
        "retry_interval_sec": 2.1,
        "read_deadline_margin_sec": 1.5,
    },
    "collector": {
        "interval_sec": 10,
        "align_to_wall_clock": True,
        "summary_every_sec": 600,
    },
    "ranges": {
        "temperature": [-10, 60],
        "humidity": [0, 100],
    },
}

log = logging.getLogger(__name__)


def load_config(raw):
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
    return cfg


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


def warmup(sensor, retry_interval, stop):
    """예열: 한 번 읽어서 센서에 남아 있던 옛 값을 버리고, 새 측정을 시킴.
    성공하든 실패하든 retry_interval 만큼 쉬어서 커널 2초 캐시가 지나가게 함.
    중간에 종료 신호를 받으면 False"""
    for attempt in range(1, WARMUP_MAX_ATTEMPTS + 1):
        try:
            temp, hum = sensor.read_once()
            log.info("sensor: 예열 읽기 버림 (%.1f C, %.1f %%) - 남아 있던 옛 값", temp, hum)
            return not stop.wait(retry_interval)
        except (OSError, ValueError) as e:
            log.info("sensor: 예열 읽기 %d/%d 실패 (%s)", attempt, WARMUP_MAX_ATTEMPTS, describe_error(e))
            if stop.wait(retry_interval):
                return False
    log.warning("sensor: 예열 읽기 %d번 모두 실패 -> 그대로 측정 시작", WARMUP_MAX_ATTEMPTS)
    return True


def read_with_retry(sensor, retry_interval, deadline, stop):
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
        if time.monotonic() + retry_interval >= deadline or stop.is_set():
            return None, None, attempts, last_err
        if stop.wait(retry_interval):
            return None, None, attempts, last_err


def check_range(name, value, bounds):
    if value is None:
        return None
    lo, hi = bounds
    if lo <= value <= hi:
        return round(value, 1)
    log.warning("range: %s=%s 허용 범위(%s~%s) 밖 -> null", name, value, lo, hi)
    return None


def run(cfg, sender, stop):
    device_id = cfg["device_id"]
    scfg, ccfg, ranges = cfg["sensor"], cfg["collector"], cfg["ranges"]
    interval = float(ccfg["interval_sec"])
    retry_interval = float(scfg["retry_interval_sec"])
    seq = 0

    sensor = DHT11(scfg["iio_name_prefix"])

    # 예열 읽기 (값은 버림)
    if not warmup(sensor, retry_interval, stop):
        return

    # 첫 주기를 10초 경계에 맞춤 (예열 뒤라서 커널 캐시 2초는 이미 지남)
    if ccfg["align_to_wall_clock"]:
        if stop.wait(interval - (time.time() % interval)):
            return
    next_tick = time.monotonic()

    stats = {"rows": 0, "dht_fail": 0, "retry_ok": 0}
    last_summary = time.monotonic()
    last_measured = None
    last_line = None
    first_sent = False

    while not stop.is_set():
        tick = next_tick
        wall = time.time()
        measured_dt = datetime.fromtimestamp(wall, tz=KST)

        if last_measured is not None and measured_dt <= last_measured:
            log.warning("time: 시계가 뒤로 감 (%s <= %s) -> 이번 측정 건너뜀",
                        measured_dt.isoformat(), last_measured.isoformat())
        else:
            deadline = tick + interval - float(scfg["read_deadline_margin_sec"])
            temp, hum, attempts, err = read_with_retry(sensor, retry_interval, deadline, stop)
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
        stop.wait(max(0.0, next_tick - time.monotonic()))

    log.info("측정 종료: 마지막 seq=%d", seq - 1)
