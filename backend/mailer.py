"""Outgoing mail for AutoMail's own messages (verification, password reset).

This is the application's mailbox (SMTP_*), never a customer's Gmail. Without
SMTP configured, development mode logs the message to the server console so
flows can be tried locally; production refuses (see MailNotConfiguredError) so
a verification link can never end up in logs on a real deployment.
"""
import logging
import smtplib
from email.message import EmailMessage

from backend import config

logger = logging.getLogger("automail.mailer")
if not logger.handlers:     # always visible on the console in development, whatever the root logger does
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter("%(levelname)s:     [mail] %(message)s"))
    logger.addHandler(_handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False


class MailNotConfiguredError(Exception):
    pass


def send_mail(to: str, subject: str, text: str) -> None:
    if not config.SMTP_HOST:
        if config.IS_PRODUCTION:
            raise MailNotConfiguredError("SMTP is not configured; cannot send account emails.")
        logger.warning("DEV MAIL (SMTP not configured) to=%s subject=%s\n%s", to, subject, text)
        return

    msg = EmailMessage()
    msg["From"] = config.SMTP_FROM
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(text)

    try:
        with smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT, timeout=15) as smtp:
            if config.SMTP_STARTTLS:
                smtp.starttls()
            if config.SMTP_USER:
                smtp.login(config.SMTP_USER, config.SMTP_PASSWORD or "")
            smtp.send_message(msg)
    except (smtplib.SMTPException, OSError) as exc:
        if config.IS_PRODUCTION:
            raise MailNotConfiguredError(f"SMTP delivery failed: {exc}") from exc
        # Development: don't 500 the sign-up; show the reason and the message
        # (with its link) on the console so the flow can still be completed.
        logger.error("SMTP delivery failed (%s: %s). Check SMTP_USER/SMTP_PASSWORD in .env.",
                     type(exc).__name__, exc)
        logger.warning("DEV MAIL (delivery failed) to=%s subject=%s\n%s", to, subject, text)
