// 파일: ~/bezzangi/firmware/sensor_node/config.h
// 노드별 설정 — 이 노드: pi-node-02 (SEMTLE-PI2), 조도 센서만 사용
// 1 = 사용, 0 = 사용 안 함 (사용 안 하는 센서 값은 항상 null로 출력)

#pragma once

// ---- 사용할 센서 ----
#define ENABLE_DHT    0   // 온습도 DHT11 (D2)
#define ENABLE_PIR    0   // 인체 감지 PIR (D3)
#define ENABLE_LIGHT  1   // 조도 TEMT6000/포토셀 (A0)
#define ENABLE_SOUND  0   // 아날로그 사운드 (A2)

// ---- 핀 배정 (명세 3단계 기준, 바꾸지 않기) ----
#define DHT_PIN    2
#define PIR_PIN    3
#define LIGHT_PIN  A0
#define SOUND_PIN  A2

// ---- 조도 방향 ----
// 손으로 가렸을 때 값이 커지면 1로 바꿔서 1023 - 값으로 뒤집기 (클수록 밝음이 되게)
// pi-node-02: TEMT6000(#31) 측정 결과 가리면 0, 손전등이면 약 1000 → 0 유지
#define LIGHT_INVERT  0

// ---- 주기 ----
#define INTERVAL_MS       5000UL  // 측정·출력 주기 5초 (pi-node-02 조도)
#define PIR_CHECK_MS       100UL  // PIR 확인 간격 0.1초
#define LIGHT_SAMPLE_MS     10UL  // 조도 읽기 간격 10ms (5초 동안 약 500번 → 평균)

