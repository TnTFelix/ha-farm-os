"""
HA-FARM OS — Real ESP32-S3 MQTT Bridge (MQTT 3.1.1 over TCP / TLS 1.3)
Zero-dependency async MQTT 3.1.1 client matching esp32_s3_master/net_mqtt_bridge.h:
  Subscribes:
    - ha-farm/<device_id>/telemetry  (QoS 0)
    - ha-farm/<device_id>/health     (QoS 1)
    - ha-farm/<device_id>/lwt        (QoS 1)
    - ha-farm/<device_id>/ack        (QoS 1)
  Publishes:
    - ha-farm/<device_id>/cmd        (QoS 1, HMAC-SHA256 signed)
"""

import asyncio
import json
import ssl
import struct
import time
from typing import Any, Awaitable, Callable, Dict, Optional, Tuple


def _encode_remaining_length(length: int) -> bytes:
    out = bytearray()
    while True:
        byte = length % 128
        length //= 128
        if length > 0:
            byte |= 0x80
        out.append(byte)
        if length == 0:
            break
    return bytes(out)


def _encode_utf8(s: str) -> bytes:
    b = s.encode("utf-8")
    return struct.pack("!H", len(b)) + b


async def _read_remaining_length(reader: asyncio.StreamReader) -> int:
    multiplier = 1
    value = 0
    while True:
        b = (await reader.readexactly(1))[0]
        value += (b & 0x7F) * multiplier
        if (b & 0x80) == 0:
            return value
        multiplier *= 128
        if multiplier > 128 * 128 * 128:
            raise ValueError("Malformed MQTT Remaining Length")


class MqttHardwareBridge:
    """Connects Backend directly to MQTT Broker (Mosquitto/EMQX/HiveMQ) for real ESP32-S3."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 1883,
        use_tls: bool = False,
        ca_cert: str = "",
        username: str = "",
        password: str = "",
        device_id: str = "esp32-01",
        client_id: str = "ha-farm-backend-01",
        on_event: Optional[Callable[[str, Dict[str, Any]], Awaitable[None]]] = None,
    ) -> None:
        self.host = host
        self.port = port
        self.use_tls = use_tls
        self.ca_cert = ca_cert
        self.username = username
        self.password = password
        self.device_id = device_id
        self.client_id = client_id
        self.on_event = on_event

        self.topic_telemetry = f"ha-farm/{device_id}/telemetry"
        self.topic_health = f"ha-farm/{device_id}/health"
        self.topic_lwt = f"ha-farm/{device_id}/lwt"
        self.topic_cmd = f"ha-farm/{device_id}/cmd"
        self.topic_ack = f"ha-farm/{device_id}/ack"

        self.broker_connected = False
        self.online = False
        self._reader: Optional[asyncio.StreamReader] = None
        self._writer: Optional[asyncio.StreamWriter] = None
        self._packet_id = 1
        self._running = False
        self._pending_acks: Dict[str, asyncio.Future] = {}
        self._last_fsm: Optional[str] = None

        now = int(time.time())
        self.latest_telemetry: Dict[str, Any] = {
            "ts": now,
            "fsm": "ESP_DOWN",
            "active": 1,
            "lock": False,
            "recoverySec": 0,
            "relays": {"pump": False, "lamp": False},
            "mega": {
                "dht1": [0.0, 0.0],
                "dht2": [0.0, 0.0],
                "soil": [0, 0, 0],
                "soilBal": 0,
                "soilOutlier": False,
                "ph": 7.0,
                "phCal": False,
                "volt": 0.0,
                "lux": 0,
            },
            "espRef": {"temp": 0.0, "hum": 0.0, "lux": 0},
            "diff": {"t": 0.0, "h": 0.0, "lux": 0.0, "warn": False},
            "nodes": {
                "m1": {"alive": False, "role": "OFF", "hp": 0, "rtt": 0, "err": 0, "crc": 0},
                "m2": {"alive": False, "role": "OFF", "hp": 0, "rtt": 0, "err": 0, "crc": 0},
            },
            "wifi": {"ssid": "TMH", "rssi": 0, "online": False},
        }
        self.latest_health: Dict[str, Any] = {
            "ts": now,
            "deviceId": device_id,
            "online": False,
            "wifiSsid": "TMH",
            "rssi": 0,
            "fsm": "ESP_DOWN",
            "active": 1,
            "lock": False,
        }

    def _next_pid(self) -> int:
        self._packet_id = (self._packet_id % 65535) + 1
        return self._packet_id

    async def _emit(self, event_type: str, payload: Dict[str, Any]) -> None:
        if self.on_event:
            await self.on_event(event_type, payload)

    def _build_ssl_context(self) -> Optional[ssl.SSLContext]:
        if not self.use_tls:
            return None
        ctx = ssl.create_default_context()
        if self.ca_cert:
            ctx.load_verify_locations(cafile=self.ca_cert)
        return ctx

    async def _send_connect(self) -> None:
        assert self._writer is not None
        flags = 0x02  # Clean Session
        payload = _encode_utf8(self.client_id)
        if self.username:
            flags |= 0x80
            payload += _encode_utf8(self.username)
        if self.password:
            flags |= 0x40
            payload += _encode_utf8(self.password)

        var_header = _encode_utf8("MQTT") + bytes([4, flags]) + struct.pack("!H", 30)
        pkt = bytes([0x10]) + _encode_remaining_length(len(var_header) + len(payload)) + var_header + payload
        self._writer.write(pkt)
        await self._writer.drain()

    async def _send_subscribe(self, topics: Tuple[Tuple[str, int], ...]) -> None:
        assert self._writer is not None
        pid = self._next_pid()
        var_header = struct.pack("!H", pid)
        payload = b"".join(_encode_utf8(t) + bytes([q]) for t, q in topics)
        pkt = bytes([0x82]) + _encode_remaining_length(len(var_header) + len(payload)) + var_header + payload
        self._writer.write(pkt)
        await self._writer.drain()

    async def _send_publish(self, topic: str, body: bytes, qos: int = 1) -> None:
        if not self._writer or not self.broker_connected:
            raise ConnectionError("MQTT_BROKER_DISCONNECTED")
        header_byte = 0x30 | ((qos & 0x03) << 1)
        var_header = _encode_utf8(topic)
        if qos > 0:
            var_header += struct.pack("!H", self._next_pid())
        pkt = bytes([header_byte]) + _encode_remaining_length(len(var_header) + len(body)) + var_header + body
        self._writer.write(pkt)
        await self._writer.drain()

    async def _send_puback(self, pid: int) -> None:
        if self._writer:
            self._writer.write(struct.pack("!BBH", 0x40, 2, pid))
            await self._writer.drain()

    async def _send_ping(self) -> None:
        if self._writer and self.broker_connected:
            self._writer.write(b"\xC0\x00")
            await self._writer.drain()

    async def _handle_message(self, topic: str, payload_bytes: bytes) -> None:
        try:
            data = json.loads(payload_bytes.decode("utf-8"))
        except Exception:
            return

        if topic == self.topic_telemetry:
            self.online = True
            # Ensure wifi block exists for UI
            if "wifi" not in data:
                data["wifi"] = {
                    "ssid": self.latest_health.get("wifiSsid", "TMH"),
                    "rssi": self.latest_health.get("rssi", -55),
                    "online": True,
                }
            new_fsm = data.get("fsm")
            if self._last_fsm and new_fsm and new_fsm != self._last_fsm:
                nodes = data.get("nodes", {})
                await self._emit(
                    "fsm_event",
                    {
                        "from_state": self._last_fsm,
                        "to_state": new_fsm,
                        "reason": "ESP32_TELEMETRY_TRANSITION",
                        "m1_hp": nodes.get("m1", {}).get("hp", 0),
                        "m2_hp": nodes.get("m2", {}).get("hp", 0),
                    },
                )
            if new_fsm:
                self._last_fsm = new_fsm
            self.latest_telemetry = data
            await self._emit("telemetry", data)

        elif topic == self.topic_health:
            self.online = bool(data.get("online", True))
            self.latest_health = data
            await self._emit("health", data)

        elif topic == self.topic_lwt:
            self.online = bool(data.get("online", False))
            self.latest_health["online"] = self.online
            if "wifi" in self.latest_telemetry:
                self.latest_telemetry["wifi"]["online"] = self.online
            await self._emit("lwt", data)
            await self._emit("health", self.latest_health)

        elif topic == self.topic_ack:
            cmd_id = str(data.get("cmdId", ""))
            fut = self._pending_acks.pop(cmd_id, None)
            if fut and not fut.done():
                fut.set_result(data)

    async def _ping_loop(self) -> None:
        while self._running and self.broker_connected:
            await asyncio.sleep(20.0)
            try:
                await self._send_ping()
            except Exception:
                break

    async def run_forever(self) -> None:
        self._running = True
        while self._running:
            ping_task: Optional[asyncio.Task] = None
            try:
                ssl_ctx = self._build_ssl_context()
                self._reader, self._writer = await asyncio.wait_for(
                    asyncio.open_connection(self.host, self.port, ssl=ssl_ctx),
                    timeout=5.0,
                )
                await self._send_connect()

                # Read CONNACK
                hdr = await asyncio.wait_for(self._reader.readexactly(2), timeout=5.0)
                if hdr[0] != 0x20 or hdr[1] != 2:
                    raise ConnectionError("Invalid MQTT CONNACK")
                ack_body = await self._reader.readexactly(2)
                if ack_body[1] != 0:
                    raise ConnectionError(f"MQTT CONNACK rejected code={ack_body[1]}")

                self.broker_connected = True
                print(f"[MQTT] Connected to {self.host}:{self.port} (TLS={self.use_tls}) for {self.device_id}")

                await self._send_subscribe(
                    (
                        (self.topic_telemetry, 0),
                        (self.topic_health, 1),
                        (self.topic_lwt, 1),
                        (self.topic_ack, 1),
                    )
                )
                ping_task = asyncio.create_task(self._ping_loop())

                while self._running:
                    fixed = (await self._reader.readexactly(1))[0]
                    rem_len = await _read_remaining_length(self._reader)
                    body = await self._reader.readexactly(rem_len) if rem_len > 0 else b""
                    pkt_type = (fixed >> 4) & 0x0F

                    if pkt_type == 3:  # PUBLISH
                        qos = (fixed >> 1) & 0x03
                        t_len = struct.unpack("!H", body[:2])[0]
                        topic = body[2 : 2 + t_len].decode("utf-8", errors="ignore")
                        idx = 2 + t_len
                        if qos > 0:
                            pid = struct.unpack("!H", body[idx : idx + 2])[0]
                            idx += 2
                            await self._send_puback(pid)
                        await self._handle_message(topic, body[idx:])
                    # Ignore SUBACK (9), PUBACK (4), PINGRESP (13)

            except asyncio.CancelledError:
                break
            except Exception as exc:
                print(f"[MQTT] Disconnected ({exc}); retrying in 3s...")
            finally:
                self.broker_connected = False
                if ping_task:
                    ping_task.cancel()
                if self._writer:
                    try:
                        self._writer.close()
                        await self._writer.wait_closed()
                    except Exception:
                        pass
                self._reader = None
                self._writer = None

            if self._running:
                await asyncio.sleep(3.0)

    async def stop(self) -> None:
        self._running = False
        if self._writer:
            try:
                self._writer.write(b"\xE0\x00")  # DISCONNECT
                await self._writer.drain()
                self._writer.close()
            except Exception:
                pass

    async def handle_command(self, cmd: Dict[str, Any]) -> Dict[str, Any]:
        """Publishes signed command to ha-farm/<device_id>/cmd and awaits /ack."""
        cmd_id = str(cmd["cmdId"])
        if not self.broker_connected:
            return {"cmdId": cmd_id, "ok": False, "reason": "MQTT_BROKER_OFFLINE", "ts": int(time.time())}

        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        self._pending_acks[cmd_id] = fut
        try:
            payload = json.dumps(cmd, separators=(",", ":")).encode("utf-8")
            await self._send_publish(self.topic_cmd, payload, qos=1)
            return await asyncio.wait_for(fut, timeout=3.0)
        except asyncio.TimeoutError:
            self._pending_acks.pop(cmd_id, None)
            return {"cmdId": cmd_id, "ok": False, "reason": "ACK_TIMEOUT_3S", "ts": int(time.time())}
        except Exception as exc:
            self._pending_acks.pop(cmd_id, None)
            return {"cmdId": cmd_id, "ok": False, "reason": f"MQTT_ERR:{exc}", "ts": int(time.time())}
