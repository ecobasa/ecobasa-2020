from decimal import Decimal

from django.db.models import Sum
from django.utils import timezone
from django.utils.translation import gettext as _

from .models import Donation


def costs():
    """What the support page lists as our costs, in euros (the total adds up both lists),
    and the bar: what arrived this year against them."""
    yearly = [
        (_("Hosting"), Decimal("160.00")),
        (_("Domain ecobasa.org"), Decimal("17.00")),
        (_("Domain ecobasa.net"), Decimal("21.27")),
        (_("Domain community-tours.org"), Decimal("17.00")),
        (_("Bank account fees"), Decimal("120.00")),
        (_("Transaction fees"), Decimal("76.48")),
        (_("Payment fees for online donations"), Decimal("12.72")),
    ]
    once = [
        (_("Entry in the register of associations"), Decimal("50.00")),
        (_("Notarisation of the registration"), Decimal("40.00")),
    ]
    total = sum(c for _l, c in yearly + once)
    year = timezone.localdate().year
    received = Donation.objects.filter(received_on__year=year).aggregate(sum=Sum("amount"))["sum"] or 0
    return {
        "costs_yearly": yearly, "costs_once": once, "costs_total": total,
        "year": year, "received": received, "received_percent": min(100, round(received * 100 / total)),
    }
