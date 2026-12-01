// 파일: ~/bezzangi/firmware/sensor_node/sensor_node.ino
// 배짱이 센서 노드 통합 펌웨어
// 10초마다 USB 시리얼(9600bps)로 JSON 한 줄 출력 (명세 4-1)
//   {"seq":0,"temperature":null,"humidity":null,"illuminance":null,"noise":88,"motion":null,"err":[]}
// - seq: 출력할 때마다 1씩 증가, 재시작하면 0부터
// - 사용 안 하는 센서(config.h에서 0)는 항상 null
// - temperature/humidity: 10초마다 1번 읽기, 실패하면 null + err에 "dht"
// - illuminance: 0.1초마다 읽은 값의 10초 평균 (0~1023, 클수록 밝음)
// - noise: 쉬지 않고 최대한 자주 읽은 값의 10초 최댓값 (0~1023)
// - motion: 0.1초마다 확인해서 10초 안에 한 번이라도 HIGH면 1, 아니면 0
// - delay() 없이 millis() 타이머만 사용
// - 아두이노 printf는 %f를 지원하지 않아서 실수는 Serial.print(값, 1)로 출력

#include "config.h"

#if ENABLE_DHT
#include <DHT.h>
DHT dht(DHT_PIN, DHT11);
#endif

// ---- 타이머 ----
unsigned long seq = 0;
unsigned long windowStart = 0;
unsigned long lastPirCheck = 0;
unsigned long lastLightSample = 0;

// ---- 10초 구간 집계값 ----
bool motionDetected = false;
int soundMax = 0;
unsigned long lightSum = 0;
unsigned int lightCount = 0;

void resetWindow() {
  motionDetected = false;
  soundMax = 0;
  lightSum = 0;
  lightCount = 0;
}

void printNull() {
  Serial.print(F("null"));
}

void report() {
#if ENABLE_DHT
  float h = dht.readHumidity();      // %RH
  float t = dht.readTemperature();   // °C
  bool dhtOk = !(isnan(h) || isnan(t));
#endif

  Serial.print(F("{\"seq\":"));
  Serial.print(seq);

  // temperature
  Serial.print(F(",\"temperature\":"));
#if ENABLE_DHT
  if (dhtOk) Serial.print(t, 1); else printNull();
#else
  printNull();
#endif

  // humidity
  Serial.print(F(",\"humidity\":"));
#if ENABLE_DHT
  if (dhtOk) Serial.print(h, 1); else printNull();
#else
  printNull();
#endif

  // illuminance (10초 평균, 반올림)
  Serial.print(F(",\"illuminance\":"));
#if ENABLE_LIGHT
  if (lightCount > 0) Serial.print((lightSum + lightCount / 2) / lightCount); else printNull();
#else
  printNull();
#endif

  // noise (10초 최댓값)
  Serial.print(F(",\"noise\":"));
#if ENABLE_SOUND
  Serial.print(soundMax);
#else
  printNull();
#endif

  // motion (10초 안에 한 번이라도 감지되면 1)
  Serial.print(F(",\"motion\":"));
#if ENABLE_PIR
  Serial.print(motionDetected ? 1 : 0);
#else
  printNull();
#endif

  // err (사용 중인데 읽기 실패한 센서 이름)
  Serial.print(F(",\"err\":["));
#if ENABLE_DHT
  if (!dhtOk) Serial.print(F("\"dht\""));
#endif
  Serial.println(F("]}"));

  seq++;
}

void setup() {
  Serial.begin(9600);
#if ENABLE_PIR
  pinMode(PIR_PIN, INPUT);
#endif
#if ENABLE_DHT
  dht.begin();
#endif
  windowStart = millis();
  lastPirCheck = windowStart;
  lastLightSample = windowStart;
  resetWindow();
}

void loop() {
  unsigned long now = millis();

#if ENABLE_SOUND
  // 사운드: 매 루프마다 읽어서 최댓값 갱신 (0.1ms 간격 정도)
  int s = analogRead(SOUND_PIN);
  if (s > soundMax) soundMax = s;
#endif

#if ENABLE_PIR
  // PIR: 0.1초마다 확인
  if (now - lastPirCheck >= PIR_CHECK_MS) {
    lastPirCheck += PIR_CHECK_MS;
    if (digitalRead(PIR_PIN) == HIGH) motionDetected = true;
  }
#endif

#if ENABLE_LIGHT
  // 조도: 0.1초마다 읽어서 합계 누적 (평균용)
  if (now - lastLightSample >= LIGHT_SAMPLE_MS) {
    lastLightSample += LIGHT_SAMPLE_MS;
    analogRead(LIGHT_PIN);                 // 채널을 바꾼 직후 첫 값은 부정확해서 버림
    int v = analogRead(LIGHT_PIN);
  #if LIGHT_INVERT
    v = 1023 - v;
  #endif
    lightSum += v;
    lightCount++;
  #if ENABLE_SOUND
    analogRead(SOUND_PIN);                 // 사운드 채널로 되돌린 첫 값도 버림
  #endif
  }
#endif

  // 10초마다 출력 (millis 오버플로에도 안전한 뺄셈 비교)
  if (now - windowStart >= INTERVAL_MS) {
    windowStart += INTERVAL_MS;
    report();
    resetWindow();
  }
}
