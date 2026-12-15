from django import forms
from django.utils.translation import gettext_lazy as _

from bot_check import LINK

from .models import MIN_AMOUNT, RegularDonation, Supporter

# The slider reaches this; more can be typed in
SLIDER_MAX = 100


ONCE = 0
INTERVAL_CHOICES = [(ONCE, _("once")), *RegularDonation.INTERVAL_CHOICES]


class SupporterForm(forms.ModelForm):
    """Giving, once or regularly, paid through Stripe."""

    amount = forms.DecimalField(
        label=_("Amount in euros"), min_value=MIN_AMOUNT, max_value=9999, decimal_places=2, initial=10,
        widget=forms.NumberInput(attrs={"min": "1", "max": "9999", "step": "1", "inputmode": "decimal",
                                        "class": "form-input", "x-model": "amount"}),
    )
    interval = forms.TypedChoiceField(
        label=_("How often"), choices=INTERVAL_CHOICES, coerce=int, initial=RegularDonation.INTERVAL_MONTHLY,
        widget=forms.RadioSelect(attrs={"x-model": "interval"}),
    )
    privacy = forms.BooleanField(
        label=_("I have read the note on privacy."),
        error_messages={"required": _("Please confirm you have read the note on privacy.")},
    )

    class Meta:
        model = Supporter
        fields = ["name", "email"]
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

    def clean_name(self):
        name = " ".join(self.cleaned_data["name"].split())
        if LINK.search(name):
            raise forms.ValidationError(_("Please leave links out of your name."))
        return name

    @property
    def once(self):
        return self.cleaned_data["interval"] == ONCE

    @property
    def email(self):
        return self.member.email if self.member else self.cleaned_data["email"]


class ChangeForm(forms.Form):
    amount = forms.DecimalField(
        label=_("Amount in euros"), min_value=MIN_AMOUNT, max_value=9999, decimal_places=2,
        widget=forms.NumberInput(attrs={"min": "1", "max": "9999", "step": "1", "inputmode": "decimal",
                                        "class": "form-input"}),
    )
    interval = forms.TypedChoiceField(
        label=_("How often"), choices=RegularDonation.INTERVAL_CHOICES, coerce=int, widget=forms.RadioSelect,
    )


class CancelForm(forms.Form):
    email = forms.EmailField(label=_("The email you donate with"), widget=forms.EmailInput(attrs={"class": "form-input"}))
