"""
HA-FARM OS — Security Module (Layer 2, 3, 4)
- Password hashing (scrypt with random salt)
- JWT HS256 Access Token (15m) & Refresh Token (7d)
- HMAC-SHA256 Command Signer & Verifier (matches ESP32-S3 net_mqtt_bridge.h)
- Switch Command Rate Limiter (max 1 switch command / 2s)
"""

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from typing import Any, Dict, Optional, Tuple

JWT_SECRET = os.environ.get("JWT_SECRET", "ha-farm-os-jwt-secret-key-2026-prod-change-me")
HMAC_SECRET = os.environ.get("HMAC_SECRET", "ha-farm-esp32-01-hmac-secret-tmh-2026")
ACCESS_TOKEN_TTL = 15 * 60       # 15 minutes
REFRESH_TOKEN_TTL = 7 * 86400    # 7 days

SWITCH_ACTIONS = {"SET_M1", "SET_M2", "STOP", "RESUME"}
ALL_ACTIONS = {
    "SET_M1", "SET_M2", "STOP", "RESUME",
    "SOIL_DRY", "SOIL_WET", "BAL_SOIL", "BAL_DHT",
    "CAL_PH7", "CAL_PH686", "CAL_PH4", "CAL_PH9",
    "CAL_VOLT", "CAL_RESET",
}


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=16384, r=8, p=1, dklen=32)
    return f"scrypt${base64.b64encode(salt).decode()}${base64.b64encode(dk).decode()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, salt_b64, dk_b64 = stored.split("$", 2)
        if algo != "scrypt":
            return False
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(dk_b64)
        actual = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=16384, r=8, p=1, dklen=32)
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(s: str) -> bytes:
    pad = "=" * (-len(s) % 4)
    return base64.urlsafe_b64decode(s + pad)


def create_jwt(payload: Dict[str, Any], ttl_seconds: int, token_type: str = "access") -> str:
    now = int(time.time())
    header = {"alg": "HS256", "typ": "JWT"}
    body = {
        **payload,
        "type": token_type,
        "iat": now,
        "exp": now + ttl_seconds,
    }
    h_b64 = _b64url_encode(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    b_b64 = _b64url_encode(json.dumps(body, separators=(",", ":")).encode("utf-8"))
    signing_input = f"{h_b64}.{b_b64}".encode("ascii")
    sig = hmac.new(JWT_SECRET.encode("utf-8"), signing_input, hashlib.sha256).digest()
    return f"{h_b64}.{b_b64}.{_b64url_encode(sig)}"


def verify_jwt(token: str, expected_type: str = "access") -> Optional[Dict[str, Any]]:
    try:
        parts = token.split(".")
        if len(parts) != 3:
            return None
        h_b64, b_b64, sig_b64 = parts
        signing_input = f"{h_b64}.{b_b64}".encode("ascii")
        expected_sig = hmac.new(JWT_SECRET.encode("utf-8"), signing_input, hashlib.sha256).digest()
        actual_sig = _b64url_decode(sig_b64)
        if not hmac.compare_digest(expected_sig, actual_sig):
            return None
        body = json.loads(_b64url_decode(b_b64).decode("utf-8"))
        if body.get("type") != expected_type:
            return None
        if int(body.get("exp", 0)) < int(time.time()):
            return None
        return body
    except Exception:
        return None


def sign_command(cmd_id: str, ts: int, action: str, target: int, val_x100: int, secret: str = HMAC_SECRET) -> str:
    """Matches ESP32-S3 mqttOnMessage: `${cmdId}|${ts}|${action}|${target}|${val_x100}` -> 64 lowercase hex."""
    sign_base = f"{cmd_id}|{ts}|{action}|{target}|{val_x100}"
    return hmac.new(secret.encode("utf-8"), sign_base.encode("utf-8"), hashlib.sha256).hexdigest()


def verify_command_sig(cmd: Dict[str, Any], secret: str = HMAC_SECRET) -> bool:
    try:
        expected = sign_command(
            str(cmd["cmdId"]),
            int(cmd["ts"]),
            str(cmd["action"]),
            int(cmd["target"]),
            int(cmd["val_x100"]),
            secret=secret,
        )
        return hmac.compare_digest(expected, str(cmd.get("sig", "")))
    except Exception:
        return False


class SwitchRateLimiter:
    """Enforces max 1 switch command per 2 seconds per device."""

    def __init__(self, min_interval_sec: float = 2.0):
        self.min_interval = min_interval_sec
        self._last_ts: Dict[str, float] = {}

    def check_and_record(self, key: str) -> Tuple[bool, float]:
        now = time.monotonic()
        last = self._last_ts.get(key, 0.0)
        elapsed = now - last
        if elapsed < self.min_interval:
            return False, round(self.min_interval - elapsed, 2)
        self._last_ts[key] = now
        return True, 0.0
