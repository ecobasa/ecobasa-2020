from django import forms
from django.core.exceptions import ValidationError
from django.contrib.auth import password_validation
from django.contrib.auth.forms import AuthenticationForm
from django.utils.translation import gettext_lazy as _
from django.utils.text import slugify

from crispy_forms.helper import FormHelper
from crispy_forms.layout import Div, Layout, Field
from croppie.fields import CroppieField

from communities.forms import LanguagesField, language_whitelist
from gift_economy.gifts.forms import Fieldset
from .models import User
from gift_economy.gifts.models import Listing, add_skill_offer, sync_skill_listings
from gift_economy.gifts.skills.models import get_or_create_skill


class SafeCroppieField(CroppieField):
    """CroppieField that returns None instead of crashing when no image is uploaded."""
    def compress(self, data_list):
        if data_list and data_list[0]:
            return super().compress(data_list)
        return None


class LoginForm(AuthenticationForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["username"].label = _("Email (use your account email to log in)")
        self.fields["username"].widget.attrs.setdefault("placeholder", _("email@example.com"))
        self.error_messages["invalid_login"] = _("Credentials are not correct.")


class RegisterForm(forms.ModelForm):
    password = forms.CharField(
        label=_("Password"),
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
        strip=False,
        help_text=password_validation.password_validators_help_text_html(),
    )
    image = SafeCroppieField(
        required=False,
        options={
            "enableExif": True,
            "viewport": {"width": 200, "height": 200, "type": "circle"},
            "boundary": {"width": 300, "height": 300},
        },
    )
    skills = forms.CharField(
        required=False,
        label=_("What can you offer or teach?"),
        widget=forms.TextInput(attrs={"data-skill-tags": _("Skills communities always need")}),
        help_text=_("Everyday skills count just as much as professional ones — cooking, gardening, basic repairs, childcare are all valuable to communities."),
    )
    skill_wishes = forms.CharField(
        required=False,
        label=_("What do you want to learn or need help with?"),
        widget=forms.TextInput(attrs={"data-skill-tags": _("Popular skills to explore")}),
        help_text=_("Sharing what you need helps communities match you with the right people and experiences."),
    )

    class Meta:
        model = User
        fields = ["name", "email", "image", "skills", "skill_wishes", "about", "world", "ecobasa_what",
                  "location_name", "location", "country"]
        widgets = {
            "location": forms.HiddenInput(),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["name"].required = True
        self.fields["name"].widget.attrs["autofocus"] = True
        self.fields["image"].required = False
        if "country" in self.fields:
            self.fields["country"].widget.attrs.update({"class": "form-select"})
        for fname in ("about", "world", "ecobasa_what"):
            if fname in self.fields:
                self.fields[fname].widget.attrs.update({"class": "h-32"})
        self.helper = FormHelper()
        self.helper.form_tag = False
        self.helper.layout = Layout(
            Fieldset(
                _("Personal Info"),
                Field("name"),
                Field("image"),
                header_text=_("Trust is the only currency in our gift-economy network — real names help to build trust."),
            ),
            Fieldset(
                _("Account"),
                Field("email"),
                Field("password"),
                header_text=_("Required to log in."),
            ),
            Fieldset(
                _("About you"),
                Field("about"),
                Field("world"),
                Field("ecobasa_what"),
                Field("skills"),
                Field("skill_wishes"),
                header_text=_("Tell communities you want to visit or join who you are and what you have to offer."),
            ),
        )

    def _post_clean(self):
        super()._post_clean()
        password = self.cleaned_data.get("password")
        if password:
            try:
                password_validation.validate_password(password, self.instance)
            except ValidationError as error:
                self.add_error("password", error)

    def save(self, commit=True):
        user = super().save(commit=False)
        user.set_password(self.cleaned_data["password"])
        if not user.username:
            base = slugify(self.cleaned_data.get("name") or user.email.split("@")[0]) or 'user'
            slug = base
            n = 2
            while User.objects.filter(username=slug).exists():
                slug = f'{base}{n}'
                n += 1
            user.username = slug
        if commit:
            user.save()
            skills_val = self.cleaned_data.get("skills", "")
            if skills_val:
                for name in [s.strip() for s in skills_val.split(",") if s.strip()]:
                    add_skill_offer(user, get_or_create_skill(name)[0])
            wish_val = self.cleaned_data.get("skill_wishes", "")
            if wish_val:
                sync_skill_listings(user, Listing.TYPE_WISH, [s.strip() for s in wish_val.split(",") if s.strip()])
        return user


class ProfileUpdateForm(forms.ModelForm):
    image = SafeCroppieField(
        required=False,
        options={
            "enableExif": True,
            "viewport": {"width": 200, "height": 200, "type": "circle"},
            "boundary": {"width": 300, "height": 300},
        },
    )
    skills = forms.CharField(
        required=False,
        label=_("What can you offer or teach?"),
        widget=forms.TextInput(attrs={"data-skill-tags": _("Skills communities always need")}),
        help_text=_("Everyday skills count just as much as professional ones — cooking, gardening, basic repairs, childcare are all valuable to communities."),
    )
    skill_wishes = forms.CharField(
        required=False,
        label=_("What do you want to learn or need help with?"),
        widget=forms.TextInput(attrs={"data-skill-tags": _("Popular skills to explore")}),
        help_text=_("Sharing what you need helps communities match you with the right people and experiences."),
    )
    languages = LanguagesField(required=False, label=_("Languages"), help_text=_("The languages you speak."))

    class Meta:
        model = User
        fields = ["name", "image", "about", "world", "ecobasa_what", "gender", "birth_date", "languages", "skills", "skill_wishes",
                  "location_name", "location", "country", "shows_on_map", "looking_for_community", "match_emails", "match_radius", "match_global"]
        widgets = {
            "location": forms.HiddenInput(),
            "birth_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
        }

    clear_image = forms.BooleanField(required=False, label=_("Remove current photo"))
    tour_suggestions = forms.ChoiceField(label=_("Tour suggestions"), required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["name"].required = True
        instance = kwargs.get('instance')
        has_image = bool(instance and instance.image)
        if instance is not None:
            skills = Listing.objects.of(instance).filter(kind=Listing.KIND_SKILL).select_related("skill")
            skills_initial = ', '.join(us.display_title for us in skills if us.is_offer)
            self.fields['skills'].initial = skills_initial
            self.initial['skills'] = skills_initial
            self.fields['skills'].widget.attrs.update({'value': skills_initial})
            wishes_initial = ', '.join(sw.display_title for sw in skills if sw.is_wish)
            self.fields['skill_wishes'].initial = wishes_initial
            self.initial['skill_wishes'] = wishes_initial
            self.fields['skill_wishes'].widget.attrs.update({'value': wishes_initial})
        text_input_class = "block w-full rounded-md border border-gray-300 px-3 py-2 text-sm"
        textarea_class = "block w-full rounded-md border border-gray-300 px-3 py-2 text-sm h-32"
        for fname in ('name', 'skills', 'skill_wishes', 'location_name'):
            if fname in self.fields:
                self.fields[fname].widget.attrs.update({'class': text_input_class})
        for fname in ('country', 'gender'):
            if fname in self.fields:
                self.fields[fname].widget.attrs.update({'class': 'form-select'})
        self.fields['birth_date'].widget.attrs.update({'class': 'form-input'})
        self.fields['gender'].help_text = _("Shown on your profile.")
        self.fields['birth_date'].help_text = _("Shown as your age on your profile, not the exact date.")
        self.fields['languages'].widget.attrs.update({'class': text_input_class, 'data-languages': language_whitelist()})
        for fname in ('about', 'world', 'ecobasa_what'):
            if fname in self.fields:
                self.fields[fname].widget.attrs.update({'class': textarea_class})
        self.fields['image'].label = _("Upload new photo") if has_image else _("Photo")
        self.fields['shows_on_map'].widget.attrs.update({'class': 'form-checkbox'})
        self.fields['looking_for_community'].widget.attrs.update({'class': 'form-checkbox'})
        self.fields['match_emails'].widget.attrs.update({'class': 'form-checkbox'})
        self.fields['match_radius'].widget.attrs.update({'class': 'form-input w-28', 'min': '5', 'max': '2000'})
        self.fields['match_radius'].required = False
        self.fields['match_global'].widget.attrs.update({'class': 'form-checkbox', 'x-model': 'worldwide'})
        self.fields['tour_suggestions'].choices, self.fields['tour_suggestions'].initial = tour_pause_choices(instance)
        self.fields['tour_suggestions'].widget.attrs.update({'class': 'form-select'})
        self.helper = FormHelper()
        self.helper.form_tag = False
        self.helper.layout = Layout(
            Field("name"),
            Field("image"),
            Field("about"),
            Field("world"),
            Field("ecobasa_what"),
            Div(Field("gender"), Field("birth_date"), css_class="grid sm:grid-cols-2 gap-x-6"),
            Field("languages"),
            Field("skills"),
            Field("skill_wishes"),
        )

    def clean_match_radius(self):
        return self.cleaned_data.get("match_radius") or self.instance.match_radius or 150

    def save(self, commit=True):
        user = super().save(commit=False)
        new_image = self.cleaned_data.get('image')
        if not new_image and self.cleaned_data.get('clear_image') and user.image:
            user.image = None
        user.pause_tours(self.cleaned_data.get('tour_suggestions') or "keep")
        if commit:
            user.save()
            skills_val = self.cleaned_data.get('skills', '') or ''
            # Skills are only added here: taking one off would lose its level, photo and references
            for name in [s.strip() for s in skills_val.split(',') if s.strip()]:
                add_skill_offer(user, get_or_create_skill(name)[0])
            wish_val = self.cleaned_data.get('skill_wishes', '') or ''
            sync_skill_listings(user, Listing.TYPE_WISH, [s.strip() for s in wish_val.split(',') if s.strip()])
        return user


class EmailChangeForm(forms.Form):
    """A new email address (also their login), which only becomes theirs once they open
    the link sent to it. The password keeps an open session from taking over the account."""
    new_email = forms.EmailField(label=_("New email address"))
    password = forms.CharField(
        label=_("Your password"), strip=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "current-password"}),
    )

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        self.fields["new_email"].widget.attrs.update({"autocomplete": "email"})

    def clean_new_email(self):
        email = User.objects.normalize_email(self.cleaned_data["new_email"])
        if email.lower() == self.user.email.lower():
            raise ValidationError(_("That's already your email address."))
        if User.objects.filter(email__iexact=email).exclude(pk=self.user.pk).exists():
            raise ValidationError(_("Someone on ecobasa already uses this email address."))
        return email

    def clean_password(self):
        password = self.cleaned_data["password"]
        if not self.user.check_password(password):
            raise ValidationError(_("That's not your password."))
        return password


class DeleteAccountForm(forms.Form):
    """The password keeps an open session from deleting the account."""
    password = forms.CharField(
        label=_("Your password"), strip=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "current-password"}),
    )

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user

    def clean_password(self):
        password = self.cleaned_data["password"]
        if not self.user.check_password(password):
            raise ValidationError(_("That's not your password."))
        return password


def tour_pause_choices(user):
    """(choices, initial) for pausing tour suggestions: while paused, the first choice
    keeps the pause as it is."""
    from django.utils.formats import date_format

    choices = list(User.TOUR_PAUSE_CHOICES)
    if user is None or not user.tours_paused:
        return choices, "on"
    if user.tours_off:
        return choices, "off"
    until = _("Paused until %(date)s") % {"date": date_format(user.tours_paused_until, "j F Y")}
    return [("keep", until), *choices], "keep"
