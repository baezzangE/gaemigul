# gaemigul

**gaemigul**은 배짱이 동아리방의 소음, 조도, 움직임, 온습도를 수집하는 IoT 프로젝트입니다. Arduino Uno 한 대와 Raspberry Pi 한 대로 센서 네 개를 읽고, FastAPI 서버에 측정값을 전송해 MySQL에 저장합니다. 모니터링 대시보드 **zzangboard**는 이 API에서 최신값과 시간대별 기록을 조회합니다.

[센서 구성](#센서-구성) · [실행 방법](#실행-방법) · [API](#api) · [소음 보정](#소음-보정) · [배선도](docs/gaemigul-pinmap.md)

## 센서 구성

Arduino Uno R3는 마이크와 조도 센서의 아날로그 신호를 읽어 USB 시리얼로 전송합니다. Raspberry Pi는 이 데이터를 받아 GPIO에 연결된 PIR과 DHT11의 측정값과 함께 전송 큐에 넣습니다.

| 센서 | 신호 핀 | 측정 주기 | API 필드 | 측정값 |
| --- | --- | --- | --- | --- |
| Keyestudio KS0035 마이크 | Uno A2 | 0.5초 | `noise`, `noise_unit` | 평균을 뺀 신호의 RMS를 데시벨로 변환 |
| TEMT6000 조도 센서 | Uno A0 | 0.5초 | `illuminance` | 50ms마다 읽은 ADC 값 10개의 평균. 0~1023, 클수록 밝음 |
| KS0052 PIR | Pi GPIO17 | 0.5초 | `motion` | 구간 중 한 번이라도 움직임을 감지하면 `true` |
| DHT11 | Pi GPIO4 | 10초 | `temperature`, `humidity` | 온도(°C), 상대습도(%) |

전원과 접지, GPIO 입력 전압은 [통합 핀맵](docs/gaemigul-pinmap.md)을 확인하세요. Uno와 Pi는 USB 데이터 케이블로 연결합니다.

### 데이터 전송

- Pi는 센서 그룹마다 별도의 `device_id`를 사용합니다. 기본 ID는 표 순서대로 `pi-node-01`부터 `pi-node-04`까지이며, API 서버의 `devices` 테이블에 등록된 값과 일치해야 합니다.
- 수집기는 시각 동기화 후 0.5초마다 새 측정값을 최대 500건씩 전송합니다. 온습도는 10초마다 새 값이 생길 때만 포함합니다. 연결이 끊기면 기본 설정으로 최대 24시간 또는 20만 건까지 RAM에 보관하고, 복구되면 오래된 기록부터 재전송합니다. Pi가 재부팅되면 큐에 남은 데이터는 사라집니다.
- 서버는 `device_id`와 `measured_at`이 같은 기록을 중복으로 처리합니다. 측정에 실패한 센서의 값은 `null`입니다. PIR은 부팅 후 60초 동안 안정화를 위해 `null`을 보냅니다.

## 실행 방법

예시는 저장소 루트에서 시작합니다. 서버와 Pi에서 각각 해당 단계의 명령을 실행하세요. Python 3.10 이상, MySQL 8.4, Raspberry Pi OS, Arduino CLI와 `arduino:avr` 코어를 기준으로 설명합니다.

### 1. API 서버

MySQL에 빈 데이터베이스를 만들고 관리자 계정으로 초기 스키마를 적용합니다. 스키마에는 기본 장치 네 개와 오래된 측정값을 정리하는 이벤트가 포함되어 있습니다.

> **새 데이터베이스에만 사용하세요.** [schema.sql](server/sql/schema.sql)은 기존 테이블을 삭제합니다. 기존 v2.0 데이터베이스는 [noise_db.sql](server/sql/noise_db.sql)을 한 번 적용해 소음 단위와 소수점 저장을 지원하도록 업데이트합니다. 기존 DB에는 [interval_500ms.sql](server/sql/interval_500ms.sql)도 적용해 소음·조도·움직임의 측정 주기를 0.5초로 등록합니다.

```bash
read -r -p '새 데이터베이스 이름 입력 ' DB_NAME
mysql -u root -p "$DB_NAME" < server/sql/schema.sql
```

[환경변수 예시](server/.env.example)를 참고해 `server/.env`에 DB 접속 정보와 서로 다른 `API_WRITE_KEY`, `API_READ_KEY`를 설정합니다. 파일은 서비스 계정만 읽을 수 있도록 권한을 `600`으로 지정합니다.

```bash
cd server
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m uvicorn app:app --host 127.0.0.1 --port 8000
```

이 명령은 로컬에서 API를 실행합니다. 별도 Pi에서 접근하려면 HTTPS 역방향 프록시나 암호화된 터널을 통해 API를 제공하세요. API 키가 평문 HTTP로 전송되지 않도록 수집기 주소를 확인합니다.

### 2. Arduino 펌웨어

Uno를 연결하고 `arduino-cli board list`로 포트를 확인합니다. 이미 수집기가 실행 중이면 업로드 전에 시리얼 포트를 비워 주세요.

```bash
read -r -p 'Arduino 시리얼 포트 입력 ' PORT
arduino-cli compile --fqbn arduino:avr:uno firmware/sensor_node
arduino-cli upload --fqbn arduino:avr:uno --port "$PORT" firmware/sensor_node
```

펌웨어는 115200bps로 JSON을 한 줄씩 보냅니다. 0.5초마다 한 줄에 `noise_rms`와 `illuminance`를 함께 보냅니다. 조도 평균은 50ms 간격으로 읽은 값 10개를 사용합니다.

### 3. Raspberry Pi 수집기

[main.py](raspberrypi/main.py)가 [config.yaml](raspberrypi/config.yaml)을 읽고 시각 동기화를 확인한 뒤 세 수집 루프와 전송 큐를 시작합니다. [usb_serial.py](raspberrypi/usb_serial.py)는 Arduino가 보낸 JSON을 읽고, [pir.py](raspberrypi/pir.py)와 [dht11.py](raspberrypi/dht11.py)는 Pi에 연결된 센서를 읽습니다. [sender.py](raspberrypi/sender.py)가 측정값을 API로 전송합니다.

Pi의 `/boot/firmware/config.txt`에 `dtoverlay=dht11,gpiopin=4`를 추가하고 재부팅합니다. 시스템 시각이 동기화됐는지 확인하고 수집기 실행 계정에 시리얼 포트와 GPIO 접근 권한을 부여합니다.

```bash
cd raspberrypi
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
mkdir -p ~/bezzangi/collector
(umask 077; cp -n config.yaml ~/bezzangi/collector/config.yaml)
```

`~/bezzangi/collector/config.yaml`에서 아래 항목을 설치 환경에 맞게 지정합니다.

| 설정 | 값 |
| --- | --- |
| `arduino.serial_port` | Uno의 USB 포트. 가능하면 `/dev/serial/by-id/` 아래의 고정 경로 사용 |
| `pir.gpio_chip` | GPIO17을 제공하는 GPIO 칩 번호 |
| `upload.api_url` | Pi에서 접근할 수 있는 API 기본 URL. 경로 `/api/v1/readings`는 수집기가 추가 |
| `upload.env_file` | 쓰기용 키만 담은 파일 경로. 기본값은 `~/bezzangi/collector/.env` |

키 파일에 `API_WRITE_KEY`를 설정하고 권한을 `600`으로 지정한 뒤 수집기를 실행합니다. 이 예시에서는 운영 설정과 키 파일을 저장소 밖에 둡니다.

```bash
.venv/bin/python main.py --config ~/bezzangi/collector/config.yaml
```

### 4. 수집 확인

API의 `/docs`에서 읽기용 키로 인증한 뒤 `GET /api/v1/health`를 실행합니다. `db`가 `ok`이고 각 센서 그룹의 `last_received_at`이 갱신되는지 확인하세요. 최신 센서값은 `GET /api/v1/readings/latest`에서 볼 수 있습니다.

## API

API 버전은 **2.1.0**이며 요청 경로는 `/api/v1`로 시작합니다. 모든 요청에는 `X-API-Key` 헤더가 필요합니다. 수집기는 쓰기용 키를, 대시보드 백엔드는 읽기용 키를 사용합니다.

| 메서드 | 경로 | 기능 |
| --- | --- | --- |
| POST | `/api/v1/readings` | 측정값 1~500건 저장 |
| GET | `/api/v1/readings/latest` | 장치별 최신 측정값 조회 |
| GET | `/api/v1/readings` | `device_id`, `from`, `to`, `limit`으로 기록 조회. 오래된 순으로 최대 10,000건 |
| GET | `/api/v1/devices` | 등록된 장치, 센서 목록, 측정 주기 조회 |
| GET | `/api/v1/health` | 서버와 DB 상태, 장치별 마지막 측정·수신 시각 조회 |

### 측정값 전송 예시

`measured_at`은 시간대가 포함된 ISO 8601 형식입니다. 한 레코드에 해당 장치에 등록된 센서 필드만 넣습니다. 아래 예시는 같은 Arduino 메시지에서 나온 소음과 조도를 두 장치의 기록으로 전송하는 경우입니다.

```json
{
  "readings": [
    {
      "device_id": "pi-node-01",
      "seq": 4,
      "measured_at": "2026-12-30T14:00:05.120+09:00",
      "noise": -34.2,
      "noise_unit": "dBFS"
    },
    {
      "device_id": "pi-node-02",
      "seq": 4,
      "measured_at": "2026-12-30T14:00:05.120+09:00",
      "illuminance": 420
    }
  ]
}
```

성공 시 서버는 HTTP 201과 함께 저장한 건수와 중복 건수를 반환합니다. 예를 들어 두 건을 모두 저장하면 `{"inserted": 2, "duplicates": 0}`입니다.

## 소음 보정

소음값의 의미는 `noise_unit`에 따라 달라집니다. 대시보드에서는 단위별로 시계열을 구분하세요.

| 단위 | 의미 |
| --- | --- |
| `dBFS` | 기본값. Uno의 10비트 ADC 최대 진폭을 기준으로 한 상대 레벨입니다. 0에 가까울수록 신호가 큽니다. |
| `dB SPL` | 소음계로 측정한 기준값을 사용한 음압 레벨 추정치입니다. |
| `adc` | 이전 펌웨어가 기록한 1초 동안의 ADC 최댓값입니다. |

기본 변환식은 `20 × log10(RMS / 511.5)`입니다. RMS가 0이면 `noise`는 `null`입니다.

음압 레벨을 추정하려면 마이크와 소음계를 같은 위치에 두고 일정한 소리에서 Arduino의 `noise_rms`와 소음계의 dB SPL 값을 함께 측정합니다. 예를 들어 RMS가 10.0일 때 소음계가 65.0 dB SPL을 표시했다면 설정 파일의 기존 `arduino` 항목에 아래 값을 추가합니다.

```yaml
  noise_calibration:
    reference_rms: 10.0
    reference_spl_db: 65.0
```

수집기를 재시작하면 `기준 dB SPL + 20 × log10(RMS / 기준 RMS)`로 변환합니다. 위 숫자는 예시입니다. 마이크의 전원이나 증폭 설정이 바뀌면 다시 보정하세요. 단일 기준점 보정에는 주파수 응답 보정과 A 가중치가 포함되지 않습니다.

## 저장소 구성

| 경로 | 역할 |
| --- | --- |
| [firmware/sensor_node](firmware/sensor_node/) | Uno 펌웨어와 핀·측정 주기 설정 |
| [raspberrypi](raspberrypi/) | Pi 수집기와 통합 설정, 전송 큐, 서비스 설정 |
| [server](server/) | FastAPI, MySQL 연결, 초기 스키마와 마이그레이션 |
| [tools](tools/) | 수집기 배포와 장치 파일 동기화 스크립트 |
| [docs](docs/) | 센서 배선 및 API 문서 |
