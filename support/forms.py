from django import forms
from django.utils.translation import gettext_lazy as _

from bot_check import LINK

from . import payments
from .models import MIN_AMOUNT, Membership, Supporter

# The slider reaches this; more can be typed in
SLIDER_MAX = 100


ONCE = 0
INTERVAL_CHOICES = [(ONCE, _("once")), *Membership.INTERVAL_CHOICES]


class SupporterForm(forms.ModelForm):
    """Giving: once is a donation, regularly a supporting membership. Paid online through
    Stripe, or by bank transfer or standing order."""

    amount = forms.DecimalField(
        label=_("Amount in euros"), min_value=MIN_AMOUNT, max_value=9999, decimal_places=2, initial=10,
        widget=forms.NumberInput(attrs={"min": "1", "max": "9999", "step": "1", "inputmode": "decimal",
                                        "class": "form-input", "x-model": "amount"}),
    )
    interval = forms.TypedChoiceField(
        label=_("How often"), choices=INTERVAL_CHOICES, coerce=int, initial=Membership.INTERVAL_MONTHLY,
        widget=forms.RadioSelect(attrs={"x-model": "interval"}),
    )
    payment = forms.ChoiceField(
        label=_("How you pay"), choices=Membership.PAYMENT_CHOICES, initial=Membership.PAYMENT_ONLINE,
        widget=forms.RadioSelect(attrs={"x-model": "payment"}),
    )
    privacy = forms.BooleanField(
        label=_("I have read the note on privacy."),
        error_messages={"required": _("Please confirm you have read the note on privacy.")},
    )

    class Meta:
        model = Supporter
        fields = ["name", "email", "street", "postcode", "town", "country"]
        widgets = {"email": forms.EmailInput(attrs={"class": "form-input"})}

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        # Who is logged in with a confirmed address gives with it: no email to confirm
        self.member = user if user is not None and user.is_authenticated and user.email_confirmed else None
        if self.member:
            del self.fields["email"]
        if user is not None and user.is_authenticated:
            self.fields["name"].initial = user.name
            if "email" in self.fields:
                self.fields["email"].initial = user.email
            # The address they gave before, or at least the country from the profile
            earlier = user.supporter_rows.first()
            for name in ["street", "postcode", "town", "country"]:
                self.fields[name].initial = getattr(earlier, name, None)
            if not earlier and user.country:
                self.fields["country"].initial = user.country
        if not payments.enabled():
            self.fields["payment"].choices = [(Membership.PAYMENT_STANDING_ORDER, _("Standing order"))]
            self.fields["payment"].initial = Membership.PAYMENT_STANDING_ORDER
        self.fields["country"].widget.attrs["class"] = "form-select"

    def clean_name(self):
        name = " ".join(self.cleaned_data["name"].split())
        if LINK.search(name):
            raise forms.ValidationError(_("Please leave links out of your name."))
        return name

    def clean(self):
        data = super().clean()
        # A membership needs the address; a donation only for the receipt
        if data.get("interval") not in (None, ONCE):
            for field in ("street", "postcode", "town"):
                if not data.get(field) and field not in self.errors:
                    self.add_error(field, _("Needed for a supporting membership."))
        return data

    @property
    def once(self):
        return self.cleaned_data["interval"] == ONCE

    @property
    def online(self):
        return self.cleaned_data["payment"] == Membership.PAYMENT_ONLINE

    @property
    def email(self):
        return self.member.email if self.member else self.cleaned_data["email"]


class ChangeForm(forms.Form):
    amount = forms.DecimalField(
        label=_("Contribution in euros"), min_value=MIN_AMOUNT, max_value=9999, decimal_places=2,
        widget=forms.NumberInput(attrs={"min": "1", "max": "9999", "step": "1", "inputmode": "decimal",
                                        "class": "form-input"}),
    )
    interval = forms.TypedChoiceField(
        label=_("How often"), choices=Membership.INTERVAL_CHOICES, coerce=int, widget=forms.RadioSelect,
    )


class CancelForm(forms.Form):
    email = forms.EmailField(label=_("The email you joined with"), widget=forms.EmailInput(attrs={"class": "form-input"}))
