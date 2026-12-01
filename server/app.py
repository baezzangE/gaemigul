# 파일: ~/Team_IoT/server/app.py
"""
배짱이 IoT 센서 API (명세 v2)

  POST /api/v1/readings              파이 → 판다, 쓰기용 키
  GET  /api/v1/readings/latest       장치별 최신 1건 (?device_id= 생략 시 전체)
  GET  /api/v1/readings              기간 조회 (?device_id=&from=&to=&limit=), 오래된 순
  GET  /api/v1/devices               장치 목록·설치 위치·센서 목록·측정 주기
  GET  /api/v1/health                서버·DB 상태 + 장치별 마지막 수신 시각
  GET  /api/v1/room/latest           방 전체 현재 상태 한 줄 (v2.1)
  GET  /api/v1/room                  방 전체 1초(또는 step초)마다 한 줄 (?from=&to=&step=) (v2.1)

인증: 헤더 X-API-Key (POST = 쓰기용 키, GET = 읽기용 또는 쓰기용 키)
시간: DB는 DATETIME(3)(KST, 밀리초), JSON은 ISO 8601 + "+09:00"
      measured_at은 밀리초 3자리 (예: 2026-12-01T19:16:05.123+09:00)
v2.1 변경:
  - /room, /room/latest: 4대의 값을 시간 칸(기본 1초) 단위로 합쳐 한 줄로.
    칸 안에 값이 없는 센서는 가장 최근 값으로 채움. 그 값이 interval_sec × 3보다 오래됐으면
    null로 두고 missing에 센서 이름을 넣음 (값을 지어내지 않음)
v2 변경:
  - measured_at 밀리초 저장·응답
  - 파이는 자기 센서 필드만 보냄. 빠진 센서 필드는 NULL로 저장
  - devices.sensors에 없는 센서 필드에 값이 있으면 422 (null이면 무시 → 예전 파이와 호환)
실행: .venv/bin/uvicorn app:app --host 0.0.0.0 --port 8000
"""

import math
import secrets
import time
from datetime import datetime
from typing import List, Optional
from zoneinfo import ZoneInfo

import pymysql
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Security
from fastapi.responses import JSONResponse
from fastapi.security import APIKeyHeader
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from db import get_conn, require_env

KST = ZoneInfo("Asia/Seoul")
API_WRITE_KEY = require_env("API_WRITE_KEY")
API_READ_KEY = require_env("API_READ_KEY")
MAX_BATCH = 500
DEFAULT_LIMIT = 1000
MAX_LIMIT = 10000
SENSOR_FIELDS = ("temperature", "humidity", "illuminance", "noise", "motion", "alcohol")

app = FastAPI(
    title="배짱이 IoT 센서 API",
    version="2.1.0",
    description=(
        "동아리방 B1-308 센서 데이터 API. 헤더 X-API-Key 필요 (오른쪽 위 Authorize).\n\n"
        "- 측정 주기는 장치마다 다름 (GET /api/v1/devices 의 interval_sec)\n"
        "- illuminance: 조도 ADC 원본값의 주기 평균(0~1023, 클수록 밝음, lux 아님)\n"
        "- noise: 소음 ADC 원본값의 주기 최댓값(0~1023, dB 아님)\n"
        "- motion: 주기 안에 한 번이라도 감지되면 true\n"
        "- 장치마다 달린 센서(devices.sensors) 외의 값은 null\n"
        "- /room: 4대를 합친 방 전체 한 줄. 느린 센서는 가장 최근 값으로 채움, 너무 오래되면 null + missing"
    ),
)

# ---------------------------------------------------------------- 인증

api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)


def _match(key: Optional[str], expected: str) -> bool:
    return key is not None and secrets.compare_digest(key.encode(), expected.encode())


def require_write(key: Optional[str] = Security(api_key_header)):
    if not _match(key, API_WRITE_KEY):
        raise HTTPException(status_code=401, detail="API 키가 없거나 틀렸습니다 (쓰기용 키 필요)")


def require_read(key: Optional[str] = Security(api_key_header)):
    if not (_match(key, API_READ_KEY) or _match(key, API_WRITE_KEY)):
        raise HTTPException(status_code=401, detail="API 키가 없거나 틀렸습니다")


# ---------------------------------------------------------------- DB 오류 → 503 (파이가 재시도)

@app.exception_handler(pymysql.MySQLError)
async def db_error_handler(request: Request, exc: pymysql.MySQLError):
    return JSONResponse(status_code=503, content={"detail": "DB 오류", "error": str(exc)[:200]})


# ---------------------------------------------------------------- 입력 형식

class ReadingIn(BaseModel):
    """파이가 보내는 한 줄. 자기 센서 필드만 보내면 되고, 빠진 센서 필드는 NULL로 저장"""
    model_config = ConfigDict(extra="ignore")

    device_id: str = Field(min_length=1, max_length=32)
    seq: Optional[int] = Field(default=None, ge=0, le=4294967295)
    measured_at: AwareDatetime  # 시간대가 붙은 ISO 8601만 허용 (예: 2026-12-01T19:16:05.123+09:00)
    temperature: Optional[float] = Field(default=None, ge=-10, le=60)
    humidity: Optional[float] = Field(default=None, ge=0, le=100)
    illuminance: Optional[int] = Field(default=None, ge=0, le=1023)
    noise: Optional[int] = Field(default=None, ge=0, le=1023)
    motion: Optional[bool] = None
    alcohol: Optional[int] = Field(default=None, ge=0, le=65535)


class ReadingsIn(BaseModel):
    readings: List[ReadingIn] = Field(min_length=1, max_length=MAX_BATCH)


# ---------------------------------------------------------------- 변환 도우미

def to_db_dt(dt: datetime) -> datetime:
    """시간대 있는 datetime → KST 기준 시간대 없는 datetime (DB DATETIME(3)용, 밀리초까지)"""
    if dt.tzinfo is not None:
        dt = dt.astimezone(KST).replace(tzinfo=None)
    return dt.replace(microsecond=dt.microsecond // 1000 * 1000)


def to_iso(dt: Optional[datetime], ms: bool = False) -> Optional[str]:
    """DB datetime(KST) → ISO 8601 + "+09:00". ms=True면 밀리초 3자리까지"""
    if dt is None:
        return None
    return dt.replace(tzinfo=KST).isoformat(timespec="milliseconds" if ms else "seconds")


def parse_sensors(value: Optional[str]) -> Optional[List[str]]:
    """devices.sensors 'temperature,humidity' → ['temperature','humidity'], 비어 있으면 None"""
    if not value:
        return None
    return [s.strip() for s in value.split(",") if s.strip()]


def r1(v):
    return None if v is None else round(float(v), 1)


def row_to_reading(row: dict) -> dict:
    return {
        "device_id": row["device_id"],
        "location": row["location"],
        "measured_at": to_iso(row["measured_at"], ms=True),
        "temperature": r1(row["temperature"]),
        "humidity": r1(row["humidity"]),
        "illuminance": row["illuminance"],
        "noise": row["noise"],
        "motion": None if row["motion"] is None else bool(row["motion"]),
        "alcohol": row["alcohol"],
    }


READING_COLUMNS = """
    r.device_id, d.location, r.measured_at, r.temperature, r.humidity,
    r.illuminance, r.noise, r.motion, r.alcohol
"""

INSERT_SQL = """
    INSERT IGNORE INTO sensor_readings
      (device_id, seq, measured_at, temperature, humidity, illuminance, noise, motion, alcohol)
    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
"""


# ---------------------------------------------------------------- POST /api/v1/readings

@app.post("/api/v1/readings", status_code=201, dependencies=[Depends(require_write)])
def post_readings(body: ReadingsIn):
    """파이 → 판다. 1개여도 배열, 최대 500개. 중복(device_id+measured_at)은 무시하고 개수만 알려 줌"""
    device_ids = sorted({r.device_id for r in body.readings})

    with get_conn() as conn:
        with conn.cursor() as cur:
            placeholders = ",".join(["%s"] * len(device_ids))
            cur.execute(
                f"SELECT device_id, sensors FROM devices WHERE device_id IN ({placeholders})",
                device_ids,
            )
            allowed = {row["device_id"]: parse_sensors(row["sensors"]) for row in cur.fetchall()}

            unknown = [d for d in device_ids if d not in allowed]
            if unknown:
                raise HTTPException(
                    status_code=422,
                    detail={"error": "devices 표에 등록되지 않은 device_id", "unknown_device_ids": unknown},
                )

            # 그 장치에 없는 센서 필드에 값이 들어 있으면 거절 (null은 무시)
            wrong = []
            for i, r in enumerate(body.readings):
                sensors = allowed[r.device_id]
                if sensors is None:
                    continue  # 센서 목록이 아직 없는 장치는 검사하지 않음
                for f in SENSOR_FIELDS:
                    if f not in sensors and getattr(r, f) is not None:
                        wrong.append({"index": i, "device_id": r.device_id, "field": f})
            if wrong:
                raise HTTPException(
                    status_code=422,
                    detail={"error": "이 장치에 없는 센서 필드에 값이 있음", "fields": wrong[:20]},
                )

            rows = [
                (
                    r.device_id, r.seq, to_db_dt(r.measured_at), r.temperature, r.humidity,
                    r.illuminance, r.noise, None if r.motion is None else int(r.motion), r.alcohol,
                )
                for r in body.readings
            ]
            cur.executemany(INSERT_SQL, rows)
            inserted = cur.rowcount

    return {"inserted": inserted, "duplicates": len(rows) - inserted}


# ---------------------------------------------------------------- GET /api/v1/readings/latest

@app.get("/api/v1/readings/latest", dependencies=[Depends(require_read)])
def get_latest(device_id: Optional[str] = Query(None, description="생략하면 전체 장치")):
    where = "WHERE device_id = %s" if device_id else ""
    params = [device_id] if device_id else []
    sql = f"""
        SELECT {READING_COLUMNS}
        FROM sensor_readings r
        JOIN devices d ON d.device_id = r.device_id
        JOIN (
            SELECT device_id, MAX(measured_at) AS m
            FROM sensor_readings {where}
            GROUP BY device_id
        ) x ON x.device_id = r.device_id AND x.m = r.measured_at
        ORDER BY r.device_id
    """
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            rows = cur.fetchall()
    return {"readings": [row_to_reading(row) for row in rows]}


# ---------------------------------------------------------------- GET /api/v1/readings

@app.get("/api/v1/readings", dependencies=[Depends(require_read)])
def get_readings(
    device_id: Optional[str] = Query(None),
    from_: Optional[datetime] = Query(None, alias="from", description="이 시각 이상 (ISO 8601, +는 %2B로)"),
    to: Optional[datetime] = Query(None, description="이 시각 이하 (ISO 8601, +는 %2B로)"),
    limit: int = Query(DEFAULT_LIMIT, ge=1, le=MAX_LIMIT),
):
    conds, params = [], []
    if device_id:
        conds.append("r.device_id = %s")
        params.append(device_id)
    if from_:
        conds.append("r.measured_at >= %s")
        params.append(to_db_dt(from_))  # 시간대 없이 오면 KST로 간주
    if to:
        conds.append("r.measured_at <= %s")
        params.append(to_db_dt(to))
    where = ("WHERE " + " AND ".join(conds)) if conds else ""
    sql = f"""
        SELECT {READING_COLUMNS}
        FROM sensor_readings r
        JOIN devices d ON d.device_id = r.device_id
        {where}
        ORDER BY r.measured_at ASC, r.device_id ASC
        LIMIT %s
    """
    params.append(limit)
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            rows = cur.fetchall()
    return {"readings": [row_to_reading(row) for row in rows]}


# ---------------------------------------------------------------- GET /api/v1/devices

@app.get("/api/v1/devices", dependencies=[Depends(require_read)])
def get_devices():
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT device_id, location, sensors, interval_sec, note, created_at "
                "FROM devices ORDER BY device_id"
            )
            rows = cur.fetchall()
    return {
        "devices": [
            {
                "device_id": r["device_id"],
                "location": r["location"],
                "sensors": parse_sensors(r["sensors"]) or [],
                "interval_sec": r["interval_sec"],
                "note": r["note"],
                "created_at": to_iso(r["created_at"]),
            }
            for r in rows
        ]
    }


# ---------------------------------------------------------------- GET /api/v1/room (방 전체 한 줄)

ROOM_FIELDS = ("noise", "illuminance", "motion", "temperature", "humidity")
ROOM_STEPS = (1, 5, 10, 30, 60, 300, 600, 3600)
ROOM_DELAY_SEC = 2          # 파이 전송 지연을 고려해 지금보다 2초 전까지만 만듦
ROOM_DEFAULT_RANGE_SEC = 600
ROOM_MAX_ROWS = 10000
STALE_FACTOR = 3            # interval_sec × 3보다 오래된 값은 채우지 않음


def _ts(dt: datetime) -> float:
    """DB datetime(KST, 시간대 없음) 또는 시간대 있는 datetime → epoch 초"""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=KST)
    return dt.timestamp()


def _db_dt(ts: float) -> datetime:
    return datetime.fromtimestamp(ts, KST).replace(tzinfo=None)


def _room_iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, KST).isoformat(timespec="seconds")


def _room_value(field, values):
    """칸 안의 값 여러 개 → 하나"""
    if field == "noise":
        return int(max(values))
    if field == "motion":
        return any(bool(v) for v in values)
    if field == "illuminance":
        return int(round(sum(values) / len(values)))
    return round(sum(float(v) for v in values) / len(values), 1)


def _room_one(field, v):
    if field == "motion":
        return bool(v)
    if field in ("temperature", "humidity"):
        return round(float(v), 1)
    return int(v)


def room_max_age(cur) -> dict:
    """센서 필드별 '응답 없음' 기준(초) = 그 센서를 가진 장치의 interval_sec × 3"""
    cur.execute("SELECT sensors, interval_sec FROM devices")
    max_age = {}
    for r in cur.fetchall():
        for f in parse_sensors(r["sensors"]) or []:
            if f in ROOM_FIELDS:
                age = (r["interval_sec"] or 10) * STALE_FACTOR
                max_age[f] = max(max_age.get(f, 0), age)
    for f in ROOM_FIELDS:
        max_age.setdefault(f, 10 * STALE_FACTOR)
    return max_age


def build_room(cur, start_ts: float, end_ts: float, step: int) -> list:
    """[start_ts, end_ts)를 step초 칸으로 나눠 칸마다 한 줄"""
    max_age = room_max_age(cur)
    lookback = max(max_age.values())
    cur.execute(
        "SELECT measured_at, temperature, humidity, illuminance, noise, motion "
        "FROM sensor_readings WHERE measured_at >= %s AND measured_at < %s ORDER BY measured_at",
        (_db_dt(start_ts - lookback), _db_dt(end_ts)),
    )
    series = {f: [] for f in ROOM_FIELDS}
    for r in cur.fetchall():
        t = _ts(r["measured_at"])
        for f in ROOM_FIELDS:
            if r[f] is not None:
                series[f].append((t, r[f]))

    idx = {f: 0 for f in ROOM_FIELDS}
    last = {f: None for f in ROOM_FIELDS}      # (시각, 값): 칸 시작 전 가장 최근 값
    rows = []
    t = start_ts
    while t < end_ts:
        b_end = t + step
        row = {"time": _room_iso(t)}
        missing = []
        for f in ROOM_FIELDS:
            s, i, vals = series[f], idx[f], []
            while i < len(s) and s[i][0] < b_end:
                if s[i][0] >= t:
                    vals.append(s[i][1])
                else:
                    last[f] = s[i]
                i += 1
            idx[f] = i
            if vals:
                row[f] = _room_value(f, vals)
            elif last[f] is not None and t - last[f][0] <= max_age[f]:
                row[f] = _room_one(f, last[f][1])
            else:
                row[f] = None
                missing.append(f)
            if vals:                                 # 다음 칸을 위해 이 칸의 마지막 값을 기억
                last[f] = (s[i - 1][0], s[i - 1][1])
        row["missing"] = missing
        rows.append(row)
        t = b_end
    return rows


@app.get("/api/v1/room/latest", dependencies=[Depends(require_read)])
def get_room_latest():
    """방 전체 현재 상태 한 줄 (지금보다 2초 전의 1초 칸)"""
    t = math.floor(time.time() - ROOM_DELAY_SEC)
    with get_conn() as conn:
        with conn.cursor() as cur:
            rows = build_room(cur, t, t + 1, 1)
    return {"room": rows[0]}


@app.get("/api/v1/room", dependencies=[Depends(require_read)])
def get_room(
    from_: Optional[datetime] = Query(None, alias="from", description="이 시각부터 (ISO 8601, +는 %2B로). 생략하면 to 10분 전"),
    to: Optional[datetime] = Query(None, description="이 시각까지 (생략하면 지금보다 2초 전)"),
    step: int = Query(1, description="칸 크기(초): 1, 5, 10, 30, 60, 300, 600, 3600"),
):
    """방 전체를 step초마다 한 줄로. 오래된 순"""
    if step not in ROOM_STEPS:
        raise HTTPException(status_code=422, detail=f"step은 {ROOM_STEPS} 중 하나")
    latest = time.time() - ROOM_DELAY_SEC
    end = latest if to is None else min(_ts(to), latest)
    start = end - ROOM_DEFAULT_RANGE_SEC if from_ is None else _ts(from_)
    start = math.floor(start / step) * step
    end = math.floor(end / step) * step + step
    if end <= start:
        return {"step": step, "room": []}
    if (end - start) / step > ROOM_MAX_ROWS:
        raise HTTPException(
            status_code=422,
            detail=f"한 번에 최대 {ROOM_MAX_ROWS}줄. 구간을 줄이거나 step을 키우세요 "
                   f"(1초면 약 2시간 46분, 60초면 약 6.9일)",
        )
    with get_conn() as conn:
        with conn.cursor() as cur:
            rows = build_room(cur, start, end, step)
    return {"step": step, "from": _room_iso(start), "to": _room_iso(end), "room": rows}


# ---------------------------------------------------------------- GET /api/v1/health

@app.get("/api/v1/health", dependencies=[Depends(require_read)])
def get_health():
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT NOW() AS now")
            now = cur.fetchone()["now"]
            cur.execute("""
                SELECT d.device_id, d.location,
                       x.m AS last_measured_at, r.received_at AS last_received_at
                FROM devices d
                LEFT JOIN (
                    SELECT device_id, MAX(measured_at) AS m
                    FROM sensor_readings GROUP BY device_id
                ) x ON x.device_id = d.device_id
                LEFT JOIN sensor_readings r
                       ON r.device_id = x.device_id AND r.measured_at = x.m
                ORDER BY d.device_id
            """)
            rows = cur.fetchall()
    return {
        "status": "ok",
        "db": "ok",
        "server_time": to_iso(now),
        "devices": [
            {
                "device_id": r["device_id"],
                "location": r["location"],
                "last_measured_at": to_iso(r["last_measured_at"], ms=True),
                "last_received_at": to_iso(r["last_received_at"]),
            }
            for r in rows
        ],
    }
