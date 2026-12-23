"""
HA-FARM OS — Local SQLite Persistence Layer
Mirrors the 5-table PostgreSQL/TimescaleDB schema from Blueprint Section 5.
"""

import math
import os
import random
import sqlite3
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from security import HMAC_SECRET, hash_password

DB_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "hafarm.db")


class Database:
    def __init__(self, path: str = DB_PATH):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self.path = path
        self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self._init_schema()
        self._seed_defaults()

    def _init_schema(self) -> None:
        cur = self.conn.cursor()
        cur.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY,
                email TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                full_name TEXT NOT NULL,
                role TEXT NOT NULL CHECK (role IN ('ADMIN', 'OPERATOR', 'VIEWER')),
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS devices (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                wifi_ssid TEXT DEFAULT 'TMH',
                hmac_secret_enc TEXT NOT NULL,
                online INTEGER DEFAULT 1,
                last_seen TEXT
            );

            CREATE TABLE IF NOT EXISTS telemetry_readings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                time INTEGER NOT NULL,
                device_id TEXT NOT NULL,
                fsm_state TEXT NOT NULL,
                active_node INTEGER NOT NULL,
                pump_on INTEGER NOT NULL,
                lamp_on INTEGER NOT NULL,
                dht1_t REAL, dht1_h REAL,
                dht2_t REAL, dht2_h REAL,
                soil_0 INTEGER, soil_1 INTEGER, soil_2 INTEGER,
                soil_bal INTEGER, soil_outlier INTEGER,
                ph REAL, ph_cal INTEGER,
                volt REAL, mega_lux INTEGER,
                esp_t REAL, esp_h REAL, esp_lux REAL,
                diff_t REAL, diff_h REAL, diff_lux REAL, diff_warn INTEGER,
                m1_hp INTEGER, m1_rtt INTEGER,
                m2_hp INTEGER, m2_rtt INTEGER
            );
            CREATE INDEX IF NOT EXISTS idx_telemetry_time ON telemetry_readings(device_id, time DESC);

            CREATE TABLE IF NOT EXISTS fsm_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                time INTEGER NOT NULL,
                device_id TEXT NOT NULL,
                from_state TEXT,
                to_state TEXT NOT NULL,
                reason TEXT,
                m1_hp INTEGER,
                m2_hp INTEGER
            );

            CREATE TABLE IF NOT EXISTS command_audit (
                cmd_id TEXT PRIMARY KEY,
                created_at INTEGER NOT NULL,
                device_id TEXT NOT NULL,
                user_id TEXT,
                user_email TEXT,
                ip_address TEXT,
                action TEXT NOT NULL,
                target INTEGER DEFAULT 0,
                val_x100 INTEGER DEFAULT 0,
                ack_ok INTEGER,
                ack_reason TEXT,
                latency_ms INTEGER
            );
            """
        )
        self.conn.commit()

    def _seed_defaults(self) -> None:
        now_iso = datetime.now(timezone.utc).isoformat()
        cur = self.conn.cursor()

        # Seed users
        default_users = [
            ("admin@hafarm.local", "Admin@123", "Nguyen Minh Quan", "ADMIN"),
            ("operator@hafarm.local", "Operator@123", "Tran Gia Huy", "OPERATOR"),
            ("viewer@hafarm.local", "Viewer@123", "Le Thu Ha", "VIEWER"),
        ]
        for email, pwd, name, role in default_users:
            row = cur.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
            if not row:
                cur.execute(
                    "INSERT INTO users (id, email, password_hash, full_name, role, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                    (str(uuid.uuid4()), email, hash_password(pwd), name, role, now_iso),
                )

        # Seed device esp32-01
        dev = cur.execute("SELECT id FROM devices WHERE id = 'esp32-01'").fetchone()
        if not dev:
            cur.execute(
                "INSERT INTO devices (id, name, wifi_ssid, hmac_secret_enc, online, last_seen) VALUES (?, ?, ?, ?, ?, ?)",
                ("esp32-01", "ESP32-S3 Master (Zone A)", "TMH", HMAC_SECRET, 1, now_iso),
            )

        # Seed initial 24h telemetry history if empty
        count = cur.execute("SELECT COUNT(*) AS c FROM telemetry_readings").fetchone()["c"]
        if count == 0:
            now_ts = int(time.time())
            rng = random.Random(42)
            rows = []
            # 48 points over last 24h (every 30 minutes)
            for i in range(48, 0, -1):
                ts = now_ts - i * 1800
                phase = (48 - i) / 48.0 * math.pi * 2
                base_t = 27.5 + 2.4 * math.sin(phase)
                base_h = 72.0 - 5.5 * math.sin(phase)
                esp_t = round(base_t - 0.3 + rng.uniform(-0.2, 0.2), 1)
                esp_h = round(base_h - 1.4 + rng.uniform(-0.6, 0.6), 1)
                dht1_t = round(base_t + rng.uniform(-0.2, 0.2), 1)
                dht1_h = round(base_h + rng.uniform(-0.5, 0.5), 1)
                dht2_t = round(base_t + 0.15 + rng.uniform(-0.2, 0.2), 1)
                dht2_h = round(base_h - 0.4 + rng.uniform(-0.5, 0.5), 1)
                soil_c = int(46 + 8 * math.cos(phase * 1.3))
                s0 = max(25, min(75, soil_c + rng.randint(-2, 2)))
                s1 = max(25, min(75, soil_c + rng.randint(-2, 2)))
                s2 = max(25, min(75, soil_c + rng.randint(-2, 2)))
                s_bal = round((s0 + s1 + s2) / 3)
                lux_mega = int(max(120, 380 + 220 * math.sin(phase)))
                lux_esp = round(lux_mega + rng.uniform(-18, 18), 0)
                ph = round(6.75 + 0.14 * math.sin(phase * 0.8) + rng.uniform(-0.03, 0.03), 2)
                volt = round(12.15 + rng.uniform(-0.08, 0.08), 2)
                pump = 1 if s_bal < 42 else 0
                lamp = 1 if lux_mega < 240 else 0
                diff_t = round(((dht1_t + dht2_t) / 2) - esp_t, 2)
                diff_h = round(((dht1_h + dht2_h) / 2) - esp_h, 2)
                diff_lux = round(lux_mega - lux_esp, 1)
                rows.append(
                    (
                        ts, "esp32-01", "NORMAL", 1, pump, lamp,
                        dht1_t, dht1_h, dht2_t, dht2_h,
                        s0, s1, s2, s_bal, 0,
                        ph, 1, volt, lux_mega,
                        esp_t, esp_h, lux_esp,
                        diff_t, diff_h, diff_lux, 0,
                        rng.randint(95, 100), rng.randint(6, 11),
                        rng.randint(96, 100), rng.randint(6, 10),
                    )
                )
            cur.executemany(
                """
                INSERT INTO telemetry_readings (
                    time, device_id, fsm_state, active_node, pump_on, lamp_on,
                    dht1_t, dht1_h, dht2_t, dht2_h,
                    soil_0, soil_1, soil_2, soil_bal, soil_outlier,
                    ph, ph_cal, volt, mega_lux,
                    esp_t, esp_h, esp_lux,
                    diff_t, diff_h, diff_lux, diff_warn,
                    m1_hp, m1_rtt, m2_hp, m2_rtt
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                rows,
            )

            # Seed sample FSM events
            cur.executemany(
                "INSERT INTO fsm_events (time, device_id, from_state, to_state, reason, m1_hp, m2_hp) VALUES (?,?,?,?,?,?,?)",
                [
                    (now_ts - 14400, "esp32-01", "BOOT", "NORMAL", "UART_SYNC_OK_M1_PRI", 98, 100),
                    (now_ts - 7200, "esp32-01", "NORMAL", "FAILOVER", "M1_HEARTBEAT_TIMEOUT", 42, 100),
                    (now_ts - 7150, "esp32-01", "FAILOVER", "RECOVERY", "M1_RESTORED_HOLD_10S", 92, 100),
                    (now_ts - 7140, "esp32-01", "RECOVERY", "NORMAL", "M1_STABLE_PROMOTED", 97, 100),
                ],
            )

            # Seed sample command audit rows
            admin_id = cur.execute("SELECT id FROM users WHERE email='admin@hafarm.local'").fetchone()["id"]
            cur.executemany(
                """
                INSERT INTO command_audit (
                    cmd_id, created_at, device_id, user_id, user_email, ip_address,
                    action, target, val_x100, ack_ok, ack_reason, latency_ms
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                [
                    ("cmd-20261223-0001", now_ts - 10800, "esp32-01", admin_id, "admin@hafarm.local", "192.168.1.24", "BAL_SOIL", 3, 0, 1, "CAL_FORWARDED", 46),
                    ("cmd-20261223-0002", now_ts - 5400, "esp32-01", admin_id, "admin@hafarm.local", "192.168.1.24", "CAL_PH7", 1, 0, 1, "CAL_FORWARDED", 52),
                    ("cmd-20261223-0003", now_ts - 2100, "esp32-01", admin_id, "admin@hafarm.local", "192.168.1.24", "CAL_VOLT", 1, 1200, 1, "CAL_FORWARDED", 39),
                    ("cmd-20261223-0004", now_ts - 600, "esp32-01", admin_id, "admin@hafarm.local", "192.168.1.24", "SET_M1", 0, 0, 1, "MODE_M1_AUTO", 28),
                ],
            )
        self.conn.commit()

    def get_user_by_email(self, email: str) -> Optional[Dict[str, Any]]:
        row = self.conn.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
        return dict(row) if row else None

    def get_user_by_id(self, user_id: str) -> Optional[Dict[str, Any]]:
        row = self.conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return dict(row) if row else None

    def get_device(self, device_id: str) -> Optional[Dict[str, Any]]:
        row = self.conn.execute("SELECT * FROM devices WHERE id = ?", (device_id,)).fetchone()
        return dict(row) if row else None

    def update_device_status(self, device_id: str, online: bool) -> None:
        self.conn.execute(
            "UPDATE devices SET online = ?, last_seen = ? WHERE id = ?",
            (1 if online else 0, datetime.now(timezone.utc).isoformat(), device_id),
        )
        self.conn.commit()

    def insert_telemetry(self, device_id: str, payload: Dict[str, Any]) -> None:
        mega = payload["mega"]
        esp = payload["espRef"]
        diff = payload["diff"]
        m1 = payload["nodes"]["m1"]
        m2 = payload["nodes"]["m2"]
        rel = payload["relays"]
        self.conn.execute(
            """
            INSERT INTO telemetry_readings (
                time, device_id, fsm_state, active_node, pump_on, lamp_on,
                dht1_t, dht1_h, dht2_t, dht2_h,
                soil_0, soil_1, soil_2, soil_bal, soil_outlier,
                ph, ph_cal, volt, mega_lux,
                esp_t, esp_h, esp_lux,
                diff_t, diff_h, diff_lux, diff_warn,
                m1_hp, m1_rtt, m2_hp, m2_rtt
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                int(payload["ts"]),
                device_id,
                payload["fsm"],
                int(payload["active"]),
                1 if rel["pump"] else 0,
                1 if rel["lamp"] else 0,
                mega["dht1"][0], mega["dht1"][1],
                mega["dht2"][0], mega["dht2"][1],
                mega["soil"][0], mega["soil"][1], mega["soil"][2],
                mega["soilBal"], 1 if mega["soilOutlier"] else 0,
                mega["ph"], 1 if mega["phCal"] else 0,
                mega["volt"], mega["lux"],
                esp["temp"], esp["hum"], esp["lux"],
                diff["t"], diff["h"], diff["lux"], 1 if diff["warn"] else 0,
                m1["hp"], m1["rtt"], m2["hp"], m2["rtt"],
            ),
        )
        # Keep DB trim (last 4000 readings)
        self.conn.execute(
            "DELETE FROM telemetry_readings WHERE id NOT IN (SELECT id FROM telemetry_readings ORDER BY id DESC LIMIT 4000)"
        )
        self.conn.commit()

    def get_history(self, device_id: str, range_key: str = "24h") -> List[Dict[str, Any]]:
        now = int(time.time())
        window = 7 * 86400 if range_key == "7d" else 86400
        since = now - window
        rows = self.conn.execute(
            """
            SELECT * FROM telemetry_readings
            WHERE device_id = ? AND time >= ?
            ORDER BY time ASC
            """,
            (device_id, since),
        ).fetchall()
        items = [dict(r) for r in rows]
        # Downsample cleanly to max 72 points for crisp chart rendering
        if len(items) > 72:
            step = len(items) / 72.0
            items = [items[int(i * step)] for i in range(72)]
        return items

    def insert_fsm_event(
        self,
        device_id: str,
        from_state: str,
        to_state: str,
        reason: str,
        m1_hp: int,
        m2_hp: int,
    ) -> Dict[str, Any]:
        ts = int(time.time())
        cur = self.conn.execute(
            "INSERT INTO fsm_events (time, device_id, from_state, to_state, reason, m1_hp, m2_hp) VALUES (?,?,?,?,?,?,?)",
            (ts, device_id, from_state, to_state, reason, m1_hp, m2_hp),
        )
        self.conn.commit()
        return {
            "id": cur.lastrowid,
            "time": ts,
            "device_id": device_id,
            "from_state": from_state,
            "to_state": to_state,
            "reason": reason,
            "m1_hp": m1_hp,
            "m2_hp": m2_hp,
        }

    def get_fsm_events(self, device_id: str, limit: int = 50) -> List[Dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM fsm_events WHERE device_id = ? ORDER BY time DESC, id DESC LIMIT ?",
            (device_id, limit),
        ).fetchall()
        return [dict(r) for r in rows]

    def insert_command_audit(
        self,
        cmd_id: str,
        device_id: str,
        user_id: Optional[str],
        user_email: str,
        ip_address: str,
        action: str,
        target: int,
        val_x100: int,
        ack_ok: bool,
        ack_reason: str,
        latency_ms: int,
    ) -> Dict[str, Any]:
        ts = int(time.time())
        self.conn.execute(
            """
            INSERT OR REPLACE INTO command_audit (
                cmd_id, created_at, device_id, user_id, user_email, ip_address,
                action, target, val_x100, ack_ok, ack_reason, latency_ms
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                cmd_id, ts, device_id, user_id, user_email, ip_address,
                action, target, val_x100, 1 if ack_ok else 0, ack_reason, latency_ms,
            ),
        )
        self.conn.commit()
        return {
            "cmd_id": cmd_id,
            "created_at": ts,
            "device_id": device_id,
            "user_id": user_id,
            "user_email": user_email,
            "ip_address": ip_address,
            "action": action,
            "target": target,
            "val_x100": val_x100,
            "ack_ok": ack_ok,
            "ack_reason": ack_reason,
            "latency_ms": latency_ms,
        }

    def get_command_audit(self, device_id: str, limit: int = 100) -> List[Dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM command_audit WHERE device_id = ? ORDER BY created_at DESC LIMIT ?",
            (device_id, limit),
        ).fetchall()
        return [dict(r) for r in rows]
