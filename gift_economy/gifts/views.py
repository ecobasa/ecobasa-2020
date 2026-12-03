import json
import re
import urllib.request
import urllib.parse
from collections import Counter

from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import PermissionDenied
from django.shortcuts import render, get_object_or_404, redirect, reverse
from django.db.models import Count, Q
from django.core.paginator import Paginator
from django.contrib import messages
from django.http import JsonResponse
from django.utils.translation import gettext_lazy as _
from django.contrib.auth.decorators import login_required
from django.contrib.gis.geos import Polygon
from django.views.decorators.http import require_GET
from django.core.cache import cache

from .forms import ListingForm
from .filters import ListingFilter
from .models import Listing, public_spot
from communities.models import Community, with_member_communities
from events import kinds
from events.models import Event
from gift_economy.references.models import Reference
from users.models import User
from users.places import approximate, town
from gift_economy.gifts.skills.models import Skill, skill_name_q
from gift_economy.matches.forms import MatchForm
from gift_economy.matches.models import Contribution, Loan, Match, Suggestion
from gift_economy.matches.emails import notify_match_created
from dashboard_lists import Choice, paginate, query_url


def search(request):
    """Show all listings with filter ability"""
    f = ListingFilter(request.GET, queryset=Listing.objects.none(), request=request)
    return render(request, "gifts/search.html", {"f": f, "countries": _countries()})


def _countries():
    """The countries with gifts, by name: (code, name). A community's gifts are in its
    country, a person's in theirs, a tour's needs in all it goes through."""
    from django_countries import countries

    listings = Listing.objects.open()
    codes = set(listings.exclude(community=None).values_list("community__country", flat=True))
    codes |= set(listings.filter(community=None, tour=None).values_list("owner__country", flat=True))
    for stored in listings.exclude(tour=None).values_list("tour__countries", flat=True):
        # Stored as "DE,NL,FR"
        codes.update((stored or "").split(","))
    return sorted(((code, countries.name(code)) for code in codes if code and countries.name(code)), key=lambda pair: pair[1])


def detail(request, pk):
    """An offer or a wish of any kind, with the request form. A event's need is helped
    with through the event's offer form; a community's wish for a skill through its
    volunteer form. A tour's need with the request form too (someone gives or lends it)
    and with joining the tour (someone comes along and covers it)."""
    listing = get_object_or_404(
        Listing.objects.select_related("owner", "community__ambassador", "event", "skill", "thing")
        .prefetch_related("categories", "contributions__match__from_user"),
        pk=pk,
    )
    can_edit = listing.can_edit(request.user)
    is_owner = listing.is_managed_by(request.user)
    context = {
        "listing": listing, "can_edit": can_edit, "is_owner": is_owner,
        # Others see it only roughly, unless it's public (users.places)
        "place": listing.place_for(request.user),
    }
    context["place_is_exact"] = context["place"] == listing.place
    holder = listing.holder
    if listing.community_id:
        context["holder_place_name"] = holder.place_for(request.user)[0]
    elif listing.tour_id:
        tour = listing.tour
        context["holder_place_name"] = listing.public_place[0]
        if tour.open_to_join and tour.is_published and tour.is_current and not listing.is_done:
            context["join_url"] = f"{tour.url('join')}?need={listing.pk}"
    elif holder is not None:
        context["holder_place_name"] = holder.location_name if can_edit else town(holder.location_name)
    help_url = _help_url(listing)
    context["help_url"] = help_url

    manager = listing.manager
    # A thing a project needs can also just be given, by someone who doesn't come
    givable = not help_url or (listing.event_id and listing.is_thing)
    # A public good is just there: nobody needs to ask for it
    if request.user.is_authenticated and manager is not None and request.user != manager and givable and not listing.public_good:
        # From a tour's suggestion to give a thing along to this wish: a message ready
        suggestion = _giving_along(request, listing)
        initial = {"message": suggestion.message} if suggestion else {}
        # At the giver's place: who fulfils a wish (the one asking here), the owner of an offer
        initial["location_type"] = Match.LOC_YOUR_PLACE if listing.is_offer else Match.LOC_MY_PLACE
        # A skill or knowledge can also be shared online; from afar it starts so
        online = listing.kind in Listing.FROM_AFAR_KINDS
        if online and listing.from_afar:
            initial["location_type"] = Match.LOC_ONLINE
        form = MatchForm(request.POST or None, loan_of=listing if listing.lend else None, online=online, initial=initial)
        if request.method == "POST" and form.is_valid():
            match = form.save(commit=False)
            match.from_user = request.user
            match.recipient = manager
            match.target = listing
            match.save()
            Contribution.objects.create(match=match, listing=listing, quantity=form.cleaned_data.get("quantity"))
            if listing.lend:
                starts_at, ends_at = form.cleaned_data["loan"]
                Loan.objects.create(match=match, starts_at=starts_at, ends_at=ends_at)
            notify_match_created(match, http_request=request)
            messages.success(request, _("Your request has been sent."))
            return redirect(match.get_absolute_url())
        context["form"] = form

    if listing.lends_out:
        context["upcoming_loans"] = listing.upcoming_loans()
    if is_owner:
        context["incoming_requests"] = list(
            Match.objects.filter(contributions__listing=listing).select_related("from_user").distinct().order_by("-created_at")[:20]
        )
    return render(request, "gifts/listing_detail.html", context)


def _help_url(listing):
    """Where to answer what isn't asked for by its own request: help with a event's need
    on the event's offer form, with a community's wish for a skill or learning one of
    its skills on its volunteer form."""
    if listing.is_offer:
        if listing.community_id and listing.skill_id:
            return f"{listing.community.get_absolute_url()}?learn={listing.skill.slug}"
        return ""
    if listing.event_id:
        return f"{listing.event.url('offer_help')}?need={listing.pk}"
    if listing.community_id and listing.skill_id:
        return f"{listing.community.get_absolute_url()}?help={listing.skill.slug}"
    return ""


@login_required
def mine(request):
    """Your own offers and wishes in the dashboard, things and skills, with how many asked
    about each (and, for skills, how many references they have)."""
    box = "wish" if request.GET.get("box") == "wish" else "offer"
    what = request.GET.get("what", "")
    # Requests and exchanges it is part of
    listings = Listing.objects.of(request.user).select_related("skill").prefetch_related("categories").annotate(
        match_count=Count("contributions", distinct=True),
    ).order_by("-updated_at")
    if what == "skills":
        listings = listings.skills()
    elif what == "things":
        listings = listings.things()
    counts = {key: listings.filter(type=key).count() for key in ("offer", "wish")}
    tabs = [
        Choice(label, query_url(request, box=key, page=None), key == box, counts[key])
        for key, label in (("offer", _("Your offers")), ("wish", _("Your wishes")))
    ]
    whats = [
        Choice(label, query_url(request, what=key or None, page=None), key == what, icon=icon)
        for key, label, icon in (("", _("All"), ""), ("things", _("Things"), "fa-gift"), ("skills", _("Skills"), "fa-graduation-cap"))
    ]
    page = paginate(request, listings.filter(type=box))
    references = Counter(Reference.objects.filter(
        content_type=ContentType.objects.get_for_model(Listing),
        object_id__in=[listing.pk for listing in page.object_list],
    ).values_list("object_id", flat=True))
    for listing in page.object_list:
        listing.reference_count = references[listing.pk]
    return render(request, "gifts/mine.html", {"tabs": tabs, "whats": whats, "what": what, "box": box, "page": page})


def _holder_for(request):
    """Who a new listing is for: a community one of its members names
    (?community=<slug>), else the person."""
    slug = request.POST.get("community") or request.GET.get("community")
    if not slug:
        return None
    community = get_object_or_404(Community, slug=slug)
    if not community.can_edit(request.user):
        raise PermissionDenied
    return community


def _gift_circle_for(request, community):
    """The gift-circle a person's new offer or wish is brought to (?gift_circle=<slug>),
    if they come to it or host it."""
    from gift_economy.gift_circles.bringing import may_bring

    slug = request.POST.get("gift_circle") or request.GET.get("gift_circle")
    if not slug or community is not None:
        return None
    event = Event.objects.filter(kind=kinds.GIFT_CIRCLE, slug=slug).first()
    return event if event is not None and may_bring(event, request.user) else None


@login_required
def create(request):
    """A new offer or wish: ?type=offer|wish, ?kind=…, ?skill=<name>, ?lend=1 and
    ?community=<slug> preset it; ?gift_circle=<slug> brings it to that gift-circle."""
    community = _holder_for(request)
    gift_circle = _gift_circle_for(request, community)
    initial = {
        "type": request.GET.get("type") if request.GET.get("type") in ("offer", "wish") else "offer",
        "kind": request.GET.get("kind") if request.GET.get("kind") in dict(Listing.KIND_CHOICES) else Listing.KIND_OTHER,
        "skill_name": request.GET.get("skill", ""),
        # Vehicles are mostly lent rather than given away
        "lend": request.GET.get("lend") == "1" or request.GET.get("kind") == Listing.KIND_VEHICLE,
        **_holder_place(community or request.user),
    }
    posted = request.method == "POST"
    form = ListingForm(request.POST if posted else None, request.FILES if posted else None, initial=initial)
    if request.method == "POST" and form.is_valid():
        listing = form.save(commit=False)
        if community is not None:
            listing.community = community
        else:
            listing.owner = request.user
        _keep_own_place_only(listing)
        listing.save()
        form.save_m2m()
        messages.success(
            request, _("%(listing_type)s created") % {"listing_type": listing.get_type_display()}
        )
        if gift_circle is not None:
            from gift_economy.gift_circles.bringing import bring

            bring(gift_circle, listing)
            return redirect(f"{gift_circle.get_absolute_url()}#bring")
        return redirect(listing.get_absolute_url())
    return render(request, "gifts/listing_form.html", {
        "form": form, "community": community, "gift_circle": gift_circle, **_form_context(),
    })


def _holder_place(holder):
    """The form's place to start from: the person's or the community's, from its profile,
    to keep or move on the map."""
    if holder is None or holder.location is None:
        return {}
    return {"location": holder.location, "location_name": holder.location_name}


def _keep_own_place_only(listing):
    """A place left as the profile's isn't the listing's own: it stays where its person
    or community is, also when they move. One moved on the map is its own, and a public
    good's always is (it is shown exactly)."""
    holder = listing.holder
    if not listing.public_good and listing.location is not None and holder is not None and holder.location is not None and (
        listing.location.equals_exact(holder.location, tolerance=1e-6)
    ):
        listing.location, listing.location_name = None, None


def _form_context():
    """What the listing form's script needs: the kinds named from their vocabulary only."""
    from .things import WHITELISTED_KINDS
    return {"whitelisted_kinds": json.dumps(list(WHITELISTED_KINDS))}


@login_required
def edit(request, pk):
    """Edit an existing Listing"""
    listing = get_object_or_404(Listing, pk=pk)
    if not listing.can_edit(request.user):
        raise PermissionDenied

    posted = request.method == "POST"
    # Without a place of its own, it is where its person or community is: shown on the map
    initial = {} if listing.location else _holder_place(listing.holder)
    form = ListingForm(request.POST if posted else None, request.FILES if posted else None, instance=listing, initial=initial)
    if request.method == "POST" and form.is_valid():
        listing = form.save(commit=False)
        _keep_own_place_only(listing)
        listing.save()
        form.save_m2m()
        messages.success(request, _("changes saved"))
        return redirect(listing.get_absolute_url())
    return render(request, "gifts/listing_form.html", {
        "form": form, "listing": listing, "community": listing.community, **_form_context(),
    })


@login_required
def delete(request, pk):
    listing = get_object_or_404(Listing, pk=pk)
    if not listing.can_edit(request.user):
        raise PermissionDenied

    if request.method == "POST":
        back = listing.event.get_absolute_url() if listing.event_id else (
            listing.community.get_absolute_url() if listing.community_id else reverse("gifts:mine")
        )
        listing.delete()
        messages.success(
            request, _("%(listing_type)s deleted") % {"listing_type": listing.get_type_display()}
        )
        return redirect(back)
    return render(request, "gifts/listing_delete_confirm.html", {"listing": listing})


# ── Shared helpers ───────────────────────────────────────────────────

def _with_spot(qs):
    """Each listing with where it is (`spot`): its own place, else its person's or
    community's, a person's only by its cell (public_spot)."""
    return qs.annotate(spot=public_spot())


def _apply_bbox(qs, bbox_param):
    """Filter listings to those whose place is within the bbox string 'w,s,e,n'."""
    if not bbox_param:
        return qs
    try:
        west, south, east, north = map(float, bbox_param.split(","))
    except (ValueError, TypeError):
        return qs
    poly = Polygon.from_bbox((west, south, east, north))
    poly.srid = 4326
    # As a flat lon/lat box (spot is a geometry): on geography the box's edges would be
    # great circles, and a box wider than half the world (the map zoomed out) would turn
    # inside out
    return qs.filter(spot__intersects=poly)


def filtered_listings(params, require_location=True):
    """What the map and list show: current listings, filtered (ListingFilter, from the
    query parameters `params`), each with its place. Offers and wishes of things, skills, knowledge and helping hands of people
    and communities, and the needs of current events and tours."""
    base_qs = _with_spot(Listing.objects.open()).select_related(
        "owner", "community", "event", "tour", "skill",
    ).exclude(owner=None, community=None, tour=None).exclude(type=Listing.TYPE_OFFER, skill__isnull=False, available=False)
    if require_location:
        base_qs = base_qs.filter(spot__isnull=False)
    return ListingFilter(params, queryset=base_qs).qs


# ── Endpoints ────────────────────────────────────────────────────────

def _public_name(user):
    """Name shown on public map popups; never falls back to the email address."""
    if not user:
        return ""
    return user.name or user.username or ""


@require_GET
def gifts_markers(request):
    """
    GeoJSON FeatureCollection — one marker per offer or wish (things, skills, knowledge,
    helping hands, event needs) within the current map viewport bounding box, at its
    own place or its person's or community's.

    Query params (all optional):
        bbox        west,south,east,north  (WGS84)
        search      search term
        type        offer | wish | skill | need (repeatable)
        kind        kind filter (repeatable)
        categories  category id filter (repeatable)
        location    lat,lon  → distance-ordered results via ListingFilter
    """
    features = []
    signed_in = request.user.is_authenticated
    listings = _apply_bbox(filtered_listings(request.GET), request.GET.get("bbox", "")).prefetch_related(with_member_communities("owner__"))
    for listing in listings[:700]:
        holder = listing.holder
        photo = listing.image.url if listing.image else None
        if photo is None and listing.community_id:
            first = listing.community.photos.first()
            photo = first.image.url if first and first.image else None
        if photo is None and listing.tour_id:
            photo = listing.tour.picture or None
        # Somewhere in its cell, unless it's public
        spot = listing.spot if listing.place_is_public else approximate(listing.spot, listing.place_seed)
        features.append({
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [spot.x, spot.y]},
            "properties": {
                "source":         "listing",
                "title":          listing.display_title,
                "description":    listing.description,
                "image":          photo,
                "listing_type":   listing.type,
                "glyph":          listing.marker_glyph,
                "color":          listing.marker_hex,
                "kind_icon":      listing.kind_icon if listing.kind != Listing.KIND_OTHER else "",
                "amount":         listing.amount,
                "type_display":   f"{listing.get_type_display()} · {listing.kind_label}" if listing.kind != Listing.KIND_OTHER else listing.get_type_display(),
                "url":            listing.get_absolute_url(),
                "event":        listing.event.title if listing.event_id else "",
                "community_name": listing.community.name if listing.community_id else "",
                "community_url":  listing.community.get_absolute_url() if listing.community_id else "",
                "tour":           listing.tour.title if listing.tour_id else "",
                # Who it is only for members: visitors sign up to find out and ask
                "user_name":      "" if listing.community_id or listing.tour_id or not signed_in else _public_name(holder),
                "user_url":       "" if listing.community_id or listing.tour_id or not signed_in or not holder else holder.get_absolute_url(),
                "user_image":     "" if listing.community_id or listing.tour_id or not signed_in or not holder or not holder.image else holder.image.url,
                # The communities a person belongs to: [[name, url]]
                "member_of":      [] if listing.community_id or listing.tour_id or not holder or not signed_in else [
                    [c.name, c.get_absolute_url()] for c in holder.member_communities()
                ],
            },
        })
    return JsonResponse({"type": "FeatureCollection", "features": features})


@require_GET
def gifts_list_partial(request):
    listings_queryset = filtered_listings(request.GET, require_location=False).prefetch_related(
        "categories", "community__photos", with_member_communities("owner__"),
    )
    # Your own (and your communities') are nearest, so they would always come first; the
    # map still shows them
    if request.user.is_authenticated:
        listings_queryset = listings_queryset.exclude(
            Q(owner=request.user) | Q(community__ambassador=request.user) | Q(tour__organiser=request.user)
        )
    if not request.GET.get("location"):
        listings_queryset = listings_queryset.order_by("-created_at")

    paginator = Paginator(listings_queryset, 20)
    page = paginator.get_page(request.GET.get("page", 1))

    return render(request, "gifts/_gifts_list_partial.html", {
        "listings":  page,
        "has_next":  page.has_next(),
        "next_page": page.next_page_number() if page.has_next() else None,
        "total":     paginator.count,
        "q":         request.GET.get("search", ""),
    })


def _nominatim(path, params, cache_key):
    """Nominatim asked by our server, so visitors' addresses don't reach it. Names in the
    page's language: Nominatim gives each place's own otherwise."""
    cached = cache.get(cache_key)
    if cached is not None:
        return JsonResponse(cached, safe=False)
    try:
        url = f"https://nominatim.openstreetmap.org/{path}?" + urllib.parse.urlencode({
            "format": "json", "addressdetails": "1", **params,
        })
        req = urllib.request.Request(url, headers={"User-Agent": "ecobasa.org/1.0 geocoder"})
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read())
        cache.set(cache_key, data, 86400)
        return JsonResponse(data, safe=False)
    except Exception:
        return JsonResponse([], safe=False)


@require_GET
def nominatim_proxy(request):
    q = request.GET.get("q", "").strip()
    if len(q) < 3:
        return JsonResponse([], safe=False)
    language = request.LANGUAGE_CODE
    return _nominatim("search", {"limit": "10", "q": q, "accept-language": language},
                      f"nominatim:{language}:{q.lower()}")


@require_GET
def nominatim_reverse(request):
    try:
        lat, lon = round(float(request.GET["lat"]), 5), round(float(request.GET["lon"]), 5)
    except (KeyError, ValueError):
        return JsonResponse({}, safe=False)
    language = request.LANGUAGE_CODE
    return _nominatim("reverse", {"lat": lat, "lon": lon, "accept-language": language},
                      f"nominatim-reverse:{language}:{lat}:{lon}")


@require_GET
def things_recognize(request):
    """What a title is recognized as while typing, and the categories that sets:
    ?kind=tool|material|seeds_plants|food|vehicle|children&title=… (with &variety=… for seeds and plants);
    for children's clothes and shoes also the sizes they come in."""
    from .models import Thing
    from .things import WHITELISTED_KINDS, recognize, thing_named
    kind, title = request.GET.get("kind", ""), request.GET.get("title", "").strip()
    if kind in WHITELISTED_KINDS:
        thing_id = thing_named(title, kind)
    else:
        variety = request.GET.get("variety", "").strip()
        thing_id = recognize(f"{title} {variety}" if variety else title, kind) if kind in Listing.CATEGORY_KINDS else None
    thing = Thing.objects.filter(pk=thing_id).select_related("category").first()
    if thing is None:
        return JsonResponse({"thing": None, "categories": []})
    return JsonResponse({
        "thing": thing.get_name(),
        "categories": [str(category) for category in Listing.thing_categories(thing, kind)],
    } | ({"sizes": list(Listing.sizes_for(thing) or ())} if kind == Listing.KIND_CHILDREN else {}))


@require_GET
def things_suggest(request):
    """Names from a vocabulary while typing a title: ?kind=seeds_plants|vehicle|…&q=…"""
    from .things import suggest
    lang = (getattr(request, "LANGUAGE_CODE", "") or "en")[:2]
    return JsonResponse({"results": suggest(request.GET.get("q", ""), request.GET.get("kind", ""), lang)})


@require_GET
def gifts_suggest(request):
    q = request.GET.get("q", "").strip()
    if len(q) < 2:
        return JsonResponse([], safe=False)

    suggestions = []
    seen        = set()

    def add(value, kind):
        if value and value not in seen:
            seen.add(value)
            suggestions.append({"value": value, "type": kind})

    current = Listing.objects.open()

    # Listing titles (things, and knowledge or helping hands named in words)
    for listing in current.filter(title__icontains=q, skill=None).values("title", "type")[:4]:
        add(listing["title"], listing["type"])

    # Owner names — placed early so they aren't cut off by the 8-item limit
    for user in (
        User.objects
        .filter(Q(name__icontains=q) | Q(email__icontains=q), listings__isnull=False)
        .only("name", "email")
        .distinct()[:2]
    ):
        add(user.name or user.email, "owner")

    # Skills someone offers or wishes for, matched and shown in the active language
    for skill in Skill.objects.filter(skill_name_q(q, ""), listings__in=current).distinct()[:6]:
        add(skill.get_name(), "skill")

    # Description match — extract words that start with the query
    q_lower = q.lower()
    for desc, in current.filter(description__icontains=q).exclude(title__icontains=q).values_list("description")[:8]:
        for word in re.findall(r'\b\w[\w-]*\b', desc or ""):
            if word.lower().startswith(q_lower) and word.lower() != q_lower:
                add(word.lower(), "text")

    return JsonResponse(suggestions[:8], safe=False)


def _giving_along(request, listing):
    """The viewer's suggestion (?suggestion=) to give a thing along with a tour to this wish."""
    pk = request.GET.get("suggestion", "")
    if not pk.isdigit() or not listing.is_wish:
        return None
    suggestion = Suggestion.objects.filter(
        pk=pk, user=request.user, kind=Suggestion.KIND_TOURS, reason=Suggestion.REASON_WANTS,
        detail_id=str(listing.pk),
    ).first()
    return suggestion
