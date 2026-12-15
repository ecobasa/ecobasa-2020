"""The emails to supporters with a regular donation: the welcome once the first payment is
set up, and the cancellation, each with the links to manage or end it. We hear of who
starts, changes and ends one."""

from django.conf import settings
from django.core.mail import EmailMessage, EmailMultiAlternatives
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import translation
from django.utils.translation import gettext as _, gettext_noop


def _absolute(path):
    return settings.SITE_URL.rstrip("/") + path


def _send(regular_donation, template, subject, **extra):
    supporter = regular_donation.supporter
    with translation.override(supporter.language or settings.LANGUAGE_CODE):
        context = {
            "supporter": supporter,
            "regular_donation": regular_donation,
            "headline": _(subject),
            "cancel_url": _absolute(reverse("support:cancel", args=[supporter.token])),
            "manage_url": _absolute(reverse("support:manage", args=[supporter.token])),
            **extra,
        }
        text_body = render_to_string(f"support/email/{template}.txt", context)
        html_body = render_to_string(f"support/email/{template}.html", context)
    message = EmailMultiAlternatives(
        subject=context["headline"], body=text_body, from_email=settings.DEFAULT_FROM_EMAIL, to=[supporter.email],
        reply_to=[settings.SUPPORTERS_EMAIL],
    )
    message.attach_alternative(html_body, "text/html")
    message.send(fail_silently=True)


def send_welcome(regular_donation):
    _send(regular_donation, "welcome", gettext_noop("Welcome as a supporter of ecobasa"))
    _tell_us(regular_donation, "New regular donation")


def send_cancel_link(regular_donation):
    _send(regular_donation, "cancel_link", gettext_noop("Your link to end your regular donation"))


def send_cancelled(regular_donation):
    _send(regular_donation, "cancelled", gettext_noop("Your regular donation has ended"))
    _tell_us(regular_donation, "Regular donation ended")


def send_changed(regular_donation):
    _tell_us(regular_donation, "Regular donation changed")


def _tell_us(regular_donation, what):
    supporter = regular_donation.supporter
    lines = [
        f"{what}: {supporter.name} <{supporter.email}>",
        f"{regular_donation.amount} € every {regular_donation.interval} month(s)",
        "",
        _absolute(reverse("admin:support_supporter_change", args=[supporter.pk])),
    ]
    message = EmailMessage(
        subject=f"{what}: {supporter.name}"[:150], body="\n".join(lines),
        from_email=settings.DEFAULT_FROM_EMAIL, to=[settings.SUPPORTERS_EMAIL],
    )
    message.send(fail_silently=True)
