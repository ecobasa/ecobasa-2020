"""The matching: when an offer or a wish (gifts.Listing) is saved, find what fits it
nearby and suggest the pair to both sides.

What fits, an offer and a wish:
- with a skill (a skill, or knowledge or helping hands with a known skill): the same
  skill, in any language;
- things recognized as a known thing (gifts.Thing, in any language): the same thing, or
  a broader or narrower one ("Leiter" ~ "Stepladder", "Saw" ~ "Jigsaw"), but not siblings
  (firewood and timber); seeds only from the same or a neighbouring climate zone, found
  from both places (Listing.climate, Listing.CLIMATE_FITS); children's clothes and shoes
  only in the same size or one bigger offered (Listing.sizes_fit);
- else, things (or knowledge or helping hands named in words) with a similar
  title ("Clay" ~ "Clay from our pond", "Scythe" ~ "Two old scythes"). A material doesn't
  fit a tool; "other" fits any thing. Not by gift category alone: firewood and a chimney
  pipe can both be for building, but neither helps with the other.

Where each side looks, by their owner's settings (reaches()):
- with a place: within their distance (User.match_radius); a tour's need has its route
  as its place, so it is measured from the route's nearest point, and the organiser's
  distance is how wide the tour looks around it;
- with only a country: in that country;
- with neither: anywhere, as with "search worldwide" (User.match_global);
- a skill or knowledge both sides can also share from afar (Listing.from_afar): anywhere.
Nothing is suggested between things of the same person (or community), for skills that
aren't available, or for what is covered, given away or part of a event that is over."""

import math
from dataclasses import dataclass

from django.contrib.contenttypes.models import ContentType
from django.contrib.gis.measure import D
from django.db.models import Q

from gift_economy.gifts import things
from gift_economy.gifts.models import Listing

from .models import Suggestion

# Upper bound for anyone's distance; candidates with a place are looked up within it, then
# each side's own settings decide
MAX_RADIUS_KM = 2000

# The places a listing can have: its own, its person's, its community's, its tour's route
PLACES = ("location", "owner__location", "community__location", "tour__route")
WORLDWIDE = ("owner__match_global", "community__ambassador__match_global", "tour__organiser__match_global")


@dataclass
class Side:
    """One matchable listing, seen generically."""

    obj: object
    owner: object  # the person who answers for it
    point: object  # None if there is no place, only maybe a country
    country: str
    want: bool
    # A tour's need: its route (a line through the places everyone may see), and all the
    # countries it goes through
    route: object = None
    countries: tuple = ()
    skill_id: int | None = None
    title: str = ""
    kind: str = ""
    thing_id: int | None = None
    climate: str = ""
    size: int | None = None
    from_afar: bool = False
    # Language teaching: the languages taught or to be learnt
    languages: tuple = ()

    @property
    def is_thing(self):
        return self.kind in Listing.THING_KINDS

    @property
    def all_countries(self):
        return set(self.countries) or ({self.country} if self.country else set())


def side_of(listing):
    """The Side for a listing, or None if it can't be matched (no one answers for it,
    it is done or its event over, a skill that isn't available)."""
    if not isinstance(listing, Listing):
        return None
    owner = listing.manager
    if owner is None or not listing.is_current or (listing.is_offer and listing.skill_id and not listing.available):
        return None
    route = listing.tour.route if listing.tour_id else None
    return Side(listing, owner, listing.point, listing.country, want=listing.is_wish,
                route=route, countries=tuple(listing.countries) if listing.tour_id else (),
                skill_id=listing.skill_id, title=listing.display_title if not listing.skill_id else "", kind=listing.kind,
                thing_id=listing.thing_id, climate=listing.climate, size=listing.size,
                from_afar=listing.from_afar and listing.kind in Listing.FROM_AFAR_KINDS, languages=tuple(listing.languages))


def reaches(recipient, other, km):
    """Whether `recipient` side's owner hears about `other`: anywhere if they search
    worldwide, both can share it from afar or they have neither place nor country, in their
    country if they have only that, else within their distance (unknown if `other` has no
    place)."""
    owner = recipient.owner
    if owner.match_global or recipient.from_afar and other.from_afar:
        return True
    if recipient.point is not None:
        return km is not None and km <= (owner.match_radius or 0)
    if recipient.all_countries:
        return bool(recipient.all_countries & other.all_countries)
    return True


def candidates(side):
    """The listings on the other side that could fit `side`: nearby (roughly), without a
    place (they may look anywhere or in a country), or anywhere if one of the owners
    searches worldwide or both can share it from afar. reaches() then decides for each
    side."""
    others = Listing.objects.current().filter(type=Listing.TYPE_OFFER if side.want else Listing.TYPE_WISH)
    if side.skill_id:
        others = others.filter(skill_id=side.skill_id)
    elif side.is_thing:
        others = others.filter(skill=None, kind__in=Listing.THING_KINDS)
    else:
        others = others.filter(skill=None, kind=side.kind)
    if side.point is not None and not side.owner.match_global:
        near = Q(**{name: None for name in PLACES})
        where = side.route if side.route is not None else side.point
        for name in PLACES:
            near |= Q(**{f"{name}__dwithin": (where, D(km=MAX_RADIUS_KM))})
        for path in WORLDWIDE:
            near |= Q(**{path: True})
        if side.from_afar:
            near |= Q(from_afar=True, kind__in=Listing.FROM_AFAR_KINDS)
        others = others.filter(near)
    return others.select_related("owner", "community__ambassador", "event__community", "tour__organiser", "skill").prefetch_related(
        "contributions__match",
    )


def _words(text):
    # Short words ("old", "two", "for") say nothing about what a thing is
    return {word for word in text.casefold().replace(",", " ").split() if len(word) >= 4}


def _same_word(a, b):
    """"scythe" and "scythes", "brick" and "bricks": one starts with the other."""
    return a.startswith(b) or b.startswith(a)


def fit(a, b):
    """Why a and b fit, as a Suggestion reason, or None."""
    if a.want == b.want or bool(a.skill_id) != bool(b.skill_id):
        return None
    if a.skill_id:
        if a.skill_id != b.skill_id:
            return None
        # Language teaching: a language both name, unless one of them names none
        if a.languages and b.languages and not set(a.languages) & set(b.languages):
            return None
        return Suggestion.REASON_SKILL
    if a.is_thing != b.is_thing:
        return None
    if a.is_thing:
        # "Other" fits any thing; a material doesn't fit a tool
        if Listing.KIND_OTHER not in (a.kind, b.kind) and a.kind != b.kind:
            return None
    elif a.kind != b.kind:
        return None
    if not seed_climate_fits(a, b):
        return None
    offer, wish = (b, a) if a.want else (a, b)
    if not Listing.sizes_fit(offer.size, wish.size):
        return None
    if a.thing_id and b.thing_id:
        # Both known: what they are decides, not how they're called
        return Suggestion.REASON_THING if things.related(a.thing_id, b.thing_id) else None
    if any(_same_word(x, y) for x in _words(a.title) for y in _words(b.title)):
        return Suggestion.REASON_WORDS
    return None


def seed_climate_fits(a, b):
    """Seeds fit where they will grow: in the same or a neighbouring climate zone, if both
    places are known. It is the climate that counts, not the latitude: a tropical highland
    is temperate. Anything else always fits."""
    if Listing.KIND_SEEDS_PLANTS not in (a.kind, b.kind):
        return True
    return Listing.climates_fit(a.climate, b.climate)


def distance_km(p, q):
    """Great-circle distance between two lon/lat points."""
    lon1, lat1, lon2, lat2 = map(math.radians, (p.x, p.y, q.x, q.y))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(h))


def km_to_route(point, route):
    """About how far a point is from the nearest point of a route: the nearest point is
    found on the flat lon/lat line, then measured on the globe. Close enough for "within
    50 km of the route"."""
    nearest = route.interpolate(route.project(point))
    return distance_km(point, nearest)


def side_km(a, b):
    """How far apart two sides are, a tour's need by its route; None if unknown."""
    if a.point is None or b.point is None:
        return None
    if a.route is not None:
        return km_to_route(b.point, a.route)
    if b.route is not None:
        return km_to_route(a.point, b.route)
    return distance_km(a.point, b.point)


def _suggest(recipient_side, other_side, reason, km):
    """Create the suggestion for recipient_side's owner, if new and where they look.
    Returns it if it was created."""
    recipient = recipient_side.owner
    if not reaches(recipient_side, other_side, km):
        return None
    suggestion, created = Suggestion.objects.get_or_create(
        user=recipient,
        own_type=ContentType.objects.get_for_model(recipient_side.obj), own_id=str(recipient_side.obj.pk),
        other_type=ContentType.objects.get_for_model(other_side.obj), other_id=str(other_side.obj.pk),
        defaults={
            "other_user": other_side.owner, "reason": reason, "distance_km": None if km is None else round(km),
            "kind": Suggestion.KIND_GIFT if recipient_side.is_thing else Suggestion.KIND_SKILLS,
        },
    )
    return suggestion if created else None


def match(obj, notify=True):
    """Find what fits `obj` and suggest each pair to both sides. Returns the new
    suggestions; with notify, their recipients get a notification right away."""
    side = side_of(obj)
    if side is None:
        return []
    created = []
    for other in candidates(side):
        other_side = side_of(other)
        if other_side is None or other_side.owner == side.owner:
            continue
        reason = fit(side, other_side)
        if reason is None:
            continue
        km = side_km(side, other_side)
        for recipient_side, shown in ((side, other_side), (other_side, side)):
            suggestion = _suggest(recipient_side, shown, reason, km)
            if suggestion:
                created.append(suggestion)
    if notify:
        from .emails import notify_new_suggestions
        notify_new_suggestions({s.user for s in created})
    return created


def forget(obj):
    """Remove the suggestions of or for something that was deleted."""
    content_type = ContentType.objects.get_for_model(obj)
    Suggestion.objects.filter(
        Q(own_type=content_type, own_id=str(obj.pk)) | Q(other_type=content_type, other_id=str(obj.pk))
    ).delete()


def match_everything(notify=False):
    """Match all existing things, e.g. after deploying the matching. Returns how many
    suggestions were created."""
    count = 0
    for listing in Listing.objects.current().iterator():
        count += len(match(listing, notify=notify))
    return count

