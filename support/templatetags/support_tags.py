from django import template
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db.models import Q
from django.urls import reverse
from django.utils.translation import gettext as _

from ..costs import costs
from ..models import RegularDonation

register = template.Library()


def _lines(total):
    """Ways to say it: nothing is owed, and the network still has bills to pay."""
    return [
        _("No money changed hands, that's the gift economy at work. Our servers, sadly, still get invoices. Pass the gift on to the network?"),
        _("A gift just found its person, no strings attached. Feel like passing the good vibes on? The network that brought you together runs on exactly that."),
        _("This match was free, and it stays free. Hosting and domains still cost %(total)s € a year, carried by gifts only. Pay it forward?") % {"total": total},
        _("Gifts travel in circles. Send this one round again: a small gift keeps ecobasa free for the next match, and the one after."),
        _("Fun fact: our green servers run on sun, wind and goodwill. Mostly goodwill. Top it up?"),
        _("You just made the world a little more generous. From 1 € a month, a regular donation keeps it that way."),
        _("Nobody owes anything here. But if this made your day, a small gift makes ours, and keeps the lights on for everyone."),
    ]


@register.simple_tag
def pay_it_forward(person=None, seed=0):
    """After someone got what they hoped for: a nudge to support the network. `person` is
    a user or a gift-circle guest; which line goes by `seed`, so the same page says the
    same. Who donates regularly is thanked instead."""
    who = Q()
    if isinstance(person, get_user_model()):
        who |= Q(supporter__user=person)
    email = getattr(person, "email", "")
    if email:
        who |= Q(supporter__email__iexact=email)
    figures = costs()
    lines = _lines(figures["costs_total"].quantize(1))
    return {
        "is_supporter": bool(who) and RegularDonation.objects.active().filter(who).exists(),
        "line": lines[(seed or 0) % len(lines)],
        "percent": figures["received_percent"],
        "url": settings.SITE_URL.rstrip("/") + reverse("support:support") + "#give",
    }
