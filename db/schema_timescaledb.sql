-- HA-FARM OS — Production PostgreSQL + TimescaleDB Schema
-- Matches Blueprint Section 5

-- 1. Người dùng & phân quyền RBAC
CREATE TABLE IF NOT EXISTS users (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  email TEXT UNIQUE NOT NULL,
  password_hash TEXT NOT NULL,
  full_name TEXT NOT NULL,
  role TEXT NOT NULL CHECK (role IN ('ADMIN', 'OPERATOR', 'VIEWER')),
  created_at TIMESTAMPTZ DEFAULT now()
);

-- 2. Thiết bị ESP32-S3
CREATE TABLE IF NOT EXISTS devices (
  id TEXT PRIMARY KEY, -- 'esp32-01'
  name TEXT NOT NULL,
  wifi_ssid TEXT DEFAULT 'TMH',
  hmac_secret_enc TEXT NOT NULL,
  online BOOLEAN DEFAULT false,
  last_seen TIMESTAMPTZ
);

-- 3. Chuỗi thời gian cảm biến & chênh lệch 2 vùng (TimescaleDB Hypertable)
CREATE TABLE IF NOT EXISTS telemetry_readings (
  time TIMESTAMPTZ NOT NULL,
  device_id TEXT NOT NULL REFERENCES devices(id),
  fsm_state TEXT NOT NULL,
  active_node SMALLINT NOT NULL,
  pump_on BOOLEAN NOT NULL,
  lamp_on BOOLEAN NOT NULL,
  dht1_t REAL, dht1_h REAL,
  dht2_t REAL, dht2_h REAL,
  soil_0 SMALLINT, soil_1 SMALLINT, soil_2 SMALLINT,
  soil_bal SMALLINT, soil_outlier BOOLEAN,
  ph REAL, ph_cal BOOLEAN,
  volt REAL, mega_lux INTEGER,
  esp_t REAL, esp_h REAL, esp_lux REAL,
  diff_t REAL, diff_h REAL, diff_lux REAL, diff_warn BOOLEAN,
  m1_hp SMALLINT, m1_rtt SMALLINT,
  m2_hp SMALLINT, m2_rtt SMALLINT
);
SELECT create_hypertable('telemetry_readings', 'time', if_not_exists => TRUE);

-- 4. Nhật ký sự kiện FSM (Failover / Recovery / ESP_DOWN / Emergency)
CREATE TABLE IF NOT EXISTS fsm_events (
  id BIGSERIAL PRIMARY KEY,
  time TIMESTAMPTZ DEFAULT now(),
  device_id TEXT NOT NULL REFERENCES devices(id),
  from_state TEXT,
  to_state TEXT NOT NULL,
  reason TEXT,
  m1_hp SMALLINT,
  m2_hp SMALLINT
);

-- 5. Nhật ký Audit lệnh điều khiển & hiệu chuẩn (Chống chối bỏ)
CREATE TABLE IF NOT EXISTS command_audit (
  cmd_id TEXT PRIMARY KEY,
  created_at TIMESTAMPTZ DEFAULT now(),
  device_id TEXT NOT NULL REFERENCES devices(id),
  user_id UUID REFERENCES users(id),
  ip_address TEXT,
  action TEXT NOT NULL,
  target SMALLINT DEFAULT 0,
  val_x100 INTEGER DEFAULT 0,
  ack_ok BOOLEAN,
  ack_reason TEXT,
  latency_ms INTEGER
);
