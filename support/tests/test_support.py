from datetime import date
from decimal import Decimal

import hashlib
import hmac
import json
import time
from unittest import mock

import pytest

from support import payments, receipts
from support.models import Donation, DonationReceipt, Membership, StripeEvent, Supporter

pytestmark = pytest.mark.django_db


@pytest.fixture
def join(client, bot_check_fields):
    def join(**fields):
        data = {
            "name": "Mira Feld", "email": "mira@example.com", "street": "Lindenweg 3", "postcode": "12345",
            "town": "Kleinwalde", "country": "DE", "amount": "10", "interval": "1", "payment": "standing_order",
            "privacy": "on", **bot_check_fields(), **fields,
        }
        return client.post("/support/", data)

    return join


@pytest.fixture
def tax_notice(settings):
    settings.ASSOCIATION_ADDRESS = ["Am Teich 1", "12345 Kleinwalde"]
    settings.SUPPORTERS_TAX_NOTICE = "60a"
    settings.SUPPORTERS_TAX_NOTICE_DATE = "2027-03-01"
    settings.SUPPORTERS_TAX_OFFICE = "Kleinwalde"
    settings.SUPPORTERS_TAX_NUMBER = "12/345/67890"
    settings.SUPPORTERS_PURPOSES = "des Umweltschutzes und der Volksbildung"


@pytest.mark.parametrize("amount, words", [
    (Decimal("1021"), "eintausendeinundzwanzig Euro"),
    (Decimal("120.50"), "einhundertzwanzig Euro und fünfzig Cent"),
    (Decimal("101000"), "einhunderteintausend Euro"),
    (Decimal("31"), "einunddreißig Euro"),
])
def test_amount_in_words(amount, words):
    assert receipts.amount_words(amount) == words


def test_admitted_only_by_the_click_on_the_confirm_page(client, join, mailoutbox):
    join()
    supporter = Supporter.objects.get()
    membership = supporter.memberships.get()
    assert not membership.is_active and len(mailoutbox) == 1
    client.get(f"/support/confirm/{supporter.token}/")
    membership.refresh_from_db()
    assert not membership.is_active
    client.post(f"/support/confirm/{supporter.token}/")
    membership.refresh_from_db()
    assert membership.is_active
    # The welcome to them, the notice to the board
    assert len(mailoutbox) == 3


def test_cancelling_takes_the_post(client, join, mailoutbox):
    join()
    supporter = Supporter.objects.get()
    client.post(f"/support/confirm/{supporter.token}/")
    client.get(f"/support/cancel/{supporter.token}/")
    assert Membership.objects.active().exists()
    client.post(f"/support/cancel/{supporter.token}/")
    assert not Membership.objects.active().exists()


def test_receipts_from_the_notice_on_and_never_twice(tax_notice):
    supporter = Supporter.objects.create(
        name="Mira Feld", email="mira@example.com", street="Lindenweg 3", postcode="12345", town="Kleinwalde",
    )
    without_address = Supporter.objects.create(name="Ivo Rand", email="ivo@example.com")
    for day in (date(2027, 2, 1), date(2027, 3, 1), date(2027, 4, 1)):
        Donation.objects.create(supporter=supporter, amount=Decimal(10), received_on=day)
    Donation.objects.create(supporter=without_address, amount=Decimal(10), received_on=date(2027, 4, 1))
    assert receipts.enabled()
    [receipt] = receipts.make_receipts(2027)
    assert receipt.total == Decimal(20) and receipt.number == "2027-0001"
    assert receipts.make_receipts(2027) == []
    assert receipts.pdf(receipt).startswith(b"%PDF")
    assert DonationReceipt.objects.count() == 1


def test_logged_in_goes_straight_to_their_own_membership(client, join, django_user_model):
    member = django_user_model.objects.create_user(email="ivo@example.com", password="secret", name="Ivo")
    client.force_login(member)
    join(email="other@example.com")
    supporter = Supporter.objects.get()
    supporter.memberships.get().admit()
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
        response = join(payment="online")
    assert response.context["client_secret"] == "cs_x_secret_y"
    membership = Membership.objects.get()
    assert not membership.is_active and checkout.call_args.args[3] == membership


def test_webhook_admits_records_each_payment_once_and_ends(webhook, mailoutbox):
    supporter = Supporter.objects.create(name="Mira Feld", email="mira@example.com", street="x", town="y")
    membership = Membership.objects.create(supporter=supporter, amount=Decimal(10))
    session = {"id": "cs_1", "mode": "subscription", "subscription": "sub_1",
               "metadata": {"supporter": str(supporter.pk), "membership": str(membership.pk)}}
    webhook("evt_1", "checkout.session.completed", session)
    membership.refresh_from_db()
    assert membership.is_active and membership.stripe_subscription == "sub_1"
    invoice = {"id": "in_1", "amount_paid": 1000, "status_transitions": {"paid_at": 1800000000},
               "parent": {"subscription_details": {"subscription": "sub_1", "metadata": {}}}}
    webhook("evt_2", "invoice.paid", invoice)
    webhook("evt_2", "invoice.paid", invoice)
    webhook("evt_3", "invoice.paid", invoice)
    assert Donation.objects.get().amount == Decimal(10) and StripeEvent.objects.count() == 3
    webhook("evt_4", "customer.subscription.deleted", {"id": "sub_1"})
    assert not Membership.objects.active().exists()


def test_webhook_needs_the_signature(client, stripe_on):
    assert client.post("/support/stripe/webhook/", b"{}", content_type="application/json").status_code == 400


def test_current_membership_wins_over_cancelled_and_unconfirmed_ones():
    supporter = Supporter.objects.create(name="Ole Brink", email="ole@example.com")
    old = Membership.objects.create(supporter=supporter, amount=Decimal(5))
    old.admit()
    old.cancel()
    current = Membership.objects.create(supporter=supporter, amount=Decimal(5))
    current.admit()
    Membership.objects.create(supporter=supporter, amount=Decimal(5))  # applied again, never confirmed
    assert supporter.membership == current


# After a match


def test_pay_it_forward_thanks_active_members_by_account_or_email(django_user_model):
    from support.templatetags.support_tags import pay_it_forward

    user = django_user_model.objects.create_user(email="ole@example.com", password="x")
    assert not pay_it_forward(user)["is_member"]
    supporter = Supporter.objects.create(name="Ole Brink", email="other@example.com", user=user)
    membership = Membership.objects.create(supporter=supporter, amount=Decimal(5))
    membership.admit()
    assert pay_it_forward(user)["is_member"]
    guest = mock.Mock(email="OTHER@example.com")
    assert pay_it_forward(guest)["is_member"]
    membership.cancel()
    assert not pay_it_forward(user)["is_member"]
