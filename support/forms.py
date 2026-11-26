import re

from django import forms
from django.utils.translation import gettext_lazy as _

from bot_check import LINK

from .models import Supporter

# The slider reaches this; more can be typed in
SLIDER_MAX = 100


def clean_iban(value):
    """Without spaces, upper case; its check digits have to add up (ISO 13616)."""
    iban = re.sub(r"\s+", "", value).upper()
    if not re.fullmatch(r"[A-Z]{2}\d{2}[A-Z0-9]{11,30}", iban):
        raise forms.ValidationError(_("This doesn't look like an IBAN."))
    digits = "".join(str(int(char, 36)) for char in iban[4:] + iban[:4])
    if int(digits) % 97 != 1:
        raise forms.ValidationError(_("This IBAN has a typo: its check digits don't fit."))
    return iban


class SupporterForm(forms.ModelForm):
    mandate = forms.BooleanField(required=False)
    privacy = forms.BooleanField(
        label=_("I have read the note on privacy."),
        error_messages={"required": _("Please confirm you have read the note on privacy.")},
    )

    class Meta:
        model = Supporter
        fields = ["name", "email", "street", "postcode", "town", "country", "amount", "interval", "payment",
                  "account_holder", "iban"]
        widgets = {
            "email": forms.EmailInput(attrs={"class": "form-input"}),
            "amount": forms.NumberInput(attrs={"min": "1", "max": "9999", "step": "1", "inputmode": "decimal",
                                               "class": "form-input"}),
            "payment": forms.RadioSelect,
            "interval": forms.RadioSelect,
        }

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        # Who is logged in with a confirmed address joins with it: no email to confirm
        self.member = user if user is not None and user.is_authenticated and user.email_confirmed else None
        if self.member:
            del self.fields["email"]
        if user is not None and user.is_authenticated:
            self.fields["name"].initial = user.name
            if "email" in self.fields:
                self.fields["email"].initial = user.email
            # The address from an earlier membership, or at least the country from the profile
            earlier = user.supporter_rows.order_by("-applied_at").first()
            for name in ["street", "postcode", "town", "country"]:
                self.fields[name].initial = getattr(earlier, name, None)
            if not earlier and user.country:
                self.fields["country"].initial = user.country
        self.fields["amount"].initial = 10
        self.fields["amount"].widget.attrs["x-model"] = "amount"
        self.fields["payment"].widget.attrs["x-model"] = "payment"
        self.fields["country"].widget.attrs["class"] = "form-select"
        self.fields["iban"].widget.attrs.update({"autocomplete": "off", "spellcheck": "false"})

    def clean_name(self):
        name = " ".join(self.cleaned_data["name"].split())
        if LINK.search(name):
            raise forms.ValidationError(_("Please leave links out of your name."))
        return name

    def clean(self):
        data = super().clean()
        if data.get("payment") == Supporter.PAYMENT_DIRECT_DEBIT:
            for field in ("account_holder", "iban"):
                if not data.get(field) and field not in self.errors:
                    self.add_error(field, _("Needed for a direct debit."))
            if data.get("iban") and "iban" not in self.errors:
                try:
                    data["iban"] = clean_iban(data["iban"])
                except forms.ValidationError as error:
                    self.add_error("iban", error)
            if not data.get("mandate"):
                self.add_error("mandate", _("Please agree to the direct debit mandate, or choose a standing order."))
        else:
            # Only what is needed: no bank details for a standing order
            data["account_holder"] = data["iban"] = ""
        return data

    @property
    def email(self):
        return self.member.email if self.member else self.cleaned_data["email"]


class CancelForm(forms.Form):
    email = forms.EmailField(label=_("The email you joined with"), widget=forms.EmailInput(attrs={"class": "form-input"}))
