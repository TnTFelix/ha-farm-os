"""
HA-FARM OS — Backend API & Real-Time WebSocket Server (aiohttp)
Implements all endpoints from Blueprint Section 7:
  - POST /api/auth/login, /api/auth/refresh, /api/auth/logout, GET /api/auth/me
  - GET  /api/devices/esp32-01/state
  - GET  /api/devices/esp32-01/history?range=24h|7d
  - POST /api/devices/esp32-01/command
  - GET  /api/devices/esp32-01/audit?format=json|csv
  - GET  /api/devices/esp32-01/fsm-events
  - POST /api/devices/esp32-01/simulate
  - WS   /ws/realtime?token=<jwt>
"""

import asyncio
import csv
import io
import json
import os
import time
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Set

from aiohttp import WSMsgType, web

from db import Database
from hardware_sim import ThreeChipHardwareTwin
from mqtt_bridge import MqttHardwareBridge
from mqtt_broker import EmbeddedMqttBroker, get_local_lan_ips
from security import (
    ACCESS_TOKEN_TTL,
    ALL_ACTIONS,
    HMAC_SECRET,
    REFRESH_TOKEN_TTL,
    SWITCH_ACTIONS,
    SwitchRateLimiter,
    create_jwt,
    sign_command,
    verify_jwt,
    verify_password,
)

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FRONTEND_DIR = os.path.join(ROOT_DIR, "frontend")


def _load_dotenv() -> None:
    """Loads key=value pairs from ha-farm-os/.env if present (no external deps)."""
    env_path = os.path.join(ROOT_DIR, ".env")
    if not os.path.isfile(env_path):
        return
    with open(env_path, "r", encoding="utf-8") as f:
        for raw in f:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_dotenv()


class AppState:
    def __init__(self) -> None:
        self.db = Database()
        self.rate_limiter = SwitchRateLimiter(min_interval_sec=2.0)
        self.ws_clients: Set[web.WebSocketResponse] = set()
        self.cmd_seq = 100
        self.device_id = os.environ.get("DEVICE_ID", "esp32-01")
        self.hardware_mode = os.environ.get("HARDWARE_MODE", "sim").lower()
        self.hmac_secret = os.environ.get("HMAC_SECRET", HMAC_SECRET)

        if self.hardware_mode == "broker":
            self.mqtt = EmbeddedMqttBroker(
                listen_host=os.environ.get("MQTT_BROKER_HOST", "0.0.0.0"),
                listen_port=int(os.environ.get("MQTT_PORT", "1883")),
                device_id=self.device_id,
                auth_username=os.environ.get("MQTT_USERNAME", ""),
                auth_password=os.environ.get("MQTT_PASSWORD", ""),
                on_event=self.handle_hardware_event,
            )
            self.twin = self.mqtt
        elif self.hardware_mode == "mqtt":
            self.mqtt = MqttHardwareBridge(
                host=os.environ.get("MQTT_HOST", "127.0.0.1"),
                port=int(os.environ.get("MQTT_PORT", "1883")),
                use_tls=os.environ.get("MQTT_USE_TLS", "0") in ("1", "true", "True"),
                ca_cert=os.environ.get("MQTT_CA_CERT", ""),
                username=os.environ.get("MQTT_USERNAME", ""),
                password=os.environ.get("MQTT_PASSWORD", ""),
                device_id=self.device_id,
                on_event=self.handle_hardware_event,
            )
            self.twin = self.mqtt
        else:
            self.mqtt = None
            self.twin = ThreeChipHardwareTwin(
                device_id=self.device_id,
                hmac_secret=self.hmac_secret,
                on_event=self.handle_hardware_event,
            )
        self._bg_task: Optional[asyncio.Task] = None

    async def broadcast(self, event_type: str, data: Dict[str, Any]) -> None:
        if not self.ws_clients:
            return
        msg = json.dumps({"type": event_type, "data": data})
        dead = []
        for ws in list(self.ws_clients):
            try:
                await ws.send_str(msg)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.ws_clients.discard(ws)

    async def handle_hardware_event(self, event_type: str, payload: Dict[str, Any]) -> None:
        if event_type == "telemetry":
            # Persist every 5 seconds to keep SQLite snappy
            if payload["ts"] % 5 == 0:
                self.db.insert_telemetry("esp32-01", payload)
            await self.broadcast("telemetry", payload)
        elif event_type == "health":
            self.db.update_device_status("esp32-01", bool(payload.get("online", True)))
            await self.broadcast("health", payload)
        elif event_type == "fsm_event":
            ev = self.db.insert_fsm_event(
                "esp32-01",
                payload["from_state"],
                payload["to_state"],
                payload["reason"],
                payload["m1_hp"],
                payload["m2_hp"],
            )
            await self.broadcast("fsm_event", ev)
        elif event_type == "lwt":
            await self.broadcast("lwt", payload)

    async def telemetry_loop(self) -> None:
        if self.hardware_mode in ("mqtt", "broker") and self.mqtt is not None:
            await self.mqtt.run_forever()
            return
        while True:
            try:
                await self.twin.step_1s()
            except asyncio.CancelledError:
                break
            except Exception as exc:
                print(f"[telemetry_loop] error: {exc}")
            await asyncio.sleep(1.0)


def get_auth_user(request: web.Request) -> Optional[Dict[str, Any]]:
    auth = request.headers.get("Authorization", "")
    if auth.startswith("Bearer "):
        token = auth[7:].strip()
        return verify_jwt(token, expected_type="access")
    return None


def require_auth(roles: Optional[Set[str]] = None):
    def decorator(handler):
        async def wrapper(request: web.Request) -> web.StreamResponse:
            user = get_auth_user(request)
            if not user:
                return web.json_response({"error": "UNAUTHORIZED", "message": "Vui lòng đăng nhập"}, status=401)
            if roles and user.get("role") not in roles:
                return web.json_response(
                    {"error": "FORBIDDEN", "message": f"Quyền {user.get('role')} không được phép thao tác này"},
                    status=403,
                )
            request["user"] = user
            return await handler(request)
        return wrapper
    return decorator


# ── Auth Endpoints ──────────────────────────────────────────────────────────

async def post_login(request: web.Request) -> web.Response:
    state: AppState = request.app["state"]
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "BAD_JSON"}, status=400)

    email = str(body.get("email", "")).strip().lower()
    password = str(body.get("password", ""))
    user = state.db.get_user_by_email(email)
    if not user or not verify_password(password, user["password_hash"]):
        return web.json_response({"error": "INVALID_CREDENTIALS", "message": "Email hoặc mật khẩu không đúng"}, status=401)

    claims = {
        "sub": user["id"],
        "email": user["email"],
        "name": user["full_name"],
        "role": user["role"],
    }
    access_token = create_jwt(claims, ACCESS_TOKEN_TTL, "access")
    refresh_token = create_jwt({"sub": user["id"]}, REFRESH_TOKEN_TTL, "refresh")

    resp = web.json_response(
        {
            "accessToken": access_token,
            "expiresIn": ACCESS_TOKEN_TTL,
            "user": {
                "id": user["id"],
                "email": user["email"],
                "fullName": user["full_name"],
                "role": user["role"],
            },
        }
    )
    resp.set_cookie(
        "refresh_token",
        refresh_token,
        httponly=True,
        samesite="Strict",
        max_age=REFRESH_TOKEN_TTL,
        path="/api/auth",
    )
    return resp


async def post_refresh(request: web.Request) -> web.Response:
    state: AppState = request.app["state"]
    rt = request.cookies.get("refresh_token")
    if not rt:
        return web.json_response({"error": "NO_REFRESH_TOKEN"}, status=401)
    claims = verify_jwt(rt, expected_type="refresh")
    if not claims:
        return web.json_response({"error": "INVALID_REFRESH_TOKEN"}, status=401)
    user = state.db.get_user_by_id(claims["sub"])
    if not user:
        return web.json_response({"error": "USER_NOT_FOUND"}, status=401)

    new_claims = {
        "sub": user["id"],
        "email": user["email"],
        "name": user["full_name"],
        "role": user["role"],
    }
    access_token = create_jwt(new_claims, ACCESS_TOKEN_TTL, "access")
    return web.json_response(
        {
            "accessToken": access_token,
            "expiresIn": ACCESS_TOKEN_TTL,
            "user": {
                "id": user["id"],
                "email": user["email"],
                "fullName": user["full_name"],
                "role": user["role"],
            },
        }
    )


async def post_logout(request: web.Request) -> web.Response:
    resp = web.json_response({"ok": True})
    resp.del_cookie("refresh_token", path="/api/auth")
    return resp


@require_auth()
async def get_me(request: web.Request) -> web.Response:
    u = request["user"]
    return web.json_response(
        {"id": u["sub"], "email": u["email"], "fullName": u["name"], "role": u["role"]}
    )


# ── Device Telemetry, History, Command & Audit ──────────────────────────────

@require_auth()
async def get_device_state(request: web.Request) -> web.Response:
    state: AppState = request.app["state"]
    dev = state.db.get_device("esp32-01")
    return web.json_response(
        {
            "mode": state.hardware_mode,
            "mqttBroker": f"{state.mqtt.host}:{state.mqtt.port}" if state.mqtt else None,
            "mqttConnected": bool(state.mqtt.broker_connected) if state.mqtt else True,
            "lanIps": get_local_lan_ips(),
            "espPeer": getattr(state.mqtt, "esp_peer", None),
            "device": {
                "id": state.device_id,
                "name": dev["name"],
                "wifiSsid": dev["wifi_ssid"],
                "online": state.twin.online,
                "lastSeen": dev["last_seen"],
            },
            "telemetry": state.twin.latest_telemetry,
            "health": state.twin.latest_health,
            "mqttTopics": {
                "telemetry": f"ha-farm/{state.device_id}/telemetry",
                "health": f"ha-farm/{state.device_id}/health",
                "lwt": f"ha-farm/{state.device_id}/lwt",
                "cmd": f"ha-farm/{state.device_id}/cmd",
                "ack": f"ha-farm/{state.device_id}/ack",
            },
        }
    )


@require_auth()
async def get_device_history(request: web.Request) -> web.Response:
    state: AppState = request.app["state"]
    rng = request.query.get("range", "24h")
    if rng not in ("24h", "7d"):
        rng = "24h"
    rows = state.db.get_history("esp32-01", rng)
    return web.json_response({"range": rng, "count": len(rows), "items": rows})


@require_auth(roles={"ADMIN", "OPERATOR"})
async def post_device_command(request: web.Request) -> web.Response:
    state: AppState = request.app["state"]
    user = request["user"]
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "BAD_JSON"}, status=400)

    action = str(body.get("action", "")).upper()
    target = int(body.get("target", 0))
    val_x100 = int(body.get("val_x100", 0))

    if action not in ALL_ACTIONS:
        return web.json_response({"error": "UNKNOWN_ACTION", "message": f"Mã lệnh không hợp lệ: {action}"}, status=400)

    # Rate limit switch commands (1 per 2 seconds)
    if action in SWITCH_ACTIONS:
        allowed, wait_sec = state.rate_limiter.check_and_record("esp32-01:switch")
        if not allowed:
            return web.json_response(
                {
                    "error": "RATE_LIMITED",
                    "message": f"Giới hạn chuyển mạch: vui lòng đợi {wait_sec}s",
                    "retryAfter": wait_sec,
                },
                status=429,
            )

    state.cmd_seq += 1
    date_str = datetime.now(timezone.utc).strftime("%Y%m%d")
    cmd_id = f"cmd-{date_str}-{state.cmd_seq:04d}"
    ts = int(time.time())
    sig = sign_command(cmd_id, ts, action, target, val_x100, secret=state.hmac_secret)

    mqtt_cmd = {
        "cmdId": cmd_id,
        "ts": ts,
        "action": action,
        "target": target,
        "val_x100": val_x100,
        "sig": sig,
    }

    t0 = time.monotonic()
    try:
        ack = await asyncio.wait_for(state.twin.handle_command(mqtt_cmd), timeout=3.0)
    except asyncio.TimeoutError:
        ack = {"cmdId": cmd_id, "ok": False, "reason": "ACK_TIMEOUT_3S", "ts": int(time.time())}
    latency_ms = int((time.monotonic() - t0) * 1000)

    ip = request.remote or "127.0.0.1"
    audit_row = state.db.insert_command_audit(
        cmd_id=cmd_id,
        device_id="esp32-01",
        user_id=user["sub"],
        user_email=user["email"],
        ip_address=ip,
        action=action,
        target=target,
        val_x100=val_x100,
        ack_ok=bool(ack.get("ok")),
        ack_reason=str(ack.get("reason", "")),
        latency_ms=latency_ms,
    )

    await state.broadcast("ack", {**ack, "action": action, "audit": audit_row})
    return web.json_response(
        {
            "cmd": mqtt_cmd,
            "ack": ack,
            "latencyMs": latency_ms,
            "audit": audit_row,
        },
        status=200 if ack.get("ok") else 409,
    )


@require_auth()
async def get_device_audit(request: web.Request) -> web.Response:
    state: AppState = request.app["state"]
    fmt = request.query.get("format", "json").lower()
    rows = state.db.get_command_audit("esp32-01", limit=200)

    if fmt == "csv":
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(["cmd_id", "timestamp_utc", "device_id", "user_email", "ip_address", "action", "target", "val_x100", "ack_ok", "ack_reason", "latency_ms"])
        for r in rows:
            ts_str = datetime.fromtimestamp(r["created_at"], tz=timezone.utc).isoformat()
            writer.writerow([
                r["cmd_id"], ts_str, r["device_id"], r["user_email"], r["ip_address"],
                r["action"], r["target"], r["val_x100"], bool(r["ack_ok"]), r["ack_reason"], r["latency_ms"],
            ])
        return web.Response(
            text=buf.getvalue(),
            headers={
                "Content-Type": "text/csv; charset=utf-8",
                "Content-Disposition": 'attachment; filename="ha-farm-audit-esp32-01.csv"',
            },
        )

    return web.json_response({"items": rows})


@require_auth()
async def get_fsm_events(request: web.Request) -> web.Response:
    state: AppState = request.app["state"]
    return web.json_response({"items": state.db.get_fsm_events("esp32-01", limit=50)})


@require_auth(roles={"ADMIN", "OPERATOR"})
async def post_simulate(request: web.Request) -> web.Response:
    state: AppState = request.app["state"]
    if state.hardware_mode in ("mqtt", "broker"):
        return web.json_response(
            {"error": "SIMULATION_DISABLED_IN_REAL_MODE", "message": "Đang bật chế độ kết nối ESP32-S3 thật — tắt giả lập."},
            status=400,
        )
    body = await request.json()
    scenario = str(body.get("scenario", "")).upper()
    res = await state.twin.inject_simulation(scenario)
    return web.json_response(res)


# ── Real-Time WebSocket ─────────────────────────────────────────────────────

async def ws_realtime(request: web.Request) -> web.StreamResponse:
    state: AppState = request.app["state"]
    token = request.query.get("token", "")
    user = verify_jwt(token, expected_type="access")
    if not user:
        return web.json_response({"error": "UNAUTHORIZED"}, status=401)

    ws = web.WebSocketResponse(heartbeat=25.0)
    await ws.prepare(request)
    state.ws_clients.add(ws)

    # Immediately push current snapshot
    await ws.send_str(json.dumps({"type": "lwt", "data": {"online": state.twin.online}}))
    await ws.send_str(json.dumps({"type": "health", "data": state.twin.latest_health}))
    await ws.send_str(json.dumps({"type": "telemetry", "data": state.twin.latest_telemetry}))

    try:
        async for msg in ws:
            if msg.type == WSMsgType.TEXT and msg.data == "ping":
                await ws.send_str("pong")
            elif msg.type == WSMsgType.ERROR:
                break
    finally:
        state.ws_clients.discard(ws)
    return ws


# ── Static Frontend Serving ─────────────────────────────────────────────────

async def serve_index(request: web.Request) -> web.FileResponse:
    return web.FileResponse(os.path.join(FRONTEND_DIR, "index.html"))


async def on_startup(app: web.Application) -> None:
    state: AppState = app["state"]
    state._bg_task = asyncio.create_task(state.telemetry_loop())


async def on_cleanup(app: web.Application) -> None:
    state: AppState = app["state"]
    if state.mqtt:
        await state.mqtt.stop()
    if state._bg_task:
        state._bg_task.cancel()
        try:
            await state._bg_task
        except asyncio.CancelledError:
            pass
    for ws in list(state.ws_clients):
        await ws.close()


def create_app() -> web.Application:
    app = web.Application()
    app["state"] = AppState()
    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)

    # Auth
    app.router.add_post("/api/auth/login", post_login)
    app.router.add_post("/api/auth/refresh", post_refresh)
    app.router.add_post("/api/auth/logout", post_logout)
    app.router.add_get("/api/auth/me", get_me)

    # Device APIs
    app.router.add_get("/api/devices/esp32-01/state", get_device_state)
    app.router.add_get("/api/devices/esp32-01/history", get_device_history)
    app.router.add_post("/api/devices/esp32-01/command", post_device_command)
    app.router.add_get("/api/devices/esp32-01/audit", get_device_audit)
    app.router.add_get("/api/devices/esp32-01/fsm-events", get_fsm_events)
    app.router.add_post("/api/devices/esp32-01/simulate", post_simulate)

    # WebSocket
    app.router.add_get("/ws/realtime", ws_realtime)

    # Frontend static assets
    app.router.add_get("/", serve_index)
    if os.path.isdir(FRONTEND_DIR):
        app.router.add_static("/assets", os.path.join(FRONTEND_DIR, "assets"))

    return app


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8080"))
    host = os.environ.get("HOST", "127.0.0.1")
    print(f"HA-FARM OS Server starting on http://{host}:{port}")
    web.run_app(create_app(), host=host, port=port, print=None)
