# HA-FARM OS — 3-Chip Redundancy Control Center

Web App điều khiển & giám sát hệ thống dự phòng 3 chip **ESP32-S3 Master + 2× Arduino Mega 2560 (Kalman 1D + Hot Standby)** với 2 chế độ giao diện chuyển đổi tức thì (**Dark Glass Spatial** & **Light Bento**).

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

## 6. Deploy Backend thật (Render / Railway / Docker)
Repo đã có sẵn `Dockerfile` và `render.yaml` để chạy trực tiếp `backend/server.py` (không dùng giả lập client-side):

- **Render:** Đăng nhập [render.com](https://render.com) → **New → Blueprint** (hoặc **Web Service**) → chọn repo `TnTFelix/ha-farm-os`.
- **Railway:** Đăng nhập [railway.com](https://railway.com) → **New Project → Deploy from GitHub Repo** → chọn `TnTFelix/ha-farm-os` (Railway tự build từ `Dockerfile`).

Các biến môi trường cần điền để nối mạch **ESP32-S3 thật** qua Internet (dùng MQTT Broker TLS miễn phí như HiveMQ Cloud / EMQX Serverless):
- `HARDWARE_MODE=mqtt`
- `MQTT_HOST`, `MQTT_PORT=8883`, `MQTT_USE_TLS=1`, `MQTT_USERNAME`, `MQTT_PASSWORD`
- `HMAC_SECRET` *(trùng khớp với firmware ESP32-S3)*
- `JWT_SECRET` *(chuỗi ngẫu nhiên bảo mật; Render tự sinh qua `render.yaml`)*
- *(Nếu muốn test khi chưa cắm Broker, tạm đặt `HARDWARE_MODE=sim` trên server.)*
