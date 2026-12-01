from django.conf import settings
from django.contrib.contenttypes.fields import GenericRelation
from django.contrib.gis.db import models
from django.contrib.gis.db.models.functions import SnapToGrid
from django.contrib.postgres.fields import ArrayField
from django.db.models import Case, Exists, OuterRef, Q, Subquery, Sum, When
from django.db.models.functions import Cast, Coalesce
from django.urls import reverse
from django.utils import timezone
from django.utils.text import format_lazy
from django.utils.translation import gettext_lazy as _
from django.utils.translation import pgettext_lazy

from users.places import CELL, approximate, town

from . import units
from .mixins import RandomIdMixin
# The skill vocabulary is part of this app (its models live in gifts/skills/)
from .skills.models import Skill, SkillTaxonomy  # noqa: F401


def public_spot():
    """Where a listing is, for sorting and filtering by place (as a flat geometry): its own
    place, else its community's or person's (Listing.place), only as the centre of its
    cell unless it's public (users.places), so no search finds out more than the map shows.
    A tour's need is where the tour starts, as everyone may see it (Tour.start); a tour
    idea without stops is about where its organiser lives, as on the tours map."""
    geometry = models.GeometryField(srid=4326)
    holder = Case(
        When(community__isnull=False, then=Cast("community__location", geometry)),
        When(tour__isnull=False, then=Coalesce(
            Cast("tour__start", geometry), Cast("tour__organiser__location", geometry), output_field=geometry,
        )),
        default=Cast("owner__location", geometry), output_field=geometry,
    )
    spot = Coalesce(Cast("location", geometry), holder, output_field=geometry)
    public = (
        Q(location__isnull=False, location_public=True) | Q(location__isnull=False, public_good=True)
        | Q(location__isnull=True, community__location_public=True)
        | Q(location__isnull=True, tour__start__isnull=False)
    )
    return Case(
        When(public, then=spot),
        default=SnapToGrid(spot, CELL), output_field=models.GeometryField(srid=4326),
    )


class ListingCategory(models.Model):
    """The area of life a thing belongs to, in a theme. Whether it is a material or a tool
    is its kind (Listing.kind), so a category holds both: a scythe and seeds are both
    Garden & Farm. The curated list is in the load_listing_categories command."""

    THEME_LAND = "land"
    THEME_BUILDING = "building"
    THEME_HOME = "home"
    THEME_MOVE = "move"
    THEME_CULTURE = "culture"
    THEME_CHOICES = [
        (THEME_LAND, _("Land & Food")),
        (THEME_BUILDING, _("Building & Energy")),
        (THEME_HOME, _("Home & Living")),
        (THEME_MOVE, _("On the Move")),
        (THEME_CULTURE, _("Culture & Learning")),
    ]
    THEME_ICONS = {
        THEME_LAND: "fa-wheat-awn", THEME_BUILDING: "fa-house-chimney", THEME_HOME: "fa-mug-hot",
        THEME_MOVE: "fa-route", THEME_CULTURE: "fa-masks-theater",
    }

    slug = models.SlugField(_("Slug"), max_length=50, unique=True)
    name = models.CharField(_("Name"), max_length=50)
    # The name in other languages, e.g. {"de": "Garten & Hof"}; English is the name
    names = models.JSONField(_("Names"), default=dict, blank=True)
    theme = models.CharField(_("Theme"), max_length=20, choices=THEME_CHOICES, default=THEME_HOME)
    # A Font Awesome icon, e.g. "fa-seedling"
    icon = models.CharField(_("Icon"), max_length=40, default="fa-gift")
    # Across all themes, so a theme's categories stay together
    order = models.IntegerField(_("Order"), default="0")

    def __str__(self):
        return self.get_name()

    def get_name(self, lang=None):
        from django.utils.translation import get_language
        lang = (lang or get_language() or "en").split("-")[0]
        return self.names.get(lang) or self.name

    @property
    def theme_icon(self):
        return self.THEME_ICONS.get(self.theme, "fa-gift")

    class Meta:
        verbose_name = _("Listing Category")
        verbose_name_plural = _("Listing Categories")
        ordering = ["order", "name"]


class Thing(models.Model):
    """A tool, material, vehicle or other thing in every language, with broader and
    narrower ones: "Leiter", "Échelle" and "Ladder" are one thing, a stepladder is a
    ladder. Each kind is its own vocabulary (the proxies below, curated in
    gifts/vocabularies/): a listing's title is recognized in the vocabulary of its kind
    (things.py), so offers and wishes are matched by what they are, not by the words used."""

    KIND_CHOICES = [
        ("tool", _("Tools")),
        ("material", _("Materials")),
        ("vehicle", _("Vehicles")),
        ("seeds_plants", _("Seeds & plants")),
        ("food", _("Food & harvest")),
        ("children", _("Children")),
        ("other", _("Other things")),
    ]

    slug = models.SlugField(_("Slug"), max_length=60, unique=True)
    # {"en": "Ladder", "de": "Leiter", …}
    names = models.JSONField(_("Names"), default=dict)
    # More names in any language: synonyms, brands people use for it ("Flex", "Kärcher")
    other_names = models.JSONField(_("Other names"), default=list, blank=True)
    parent = models.ForeignKey(
        "self", on_delete=models.SET_NULL, null=True, blank=True, related_name="narrower",
        verbose_name=_("Broader thing"),
    )
    # Which vocabulary it belongs to
    kind = models.CharField(_("Vocabulary"), max_length=20, choices=KIND_CHOICES, default="tool")
    category = models.ForeignKey(
        ListingCategory, on_delete=models.SET_NULL, null=True, blank=True, related_name="things",
        verbose_name=_("Category"),
    )

    class Meta:
        verbose_name = _("Thing")
        verbose_name_plural = _("Things")
        ordering = ["slug"]

    def __str__(self):
        return self.get_name()

    def get_name(self, lang=None):
        from django.utils.translation import get_language
        lang = (lang or get_language() or "en").split("-")[0]
        return self.names.get(lang) or self.names.get("en") or self.slug

    def save(self, *args, **kwargs):
        if getattr(self, "VOCABULARY", None):
            self.kind = self.VOCABULARY
        super().save(*args, **kwargs)
        from . import things
        things.clear_cache()


class _VocabularyManager(models.Manager):
    def __init__(self, kind):
        super().__init__()
        self.kind = kind

    def get_queryset(self):
        return super().get_queryset().filter(kind=self.kind)


# Each vocabulary on its own, e.g. in the admin
class ToolThing(Thing):
    VOCABULARY = "tool"
    objects = _VocabularyManager(VOCABULARY)

    class Meta:
        proxy = True
        verbose_name = _("Tool")
        verbose_name_plural = _("Vocabulary: tools")


class MaterialThing(Thing):
    VOCABULARY = "material"
    objects = _VocabularyManager(VOCABULARY)

    class Meta:
        proxy = True
        verbose_name = _("Material")
        verbose_name_plural = _("Vocabulary: materials")


class VehicleThing(Thing):
    VOCABULARY = "vehicle"
    objects = _VocabularyManager(VOCABULARY)

    class Meta:
        proxy = True
        verbose_name = _("Vehicle")
        verbose_name_plural = _("Vocabulary: vehicles")


class SeedPlantThing(Thing):
    VOCABULARY = "seeds_plants"
    objects = _VocabularyManager(VOCABULARY)

    class Meta:
        proxy = True
        verbose_name = _("Seed or plant")
        verbose_name_plural = _("Vocabulary: seeds and plants")


class FoodThing(Thing):
    VOCABULARY = "food"
    objects = _VocabularyManager(VOCABULARY)

    class Meta:
        proxy = True
        verbose_name = _("Food")
        verbose_name_plural = _("Vocabulary: food & harvest")


class ChildrenThing(Thing):
    VOCABULARY = "children"
    objects = _VocabularyManager(VOCABULARY)

    class Meta:
        proxy = True
        verbose_name = _("Children's thing")
        verbose_name_plural = _("Vocabulary: children")


class OtherThing(Thing):
    VOCABULARY = "other"
    objects = _VocabularyManager(VOCABULARY)

    class Meta:
        proxy = True
        verbose_name = _("Other thing")
        verbose_name_plural = _("Vocabulary: other things")


def themed_choices(categories):
    """Categories as choices grouped by their themes, e.g. for a select's optgroups."""
    groups = {}
    for category in categories:
        groups.setdefault(category.get_theme_display(), []).append((category.pk, str(category)))
    return list(groups.items())


class ListingQuerySet(models.QuerySet):
    def skills(self):
        """Skills, knowledge and helping hands (with or without a known skill)."""
        return self.filter(kind__in=Listing.SKILL_KINDS)

    def things(self):
        return self.filter(kind__in=Listing.THING_KINDS)

    def current(self):
        """Not marked as covered, and not part of an event that is archived or over, nor
        of a tour that is archived, over, a draft or not listed (a personal tour's needs
        are suggested to nobody)."""
        today = timezone.localdate()
        return self.filter(covered_at=None).filter(
            Q(event=None) | Q(event__archived_at=None) & (Q(event__ends_on=None) | Q(event__ends_on__gte=today))
        ).filter(
            Q(tour=None) | Q(tour__archived_at=None, tour__published_at__isnull=False, tour__listed=True)
            & (Q(tour__ends_on=None) | Q(tour__ends_on__gte=today))
        )

    def open(self):
        """Current, and not yet given or promised in full (see Listing.status)."""
        from gift_economy.matches.models import Contribution, Match
        accepted = Contribution.objects.filter(listing=OuterRef("pk"), match__status=Match.STATUS_ACCEPTED)
        promised = accepted.order_by().values("listing").annotate(total=Sum("quantity")).values("total")
        used_up = Exists(accepted) & (
            Q(quantity=None)
            | Exists(accepted.filter(quantity=None))
            | Q(quantity__lte=Coalesce(Subquery(promised), 0))
        )
        # A tool to lend comes back, and a vehicle with its driver stays theirs, so neither
        # is used up
        used_up_kinds = (
            Q(kind__in=Listing.USED_UP_KINDS) & ~Q(type=Listing.TYPE_OFFER, lend=True)
            & ~Q(type=Listing.TYPE_OFFER, with_driver=True)
        )
        return self.current().exclude(used_up_kinds | Q(type=Listing.TYPE_WISH, kind__in=Listing.NEED_KINDS), used_up)

    def managed_by(self, user):
        """What a person answers for: their own, their communities' (as ambassador) and
        their tours' needs (as organiser)."""
        return self.filter(Q(owner=user, community=None) | Q(community__ambassador=user) | Q(tour__organiser=user))

    def with_driver(self):
        """Vehicles offered with their owner at the wheel."""
        return self.filter(type=Listing.TYPE_OFFER, kind=Listing.KIND_VEHICLE, with_driver=True)

    def to_lend(self):
        """Tools and vehicles to lend (they come back), as opposed to given away."""
        return self.filter(type=Listing.TYPE_OFFER, kind__in=Listing.LEND_KINDS, lend=True)

    def of(self, holder):
        """What a person or a community offers and wishes for (its events' too)."""
        from communities.models import Community
        return self.filter(community=holder) if isinstance(holder, Community) else self.filter(owner=holder, community=None)


class Listing(RandomIdMixin, models.Model):
    """Everything someone offers or wishes for: things (material, tools, anything else),
    skills, knowledge and helping hands. A person's, or a community's (managed by its
    ambassador). A community's wish can belong to one of its events: then it is a
    need of the event, and is listed only while the event runs. A wish can also be what a
    tour still looks for (a need of the tour, managed by its organisers): it has neither
    owner nor community, so no person's or community's lists show it.

    With a quantity ("200 kg", "3 people") a wish can be covered in parts, and an offer
    given away in parts: each exchange (Match) says how much of it it takes or brings
    (matches.Contribution)."""

    TYPE_OFFER = "offer"
    TYPE_WISH = "wish"
    TYPE_CHOICES = [(TYPE_OFFER, _("Offer")), (TYPE_WISH, _("Wish"))]
    TYPE_ICONS = {TYPE_OFFER: "fa-gift", TYPE_WISH: "fa-heart"}
    TYPE_COLOURS = {TYPE_OFFER: "bg-primary", TYPE_WISH: "bg-yellow"}

    KIND_MATERIAL = "material"
    KIND_TOOL = "tool"
    # A cargo bike, a car, a trailer, a van: mostly lent rather than given away
    KIND_VEHICLE = "vehicle"
    # Seeds and plants to share, of a crop or a plant (the seed and plant vocabulary) and
    # a variety
    KIND_SEEDS_PLANTS = "seeds_plants"
    # Food to share: a harvest too big to eat, food saved from being thrown away (the food
    # vocabulary)
    KIND_FOOD = "food"
    # Children's things they grow out of: clothes and shoes (with a size), toys, sports
    # gear, cloth nappies (the children's vocabulary). Childcare is a skill.
    KIND_CHILDREN = "children"
    KIND_OTHER = "other"
    # Offered: a skill they share or teach. Wished for: a skill they want to learn by doing.
    KIND_SKILL = "skill"
    KIND_KNOWLEDGE = "knowledge"
    KIND_HANDS = "hands"
    KIND_CHOICES = [
        (KIND_MATERIAL, _("Material")),
        (KIND_TOOL, _("Tool")),
        (KIND_VEHICLE, _("Vehicle")),
        (KIND_SEEDS_PLANTS, _("Seeds & plants")),
        (KIND_FOOD, _("Food & harvest")),
        (KIND_CHILDREN, _("Children")),
        (KIND_OTHER, _("Other")),
        (KIND_SKILL, _("Skill")),
        (KIND_KNOWLEDGE, _("Knowledge")),
        (KIND_HANDS, _("Helping hands")),
    ]
    THING_KINDS = (KIND_MATERIAL, KIND_TOOL, KIND_VEHICLE, KIND_SEEDS_PLANTS, KIND_FOOD, KIND_CHILDREN, KIND_OTHER)
    # What can be lent instead of given away: tools, vehicles, children's things (skis for
    # a winter holiday) and other things
    LEND_KINDS = (KIND_TOOL, KIND_VEHICLE, KIND_CHILDREN, KIND_OTHER)
    # Counted in pieces, without a unit to choose ("3 ladders")
    PIECE_KINDS = (KIND_TOOL, KIND_VEHICLE, KIND_CHILDREN)
    # Their gift categories come from what they are, once it is recognized in their
    # vocabulary; "other" things keep a choice
    CATEGORY_KINDS = (KIND_MATERIAL, KIND_TOOL, KIND_VEHICLE, KIND_SEEDS_PLANTS, KIND_FOOD, KIND_CHILDREN)
    SKILL_KINDS = (KIND_SKILL, KIND_KNOWLEDGE, KIND_HANDS)
    # Given away once (in parts, with a quantity); skills, knowledge and helping hands
    # can be shared again and again
    USED_UP_KINDS = THING_KINDS
    # Wishes for knowledge or helping hands are met once someone comes; wanting to learn
    # a skill stays until its owner says otherwise
    NEED_KINDS = (KIND_KNOWLEDGE, KIND_HANDS)
    # What can also be shared from afar (from_afar): hands have to be there
    FROM_AFAR_KINDS = (KIND_SKILL, KIND_KNOWLEDGE)
    KIND_ICONS = {
        KIND_MATERIAL: "fa-cubes", KIND_TOOL: "fa-screwdriver-wrench", KIND_VEHICLE: "fa-van-shuttle", KIND_SEEDS_PLANTS: "fa-seedling", KIND_FOOD: "fa-apple-whole", KIND_CHILDREN: "fa-child", KIND_OTHER: "fa-gift",
        KIND_SKILL: "fa-graduation-cap", KIND_KNOWLEDGE: "fa-lightbulb", KIND_HANDS: "fa-handshake-angle",
    }
    # Pill colour: skills purple, seeds and plants green, food a lighter green, other things
    # in the primary colour
    KIND_COLOURS = {
        **{kind: "bg-purple" for kind in SKILL_KINDS}, KIND_SEEDS_PLANTS: "bg-green", KIND_FOOD: "bg-green-80",
    }
    # A pill colour as text (an icon on a light background) and on a map (tailwind.config.js)
    TEXT_COLOURS = {
        "bg-primary": "text-primary", "bg-purple": "text-purple", "bg-yellow": "text-yellow",
        "bg-green": "text-green", "bg-green-80": "text-green-80", "bg-yellow-60k": "text-yellow-60k",
    }
    HEX_COLOURS = {
        "bg-primary": "#da6137", "bg-purple": "#80143b", "bg-yellow": "#de7a08",
        "bg-green": "#4f5613", "bg-green-80": "#727842", "bg-yellow-60k": "#593103",
    }
    # Font Awesome code points for map markers: the kind, else a gift (offer) or heart (wish)
    KIND_GLYPHS = {
        KIND_MATERIAL: 0xF1B3, KIND_TOOL: 0xF7D9, KIND_VEHICLE: 0xF5B6, KIND_SEEDS_PLANTS: 0xF4D8, KIND_FOOD: 0xF5D1, KIND_CHILDREN: 0xF1AE, KIND_SKILL: 0xF19D, KIND_KNOWLEDGE: 0xF0EB, KIND_HANDS: 0xF4C4,
    }

    # The skill whose offers and wishes say which languages (Listing.languages)
    LANGUAGE_TEACHING = "language-teaching"

    LEVEL_BEGINNER = "beginner"
    LEVEL_INTERMEDIATE = "intermediate"
    LEVEL_ADVANCED = "advanced"
    LEVEL_EXPERT = "expert"
    LEVEL_CHOICES = [
        (LEVEL_BEGINNER, _("Beginner")),
        (LEVEL_INTERMEDIATE, _("Intermediate")),
        (LEVEL_ADVANCED, _("Advanced")),
        (LEVEL_EXPERT, _("Expert")),
    ]

    STATUS_OPEN = "open"
    STATUS_OFFERED = "offered"
    STATUS_PROMISED = "promised"
    STATUS_COVERED = "covered"

    random_id = models.CharField(
        _("Random Id"), max_length=8, primary_key=True, editable=False
    )
    type = models.CharField(
        _("Type"), choices=TYPE_CHOICES, max_length=5, default=TYPE_OFFER
    )
    kind = models.CharField(_("Kind"), max_length=20, choices=KIND_CHOICES, default=KIND_OTHER)
    # Set for a skill, and for knowledge or helping hands with a known skill (in any
    # language, see skills.models.get_or_create_skill): matched by it, not by the title
    skill = models.ForeignKey(
        "gifts.Skill", on_delete=models.CASCADE, null=True, blank=True, related_name="listings",
        verbose_name=_("Skill"),
    )
    title = models.CharField(_("Title"), max_length=255, blank=True)
    # What a thing is, recognized in its title in any language (things.recognize): matched
    # by it, and by broader or narrower things, instead of by the title's words
    thing = models.ForeignKey(
        Thing, on_delete=models.SET_NULL, null=True, blank=True, related_name="listings",
        verbose_name=_("Recognized as"),
    )
    description = models.TextField(_("Description"), blank=True)
    image = models.ImageField(_('image'), upload_to='gifts-images', null=True, blank=True)
    quantity = models.PositiveIntegerField(_("How many / how much?"), null=True, blank=True)
    unit = models.CharField(_("Unit"), max_length=10, choices=units.UNIT_CHOICES, blank=True)
    # Skills: the level they have (offer) or have so far (wish); a community's: the
    # level it looks for
    level = models.CharField(_("Level"), max_length=20, choices=LEVEL_CHOICES, blank=True)
    available = models.BooleanField(_("Available to teach / share"), default=True)
    # A tool or vehicle lent for some days that comes back (offer), or to borrow (wish);
    # requests for it say from when until when (matches.Loan)
    lend = models.BooleanField(_("To lend"), default=False)
    # A vehicle offered with its owner at the wheel: they take people (and gifts) along, on
    # tours above all, where it brings its seats (tours.vehicle_from_match). Neither given
    # away nor lent, so never used up. The rest as on a tour's vehicle (tours.Vehicle).
    with_driver = models.BooleanField(_("Ride along: I come with it"), default=False)
    seats = models.PositiveSmallIntegerField(_("Seats besides the driver"), null=True, blank=True)
    others_may_drive = models.BooleanField(_("Others may drive too"), default=False)
    needs_driver = models.BooleanField(_("I come along, but someone else has to drive"), default=False)
    # Language teaching: the languages taught (offer) or to learn (wish); matched when they
    # share one, or when the offer names none
    languages = ArrayField(models.CharField(max_length=12), verbose_name=_("Languages"), default=list, blank=True)
    # A skill or knowledge that can also be shared by video call or phone: matched however
    # far apart, when the other side says so too
    from_afar = models.BooleanField(_("Also from afar"), default=False)
    # Seeds: the variety ("Ochsenherz"), the year they were harvested (how well they still
    # germinate), and whether they are open-pollinated, so their seeds can be saved again
    variety = models.CharField(_("Variety"), max_length=100, blank=True)
    harvest_year = models.PositiveSmallIntegerField(_("Harvest year"), null=True, blank=True)
    open_pollinated = models.BooleanField(_("Open-pollinated"), default=False)
    # Seeds and plants: the form they are passed on in. The harvest year and whether they
    # are open-pollinated are only asked for seeds.
    PLANT_FORM_SEEDS = "seeds"
    PLANT_FORM_YOUNG_PLANT = "young_plant"
    PLANT_FORM_CUTTING = "cutting"
    PLANT_FORM_SCION = "scion"
    PLANT_FORM_ROOTSTOCK = "rootstock"
    PLANT_FORM_OFFSHOOT = "offshoot"
    PLANT_FORM_TUBER = "tuber"
    PLANT_FORM_CHOICES = [
        (PLANT_FORM_SEEDS, pgettext_lazy("plant form", "Seeds")),
        (PLANT_FORM_YOUNG_PLANT, _("Young plant")),
        (PLANT_FORM_CUTTING, _("Cutting")),
        (PLANT_FORM_SCION, _("Scion wood")),
        (PLANT_FORM_ROOTSTOCK, _("Rootstock")),
        (PLANT_FORM_OFFSHOOT, _("Offshoot or division")),
        (PLANT_FORM_TUBER, _("Tuber or bulb")),
    ]
    plant_form = models.CharField(_("Form"), max_length=20, choices=PLANT_FORM_CHOICES, blank=True)
    # Down to which USDA hardiness zone a perennial survives the winter: the zones go by
    # the coldest night of an average year, 10 °F (5.6 °C) each, zone 7 from 0 °F
    # (−17.8 °C). An offer says how hardy the plant is; a wish, the zone where it will grow.
    HARDINESS_ZONES = range(1, 12)
    hardiness_zone = models.PositiveSmallIntegerField(
        _("Hardy to"), null=True, blank=True,
        choices=[(zone, format_lazy(_("Zone {zone} (to {temperature} °C)"), zone=zone,
                                    temperature=f"{round((10 * zone - 102) * 5 / 9):d}".replace("-", "−")))
                 for zone in HARDINESS_ZONES],
    )
    # Food offered: the date on its label. It stays listed after it, as food is often
    # still good long after; the listing says so.
    best_before = models.DateField(_("Best before"), null=True, blank=True)
    # Children's clothes and shoes: the size, clothing by height in cm (50 to 176, in
    # steps of 6), shoes in EU sizes. The two don't overlap, so one field holds either;
    # which one a thing takes is set by SIZED_THINGS. An offer fits a wish of the same
    # size or one size smaller: children grow into it.
    CLOTHING_SIZES = tuple(range(50, 177, 6))
    SHOE_SIZES = tuple(range(16, 43))
    # Socks, ice skates and ski boots by shoe size, though socks are clothes
    SIZED_THINGS = {"socks": SHOE_SIZES, "ice-skates": SHOE_SIZES, "childrens-ski-boots": SHOE_SIZES, "childrens-clothes": CLOTHING_SIZES, "childrens-shoes": SHOE_SIZES}
    size = models.PositiveSmallIntegerField(
        _("Size"), null=True, blank=True,
        choices=[
            (_("Clothes (height in cm)"), [(size, str(size)) for size in CLOTHING_SIZES]),
            (_("Shoes (EU)"), [(size, str(size)) for size in SHOE_SIZES]),
        ],
    )
    # Seeds grow best in a climate like the one they were grown in: the climate zone of
    # their place (where the mother plant grew; for a wish, where they will grow), found
    # in a Köppen-Geiger map (gifts.climate). The zones put its classes in plain words:
    # what counts is the climate, not the latitude, so the highlands of the tropics (Cwb,
    # like Bogotá or Addis Ababa) are temperate like Central Europe (Cfb). KOPPEN lists the
    # classes in each zone; CLIMATE_FITS which zones' seeds fit which.
    CLIMATE_TROPICAL = "tropical"
    CLIMATE_SUBTROPICAL = "subtropical"
    CLIMATE_MEDITERRANEAN = "mediterranean"
    CLIMATE_ARID = "arid"
    CLIMATE_TEMPERATE = "temperate"
    CLIMATE_CONTINENTAL = "continental"
    CLIMATE_COLD = "cold"
    CLIMATE_ALPINE = "alpine"
    CLIMATE_CHOICES = [
        (CLIMATE_TROPICAL, _("Tropical: warm all year")),
        (CLIMATE_SUBTROPICAL, _("Subtropical: hot humid summers, mild winters")),
        (CLIMATE_MEDITERRANEAN, _("Mediterranean: dry hot summers, mild wet winters")),
        (CLIMATE_ARID, _("Dry: steppe or desert")),
        (CLIMATE_TEMPERATE, _("Temperate: mild summers, cool winters (also tropical highlands)")),
        (CLIMATE_CONTINENTAL, _("Continental: warm summers, cold winters")),
        (CLIMATE_COLD, _("Cool: short summers, long cold winters")),
        (CLIMATE_ALPINE, _("Alpine: high mountains, very short season")),
    ]
    KOPPEN = {
        CLIMATE_TROPICAL: ("Af", "Am", "Aw", "As"),
        CLIMATE_SUBTROPICAL: ("Cfa", "Cwa"),
        CLIMATE_MEDITERRANEAN: ("Csa", "Csb", "Csc"),
        CLIMATE_ARID: ("BWh", "BWk", "BSh", "BSk"),
        CLIMATE_TEMPERATE: ("Cfb", "Cfc", "Cwb", "Cwc"),
        CLIMATE_CONTINENTAL: ("Dfa", "Dfb", "Dwa", "Dwb", "Dsa", "Dsb"),
        CLIMATE_COLD: ("Dfc", "Dfd", "Dwc", "Dwd", "Dsc", "Dsd"),
        CLIMATE_ALPINE: ("ET", "EF"),
    }
    # Neighbouring zones: seeds from one often do well in the other
    CLIMATE_FITS = {
        CLIMATE_TROPICAL: {CLIMATE_TROPICAL, CLIMATE_SUBTROPICAL},
        CLIMATE_SUBTROPICAL: {CLIMATE_SUBTROPICAL, CLIMATE_TROPICAL, CLIMATE_MEDITERRANEAN},
        CLIMATE_MEDITERRANEAN: {CLIMATE_MEDITERRANEAN, CLIMATE_SUBTROPICAL, CLIMATE_ARID},
        CLIMATE_ARID: {CLIMATE_ARID, CLIMATE_MEDITERRANEAN},
        CLIMATE_TEMPERATE: {CLIMATE_TEMPERATE, CLIMATE_CONTINENTAL},
        CLIMATE_CONTINENTAL: {CLIMATE_CONTINENTAL, CLIMATE_TEMPERATE, CLIMATE_COLD},
        CLIMATE_COLD: {CLIMATE_COLD, CLIMATE_CONTINENTAL, CLIMATE_ALPINE},
        CLIMATE_ALPINE: {CLIMATE_ALPINE, CLIMATE_COLD},
    }
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    # A person's listing. A community's has no owner: its ambassador manages it.
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="listings",
        verbose_name=_("Owner"),
        null=True, blank=True,
    )
    community = models.ForeignKey(
        "communities.Community", on_delete=models.CASCADE, null=True, blank=True, related_name="listings",
        verbose_name=_("Community"),
    )
    # A community's need (or what you can learn) in one of its events
    event = models.ForeignKey(
        "events.Event", on_delete=models.CASCADE, null=True, blank=True, related_name="listings",
        verbose_name=_("Event"),
    )
    categories = models.ManyToManyField(
        ListingCategory, related_name="listings", verbose_name=_("Categories"), blank=True
    )
    location_name = models.CharField(
        _("Location"), null=True, blank=True, max_length=255
    )
    # Its own place, if it isn't where its person or community is
    location = models.PointField(
        _("Geo Location"), null=True, blank=True, geography=True
    )
    # Something found out there (a fruit tree, wood in the forest), offers of things only: nobody
    # needs to ask for it, everybody may edit and delete it, and its place is exact
    public_good = models.BooleanField(
        _("Public good"), default=False,
        help_text=_("For things found out there, like a fruit tree or wood in the forest. Doesn't need to be requested and accepted. Everybody can edit and delete it."),
    )
    # Its own place exactly for everyone. Otherwise others see only roughly where it is
    # (users.places).
    location_public = models.BooleanField(
        _("Show this place exactly — nobody lives here"), default=False,
        help_text=_("Otherwise others see only roughly where it is until a match is accepted."),
    )
    # Marked as covered (a wish) or given away (an offer) by its owner, however it was
    covered_at = models.DateTimeField(_("Covered"), null=True, blank=True)
    # What a tour still looks for: a van, a second carpenter (only wishes)
    tour = models.ForeignKey(
        "tours.Tour", on_delete=models.CASCADE, null=True, blank=True, related_name="listings",
        verbose_name=_("Tour"),
    )
    # Order among an event's or a tour's needs
    order = models.PositiveSmallIntegerField(default=0)
    matches = GenericRelation("matches.Match")

    objects = ListingQuerySet.as_manager()

    class Meta:
        verbose_name = _("Listing")
        verbose_name_plural = _("Listings")
        ordering = ["-created_at"]
        constraints = [
            # A person or community has a skill (or wants it) once; events list theirs apart
            models.UniqueConstraint(
                fields=["owner", "type", "skill"], name="one_skill_listing_per_person",
                condition=Q(kind="skill", community=None),
            ),
            models.UniqueConstraint(
                fields=["community", "type", "skill"], name="one_skill_listing_per_community",
                condition=Q(kind="skill", event=None, community__isnull=False),
            ),
        ]

    def __str__(self):
        return self.display_title

    def save(self, *args, **kwargs):
        if self.tour_id:
            self.owner, self.community_id, self.event_id = None, None, None
        if self.event_id:
            self.community_id = self.event.community_id
        if self.community_id:
            self.owner = None
        if self.skill_id and not self.title:
            self.title = self.skill.name
        if self.kind in self.THING_KINDS:
            from .things import recognize
            # A seed's variety names its crop type too ("Tomate" + "Ochsenherz")
            self.thing_id = recognize(f"{self.title} {self.variety}" if self.variety else self.title, self.kind)
        else:
            self.thing_id = None
        super().save(*args, **kwargs)

    def get_absolute_url(self) -> str:
        return reverse("gifts:detail", kwargs={"pk": self.pk})

    def get_edit_url(self):
        return reverse("gifts:edit", kwargs={"pk": self.pk})

    # ── What it is ──────────────────────────────────────────────────
    @property
    def is_offer(self):
        return self.type == self.TYPE_OFFER

    @property
    def is_wish(self):
        return self.type == self.TYPE_WISH

    @property
    def is_skill(self):
        """Skills, knowledge and helping hands, as opposed to things."""
        return self.kind in self.SKILL_KINDS

    @property
    def is_thing(self):
        return self.kind in self.THING_KINDS

    @property
    def display_title(self):
        """The skill's name in the reader's language, else the title, with a seed's variety."""
        if self.skill_id:
            return self.skill.get_name()
        return f"{self.title} ‘{self.variety}’" if self.variety else self.title

    def language_names(self):
        """The languages it teaches or wants to learn, by name in the current language."""
        from communities.models import language_name
        return [name for name in map(language_name, self.languages) if name]

    @property
    def kind_icon(self):
        return self.KIND_ICONS.get(self.kind, "fa-gift")

    @property
    def kind_label(self):
        """The kind in words, by which side it is on: "Skill" offered, "Learn a skill" wished;
        "Tool to lend", "Vehicle to borrow", "To lend"."""
        if self.with_driver:
            return _("Vehicle with driver")
        if self.lend and self.kind == self.KIND_TOOL:
            return _("Tool to lend") if self.is_offer else _("Tool to borrow")
        if self.lend and self.kind == self.KIND_VEHICLE:
            return _("Vehicle to lend") if self.is_offer else _("Vehicle to borrow")
        if self.lend:
            return _("To lend") if self.is_offer else _("To borrow")
        if self.kind == self.KIND_SKILL and self.is_wish:
            return _("Learn a skill") if self.owner_id else _("Skill")
        return self.get_kind_display()

    @property
    def colour(self):
        return self.KIND_COLOURS.get(self.kind, "bg-primary")

    @property
    def text_colour(self):
        return self.TEXT_COLOURS[self.colour]

    @property
    def marker_colour(self):
        """Its map marker's and its card badge's colour: an event's need dark yellow, skills,
        seeds and plants and food by their kind, else an offer in the primary colour, a wish yellow."""
        if self.event_id and self.is_wish:
            return "bg-yellow-60k"
        return self.KIND_COLOURS.get(self.kind) or self.TYPE_COLOURS[self.type]

    @property
    def marker_hex(self):
        return self.HEX_COLOURS[self.marker_colour]

    @property
    def marker_glyph(self):
        return self.KIND_GLYPHS.get(self.kind) or (0xF004 if self.is_wish else 0xF06B)

    @property
    def amount(self):
        """"200 kg", "3 pieces", "" if no quantity is given."""
        return units.format_amount(self.quantity, self.unit)

    def format_amount(self, quantity):
        return units.format_amount(quantity, self.unit)

    # ── Whose it is ─────────────────────────────────────────────────
    @property
    def holder(self):
        """The person, community or tour it belongs to."""
        if self.tour_id:
            return self.tour
        return self.community if self.community_id else self.owner

    @property
    def manager(self):
        """The person who answers for it: its owner, the community's ambassador, or the
        tour's organiser (matches are addressed to them)."""
        if self.tour_id:
            return self.tour.organiser
        return self.community.ambassador if self.community_id else self.owner

    def can_edit(self, user):
        """Its manager (and staff), and for a public good every member; a community's
        offers and wishes also every member of the community."""
        if not user.is_authenticated:
            return False
        if self.public_good or self.is_managed_by(user):
            return True
        return bool(self.community_id) and self.community.is_member(user)

    def is_managed_by(self, user):
        if self.tour_id:
            # Every organiser of the tour
            return self.tour.can_edit(user)
        return user.is_authenticated and (user.is_staff or user == self.manager)

    @property
    def place(self):
        """(name, point) of where it is: its own place, else its person's or community's."""
        if self.location:
            return self.location_name, self.location
        if self.tour_id:
            # Where the tour starts, as everyone sees it (matching uses its whole route);
            # a tour idea without stops: where its organiser lives (only roughly for
            # others, place_is_public)
            name, point = self.tour.public_start()
            organiser = self.tour.organiser
            if point is None and organiser is not None:
                return organiser.location_name, organiser.location
            return name, point
        holder = self.holder
        if holder is None:
            return "", None
        return holder.location_name, holder.location

    @property
    def point(self):
        return self.place[1]

    # ── Where it is, and who may know (users.places) ────────────────
    @property
    def place_seed(self):
        if self.tour_id:
            return self.tour.place_seed if self.tour.start is not None else self.tour.organiser_id
        return self.community.place_seed if self.community_id else self.owner_id

    @property
    def place_is_public(self):
        if self.location:
            return self.location_public or self.public_good
        if self.tour_id:
            # A tour's start is a place everyone may see already; its organiser's isn't
            return self.tour.start is not None
        return self.community_id is not None and self.community.location_public

    @property
    def public_place(self):
        """(name, point) as everyone sees it: only roughly, unless it's public."""
        name, point = self.place
        if self.place_is_public:
            return name, point
        return town(name), approximate(point, self.place_seed)

    def place_for(self, user):
        """(name, point) as `user` sees it: exactly if they look after it, or it's their
        community's and they may know where that is."""
        if self.can_edit(user) or self.community_id and not self.location and self.community.shows_place_to(user):
            return self.place
        return self.public_place

    @property
    def latitude(self):
        """Its latitude in degrees (north positive), if it has a place."""
        point = self.point
        return None if point is None else point.y

    @property
    def latitude_display(self):
        """"51° N", "33° S"."""
        latitude = self.latitude
        if latitude is None:
            return ""
        return f"{int(abs(latitude) + 0.5)}° {'N' if latitude >= 0 else 'S'}"

    @property
    def koppen(self):
        """The Köppen-Geiger class of a seed's place ("Cfb"), "" if unknown."""
        if self.kind != self.KIND_SEEDS_PLANTS or self.point is None:
            return ""
        from .climate import koppen_at
        return koppen_at(self.point.y, self.point.x)

    @property
    def climate(self):
        """The climate zone of a seed's place (CLIMATE_CHOICES), "" if unknown."""
        return self.climate_for_koppen(self.koppen)

    def get_climate_display(self):
        return dict(self.CLIMATE_CHOICES).get(self.climate, "")

    @property
    def climate_name(self):
        """"Temperate", without the description."""
        return self.get_climate_display().split(":")[0]

    @staticmethod
    def thing_categories(thing, kind):
        """The gift categories of a seed, food or a vehicle, set from what it is rather
        than chosen: its thing's ("Health & Body care" for medicinal herbs, "Clothing &
        Textiles" for dye plants), for seeds always "Seeds & Plants", for food "Food &
        Preserves", for children's things "Children & Toys"."""
        slugs = {thing.category.slug} if thing is not None and thing.category_id else set()
        if kind == Listing.KIND_SEEDS_PLANTS:
            slugs.add("seeds-plants")
        if kind == Listing.KIND_FOOD:
            slugs.add("food-preserves")
        if kind == Listing.KIND_CHILDREN:
            slugs.add("children-toys")
        return list(ListingCategory.objects.filter(slug__in=slugs))

    @staticmethod
    def climate_for_koppen(code):
        """The climate zone of a Köppen-Geiger class ("Cfb" is temperate), or ""."""
        return next((zone for zone, codes in Listing.KOPPEN.items() if code in codes), "")

    @staticmethod
    def hardy_enough(plant_zone, place_zone):
        """Whether a plant hardy to plant_zone survives the winter in place_zone; unknown
        zones always do."""
        return not (plant_zone and place_zone) or plant_zone <= place_zone

    @staticmethod
    def climates_fit(a, b):
        """Whether seeds from climate zone a fit zone b; unknown zones always fit."""
        return not (a and b) or b in Listing.CLIMATE_FITS.get(a, {a})

    @staticmethod
    def sizes_for(thing):
        """The sizes a thing comes in (CLOTHING_SIZES, SHOE_SIZES), by it or a broader
        thing, or None."""
        seen = set()
        while thing is not None and thing.pk not in seen:
            if thing.slug in Listing.SIZED_THINGS:
                return Listing.SIZED_THINGS[thing.slug]
            seen.add(thing.pk)
            thing = thing.parent
        return None

    @staticmethod
    def sizes_fit(offer_size, wish_size):
        """Whether an offered size fits a wished-for one: the same or one bigger, to grow
        into; unknown sizes always fit, clothes never fit shoes."""
        if not (offer_size and wish_size):
            return True
        for sizes in Listing.SIZED_THINGS.values():
            if offer_size in sizes and wish_size in sizes:
                return sizes.index(offer_size) - sizes.index(wish_size) in (0, 1)
        return False

    @property
    def size_label(self):
        """"Size 104" for clothes, "Shoe size 28" for shoes, or ""."""
        if self.size in self.SHOE_SIZES:
            return _("Shoe size %(size)s") % {"size": self.size}
        return _("Size %(size)s") % {"size": self.size} if self.size else ""

    @property
    def past_best_before(self):
        """Whether food is past the date on its label (often still good)."""
        return self.best_before is not None and self.best_before < timezone.localdate()

    @property
    def seed_age(self):
        """How many years ago the seeds were harvested, if known."""
        return timezone.localdate().year - self.harvest_year if self.harvest_year else None

    @property
    def country(self):
        if self.tour_id:
            return self.countries[0] if self.countries else ""
        holder = self.holder
        return str(holder.country or "") if holder is not None else ""

    @property
    def countries(self):
        """The country codes it is in: a tour's need, all the tour goes through."""
        if self.tour_id:
            return [country.code for country in self.tour.countries]
        return [self.country] if self.country else []

    @property
    def holder_name(self):
        holder = self.holder
        if holder is None:
            return ""
        if self.tour_id:
            return holder.title
        return getattr(holder, "name", "") or getattr(holder, "username", "") or ""

    # ── How far it is covered ───────────────────────────────────────
    def _contributions_by_status(self):
        """(accepted, waiting) contributions to it, each with its match."""
        from gift_economy.matches.models import Match
        contributions = list(self.contributions.all())
        accepted = [c for c in contributions if c.match.status == Match.STATUS_ACCEPTED]
        waiting = [c for c in contributions if c.match.status in (Match.STATUS_PENDING, Match.STATUS_COUNTER)]
        return accepted, waiting

    @staticmethod
    def _sum(contributions):
        return sum(c.quantity for c in contributions if c.quantity)

    @property
    def can_run_out(self):
        """Whether exchanges use it up: things, and wishes for knowledge or helping hands.
        A skill can be shared again and again, and someone can keep learning one, a
        tool to lend comes back, and a vehicle with its driver stays theirs."""
        if self.lends_out or self.with_driver:
            return False
        return self.kind in self.USED_UP_KINDS or (self.is_wish and self.kind in self.NEED_KINDS)

    @property
    def promised_quantity(self):
        return self._sum(self._contributions_by_status()[0])

    @property
    def offered_quantity(self):
        return self._sum(self._contributions_by_status()[1])

    @property
    def remaining(self):
        """How much is still left (an offer) or missing (a wish), if it has a quantity."""
        if self.quantity is None:
            return None
        return max(self.quantity - self.promised_quantity, 0)

    @property
    def status(self):
        """covered (marked by its owner) > promised (accepted exchanges take or bring all
        of it) > offered (an exchange waits for an answer, or accepted ones cover only a
        part) > open.

        With a quantity, accepted exchanges cover it once they add up to it; one that
        doesn't say how much covers it on its own. What can't run out (a skill) stays
        open, however often it is shared."""
        if self.covered_at:
            return self.STATUS_COVERED
        if self.lends_out or self.with_driver:
            # It comes back after each loan (when it is lent shows in its calendar), or
            # its driver takes it on tour after tour
            return self.STATUS_OPEN
        accepted, waiting = self._contributions_by_status()
        if self.can_run_out and accepted and (
            self.quantity is None
            or any(c.quantity is None for c in accepted)
            or self._sum(accepted) >= self.quantity
        ):
            return self.STATUS_PROMISED
        if waiting or accepted:
            return self.STATUS_OFFERED
        return self.STATUS_OPEN

    @property
    def is_done(self):
        return self.status in (self.STATUS_COVERED, self.STATUS_PROMISED)

    @property
    def is_current(self):
        """Still listed: not done, its event (if any) still runs, and its tour (if any)
        is published, listed and not over."""
        if self.tour_id and not (self.tour.is_current and self.tour.is_published and self.tour.listed):
            return False
        return not self.is_done and (self.event_id is None or self.event.is_current)

    @property
    def progress(self):
        """"120 of 200 kg promised" while accepted exchanges cover a part of a quantity."""
        if self.quantity is None or self.is_done:
            return ""
        promised = self.promised_quantity
        if not promised:
            return ""
        return _("%(promised)s of %(amount)s promised") % {
            "promised": promised, "amount": self.format_amount(self.quantity),
        }

    @property
    def promises(self):
        """The accepted contributions, each with its match (and so the person) and how much."""
        return self._contributions_by_status()[0]

    def promised_by(self):
        return [c.match.from_user for c in self.promises]

    # ── Lending ─────────────────────────────────────────────────────
    @property
    def lends_out(self):
        """A tool or vehicle to lend, as opposed to one given away (or wished to borrow)."""
        return self.lend and self.is_offer

    def loans(self, statuses=None):
        """The loans of a thing to lend (matches.Loan), each with its match, by start."""
        from gift_economy.matches.models import Loan, Match
        statuses = statuses or (Match.STATUS_ACCEPTED,)
        return Loan.objects.filter(
            match__contributions__listing=self, match__status__in=statuses,
        ).select_related("match__from_user").distinct().order_by("starts_at")

    def upcoming_loans(self):
        """The agreed loans that haven't ended yet, for who wants to borrow it too."""
        return self.loans().filter(ends_at__gt=timezone.now())

    def lent_now(self, moment=None):
        """The loan that brings it back last if all of it is lent right now, else None."""
        moment = moment or timezone.now()
        current = [loan for loan in self.loans() if loan.starts_at <= moment < loan.ends_at]
        if len(current) < (self.quantity or 1):
            return None
        return max(current, key=lambda loan: loan.ends_at)

    def is_free(self, starts_at, ends_at, exclude_match=None):
        """Whether it can be lent from starts_at until ends_at: fewer agreed loans overlap
        than there are of it (a quantity of 3 ladders lends 3 at once)."""
        overlapping = self.loans().filter(starts_at__lt=ends_at, ends_at__gt=starts_at)
        if exclude_match is not None:
            overlapping = overlapping.exclude(match=exclude_match)
        return overlapping.count() < (self.quantity or 1)

    # ── matches.Match target protocol ───────────────────────────────
    def get_match_owner(self):
        return self.manager

    def get_match_display_name(self):
        return self.display_title

    def get_match_location(self):
        holder = self.holder
        if holder is None:
            return "", None, None
        if self.tour_id:
            # Where the tour starts, as everyone may see it
            name, point = self.place
            return holder.title, name, point
        name, point = self.place
        if self.community_id:
            return holder.name, name, point
        return f"{holder.name or holder.email}'s place", name, point

    def get_match_icon(self):
        return self.kind_icon

    def get_match_verb(self, own=True):
        """What the one who asks does, said to whom it belongs (own) or to anyone else."""
        if own:
            if self.is_wish:
                return _("offered to help with your wish") if self.is_skill else _("wants to fulfill your wish")
            return _("is interested in your skill") if self.is_skill else _("is interested in your offer")
        if self.is_wish:
            return _("offered to help with the wish") if self.is_skill else _("wants to fulfill the wish")
        return _("is interested in the skill") if self.is_skill else _("is interested in the offer")

    def get_match_request_text(self):
        if self.is_wish:
            if self.is_skill:
                return _("%(actor)s offered to help with: %(title)s")
            return _("%(actor)s wants to fulfill your wish: %(title)s")
        if self.is_skill:
            return _("%(actor)s is interested in your skill: %(title)s")
        return _("%(actor)s is interested in your offer: %(title)s")

    # ── references protocol ─────────────────────────────────────────
    def get_skill_holder(self):
        """Who a skill offer's references (and skills tagged on them) belong to."""
        return self.holder if self.skill_id and self.is_offer else None


# ── Skills of a person or community ─────────────────────────────────

def _holder_fields(holder):
    from communities.models import Community
    return {"community": holder} if isinstance(holder, Community) else {"owner": holder, "community": None}


def skill_offers(holder):
    """The skills a person or community offers (its events' ones too)."""
    return Listing.objects.of(holder).filter(type=Listing.TYPE_OFFER, kind=Listing.KIND_SKILL)


def add_skill_offer(holder, skill):
    """The holder's offer of the skill, created if needed."""
    return Listing.objects.get_or_create(
        type=Listing.TYPE_OFFER, kind=Listing.KIND_SKILL, skill=skill, event=None, **_holder_fields(holder),
    )[0]


def wish_kind_for(holder):
    """A person wants to learn a skill; a community or a tour looks for people with it."""
    from django.contrib.auth import get_user_model
    return Listing.KIND_SKILL if isinstance(holder, get_user_model()) else Listing.KIND_HANDS


def sync_skill_listings(holder, type, names):
    """Make the holder's skills (type offer) or skill wishes (type wish) outside events
    the ones named, in any language, keeping the ones that stay. Removing and re-adding
    them all on every save would make them look new each time (and be matched and
    announced again)."""
    from gift_economy.gifts.skills.models import get_or_create_skill
    kind = Listing.KIND_SKILL if type == Listing.TYPE_OFFER else wish_kind_for(holder)
    fields = {"type": type, "kind": kind, "event": None, **_holder_fields(holder)}
    wanted = {get_or_create_skill(name)[0].pk for name in names}
    listings = Listing.objects.filter(**fields).exclude(skill=None)
    listings.exclude(skill_id__in=wanted).delete()
    for skill_id in wanted - set(listings.values_list("skill_id", flat=True)):
        Listing.objects.create(skill_id=skill_id, **fields)
