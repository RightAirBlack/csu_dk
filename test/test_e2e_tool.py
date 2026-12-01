"""端到端脚本行为检查。"""
from __future__ import annotations

import pytest

from tools import e2e


@pytest.fixture(autouse=True)
def reset_script(monkeypatch):
    monkeypatch.setattr(e2e, "PASSWORD", "secret")
    monkeypatch.setattr(e2e, "CSU_USER", None)
    monkeypatch.setattr(e2e, "CSU_PASS", None)
    monkeypatch.setattr(e2e, "cookie", None)
    monkeypatch.setattr(e2e, "failures", 0)


def test_non_json_health_stops_early(monkeypatch):
    monkeypatch.setattr(e2e, "call", lambda *_args, **_kwargs: (502, "Bad Gateway"))
    assert e2e.main() == 1


def test_no_auth_mode_skips_login(monkeypatch):
    calls = []

    def fake_call(path, method="GET", body=None):
        calls.append((path, method, body))
        if path == "/api/health":
            return 200, {"ok": True, "authRequired": False}
        if path == "/api/accounts":
            return 200, {"accounts": []}
        raise AssertionError(f"意外请求：{path}")

    monkeypatch.setattr(e2e, "call", fake_call)
    assert e2e.main() == 0
    assert [path for path, _, _ in calls] == ["/api/health", "/api/accounts"]


def test_auth_mode_checks_login_and_rate_limit(monkeypatch, capsys):
    def fake_call(path, _method="GET", body=None):
        if path == "/api/health":
            return 200, {"ok": True, "authRequired": True}
        if path == "/api/auth/login":
            return 429, {"error": "尝试过于频繁"}
        raise AssertionError(f"意外请求：{path}")

    monkeypatch.setattr(e2e, "call", fake_call)
    assert e2e.main() == 1
    assert "限流" in capsys.readouterr().out


def test_auth_mode_logs_in_and_lists_accounts(monkeypatch):
    def fake_call(path, _method="GET", body=None):
        if path == "/api/health":
            return 200, {"ok": True, "authRequired": True}
        if path == "/api/auth/login":
            if body["password"] == e2e.PASSWORD:
                e2e.cookie = "csu_dk_session=fake"
                return 200, {"ok": True}
            return 400, {"error": "访问口令不正确"}
        if path == "/api/accounts":
            return 200, {"accounts": []}
        raise AssertionError(f"意外请求：{path}")

    monkeypatch.setattr(e2e, "call", fake_call)
    assert e2e.main() == 0
