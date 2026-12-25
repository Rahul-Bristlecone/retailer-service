import logging
import smtplib
import ssl
from pathlib import Path

import pytest
from flask import Flask

from retailer_service.common import mail
from retailer_service.common.mail import LOGO, configure_mail, send_email

SETTINGS = {
    "MAIL_BACKEND": None,
    "MAIL_SMTP_HOST": None,
    "MAIL_SMTP_PORT": 587,
    "MAIL_SMTP_USERNAME": None,
    "MAIL_SMTP_PASSWORD": None,
    "MAIL_SMTP_SECURITY": "starttls",
    "MAIL_FROM": "GodaamPe <no-reply@localhost>",
    "MAIL_TIMEOUT_SECONDS": 10,
}
BODY = "Hello Asha Sharma,\n\nYour Retailer Portal verification code is 123456.\n\nGodaamPe"
HTML = ["Hello Asha Sharma,", "Your Retailer Portal verification code is <strong>123456</strong>.", "GodaamPe"]


def _app(**settings) -> Flask:
    app = Flask(__name__)
    app.config.update({**SETTINGS, **settings})
    configure_mail(app)
    return app


def _send(app, to="asha@kirana.example", subject="Your Retailer Portal verification code", body=BODY, html=None) -> bool:
    with app.app_context():
        return send_email(to, subject, body, html)


class FakeServer:
    """Stands in for smtplib.SMTP and SMTP_SSL, recording what the service asks of the server."""

    def __init__(self, servers: list, kind: str, host, port, timeout=None, context=None, fail_on=None):
        self.kind, self.host, self.port, self.timeout, self.context = kind, host, port, timeout, context
        self.calls = []
        self.message = None
        self.fail_on = fail_on
        servers.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.calls.append("quit")

    def _call(self, name, *args):
        if name == self.fail_on:
            raise smtplib.SMTPAuthenticationError(535, b"Authentication failed")
        self.calls.append((name, *args))

    def starttls(self, context=None):
        self.tls_context = context
        self._call("starttls")

    def login(self, user, password):
        self._call("login", user, password)

    def send_message(self, message):
        self.message = message
        self._call("send")


@pytest.fixture
def servers(monkeypatch) -> list[FakeServer]:
    servers = []
    monkeypatch.setattr(smtplib, "SMTP", lambda *args, **kwargs: FakeServer(servers, "SMTP", *args, **kwargs))
    monkeypatch.setattr(smtplib, "SMTP_SSL", lambda *args, **kwargs: FakeServer(servers, "SMTP_SSL", *args, **kwargs))
    return servers


@pytest.mark.parametrize(
    ("settings", "backend"),
    [
        ({}, "log"),
        ({"MAIL_SMTP_HOST": "smtp.example.com"}, "smtp"),
        ({"MAIL_SMTP_HOST": "smtp.example.com", "MAIL_BACKEND": "log"}, "log"),
        ({"MAIL_BACKEND": "memory"}, "memory"),
    ],
)
def test_the_backend_follows_the_smtp_host_unless_forced(settings, backend):
    app = _app(**settings)

    assert app.config["MAIL_BACKEND"] == backend
    assert app.extensions["mail_outbox"] == []


@pytest.mark.parametrize(
    ("settings", "message"),
    [
        ({"MAIL_BACKEND": "carrier-pigeon"}, "^MAIL_BACKEND must be one of smtp, log, memory"),
        ({"MAIL_BACKEND": "smtp"}, "^MAIL_BACKEND is smtp but MAIL_SMTP_HOST is not set"),
        ({"MAIL_SMTP_HOST": "smtp.example.com", "MAIL_SMTP_SECURITY": "tls"}, "^MAIL_SMTP_SECURITY must be one of"),
    ],
)
def test_settings_that_could_never_send_are_refused(settings, message):
    with pytest.raises(RuntimeError, match=message):
        _app(**settings)


def test_the_memory_backend_keeps_the_email(servers):
    app = _app(MAIL_BACKEND="memory")

    assert _send(app) is True
    assert _send(app, html=tuple(HTML)) is True
    assert app.extensions["mail_outbox"] == [
        {"to": "asha@kirana.example", "subject": "Your Retailer Portal verification code", "body": BODY, "html_paragraphs": None},
        {"to": "asha@kirana.example", "subject": "Your Retailer Portal verification code", "body": BODY, "html_paragraphs": HTML},
    ]
    assert servers == []


def test_the_log_backend_logs_the_plain_text_email(servers, caplog):
    with caplog.at_level(logging.WARNING, logger="retailer_service.common.mail"):
        sent = _send(_app(), html=HTML)

    assert sent is True
    assert servers == []
    assert caplog.records[-1].levelno == logging.WARNING
    assert caplog.records[-1].getMessage() == (
        "Email not sent: MAIL_SMTP_HOST is not set. To: asha@kirana.example\n"
        "Subject: Your Retailer Portal verification code\n\n" + BODY
    )


def test_starttls_upgrades_the_connection_then_signs_in(servers):
    app = _app(MAIL_SMTP_HOST="smtp.example.com", MAIL_SMTP_USERNAME="mailer", MAIL_SMTP_PASSWORD="pa55", MAIL_TIMEOUT_SECONDS=7)

    assert _send(app) is True

    [server] = servers
    assert (server.kind, server.host, server.port, server.timeout) == ("SMTP", "smtp.example.com", 587, 7)
    assert server.calls == [("starttls",), ("login", "mailer", "pa55"), ("send",), "quit"]
    assert isinstance(server.tls_context, ssl.SSLContext)
    assert server.tls_context.verify_mode == ssl.CERT_REQUIRED


def test_ssl_connects_over_tls_from_the_start(servers):
    app = _app(MAIL_SMTP_HOST="smtp.example.com", MAIL_SMTP_PORT=465, MAIL_SMTP_SECURITY="ssl", MAIL_SMTP_USERNAME="mailer")

    assert _send(app) is True

    [server] = servers
    assert (server.kind, server.port) == ("SMTP_SSL", 465)
    assert isinstance(server.context, ssl.SSLContext) and server.context.verify_mode == ssl.CERT_REQUIRED
    # No password set: an empty one is sent.
    assert server.calls == [("login", "mailer", ""), ("send",), "quit"]


def test_no_security_and_no_username_just_sends(servers):
    app = _app(MAIL_SMTP_HOST="localhost", MAIL_SMTP_PORT=25, MAIL_SMTP_SECURITY="none")

    assert _send(app) is True

    [server] = servers
    assert (server.kind, server.host, server.port) == ("SMTP", "localhost", 25)
    assert server.calls == [("send",), "quit"]


def test_the_message_is_plain_utf8_text(servers):
    app = _app(MAIL_SMTP_HOST="smtp.example.com", MAIL_FROM="GodaamPe <codes@godaampe.example>")

    _send(app, body="Hello Āsha,\n\nYour code is 123456.")

    message = servers[0].message
    assert (message["From"], message["To"], message["Subject"]) == (
        "GodaamPe <codes@godaampe.example>",
        "asha@kirana.example",
        "Your Retailer Portal verification code",
    )
    assert message.get_content_type() == "text/plain"
    assert message.get_content_charset() == "utf-8"
    assert message.get_content() == "Hello Āsha,\n\nYour code is 123456.\n"


def test_html_paragraphs_add_an_html_alternative_under_the_embedded_logo(servers):
    app = _app(MAIL_SMTP_HOST="smtp.example.com", MAIL_FROM="GodaamPe <codes@godaampe.example>")

    assert _send(app, body="Hello Asha,\n\nYour code is 123456.", html=["Hello Asha,", "Your code is <strong>123456</strong>."])

    message = servers[0].message
    assert message.get_content_type() == "multipart/alternative"
    plain, related = message.get_payload()
    assert (plain.get_content_type(), plain.get_content()) == ("text/plain", "Hello Asha,\n\nYour code is 123456.\n")
    assert related.get_content_type() == "multipart/related"
    page, logo = related.get_payload()
    assert (page.get_content_type(), page.get_content_charset()) == ("text/html", "utf-8")
    document = page.get_content()
    assert "<title>Your Retailer Portal verification code</title>" in document
    assert (
        '<p style="margin:0 0 16px 0;">Hello Asha,</p>\n'
        '<p style="margin:0 0 16px 0;">Your code is <strong>123456</strong>.</p>'
    ) in document
    # The picture the page shows is the logo carried in the email itself, not one fetched from the web.
    assert (logo.get_content_type(), logo.get_content_disposition()) == ("image/png", "inline")
    assert logo["Content-ID"].startswith("<") and logo["Content-ID"].endswith("@godaampe.example>")
    assert f'<img src="cid:{logo["Content-ID"][1:-1]}" width="180" height="60" alt="GodaamPe"' in document
    assert logo.get_content() == LOGO == Path(mail.__file__).with_name("godaampe-logo.png").read_bytes()
    assert LOGO.startswith(b"\x89PNG\r\n\x1a\n")


def test_the_html_escapes_the_subject_in_its_title(servers):
    _send(_app(MAIL_SMTP_HOST="smtp.example.com"), subject="Codes & <things>", html=["Body"])

    page = servers[0].message.get_payload()[1].get_payload()[0]
    assert "<title>Codes &amp; &lt;things&gt;</title>" in page.get_content()


@pytest.mark.parametrize("failure", ["connect", "login"])
def test_a_failed_send_is_logged_without_the_body(monkeypatch, servers, caplog, failure):
    if failure == "connect":
        def refuse(*args, **kwargs):
            raise ConnectionRefusedError("Connection refused")

        monkeypatch.setattr(smtplib, "SMTP", refuse)
    else:
        monkeypatch.setattr(smtplib, "SMTP", lambda *args, **kwargs: FakeServer(servers, "SMTP", *args, fail_on="login", **kwargs))
    app = _app(MAIL_SMTP_HOST="smtp.example.com", MAIL_SMTP_USERNAME="mailer", MAIL_SMTP_PASSWORD="pa55")

    with caplog.at_level(logging.ERROR, logger="retailer_service.common.mail"):
        sent = _send(app)

    assert sent is False
    assert "Could not send the email 'Your Retailer Portal verification code' to asha@kirana.example" in caplog.text
    assert "123456" not in caplog.text
