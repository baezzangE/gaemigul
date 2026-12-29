#include "config.h"

static_assert(LIGHT_SAMPLE_MS * LIGHT_SAMPLE_COUNT == REPORT_INTERVAL_MS,
              "One report must contain exactly one light sample window");

unsigned long seq = 0;
unsigned long lastLightSample;
unsigned long lightSum = 0;
unsigned int lightCount = 0;
uint32_t soundSum = 0;
uint64_t soundSquares = 0;
uint16_t soundCount = 0;

void setup() {
  Serial.begin(SERIAL_BAUD);
  lastLightSample = millis();
  analogRead(SOUND_PIN);
}

void sampleLight() {
  // ADC 채널을 바꿀 때 첫 변환값은 버린다.
  analogRead(LIGHT_PIN);
  int value = analogRead(LIGHT_PIN);
#if LIGHT_INVERT
  value = 1023 - value;
#endif
  lightSum += value;
  lightCount++;
  analogRead(SOUND_PIN);
}

void report() {
  Serial.print(F("{\"seq\":"));
  Serial.print(seq++);
  Serial.print(F(",\"noise_rms\":"));
  // DC 바이어스를 제거한 RMS. 정수로 분산의 분자를 먼저 구해 작은 진폭도 보존한다.
  if (soundCount >= 2) {
    const uint64_t numerator = soundSquares * soundCount - uint64_t(soundSum) * soundSum;
    Serial.print(sqrt(float(numerator)) / soundCount, 4);
  } else {
    Serial.print(F("null"));
  }
  soundSum = 0;
  soundSquares = 0;
  soundCount = 0;

  // 50ms 간격의 유효한 조도 샘플 10개를 반올림해 정수로 보낸다.
  Serial.print(F(",\"illuminance\":"));
  Serial.print((lightSum + LIGHT_SAMPLE_COUNT / 2) / LIGHT_SAMPLE_COUNT);
  lightSum = 0;
  lightCount = 0;
  Serial.println(F("}"));
}

void loop() {
  const unsigned long now = millis();
  if (now - lastLightSample >= LIGHT_SAMPLE_MS) {
    // 지연으로 놓친 샘플을 한꺼번에 읽지 않는다.
    lastLightSample += LIGHT_SAMPLE_MS;
    if (now - lastLightSample >= LIGHT_SAMPLE_MS) {
      lastLightSample = now;
    }
    sampleLight();
    if (lightCount == LIGHT_SAMPLE_COUNT) {
      report();
    }
  }
  const unsigned int sound = analogRead(SOUND_PIN);
  soundSum += sound;
  soundSquares += uint32_t(sound) * sound;
  soundCount++;
}
