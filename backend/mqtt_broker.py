"""
HA-FARM OS — Embedded Async MQTT 3.1.1 Broker (Port 1883)
Allows a real ESP32-S3 (PubSubClient / esp-mqtt) on Wi-Fi TMH to connect
directly to this PC's IP on port 1883 without installing Mosquitto.

Supports:
  - CONNECT (MQTT 3.1.1 & 3.1, Username/Password, LWT Will Topic & Message)
  - CONNACK, SUBSCRIBE/SUBACK, UNSUBSCRIBE/UNSUBACK, PUBLISH (QoS 0 & 1 + PUBACK)
  - PINGREQ/PINGRESP, DISCONNECT, and automatic LWT firing on abrupt disconnect
  - Direct in-process routing of ha-farm/<device_id>/{telemetry,health,lwt,ack,cmd}
"""

import asyncio
import json
import socket
import struct
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, Optional, Set, Tuple

from mqtt_bridge import _encode_remaining_length, _encode_utf8, _read_remaining_length


def get_local_lan_ips() -> list[str]:
    ips: list[str] = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        if ip and not ip.startswith("127."):
            ips.append(ip)
    except Exception:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith("127.") and not ip.startswith("169.254.") and ip not in ips:
                ips.append(ip)
    except Exception:
        pass
    return ips or ["127.0.0.1"]


def _topic_matches(sub_filter: str, topic: str) -> bool:
    if sub_filter == topic or sub_filter == "#":
        return True
    f_parts = sub_filter.split("/")
    t_parts = topic.split("/")
    for i, fp in enumerate(f_parts):
        if fp == "#":
            return True
        if i >= len(t_parts):
            return False
        if fp != "+" and fp != t_parts[i]:
            return False
    return len(f_parts) == len(t_parts)


@dataclass
class MqttClientSession:
    client_id: str
    writer: asyncio.StreamWriter
    peer: str
    keepalive: int = 60
    subscriptions: Set[str] = field(default_factory=set)
    will_topic: Optional[str] = None
    will_payload: Optional[bytes] = None
    clean_disconnect: bool = False
    connected_at: int = field(default_factory=lambda: int(time.time()))


class EmbeddedMqttBroker:
    """In-process MQTT 3.1.1 Broker listening on 0.0.0.0:1883 for direct ESP32-S3 connection."""

    def __init__(
        self,
        listen_host: str = "0.0.0.0",
        listen_port: int = 1883,
        device_id: str = "esp32-01",
        auth_username: str = "",
        auth_password: str = "",
        on_event: Optional[Callable[[str, Dict[str, Any]], Awaitable[None]]] = None,
    ) -> None:
        self.host = listen_host
        self.port = listen_port
        self.device_id = device_id
        self.auth_username = auth_username
        self.auth_password = auth_password
        self.on_event = on_event

        self.topic_telemetry = f"ha-farm/{device_id}/telemetry"
        self.topic_health = f"ha-farm/{device_id}/health"
        self.topic_lwt = f"ha-farm/{device_id}/lwt"
        self.topic_cmd = f"ha-farm/{device_id}/cmd"
        self.topic_ack = f"ha-farm/{device_id}/ack"

        self.broker_connected = False
        self.online = False
        self.esp_peer: Optional[str] = None
        self.last_telemetry_ts: int = 0
        self._server: Optional[asyncio.AbstractServer] = None
        self._clients: Dict[str, MqttClientSession] = {}
        self._retained: Dict[str, bytes] = {}
        self._pending_acks: Dict[str, asyncio.Future] = {}
        self._packet_id = 1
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
                "ph": 0.0,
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

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._handle_client, self.host, self.port)
        self.broker_connected = True
        ips = get_local_lan_ips()
        print(f"[MQTT-BROKER] Listening on {self.host}:{self.port} — ESP32-S3 LAN IPs: {', '.join(ips)}")

    async def run_forever(self) -> None:
        await self.start()
        assert self._server is not None
        async with self._server:
            await self._server.serve_forever()

    async def stop(self) -> None:
        self.broker_connected = False
        for sess in list(self._clients.values()):
            try:
                sess.writer.close()
            except Exception:
                pass
        self._clients.clear()
        if self._server:
            self._server.close()
            await self._server.wait_closed()

    async def _send_publish_to_session(self, sess: MqttClientSession, topic: str, payload: bytes, qos: int = 0) -> None:
        header = 0x30 | ((qos & 0x03) << 1)
        vh = _encode_utf8(topic)
        if qos > 0:
            vh += struct.pack("!H", self._next_pid())
        pkt = bytes([header]) + _encode_remaining_length(len(vh) + len(payload)) + vh + payload
        sess.writer.write(pkt)
        await sess.writer.drain()

    async def _route_publish(self, topic: str, payload: bytes, retain: bool = False, source_peer: str = "") -> None:
        if retain:
            if payload:
                self._retained[topic] = payload
            else:
                self._retained.pop(topic, None)

        # Forward to any other subscribed MQTT clients
        for sess in list(self._clients.values()):
            if any(_topic_matches(f, topic) for f in sess.subscriptions):
                try:
                    await self._send_publish_to_session(sess, topic, payload, qos=0)
                except Exception:
                    pass

        # Ingest HA-FARM ESP32-S3 topics directly into Backend
        await self._ingest_hafarm_topic(topic, payload, source_peer)

    async def _ingest_hafarm_topic(self, topic: str, payload_bytes: bytes, source_peer: str = "") -> None:
        try:
            data = json.loads(payload_bytes.decode("utf-8"))
        except Exception:
            return

        if topic == self.topic_telemetry:
            self.online = True
            self.last_telemetry_ts = int(time.time())
            if source_peer:
                self.esp_peer = source_peer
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
                        "reason": "ESP32_REAL_TRANSITION",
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

    def _read_utf8(self, buf: bytes, idx: int) -> Tuple[str, int]:
        ln = struct.unpack("!H", buf[idx : idx + 2])[0]
        idx += 2
        return buf[idx : idx + ln].decode("utf-8", errors="ignore"), idx + ln

    async def _handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peer_info = writer.get_extra_info("peername")
        peer = f"{peer_info[0]}:{peer_info[1]}" if peer_info else "unknown"
        sess: Optional[MqttClientSession] = None

        try:
            # Expect CONNECT packet
            fixed = (await asyncio.wait_for(reader.readexactly(1), timeout=10.0))[0]
            if (fixed >> 4) != 1:
                return
            rem_len = await _read_remaining_length(reader)
            body = await asyncio.wait_for(reader.readexactly(rem_len), timeout=10.0)

            idx = 0
            _proto_name, idx = self._read_utf8(body, idx)
            _proto_level = body[idx]
            connect_flags = body[idx + 1]
            keepalive = struct.unpack("!H", body[idx + 2 : idx + 4])[0]
            idx += 4

            will_flag = bool(connect_flags & 0x04)
            user_flag = bool(connect_flags & 0x80)
            pass_flag = bool(connect_flags & 0x40)

            client_id, idx = self._read_utf8(body, idx)
            if not client_id:
                client_id = f"anon-{peer}"

            will_topic = None
            will_payload = None
            if will_flag:
                will_topic, idx = self._read_utf8(body, idx)
                wlen = struct.unpack("!H", body[idx : idx + 2])[0]
                idx += 2
                will_payload = body[idx : idx + wlen]
                idx += wlen

            username = ""
            password = ""
            if user_flag:
                username, idx = self._read_utf8(body, idx)
            if pass_flag:
                plen = struct.unpack("!H", body[idx : idx + 2])[0]
                idx += 2
                password = body[idx : idx + plen].decode("utf-8", errors="ignore")

            # Optional auth check (only enforced if auth_username/password set in .env)
            if self.auth_username and (username != self.auth_username or password != self.auth_password):
                writer.write(b"\x20\x02\x00\x05")  # Not authorized
                await writer.drain()
                return

            # Kick previous session with same client_id
            old = self._clients.pop(client_id, None)
            if old:
                old.clean_disconnect = True
                try:
                    old.writer.close()
                except Exception:
                    pass

            sess = MqttClientSession(
                client_id=client_id,
                writer=writer,
                peer=peer,
                keepalive=max(15, keepalive or 60),
                will_topic=will_topic,
                will_payload=will_payload,
            )
            self._clients[client_id] = sess

            # Send CONNACK (0x00 = Accepted)
            writer.write(b"\x20\x02\x00\x00")
            await writer.drain()
            print(f"[MQTT-BROKER] Client connected: {client_id} ({peer})")

            read_timeout = max(45.0, sess.keepalive * 1.8)
            while True:
                fixed = (await asyncio.wait_for(reader.readexactly(1), timeout=read_timeout))[0]
                rem_len = await _read_remaining_length(reader)
                pbody = await asyncio.wait_for(reader.readexactly(rem_len), timeout=15.0) if rem_len > 0 else b""
                pkt_type = (fixed >> 4) & 0x0F

                if pkt_type == 3:  # PUBLISH
                    qos = (fixed >> 1) & 0x03
                    retain = bool(fixed & 0x01)
                    topic, p_idx = self._read_utf8(pbody, 0)
                    if qos > 0:
                        pid = struct.unpack("!H", pbody[p_idx : p_idx + 2])[0]
                        p_idx += 2
                        writer.write(struct.pack("!BBH", 0x40, 2, pid))
                        await writer.drain()
                    await self._route_publish(topic, pbody[p_idx:], retain=retain, source_peer=peer)

                elif pkt_type == 8:  # SUBSCRIBE
                    pid = struct.unpack("!H", pbody[:2])[0]
                    p_idx = 2
                    grants = bytearray()
                    while p_idx < len(pbody):
                        t_filter, p_idx = self._read_utf8(pbody, p_idx)
                        req_qos = pbody[p_idx]
                        p_idx += 1
                        sess.subscriptions.add(t_filter)
                        grants.append(min(1, req_qos))
                        # Send matching retained messages
                        for r_topic, r_payload in self._retained.items():
                            if _topic_matches(t_filter, r_topic):
                                await self._send_publish_to_session(sess, r_topic, r_payload, qos=0)
                    suback = bytes([0x90]) + _encode_remaining_length(2 + len(grants)) + struct.pack("!H", pid) + bytes(grants)
                    writer.write(suback)
                    await writer.drain()

                elif pkt_type == 10:  # UNSUBSCRIBE
                    pid = struct.unpack("!H", pbody[:2])[0]
                    p_idx = 2
                    while p_idx < len(pbody):
                        t_filter, p_idx = self._read_utf8(pbody, p_idx)
                        sess.subscriptions.discard(t_filter)
                    writer.write(struct.pack("!BBH", 0xB0, 2, pid))
                    await writer.drain()

                elif pkt_type == 12:  # PINGREQ
                    writer.write(b"\xD0\x00")
                    await writer.drain()

                elif pkt_type == 14:  # DISCONNECT
                    sess.clean_disconnect = True
                    break

        except (asyncio.IncompleteReadError, asyncio.TimeoutError, ConnectionError):
            pass
        except Exception as exc:
            print(f"[MQTT-BROKER] Client error ({peer}): {exc}")
        finally:
            if sess:
                if self._clients.get(sess.client_id) is sess:
                    del self._clients[sess.client_id]
                print(f"[MQTT-BROKER] Client disconnected: {sess.client_id} ({peer}) clean={sess.clean_disconnect}")
                if not sess.clean_disconnect and sess.will_topic and sess.will_payload is not None:
                    await self._route_publish(sess.will_topic, sess.will_payload, retain=True)
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass

    async def handle_command(self, cmd: Dict[str, Any]) -> Dict[str, Any]:
        """Publishes HMAC-signed command directly to ESP32-S3 subscribed on /cmd and awaits /ack."""
        cmd_id = str(cmd["cmdId"])
        targets = [
            s for s in self._clients.values()
            if any(_topic_matches(f, self.topic_cmd) for f in s.subscriptions)
        ]
        if not targets:
            return {"cmdId": cmd_id, "ok": False, "reason": "ESP32_NOT_CONNECTED", "ts": int(time.time())}

        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        self._pending_acks[cmd_id] = fut
        payload = json.dumps(cmd, separators=(",", ":")).encode("utf-8")

        try:
            for sess in targets:
                await self._send_publish_to_session(sess, self.topic_cmd, payload, qos=1)
            return await asyncio.wait_for(fut, timeout=3.0)
        except asyncio.TimeoutError:
            self._pending_acks.pop(cmd_id, None)
            return {"cmdId": cmd_id, "ok": False, "reason": "ACK_TIMEOUT_3S", "ts": int(time.time())}
        except Exception as exc:
            self._pending_acks.pop(cmd_id, None)
            return {"cmdId": cmd_id, "ok": False, "reason": f"BROKER_ERR:{exc}", "ts": int(time.time())}
