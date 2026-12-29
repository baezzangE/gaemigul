# gaemigul 통합 센서 핀맵

Arduino Uno R3 (ATmega328P) 1대 + Raspberry Pi (40핀 GPIO) 1대 기준.
5V 우선 사용, 필요한 경우 3.3V 사용. 각 센서 전원 및 GND 핀은 개별 연결한다.

## 1. 전체 결선표

| 센서 | 연결 장치 | VCC (+) | GND (-) | Signal (S) |
|---|---|---|---|---|
| TEMT6000 조도 | Arduino | 5V | POWER 헤더 GND ① (5V 바로 아래) | A0 |
| Keyestudio Microphone | Arduino | 3.3V | POWER 헤더 GND ② (VIN 바로 위) | A2 |
| PYE_IR (KS0052) | Raspberry Pi | 물리 2번 (5V) | 물리 14번 (GND) | 물리 11번 (BCM GPIO17) |
| DHT11 온습도 | Raspberry Pi | 물리 1번 (3.3V) | 물리 9번 (GND) | 물리 7번 (BCM GPIO4) |

## 2. Arduino Uno R3 핀맵

POWER 및 ANALOG 헤더의 보드 인쇄 순서 기준.

```text
POWER                  ANALOG IN
 NC                     A0  ← TEMT6000 S
 IOREF                  A1
 RESET                  A2  ← Microphone S
 3.3V ← Microphone +    A3
 5V   ← TEMT6000 +      A4
 GND  ← TEMT6000 -      A5
 GND  ← Microphone -
 VIN
```

디지털 헤더(D0~D13)는 이번 결선에서 사용하지 않는다. Arduino와 Raspberry Pi는 USB 데이터 케이블로 연결한다. 시리얼 통신 속도는 양쪽 모두 115200 bps로 설정한다.

[Arduino Uno R3 공식 핀맵](https://content.arduino.cc/assets/A000066-full-pinout.pdf)

## 3. Raspberry Pi 40핀 GPIO 핀맵

물리 핀 번호 기준. 홀수와 짝수 핀의 위치를 확인하고 연결한다.
`*` = 이번 프로젝트에서 사용하는 핀.

```text
       기능 / 연결             핀     핀    기능 / 연결
  DHT11 +  3.3V            * 01     02 *   5V       PYE_IR +
           GPIO2 (SDA)       03     04     5V
           GPIO3 (SCL)       05     06     GND
  DHT11 S  GPIO4           * 07     08     GPIO14 (TXD)
  DHT11 -  GND             * 09     10     GPIO15 (RXD)
 PYE_IR S  GPIO17          * 11     12     GPIO18
           GPIO27            13     14 *   GND      PYE_IR -
           GPIO22            15     16     GPIO23
           3.3V              17     18     GPIO24
           GPIO10 (MOSI)     19     20     GND
           GPIO9  (MISO)     21     22     GPIO25
           GPIO11 (SCLK)     23     24     GPIO8 (CE0)
           GND               25     26     GPIO7 (CE1)
           GPIO0 (ID_SD)     27     28     GPIO1 (ID_SC)
           GPIO5             29     30     GND
           GPIO6             31     32     GPIO12
           GPIO13            33     34     GND
           GPIO19            35     36     GPIO16
           GPIO26            37     38     GPIO20
           GND               39     40     GPIO21
```

[라즈베리파이 공식 GPIO 문서](https://www.raspberrypi.com/documentation/computers/raspberry-pi.html)

## 4. 전압 및 주의사항

| 센서 | 전원 사양 | 적용 전압 | 비고 |
|---|---|---|---|
| TEMT6000 (KS0098 기준) | 기본 5V, 3.3V 작동 가능 | 5V | 3.3V 사용 시 출력 범위 감소 가능 |
| Microphone (KS0035 기준) | 3.3~5V, 10mA 미만 | 3.3V | Uno R3 3.3V 핀 최대 50mA. 기존 5V 기준 소음값 재보정 |
| PYE_IR (KS0052 기준) | 3.3~5V, 출력 HIGH 3V/LOW 0V | 5V | 실제 모델과 출력 전압을 확인한 뒤 GPIO 연결 |
| DHT11 | 모듈별 전압 사양 상이 | 3.3V | 기존 gaemigul의 3.3V 작동 모듈을 전제로 함 |

- Raspberry Pi GPIO에는 5V 신호를 직접 입력하지 않는다.
- PYE_IR의 모델이 다르거나 DATA 전압을 확인할 수 없다면 VCC를 라즈베리파이 물리 17번(3.3V)으로 변경하는 것이 안전하다. 3.3V 지원 여부도 확인한다.
- DHT11이 5V 전용이라면 5V 전원을 GPIO DATA에 직접 연결하지 말고 적절한 레벨 변환 회로를 사용한다.
- DHT11에 풀업 저항이 내장되어 있지 않은 경우 DATA와 3.3V 사이에 4.7~10kΩ 저항을 연결한다.
- 배선은 전원을 차단한 상태에서 진행한다. 센서 커넥터의 실제 `+`, `-`, `S` 표기를 확인한다.

### 제조사 자료

- [Keyestudio KS0098 TEMT6000](https://docs.keyestudio.com/projects/KS0098/en/latest/docs/KS0098.html)
- [Keyestudio KS0035 Microphone](https://docs.keyestudio.com/projects/KS0035/en/latest/docs/KS0035.html)
- [Keyestudio KS0052 PIR](https://www.keyestudio.com/products/keyestudio-pir-motion-sensor-for-arduino)
- [DHT11 연결 가이드](https://learn.adafruit.com/dht/connecting-to-a-dhtxx-sensor)
- [기존 gaemigul 프로젝트](https://github.com/baezzangE/gaemigul)
