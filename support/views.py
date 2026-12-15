from datetime import timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import get_language, gettext as _
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
import stripe

import bot_check

from . import emails, payments
from .costs import costs
from .forms import SLIDER_MAX, CancelForm, ChangeForm, SupporterForm
from .models import UNCONFIRMED_KEEP, RegularDonation, StripeEvent, Supporter

# Per connection, (at most, within): joining and asking for the link to cancel
LIMITS = [(5, timedelta(hours=1)), (10, timedelta(days=1))]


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
    """The support page, with the form for giving, once or regularly. Stripe Checkout takes
    the form's place; the webhook records the payment and starts the regular donation. Who
    isn't logged in with a confirmed address goes through the bot check first."""
    form = SupporterForm(request.POST or None, user=request.user)
    online = payments.enabled()
    already = False
    if request.method == "POST" and online and form.is_valid():
        check = None if form.member else bot_check.check(request, "supporter", LIMITS)
        if check and check.trapped:
            return redirect("support:support")
        if check and check.error:
            form.add_error(None, check.error)
        elif not form.once and RegularDonation.objects.active().filter(supporter__email__iexact=form.email).exists():
            # One regular donation per address; a change goes through the link in their emails
            already = True
        else:
            _clean_up()
            if check:
                try:
                    bot_check.record(request, "supporter")
                except IntegrityError:
                    pass
            supporter = _supporter(form, request)
            regular_donation = None if form.once else RegularDonation.objects.create(
                supporter=supporter, amount=form.cleaned_data["amount"], interval=form.cleaned_data["interval"],
            )
            try:
                thanks = _url(request, "support:thanks", supporter.token) + ("?regular=1" if regular_donation else "")
                client_secret = payments.checkout_secret(supporter, form.cleaned_data["amount"], thanks,
                                                         regular_donation)
            except stripe.StripeError:
                form.add_error(None, _("Paying online doesn't work right now. Please try again later."))
            else:
                return render(request, "support/support.html", {
                    "form": form, "slider_max": SLIDER_MAX, "online": online, "client_secret": client_secret,
                    "stripe_key": settings.STRIPE_PUBLISHABLE_KEY, **costs(),
                })
    return render(request, "support/support.html", {
        "form": form, "slider_max": SLIDER_MAX, "online": online, "already": already, **costs(),
    })


def _clean_up():
    """Who never paid is forgotten after a while."""
    old = timezone.now() - UNCONFIRMED_KEEP
    RegularDonation.objects.filter(confirmed_at=None, created_at__lt=old).delete()
    Supporter.objects.filter(created_at__lt=old, regular_donations=None, donations=None).delete()


def thanks(request, token):
    """After paying: the payment may still be on its way to us."""
    supporter = get_object_or_404(Supporter, token=token)
    regular_donation = supporter.regular_donation if request.GET.get("regular") else None
    if regular_donation and regular_donation.is_active:
        return redirect("support:welcome", supporter.token)
    return render(request, "support/thanks.html", {"supporter": supporter, "regular_donation": regular_donation})


def welcome(request, token):
    supporter = get_object_or_404(Supporter, token=token)
    regular_donation = supporter.regular_donation
    if regular_donation is None or not regular_donation.confirmed_at:
        raise Http404
    return render(request, "support/welcome.html", {
        "supporter": supporter, "regular_donation": regular_donation,
        "manage_url": reverse("support:manage", args=[supporter.token]),
    })


def manage(request, token):
    """Changing the amount or how often; the card or account, and the payments so far, in
    Stripe's customer portal."""
    supporter = get_object_or_404(Supporter, token=token)
    regular_donation = supporter.regular_donation
    if regular_donation is None or not regular_donation.is_active:
        return redirect("support:cancel", supporter.token) if regular_donation else redirect("support:donate")
    if request.method == "POST" and "portal" in request.POST and supporter.stripe_customer:
        return redirect(payments.portal_url(supporter, _url(request, "support:manage", supporter.token)))
    form = ChangeForm(request.POST or None,
                      initial={"amount": regular_donation.amount, "interval": regular_donation.interval})
    changed = False
    if request.method == "POST" and "portal" not in request.POST and form.is_valid():
        amount, interval = form.cleaned_data["amount"], form.cleaned_data["interval"]
        try:
            payments.change(regular_donation, amount, interval)
        except stripe.StripeError:
            form.add_error(None, _("That didn't work right now. Please try again later."))
        else:
            regular_donation.amount, regular_donation.interval = amount, interval
            regular_donation.save(update_fields=["amount", "interval"])
            emails.send_changed(regular_donation)
            changed = True
    return render(request, "support/manage.html", {
        "supporter": supporter, "regular_donation": regular_donation, "form": form, "changed": changed,
    })


def cancel_request(request):
    """Asking for the link to cancel by email: the same answer whether the address is a
    supporter or not, so nobody finds out who is. Who is logged in and gives with their
    account goes straight to it, whichever email they give with."""
    if request.user.is_authenticated:
        own = RegularDonation.objects.active().filter(supporter__user=request.user).first()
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
                regular_donations = RegularDonation.objects.active().filter(
                    supporter__email__iexact=form.cleaned_data["email"])
                for regular_donation in regular_donations:
                    emails.send_cancel_link(regular_donation)
            return render(request, "support/cancel_sent.html", {"email": form.cleaned_data["email"]})
    return render(request, "support/cancel_request.html", {"form": form})


def cancel(request, token):
    supporter = get_object_or_404(Supporter, token=token)
    regular_donation = supporter.regular_donation
    if regular_donation is None or not regular_donation.confirmed_at:
        raise Http404
    if request.method == "POST" and regular_donation.is_active:
        try:
            payments.cancel(regular_donation)
        except stripe.StripeError:
            pass  # Ended here all the same; we see it and end it at Stripe
        regular_donation.cancel()
        emails.send_cancelled(regular_donation)
        return redirect("support:cancel", supporter.token)
    return render(request, "support/cancel.html", {"supporter": supporter, "regular_donation": regular_donation})


@csrf_exempt
@require_POST
def stripe_webhook(request):
    """What Stripe tells us: payments in, regular donations set up and ended. Each event once."""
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
