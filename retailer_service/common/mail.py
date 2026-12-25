"""Sending email: over SMTP, or into the service's log when SMTP isn't configured, so local development needs no
mail server. Tests use the "memory" backend, which keeps each email in app.extensions["mail_outbox"].

Standard library only (smtplib). Emails are UTF-8 plain text. When the caller also gives the paragraphs as HTML, an
email gets an HTML alternative too: the GodaamPe logo with its tagline (godaampe-logo.png, embedded in the email;
eng/Generate-EmailLogo.ps1 makes it) above those paragraphs. Clients that show HTML show that; the rest show the text.
"""

import logging
import smtplib
import ssl
from collections.abc import Sequence
from email.message import EmailMessage
from email.utils import make_msgid, parseaddr
from html import escape
from pathlib import Path

from flask import Flask, current_app

log = logging.getLogger(__name__)

BACKENDS = ("smtp", "log", "memory")
SECURITY = ("starttls", "ssl", "none")

# Read at start-up, so a missing file stops the service instead of the first email.
LOGO = Path(__file__).with_name("godaampe-logo.png").read_bytes()
LOGO_WIDTH, LOGO_HEIGHT = 180, 60  # CSS pixels; the PNG has three times as many for high-DPI screens


def configure_mail(app: Flask) -> None:
    """Picks the backend when MAIL_BACKEND is unset and refuses settings that could never send."""
    config = app.config
    if not config.get("MAIL_BACKEND"):
        config["MAIL_BACKEND"] = "smtp" if config.get("MAIL_SMTP_HOST") else "log"
    if config["MAIL_BACKEND"] not in BACKENDS:
        raise RuntimeError(f"MAIL_BACKEND must be one of {', '.join(BACKENDS)}. See .env.example.")
    if config["MAIL_BACKEND"] == "smtp":
        if not config.get("MAIL_SMTP_HOST"):
            raise RuntimeError("MAIL_BACKEND is smtp but MAIL_SMTP_HOST is not set. See .env.example.")
        if config.get("MAIL_SMTP_SECURITY") not in SECURITY:
            raise RuntimeError(f"MAIL_SMTP_SECURITY must be one of {', '.join(SECURITY)}. See .env.example.")
    app.extensions["mail_outbox"] = []


def send_email(to: str, subject: str, body: str, html_paragraphs: Sequence[str] | None = None) -> bool:
    """Sends `body` as plain text and, when given, `html_paragraphs` (already escaped HTML, one string per paragraph)
    under the GodaamPe logo as its HTML alternative. False when the SMTP server couldn't be reached or refused it
    (already logged). The log backend writes the plain text."""
    config = current_app.config
    backend = config["MAIL_BACKEND"]
    if backend == "memory":
        current_app.extensions["mail_outbox"].append(
            {"to": to, "subject": subject, "body": body,
             "html_paragraphs": list(html_paragraphs) if html_paragraphs is not None else None}
        )
        return True
    if backend == "log":
        log.warning("Email not sent: MAIL_SMTP_HOST is not set. To: %s\nSubject: %s\n\n%s", to, subject, body)
        return True

    message = EmailMessage()
    message["From"] = config["MAIL_FROM"]
    message["To"] = to
    message["Subject"] = subject
    message.set_content(body, charset="utf-8")
    if html_paragraphs is not None:
        # The sender's domain: make_msgid()'s default looks up this machine's name, which is slow on some hosts.
        logo_cid = make_msgid("godaampe-logo", domain=parseaddr(config["MAIL_FROM"])[1].rpartition("@")[2] or "localhost")
        message.add_alternative(_html(subject, html_paragraphs, logo_cid[1:-1]), subtype="html", charset="utf-8")
        # Inline: shown where the HTML puts it, not listed as an attachment.
        message.get_payload()[1].add_related(
            LOGO, "image", "png", cid=logo_cid, disposition="inline", filename="godaampe-logo.png"
        )
    try:
        _send_smtp(message, config)
    except (smtplib.SMTPException, OSError):
        # The traceback, never the body: it holds the code.
        log.exception("Could not send the email %r to %s", subject, to)
        return False
    return True


def _html(subject: str, paragraphs: Sequence[str], logo_cid: str) -> str:
    """The HTML alternative: the logo, then the paragraphs, on a white card. Tables and inline styles, which every
    email client keeps."""
    text = "\n".join(f'<p style="margin:0 0 16px 0;">{paragraph}</p>' for paragraph in paragraphs)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(subject)}</title>
</head>
<body style="margin:0;padding:0;background-color:#f3f4f4;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="background-color:#f3f4f4;">
<tr><td align="center" style="padding:24px 12px;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="max-width:560px;background-color:#ffffff;border-radius:8px;">
<tr><td style="padding:28px 32px 12px 32px;"><img src="cid:{logo_cid}" width="{LOGO_WIDTH}" height="{LOGO_HEIGHT}" alt="GodaamPe" style="display:block;border:0;outline:none;text-decoration:none;"></td></tr>
<tr><td style="padding:12px 32px 12px 32px;font-family:'Segoe UI',Roboto,Helvetica,Arial,sans-serif;font-size:15px;line-height:22px;color:#1f282c;">
{text}
</td></tr>
</table>
</td></tr>
</table>
</body>
</html>
"""


def _send_smtp(message: EmailMessage, config) -> None:
    security = config["MAIL_SMTP_SECURITY"]
    host, port, timeout = config["MAIL_SMTP_HOST"], config["MAIL_SMTP_PORT"], config["MAIL_TIMEOUT_SECONDS"]
    if security == "ssl":
        server = smtplib.SMTP_SSL(host, port, timeout=timeout, context=ssl.create_default_context())
    else:
        server = smtplib.SMTP(host, port, timeout=timeout)
    with server:
        if security == "starttls":
            # An explicit context: smtplib's default one doesn't check the server's certificate.
            server.starttls(context=ssl.create_default_context())
        if config.get("MAIL_SMTP_USERNAME"):
            server.login(config["MAIL_SMTP_USERNAME"], config.get("MAIL_SMTP_PASSWORD") or "")
        server.send_message(message)
