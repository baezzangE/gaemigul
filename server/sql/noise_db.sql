-- 기존 sensor_readings의 ADC 값은 그대로 유지하고 단위를 adc로 표시한다.
ALTER TABLE sensor_readings
  MODIFY COLUMN noise DECIMAL(5,1) NULL,
  ADD COLUMN noise_unit ENUM('adc','dBFS','dB SPL') NOT NULL DEFAULT 'adc' AFTER noise;
