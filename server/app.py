# 파일: ~/Team_IoT/server/app.py
"""
배짱이 IoT 센서 API (명세 v2)

  POST /api/v1/readings              파이 → 판다, 쓰기용 키
  GET  /api/v1/readings/latest       장치별 최신 1건 (?device_id= 생략 시 전체)
  GET  /api/v1/readings              기간 조회 (?device_id=&from=&to=&limit=), 오래된 순
  GET  /api/v1/devices               장치 목록·설치 위치·센서 목록·측정 주기
  GET  /api/v1/health                서버·DB 상태 + 장치별 마지막 수신 시각

인증: 헤더 X-API-Key (POST = 쓰기용 키, GET = 읽기용 또는 쓰기용 키)
시간: DB는 DATETIME(3)(KST, 밀리초), JSON은 ISO 8601 + "+09:00"
      measured_at은 밀리초 3자리 (예: 2026-12-01T19:16:05.123+09:00)
v2 변경:
  - measured_at 밀리초 저장·응답
  - 파이는 자기 센서 필드만 보냄. 빠진 센서 필드는 NULL로 저장
  - devices.sensors에 없는 센서 필드에 값이 있으면 422 (null이면 무시 → 예전 파이와 호환)
실행: .venv/bin/uvicorn app:app --host 0.0.0.0 --port 8000
"""

import secrets
from datetime import datetime
from typing import List, Literal, Optional
from zoneinfo import ZoneInfo

import pymysql
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Security
from fastapi.responses import JSONResponse
from fastapi.security import APIKeyHeader
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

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
        "- noise: 0.5초 RMS 레벨 (noise_unit: dBFS 또는 dB SPL), 과거 ADC 값은 adc\n"
        "- motion: 주기 안에 한 번이라도 감지되면 true\n"
        "- 장치마다 달린 센서(devices.sensors) 외의 값은 null"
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
    noise: Optional[float] = Field(default=None, ge=-200, le=1023)
    noise_unit: Literal["adc", "dBFS", "dB SPL"] = "adc"
    motion: Optional[bool] = None
    alcohol: Optional[int] = Field(default=None, ge=0, le=65535)

    @model_validator(mode="after")
    def validate_noise(self):
        if self.noise is None:
            return self
        if self.noise_unit == "adc" and not (0 <= self.noise <= 1023 and self.noise.is_integer()):
            raise ValueError("adc는 0~1023 정수여야 합니다")
        if self.noise_unit == "dBFS" and self.noise > 0:
            raise ValueError("dBFS는 0 이하여야 합니다")
        if self.noise_unit == "dB SPL" and self.noise > 300:
            raise ValueError("dB SPL 범위를 벗어났습니다")
        return self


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
        "noise": r1(row["noise"]),
        "noise_unit": row["noise_unit"] if row["noise"] is not None else None,
        "motion": None if row["motion"] is None else bool(row["motion"]),
        "alcohol": row["alcohol"],
    }


READING_COLUMNS = """
    r.device_id, d.location, r.measured_at, r.temperature, r.humidity,
    r.illuminance, r.noise, r.noise_unit, r.motion, r.alcohol
"""

INSERT_SQL = """
    INSERT IGNORE INTO sensor_readings
      (device_id, seq, measured_at, temperature, humidity, illuminance, noise, noise_unit, motion, alcohol)
    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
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
                    r.illuminance, r.noise, r.noise_unit,
                    None if r.motion is None else int(r.motion), r.alcohol,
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
                "interval_sec": float(r["interval_sec"]) if r["interval_sec"] is not None else None,
                "note": r["note"],
                "created_at": to_iso(r["created_at"]),
            }
            for r in rows
        ]
    }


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
