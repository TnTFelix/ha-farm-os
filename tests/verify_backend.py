"""
Automated End-to-End Backend & Security Verification for HA-FARM OS.
Tests: Auth/JWT, RBAC, HMAC-SHA256, Replay/Timestamp guards, Rate Limit, WebSocket, CSV Export, FSM Simulation.
"""

import asyncio
import json
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "backend"))
os.environ["HARDWARE_MODE"] = "sim"

from aiohttp.test_utils import TestClient, TestServer
from mqtt_bridge import MqttHardwareBridge, _encode_remaining_length, _encode_utf8, _read_remaining_length
from mqtt_broker import EmbeddedMqttBroker
from security import HMAC_SECRET, sign_command, verify_command_sig
from server import create_app


async def test_real_mqtt_bridge_over_tcp() -> None:
    """Tests MqttHardwareBridge over a real local TCP socket speaking MQTT 3.1.1."""
    import struct

    received_events = []

    async def on_evt(ev_type, payload):
        received_events.append((ev_type, payload))

    async def mock_broker_handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        try:
            # 1. Read CONNECT
            fixed = (await reader.readexactly(1))[0]
            assert (fixed >> 4) == 1
            rem = await _read_remaining_length(reader)
            await reader.readexactly(rem)
            # Send CONNACK (accepted)
            writer.write(b"\x20\x02\x00\x00")
            await writer.drain()

            # 2. Read SUBSCRIBE
            fixed = (await reader.readexactly(1))[0]
            assert (fixed >> 4) == 8
            rem = await _read_remaining_length(reader)
            body = await reader.readexactly(rem)
            pid = struct.unpack("!H", body[:2])[0]
            # Send SUBACK for 4 topics
            writer.write(struct.pack("!BBH4B", 0x90, 6, pid, 0, 1, 1, 1))
            await writer.drain()

            # 3. Push an ESP32 telemetry packet to the bridge
            telem = {
                "ts": int(time.time()),
                "fsm": "NORMAL",
                "active": 1,
                "lock": False,
                "relays": {"pump": True, "lamp": False},
                "mega": {"dht1": [28.4, 71.2], "dht2": [28.6, 70.8], "soil": [38, 40, 39], "soilBal": 39, "soilOutlier": False, "ph": 6.82, "phCal": True, "volt": 12.14, "lux": 340},
                "espRef": {"temp": 28.1, "hum": 69.5, "lux": 355},
                "diff": {"t": 0.4, "h": 1.5, "lux": -15, "warn": False},
                "nodes": {"m1": {"alive": True, "role": "PRI", "hp": 96, "rtt": 8, "err": 0, "crc": 0}, "m2": {"alive": True, "role": "BKP", "hp": 100, "rtt": 7, "err": 0, "crc": 0}},
            }
            tb = json.dumps(telem).encode("utf-8")
            vh = _encode_utf8("ha-farm/esp32-01/telemetry")
            writer.write(bytes([0x30]) + _encode_remaining_length(len(vh) + len(tb)) + vh + tb)
            await writer.drain()

            # 4. Wait for PUBLISH to ha-farm/esp32-01/cmd and reply on /ack
            fixed = (await reader.readexactly(1))[0]
            assert (fixed >> 4) == 3
            rem = await _read_remaining_length(reader)
            pbody = await reader.readexactly(rem)
            tlen = struct.unpack("!H", pbody[:2])[0]
            topic = pbody[2 : 2 + tlen].decode("utf-8")
            assert topic == "ha-farm/esp32-01/cmd"
            pid = struct.unpack("!H", pbody[2 + tlen : 4 + tlen])[0]
            cmd_json = json.loads(pbody[4 + tlen :].decode("utf-8"))
            assert verify_command_sig(cmd_json, secret=HMAC_SECRET)

            # Send PUBACK
            writer.write(struct.pack("!BBH", 0x40, 2, pid))
            # Send ESP32 /ack
            ack_payload = json.dumps({"cmdId": cmd_json["cmdId"], "ok": True, "reason": "CAL_FORWARDED", "ts": int(time.time())}).encode("utf-8")
            avh = _encode_utf8("ha-farm/esp32-01/ack") + struct.pack("!H", 42)
            writer.write(bytes([0x32]) + _encode_remaining_length(len(avh) + len(ack_payload)) + avh + ack_payload)
            await writer.drain()
            await asyncio.sleep(0.2)
        finally:
            writer.close()

    srv = await asyncio.start_server(mock_broker_handler, "127.0.0.1", 0)
    port = srv.sockets[0].getsockname()[1]

    bridge = MqttHardwareBridge(host="127.0.0.1", port=port, use_tls=False, device_id="esp32-01", on_event=on_evt)
    task = asyncio.create_task(bridge.run_forever())
    try:
        for _ in range(30):
            if bridge.broker_connected and received_events:
                break
            await asyncio.sleep(0.05)
        assert bridge.broker_connected, "Bridge failed to connect to MQTT broker"
        assert any(e[0] == "telemetry" for e in received_events), "Bridge did not receive telemetry"

        ts = int(time.time())
        cmd = {
            "cmdId": "cmd-mqtt-test-01",
            "ts": ts,
            "action": "CAL_VOLT",
            "target": 1,
            "val_x100": 1200,
            "sig": sign_command("cmd-mqtt-test-01", ts, "CAL_VOLT", 1, 1200, secret=HMAC_SECRET),
        }
        ack = await bridge.handle_command(cmd)
        assert ack["ok"] is True and ack["reason"] == "CAL_FORWARDED"
    finally:
        await bridge.stop()
        task.cancel()
        srv.close()
        await srv.wait_closed()
    print("REAL MQTT 3.1.1 TCP BRIDGE TEST PASSED!")


async def run_tests() -> None:
    app = create_app()
    async with TestClient(TestServer(app)) as client:
        # 1. Serve index.html
        r = await client.get("/")
        assert r.status == 200, f"GET / failed: {r.status}"
        html = await r.text()
        assert "HA-FARM OS" in html

        # 2. Unauthorized state request blocked
        r = await client.get("/api/devices/esp32-01/state")
        assert r.status == 401

        # 3. Login as ADMIN
        r = await client.post("/api/auth/login", json={"email": "admin@hafarm.local", "password": "Admin@123"})
        assert r.status == 200, f"Admin login failed: {r.status}"
        admin_data = await r.json()
        admin_token = admin_data["accessToken"]
        assert admin_data["user"]["role"] == "ADMIN"
        headers_admin = {"Authorization": f"Bearer {admin_token}"}

        # 4. Fetch state & history
        r = await client.get("/api/devices/esp32-01/state", headers=headers_admin)
        assert r.status == 200
        st = await r.json()
        assert st["device"]["wifiSsid"] == "TMH"
        assert st["telemetry"]["fsm"] == "NORMAL"

        r = await client.get("/api/devices/esp32-01/history?range=24h", headers=headers_admin)
        assert r.status == 200
        hist = await r.json()
        assert hist["count"] >= 40

        # 5. Send HMAC-signed calibration command (CAL_VOLT 1200 -> 12.00V)
        r = await client.post(
            "/api/devices/esp32-01/command",
            headers=headers_admin,
            json={"action": "CAL_VOLT", "target": 1, "val_x100": 1200},
        )
        assert r.status == 200, f"CAL_VOLT failed: {await r.text()}"
        cmd_res = await r.json()
        assert cmd_res["ack"]["ok"] is True
        assert cmd_res["ack"]["reason"] == "CAL_FORWARDED"
        assert len(cmd_res["cmd"]["sig"]) == 64

        # 6. Test Rate Limiter on switch commands (1 per 2s)
        r1 = await client.post(
            "/api/devices/esp32-01/command",
            headers=headers_admin,
            json={"action": "SET_M2", "target": 0, "val_x100": 0},
        )
        assert r1.status == 200
        r2 = await client.post(
            "/api/devices/esp32-01/command",
            headers=headers_admin,
            json={"action": "SET_M1", "target": 0, "val_x100": 0},
        )
        assert r2.status == 429, f"Expected 429 rate limit, got {r2.status}"

        # 7. Test Replay & Invalid HMAC directly on twin
        twin = app["state"].twin
        replay_ack = await twin.handle_command(cmd_res["cmd"])
        assert replay_ack["ok"] is False and replay_ack["reason"] == "REPLAY_BLOCKED"

        bad_sig_cmd = {**cmd_res["cmd"], "cmdId": "cmd-test-bad-sig", "sig": "0" * 64}
        bad_ack = await twin.handle_command(bad_sig_cmd)
        assert bad_ack["ok"] is False and bad_ack["reason"] == "INVALID_HMAC"

        expired_cmd = {**cmd_res["cmd"], "cmdId": "cmd-test-expired", "ts": int(time.time()) - 60}
        exp_ack = await twin.handle_command(expired_cmd)
        assert exp_ack["ok"] is False and exp_ack["reason"] == "TIMESTAMP_EXPIRED"

        # 8. Test RBAC: VIEWER cannot send commands
        rv = await client.post("/api/auth/login", json={"email": "viewer@hafarm.local", "password": "Viewer@123"})
        assert rv.status == 200
        viewer_token = (await rv.json())["accessToken"]
        r_forbid = await client.post(
            "/api/devices/esp32-01/command",
            headers={"Authorization": f"Bearer {viewer_token}"},
            json={"action": "STOP", "target": 0, "val_x100": 0},
        )
        assert r_forbid.status == 403

        # 9. Test Audit CSV export
        rcsv = await client.get("/api/devices/esp32-01/audit?format=csv", headers=headers_admin)
        assert rcsv.status == 200
        csv_text = await rcsv.text()
        assert "cmd_id,timestamp_utc" in csv_text and "CAL_VOLT" in csv_text

        # 10. Test WebSocket real-time stream
        async with client.ws_connect(f"/ws/realtime?token={admin_token}") as ws:
            msg1 = json.loads(await ws.receive_str())
            msg2 = json.loads(await ws.receive_str())
            msg3 = json.loads(await ws.receive_str())
            types = {msg1["type"], msg2["type"], msg3["type"]}
            assert types == {"lwt", "health", "telemetry"}, f"Unexpected WS frames: {types}"

        # 11. Reset sim state cleanly
        r_reset = await client.post(
            "/api/devices/esp32-01/simulate",
            headers=headers_admin,
            json={"scenario": "RESET_SIM"},
        )
        assert r_reset.status == 200

    print("ALL 11 BACKEND & SECURITY VERIFICATION CHECKS PASSED!")
    await test_real_mqtt_bridge_over_tcp()
    await test_embedded_mqtt_broker_with_esp32_client()


async def test_embedded_mqtt_broker_with_esp32_client() -> None:
    """Tests EmbeddedMqttBroker with a real TCP MQTT 3.1.1 client acting as ESP32-S3."""
    import struct

    events = []

    async def on_evt(t, p):
        events.append((t, p))

    broker = EmbeddedMqttBroker(listen_host="127.0.0.1", listen_port=0, device_id="esp32-01", on_event=on_evt)
    await broker.start()
    port = broker._server.sockets[0].getsockname()[1]

    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        # 1. ESP32 sends CONNECT with LWT
        will_topic = "ha-farm/esp32-01/lwt"
        will_msg = json.dumps({"online": False, "reason": "LWT_DISCONNECT"}).encode("utf-8")
        flags = 0x02 | 0x04  # Clean session + Will
        payload = _encode_utf8("esp32-01") + _encode_utf8(will_topic) + struct.pack("!H", len(will_msg)) + will_msg
        vh = _encode_utf8("MQTT") + bytes([4, flags]) + struct.pack("!H", 30)
        writer.write(bytes([0x10]) + _encode_remaining_length(len(vh) + len(payload)) + vh + payload)
        await writer.drain()
        connack = await reader.readexactly(4)
        assert connack == b"\x20\x02\x00\x00"

        # 2. ESP32 subscribes to ha-farm/esp32-01/cmd
        sub_vh = struct.pack("!H", 1)
        sub_pl = _encode_utf8("ha-farm/esp32-01/cmd") + bytes([1])
        writer.write(bytes([0x82]) + _encode_remaining_length(len(sub_vh) + len(sub_pl)) + sub_vh + sub_pl)
        await writer.drain()
        suback = await reader.readexactly(5)
        assert suback[0] == 0x90

        # 3. ESP32 publishes telemetry
        telem = {
            "ts": int(time.time()),
            "fsm": "NORMAL",
            "active": 1,
            "lock": False,
            "relays": {"pump": False, "lamp": True},
            "mega": {"dht1": [29.1, 68.0], "dht2": [29.0, 68.4], "soil": [45, 46, 45], "soilBal": 45, "soilOutlier": False, "ph": 6.75, "phCal": True, "volt": 12.20, "lux": 290},
            "espRef": {"temp": 28.9, "hum": 67.5, "lux": 300},
            "diff": {"t": 0.15, "h": 0.7, "lux": -10, "warn": False},
            "nodes": {"m1": {"alive": True, "role": "PRI", "hp": 99, "rtt": 6, "err": 0, "crc": 0}, "m2": {"alive": True, "role": "BKP", "hp": 100, "rtt": 6, "err": 0, "crc": 0}},
        }
        tb = json.dumps(telem).encode("utf-8")
        pvh = _encode_utf8("ha-farm/esp32-01/telemetry")
        writer.write(bytes([0x30]) + _encode_remaining_length(len(pvh) + len(tb)) + pvh + tb)
        await writer.drain()
        await asyncio.sleep(0.1)
        assert broker.online is True
        assert broker.latest_telemetry["mega"]["soilBal"] == 45

        # 4. Backend sends signed command -> ESP32 receives on /cmd and replies /ack
        ts = int(time.time())
        cmd = {
            "cmdId": "cmd-esp32-real-01",
            "ts": ts,
            "action": "SET_M2",
            "target": 0,
            "val_x100": 0,
            "sig": sign_command("cmd-esp32-real-01", ts, "SET_M2", 0, 0, secret=HMAC_SECRET),
        }
        cmd_task = asyncio.create_task(broker.handle_command(cmd))

        # ESP32 reads PUBLISH /cmd
        fixed = (await reader.readexactly(1))[0]
        assert (fixed >> 4) == 3
        rem = await _read_remaining_length(reader)
        pbody = await reader.readexactly(rem)
        tlen = struct.unpack("!H", pbody[:2])[0]
        topic = pbody[2 : 2 + tlen].decode("utf-8")
        assert topic == "ha-farm/esp32-01/cmd"
        got_cmd = json.loads(pbody[4 + tlen :].decode("utf-8"))
        assert verify_command_sig(got_cmd, secret=HMAC_SECRET)

        # ESP32 publishes /ack
        ack_b = json.dumps({"cmdId": got_cmd["cmdId"], "ok": True, "reason": "MODE_M2_LOCKED", "ts": int(time.time())}).encode("utf-8")
        avh = _encode_utf8("ha-farm/esp32-01/ack")
        writer.write(bytes([0x30]) + _encode_remaining_length(len(avh) + len(ack_b)) + avh + ack_b)
        await writer.drain()

        ack_res = await cmd_task
        assert ack_res["ok"] is True and ack_res["reason"] == "MODE_M2_LOCKED"

        # 5. Abrupt disconnect triggers LWT -> online becomes False
        writer.close()
        await writer.wait_closed()
        await asyncio.sleep(0.15)
        assert broker.online is False
    finally:
        await broker.stop()
    print("EMBEDDED MQTT BROKER + ESP32 CLIENT + LWT TEST PASSED!")


if __name__ == "__main__":
    asyncio.run(run_tests())
