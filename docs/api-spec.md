# API 요약 (v2.1.0, 2026-12-30)

전체 명세서(대시보드팀용, 예시·주의할 점 포함): https://claude.ai/artifact/U9BdhNnxaZGwpifgrNwuYq

통합 Pi 한 대가 센서 그룹별로 기존 네 장치 ID를 사용한다. 소음과 조도는 같은 Arduino의 순번을 공유한다.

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

POST 한 줄 (그 노드의 센서 필드만, 읽기 실패는 null):

```json
{"device_id":"pi-node-01","seq":2664,"measured_at":"2026-12-01T19:45:13.982+09:00","noise":-34.2,"noise_unit":"dBFS"}
```

- `measured_at`: ISO 8601 + 시간대 필수, 밀리초까지 저장 (`DATETIME(3)`)
- 같은 `(device_id, measured_at)`은 중복으로 무시
- `devices.sensors`에 없는 센서 필드에 값이 있으면 422 (null이면 무시)
- GET 응답은 모든 센서 칼럼을 돌려주고, 그 장치에 없는 센서는 null

| 필드 | 형식 | 장치 | 의미 |
| --- | --- | --- | --- |
| `noise` | 소수 1자리 | pi-node-01 | 0.5초 RMS 레벨. 구형 ADC 값은 0~1023 정수 |
| `noise_unit` | 문자열 | pi-node-01 | `dBFS`는 ADC 기준 상대 레벨, `dB SPL`은 보정한 음압 추정치, `adc`는 구형 최댓값 |
| `illuminance` | 0~1023 정수 | pi-node-02 | 50ms 간격 조도 ADC 값 10개의 0.5초 평균 (lux 아님, 클수록 밝음) |
| `motion` | true/false | pi-node-03 | 0.5초 구간에 한 번이라도 감지되면 true, 부팅 후 60초는 null |
| `temperature` | -10~60 실수 | pi-node-04 | 온도 °C |
| `humidity` | 0~100 실수 | pi-node-04 | 습도 % |
| `alcohol` | 0~65535 정수 | 없음 | 후순위 센서, 항상 null |

소음값이 없는 GET 응답은 `noise_unit`도 null이다. 구형 POST에서 단위를 생략하면 `adc`로 처리한다. 서로 다른 단위의 값은 별도 시계열로 표시한다.
