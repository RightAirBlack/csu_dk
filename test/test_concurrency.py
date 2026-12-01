"""并发与多进程边界：口令会话裁剪、并发防重、锁回收、调度租约。"""
from __future__ import annotations

import threading
from datetime import timedelta

import pytest

from app import auth, db
from app import config as cfg
from app.checkin import relogin
from app.clock import local_now, to_local_iso
from app.crypto import encrypt_secret
from app.errors import RateLimitError
from app.locks import active_lock_count, lock_for


def run_concurrently(count: int, fn):
    barrier = threading.Barrier(count)
    results: list = [None] * count

    def worker(index: int) -> None:
        barrier.wait()                      # 尽量让它们真的同时开始
        results[index] = fn(index)

    threads = [threading.Thread(target=worker, args=(index,)) for index in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    return results


def test_concurrent_password_logins_trim_sessions(monkeypatch):
    from app.ratelimit import SlidingWindow

    monkeypatch.setattr(cfg.config, "password", "secret")
    monkeypatch.setattr(cfg.config, "max_sessions_per_user", 3)
    monkeypatch.setitem(auth.limiters, "verify_ip", SlidingWindow(86_400_000, 100))
    db._exec("DELETE FROM sessions")

    results = run_concurrently(8, lambda _i: auth.verify_password("secret", "127.0.0.1", "concurrent"))
    assert all(result.ok and result.token for result in results)
    sessions = db._all("SELECT token_hash FROM sessions")
    assert len(sessions) == 3


def test_wrong_password_creates_no_session(monkeypatch):
    monkeypatch.setattr(cfg.config, "password", "secret")
    auth.limiters["verify_ip"].reset()
    db._exec("DELETE FROM sessions")

    result = auth.verify_password("wrong", "127.0.0.1", "t")
    assert not result.ok
    assert db._all("SELECT token_hash FROM sessions") == []


def test_concurrent_create_same_username_produces_single_row(monkeypatch):
    monkeypatch.setattr("app.accounts.verify_login", lambda *_args, **_kw: {
        "location": {"canDk": True, "yxMc": "升华8栋"},
        "address": "升华8栋",
        "session": {"token": "t", "casual": "c", "cookies": "[]"},
        "window": ("20:00", "22:30"),
    })
    from app.accounts import create_or_update

    results = run_concurrently(6, lambda _i: create_or_update({"csuUsername": "977700001", "password": "x"}))
    account_ids = {item["account_id"] for item in results}
    assert len(account_ids) == 1
    assert db.count_accounts() == 1
    db._exec("DELETE FROM accounts WHERE csu_username = ?", ("977700001",))


def test_lock_registry_is_recycled():
    assert active_lock_count() == 0
    for index in range(50):
        with lock_for(f"add:tmp-{index}"):
            assert active_lock_count() >= 1
    assert active_lock_count() == 0, "不同 key 的锁用完应当回收，不能只增不减"


def test_relogin_cooldown_lives_in_service_layer():
    now = to_local_iso(local_now(cfg.config.tz))
    account = db.insert_account({
        "csu_username": "977800001", "password_enc": encrypt_secret("x"),
        "enabled": 1, "dkdz": "", "created_at": now, "updated_at": now,
    })
    first = relogin(db.get_account_by_id(account["id"]))
    assert first["ok"] is False

    with pytest.raises(RateLimitError):
        relogin(db.get_account_by_id(account["id"]))

    db.delete_account(account["id"])


def test_scheduler_lease_allows_only_one_owner():
    from app.scheduler import lease_stale_seconds

    now = local_now(cfg.config.tz)
    fresh = to_local_iso(now)
    stale = to_local_iso(now - timedelta(seconds=lease_stale_seconds() + 1))

    assert db.acquire_scheduler_lease("host:1", fresh, stale) is True
    assert db.acquire_scheduler_lease("host:2", fresh, stale) is False   # 已有持有者
    assert db.heartbeat_scheduler_lease("host:1", fresh) is True
    assert db.heartbeat_scheduler_lease("host:2", fresh) is False        # 非持有者续不了租

    later = to_local_iso(now + timedelta(seconds=lease_stale_seconds() + 10))
    assert db.acquire_scheduler_lease("host:2", later, to_local_iso(now + timedelta(seconds=1))) is True
    assert db.heartbeat_scheduler_lease("host:1", later) is False        # 原持有者已被顶掉

    db._exec("DELETE FROM scheduler_lease")


def test_schema_has_what_the_code_needs():
    structure = db._structure(db._conn)
    for table in ("accounts", "records", "sessions", "scheduler_lease",
                  "verifications", "credential_notices", "schedule_notices"):
        assert table in structure, f"缺表：{table}"
    for legacy in ("users", "login_codes"):
        assert legacy not in structure, f"多余旧表：{legacy}"
    for column in ("auth_error", "password_enc", "cookies", "token_at"):
        assert column in structure["accounts"], f"accounts 缺列：{column}"
    assert "user_id" not in structure["accounts"]
    assert "user_id" not in structure["sessions"]

    rows = db._all("SELECT name, sql FROM sqlite_master WHERE type = 'index' AND tbl_name = 'records'")
    index = next(row for row in rows if row["name"] == "idx_records_account")
    assert "account_id" in index["sql"]


def test_lease_is_released_on_clean_shutdown():
    from app import scheduler as sched

    now = local_now(cfg.config.tz)
    assert db.acquire_scheduler_lease("host:9", to_local_iso(now), to_local_iso(now)) is True

    sched._lease_owner = "host:9"
    sched.stop_scheduler()

    assert db._all("SELECT owner FROM scheduler_lease") == []
    assert sched._lease_owner is None


def test_lease_stale_follows_scan_interval(monkeypatch):
    from app import scheduler as sched

    monkeypatch.setattr(sched.cfg.config, "scheduler_interval", 20)
    assert sched.lease_stale_seconds() == 120          # 下限兜底

    monkeypatch.setattr(sched.cfg.config, "scheduler_interval", 3600)
    assert sched.lease_stale_seconds() == 10800        # 3 个扫描周期


def test_structure_mismatch_is_reported():
    expected = {"accounts": {"id", "csu_username", "auth_error"}, "records": {"id"}}
    assert db.missing_structure(expected, expected) == []
    assert db.missing_structure(expected, {"accounts": {"id", "csu_username"}}) == [
        "records", "accounts.auth_error"]   # 先报缺表，再报缺列
    assert db.unexpected_structure(expected, {
        "accounts": {"id", "csu_username", "auth_error", "next_run_at"}, "records": {"id"},
    }) == ["accounts.next_run_at"]


def test_structure_is_checked_before_ddl_runs():
    import re
    import sqlite3
    import tempfile
    from pathlib import Path as PathClass

    from app import db
    old_schema = re.sub(r",?\s*auth_error\s+TEXT NOT NULL DEFAULT ''", "", db._SCHEMA)
    old_schema = re.sub(r"CREATE INDEX IF NOT EXISTS idx_accounts_auth_error[^;]*;", "", old_schema)
    assert "auth_error" not in old_schema and "auth_error" in db._SCHEMA

    with tempfile.TemporaryDirectory() as tmp:
        conn = sqlite3.connect(str(PathClass(tmp) / "old.db"), isolation_level=None)
        try:
            conn.executescript(old_schema)
            with pytest.raises(RuntimeError) as error:
                db._ensure_schema(conn)
            message = str(error.value)
            assert "accounts.auth_error" in message
            assert "请删除旧数据库并重新启动" in message
        finally:
            conn.close()
