"""Arduino가 USB로 보낸 JSON을 소음·조도 측정값으로 변환한다."""

import json
import logging
import math
from datetime import datetime
from zoneinfo import ZoneInfo

import serial


KST = ZoneInfo("Asia/Seoul")
log = logging.getLogger(__name__)


def load_config(cfg):
    for key in ("serial_port", "device_ids"):
        if not cfg.get(key):
            raise SystemExit(f"config.yaml에 '{key}' 값이 없습니다")
    if set(cfg["device_ids"]) != {"noise", "illuminance"}:
        raise SystemExit("Arduino device_ids에 noise와 illuminance가 필요합니다")
    calibration = cfg.get("noise_calibration")
    if calibration is not None:
        if not isinstance(calibration, dict):
            raise ValueError("noise_calibration은 기준 RMS와 음압을 포함해야 합니다")
        rms = calibration.get("reference_rms")
        spl = calibration.get("reference_spl_db")
        if not (_is_number(rms) and 0.0001 <= rms <= 511.5 and _is_number(spl) and 0 <= spl <= 160):
            raise ValueError("noise_calibration의 reference_rms와 reference_spl_db를 확인하세요")
    cfg.setdefault("baudrate", 115200)
    cfg.setdefault("read_timeout_sec", 3)
    cfg.setdefault("reconnect_interval_sec", 5)
    return cfg


def _is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def check_adc(name, v):
    if v is None:
        return None
    if _is_number(v) and float(v).is_integer() and 0 <= v <= 1023:
        return int(v)
    log.warning("범위 밖/형식 오류 → null: %s=%r", name, v)
    return None


def check_seq(v):
    if v is None:
        return None
    if isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 4294967295:
        return v
    log.warning("형식 오류 → null: seq=%r", v)
    return None


def noise_level(rms, calibration):
    # 0은 로그로 표현할 수 없으므로 측정값 없음으로 기록한다.
    if not _is_number(rms) or not 0.0001 <= rms <= 511.5:
        return None
    if calibration is None:
        return round(20 * math.log10(rms / 511.5), 1)
    return round(calibration["reference_spl_db"] + 20 * math.log10(
        rms / calibration["reference_rms"]
    ), 1)


def build_records(cfg, obj, measured_at):
    common = {
        "seq": check_seq(obj.get("seq")),
        "measured_at": measured_at.isoformat(timespec="milliseconds"),
    }
    ids = cfg["device_ids"]
    if "noise_rms" in obj:
        calibration = cfg.get("noise_calibration")
        yield {
            **common, "device_id": ids["noise"],
            "noise": noise_level(obj["noise_rms"], calibration),
            "noise_unit": "dB SPL" if calibration else "dBFS",
        }
    elif "noise" in obj:
        # 이전 펌웨어의 ADC 최댓값은 RMS로 복원할 수 없다.
        yield {**common, "device_id": ids["noise"], "noise": check_adc("noise", obj["noise"])}
    if "illuminance" in obj:
        yield {
            **common, "device_id": ids["illuminance"],
            "illuminance": check_adc("illuminance", obj["illuminance"]),
        }


def run(cfg, sender, stop):
    port = cfg["serial_port"]
    retry = cfg["reconnect_interval_sec"]
    ser = None
    open_fail_logged = False
    first = True

    while not stop.is_set():
        # 시리얼 연결 (끊겨 있으면 retry초마다 재시도)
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

        # 한 줄 읽기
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

        # 디코딩·파싱 (깨진 줄은 버림)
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

        # 변환 → RAM 큐
        if "noise_rms" in obj:
            log.debug("noise_rms=%s", obj["noise_rms"])
        for record in build_records(cfg, obj, measured_at):
            sender.put(record)
            if first:
                log.info("첫 줄: %s", json.dumps(record, ensure_ascii=False))
                first = False

    if ser is not None:
        try:
            ser.close()
        except Exception:
            pass
