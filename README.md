# HA-FARM OS — 3-Chip Redundancy Control Center

Web App điều khiển & giám sát hệ thống dự phòng 3 chip **ESP32-S3 Master + 2× Arduino Mega 2560 (Kalman 1D + Hot Standby)** với 2 chế độ giao diện chuyển đổi tức thì (**Dark Glass Spatial** & **Light Bento**).

> **Live Demo (Interactive 3-Chip Simulation):** https://tntfelix.github.io/ha-farm-os/

## 1. Kết nối trực tiếp với mạch ESP32-S3 thật

Backend hỗ trợ sẵn **3 chế độ** cấu hình qua file `.env` (copy từ `.env.example`):

| Chế độ (`HARDWARE_MODE`) | Mô tả |
| :--- | :--- |
| **`broker`** *(Mặc định khuyến nghị)* | Mở sẵn **MQTT 3.1.1 Broker tích hợp** ngay trên cổng `1883` (`0.0.0.0:1883`) — không cần cài thêm Mosquitto. Chỉ cần trỏ `MQTT_HOST` trên ESP32-S3 về IP LAN của máy tính. |
| **`mqtt`** | Kết nối ra MQTT Broker bên ngoài (Mosquitto / EMQX / HiveMQ Cloud cổng `1883` hoặc `8883` TLS 1.3). |
| **`sim`** | Chạy bộ giả lập 3 chip nội bộ (test giao diện & FSM khi chưa cắm phần cứng). |

### Chạy nhanh
```bash
pip install -r requirements.txt
copy .env.example .env   # Chỉnh HMAC_SECRET khớp với net_mqtt_bridge.h
python backend/server.py
```
Mở trình duyệt tại: `http://127.0.0.1:8080`

## 2. Hợp đồng MQTT (`ha-farm/esp32-01/*`)
- `ha-farm/esp32-01/telemetry` (ESP32 → Server, QoS 0)
- `ha-farm/esp32-01/health` (ESP32 → Server, QoS 1)
- `ha-farm/esp32-01/lwt` (LWT Online/Offline, QoS 1)
- `ha-farm/esp32-01/cmd` (Server → ESP32, QoS 1, ký `HMAC-SHA256` theo `cmdId|ts|action|target|val_x100`)
- `ha-farm/esp32-01/ack` (ESP32 → Server, QoS 1)

## 3. Tài khoản mặc định (RBAC)
| Vai trò | Email | Mật khẩu |
| :--- | :--- | :--- |
| **ADMIN** | `admin@hafarm.local` | `Admin@123` |
| **OPERATOR** | `operator@hafarm.local` | `Operator@123` |
| **VIEWER** | `viewer@hafarm.local` | `Viewer@123` |

## 4. Kiểm thử tự động (API + Security + MQTT Bridge + Embedded Broker)
```bash
python tests/verify_backend.py
```

## 5. Cơ sở dữ liệu Production (PostgreSQL + TimescaleDB)
Xem file `db/schema_timescaledb.sql` để khởi tạo 5 bảng chuẩn (`users`, `devices`, `telemetry_readings`, `fsm_events`, `command_audit`) trên TimescaleDB.
