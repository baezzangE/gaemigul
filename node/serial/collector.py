#!/usr/bin/env python3
# 파일: ~/bezzangi/collector/collector.py
"""
배짱이 센서 수집기 v2 (아두이노 시리얼 노드용: pi-node-01, pi-node-02)
전송은 공용 모듈 sender.py (파이 4대 공통)

아두이노가 USB 시리얼로 보내는 JSON 한 줄을 읽어서
값을 검사하고, 이 노드의 센서 필드만 골라 판다 API로 바로 보낸다.

  아두이노 입력: {"seq":3,"temperature":null,"humidity":null,"illuminance":null,"noise":88,"motion":null,"err":[]}
  판다로 보냄:   {"device_id":"pi-node-01","seq":3,"measured_at":"2026-12-01T19:40:05.123+09:00","noise":88}

v2 변경 (명세 v2)
- 파이 디스크에 센서 데이터를 저장하지 않음 (jsonl 없음, 업로더 서비스 없음)
- 보내기 전까지는 RAM 큐에 보관. 판다·네트워크가 끊기면 최대 buffer_hours(기본 24)시간치를
  모아 두었다가 복구되면 오래된 것부터 순서대로 보냄. 그보다 오래된 것은 버림
  (나이는 monotonic 시계로 계산 → 끊긴 동안 시스템 시간이 틀어져도 영향 없음)
  ※ RAM이라 파이가 재부팅·전원 차단되면 아직 못 보낸 데이터는 사라짐
- measured_at은 밀리초까지
- config의 sensors에 적힌 필드만 보냄. 센서 읽기 실패는 필드를 빼지 않고 null로 보냄

그대로 유지
- 깨진 줄은 버리고 로그, 범위 밖 값은 null로 바꾸고 로그
- USB가 빠졌다 다시 꽂혀도 자동 재연결
- NTP 동기화 전 데이터는 보내지 않음 (require_time_sync: true)

전송 응답 처리
- 201        : 큐에서 제거
- 400 / 422  : 한 줄씩 다시 보내서 거부된 줄만 버리고 로그.
               연속 reject_limit줄이 거부되면 서버 문제로 보고 버리지 않은 채 60초 후 재시도
- 401 / 403  : 5분마다 재시도. 재시도할 때마다 .env를 다시 읽음 (키를 고치면 재시작 불필요)
- 그 밖(5xx, 타임아웃, 연결 실패) : 1초 → 2초 → … 최대 max_retry_sec(기본 10)초 간격으로 재시도

로그: 표준출력 → journalctl. 평소에는 60초마다 요약 한 줄만 남김
사용법: ~/bezzangi-venv/bin/python collector.py --config config.yaml
"""

import argparse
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

import serial
import yaml

from sender import SENDER_DEFAULTS, Sender

KST = ZoneInfo("Asia/Seoul")
log = logging.getLogger("collector")

ALL_SENSORS = ("temperature", "humidity", "illuminance", "noise", "motion", "alcohol")


# ---------------------------------------------------------------- 설정

def load_config(path):
    with open(path, encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}
    for key in ("device_id", "serial_port", "sensors", "api_url", "env_file"):
        if not cfg.get(key):
            raise SystemExit(f"config.yaml에 '{key}' 값이 없습니다: {path}")
    bad = [s for s in cfg["sensors"] if s not in ALL_SENSORS]
    if bad:
        raise SystemExit(f"config.yaml sensors에 모르는 이름: {bad} (가능: {ALL_SENSORS})")
    cfg.setdefault("baudrate", 9600)
    cfg.setdefault("require_time_sync", True)
    cfg.setdefault("read_timeout_sec", 30)
    cfg.setdefault("reconnect_interval_sec", 5)
    for k, v in SENDER_DEFAULTS.items():
        cfg.setdefault(k, v)
    cfg["env_file"] = os.path.expanduser(cfg["env_file"])
    return cfg


# ---------------------------------------------------------------- 값 검사

def _is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def check_float(name, v, lo, hi):
    if v is None:
        return None
    if _is_number(v) and lo <= v <= hi:
        return round(float(v), 1)
    log.warning("범위 밖/형식 오류 → null: %s=%r", name, v)
    return None


def check_adc(name, v):
    if v is None:
        return None
    if _is_number(v) and float(v).is_integer() and 0 <= v <= 1023:
        return int(v)
    log.warning("범위 밖/형식 오류 → null: %s=%r", name, v)
    return None


def check_motion(v):
    if v is None:
        return None
    if _is_number(v) and v in (0, 1):
        return bool(v)
    log.warning("범위 밖/형식 오류 → null: motion=%r", v)
    return None


def check_seq(v):
    if v is None:
        return None
    if isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 4294967295:
        return v
    log.warning("형식 오류 → null: seq=%r", v)
    return None


CHECKERS = {
    "temperature": lambda v: check_float("temperature", v, -10, 60),
    "humidity": lambda v: check_float("humidity", v, 0, 100),
    "illuminance": lambda v: check_adc("illuminance", v),
    "noise": lambda v: check_adc("noise", v),
    "motion": check_motion,
    "alcohol": lambda v: None,  # 후순위 센서
}


def build_record(device_id, sensors, obj, measured_at):
    """아두이노 JSON → 판다로 보낼 한 줄. 이 노드 센서 필드만 넣음 (읽기 실패는 null)"""
    errs = obj.get("err")
    if errs:
        log.warning("센서 읽기 실패 보고: seq=%s err=%s", obj.get("seq"), errs)
    rec = {
        "device_id": device_id,
        "seq": check_seq(obj.get("seq")),
        "measured_at": measured_at.isoformat(timespec="milliseconds"),
    }
    for s in sensors:
        rec[s] = CHECKERS[s](obj.get(s))
    return rec


# ---------------------------------------------------------------- 시간 동기화

class TimeSyncChecker:
    """NTP 동기화가 한 번 확인되면 그 뒤로는 다시 확인하지 않음"""

    def __init__(self, required):
        self.synced = not required
        self.last_check = None

    def ok(self):
        if self.synced:
            return True
        now = time.monotonic()
        if self.last_check is None or now - self.last_check >= 10:
            self.last_check = now
            try:
                out = subprocess.run(
                    ["timedatectl", "show", "-p", "NTPSynchronized", "--value"],
                    capture_output=True, text=True, timeout=5,
                ).stdout.strip()
                if out == "yes":
                    self.synced = True
                    log.info("NTP 시간 동기화 확인됨 → 전송 시작")
            except Exception as e:
                log.warning("시간 동기화 확인 실패: %s", e)
        return self.synced


# ---------------------------------------------------------------- 메인 루프 (시리얼 읽기)

def run(cfg, sender, stop):
    tsync = TimeSyncChecker(cfg["require_time_sync"])
    port = cfg["serial_port"]
    retry = cfg["reconnect_interval_sec"]
    ser = None
    open_fail_logged = False
    first = True

    while not stop.is_set():
        # 1) 시리얼 연결 (끊겨 있으면 retry초마다 재시도)
        if ser is None:
            try:
                ser = serial.Serial(port, cfg["baudrate"], timeout=cfg["read_timeout_sec"])
                log.info("시리얼 연결됨: %s", port)
                open_fail_logged = False
            except (serial.SerialException, OSError) as e:
                if not open_fail_logged:
                    log.warning("시리얼 연결 실패, %s초마다 재시도: %s", retry, e)
                    open_fail_logged = True
                stop.wait(retry)
                continue

        # 2) 한 줄 읽기
        try:
            raw = ser.readline()
        except (serial.SerialException, OSError) as e:
            log.warning("시리얼 끊김(USB 빠짐 등): %s", e)
            try:
                ser.close()
            except Exception:
                pass
            ser = None
            stop.wait(retry)
            continue

        if not raw:
            log.warning("%s초 동안 데이터 없음", cfg["read_timeout_sec"])
            continue

        measured_at = datetime.now(KST)

        # 3) 디코딩·파싱 (깨진 줄은 버림)
        try:
            line = raw.decode("ascii").strip()
        except UnicodeDecodeError:
            log.warning("깨진 줄 버림(문자 오류): %r", raw[:120])
            continue
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            log.warning("깨진 줄 버림(JSON 오류): %r", line[:120])
            continue
        if not isinstance(obj, dict):
            log.warning("깨진 줄 버림(객체 아님): %r", line[:120])
            continue

        # 4) 시간 동기화 확인
        if not tsync.ok():
            log.warning("NTP 미동기화 → 보내지 않음: %s", line)
            continue

        # 5) 변환 → RAM 큐
        record = build_record(cfg["device_id"], cfg["sensors"], obj, measured_at)
        sender.put(record)
        if first:
            log.info("첫 줄: %s", json.dumps(record, ensure_ascii=False))
            first = False

    if ser is not None:
        try:
            ser.close()
        except Exception:
            pass


def main():
    default_cfg = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.yaml")
    ap = argparse.ArgumentParser(description="배짱이 센서 수집기 v2")
    ap.add_argument("--config", default=default_cfg, help="config.yaml 경로")
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s", stream=sys.stdout)
    cfg = load_config(args.config)
    log.info("수집기 v2 시작: device_id=%s sensors=%s port=%s api=%s 버퍼=%s시간",
             cfg["device_id"], cfg["sensors"], cfg["serial_port"], cfg["api_url"], cfg["buffer_hours"])

    stop = threading.Event()

    def _on_signal(signum, frame):
        log.info("종료 신호 받음 (%s)", signal.Signals(signum).name)
        stop.set()

    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)

    sender = Sender(cfg)
    sender.start()
    try:
        run(cfg, sender, stop)
    finally:
        sender.shutdown(wait_sec=5)
        log.info("수집기 종료")


if __name__ == "__main__":
    main()
