from decimal import Decimal

from django.db.models import Sum
from django.utils import timezone
from django.utils.translation import gettext as _

from .models import Donation


def costs():
    """What the support page lists as our yearly costs, in euros, and the bar: what
    arrived this year against them."""
    yearly = [
        (_("Hosting"), Decimal("160.00")),
        (_("Domain ecobasa.org"), Decimal("17.00")),
        (_("Domain ecobasa.net"), Decimal("21.27")),
        (_("Domain community-tours.org"), Decimal("17.00")),
        (_("Payment fees for online donations"), Decimal("12.72")),
    ]
    total = sum(c for _l, c in yearly)
    year = timezone.localdate().year
    received = Donation.objects.filter(received_on__year=year).aggregate(sum=Sum("amount"))["sum"] or 0
    return {
        "costs_yearly": yearly, "costs_total": total,
        "year": year, "received": received, "received_percent": min(100, round(received * 100 / total)),
    }
