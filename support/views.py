from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.contrib.admin.views.decorators import staff_member_required
from django.db import IntegrityError, transaction
from django.db.models import Sum
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import get_language, gettext as _
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
import stripe

import bot_check

from . import emails, payments, receipts
from .forms import SLIDER_MAX, CancelForm, ChangeForm, SupporterForm
from .models import UNCONFIRMED_KEEP, Donation, DonationReceipt, Membership, StripeEvent, Supporter

# Per connection, (at most, within): joining and asking for the link to cancel
LIMITS = [(5, timedelta(hours=1)), (10, timedelta(days=1))]


def _context(**extra):
    return {
        "deductible": receipts.enabled(),
        "deductible_from": settings.SUPPORTERS_DEDUCTIBLE_FROM,
        "association": settings.ASSOCIATION_NAME,
        **extra,
    }


def _costs():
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


def _url(request, name, *args):
    return request.build_absolute_uri(reverse(name, args=args))


def _supporter(form, request):
    """Who gives: logged in, the row they gave with before, brought up to date."""
    supporter = request.user.supporter_rows.first() if request.user.is_authenticated else None
    if supporter is None:
        supporter = Supporter(user=request.user if request.user.is_authenticated else None)
    for field in form.Meta.fields:
        if field in form.cleaned_data:
            setattr(supporter, field, form.cleaned_data[field])
    supporter.email = form.email
    supporter.language = get_language() or ""
    supporter.save()
    return supporter


def join(request):
    return redirect(reverse("support:support") + "#give")


def support(request):
    """The support page, with the form for giving: once a donation, regularly a supporting membership. Online, Stripe Checkout
    takes the form's place; the webhook records the payment and admits the member. By standing
    order, who isn't logged in with a confirmed address confirms it by a link first,
    through the bot check, so the form can't be used to mail strangers."""
    form = SupporterForm(request.POST or None, user=request.user)
    already = False
    if request.method == "POST" and form.is_valid():
        if form.once and not form.online:
            # A bank transfer: nothing to keep until it arrives
            return render(request, "support/transfer.html", _context(
                amount=form.cleaned_data["amount"], bank=emails.bank_details(),
            ))
        check = None if form.member else bot_check.check(request, "supporter", LIMITS)
        if check and check.trapped:
            return render(request, "support/sent.html", _context(email=form.cleaned_data["email"]))
        if check and check.error:
            form.add_error(None, check.error)
        elif not form.once and Membership.objects.active().filter(supporter__email__iexact=form.email).exists():
            # One membership per address; a change goes through the link in their emails
            already = True
        else:
            _clean_up()
            if check:
                try:
                    bot_check.record(request, "supporter")
                except IntegrityError:
                    pass
            supporter = _supporter(form, request)
            membership = None if form.once else Membership.objects.create(
                supporter=supporter, amount=form.cleaned_data["amount"], interval=form.cleaned_data["interval"],
                payment=form.cleaned_data["payment"],
            )
            if form.online:
                try:
                    thanks = _url(request, "support:thanks", supporter.token) + ("?membership=1" if membership else "")
                    client_secret = payments.checkout_secret(supporter, form.cleaned_data["amount"], thanks, membership)
                except stripe.StripeError:
                    form.add_error(None, _("Paying online doesn't work right now. Please try again later, "
                                           "or choose the standing order."))
                else:
                    return render(request, "support/support.html", _context(
                        form=form, slider_max=SLIDER_MAX, client_secret=client_secret,
                        stripe_key=settings.STRIPE_PUBLISHABLE_KEY, **_costs(),
                    ))
            elif form.member:
                membership.admit()
                emails.send_welcome(membership)
                return redirect("support:welcome", supporter.token)
            else:
                emails.send_confirmation(membership)
                return render(request, "support/sent.html", _context(email=supporter.email))
    return render(request, "support/support.html", _context(
        form=form, slider_max=SLIDER_MAX, already=already, **_costs(),
    ))


def _clean_up():
    """Who never confirmed their membership, or never paid, is forgotten after a while."""
    old = timezone.now() - UNCONFIRMED_KEEP
    Membership.objects.filter(confirmed_at=None, applied_at__lt=old).delete()
    Supporter.objects.filter(created_at__lt=old, memberships=None, donations=None).delete()


def thanks(request, token):
    """After paying: the payment may still be on its way to us."""
    supporter = get_object_or_404(Supporter, token=token)
    membership = supporter.membership if request.GET.get("membership") else None
    if membership and membership.is_active:
        return redirect("support:welcome", supporter.token)
    return render(request, "support/thanks.html", _context(supporter=supporter, membership=membership))


def confirm(request, token):
    """The link in the first email: confirming takes a click on the page, so mail programs
    that open links to check them don't admit anyone."""
    supporter = get_object_or_404(Supporter, token=token)
    membership = supporter.memberships.filter(cancelled_at=None).first()
    if membership is None:
        raise Http404
    if membership.confirmed_at:
        return redirect("support:welcome", supporter.token)
    if request.method == "POST":
        membership.admit()
        emails.send_welcome(membership)
        return redirect("support:welcome", supporter.token)
    return render(request, "support/confirm.html", _context(supporter=supporter, membership=membership))


def welcome(request, token):
    supporter = get_object_or_404(Supporter, token=token)
    membership = supporter.membership
    if membership is None or not membership.confirmed_at:
        raise Http404
    return render(request, "support/welcome.html", _context(
        supporter=supporter, membership=membership, bank=emails.bank_details(),
        manage_url=reverse("support:manage", args=[supporter.token]),
    ))


def manage(request, token):
    """Changing the amount or how often; online also the card or account, and the
    payments so far, in Stripe's customer portal."""
    supporter = get_object_or_404(Supporter, token=token)
    membership = supporter.membership
    if membership is None or not membership.is_active:
        return redirect("support:cancel", supporter.token) if membership else redirect("support:donate")
    if request.method == "POST" and "portal" in request.POST and supporter.stripe_customer:
        return redirect(payments.portal_url(supporter, _url(request, "support:manage", supporter.token)))
    form = ChangeForm(request.POST or None, initial={"amount": membership.amount, "interval": membership.interval})
    changed = False
    if request.method == "POST" and "portal" not in request.POST and form.is_valid():
        amount, interval = form.cleaned_data["amount"], form.cleaned_data["interval"]
        try:
            if membership.is_online:
                payments.change(membership, amount, interval)
        except stripe.StripeError:
            form.add_error(None, _("That didn't work right now. Please try again later."))
        else:
            membership.amount, membership.interval = amount, interval
            membership.save(update_fields=["amount", "interval"])
            emails.send_changed(membership)
            changed = True
    return render(request, "support/manage.html", _context(
        supporter=supporter, membership=membership, form=form, changed=changed,
    ))


def cancel_request(request):
    """Asking for the link to cancel by email: the same answer whether the address is a
    supporter or not, so nobody finds out who is. Who is logged in and joined with their
    account goes straight to it, whichever email they joined with."""
    if request.user.is_authenticated:
        own = Membership.objects.active().filter(supporter__user=request.user).first()
        if own is not None:
            return redirect("support:cancel", own.supporter.token)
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
                memberships = Membership.objects.active().filter(supporter__email__iexact=form.cleaned_data["email"])
                for membership in memberships:
                    emails.send_cancel_link(membership)
            return render(request, "support/cancel_sent.html", {"email": form.cleaned_data["email"]})
    return render(request, "support/cancel_request.html", {"form": form})


def cancel(request, token):
    supporter = get_object_or_404(Supporter, token=token)
    membership = supporter.membership
    if membership is None or not membership.confirmed_at:
        raise Http404
    if request.method == "POST" and membership.is_active:
        try:
            payments.cancel(membership)
        except stripe.StripeError:
            pass  # Ended here all the same; the board sees it and ends it at Stripe
        membership.cancel()
        emails.send_cancelled(membership)
        return redirect("support:cancel", supporter.token)
    return render(request, "support/cancel.html", {"supporter": supporter, "membership": membership})


@csrf_exempt
@require_POST
def stripe_webhook(request):
    """What Stripe tells us: payments in, memberships set up and ended. Each event once."""
    try:
        event = payments.construct_event(request.body, request.headers.get("Stripe-Signature"))
    except (ValueError, stripe.SignatureVerificationError):
        return HttpResponse(status=400)
    with transaction.atomic():
        _event, new = StripeEvent.objects.get_or_create(id=event["id"])
        followups = payments.handle(event) if new else []
    for send, argument in followups:
        send(argument)
    return HttpResponse()


@staff_member_required
def receipt_pdf(request, pk):
    receipt = get_object_or_404(DonationReceipt, pk=pk)
    response = HttpResponse(receipts.pdf(receipt), content_type="application/pdf")
    response["Content-Disposition"] = f'inline; filename="Spendenbescheinigung-{receipt.number}.pdf"'
    return response
