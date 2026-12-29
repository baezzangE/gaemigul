"""GPIO 입력을 주기적으로 확인해 구간별 움직임을 판정한다."""

import json
import logging
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import lgpio


KST = ZoneInfo("Asia/Seoul")
log = logging.getLogger(__name__)


def load_config(cfg):
    if not cfg.get("device_id"):
        raise ValueError("pir.device_id가 필요합니다")
    cfg.setdefault("gpio_chip", 0)
    cfg.setdefault("gpio_pin", 17)
    cfg.setdefault("interval_sec", 0.5)
    cfg.setdefault("poll_interval_sec", 0.1)
    cfg.setdefault("warmup_sec", 60)
    cfg.setdefault("reconnect_interval_sec", 5)
    if not (0 < cfg["poll_interval_sec"] < cfg["interval_sec"]):
        raise SystemExit("poll_interval_sec는 0보다 크고 interval_sec보다 작아야 합니다")
    return cfg


def uptime_sec():
    """부팅 후 흐른 시간(초) — PIR은 파이 전원과 함께 켜지므로 안정화 기준으로 사용"""
    with open("/proc/uptime") as f:
        return float(f.read().split()[0])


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


def run(cfg, sender, stop):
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
            # 구간 동안 poll초마다 GPIO 확인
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
                    if stop.wait(wait):
                        return

            measured_at = datetime.now(KST)

            # 구간 판정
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

            # 다음 구간: window_end에서 이어감(밀리지 않음).
            #    시스템이 멈춰 한 주기 넘게 밀렸으면 지금부터 다시 맞춤
            window_start = window_end
            behind = time.monotonic() - window_start
            if behind > interval:
                log.warning("주기가 %.1f초 밀림 → 지금부터 다시 맞춤", behind)
                window_start = time.monotonic()

            # RAM 큐에 넣기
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
