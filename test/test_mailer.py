"""个人 SMTP 异常通知测试。"""
from __future__ import annotations

import io
import json
import smtplib

import pytest
import structlog

from app import config as cfg
from app import log, mailer
from app.errors import UpstreamError


@pytest.fixture()
def log_output(monkeypatch):
    stream = io.StringIO()
    monkeypatch.setattr(log, "_logger", structlog.wrap_logger(structlog.PrintLogger(stream)))
    return stream


def _enable(monkeypatch, **updates):
    config = cfg.config.model_copy(update={
        "smtp_host": "smtp.example.com",
        "smtp_port": 465,
        "smtp_user": "me@example.com",
        "smtp_password": "app-password-secret",
        "notify_email": "",
        **updates,
    })
    monkeypatch.setattr(cfg, "config", config)


def _capture_smtp(monkeypatch, *, starttls_ext: bool = True, fail: Exception | None = None):
    sent = []

    class FakeSmtp:
        def __init__(self, mode: str, host: str, port: int, timeout: int, context=None):
            self.record = {
                "mode": mode, "host": host, "port": port, "timeout": timeout,
                "context": context, "ehlo": 0, "starttls": False,
            }

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def ehlo(self):
            self.record["ehlo"] += 1

        def has_extn(self, name: str) -> bool:
            return name == "starttls" and starttls_ext

        def starttls(self, context=None):
            self.record["starttls"] = True
            self.record["starttls_context"] = context

        def login(self, user: str, password: str):
            if fail is not None:
                raise fail
            self.record["user"] = user
            self.record["password"] = password

        def send_message(self, message):
            self.record["message"] = message
            sent.append(self.record)

    monkeypatch.setattr(
        mailer.smtplib, "SMTP_SSL",
        lambda host, port, timeout=15, context=None: FakeSmtp("ssl", host, port, timeout, context),
    )
    monkeypatch.setattr(
        mailer.smtplib, "SMTP",
        lambda host, port, timeout=15: FakeSmtp("plain", host, port, timeout),
    )
    return sent


def test_credential_notice_uses_ssl_and_defaults_to_self_email(monkeypatch):
    _enable(monkeypatch)
    sent = _capture_smtp(monkeypatch)

    result = mailer.send_credential_invalid_notice("7803250916")
    mailer.send_credential_invalid_notice("")

    assert result == {"sent": True}
    notice, empty = sent
    assert notice["mode"] == "ssl"
    assert notice["host"] == "smtp.example.com"
    assert notice["port"] == 465
    assert notice["timeout"] == 15
    assert notice["user"] == "me@example.com"
    assert notice["password"] == "app-password-secret"

    msg = notice["message"]
    assert msg["From"] == "me@example.com"
    assert msg["To"] == "me@example.com"
    assert msg["Subject"] == "【妙妙道具】账号登录异常"
    html = msg.get_body(preferencelist=("html",)).get_content()
    assert "学号尾号 0916" in html
    assert "7803250916" not in html
    assert "学号尾号" not in empty["message"].get_body(preferencelist=("html",)).get_content()


def test_starttls_on_587_and_custom_notify_email(monkeypatch):
    _enable(monkeypatch, smtp_port=587, notify_email="alert@example.com")
    sent = _capture_smtp(monkeypatch, starttls_ext=True)

    result = mailer.send_schedule_reset_notice("8301210402", "20:30", "21:00", "23:30")

    assert result == {"sent": True}
    record = sent[0]
    assert record["mode"] == "plain"
    assert record["starttls"] is True
    assert record["ehlo"] == 2
    assert record["message"]["From"] == "me@example.com"
    assert record["message"]["To"] == "alert@example.com"
    html = record["message"].get_body(preferencelist=("html",)).get_content()
    assert "0402" in html
    assert "8301210402" not in html
    assert "20:30" in html and "21:00–23:30" in html


def test_checkin_failed_notice_escapes_reason_and_uses_tail(monkeypatch):
    _enable(monkeypatch)
    sent = _capture_smtp(monkeypatch)

    result = mailer.send_checkin_failed_notice("8301210402", "位置校验<未通过>")

    assert result == {"sent": True}
    html = sent[0]["message"].get_body(preferencelist=("html",)).get_content()
    assert "学号尾号 0402" in html
    assert "8301210402" not in html
    assert "位置校验&lt;未通过&gt;" in html
    assert "位置校验<未通过>" not in html


def test_smtp_errors_hide_upstream_details(monkeypatch):
    _enable(monkeypatch)
    secret = "app-password-secret"
    _capture_smtp(monkeypatch, fail=smtplib.SMTPAuthenticationError(535, secret.encode()))

    with pytest.raises(UpstreamError) as exc:
        mailer.send_credential_invalid_notice("12345678")

    assert exc.value.message == "邮件发送失败，请检查 SMTP 配置或网络连接"
    assert secret not in str(exc.value)
    assert isinstance(exc.value.__cause__, smtplib.SMTPAuthenticationError)


def test_success_logs_hide_email_and_full_username(monkeypatch, log_output):
    _enable(monkeypatch, notify_email="private@example.com")
    _capture_smtp(monkeypatch)

    mailer.send_credential_invalid_notice("8301210402")

    text = log_output.getvalue()
    for secret in ("me@example.com", "private@example.com", "8301210402", "app-password-secret"):
        assert secret not in text
    row = json.loads(text)
    assert row["event"] == "mail.credential_invalid_sent"
    assert row["csu_username_tail"] == "0402"


def test_unconfigured_notice_is_skipped(log_output, capsys):
    assert mailer.mailer_enabled() is False
    assert mailer.send_credential_invalid_notice("8301210402") == {"sent": False}
    assert mailer.send_schedule_reset_notice("8301210402", "20:00", "21:00", "23:00") == {"sent": False}
    assert mailer.send_checkin_failed_notice("8301210402", "失败") == {"sent": False}
    row = json.loads(log_output.getvalue())
    assert row["event"] == "mail.credential_invalid_skipped"
    assert capsys.readouterr().out == ""
