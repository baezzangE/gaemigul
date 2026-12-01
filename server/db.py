# 파일: ~/Team_IoT/server/db.py
"""
DB 연결 (MySQL, pymysql)
- 설정은 같은 폴더의 .env에서 읽음 (DB_HOST, DB_PORT, DB_NAME, DB_USER, DB_PASSWORD)
- 요청마다 연결을 열고 닫는 단순한 방식 (장치 4대 × 10초 주기라 충분)
- 세션 시간대를 +09:00으로 고정 → received_at(CURRENT_TIMESTAMP)이 한국 시간으로 기록됨
"""

import os
from contextlib import contextmanager
from pathlib import Path

import pymysql
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


def require_env(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise RuntimeError(f".env에 {name} 값이 없습니다 ({BASE_DIR / '.env'})")
    return value


DB_CONFIG = dict(
    host=os.getenv("DB_HOST", "127.0.0.1"),
    port=int(os.getenv("DB_PORT", "3306")),
    user=require_env("DB_USER"),
    password=require_env("DB_PASSWORD"),
    database=require_env("DB_NAME"),
    charset="utf8mb4",
    cursorclass=pymysql.cursors.DictCursor,
    autocommit=False,
    connect_timeout=5,
    init_command="SET time_zone = '+09:00'",
)


@contextmanager
def get_conn():
    """with get_conn() as conn: ... — 정상 종료면 commit, 예외면 rollback"""
    conn = pymysql.connect(**DB_CONFIG)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
