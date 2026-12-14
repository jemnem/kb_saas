"""邮件发送统一入口：业务方只调 send_email，不感知底层通道。

规则：
- SMTP 配置齐全（host/user/password 非空）→ 走 SMTP_SSL 真实发信（当前为飞书企业邮箱）。
- 配置不全（dev 未配）→ 回落控制台 mock：内容打进日志，方便本地联调不发真邮件。
- 发送失败抛 EmailSendError，由调用方决定是否向用户透出统一文案。
- SMTP_USER 是登录身份；SMTP_SENDER 是展示的发件人地址（未配置时回落 SMTP_USER）。
"""

from __future__ import annotations

import smtplib
import ssl
from email.header import Header
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formataddr

from app.config import settings
from app.logging import get_logger

logger = get_logger(__name__)


class EmailSendError(RuntimeError):
    """邮件发送失败（连接/认证/投递层错误）。"""


def _smtp_ready() -> bool:
    return bool(settings.smtp_host and settings.smtp_user and settings.smtp_password)


def send_email(to: str, subject: str, body_html: str) -> None:
    """发送一封 HTML 邮件。dev 无 SMTP 配置时打印日志即返回。"""
    if not _smtp_ready():
        logger.info(
            "[email-mock] SMTP 未配置，邮件未真实发送",
            extra={"to": to, "subject": subject, "body_preview": body_html[:200]},
        )
        return

    sender = settings.smtp_sender or settings.smtp_user
    msg = MIMEMultipart("alternative")
    msg["Subject"] = Header(subject, "utf-8")
    msg["From"] = formataddr((str(Header(settings.smtp_sender_name, "utf-8")), sender))
    msg["To"] = to
    msg.attach(MIMEText(body_html, "html", "utf-8"))

    try:
        with smtplib.SMTP_SSL(
            settings.smtp_host,
            settings.smtp_port,
            context=ssl.create_default_context(),
            timeout=15,
        ) as client:
            client.login(settings.smtp_user, settings.smtp_password)
            client.sendmail(settings.smtp_user, [to], msg.as_string())
    except (smtplib.SMTPException, OSError) as exc:
        logger.warning(
            "邮件发送失败",
            extra={"to": to, "subject": subject, "error": str(exc)},
        )
        raise EmailSendError("邮件发送失败，请稍后重试") from exc
