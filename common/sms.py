"""Text messages about a person's own account (e.g. sign-in codes). Messages to members of
an organisation go through the notifications domain instead."""

from django.db import transaction
from django.utils.functional import Promise

from .tasks import send_sms


def queue_sms(*, to: str, message: str | Promise) -> None:
    """Send after commit, like ``common.mail.queue_email``."""
    text = str(message)
    transaction.on_commit(lambda: send_sms.delay(to=to, message=text), robust=True)
