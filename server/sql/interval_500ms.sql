-- 기존 DB에 적용. 다른 장치의 정수 주기는 그대로 보존한다.
ALTER TABLE devices
  MODIFY COLUMN interval_sec DECIMAL(7,1) UNSIGNED NULL DEFAULT NULL;

UPDATE devices
SET interval_sec = 0.5
WHERE device_id IN ('pi-node-01', 'pi-node-02', 'pi-node-03');
