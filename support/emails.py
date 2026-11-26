"""The emails of a supporting membership: confirm the address, the welcome that admits
them, the account to pay to, the receipt, and the cancellation. Each has the link to
cancel. The board hears of who joins and who cancels."""

from django.conf import settings
from django.core.mail import EmailMessage, EmailMultiAlternatives
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone, translation
from django.utils.translation import gettext as _, gettext_noop

from . import receipts


def _absolute(path):
    return settings.SITE_URL.rstrip("/") + path


def _send(supporter, template, subject, attachments=(), **extra):
    with translation.override(supporter.language or settings.LANGUAGE_CODE):
        context = {
            "supporter": supporter,
            "headline": _(subject),
            "association": settings.ASSOCIATION_NAME,
            "cancel_url": _absolute(reverse("support:cancel", args=[supporter.token])),
            "bank": bank_details(),
            "creditor_id": settings.SUPPORTERS_CREDITOR_ID,
            "deductible": receipts.enabled(),
            "deductible_from": settings.SUPPORTERS_DEDUCTIBLE_FROM,
            **extra,
        }
        text_body = render_to_string(f"support/email/{template}.txt", context)
        html_body = render_to_string(f"support/email/{template}.html", context)
    message = EmailMultiAlternatives(
        subject=context["headline"], body=text_body, from_email=settings.DEFAULT_FROM_EMAIL, to=[supporter.email],
        reply_to=[settings.SUPPORTERS_EMAIL],
    )
    message.attach_alternative(html_body, "text/html")
    for attachment in attachments:
        message.attach(*attachment)
    message.send(fail_silently=True)


def bank_details():
    """The account standing orders go to, once there is one."""
    if not settings.SUPPORTERS_IBAN:
        return None
    return {"holder": settings.ASSOCIATION_NAME, "iban": settings.SUPPORTERS_IBAN,
            "bic": settings.SUPPORTERS_BIC, "bank": settings.SUPPORTERS_BANK}


def send_confirmation(supporter):
    """Confirm it's you: nothing else goes to an address until it is confirmed."""
    _send(supporter, "confirm", gettext_noop("Please confirm your supporting membership"),
          confirm_url=_absolute(reverse("support:confirm", args=[supporter.token])))


def send_welcome(supporter):
    """The board's confirmation of the admission, with how to pay."""
    _send(supporter, "welcome", gettext_noop("Welcome as a supporting member of ecobasa"))
    if supporter.bank_details_sent_at is None and not supporter.is_direct_debit and bank_details():
        supporter.bank_details_sent_at = timezone.now()
        supporter.save(update_fields=["bank_details_sent_at"])
    _tell_board(supporter, "New supporting member")


def send_bank_details(supporter):
    """To who pays by standing order and joined before the account existed."""
    _send(supporter, "bank_details", gettext_noop("Our account for your standing order"))
    supporter.bank_details_sent_at = timezone.now()
    supporter.save(update_fields=["bank_details_sent_at"])


def send_cancel_link(supporter):
    _send(supporter, "cancel_link", gettext_noop("Your link to end your supporting membership"))


def send_cancelled(supporter):
    _send(supporter, "cancelled", gettext_noop("Your supporting membership has ended"))
    _tell_board(supporter, "Supporting membership cancelled")


def send_receipt(receipt):
    supporter = receipt.supporter
    _send(
        supporter, "receipt", gettext_noop("Your donation receipt"), receipt=receipt,
        attachments=[(f"Spendenbescheinigung-{receipt.number}.pdf", receipts.pdf(receipt), "application/pdf")],
    )
    receipt.sent_at = timezone.now()
    receipt.save(update_fields=["sent_at"])


def _tell_board(supporter, what):
    lines = [
        f"{what}: {supporter.name} <{supporter.email}>",
        f"{supporter.amount} € every {supporter.interval} month(s), {supporter.get_payment_display()}",
        "",
        _absolute(reverse("admin:support_supporter_change", args=[supporter.pk])),
    ]
    message = EmailMessage(
        subject=f"{what}: {supporter.name}"[:150], body="\n".join(lines),
        from_email=settings.DEFAULT_FROM_EMAIL, to=[settings.SUPPORTERS_EMAIL],
    )
    message.send(fail_silently=True)
