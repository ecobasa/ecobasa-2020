"""The emails to supporters: for a membership, confirm the address, the welcome that
admits them, the account to pay to and the cancellation, each with the links to manage
or end it; and the yearly receipt. The board hears of who joins, changes and cancels."""

from django.conf import settings
from django.core.mail import EmailMessage, EmailMultiAlternatives
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone, translation
from django.utils.translation import gettext as _, gettext_noop

from . import receipts


def _absolute(path):
    return settings.SITE_URL.rstrip("/") + path


def _send(supporter, template, subject, membership=None, attachments=(), **extra):
    with translation.override(supporter.language or settings.LANGUAGE_CODE):
        context = {
            "supporter": supporter,
            "membership": membership,
            "headline": _(subject),
            "association": settings.ASSOCIATION_NAME,
            "cancel_url": _absolute(reverse("support:cancel", args=[supporter.token])),
            "manage_url": _absolute(reverse("support:manage", args=[supporter.token])),
            "bank": bank_details(),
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


def send_confirmation(membership):
    """Confirm it's you: nothing else goes to an address until it is confirmed."""
    _send(membership.supporter, "confirm", gettext_noop("Please confirm your supporting membership"), membership,
          confirm_url=_absolute(reverse("support:confirm", args=[membership.supporter.token])))


def send_welcome(membership):
    """The board's confirmation of the admission, with how to pay."""
    _send(membership.supporter, "welcome", gettext_noop("Welcome as a supporting member of ecobasa"), membership)
    if membership.bank_details_sent_at is None and not membership.is_online and bank_details():
        membership.bank_details_sent_at = timezone.now()
        membership.save(update_fields=["bank_details_sent_at"])
    _tell_board(membership, "New supporting member")


def send_bank_details(membership):
    """To who pays by standing order and joined before the account existed."""
    _send(membership.supporter, "bank_details", gettext_noop("Our account for your standing order"), membership)
    membership.bank_details_sent_at = timezone.now()
    membership.save(update_fields=["bank_details_sent_at"])


def send_cancel_link(membership):
    _send(membership.supporter, "cancel_link", gettext_noop("Your link to end your supporting membership"),
          membership)


def send_cancelled(membership):
    _send(membership.supporter, "cancelled", gettext_noop("Your supporting membership has ended"), membership)
    _tell_board(membership, "Supporting membership cancelled")


def send_changed(membership):
    _tell_board(membership, "Supporting contribution changed")


def send_receipt(receipt):
    supporter = receipt.supporter
    _send(
        supporter, "receipt", gettext_noop("Your donation receipt"), supporter.memberships.active().first(),
        receipt=receipt,
        attachments=[(f"Spendenbescheinigung-{receipt.number}.pdf", receipts.pdf(receipt), "application/pdf")],
    )
    receipt.sent_at = timezone.now()
    receipt.save(update_fields=["sent_at"])


def _tell_board(membership, what):
    supporter = membership.supporter
    lines = [
        f"{what}: {supporter.name} <{supporter.email}>",
        f"{membership.amount} € every {membership.interval} month(s), {membership.get_payment_display()}",
        "",
        _absolute(reverse("admin:support_supporter_change", args=[supporter.pk])),
    ]
    message = EmailMessage(
        subject=f"{what}: {supporter.name}"[:150], body="\n".join(lines),
        from_email=settings.DEFAULT_FROM_EMAIL, to=[settings.SUPPORTERS_EMAIL],
    )
    message.send(fail_silently=True)
