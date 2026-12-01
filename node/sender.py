# 파일: ~/bezzangi/collector/sender.py  (레포: node/sender.py)
"""
배짱이 공용 전송 모듈 (명세 v2) — 파이 4대의 수집기가 모두 import해서 씀

- 수집 루프가 put(record) → RAM 큐 → 백그라운드 스레드가 POST /api/v1/readings
- 판다·네트워크가 끊기면 최대 buffer_hours시간치 RAM 보관 후 순서대로 재전송
- 201: 제거 / 400·422: 한 줄씩 걸러냄(연속 reject_limit줄이면 서버 문제로 보고 60초 후 재시도)
- 401·403: 5분마다 재시도(.env 다시 읽음) / 그 밖: 1→2→…→max_retry_sec초 재시도
- 60초마다 전송 요약 로그 한 줄

필요한 config 키: api_url, env_file, buffer_hours, max_buffer_lines, batch_size,
                 send_interval_sec, timeout_sec, reject_limit, max_retry_sec
"""

import json
import logging
import threading
import time
import urllib.error
import urllib.request
from collections import deque

log = logging.getLogger("collector")

SENDER_DEFAULTS = {
    "buffer_hours": 24,
    "max_buffer_lines": 200000,
    "batch_size": 500,
    "send_interval_sec": 1,
    "timeout_sec": 10,
    "reject_limit": 10,
    "max_retry_sec": 10,
}


def read_write_key(env_file):
    """.env에서 API_WRITE_KEY 값만 읽음 (없으면 None)"""
    try:
        with open(env_file, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line.startswith("API_WRITE_KEY="):
                    value = line.split("=", 1)[1].strip().strip('"').strip("'")
                    return value or None
    except OSError as e:
        log.error(".env 읽기 실패: %s", e)
    return None


class Sender(threading.Thread):
    OK = (200, 201)

    def __init__(self, cfg):
        super().__init__(name="sender", daemon=True)
        self.url = cfg["api_url"].rstrip("/") + "/api/v1/readings"
        self.env_file = cfg["env_file"]
        self.keep_sec = cfg["buffer_hours"] * 3600
        self.max_lines = cfg["max_buffer_lines"]
        self.batch_size = cfg["batch_size"]
        self.interval = cfg["send_interval_sec"]
        self.timeout = cfg["timeout_sec"]
        self.reject_limit = cfg["reject_limit"]
        self.max_retry = cfg["max_retry_sec"]

        self.key = read_write_key(self.env_file)
        self.buf = deque()                  # (monotonic 시각, record)
        self.lock = threading.Lock()
        self.stop_ev = threading.Event()
        self.sent = self.dropped_old = self.rejected = 0
        self.failing_since = None
        self.last_summary = time.monotonic()
        if not self.key:
            log.error("API_WRITE_KEY가 없습니다: %s (키를 넣으면 재시작 없이 전송 시작)", self.env_file)

    # ---- 수집 루프에서 호출
    def put(self, rec):
        with self.lock:
            self.buf.append((time.monotonic(), rec))
            over = len(self.buf) - self.max_lines
            for _ in range(max(0, over)):
                self.buf.popleft()
                self.dropped_old += 1

    def pending(self):
        with self.lock:
            return len(self.buf)

    def shutdown(self, wait_sec=5):
        """종료 시 남은 데이터를 wait_sec초 동안 보내 보고 멈춤"""
        self.stop_ev.set()
        self.join(timeout=wait_sec)
        left = self.pending()
        if left:
            log.warning("종료: 아직 못 보낸 %d줄은 버려집니다 (RAM)", left)

    # ---- 내부
    def _expire(self):
        cutoff = time.monotonic() - self.keep_sec
        n = 0
        with self.lock:
            while self.buf and self.buf[0][0] < cutoff:
                self.buf.popleft()
                n += 1
        if n:
            self.dropped_old += n
            log.warning("%d시간 넘게 못 보낸 %d줄 버림 (누적 %d)",
                        self.keep_sec // 3600, n, self.dropped_old)

    def _peek(self, n):
        with self.lock:
            return [rec for _, rec in list(self.buf)[:n]]

    def _pop(self, n):
        with self.lock:
            for _ in range(min(n, len(self.buf))):
                self.buf.popleft()

    def _post(self, records):
        """(HTTP 상태코드, 응답 일부). 연결 실패면 (None, 이유)"""
        if not self.key:
            self.key = read_write_key(self.env_file)
            if not self.key:
                return 401, "API_WRITE_KEY 없음"
        body = json.dumps({"readings": records}, ensure_ascii=False, separators=(",", ":")).encode()
        req = urllib.request.Request(
            self.url, data=body, method="POST",
            headers={"Content-Type": "application/json", "X-API-Key": self.key},
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return r.status, r.read(300).decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            return e.code, e.read(300).decode("utf-8", "replace")
        except Exception as e:  # URLError, 타임아웃, 연결 끊김 등
            return None, str(e)

    def _one_by_one(self, batch):
        """400/422가 난 묶음을 한 줄씩 보내 거부된 줄만 버림. (처리한 줄 수, 쉬어야 할 초)"""
        streak = 0
        for i, rec in enumerate(batch):
            status, text = self._post([rec])
            if status in self.OK:
                streak = 0
                self.sent += 1
            elif status in (400, 422):
                streak += 1
                if streak >= self.reject_limit:
                    log.error("연속 %d줄 거부 → 서버 문제로 보고 버리지 않고 60초 후 재시도: %s",
                              streak, text)
                    return i + 1 - streak, 60
                self.rejected += 1
                log.warning("판다가 거부한 줄 버림 [%s] %s | %s", status, text, rec)
            else:
                return i, 1     # 중간에 끊김 → 여기까지만
        return len(batch), 0

    def _summary(self):
        now = time.monotonic()
        if now - self.last_summary >= 60:
            log.info("전송 요약: 최근 60초 %d줄 보냄, 대기 %d줄, 거부 누적 %d, 버림 누적 %d",
                     self.sent, self.pending(), self.rejected, self.dropped_old)
            self.sent = 0
            self.last_summary = now

    def run(self):
        backoff = 1
        while True:
            if self.stop_ev.is_set() and self.pending() == 0:
                return
            self._expire()
            self._summary()
            batch = self._peek(self.batch_size)
            if not batch:
                self.stop_ev.wait(self.interval)
                continue

            status, text = self._post(batch)

            if status in self.OK:
                self._pop(len(batch))
                self.sent += len(batch)
                if self.failing_since is not None:
                    log.info("판다 전송 복구 (%.0f초 동안 실패), 남은 %d줄 이어서 전송",
                             time.monotonic() - self.failing_since, self.pending())
                    self.failing_since = None
                backoff = 1
                if self.pending() < self.batch_size:
                    self.stop_ev.wait(self.interval)
                continue

            if status in (400, 422):
                done, wait = self._one_by_one(batch)
                self._pop(done)
                if wait and self.stop_ev.wait(wait):
                    return
                continue

            if self.failing_since is None:
                self.failing_since = time.monotonic()

            if status in (401, 403):
                log.error("인증 실패 [%s] %s → 5분 후 재시도 (.env의 API_WRITE_KEY 확인)", status, text)
                self.key = None          # 다음 시도 때 .env 다시 읽기
                if self.stop_ev.wait(300):
                    return
                continue

            log.warning("전송 실패 [%s] %s → %d초 후 재시도, 대기 %d줄",
                        status, text[:120], backoff, self.pending())
            if self.stop_ev.wait(backoff):
                return              # 종료 중이고 판다가 안 되면 더 기다리지 않음
            backoff = min(backoff * 2, self.max_retry)
