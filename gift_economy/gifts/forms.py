from django import forms
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from crispy_forms.layout import Fieldset as CrispyFieldset
from django.contrib.gis import forms

from communities.forms import LanguagesField, language_whitelist
from gift_economy.gifts.skills.models import get_or_create_skill
from gift_economy.gifts.things import WHITELISTED_KINDS, thing_named
from .models import Listing


class Fieldset(CrispyFieldset):
    def __init__(self, *args, **kwargs):
        self.text = kwargs.pop("header_text", "")
        super().__init__(*args, **kwargs)


def shrunk(image):
    """A newly uploaded photo as a JPEG of a sensible size, turned upright; anything
    else (nothing, the photo already saved) as it is."""
    from django.core.files.uploadedfile import UploadedFile
    from gift_economy.references.reference_requests import shrink_photo

    if not isinstance(image, UploadedFile):
        return image
    try:
        return shrink_photo(image)
    except ValueError:
        raise forms.ValidationError(_("Please upload a photo."))


class ListingForm(forms.ModelForm):
    """An offer or a wish of any kind: a thing (material, tool, anything else), a skill,
    knowledge or helping hands. A skill names a skill in any language ("Zimmerei" is
    Carpentry); knowledge and helping hands can name one, so people with it are found.
    A vehicle offered is given away, lent, or comes with its owner, who drives it or not
    (Listing.lend, with_driver, others_may_drive, needs_driver)."""

    VEHICLE_GIVE, VEHICLE_LEND, VEHICLE_RIDE = "give", "lend", "ride"
    DRIVE_SELF, DRIVE_SHARED, DRIVE_OTHER = "self", "shared", "other"
    vehicle_use = forms.ChoiceField(
        label=_("What happens with it?"), required=False, widget=forms.RadioSelect, choices=[
            (VEHICLE_GIVE, _("Give it away")),
            (VEHICLE_LEND, _("Lend it: people borrow it and bring it back")),
            (VEHICLE_RIDE, _("Ride along: I come with it")),
        ],
    )
    # Language teaching only: which languages are taught or to be learnt
    languages = LanguagesField(required=False, label=_("Languages"))
    driving = forms.ChoiceField(
        label=_("Who drives?"), required=False, widget=forms.RadioSelect, choices=[
            (DRIVE_SELF, _("I drive it myself")),
            (DRIVE_SHARED, _("I drive, others may drive too")),
            (DRIVE_OTHER, _("I come along, but someone else has to drive")),
        ],
    )

    skill_name = forms.CharField(
        label=_("Skill"), max_length=100, required=False,
        widget=forms.TextInput(attrs={
            "autocomplete": "off", "data-skill-name": "",
            "placeholder": _("e.g. Carpentry, Solar energy, Cooking"),
        }),
    )

    class Meta:
        model = Listing
        fields = (
            "type", "kind", "skill_name", "title", "plant_form", "variety", "harvest_year", "open_pollinated",
            "hardiness_zone", "best_before", "size", "lend", "seats", "from_afar", "languages",
            "quantity", "unit", "level", "available",
            "description", "image", "categories", "public_good", "location_name", "location", "location_public",
        )
        widgets = {
            "type": forms.RadioSelect,
            "kind": forms.RadioSelect,
            "categories": forms.CheckboxSelectMultiple,
            "description": forms.Textarea(attrs={"rows": 4}),
            "location_name": forms.HiddenInput,
            "location": forms.HiddenInput,
            "best_before": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["type"].choices = Listing.TYPE_CHOICES
        listing = self.instance
        lend = self.initial.get("lend", listing.lend)
        self.fields["vehicle_use"].initial = (
            self.VEHICLE_RIDE if listing.with_driver else self.VEHICLE_LEND if lend else self.VEHICLE_GIVE
        )
        self.fields["driving"].initial = (
            self.DRIVE_OTHER if listing.needs_driver else self.DRIVE_SHARED if listing.others_may_drive else self.DRIVE_SELF
        )
        self.fields["vehicle_use"].widget.attrs["x-model"] = "vehicleUse"
        self.fields["kind"].required = False
        self.fields["kind"].choices = Listing.KIND_CHOICES
        self.fields["quantity"].help_text = _("Optional: how many or how much you offer or wish for.")
        self.fields["quantity"].widget.attrs["min"] = "1"
        self.fields["unit"].choices = [("", _("no unit"))] + list(self.fields["unit"].choices)[1:]
        self.fields["level"].choices = [("", "—")] + Listing.LEVEL_CHOICES
        self.fields["image"].label = _("Photo")
        self.fields["public_good"].widget.attrs["x-model"] = "publicGood"
        for name in ("public_good", "location_public"):
            self.fields[name].widget.attrs["class"] = "form-checkbox mt-1 flex-shrink-0"
        self.fields["title"].widget.attrs.update({"class": "textinput form-input", "data-thing-title": "", "autocomplete": "off"})
        self.fields["variety"].widget.attrs["placeholder"] = _("e.g. Ochsenherz, Golden Bantam, Lange Rote")
        self.fields["harvest_year"].widget.attrs.update({"min": "1990", "placeholder": str(timezone.now().year)})
        self.fields["open_pollinated"].help_text = _("Its seeds can be saved again and come true (not an F1 hybrid).")
        self.fields["plant_form"].choices = Listing.PLANT_FORM_CHOICES
        self.fields["plant_form"].widget.attrs["x-model"] = "plantForm"
        if not self.instance.plant_form:
            self.initial["plant_form"] = Listing.PLANT_FORM_SEEDS
        self.fields["hardiness_zone"].choices = [("", "—")] + list(self.fields["hardiness_zone"].choices)[1:]
        self.fields["hardiness_zone"].help_text = _(
            "For perennials: the coldest winter night they survive. For a wish: the zone where it will grow."
        )
        self.fields["best_before"].help_text = _(
            "Optional: the date on the label. Food is often still good long after it; it stays listed."
        )
        self.fields["size"].choices = [("", "—")] + list(self.fields["size"].choices)[1:]
        self.fields["size"].help_text = _("Clothes by height in cm, shoes in EU sizes. A wish also finds one size bigger.")
        if self.instance.pk and self.instance.skill_id:
            self.initial["skill_name"] = self.instance.skill.get_name()
        self.fields["languages"].widget.attrs.update({"class": "form-input w-full", "data-languages": language_whitelist()})
        if not self.instance.pk and self.initial.get("kind", self.instance.kind) == Listing.KIND_KNOWLEDGE:
            # Advice usually works by call
            self.initial["from_afar"] = True

    def _radios(self, name, icons, colours):
        """(radio, icon, pill colour, text colour) for each choice of a radio field."""
        return [
            (radio, icons.get(radio.data["value"], ""), colours.get(radio.data["value"], "bg-primary"),
             Listing.TEXT_COLOURS.get(colours.get(radio.data["value"], "bg-primary"), "text-primary"))
            for radio in self[name]
        ]

    def type_radios(self):
        return self._radios("type", Listing.TYPE_ICONS, Listing.TYPE_COLOURS)

    def kind_radios(self):
        return self._radios("kind", Listing.KIND_ICONS, Listing.KIND_COLOURS)

    def clean_kind(self):
        return self.cleaned_data.get("kind") or Listing.KIND_OTHER

    def clean_image(self):
        return shrunk(self.cleaned_data.get("image"))

    def clean(self):
        cleaned = super().clean()
        kind = cleaned.get("kind") or Listing.KIND_OTHER
        skill_name = (cleaned.get("skill_name") or "").strip()
        title = (cleaned.get("title") or "").strip()
        if kind == Listing.KIND_SKILL and not skill_name:
            self.add_error("skill_name", _("Which skill?"))
        elif kind in Listing.SKILL_KINDS and skill_name and not self._known_skill(skill_name):
            # Skills from the list only, as everywhere, so people with the same one meet
            self.add_error("skill_name", _("Please choose one from the suggestions, so others with the same can find it."))
        elif kind in Listing.SKILL_KINDS and not (skill_name or title):
            self.add_error("title", _("Name a skill or say what for."))
        elif kind in Listing.THING_KINDS and not title:
            self.add_error("title", _("What is it?"))
        elif kind in WHITELISTED_KINDS and thing_named(title, kind) is None:
            # Matched by what exactly it is: a crop, food, vehicle, tool or material from the list
            self.add_error("title", _("Please choose one from the suggestions, so others with the same can find it."))
        if kind not in Listing.LEND_KINDS:
            cleaned["lend"] = False
        # A vehicle offered says on one level what happens with it; who drives, if its
        # owner comes along
        ride = False
        if kind == Listing.KIND_VEHICLE and cleaned.get("type") == Listing.TYPE_OFFER:
            use = cleaned.get("vehicle_use") or (self.VEHICLE_LEND if cleaned.get("lend") else self.VEHICLE_GIVE)
            cleaned["lend"], ride = use == self.VEHICLE_LEND, use == self.VEHICLE_RIDE
        driving = cleaned.get("driving") or self.DRIVE_SELF
        cleaned["with_driver"] = ride
        cleaned["others_may_drive"] = ride and driving in (self.DRIVE_SHARED, self.DRIVE_OTHER)
        cleaned["needs_driver"] = ride and driving == self.DRIVE_OTHER
        if not ride:
            cleaned["seats"] = None
        if kind not in Listing.FROM_AFAR_KINDS:
            cleaned["from_afar"] = False
        from gift_economy.gifts.skills.models import skill_slug_for_name
        if kind not in Listing.SKILL_KINDS or skill_slug_for_name(skill_name) != Listing.LANGUAGE_TEACHING:
            cleaned["languages"] = []
        if kind in Listing.PIECE_KINDS:
            cleaned["unit"] = ""
        if kind in Listing.CATEGORY_KINDS and title and not self.has_error("title"):
            # What it is decides its categories: those of the thing from the vocabulary
            from .models import Thing
            from .things import recognize
            if kind in WHITELISTED_KINDS:
                thing_id = thing_named(title, kind)
            else:
                thing_id = recognize(title, kind)
            thing = Thing.objects.filter(pk=thing_id).select_related("category").first()
            if thing is not None or kind in WHITELISTED_KINDS:
                cleaned["categories"] = Listing.thing_categories(thing, kind)
        if kind != Listing.KIND_SEEDS_PLANTS:
            cleaned["variety"], cleaned["harvest_year"], cleaned["open_pollinated"] = "", None, False
            cleaned["plant_form"], cleaned["hardiness_zone"] = "", None
        else:
            cleaned["plant_form"] = cleaned.get("plant_form") or Listing.PLANT_FORM_SEEDS
            if cleaned["plant_form"] != Listing.PLANT_FORM_SEEDS:
                # How old and whether they come true is about seeds only
                cleaned["harvest_year"], cleaned["open_pollinated"] = None, False
        if kind != Listing.KIND_FOOD or cleaned.get("type") != Listing.TYPE_OFFER:
            cleaned["best_before"] = None
        self._clean_size(cleaned, kind, title)
        if kind in Listing.THING_KINDS:
            cleaned["skill_name"] = ""
            cleaned["level"] = ""
        else:
            cleaned["categories"] = []
            # An amount only for things, and for a event's needs ("2 people")
            if not self.instance.event_id:
                cleaned["quantity"], cleaned["unit"] = None, ""
        # A public good is a thing offered where it's found: always with its exact place,
        # and nobody lends it out (nobody asks for it)
        if cleaned.get("type") != Listing.TYPE_OFFER or kind not in Listing.THING_KINDS:
            cleaned["public_good"] = False
        if cleaned.get("public_good"):
            if not cleaned.get("location"):
                self.add_error("public_good", _("Set on the map where it is found."))
            cleaned["location_public"] = True
            cleaned["lend"] = False
        return cleaned

    def has_own_place(self):
        """Whether its place is its own: set, and not just left where its person or
        community is (the form starts from there)."""
        try:
            point = self.fields["location"].clean(self["location"].value())
        except forms.ValidationError:
            return False
        start = self.initial.get("location")
        return point is not None and not (start is not None and point.equals_exact(start, tolerance=1e-6))

    def _clean_size(self, cleaned, kind, title):
        """A size only for children's clothes and shoes, and one they come in (a shoe size
        for shoes)."""
        from .models import Thing
        thing_id = thing_named(title, kind) if kind == Listing.KIND_CHILDREN else None
        sizes = Listing.sizes_for(Thing.objects.filter(pk=thing_id).first()) if thing_id else None
        if not sizes:
            cleaned["size"] = None
        elif cleaned.get("size") and cleaned["size"] not in sizes:
            self.add_error("size", _("Shoes take a shoe size, clothes a size in cm."))

    @property
    def language_teaching_names(self):
        """The names of Language Teaching in every language, lower case, as JSON: the form
        asks which languages once one of them is the skill."""
        import json
        from gift_economy.gifts.skills.models import _taxonomy
        return json.dumps([name.lower() for name in _taxonomy()[0].get(Listing.LANGUAGE_TEACHING, {}).values()])

    def _known_skill(self, name):
        """A skill of the taxonomy (in any language), or the one it already has."""
        from gift_economy.gifts.skills.models import _taxonomy
        if name.strip().lower() in _taxonomy()[1]:
            return True
        skill = self.instance.skill if self.instance.pk and self.instance.skill_id else None
        return skill is not None and name.strip().lower() in (skill.name.lower(), skill.get_name().lower())

    def save(self, commit=True):
        listing = super().save(commit=False)
        for name in ("with_driver", "others_may_drive", "needs_driver"):
            setattr(listing, name, self.cleaned_data[name])
        skill_name = self.cleaned_data.get("skill_name", "").strip()
        listing.skill = get_or_create_skill(skill_name)[0] if skill_name else None
        if listing.kind == Listing.KIND_SKILL:
            listing.title = listing.skill.name
        if commit:
            listing.save()
            self.save_m2m()
        return listing
