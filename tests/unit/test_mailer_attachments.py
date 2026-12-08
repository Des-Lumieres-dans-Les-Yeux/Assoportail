"""Pièces jointes des e-mails : chaque type de fichier part avec son type MIME réel."""

from email.message import Message

import pytest
from flask import Flask

import app.services.mailer as mailer


@pytest.fixture
def smtp_outbox(monkeypatch) -> list[Message]:
    """Gmail indisponible, SMTP factice : les messages remis au serveur sont collectés."""
    sent: list[Message] = []

    class FakeSMTP:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc) -> None:
            return None

        def starttls(self) -> None:
            pass

        def login(self, *args) -> None:
            pass

        def send_message(self, msg: Message) -> None:
            sent.append(msg)

    def gmail_down(*args, **kwargs):
        raise RuntimeError("Gmail non configuré")

    monkeypatch.setattr(mailer, "_send_via_gmail_with_attachments", gmail_down)
    monkeypatch.setattr(mailer.smtplib, "SMTP", FakeSMTP)
    return sent


@pytest.mark.parametrize(
    ("filename", "content_type"),
    [
        ("notes.txt", "text/plain"),
        ("photo.png", "image/png"),
        ("convention.pdf", "application/pdf"),
    ],
)
def test_attachment_is_sent_with_its_content_type(
    app: Flask, smtp_outbox: list[Message], filename: str, content_type: str
) -> None:
    data = b"contenu de la piece jointe"
    with app.app_context():
        delivered = mailer.send_center_documents_email(
            "centre@test.com", "Contact", "Centre", ["la convention"], [(filename, data)]
        )

    assert delivered is True
    assert len(smtp_outbox) == 1
    attachments = [part for part in smtp_outbox[0].walk() if part.get_filename()]
    assert [part.get_filename() for part in attachments] == [filename]
    assert attachments[0].get_content_type() == content_type
    assert attachments[0].get_payload(decode=True) == data
