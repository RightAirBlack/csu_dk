"""个人 SMTP 异常通知；未配置时静默跳过。"""
from __future__ import annotations

import re
import smtplib
import ssl
from email.message import EmailMessage
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

from . import config as cfg
from .errors import UpstreamError
from .log import log_event

CREDENTIAL_INVALID_SUBJECT = "【妙妙道具】账号登录异常"
SCHEDULE_RESET_SUBJECT = "【妙妙道具】打卡时间已调整"
CHECKIN_FAILED_SUBJECT = "【妙妙道具】自动打卡失败"
TIMEOUT_SECONDS = 15
_ENV = Environment(
    loader=FileSystemLoader(Path(__file__).parent / "templates"),
    autoescape=select_autoescape(["html"]),
)


def mailer_enabled() -> bool:
    return bool(cfg.config.smtp_host and cfg.config.smtp_user and cfg.config.smtp_password)


def recipient_email() -> str:
    return (cfg.config.notify_email or cfg.config.smtp_user).strip()


def _render(name: str, **context: object) -> str:
    return _ENV.get_template(f"mail/{name}.html").render(**context)


def _plain_text(html_body: str) -> str:
    text = re.sub(r"<[^>]+>", " ", html_body)
    return re.sub(r"\s+", " ", text).strip()


def _send(subject: str, html_body: str) -> dict:
    recipient = recipient_email()
    if not mailer_enabled() or not recipient:
        return {"sent": False}

    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = cfg.config.smtp_user
    message["To"] = recipient
    message.set_content(_plain_text(html_body))
    message.add_alternative(html_body, subtype="html")

    context = ssl.create_default_context()
    try:
        if cfg.config.smtp_port == 465:
            with smtplib.SMTP_SSL(cfg.config.smtp_host, cfg.config.smtp_port,
                                  timeout=TIMEOUT_SECONDS, context=context) as smtp:
                smtp.login(cfg.config.smtp_user, cfg.config.smtp_password)
                smtp.send_message(message)
        else:
            with smtplib.SMTP(cfg.config.smtp_host, cfg.config.smtp_port,
                              timeout=TIMEOUT_SECONDS) as smtp:
                smtp.ehlo()
                if smtp.has_extn("starttls"):
                    smtp.starttls(context=context)
                    smtp.ehlo()
                smtp.login(cfg.config.smtp_user, cfg.config.smtp_password)
                smtp.send_message(message)
    except (smtplib.SMTPException, OSError) as error:
        raise UpstreamError("邮件发送失败，请检查 SMTP 配置或网络连接") from error
    return {"sent": True}


def send_credential_invalid_notice(username: str) -> dict:
    """通知重新提交学校账号密码。"""
    if not mailer_enabled():
        log_event("mail.credential_invalid_skipped", reason="未配置个人异常提醒邮件")
        return {"sent": False}

    tail = username[-4:] if username else ""
    result = _send(CREDENTIAL_INVALID_SUBJECT, _render("credential_invalid", username_tail=tail))
    log_event("mail.credential_invalid_sent", csu_username_tail=tail)
    return result


def send_schedule_reset_notice(username: str, not_before: str, start: str, end: str) -> dict:
    if not mailer_enabled():
        return {"sent": False}

    tail = username[-4:] if username else ""
    result = _send(
        SCHEDULE_RESET_SUBJECT,
        _render("schedule_reset", username_tail=tail, not_before=not_before, start=start, end=end),
    )
    log_event("mail.schedule_reset_sent", csu_username_tail=tail)
    return result


def send_checkin_failed_notice(username: str, reason: str) -> dict:
    """通知当日自动打卡重试耗尽仍失败。"""
    if not mailer_enabled():
        return {"sent": False}

    tail = username[-4:] if username else ""
    result = _send(
        CHECKIN_FAILED_SUBJECT,
        _render("checkin_failed", username_tail=tail, reason=reason),
    )
    log_event("mail.checkin_failed_sent", csu_username_tail=tail)
    return result
