"""Online payments through Stripe Checkout, embedded in the support page: a donation is a
one-off payment, a membership a subscription. Which payment methods Checkout offers (card, SEPA direct debit, ...) is set
in the Stripe dashboard. What comes in reaches us by webhook (`handle`) and is recorded as
a Donation, so the bar and the yearly receipt count it."""

import json
from datetime import datetime
from decimal import Decimal

import stripe
from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from .models import Donation, Membership, Supporter

PRODUCTS = {"membership": "Fördermitgliedschaft", "donation": "Spende"}
# A membership's interval in months, as Stripe counts it
RECURRING = {
    Membership.INTERVAL_MONTHLY: {"interval": "month", "interval_count": 1},
    Membership.INTERVAL_QUARTERLY: {"interval": "month", "interval_count": 3},
    Membership.INTERVAL_YEARLY: {"interval": "year", "interval_count": 1},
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
        if supporter.has_address:
            params["address"] = {"line1": supporter.street, "postal_code": supporter.postcode,
                                 "city": supporter.town, "country": supporter.country.code}
        supporter.stripe_customer = client.v1.customers.create(params).id
        supporter.save(update_fields=["stripe_customer"])
    return supporter.stripe_customer


def checkout_secret(supporter, amount, return_url, membership=None):
    """What the page needs to show Checkout: a subscription for a membership, else a one-off donation."""
    client = _client()
    key = "membership" if membership else "donation"
    price = {"currency": "eur", "unit_amount": _cents(amount), "product": _product(client, key)}
    params = {
        "customer": _customer(client, supporter),
        "ui_mode": "embedded_page",
        "branding_settings": BRANDING,
        "return_url": return_url,
        "locale": supporter.language or "auto",
        "metadata": {"supporter": str(supporter.pk)},
    }
    if membership:
        price["recurring"] = RECURRING[membership.interval]
        params.update(mode="subscription", subscription_data={"metadata": {"membership": str(membership.pk)}})
        params["metadata"]["membership"] = str(membership.pk)
    else:
        params["mode"] = "payment"
    params["line_items"] = [{"price_data": price, "quantity": 1}]
    return client.v1.checkout.sessions.create(params).client_secret


def portal_url(supporter, return_url):
    """Stripe's customer portal: payment method, invoices, ending the subscription."""
    session = _client().v1.billing_portal.sessions.create({"customer": supporter.stripe_customer,
                                                           "return_url": return_url})
    return session.url


def change(membership, amount, interval):
    """A new amount or interval for an online membership, from the next payment on."""
    client = _client()
    subscription = client.v1.subscriptions.retrieve(membership.stripe_subscription)
    price = {"currency": "eur", "unit_amount": _cents(amount), "product": _product(client, "membership"),
             "recurring": RECURRING[interval]}
    client.v1.subscriptions.update(membership.stripe_subscription, {
        "items": [{"id": subscription["items"]["data"][0]["id"], "price_data": price}],
        "proration_behavior": "none",
    })


def cancel(membership):
    """Ending it here ends the subscription at Stripe right away."""
    if membership.stripe_subscription:
        try:
            _client().v1.subscriptions.cancel(membership.stripe_subscription)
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


def _record(supporter_id, stripe_id, amount_cents, paid_at, kind):
    try:
        with transaction.atomic():
            Donation.objects.create(
                supporter_id=supporter_id, stripe_id=stripe_id, amount=Decimal(amount_cents) / 100, kind=kind,
                received_on=timezone.localdate(datetime.fromtimestamp(paid_at, timezone.get_current_timezone()))
                if paid_at else timezone.localdate(),
            )
    except IntegrityError:
        pass  # Recorded already


def _checkout_completed(session):
    from . import emails

    if session["mode"] == "payment":
        return _payment_succeeded(session) if session.get("payment_status") == "paid" else []
    membership = Membership.objects.filter(pk=_get(session, "metadata", "membership")).first()
    if membership is None:
        return []
    membership.stripe_subscription = session["subscription"] or ""
    membership.save(update_fields=["stripe_subscription"])
    if membership.confirmed_at:
        return []
    membership.admit()
    return [(emails.send_welcome, membership)]


def _payment_succeeded(session):
    supporter_id = _get(session, "metadata", "supporter")
    if session["mode"] == "payment" and Supporter.objects.filter(pk=supporter_id).exists():
        _record(supporter_id, session["id"], session["amount_total"], session.get("created"), Donation.KIND_DONATION)
    return []


def _invoice_paid(invoice):
    if not invoice.get("amount_paid"):
        return []
    # Where the subscription is depends on the API version of the webhook endpoint
    subscription = _get(invoice, "parent", "subscription_details", "subscription") or invoice.get("subscription")
    membership_id = (_get(invoice, "parent", "subscription_details", "metadata", "membership")
                     or _get(invoice, "subscription_details", "metadata", "membership"))
    membership = (Membership.objects.filter(stripe_subscription=subscription).first() if subscription else None) \
        or Membership.objects.filter(pk=membership_id).first()
    if membership is not None:
        _record(membership.supporter_id, invoice["id"], invoice["amount_paid"],
                _get(invoice, "status_transitions", "paid_at"), Donation.KIND_FEE)
    return []


def _subscription_deleted(subscription):
    from . import emails

    membership = Membership.objects.filter(stripe_subscription=subscription["id"]).first()
    if membership is None or membership.cancelled_at:
        return []
    membership.cancel()
    return [(emails.send_cancelled, membership)]
