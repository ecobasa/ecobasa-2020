from decimal import Decimal

import hashlib
import hmac
import json
import time
from unittest import mock

import pytest

from support import payments
from support.models import Donation, RegularDonation, StripeEvent, Supporter

pytestmark = pytest.mark.django_db


@pytest.fixture
def join(client, bot_check_fields, stripe_on):
    def join(**fields):
        data = {
            "name": "Mira Feld", "email": "mira@example.com", "amount": "10", "interval": "1", "privacy": "on",
            **bot_check_fields(), **fields,
        }
        return client.post("/support/", data)

    return join


def _regular(supporter):
    regular_donation = RegularDonation.objects.create(supporter=supporter, amount=Decimal(5))
    regular_donation.confirm()
    return regular_donation


def test_cancelling_takes_the_post(client):
    supporter = Supporter.objects.create(name="Mira Feld", email="mira@example.com")
    _regular(supporter)
    client.get(f"/support/cancel/{supporter.token}/")
    assert RegularDonation.objects.active().exists()
    client.post(f"/support/cancel/{supporter.token}/")
    assert not RegularDonation.objects.active().exists()


def test_logged_in_goes_straight_to_their_own_regular_donation(client, django_user_model):
    user = django_user_model.objects.create_user(email="ivo@example.com", password="secret", name="Ivo")
    client.force_login(user)
    supporter = Supporter.objects.create(name="Ivo", email="other@example.com", user=user)
    _regular(supporter)
    response = client.get("/support/cancel/")
    assert response.url == f"/support/cancel/{supporter.token}/"


# Online through Stripe

@pytest.fixture
def stripe_on(settings):
    settings.STRIPE_SECRET_KEY = "sk_test_x"
    settings.STRIPE_PUBLISHABLE_KEY = "pk_test_x"
    settings.STRIPE_WEBHOOK_SECRET = "whsec_x"


@pytest.fixture
def webhook(client, stripe_on):
    def webhook(event_id, kind, data):
        payload = json.dumps({"id": event_id, "type": kind, "data": {"object": data}})
        now = int(time.time())
        signature = hmac.new(b"whsec_x", f"{now}.{payload}".encode(), hashlib.sha256).hexdigest()
        return client.post("/support/stripe/webhook/", payload, content_type="application/json",
                           HTTP_STRIPE_SIGNATURE=f"t={now},v1={signature}")

    return webhook


def test_online_shows_stripe_checkout(join, stripe_on):
    with mock.patch.object(payments, "checkout_secret", return_value="cs_x_secret_y") as checkout:
        response = join()
    assert response.context["client_secret"] == "cs_x_secret_y"
    regular_donation = RegularDonation.objects.get()
    assert not regular_donation.is_active and checkout.call_args.args[3] == regular_donation


def test_webhook_starts_records_each_payment_once_and_ends(webhook, mailoutbox):
    supporter = Supporter.objects.create(name="Mira Feld", email="mira@example.com")
    regular_donation = RegularDonation.objects.create(supporter=supporter, amount=Decimal(10))
    session = {"id": "cs_1", "mode": "subscription", "subscription": "sub_1",
               "metadata": {"supporter": str(supporter.pk), "regular_donation": str(regular_donation.pk)}}
    webhook("evt_1", "checkout.session.completed", session)
    regular_donation.refresh_from_db()
    assert regular_donation.is_active and regular_donation.stripe_subscription == "sub_1"
    invoice = {"id": "in_1", "amount_paid": 1000, "status_transitions": {"paid_at": 1800000000},
               "parent": {"subscription_details": {"subscription": "sub_1", "metadata": {}}}}
    webhook("evt_2", "invoice.paid", invoice)
    webhook("evt_2", "invoice.paid", invoice)
    webhook("evt_3", "invoice.paid", invoice)
    assert Donation.objects.get().amount == Decimal(10) and StripeEvent.objects.count() == 3
    webhook("evt_4", "customer.subscription.deleted", {"id": "sub_1"})
    assert not RegularDonation.objects.active().exists()


def test_webhook_needs_the_signature(client, stripe_on):
    assert client.post("/support/stripe/webhook/", b"{}", content_type="application/json").status_code == 400


def test_current_regular_donation_wins_over_cancelled_and_unpaid_ones():
    supporter = Supporter.objects.create(name="Ole Brink", email="ole@example.com")
    _regular(supporter).cancel()
    current = _regular(supporter)
    RegularDonation.objects.create(supporter=supporter, amount=Decimal(5))  # started again, never paid
    assert supporter.regular_donation == current


# After a match


def test_pay_it_forward_thanks_regular_donors_by_account_or_email(django_user_model):
    from support.templatetags.support_tags import pay_it_forward

    user = django_user_model.objects.create_user(email="ole@example.com", password="x")
    assert not pay_it_forward(user)["is_supporter"]
    supporter = Supporter.objects.create(name="Ole Brink", email="other@example.com", user=user)
    regular_donation = _regular(supporter)
    assert pay_it_forward(user)["is_supporter"]
    guest = mock.Mock(email="OTHER@example.com")
    assert pay_it_forward(guest)["is_supporter"]
    regular_donation.cancel()
    assert not pay_it_forward(user)["is_supporter"]
