# API 요약 (v2.1.0, 2026-12-01)

전체 명세서(대시보드팀용, 예시·주의할 점 포함): https://claude.ai/artifact/U9BdhNnxaZGwpifgrNwuYq

- 주소: 판다 안 `http://127.0.0.1:8000`, 같은 공유기 `http://192.168.0.95:8000`, 문서 화면 `/docs`
- 인증: 헤더 `X-API-Key` (POST = 쓰기용 키, GET = 읽기용 또는 쓰기용 키)
- 대시보드는 판다 안의 백엔드에서 호출한다 (브라우저 직접 호출은 CORS로 막힘)

| 메서드 · 경로 | 용도 |
| --- | --- |
| `POST /api/v1/readings` | 파이 → 판다. 본문 `{"readings":[...]}`, 1~500줄, 응답 201 `{"inserted":n,"duplicates":m}` |
| `GET /api/v1/readings/latest?device_id=` | 장치별 최신 1행 |
| `GET /api/v1/readings?device_id=&from=&to=&limit=` | 기간 조회, 오래된 순, limit 최대 10000 |
| `GET /api/v1/devices` | 장치 목록, `sensors`, `interval_sec` |
| `GET /api/v1/health` | 서버·DB 상태, 장치별 마지막 측정·수신 시각 |
| `GET /api/v1/room/latest` | 방 전체 현재 상태 한 줄 (대시보드 추천) |
| `GET /api/v1/room?from=&to=&step=` | 방 전체를 step초(기본 1초)마다 한 줄로, 오래된 순, 최대 10000줄 |

POST 한 줄 (그 노드의 센서 필드만, 읽기 실패는 null):

```json
{"device_id":"pi-node-01","seq":2664,"measured_at":"2026-12-01T19:45:13.982+09:00","noise":135}
```

- `measured_at`: ISO 8601 + 시간대 필수, 밀리초까지 저장 (`DATETIME(3)`)
- 같은 `(device_id, measured_at)`은 중복으로 무시
- `devices.sensors`에 없는 센서 필드에 값이 있으면 422 (null이면 무시)
- GET 응답은 모든 센서 칼럼을 돌려주고, 그 장치에 없는 센서는 null

| 필드 | 형식 | 장치 | 의미 |
| --- | --- | --- | --- |
| `noise` | 0~1023 정수 | pi-node-01 | 소음 ADC 원본값의 1초 최댓값 (dB 아님) |
| `illuminance` | 0~1023 정수 | pi-node-02 | 조도 ADC 원본값의 5초 평균 (lux 아님, 클수록 밝음) |
| `motion` | true/false | pi-node-03 | 1초 구간에 한 번이라도 감지되면 true, 부팅 후 60초는 null |
| `temperature` | -10~60 실수 | pi-node-04 | 온도 °C |
| `humidity` | 0~100 실수 | pi-node-04 | 습도 % |
| `alcohol` | 0~65535 정수 | 없음 | 후순위 센서, 항상 null |

## 방 전체 한 줄 (`/room`)

```json
{"room": {"time": "2026-12-01T21:25:04+09:00", "noise": 75, "illuminance": 114, "motion": true,
          "temperature": 21.0, "humidity": 57.4, "missing": []}}
```

- 4대의 값을 시간 칸(기본 1초)으로 합친 한 줄. 칸 안에 여러 개면 소음 최댓값, 움직임 하나라도 true, 나머지 평균
- 칸 안에 값이 없는 센서는 가장 최근 값으로 채움. 그 값이 `interval_sec` × 3(소음·움직임 3초, 조도 15초, 온습도 30초)보다 오래됐으면 `null` + `missing`에 센서 이름
- 지금보다 2초 전까지만 만듦. `step`: 1, 5, 10, 30, 60, 300, 600, 3600
