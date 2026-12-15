"""Payments through Stripe Checkout, embedded in the support page: a donation once is a
one-off payment, a regular donation a subscription. Which payment methods Checkout offers
(card, SEPA direct debit, ...) is set in the Stripe dashboard. What comes in reaches us by
webhook (`handle`) and is recorded as a Donation, so the bar counts it."""

import json
from datetime import datetime
from decimal import Decimal

import stripe
from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from .models import Donation, RegularDonation, Supporter

PRODUCTS = {"regular": "Regelmäßige Spende", "donation": "Spende"}
# A regular donation's interval in months, as Stripe counts it
RECURRING = {
    RegularDonation.INTERVAL_MONTHLY: {"interval": "month", "interval_count": 1},
    RegularDonation.INTERVAL_QUARTERLY: {"interval": "month", "interval_count": 3},
    RegularDonation.INTERVAL_YEARLY: {"interval": "year", "interval_count": 1},
}
# Checkout in the site's look (tailwind.config.js): the form's box, the primary button, Lato
BRANDING = {"background_color": "#fcf3e5", "button_color": "#da6137", "border_style": "rounded", "font_family": "lato"}


def enabled():
    return bool(settings.STRIPE_SECRET_KEY and settings.STRIPE_PUBLISHABLE_KEY)


def _client():
    return stripe.StripeClient(settings.STRIPE_SECRET_KEY)


def _cents(amount):
    return int((Decimal(amount) * 100).quantize(Decimal(1)))


def _product(client, key):
    """Our two products, made on first use under a fixed id."""
    product_id = f"ecobasa-{key}"
    try:
        client.v1.products.retrieve(product_id)
    except stripe.InvalidRequestError:
        client.v1.products.create({"id": product_id, "name": PRODUCTS[key]})
    return product_id


def _customer(client, supporter):
    if not supporter.stripe_customer:
        params = {"email": supporter.email, "name": supporter.name, "preferred_locales": [supporter.language or "de"]}
        supporter.stripe_customer = client.v1.customers.create(params).id
        supporter.save(update_fields=["stripe_customer"])
    return supporter.stripe_customer


def checkout_secret(supporter, amount, return_url, regular_donation=None):
    """What the page needs to show Checkout: a subscription for a regular donation, else a one-off payment."""
    client = _client()
    key = "regular" if regular_donation else "donation"
    price = {"currency": "eur", "unit_amount": _cents(amount), "product": _product(client, key)}
    params = {
        "customer": _customer(client, supporter),
        "ui_mode": "embedded_page",
        "branding_settings": BRANDING,
        "return_url": return_url,
        "locale": supporter.language or "auto",
        "metadata": {"supporter": str(supporter.pk)},
    }
    if regular_donation:
        price["recurring"] = RECURRING[regular_donation.interval]
        params.update(mode="subscription",
                      subscription_data={"metadata": {"regular_donation": str(regular_donation.pk)}})
        params["metadata"]["regular_donation"] = str(regular_donation.pk)
    else:
        params["mode"] = "payment"
    params["line_items"] = [{"price_data": price, "quantity": 1}]
    return client.v1.checkout.sessions.create(params).client_secret


def portal_url(supporter, return_url):
    """Stripe's customer portal: payment method, invoices, ending the subscription."""
    session = _client().v1.billing_portal.sessions.create({"customer": supporter.stripe_customer,
                                                           "return_url": return_url})
    return session.url


def change(regular_donation, amount, interval):
    """A new amount or interval, from the next payment on."""
    client = _client()
    subscription = client.v1.subscriptions.retrieve(regular_donation.stripe_subscription)
    price = {"currency": "eur", "unit_amount": _cents(amount), "product": _product(client, "regular"),
             "recurring": RECURRING[interval]}
    client.v1.subscriptions.update(regular_donation.stripe_subscription, {
        "items": [{"id": subscription["items"]["data"][0]["id"], "price_data": price}],
        "proration_behavior": "none",
    })


def cancel(regular_donation):
    """Ending it here ends the subscription at Stripe right away."""
    if regular_donation.stripe_subscription:
        try:
            _client().v1.subscriptions.cancel(regular_donation.stripe_subscription)
        except stripe.InvalidRequestError:
            pass  # Cancelled there already


def construct_event(payload, signature):
    """The event as plain dicts, once its signature is checked."""
    stripe.WebhookSignature.verify_header(payload.decode("utf-8"), signature, settings.STRIPE_WEBHOOK_SECRET)
    return json.loads(payload)


# Webhooks

def handle(event):
    """Returns the emails to send once the event is stored, as (function, argument)."""
    data = event["data"]["object"]
    handler = {
        "checkout.session.completed": _checkout_completed,
        "checkout.session.async_payment_succeeded": _payment_succeeded,
        "invoice.paid": _invoice_paid,
        "customer.subscription.deleted": _subscription_deleted,
    }.get(event["type"])
    return handler(data) if handler else []


def _get(data, *path):
    for key in path:
        if data is None:
            return None
        data = data.get(key) if isinstance(data, dict) else None
    return data


def _record(supporter_id, stripe_id, amount_cents, paid_at):
    try:
        with transaction.atomic():
            Donation.objects.create(
                supporter_id=supporter_id, stripe_id=stripe_id, amount=Decimal(amount_cents) / 100,
                received_on=timezone.localdate(datetime.fromtimestamp(paid_at, timezone.get_current_timezone()))
                if paid_at else timezone.localdate(),
            )
    except IntegrityError:
        pass  # Recorded already


def _checkout_completed(session):
    from . import emails

    if session["mode"] == "payment":
        return _payment_succeeded(session) if session.get("payment_status") == "paid" else []
    regular_donation = RegularDonation.objects.filter(pk=_get(session, "metadata", "regular_donation")).first()
    if regular_donation is None:
        return []
    regular_donation.stripe_subscription = session["subscription"] or ""
    regular_donation.save(update_fields=["stripe_subscription"])
    if regular_donation.confirmed_at:
        return []
    regular_donation.confirm()
    return [(emails.send_welcome, regular_donation)]


def _payment_succeeded(session):
    supporter_id = _get(session, "metadata", "supporter")
    if session["mode"] == "payment" and Supporter.objects.filter(pk=supporter_id).exists():
        _record(supporter_id, session["id"], session["amount_total"], session.get("created"))
    return []


def _invoice_paid(invoice):
    if not invoice.get("amount_paid"):
        return []
    # Where the subscription is depends on the API version of the webhook endpoint
    subscription = _get(invoice, "parent", "subscription_details", "subscription") or invoice.get("subscription")
    regular_donation_id = (_get(invoice, "parent", "subscription_details", "metadata", "regular_donation")
                           or _get(invoice, "subscription_details", "metadata", "regular_donation"))
    regular_donation = (
        RegularDonation.objects.filter(stripe_subscription=subscription).first() if subscription else None
    ) or RegularDonation.objects.filter(pk=regular_donation_id).first()
    if regular_donation is not None:
        _record(regular_donation.supporter_id, invoice["id"], invoice["amount_paid"],
                _get(invoice, "status_transitions", "paid_at"))
    return []


def _subscription_deleted(subscription):
    from . import emails

    regular_donation = RegularDonation.objects.filter(stripe_subscription=subscription["id"]).first()
    if regular_donation is None or regular_donation.cancelled_at:
        return []
    regular_donation.cancel()
    return [(emails.send_cancelled, regular_donation)]
