from datetime import date
from decimal import Decimal

import pytest
from django import forms

from support import receipts
from support.forms import clean_iban
from support.models import Donation, DonationReceipt, Supporter

pytestmark = pytest.mark.django_db

IBAN = "DE89370400440532013000"


@pytest.fixture
def join(client, bot_check_fields):
    def join(**fields):
        data = {
            "name": "Mira Feld", "email": "mira@example.com", "street": "Lindenweg 3", "postcode": "12345",
            "town": "Kleinwalde", "country": "DE", "amount": "10", "interval": "1", "payment": "standing_order",
            "privacy": "on", **bot_check_fields(), **fields,
        }
        return client.post("/support/donate/", data)

    return join


@pytest.fixture
def tax_notice(settings):
    settings.ASSOCIATION_ADDRESS = ["Am Teich 1", "12345 Kleinwalde"]
    settings.SUPPORTERS_TAX_NOTICE = "60a"
    settings.SUPPORTERS_TAX_NOTICE_DATE = "2027-03-01"
    settings.SUPPORTERS_TAX_OFFICE = "Kleinwalde"
    settings.SUPPORTERS_TAX_NUMBER = "12/345/67890"
    settings.SUPPORTERS_PURPOSES = "des Umweltschutzes und der Volksbildung"


def test_iban_check_digits():
    assert clean_iban("de89 3704 0044 0532 0130 00") == IBAN
    with pytest.raises(forms.ValidationError):
        clean_iban("DE89370400440532013001")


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
    assert not supporter.is_active and len(mailoutbox) == 1
    client.get(f"/support/confirm/{supporter.token}/")
    supporter.refresh_from_db()
    assert not supporter.is_active
    client.post(f"/support/confirm/{supporter.token}/")
    supporter.refresh_from_db()
    assert supporter.is_active
    # The welcome to them, the notice to the board
    assert len(mailoutbox) == 3


def test_no_bank_details_kept_for_a_standing_order(join):
    join(account_holder="Mira Feld", iban=IBAN)
    assert Supporter.objects.get().iban == ""


def test_direct_debit_needs_the_mandate(join):
    join(payment="direct_debit", account_holder="Mira Feld", iban=IBAN)
    assert not Supporter.objects.exists()
    join(payment="direct_debit", account_holder="Mira Feld", iban=IBAN, mandate="on")
    assert Supporter.objects.get().iban == IBAN


def test_cancelling_takes_the_post(client, join, mailoutbox):
    join()
    supporter = Supporter.objects.get()
    client.post(f"/support/confirm/{supporter.token}/")
    client.get(f"/support/cancel/{supporter.token}/")
    assert Supporter.objects.active().exists()
    client.post(f"/support/cancel/{supporter.token}/")
    assert not Supporter.objects.active().exists()


def test_receipts_from_the_notice_on_and_never_twice(tax_notice):
    supporter = Supporter.objects.create(
        name="Mira Feld", email="mira@example.com", street="Lindenweg 3", postcode="12345", town="Kleinwalde",
        amount=Decimal(10),
    )
    for day in (date(2027, 2, 1), date(2027, 3, 1), date(2027, 4, 1)):
        Donation.objects.create(supporter=supporter, amount=Decimal(10), received_on=day)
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
    supporter.admit()
    response = client.get("/support/cancel/")
    assert response.url == f"/support/cancel/{supporter.token}/"
