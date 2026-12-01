"""单用户鉴权：可选本地访问口令与会话管理。"""
from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import timedelta

from . import config as cfg
from . import db
from .clock import local_now, to_local_iso
from .errors import RateLimitError
from .ratelimit import SlidingWindow

SESSION_COOKIE = "csu_dk_session"


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


limiters = {
    "verify_ip": SlidingWindow(cfg.config.verify_ip.window_ms, cfg.config.verify_ip.max),
}


def auth_required() -> bool:
    return bool(cfg.config.password)


def _enforce(limiter: SlidingWindow, key: str, message: str) -> None:
    verdict = limiter.take(key)
    if not verdict.ok:
        raise RateLimitError(f"{message}，请 {verdict.retry_after_sec} 秒后再试", verdict.retry_after_sec)


@dataclass(frozen=True)
class VerifyResult:
    ok: bool
    token: str | None = None
    reason: str = ""


def verify_password(password: object, ip: str = "unknown",
                    user_agent: str | None = None) -> VerifyResult:
    if not auth_required():
        return VerifyResult(True, token=None)

    _enforce(limiters["verify_ip"], ip, "尝试过于频繁")
    provided = str(password or "")
    expected = cfg.config.password
    if not provided or not hmac.compare_digest(provided.encode(), expected.encode()):
        return VerifyResult(False, reason="访问口令不正确")

    now = local_now(cfg.config.tz)
    with db.transaction():
        token = _insert_session(now, user_agent)
    return VerifyResult(True, token=token)


def _insert_session(now, user_agent: str | None) -> str:
    token = secrets.token_urlsafe(32)
    db.insert_session(
        _sha256(token),
        to_local_iso(now),
        to_local_iso(now + timedelta(days=cfg.config.session_days)),
        (user_agent or "")[:200],
    )
    db.trim_sessions(cfg.config.max_sessions_per_user)
    return token


def create_session(user_agent: str = "") -> str:
    return _insert_session(local_now(cfg.config.tz), user_agent)


def resolve_session(token: str | None) -> bool:
    if not auth_required():
        return True
    if not token:
        return False
    row = db.find_session(_sha256(token))
    if not row:
        return False
    if to_local_iso(local_now(cfg.config.tz)) > row["expires_at"]:
        db.delete_session(row["token_hash"])
        return False
    return True


def destroy_session(token: str | None) -> None:
    if token:
        db.delete_session(_sha256(token))


def session_cookie_options() -> dict:
    """Cookie 是否仅通过 HTTPS 发送由部署配置决定。"""
    return {
        "httponly": True,
        "samesite": "lax",
        "path": "/",
        "secure": cfg.config.cookie_secure,
        "max_age": cfg.config.session_days * 86_400,
    }
