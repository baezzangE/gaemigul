#!/usr/bin/env python3
# 파일: ~/bezzangi/collector/collector.py
"""
배짱이 센서 수집기 v2 — PIR GPIO 버전 (pi-node-03, SEMTLE-PI3)

PIR 모듈 신호를 라즈베리파이 GPIO로 직접 읽어서 interval_sec(1초)마다 한 줄을 만들고
판다 API로 바로 보낸다 (전송은 sender.py, 파이1·2와 같은 코드).

  판다로 보냄: {"device_id":"pi-node-03","seq":12,"measured_at":"2026-12-01T20:30:01.000+09:00","motion":true}

v2 변경 (명세 v2)
- 파이 디스크에 센서 데이터를 저장하지 않음 (jsonl·업로더 없음). 못 보낸 줄은 RAM에 최대 24시간
- 주기 10초 → 1초, measured_at 밀리초
- 보내는 센서 필드는 motion 하나 (다른 센서 필드는 보내지 않음)
- seq: 수집기가 시작할 때 0부터 1씩 증가 (파일이 없으니 이어받지 않음, 파이1·2 아두이노와 같은 방식)

그대로 유지
- 0.1초마다 GPIO 확인 → 구간 판정
    HIGH가 한 번이라도 있음 → true / HIGH 없이 읽기 실패가 섞임 → null / 전부 정상·HIGH 없음 → false
- 주기는 monotonic 시간 기준(밀리지 않음), measured_at = 구간이 끝난 시각
- 부팅 후 warmup_sec 동안 시작한 구간(PIR 안정화)은 motion null
- GPIO를 열지 못하거나 읽기에 실패해도 죽지 않고 재시도 (그동안 motion null 줄 전송)
- NTP 동기화 전 데이터는 보내지 않음 (require_time_sync: true)

로그: 표준출력 → journalctl. 1초마다 찍지 않고, 상태가 바뀔 때와 60초 전송 요약만 남김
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

import lgpio
import yaml

from sender import SENDER_DEFAULTS, Sender

KST = ZoneInfo("Asia/Seoul")
log = logging.getLogger("collector")


# ---------------------------------------------------------------- 설정

def load_config(path):
    with open(path, encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}
    for key in ("device_id", "api_url", "env_file"):
        if not cfg.get(key):
            raise SystemExit(f"config.yaml에 '{key}' 값이 없습니다: {path}")
    cfg.setdefault("gpio_chip", 0)
    cfg.setdefault("gpio_pin", 17)
    cfg.setdefault("interval_sec", 1)
    cfg.setdefault("poll_interval_sec", 0.1)
    cfg.setdefault("warmup_sec", 60)
    cfg.setdefault("require_time_sync", True)
    cfg.setdefault("reconnect_interval_sec", 5)
    for k, v in SENDER_DEFAULTS.items():
        cfg.setdefault(k, v)
    cfg["env_file"] = os.path.expanduser(cfg["env_file"])
    if not (0 < cfg["poll_interval_sec"] < cfg["interval_sec"]):
        raise SystemExit("poll_interval_sec는 0보다 크고 interval_sec보다 작아야 합니다")
    return cfg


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


def uptime_sec():
    """부팅 후 흐른 시간(초) — PIR은 파이 전원과 함께 켜지므로 안정화 기준으로 사용"""
    with open("/proc/uptime") as f:
        return float(f.read().split()[0])


# ---------------------------------------------------------------- GPIO 읽기

class PirReader:
    """GPIO 열기/읽기. 실패해도 예외를 밖으로 내지 않고 None 반환, retry초마다 다시 열기"""

    def __init__(self, chip, pin, retry_sec):
        self.chip, self.pin, self.retry_sec = chip, pin, retry_sec
        self.h = None
        self.next_open = 0.0
        self.fail_logged = False

    def _open(self):
        now = time.monotonic()
        if now < self.next_open:
            return False
        self.next_open = now + self.retry_sec
        h = None
        try:
            h = lgpio.gpiochip_open(self.chip)
            lgpio.gpio_claim_input(h, self.pin, lgpio.SET_PULL_DOWN)
        except Exception as e:
            if h is not None:
                try:
                    lgpio.gpiochip_close(h)
                except Exception:
                    pass
            if not self.fail_logged:
                log.warning("GPIO 열기 실패, %s초마다 재시도 (그동안 motion null): %s",
                            self.retry_sec, e)
                self.fail_logged = True
            return False
        self.h = h
        self.fail_logged = False
        log.info("GPIO 열림: gpiochip%s GPIO%s (입력, 풀다운)", self.chip, self.pin)
        return True

    def read(self):
        """1 / 0 / None(실패)"""
        if self.h is None and not self._open():
            return None
        try:
            return 1 if lgpio.gpio_read(self.h, self.pin) else 0
        except Exception as e:
            log.warning("GPIO 읽기 실패 → 다시 열기: %s", e)
            self.close()
            return None

    def close(self):
        if self.h is not None:
            try:
                lgpio.gpiochip_close(self.h)
            except Exception:
                pass
            self.h = None


# ---------------------------------------------------------------- 메인 루프

def run(cfg, sender, stop):
    tsync = TimeSyncChecker(cfg["require_time_sync"])
    pir = PirReader(cfg["gpio_chip"], cfg["gpio_pin"], cfg["reconnect_interval_sec"])
    interval = cfg["interval_sec"]
    poll = cfg["poll_interval_sec"]
    warmup = cfg["warmup_sec"]

    seq = 0
    last_note = None
    first = True
    window_start = time.monotonic()
    try:
        while not stop.is_set():
            # 1) 구간 동안 poll초마다 GPIO 확인
            window_end = window_start + interval
            warming = uptime_sec() < warmup   # 구간 시작 시점 기준
            seen_high = False
            seen_fail = False
            next_poll = window_start
            while True:
                now = time.monotonic()
                if now >= window_end:
                    break
                if now >= next_poll:
                    v = pir.read()
                    if v is None:
                        seen_fail = True
                    elif v == 1:
                        seen_high = True
                    next_poll += poll
                    if next_poll <= now:          # 밀렸으면 몰아서 읽지 않고 건너뜀
                        next_poll = now + poll
                wait = min(next_poll, window_end) - time.monotonic()
                if wait > 0:
                    time.sleep(wait)

            measured_at = datetime.now(KST)

            # 2) 구간 판정
            note = None
            if warming:
                motion, note = None, "PIR 안정화 구간 → motion null"
            elif seen_high:
                motion = True
            elif seen_fail:
                motion, note = None, "GPIO 읽기 실패 → motion null"
            else:
                motion = False
            if note != last_note:                 # 상태가 바뀔 때만 로그
                log.info(note or "정상 판정 시작 (motion true/false)")
                last_note = note

            # 3) 다음 구간: window_end에서 이어감(밀리지 않음).
            #    시스템이 멈춰 한 주기 넘게 밀렸으면 지금부터 다시 맞춤
            window_start = window_end
            behind = time.monotonic() - window_start
            if behind > interval:
                log.warning("주기가 %.1f초 밀림 → 지금부터 다시 맞춤", behind)
                window_start = time.monotonic()

            # 4) 시간 동기화 확인
            if not tsync.ok():
                log.warning("NTP 미동기화 → 보내지 않음 (motion=%s)", motion)
                continue

            # 5) RAM 큐에 넣기
            record = {
                "device_id": cfg["device_id"],
                "seq": seq,
                "measured_at": measured_at.isoformat(timespec="milliseconds"),
                "motion": motion,
            }
            sender.put(record)
            seq += 1
            if first:
                log.info("첫 줄: %s", json.dumps(record, ensure_ascii=False))
                first = False
    finally:
        pir.close()


def main():
    default_cfg = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.yaml")
    ap = argparse.ArgumentParser(description="배짱이 센서 수집기 v2 (PIR GPIO)")
    ap.add_argument("--config", default=default_cfg, help="config.yaml 경로")
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s", stream=sys.stdout)
    cfg = load_config(args.config)
    log.info("수집기 v2 시작: device_id=%s gpiochip%s GPIO%s 주기 %ss/확인 %ss 안정화 %ss api=%s 버퍼=%s시간",
             cfg["device_id"], cfg["gpio_chip"], cfg["gpio_pin"], cfg["interval_sec"],
             cfg["poll_interval_sec"], cfg["warmup_sec"], cfg["api_url"], cfg["buffer_hours"])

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
