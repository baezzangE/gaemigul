# gaemigul — 배짱이 IoT 센서 데이터 수집 (하드웨어팀)

동아리방 **B1-308**의 소음·조도·움직임·온습도를 라즈베리파이 4대로 측정해서, LattePanda(이하 **판다**)의 API 서버로 보내 MySQL에 저장하는 레포입니다. 대시보드팀은 이 판다 API에서 데이터를 읽어 갑니다.

| 팀 | 레포 | 하는 일 |
| --- | --- | --- |
| IoT(하드웨어)팀 | **gaemigul** (이 레포) | 센서 수집, 판다 API 제공, DB 저장 |
| 모니터링(대시보드)팀 | zzangboard | 판다 API를 읽어 모니터링 대시보드 표시 |
| 홈페이지팀 | baezzang-age | 동아리 홈페이지 |

- API 명세서 (대시보드팀용, 예시·주의할 점 포함): https://claude.ai/artifact/U9BdhNnxaZGwpifgrNwuYq
- API 요약: [docs/api-spec.md](docs/api-spec.md)
- 현재 버전: **v2** (2026-12-01, API v2.1.0). 파이는 데이터를 저장하지 않고 판다로 바로 보냅니다.

---

## 목차

1. [시스템 구성](#1-시스템-구성)
2. [장치와 배선](#2-장치와-배선)
3. [네트워크](#3-네트워크)
4. [폴더 구조](#4-폴더-구조)
5. [데이터 명세](#5-데이터-명세)
6. [라즈베리파이 수집기](#6-라즈베리파이-수집기)
7. [판다 서버](#7-판다-서버)
8. [아두이노 펌웨어](#8-아두이노-펌웨어)
9. [배포와 운영](#9-배포와-운영)
10. [새 파이 설정하기](#10-새-파이-설정하기)
11. [문제 해결](#11-문제-해결)
12. [비밀값 관리](#12-비밀값-관리)
13. [변경 이력](#13-변경-이력)

---

## 1. 시스템 구성

```
[센서] ──아두이노(USB 시리얼)──┐
[센서] ──GPIO 직결──────────────┤
                                ▼
                    라즈베리파이 수집기 (4대)
                     · 1~10초마다 측정
                     · RAM 큐 → HTTP POST (1초마다)
                     · 판다가 끊기면 RAM에 최대 24시간 보관
                                │  POST /api/v1/readings (쓰기용 키)
                                ▼
                    판다 SEMTLE-PANDA (192.168.0.95)
                     · FastAPI bezzangi-api :8000
                     · MySQL 8.4 DB bezzangi (1년 보관)
                                │  GET /api/v1/room/latest, /room ... (읽기용 키)
                                ▼
                    대시보드 백엔드 (같은 판다, 127.0.0.1:8000)
```

- 파이에는 센서 데이터를 **파일로 저장하지 않습니다.** 보내기 전까지 RAM에만 둡니다.
- 여러 파이의 데이터는 판다 DB의 한 테이블(`sensor_readings`)에 모입니다. 한 행 = 한 장치의 한 번 측정입니다.
- DB에는 장치별 원본 행을 그대로 저장하고, API의 `/room` 경로가 4대를 1초마다 한 줄로 합쳐 내보냅니다 ([7. 판다 서버](#7-판다-서버)).
- 판단값(재실 여부 등)은 DB에 저장하지 않고 대시보드에서 계산합니다.

## 2. 장치와 배선

| device_id | 호스트 | 센서 | 연결 방식 | 주기 | 보내는 필드 | 수집기 코드 |
| --- | --- | --- | --- | --- | --- | --- |
| pi-node-01 | SEMTLE-PI1 | 아날로그 사운드 모듈 | 아두이노 Uno(CH340 호환) → USB | 1초 | `noise` | `node/serial/` |
| pi-node-02 | SEMTLE-PI2 | 조도 TEMT6000 | 아두이노 Uno → USB | 5초 | `illuminance` | `node/serial/` |
| pi-node-03 | SEMTLE-PI3 | PIR 인체 감지 | 파이 GPIO 직결 | 1초 | `motion` | `node/pir/` |
| pi-node-04 | SEMTLE-PI4 | DHT11 온습도 | 파이 GPIO 직결 (커널 dht11 오버레이) | 10초 | `temperature`, `humidity` | `node/dht11/` |

네 대 모두 동아리방 B1-308 안의 서로 다른 자리에 설치합니다.

### 배선

| 노드 | 센서 핀 | 연결 위치 |
| --- | --- | --- |
| pi-node-01 | `+` / `−` / `S` | 아두이노 5V / GND / **A2** |
| pi-node-02 | 신호 | 아두이노 **A0** |
| pi-node-03 | `S` | 파이 물리 11번 핀 (**GPIO17**), 풀다운 입력 |
| pi-node-04 | `+` / `−` / `S` | 파이 물리 1번 (3.3V) / 물리 9번 (GND) / 물리 7번 (**GPIO4**). 모듈 기판에 풀업 저항 있음 |

- 파이 GPIO는 3.3V입니다. 5V 신호를 GPIO에 바로 넣지 마세요.
- 아두이노 펌웨어의 핀 배정: DHT D2, PIR D3, 조도 A0, 사운드 A2 (`firmware/sensor_node/config.h`). 지금은 노드마다 센서 하나만 켜서 씁니다.

## 3. 네트워크

| 장치 | 주소 | 비고 |
| --- | --- | --- |
| 공유기 | 192.168.0.1 | Wi-Fi `308LAB` |
| 판다 | 192.168.0.95 (유선) | Tailscale `100.127.224.86` |
| pi-node-01 | 192.168.0.3 | 고정 IP |
| pi-node-02 | 192.168.0.4 | 공유기 DHCP 예약 |
| pi-node-03 | 192.168.0.5 | 고정 IP |
| pi-node-04 | 192.168.0.6 | 고정 IP |

- 계정은 판다·파이 모두 `zzang`입니다.
- 윈도우 노트북은 `.local` 이름을 못 찾는 경우가 있어서 **IP로 접속**합니다. 수집기 설정도 판다 주소를 IP(`http://192.168.0.95:8000`)로 씁니다.
- 파이는 **Wi-Fi 절전을 꺼야** 합니다. 켜져 있으면 SSH와 전송이 끊깁니다 ([10. 새 파이 설정하기](#10-새-파이-설정하기)).
- MySQL(3306)은 판다 안(`127.0.0.1`)에서만 열려 있고, 밖에는 API(8000)만 열려 있습니다.

## 4. 폴더 구조

```
gaemigul/
├── README.md
├── .gitignore
├── docs/
│   └── api-spec.md                 API 요약 (전체는 명세서 링크)
├── firmware/                       아두이노 (pi-node-01, 02)
│   ├── sensor_node/
│   │   ├── sensor_node.ino         통합 펌웨어 (노드 공용)
│   │   └── config.h                업로드할 노드의 설정 (configs/에서 복사)
│   └── configs/
│       ├── pi-node-01.h            소음, 1초
│       └── pi-node-02.h            조도, 5초, 10ms 샘플링
├── node/                           라즈베리파이 수집기
│   ├── sender.py                   공용 전송 모듈 (4대 공통)
│   ├── serial/collector.py         아두이노 시리얼 수집기 (pi-node-01, 02)
│   ├── pir/collector.py            PIR GPIO 수집기 (pi-node-03)
│   ├── dht11/collector.py          DHT11 수집기 (pi-node-04)
│   ├── config/pi-node-01~04.yaml   노드별 설정
│   ├── bezzangi-collector.service  systemd 서비스 (4대 공통)
│   └── requirements.txt
├── server/                         판다
│   ├── app.py                      FastAPI (API v2.1.0)
│   ├── db.py                       MySQL 연결 (.env에서 설정 읽음)
│   ├── requirements.txt
│   ├── bezzangi-api.service        systemd 서비스
│   ├── .env.example                .env 예시 (실제 .env는 커밋 금지)
│   └── sql/
│       ├── schema.sql              현재 DB 구조 전체 + devices 4행
│       └── panda_v2.sql            v1 → v2 변경 SQL (기록용)
└── tools/
    ├── deploy_node.sh              파이 한 대에 수집기 배포·재시작
    └── collect_from_devices.sh     장치에서 직접 고친 파일을 레포로 모으기
```

장치 안에서는 폴더 없이 평평하게 둡니다.

| 장치 | 위치 | 레포 파일 |
| --- | --- | --- |
| 파이 | `~/bezzangi/collector/collector.py` | `node/<serial\|pir\|dht11>/collector.py` |
| 파이 | `~/bezzangi/collector/sender.py` | `node/sender.py` |
| 파이 | `~/bezzangi/collector/config.yaml` | `node/config/pi-node-0X.yaml` |
| 파이 | `/etc/systemd/system/bezzangi-collector.service` | `node/bezzangi-collector.service` |
| 파이 | `~/bezzangi/collector/.env` | 없음 (쓰기용 키, 커밋 금지) |
| 파이 1·2 | `~/bezzangi/firmware/sensor_node/` | `firmware/sensor_node/` |
| 판다 | `~/Team_IoT/server/` | `server/` |

## 5. 데이터 명세

### 파이 → 판다 (POST 한 줄)

```json
{"device_id":"pi-node-01","seq":2664,"measured_at":"2026-12-01T19:45:13.982+09:00","noise":135}
```

- 본문은 `{"readings":[ ... ]}`, 한 번에 1~500줄, 헤더 `X-API-Key: <쓰기용 키>`
- **그 노드의 센서 필드만** 보냅니다. 센서 읽기에 실패하면 필드를 빼지 않고 `null`로 보냅니다.
- 판다는 빠진 센서 필드를 NULL로 저장합니다. `devices.sensors`에 없는 센서 필드에 값이 있으면 422로 거절합니다.
- 같은 `(device_id, measured_at)`이 다시 오면 중복으로 무시합니다. 그래서 재전송해도 두 번 저장되지 않습니다.

### 필드

| 필드 | 형식 | 범위 | 의미 |
| --- | --- | --- | --- |
| `device_id` | 문자열 | 최대 32자 | 장치 ID, `devices` 표에 등록된 것만 |
| `seq` | 정수 | 0 ~ 4294967295 | 수집기(시리얼 노드는 아두이노)가 켜진 뒤 0부터 1씩 증가. 재시작하면 0부터 |
| `measured_at` | ISO 8601 | 시간대 필수 | 측정 시각 KST, 밀리초 3자리. DB는 `DATETIME(3)` |
| `noise` | 정수 | 0 ~ 1023 | 소음 ADC 원본값의 1초 최댓값 (dB 아님) |
| `illuminance` | 정수 | 0 ~ 1023 | 조도 ADC 원본값의 5초 평균, 클수록 밝음 (lux 아님) |
| `motion` | true / false | — | 1초 구간에 한 번이라도 감지되면 true. 파이 부팅 후 60초는 null (PIR 안정화) |
| `temperature` | 실수 | -10 ~ 60 | 온도 °C, 소수 1자리 |
| `humidity` | 실수 | 0 ~ 100 | 습도 %, 소수 1자리 |
| `alcohol` | 정수 | 0 ~ 65535 | 후순위 센서, 지금은 항상 null |

참고 값 (2026-12-01 측정): 조도는 실내등 아래 약 150, 가리면 0, 손전등을 비추면 약 1000. 소음은 조용할 때 약 80~130.

### DB 테이블

- `sensor_readings`: `id`, `device_id`, `seq`, `measured_at` DATETIME(3), `received_at`, 센서 칼럼 6개. `UNIQUE(device_id, measured_at)`, `measured_at` 인덱스
- `devices`: `device_id`, `location`, `sensors`(쉼표 구분), `interval_sec`, `note`, `created_at`
- 1년 지난 행은 이벤트 `ev_purge_old_readings`가 매일 03:10에 1만 줄씩 나눠 지웁니다.
- 하루 행 수: 1초 노드 약 86,400, 5초 노드 약 17,280, 10초 노드 약 8,640. 1년이면 약 7천만 행, 약 11GB입니다.

## 6. 라즈베리파이 수집기

### 동작

| 노드 | 읽는 방법 | 한 줄을 만드는 규칙 |
| --- | --- | --- |
| 시리얼 (01·02) | 아두이노가 보내는 JSON 한 줄을 읽음 | 아두이노 값 그대로 범위 검사, 깨진 줄은 버림, USB가 빠지면 5초마다 재연결 |
| PIR (03) | 0.1초마다 GPIO 확인 | 1초 안에 HIGH가 한 번이라도 있으면 true, 읽기 실패만 있으면 null, 부팅 후 60초는 null |
| DHT11 (04) | `/sys/bus/iio/devices/*/in_temp_input` 등 | 시작할 때 예열 읽기 1회 버림, 10초 경계(:00, :10…)에 측정, 실패하면 2.1초 간격 재시도 후 null |

공통:
- NTP 시간 동기화가 확인되기 전에는 보내지 않습니다 (파이에 RTC가 없어서 부팅 직후 시간이 틀림).
- 측정한 줄은 RAM 큐에 넣고, `sender.py`가 1초마다 쌓인 만큼 보냅니다.
- 로그는 60초마다 전송 요약 한 줄만 남깁니다. 상태가 바뀔 때(끊김, 복구, 거부)는 바로 남깁니다.

### 전송 규칙 (`node/sender.py`)

| 응답 | 동작 |
| --- | --- |
| 201 | 큐에서 제거 |
| 400 / 422 | 한 줄씩 다시 보내 거부된 줄만 버리고 로그. 연속 10줄 거부면 데이터가 아니라 서버 문제로 보고, 버리지 않고 60초 뒤 재시도 |
| 401 / 403 | 5분마다 재시도. 재시도할 때 `.env`를 다시 읽어서 키를 고치면 재시작 없이 이어짐 |
| 5xx · 연결 실패 · 타임아웃 | 1 → 2 → 4 → 8 → 10초 간격으로 재시도 |

- 끊긴 동안 최대 **24시간치**(`buffer_hours`)를 RAM에 보관하고, 복구되면 오래된 것부터 500줄씩 보냅니다. 24시간이 넘은 줄은 버립니다.
- 끊긴 상태에서 **파이가 재부팅되거나 전원이 꺼지면** RAM에 있던 데이터는 사라집니다.
- 수집기를 멈출 때(SIGTERM) 남은 줄을 5초 동안 보내 보고 종료합니다.

### 설정 (`node/config/pi-node-0X.yaml`)

| 키 | 기본값 | 설명 |
| --- | --- | --- |
| `device_id` | — | 장치 ID |
| `sensors` | — | 시리얼 노드에서 보낼 센서 필드 (01 `[noise]`, 02 `[illuminance]`) |
| `serial_port` | — | 아두이노 고정 경로 `/dev/serial/by-id/...` |
| `interval_sec` | 노드별 | PIR·DHT11 측정 주기 (시리얼 노드는 펌웨어 `INTERVAL_MS`가 주기) |
| `api_url` | — | `http://192.168.0.95:8000` |
| `env_file` | — | `~/bezzangi/collector/.env` |
| `send_interval_sec` | 1 | 평소 전송 간격 |
| `batch_size` | 500 | 한 번에 보내는 최대 줄 수 (API 최대 500) |
| `max_retry_sec` | 10 | 연결 실패 시 재시도 간격 최대값 |
| `buffer_hours` | 24 | 끊겼을 때 RAM 보관 시간 |
| `max_buffer_lines` | 200000 | 메모리 보호용 상한 |

pi-node-04는 판다 전송 설정이 `upload:` 아래에 있습니다.

### 자주 쓰는 명령 (파이에서)

```bash
systemctl status bezzangi-collector
journalctl -u bezzangi-collector -f
journalctl -u bezzangi-collector --since "-10min" --no-pager | grep -E '실패|복구|요약|버림'
sudo systemctl restart bezzangi-collector
```

## 7. 판다 서버

| 항목 | 내용 |
| --- | --- |
| 위치 | `/home/zzang/Team_IoT/server/` |
| 실행 | `.venv/bin/uvicorn app:app --host 0.0.0.0 --port 8000` (서비스 `bezzangi-api`) |
| 가상환경 | `~/Team_IoT/server/.venv` (`requirements.txt`) |
| DB | MySQL 8.4, DB `bezzangi`, 앱 계정 `bezzangi_app`, 3306은 127.0.0.1에서만 |
| 설정 | `~/Team_IoT/server/.env` (DB 접속 정보, `API_WRITE_KEY`, `API_READ_KEY`) |
| API 문서 화면 | `http://192.168.0.95:8000/docs` (오른쪽 위 Authorize에 키 입력) |

### API

| 메서드 · 경로 | 키 | 용도 |
| --- | --- | --- |
| `POST /api/v1/readings` | 쓰기용 | 파이 → 판다 |
| `GET /api/v1/readings/latest?device_id=` | 읽기용 | 장치별 최신 1행 |
| `GET /api/v1/readings?device_id=&from=&to=&limit=` | 읽기용 | 기간 조회, 오래된 순, limit 최대 10000 |
| `GET /api/v1/devices` | 읽기용 | 장치 목록, `sensors`, `interval_sec` |
| `GET /api/v1/health` | 읽기용 | 서버·DB 상태, 장치별 마지막 측정·수신 시각 |
| `GET /api/v1/room/latest` | 읽기용 | 방 전체 현재 상태 한 줄 (대시보드 추천) |
| `GET /api/v1/room?from=&to=&step=` | 읽기용 | 방 전체를 step초(기본 1초)마다 한 줄로 기간 조회 |

- 대시보드는 같은 판다의 **백엔드**에서 `http://127.0.0.1:8000`으로 부릅니다. 브라우저에서 직접 부르면 CORS 사전 확인이 405로 막힙니다.
- DB 오류는 503으로 돌려줘서 파이가 재시도하게 합니다.

### 방 전체 한 줄 (`/room`, v2.1.0)

장치마다 주기가 달라서 DB 행에는 그 장치 센서 칸만 차 있습니다. `/room`은 4대의 값을 시간 칸(기본 1초)으로 합쳐, 다섯 센서가 모두 들어간 한 줄을 만듭니다.

```json
{"room": {"time": "2026-12-01T21:25:04+09:00", "noise": 75, "illuminance": 114, "motion": true,
          "temperature": 21.0, "humidity": 57.4, "missing": []}}
```

| 센서 | 칸 안에 값이 여러 개 | 칸 안에 값이 없음 | 가장 최근 값을 쓰는 한계 (`interval_sec` × 3) |
| --- | --- | --- | --- |
| `noise` | 최댓값 | 가장 최근 값 | 3초 |
| `motion` | 하나라도 true면 true | 가장 최근 값 | 3초 |
| `illuminance` | 평균 | 가장 최근 값 | 15초 |
| `temperature`, `humidity` | 평균 | 가장 최근 값 | 30초 |

- 한계보다 오래된 값은 지어내지 않고 `null`로 두고, 그 센서 이름을 `missing`에 넣습니다.
- 파이 전송 지연을 고려해 지금보다 2초 전까지만 만듭니다. `time`은 칸이 시작하는 시각입니다.
- `step`: 1, 5, 10, 30, 60, 300, 600, 3600. 한 번에 최대 10000줄 (1초 칸 약 2시간 46분, 60초 칸 약 6.9일).

### 자주 쓰는 명령 (판다에서, zzang 계정)

```bash
systemctl status bezzangi-api mysql
journalctl -u bezzangi-api -n 30 --no-pager
sudo mysql bezzangi -e "SELECT device_id, COUNT(*) n, MAX(measured_at) last FROM sensor_readings WHERE measured_at > NOW() - INTERVAL 1 MINUTE GROUP BY device_id;"
sudo mysqldump --single-transaction --routines --events bezzangi > ~/bezzangi_backup_$(date +%F).sql
```

1분 기준 정상 행 수: pi-node-01·03 약 60, 02 약 12, 04 약 6.

### MySQL을 다시 설치했을 때

1. `sudo install -d -o mysql -g mysql -m 750 /var/lib/mysql-files` (이 폴더가 없으면 MySQL이 시작하지 못하고 API도 같이 멈춤)
2. DB `bezzangi`와 계정 `bezzangi_app`을 만들고 `.env`의 비밀번호와 맞춤
3. `sudo mysql bezzangi < sql/schema.sql` (테이블, 프로시저, 이벤트, devices 4행)
4. `sudo mysql -e "SHOW VARIABLES LIKE 'event_scheduler';"`가 `ON`인지 확인 (1년 자동 삭제에 필요)
5. `sudo systemctl restart bezzangi-api`

판다는 여러 팀이 같이 쓰는 장비라서, MySQL 재설치나 재부팅처럼 다른 서비스에 영향을 주는 작업은 미리 공유합니다.

## 8. 아두이노 펌웨어

pi-node-01·02의 아두이노는 같은 펌웨어(`sensor_node.ino`)를 쓰고, `config.h`만 노드마다 다릅니다. 출력은 9600bps로 한 줄에 JSON 하나입니다.

```json
{"seq":3,"temperature":null,"humidity":null,"illuminance":null,"noise":88,"motion":null,"err":[]}
```

| 노드 | `config.h` 주요 값 | 계산 |
| --- | --- | --- |
| pi-node-01 | `ENABLE_SOUND 1`, `INTERVAL_MS 1000UL` | 쉬지 않고 읽은 값의 1초 최댓값 |
| pi-node-02 | `ENABLE_LIGHT 1`, `INTERVAL_MS 5000UL`, `LIGHT_SAMPLE_MS 10UL`, `LIGHT_INVERT 0` | 10ms마다 읽은 값(약 500개)의 5초 평균 |

업로드 (해당 파이에서):

```bash
sudo systemctl stop bezzangi-collector
cp ~/bezzangi/firmware/configs/pi-node-01.h ~/bezzangi/firmware/sensor_node/config.h
arduino-cli compile --fqbn arduino:avr:uno ~/bezzangi/firmware/sensor_node
arduino-cli upload -p /dev/serial/by-id/<아두이노 경로> --fqbn arduino:avr:uno ~/bezzangi/firmware/sensor_node
sudo systemctl start bezzangi-collector
```

- 수집기가 시리얼 포트를 잡고 있으면 업로드가 안 되니 먼저 멈춥니다.
- 시리얼 포트를 열면 아두이노가 재시작돼서 `seq`가 0부터 다시 시작합니다.

## 9. 배포와 운영

### 파이에 수집기 배포 (맥 또는 같은 공유기의 컴퓨터에서)

```bash
cd gaemigul
bash tools/deploy_node.sh 1      # 1~4
```

레포의 `node/` 파일을 그 파이로 복사하고(설정은 `config.yaml`로 이름 바꿈), 문법 확인 → 서비스 설치 → 재시작 → 상태와 최근 로그를 보여 줍니다. `.env`는 건드리지 않습니다. 비밀번호를 여러 번 묻는 게 번거로우면 `ssh-copy-id zzang@<파이 IP>`로 SSH 키를 등록합니다.

### 장치에서 직접 고친 파일을 레포로 모으기

```bash
bash tools/collect_from_devices.sh
```

파이1의 펌웨어, 파이2의 `config.h`, 판다의 `db.py`·`requirements.txt`·서비스 파일·DB 구조(`schema.sql`)를 레포로 가져옵니다.

### 작업 규칙

- 코드는 레포에서 고치고 `deploy_node.sh`로 배포합니다. 장치에서 직접 고쳤으면 `collect_from_devices.sh`로 레포에 반영합니다.
- 코드를 붙여넣어 만든 파일은 `py_compile`과 지문(빈 줄·줄 끝 공백을 뺀 md5)을 둘 다 확인합니다. 붙여넣다 한 글자가 빠져도 문법은 통과할 수 있습니다.
  ```bash
  grep -v '^[[:space:]]*$' 파일 | sed 's/[[:space:]]*$//' | md5sum
  ```
- main에 바로 올리지 않고 브랜치 → PR로 올립니다.

## 10. 새 파이 설정하기

파이 OS는 Raspberry Pi OS (Debian 기반, 64비트)입니다. 아래는 파이에서 실행합니다.

1. **접속**: `ssh zzang@<IP>`. Wi-Fi가 안 잡히면 모니터·키보드를 연결해 `sudo nmcli --ask dev wifi connect 308LAB`
2. **Wi-Fi 절전 끄기** (안 하면 SSH가 끊김)
   ```bash
   nmcli -f NAME,DEVICE con show
   sudo nmcli con modify "<wlan0 연결 이름>" 802-11-wireless.powersave 2
   sudo iw dev wlan0 set power_save off
   iw dev wlan0 get power_save
   ```
3. **업데이트·시간**
   ```bash
   sudo apt update && sudo apt full-upgrade -y
   sudo timedatectl set-timezone Asia/Seoul
   sudo timedatectl set-ntp true
   timedatectl
   ```
   `System clock synchronized: yes`가 나와야 합니다.
4. **파이썬 환경·폴더**
   ```bash
   sudo apt install -y python3-venv git
   python3 -m venv ~/bezzangi-venv
   ~/bezzangi-venv/bin/pip install pyyaml pyserial
   mkdir -p ~/bezzangi/collector
   ```
   PIR 노드는 `lgpio`도 가상환경에서 import되어야 합니다 (`~/bezzangi-venv/bin/python -c "import lgpio"`로 확인, pi-node-03 가상환경 구성 참고). 계정 그룹 확인: 시리얼 노드는 `dialout`, GPIO 노드는 `gpio` (`groups`, 없으면 `sudo usermod -aG <그룹> zzang` 후 다시 접속).
5. **노드별 준비**
   - 시리얼 노드: `arduino-cli`와 `arduino:avr` 코어 설치, 아두이노 고정 경로 확인 `ls -l /dev/serial/by-id/`
   - DHT11 노드: `/boot/firmware/config.txt`에 `dtoverlay=dht11,gpiopin=4` 추가 후 재부팅
6. **쓰기용 키 받기** (화면·대화에 키가 나오지 않음)
   ```bash
   (umask 077; ssh zzang@192.168.0.95 "grep '^API_WRITE_KEY=' ~/Team_IoT/server/.env" > ~/bezzangi/collector/.env)
   grep -c '^API_WRITE_KEY=.' ~/bezzangi/collector/.env
   ```
7. **판다에 장치 등록**: 새 `device_id`라면 판다 `devices` 표에 `sensors`, `interval_sec`와 함께 추가합니다.
8. **배포**: 레포에 `node/config/pi-node-0X.yaml`을 만들고, `tools/deploy_node.sh`에 IP와 종류를 추가한 뒤 실행합니다.

## 11. 문제 해결

| 증상 | 원인 | 해결 |
| --- | --- | --- |
| SSH가 자꾸 끊김 | Wi-Fi 절전 모드 | [10](#10-새-파이-설정하기)의 2번 |
| 수집기는 active인데 판다에 안 들어옴, 로그에 `NTP 미동기화` | 시간 동기화 전 | 잠시 기다리기. 계속되면 `timedatectl`, 네트워크 확인 |
| 로그에 `전송 실패 [None] Connection refused` | 판다 API가 꺼져 있음 | 판다 `systemctl status bezzangi-api mysql` |
| 로그에 `Network is unreachable` | 파이 Wi-Fi 끊김 | 복구되면 자동으로 이어서 전송 |
| 로그에 `인증 실패 [401]` | `.env`의 키가 틀림 | [10](#10-새-파이-설정하기)의 6번으로 다시 받기 (재시작 불필요) |
| 로그에 `거부한 줄 버림 [422]` | 범위 밖 값, 미등록 장치, 다른 노드의 센서 필드 | 메시지의 `detail` 확인, config의 `sensors`·`device_id` 확인 |
| 판다 재부팅 뒤 API가 안 켜짐 | MySQL 재설치로 `/var/lib/mysql-files`가 사라짐 | [7](#7-판다-서버)의 "MySQL을 다시 설치했을 때" 1번 |
| 아두이노 업로드 실패 | 수집기가 시리얼 포트를 쓰는 중 | `sudo systemctl stop bezzangi-collector` 후 업로드 |
| DHT11 로그에 `EIO: Input/output error` | DHT11 읽기가 가끔 실패함 | 자동 재시도. 한 주기 안에 계속 실패하면 그 줄만 null |
| `REMOTE HOST IDENTIFICATION HAS CHANGED` | 같은 IP를 예전에 다른 기기가 씀 | `ssh-keygen -R <IP>` 후 다시 접속 |
| 판다에서 `~/Team_IoT`가 없다고 나옴 | 터미널이 root로 열려 있음 (`~` = `/root`) | `/home/zzang/...` 경로를 쓰거나 zzang 계정으로 작업 |
| 판다 브라우저로 받은 파일이 안 보임 | 데스크톱이 root라 `/root/Downloads`에 저장됨 | `sudo cp` 후 `sudo chown zzang:zzang <파일>` |

## 12. 비밀값 관리

- `.env`(쓰기용·읽기용 키, DB 비밀번호)는 **커밋하지 않습니다** (`.gitignore`에 포함). 판다 설정 예시는 `server/.env.example`에 있습니다.
- 파이에는 쓰기용 키만, 대시보드 서버에는 읽기용 키만 둡니다. 권한은 `chmod 600`입니다.
- 키는 대화·깃허브·노션에 적지 않고, 판다에서 ssh로 바로 파일에 받거나 DM으로 전달합니다.
- 읽기용 키는 조회만 가능해서 노출돼도 데이터가 바뀌지는 않지만, 센서 데이터를 누구나 볼 수 있게 됩니다.

## 13. 변경 이력

| 날짜 | 버전 | 내용 |
| --- | --- | --- |
| 2026-12-01 | v2.1 | API v2.1.0: `/room/latest`, `/room` 추가. 4대를 1초(또는 step초)마다 한 줄로 합치고, 느린 센서는 가장 최근 값으로 채움 (`interval_sec` × 3 넘으면 null + `missing`) |
| 2026-12-01 | v2 | 파이는 저장 없이 판다로 바로 전송 (RAM 24시간 버퍼), 업로더 서비스 제거. 주기를 노드별로 변경 (1/5/1/10초). `measured_at` 밀리초. 파이는 자기 센서 필드만 전송. API v2.0.0 (`devices.sensors`·`interval_sec`, 다른 노드 센서 값 422). 1년 자동 삭제. 공용 `sender.py`, 레포 구조 정리 |
| 2026-11-28 ~ 11-30 | v1 | 파이 수집기가 `~/bezzangi/data/YYYY-MM-DD.jsonl`에 저장하고 업로더가 10초 주기로 판다에 POST. 판다 FastAPI + MySQL 구성 |
