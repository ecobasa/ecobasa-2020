import secrets
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django_countries.fields import CountryField

# Who never confirmed their email is deleted after this
UNCONFIRMED_KEEP = timedelta(days=7)
MIN_AMOUNT = Decimal("1.00")


def new_token():
    return secrets.token_urlsafe(24)


class Supporter(models.Model):
    """Who gives to the association: a supporting member, a donor, or both. Donations
    and the yearly receipt hang on them; the links in their emails go by `token`."""

    name = models.CharField(_("First and last name"), max_length=100)
    email = models.EmailField(_("Email"))
    # Needed for a membership and for donation receipts, not for a donation alone
    street = models.CharField(_("Street and number"), max_length=100, blank=True)
    postcode = models.CharField(_("Postcode"), max_length=12, blank=True)
    town = models.CharField(_("Town"), max_length=80, blank=True)
    country = CountryField(_("Country"), default="DE")

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="supporter_rows",
    )
    language = models.CharField(max_length=10, blank=True)
    token = models.CharField(max_length=64, unique=True, default=new_token)
    stripe_customer = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    notes = models.TextField(blank=True, help_text="Only for the board.")

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.name} <{self.email}>"

    @property
    def has_address(self):
        return bool(self.street and self.town)

    @property
    def address_lines(self):
        lines = [self.street, f"{self.postcode} {self.town}".strip()]
        if self.country.code != "DE":
            lines.append(str(self.country.name))
        return [line for line in lines if line]

    @property
    def membership(self):
        """The current one, or else the latest."""
        return self.memberships.order_by("cancelled_at", "-applied_at").first()


class MembershipQuerySet(models.QuerySet):
    def active(self):
        """Admitted and not cancelled."""
        return self.filter(confirmed_at__isnull=False, cancelled_at__isnull=True)


class Membership(models.Model):
    """A supporting membership: no vote, a regular contribution. The application is in
    text form (this row); it is admitted once they confirmed their email, or once the
    first online payment is set up, and the welcome email documents it. It ends any
    time, by the link in their emails or in Stripe's customer portal."""

    INTERVAL_MONTHLY = 1
    INTERVAL_QUARTERLY = 3
    INTERVAL_YEARLY = 12
    INTERVAL_CHOICES = [
        (INTERVAL_MONTHLY, _("monthly")),
        (INTERVAL_QUARTERLY, _("quarterly")),
        (INTERVAL_YEARLY, _("yearly")),
    ]

    PAYMENT_ONLINE = "online"
    PAYMENT_STANDING_ORDER = "standing_order"
    PAYMENT_CHOICES = [
        (PAYMENT_ONLINE, _("Online: card or SEPA direct debit")),
        (PAYMENT_STANDING_ORDER, _("Standing order")),
    ]

    supporter = models.ForeignKey(Supporter, on_delete=models.CASCADE, related_name="memberships")
    amount = models.DecimalField(
        _("Contribution in euros"), max_digits=8, decimal_places=2, validators=[MinValueValidator(MIN_AMOUNT)],
    )
    interval = models.PositiveSmallIntegerField(_("How often"), choices=INTERVAL_CHOICES, default=INTERVAL_MONTHLY)
    payment = models.CharField(_("How you pay"), max_length=20, choices=PAYMENT_CHOICES, default=PAYMENT_ONLINE)
    stripe_subscription = models.CharField(max_length=255, blank=True)
    applied_at = models.DateTimeField(auto_now_add=True)
    # Admitted: the welcome email went out
    confirmed_at = models.DateTimeField(null=True, blank=True)
    # Standing order: when the account to pay to went out (it may not exist yet when they join)
    bank_details_sent_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)

    objects = MembershipQuerySet.as_manager()

    class Meta:
        ordering = ["-applied_at"]

    def __str__(self):
        return f"{self.supporter.name}: {self.amount} € / {self.interval}"

    @property
    def is_active(self):
        return bool(self.confirmed_at and not self.cancelled_at)

    @property
    def is_online(self):
        return self.payment == self.PAYMENT_ONLINE

    @property
    def yearly_amount(self):
        return self.amount * 12 / self.interval

    def admit(self):
        self.confirmed_at = timezone.now()
        self.save(update_fields=["confirmed_at"])

    def cancel(self):
        self.cancelled_at = timezone.now()
        self.save(update_fields=["cancelled_at"])


class DonationReceipt(models.Model):
    """The yearly collective receipt for tax purposes (Sammelbestätigung über
    Geldzuwendungen/Mitgliedsbeiträge) of one supporter: the donations it covers point
    to it, so none is confirmed twice."""

    supporter = models.ForeignKey(Supporter, on_delete=models.PROTECT, related_name="receipts")
    year = models.PositiveSmallIntegerField()
    number = models.CharField(max_length=20, unique=True)
    total = models.DecimalField(max_digits=10, decimal_places=2)
    created_at = models.DateTimeField(auto_now_add=True)
    sent_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-year", "number"]

    def __str__(self):
        return f"{self.number} ({self.supporter.name})"


class Donation(models.Model):
    """A contribution that arrived: entered by the board, or recorded from Stripe."""

    KIND_FEE = "fee"
    KIND_DONATION = "donation"
    KIND_CHOICES = [(KIND_FEE, "Mitgliedsbeitrag"), (KIND_DONATION, "Geldzuwendung")]

    supporter = models.ForeignKey(Supporter, on_delete=models.PROTECT, related_name="donations")
    amount = models.DecimalField(max_digits=8, decimal_places=2, validators=[MinValueValidator(Decimal("0.01"))])
    received_on = models.DateField(default=timezone.localdate)
    kind = models.CharField(max_length=10, choices=KIND_CHOICES, default=KIND_FEE)
    note = models.CharField(max_length=200, blank=True)
    receipt = models.ForeignKey(
        DonationReceipt, on_delete=models.SET_NULL, null=True, blank=True, related_name="donations", editable=False,
    )
    # The Stripe invoice or checkout session it came with: recorded once only
    stripe_id = models.CharField(max_length=255, blank=True, editable=False)

    class Meta:
        ordering = ["-received_on"]
        constraints = [
            models.UniqueConstraint(fields=["stripe_id"], condition=~models.Q(stripe_id=""), name="donation_stripe_once"),
        ]

    def __str__(self):
        return f"{self.amount} € {self.received_on} ({self.supporter.name})"


class StripeEvent(models.Model):
    """The webhook events handled: Stripe may send one more than once."""

    id = models.CharField(max_length=255, primary_key=True)
    received_at = models.DateTimeField(auto_now_add=True)
