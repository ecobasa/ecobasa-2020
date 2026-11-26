from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.contrib.admin.views.decorators import staff_member_required
from django.db import IntegrityError
from django.db.models import Sum
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.translation import get_language, gettext as _

import bot_check

from . import emails, receipts
from .forms import SLIDER_MAX, CancelForm, SupporterForm
from .models import UNCONFIRMED_KEEP, Donation, DonationReceipt, Supporter

# Per connection, (at most, within): joining and asking for the link to cancel
LIMITS = [(5, timedelta(hours=1)), (10, timedelta(days=1))]


def _context(**extra):
    return {
        "deductible": receipts.enabled(),
        "deductible_from": settings.SUPPORTERS_DEDUCTIBLE_FROM,
        "association": settings.ASSOCIATION_NAME,
        "creditor_id": settings.SUPPORTERS_CREDITOR_ID,
        **extra,
    }


def support(request):
    # What the support page lists as our costs, in euros; the total adds up both lists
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
    # The bar: what arrived on the account this year against the costs
    year = timezone.localdate().year
    received = Donation.objects.filter(received_on__year=year).aggregate(sum=Sum("amount"))["sum"] or 0
    return render(request, "support/support.html", {
        "deductible": receipts.enabled(), "deductible_from": settings.SUPPORTERS_DEDUCTIBLE_FROM,
        "costs_yearly": yearly, "costs_once": once, "costs_total": total,
        "year": year, "received": received, "received_percent": min(100, round(received * 100 / total)),
    })


def join(request):
    """Applying for a supporting membership. Who isn't logged in with a confirmed address
    confirms it by a link first, through the bot check, so the form can't be used to mail
    strangers."""
    form = SupporterForm(request.POST or None, user=request.user)
    already = False
    if request.method == "POST" and form.is_valid():
        check = None if form.member else bot_check.check(request, "supporter", LIMITS)
        if check and check.trapped:
            return render(request, "support/sent.html", _context(email=form.cleaned_data["email"]))
        if check and check.error:
            form.add_error(None, check.error)
        elif Supporter.objects.active().filter(email__iexact=form.email).exists():
            # One membership per address; a change goes through us
            already = True
        else:
            Supporter.objects.filter(confirmed_at=None, applied_at__lt=timezone.now() - UNCONFIRMED_KEEP).delete()
            supporter = form.save(commit=False)
            supporter.email = form.email
            supporter.user = request.user if request.user.is_authenticated else None
            supporter.language = get_language() or ""
            supporter.save()
            if form.member:
                supporter.admit()
                emails.send_welcome(supporter)
                return redirect("support:welcome", supporter.token)
            if check:
                try:
                    bot_check.record(request, "supporter")
                except IntegrityError:
                    pass
            emails.send_confirmation(supporter)
            return render(request, "support/sent.html", _context(email=supporter.email))
    return render(request, "support/join.html", _context(
        form=form, slider_max=SLIDER_MAX, already=already,
    ))


def confirm(request, token):
    """The link in the first email: confirming takes a click on the page, so mail programs
    that open links to check them don't admit anyone."""
    supporter = get_object_or_404(Supporter, token=token, cancelled_at=None)
    if supporter.confirmed_at:
        return redirect("support:welcome", supporter.token)
    if request.method == "POST":
        supporter.admit()
        emails.send_welcome(supporter)
        return redirect("support:welcome", supporter.token)
    return render(request, "support/confirm.html", _context(supporter=supporter))


def welcome(request, token):
    supporter = get_object_or_404(Supporter, token=token, confirmed_at__isnull=False)
    return render(request, "support/welcome.html", _context(supporter=supporter, bank=emails.bank_details()))


def cancel_request(request):
    """Asking for the link to cancel by email: the same answer whether the address is a
    supporter or not, so nobody finds out who is. Who is logged in and joined with their
    account goes straight to it, whichever email they joined with."""
    if request.user.is_authenticated:
        own = Supporter.objects.active().filter(user=request.user).first()
        if own is not None:
            return redirect("support:cancel", own.token)
    initial = {"email": request.user.email} if request.user.is_authenticated else None
    form = CancelForm(request.POST or None, initial=initial)
    if request.method == "POST" and form.is_valid():
        check = bot_check.check(request, "supporter", LIMITS)
        if check.error:
            form.add_error(None, check.error)
        else:
            if not check.trapped:
                try:
                    bot_check.record(request, "supporter")
                except IntegrityError:
                    pass
                for supporter in Supporter.objects.active().filter(email__iexact=form.cleaned_data["email"]):
                    emails.send_cancel_link(supporter)
            return render(request, "support/cancel_sent.html", {"email": form.cleaned_data["email"]})
    return render(request, "support/cancel_request.html", {"form": form})


def cancel(request, token):
    supporter = get_object_or_404(Supporter, token=token, confirmed_at__isnull=False)
    if request.method == "POST" and supporter.is_active:
        supporter.cancel()
        emails.send_cancelled(supporter)
        return redirect("support:cancel", supporter.token)
    return render(request, "support/cancel.html", {"supporter": supporter})


@staff_member_required
def receipt_pdf(request, pk):
    receipt = get_object_or_404(DonationReceipt, pk=pk)
    response = HttpResponse(receipts.pdf(receipt), content_type="application/pdf")
    response["Content-Disposition"] = f'inline; filename="Spendenbescheinigung-{receipt.number}.pdf"'
    return response
