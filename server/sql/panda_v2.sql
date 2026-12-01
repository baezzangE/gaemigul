-- 파일: ~/Team_IoT/server/panda_v2.sql
-- 배짱이 판다 DB 변경 (명세 v2)
--   1) measured_at 밀리초까지 저장
--   2) devices 표에 노드별 센서 목록·측정 주기 추가
--   3) 1년 지난 데이터 매일 자동 삭제
-- 실행: sudo mysql bezzangi < ~/Team_IoT/server/panda_v2.sql

-- 1) measured_at: 초 → 밀리초 (기존 값은 .000으로 그대로 유지)
ALTER TABLE sensor_readings
  MODIFY measured_at DATETIME(3) NOT NULL;

-- 2) devices: 센서 목록(쉼표 구분)과 측정 주기(초)
ALTER TABLE devices
  ADD COLUMN sensors VARCHAR(64) NULL AFTER location,
  ADD COLUMN interval_sec SMALLINT UNSIGNED NULL AFTER sensors;

UPDATE devices SET sensors = 'noise',                interval_sec = 1  WHERE device_id = 'pi-node-01';
UPDATE devices SET sensors = 'illuminance',          interval_sec = 5  WHERE device_id = 'pi-node-02';
UPDATE devices SET sensors = 'motion',               interval_sec = 1  WHERE device_id = 'pi-node-03';
UPDATE devices SET sensors = 'temperature,humidity', interval_sec = 10 WHERE device_id = 'pi-node-04';

-- 3) 1년 지난 데이터를 1만 줄씩 나눠 삭제 (한 번에 지우면 표가 오래 잠김)
DROP PROCEDURE IF EXISTS purge_old_readings;
DELIMITER //
CREATE PROCEDURE purge_old_readings()
BEGIN
  DECLARE n INT DEFAULT 1;
  WHILE n > 0 DO
    DELETE FROM sensor_readings
     WHERE measured_at < NOW() - INTERVAL 1 YEAR
     LIMIT 10000;
    SET n = ROW_COUNT();
    DO SLEEP(0.2);
  END WHILE;
END //
DELIMITER ;

-- 매일 03:10에 실행
DROP EVENT IF EXISTS ev_purge_old_readings;
CREATE EVENT ev_purge_old_readings
  ON SCHEDULE EVERY 1 DAY
  STARTS (CURRENT_DATE + INTERVAL 1 DAY + INTERVAL 190 MINUTE)
  DO CALL purge_old_readings();

-- 확인
SHOW COLUMNS FROM sensor_readings LIKE 'measured_at';
SELECT device_id, location, sensors, interval_sec FROM devices ORDER BY device_id;
SELECT EVENT_NAME, STATUS, INTERVAL_VALUE, INTERVAL_FIELD, STARTS
  FROM information_schema.EVENTS WHERE EVENT_SCHEMA = 'bezzangi';
