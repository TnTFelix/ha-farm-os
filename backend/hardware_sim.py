"""
HA-FARM OS — 3-Chip Hardware Twin & MQTT Contract Engine
Simulates ESP32-S3 Master + 2x Arduino Mega 2560 (Kalman 1D + Hot Standby)
with 100% fidelity to net_mqtt_bridge.h topics, HMAC-SHA256 verification,
±30s NTP replay window, 16-command ring buffer, Break-Before-Make 100ms,
and 10s RECOVERY hold timer.
"""

import asyncio
import math
import random
import time
from collections import deque
from typing import Any, Awaitable, Callable, Deque, Dict, Optional

from security import ALL_ACTIONS, HMAC_SECRET, verify_command_sig


class ThreeChipHardwareTwin:
    def __init__(
        self,
        device_id: str = "esp32-01",
        hmac_secret: str = HMAC_SECRET,
        on_event: Optional[Callable[[str, Dict[str, Any]], Awaitable[None]]] = None,
    ):
        self.device_id = device_id
        self.hmac_secret = hmac_secret
        self.on_event = on_event

        # Network / LWT
        self.online = True
        self.wifi_ssid = "TMH"
        self.rssi = -54

        # FSM state
        self.fsm = "NORMAL"  # NORMAL | FAILOVER | RECOVERY | ESP_DOWN | EMERGENCY
        self.active = 1      # 1 = Mega 1, 2 = Mega 2
        self.lock = False    # True when M2 LOCK forced
        self.recovery_remaining = 0

        # Hardware nodes
        self.m1 = {"alive": True, "role": "PRI", "hp": 97, "rtt": 8, "err": 0, "crc": 0}
        self.m2 = {"alive": True, "role": "BKP", "hp": 100, "rtt": 7, "err": 0, "crc": 0}

        # Relays
        self.pump = True
        self.lamp = False

        # Sensor state (Kalman filtered)
        self._tick = 0
        self.soil_offsets = [0, 0, 0]
        self.soil_outlier_forced = False
        self.dht_offset = 0.0
        self.ph_cal = True
        self.ph_val = 6.82
        self.volt_val = 12.14
        self.soil_base = 39.0
        self.temp_base = 28.4
        self.hum_base = 71.0
        self.lux_base = 340

        # Replay protection ring buffer (last 16 cmdIds, matches ESP32-S3)
        self._recent_cmds: Deque[str] = deque(maxlen=16)

        self.latest_telemetry: Dict[str, Any] = self._build_telemetry()
        self.latest_health: Dict[str, Any] = self._build_health()

    async def _emit(self, event_type: str, payload: Dict[str, Any]) -> None:
        if self.on_event:
            await self.on_event(event_type, payload)

    async def _transition_fsm(self, new_state: str, reason: str) -> None:
        if new_state == self.fsm:
            return
        old = self.fsm
        self.fsm = new_state
        await self._emit(
            "fsm_event",
            {
                "from_state": old,
                "to_state": new_state,
                "reason": reason,
                "m1_hp": self.m1["hp"],
                "m2_hp": self.m2["hp"],
            },
        )
        self.latest_health = self._build_health()
        await self._emit("health", self.latest_health)

    def _build_health(self) -> Dict[str, Any]:
        return {
            "ts": int(time.time()),
            "deviceId": self.device_id,
            "online": self.online,
            "wifiSsid": self.wifi_ssid,
            "rssi": self.rssi,
            "fsm": self.fsm,
            "active": self.active,
            "lock": self.lock,
            "recoverySec": self.recovery_remaining,
            "nodes": {
                "m1": dict(self.m1),
                "m2": dict(self.m2),
            },
        }

    def _build_telemetry(self) -> Dict[str, Any]:
        now = int(time.time())
        wave = math.sin(self._tick * 0.08)
        wave2 = math.cos(self._tick * 0.05)

        # Pump hysteresis: turns on < 40%, off > 60% (unless EMERGENCY)
        if self.fsm == "EMERGENCY":
            self.pump = False
            self.lamp = False
        else:
            if self.soil_base < 40:
                self.pump = True
            elif self.soil_base > 58:
                self.pump = False
            self.soil_base += 0.35 if self.pump else -0.22
            self.soil_base = max(31.0, min(64.0, self.soil_base))

        s0 = int(round(self.soil_base - 1 + self.soil_offsets[0] + random.uniform(-0.8, 0.8)))
        s1 = int(round(self.soil_base + 1 + self.soil_offsets[1] + random.uniform(-0.8, 0.8)))
        if self.soil_outlier_forced:
            s2 = min(98, s0 + 27)
        else:
            s2 = int(round(self.soil_base + self.soil_offsets[2] + random.uniform(-0.8, 0.8)))

        soils = [max(0, min(100, s0)), max(0, min(100, s1)), max(0, min(100, s2))]
        soil_spread = max(soils) - min(soils)
        soil_outlier = soil_spread > 20
        soil_bal = int(round((soils[0] + soils[1]) / 2)) if soil_outlier else int(round(sum(soils) / 3))

        dht1_t = round(self.temp_base + 0.35 * wave + self.dht_offset + random.uniform(-0.08, 0.08), 1)
        dht1_h = round(self.hum_base - 1.1 * wave + random.uniform(-0.2, 0.2), 1)
        dht2_t = round(self.temp_base + 0.15 + 0.35 * wave + random.uniform(-0.08, 0.08), 1)
        dht2_h = round(self.hum_base - 0.4 - 1.1 * wave + random.uniform(-0.2, 0.2), 1)

        esp_t = round(self.temp_base - 0.3 + 0.3 * wave + random.uniform(-0.06, 0.06), 1)
        esp_h = round(self.hum_base - 1.5 - 1.0 * wave + random.uniform(-0.2, 0.2), 1)

        lux_mega = int(round(self.lux_base + 45 * wave2 + random.uniform(-6, 6)))
        lux_esp = int(round(lux_mega + 15 + random.uniform(-5, 5)))
        if self.fsm != "EMERGENCY":
            self.lamp = lux_mega < 310

        ph = round(self.ph_val + 0.03 * wave + random.uniform(-0.01, 0.01), 2)
        volt = round(self.volt_val + random.uniform(-0.04, 0.04), 2)

        avg_t = (dht1_t + dht2_t) / 2.0
        avg_h = (dht1_h + dht2_h) / 2.0
        diff_t = round(avg_t - esp_t, 2)
        diff_h = round(avg_h - esp_h, 2)
        diff_lux = round(lux_mega - lux_esp, 1)
        diff_warn = abs(diff_t) > 2.0 or abs(diff_h) > 8.0 or abs(diff_lux) > 80

        # Update RTT/HP jitter
        if self.m1["alive"]:
            self.m1["rtt"] = random.randint(6, 11)
            self.m1["hp"] = max(92, min(100, self.m1["hp"] + random.choice([-1, 0, 0, 1])))
        if self.m2["alive"]:
            self.m2["rtt"] = random.randint(6, 10)
            self.m2["hp"] = max(94, min(100, self.m2["hp"] + random.choice([-1, 0, 0, 1])))

        self.rssi = max(-72, min(-46, self.rssi + random.choice([-1, 0, 0, 1])))

        return {
            "ts": now,
            "fsm": self.fsm,
            "active": self.active,
            "lock": self.lock,
            "recoverySec": self.recovery_remaining,
            "relays": {"pump": self.pump, "lamp": self.lamp},
            "mega": {
                "dht1": [dht1_t, dht1_h],
                "dht2": [dht2_t, dht2_h],
                "soil": soils,
                "soilBal": soil_bal,
                "soilOutlier": soil_outlier,
                "ph": ph,
                "phCal": self.ph_cal,
                "volt": volt,
                "lux": lux_mega,
            },
            "espRef": {"temp": esp_t, "hum": esp_h, "lux": lux_esp},
            "diff": {"t": diff_t, "h": diff_h, "lux": diff_lux, "warn": diff_warn},
            "nodes": {
                "m1": dict(self.m1),
                "m2": dict(self.m2),
            },
            "wifi": {"ssid": self.wifi_ssid, "rssi": self.rssi, "online": self.online},
        }

    async def step_1s(self) -> None:
        self._tick += 1

        # Handle 10s RECOVERY hold countdown
        if self.fsm == "RECOVERY" and self.m1["alive"] and not self.lock:
            self.recovery_remaining = max(0, self.recovery_remaining - 1)
            if self.recovery_remaining == 0:
                self.active = 1
                self.m1["role"] = "PRI"
                self.m2["role"] = "BKP" if self.m2["alive"] else "OFF"
                await self._transition_fsm("NORMAL", "M1_RECOVERY_10S_COMPLETE")

        self.latest_telemetry = self._build_telemetry()
        if self.online:
            await self._emit("telemetry", self.latest_telemetry)
            if self._tick % 5 == 0:
                self.latest_health = self._build_health()
                await self._emit("health", self.latest_health)

    async def handle_command(self, cmd: Dict[str, Any]) -> Dict[str, Any]:
        """Processes ha-farm/esp32-01/cmd exactly like ESP32-S3 mqttOnMessage."""
        now = int(time.time())
        cmd_id = str(cmd.get("cmdId", ""))

        def ack(ok: bool, reason: str) -> Dict[str, Any]:
            return {"cmdId": cmd_id, "ok": ok, "reason": reason, "ts": int(time.time())}

        if not self.online:
            return ack(False, "DEVICE_OFFLINE")

        for field in ("cmdId", "ts", "action", "target", "val_x100", "sig"):
            if field not in cmd:
                return ack(False, "MISSING_FIELDS")

        # ±30s NTP replay window
        if abs(now - int(cmd["ts"])) > 30:
            return ack(False, "TIMESTAMP_EXPIRED")

        # 16-command replay ring buffer
        if cmd_id in self._recent_cmds:
            return ack(False, "REPLAY_BLOCKED")

        # HMAC-SHA256 verification
        if not verify_command_sig(cmd, secret=self.hmac_secret):
            return ack(False, "INVALID_HMAC")

        action = str(cmd["action"])
        target = int(cmd["target"])
        val_x100 = int(cmd["val_x100"])

        if action not in ALL_ACTIONS:
            return ack(False, "UNKNOWN_ACTION")

        self._recent_cmds.append(cmd_id)

        # Simulate Break-Before-Make 100ms switching delay for control commands
        if action in ("SET_M1", "SET_M2", "STOP", "RESUME"):
            await asyncio.sleep(0.1)

        if action == "SET_M1":
            if not self.m1["alive"]:
                return ack(False, "M1_OFFLINE")
            self.lock = False
            self.active = 1
            self.m1["role"] = "PRI"
            self.m2["role"] = "BKP" if self.m2["alive"] else "OFF"
            self.recovery_remaining = 0
            await self._transition_fsm("NORMAL", "CMD_SET_M1_AUTO")
            return ack(True, "MODE_M1_AUTO")

        if action == "SET_M2":
            if not self.m2["alive"]:
                return ack(False, "M2_OFFLINE")
            self.lock = True
            self.active = 2
            self.m1["role"] = "BKP" if self.m1["alive"] else "OFF"
            self.m2["role"] = "PRI"
            self.recovery_remaining = 0
            await self._transition_fsm("FAILOVER", "CMD_SET_M2_LOCK")
            return ack(True, "MODE_M2_LOCKED")

        if action == "STOP":
            self.pump = False
            self.lamp = False
            await self._transition_fsm("EMERGENCY", "CMD_EMERGENCY_STOP")
            return ack(True, "EMERGENCY_ENGAGED")

        if action == "RESUME":
            if not self.m1["alive"] and not self.m2["alive"]:
                return ack(False, "BOTH_OFFLINE")
            if self.m1["alive"] and not self.lock:
                self.active = 1
                self.m1["role"] = "PRI"
                self.m2["role"] = "BKP" if self.m2["alive"] else "OFF"
                await self._transition_fsm("NORMAL", "CMD_RESUME_NORMAL")
            else:
                self.active = 2
                self.m2["role"] = "PRI"
                await self._transition_fsm("FAILOVER", "CMD_RESUME_M2")
            return ack(True, "SYSTEM_RESUMED")

        # Calibration commands (target: 1=M1, 2=M2, 3=Both)
        if target == 1 and not self.m1["alive"]:
            return ack(False, "TARGET_MEGA_OFFLINE")
        if target == 2 and not self.m2["alive"]:
            return ack(False, "TARGET_MEGA_OFFLINE")
        if target == 3 and not (self.m1["alive"] or self.m2["alive"]):
            return ack(False, "BOTH_OFFLINE")

        await asyncio.sleep(0.06)  # UART forward latency

        if action == "BAL_SOIL":
            self.soil_offsets = [0, 0, 0]
            self.soil_outlier_forced = False
        elif action == "BAL_DHT":
            self.dht_offset = 0.0
        elif action in ("CAL_PH7", "CAL_PH686", "CAL_PH4", "CAL_PH9"):
            self.ph_cal = True
            if action == "CAL_PH7":
                self.ph_val = 7.00
            elif action == "CAL_PH686":
                self.ph_val = 6.86
        elif action == "CAL_VOLT" and val_x100 > 0:
            self.volt_val = round(val_x100 / 100.0, 2)
        elif action == "CAL_RESET":
            self.soil_offsets = [0, 0, 0]
            self.soil_outlier_forced = False
            self.dht_offset = 0.0
            self.ph_cal = False
            self.ph_val = 6.82
            self.volt_val = 12.14

        return ack(True, "CAL_FORWARDED")

    async def inject_simulation(self, scenario: str) -> Dict[str, Any]:
        """Allows testing hardware failure & recovery flows directly from the UI."""
        if scenario == "FAIL_M1":
            self.m1["alive"] = False
            self.m1["hp"] = 0
            self.m1["rtt"] = 0
            self.m1["err"] += 3
            self.m1["role"] = "OFF"
            if self.m2["alive"]:
                self.active = 2
                self.m2["role"] = "PRI"
                await self._transition_fsm("FAILOVER", "SIM_M1_HEARTBEAT_LOST")
            else:
                await self._transition_fsm("EMERGENCY", "SIM_BOTH_MEGA_LOST")
        elif scenario == "RECOVER_M1":
            self.m1["alive"] = True
            self.m1["hp"] = 95
            self.m1["rtt"] = 8
            if self.fsm == "FAILOVER" and not self.lock:
                self.m1["role"] = "BKP"
                self.recovery_remaining = 10
                await self._transition_fsm("RECOVERY", "SIM_M1_RESTORED_HOLD_10S")
            else:
                self.m1["role"] = "BKP"
        elif scenario == "ESP_DOWN":
            await self._transition_fsm("ESP_DOWN", "SIM_ESP32_WATCHDOG_FAILSAFE")
        elif scenario == "SOIL_OUTLIER":
            self.soil_outlier_forced = not self.soil_outlier_forced
        elif scenario == "RESET_SIM":
            self.online = True
            self.lock = False
            self.soil_outlier_forced = False
            self.m1 = {"alive": True, "role": "PRI", "hp": 98, "rtt": 8, "err": 0, "crc": 0}
            self.m2 = {"alive": True, "role": "BKP", "hp": 100, "rtt": 7, "err": 0, "crc": 0}
            self.active = 1
            self.recovery_remaining = 0
            await self._transition_fsm("NORMAL", "SIM_RESET_HEALTHY")

        self.latest_telemetry = self._build_telemetry()
        self.latest_health = self._build_health()
        await self._emit("telemetry", self.latest_telemetry)
        await self._emit("health", self.latest_health)
        return {"ok": True, "scenario": scenario, "fsm": self.fsm}
