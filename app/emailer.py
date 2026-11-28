import os
import smtplib
import ssl
from email.message import EmailMessage

from dotenv import load_dotenv

load_dotenv()


class EmailConfigurationError(RuntimeError):
    pass


class EmailDeliveryError(RuntimeError):
    pass


def password_email_is_configured() -> bool:
    return bool(os.getenv("SMTP_HOST") and os.getenv("SMTP_FROM"))


def send_password_reset_code(recipient: str, code: str):
    host = os.getenv("SMTP_HOST")
    sender = os.getenv("SMTP_FROM")
    if not host or not sender:
        raise EmailConfigurationError(
            "Password reset email is not configured. Set SMTP_HOST and SMTP_FROM."
        )

    try:
        port = int(os.getenv("SMTP_PORT", "587"))
        timeout = float(os.getenv("SMTP_TIMEOUT_SECONDS", "10"))
    except ValueError as exc:
        raise EmailConfigurationError("SMTP port and timeout must be numeric.") from exc

    message = EmailMessage()
    message["Subject"] = "HR Assistant password reset code"
    message["From"] = sender
    message["To"] = recipient
    message.set_content(
        f"Your HR Assistant password reset code is {code}.\n"
        "It expires in 15 minutes. If you did not request this, ignore this email."
    )

    username = os.getenv("SMTP_USERNAME")
    password = os.getenv("SMTP_PASSWORD")
    use_ssl = os.getenv("SMTP_USE_SSL", "false").strip().lower() == "true"
    use_starttls = os.getenv("SMTP_STARTTLS", "true").strip().lower() == "true"
    if bool(username) != bool(password):
        raise EmailConfigurationError(
            "Set both SMTP_USERNAME and SMTP_PASSWORD, or leave both unset."
        )

    smtp_class = smtplib.SMTP_SSL if use_ssl else smtplib.SMTP
    context = ssl.create_default_context()
    try:
        with smtp_class(
            host,
            port,
            timeout=timeout,
            **({"context": context} if use_ssl else {}),
        ) as server:
            if use_starttls and not use_ssl:
                server.starttls(context=context)
            if username:
                server.login(username, password)
            server.send_message(message)
    except (OSError, smtplib.SMTPException) as exc:
        raise EmailDeliveryError("Could not send the password reset email.") from exc
