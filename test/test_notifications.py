"""账号异常通知及持久化重试。"""
from __future__ import annotations

import itertools
import subprocess
import sys
from datetime import datetime, timedelta
from unittest.mock import Mock

import pytest

from app import checkin, db, notifications, scheduler
from app import config as cfg
from app.clock import local_now, to_local_iso
from app.crypto import encrypt_secret
from app.domain import CheckinStatus, Trigger

_ids = itertools.count()


@pytest.fixture()
def account():
    now = to_local_iso(local_now(cfg.config.tz))
    row = db.insert_account({
        "csu_username": f"notice-{next(_ids)}",
        "password_enc": encrypt_secret("test"), "enabled": 1,
        "created_at": now, "updated_at": now,
    })
    yield row
    db.delete_account(row["id"])


def reject(account):
    error = RuntimeError("学号或密码错误")
    checkin.mark_auth_failure(account["id"], error, str(error))


def test_failed_notice_waits_then_retries(account, monkeypatch):
    now = local_now(cfg.config.tz)
    monkeypatch.setattr(notifications, "local_now", lambda _tz: now)
    sender = Mock(side_effect=[RuntimeError("邮件暂不可用"), {"sent": True}])
    monkeypatch.setattr(notifications, "send_credential_invalid_notice", sender)

    reject(account)
    task = db.get_credential_notice(account["id"])
    assert task["attempts"] == 1
    assert task["next_at"] == to_local_iso(now + timedelta(seconds=notifications.NOTICE_RETRY_SECONDS))
    assert db.get_account_by_id(account["id"])["enabled"] == 0

    notifications.retry_credential_notices()
    assert sender.call_count == 1
    now += timedelta(seconds=notifications.NOTICE_RETRY_SECONDS)
    notifications.retry_credential_notices()
    assert sender.call_count == 2
    assert db.get_credential_notice(account["id"]) is None


@pytest.mark.parametrize("result", [RuntimeError("发送失败"), {"sent": False}])
def test_notice_attempts_are_bounded(account, monkeypatch, result):
    now = local_now(cfg.config.tz)
    monkeypatch.setattr(notifications, "local_now", lambda _tz: now)
    sender = Mock(side_effect=result) if isinstance(result, Exception) else Mock(return_value=result)
    monkeypatch.setattr(notifications, "send_credential_invalid_notice", sender)

    reject(account)
    for _ in range(notifications.MAX_NOTICE_ATTEMPTS + 1):
        now += timedelta(seconds=notifications.NOTICE_RETRY_SECONDS)
        notifications.retry_credential_notices()

    assert sender.call_count == notifications.MAX_NOTICE_ATTEMPTS
    assert db.get_credential_notice(account["id"])["attempts"] == notifications.MAX_NOTICE_ATTEMPTS
    reject(account)
    assert sender.call_count == notifications.MAX_NOTICE_ATTEMPTS


@pytest.mark.parametrize("recovery", ["update", "clear", "delete"])
def test_recovery_or_deletion_cancels_pending_notice(account, monkeypatch, recovery):
    sender = Mock(side_effect=RuntimeError("发送失败"))
    monkeypatch.setattr(notifications, "send_credential_invalid_notice", sender)
    reject(account)
    if recovery == "update":
        db.update_account(account["id"], {"auth_error": "", "enabled": 1})
    elif recovery == "clear":
        db.set_auth_error(account["id"], "")
    else:
        db.delete_account(account["id"])

    notifications.retry_credential_notices()
    assert sender.call_count == 1
    assert db.get_credential_notice(account["id"]) is None


def test_notification_resumes_in_a_new_process(account, monkeypatch):
    monkeypatch.setattr(notifications, "send_credential_invalid_notice", Mock(side_effect=RuntimeError("发送失败")))
    reject(account)
    db._exec("UPDATE credential_notices SET next_at = ? WHERE account_id = ?",
             ("2000-01-01T00:00:00", account["id"]))
    script = """
from app import notifications
def send(*args):
    print('simulated-mail')
    return {'sent': True}
notifications.send_credential_invalid_notice = send
notifications.retry_credential_notices()
"""
    result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=10)

    assert result.returncode == 0, result.stderr
    assert result.stdout.count("simulated-mail") == 1
    assert db.get_credential_notice(account["id"]) is None


def test_auth_error_and_notice_are_committed_together(account, monkeypatch):
    def fail(*_args):
        raise RuntimeError("写入任务失败")

    monkeypatch.setattr(db, "queue_credential_notice", fail)
    with pytest.raises(RuntimeError, match="写入任务失败"):
        reject(account)

    saved = db.get_account_by_id(account["id"])
    assert saved["auth_error"] == ""
    assert saved["enabled"] == 1


def test_tick_processes_notices(monkeypatch):
    retry = Mock()
    monkeypatch.setattr(scheduler, "_lease_owner", None)
    monkeypatch.setattr(scheduler, "run_verifications", lambda: [])
    monkeypatch.setattr(scheduler, "run_batch", lambda: [])
    monkeypatch.setattr(scheduler, "refresh_logins", lambda: [])
    monkeypatch.setattr(scheduler, "retry_credential_notices", retry)

    scheduler.tick()

    retry.assert_called_once_with()


def test_exhausted_schedule_failures_notify_once_on_max_attempts(account, monkeypatch):
    now = datetime.fromisoformat("2026-10-25T20:30:00")
    monkeypatch.setattr(scheduler, "local_now", lambda _tz: now)
    monkeypatch.setattr(notifications, "mailer_enabled", lambda: True)
    sent = []
    monkeypatch.setattr(notifications, "send_checkin_failed_notice",
                        lambda username, reason: sent.append((username, reason)) or {"sent": True})

    def fail_once(acct, trigger):
        db.add_record(acct["id"], to_local_iso(now), trigger, CheckinStatus.FAILED, "位置校验未通过")
        return {"status": CheckinStatus.FAILED, "message": "位置校验未通过"}

    monkeypatch.setattr(scheduler, "run_checkin", fail_once)

    for _ in range(scheduler.MAX_ATTEMPTS_PER_DAY - 1):
        scheduler.run_batch(Trigger.SCHEDULE, force=True, accounts=[account])
    assert sent == []

    scheduler.run_batch(Trigger.SCHEDULE, force=True, accounts=[account])
    assert sent == [(account["csu_username"], "位置校验未通过")]


def test_exhausted_notification_skips_bad_credentials(account, monkeypatch):
    monkeypatch.setattr(notifications, "mailer_enabled", lambda: True)
    db.set_auth_error(account["id"], "bad_credentials")
    sender = Mock()
    monkeypatch.setattr(notifications, "send_checkin_failed_notice", sender)

    notifications.notify_checkin_exhausted(account["id"], account["csu_username"], "学号或密码有误")

    sender.assert_not_called()
