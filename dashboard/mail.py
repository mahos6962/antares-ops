"""Sending email. Without SMTP_HOST, emails are only logged."""
import smtplib
from email.message import EmailMessage

import env
from .core import log


def send_mail(to, subject, body):
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = env.MAIL_FROM
    msg["To"] = ", ".join(to) if isinstance(to, (list, tuple)) else to
    msg.set_content(body)

    if not env.SMTP_HOST:
        log.info("SMTP_HOST not set; email not sent:\n%s", msg)
        return True
    try:
        with smtplib.SMTP(env.SMTP_HOST, env.SMTP_PORT, timeout=10) as s:
            s.starttls()
            if env.SMTP_USER:
                s.login(env.SMTP_USER, env.SMTP_PASSWORD)
            s.send_message(msg)
        return True
    except Exception:
        log.exception("Failed to send email to %s", msg["To"])
        return False
