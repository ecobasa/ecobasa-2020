from collections import Counter

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.contrib.gis.geos import Point
from django.core import signing
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.contrib.contenttypes.models import ContentType
from django.db.models import F, prefetch_related_objects, Q
from django.http import Http404, HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.utils.html import strip_tags
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_POST
from django_countries import countries as all_countries

from communities.models import Community, Membership, with_member_communities
from dashboard_lists import paginate
from events import kinds as event_kinds
from events.models import Event
from events.views import save_event
from gift_economy.gifts.models import Listing
from gift_economy.gifts.skills.models import Skill, skill_name_q

from gift_economy.matches.emails import notify_match_created, notify_match_message, notify_match_response
from gift_economy.matches.models import Contribution, Match, MatchMessage
from users.pioneers import map_link

from . import deliveries as deliveries_module, matching
from .freshness import read_confirm_token
from .forms import (
    DeliveryForm, HostForm, InviteForm, JoinForm, PlaceForm, RideForm, StopForm, TourForm, TourNeedFormSet, VehicleFormSet,
)
from .geo import (
    MAX_TOURS, TourFilters, candidate_features, delivery_features, feature_collection, recommendation_features, teaching,
)
from .models import Delivery, Stop, Tour, Traveller, Vehicle, append_stop, insert_stop, move_stop, remove_stop, set_order
from .recommend import (
    AREA_CHOICES, DEFAULT_AREA_KM, best_position, hints, km_of, recommend_stops, suggest_order,
)
from .timeline import timeline_by_stop

_STOPS = ("stops__event__community", "stops__community__photos", "learn_skills", "vehicles__drivers")


def _tours():
    return Tour.objects.select_related("organiser").prefetch_related(*_STOPS)


def _tour(slug, user):
    """The tour, if `user` may see it. Who may not gets a 404, so a draft or a personal
    tour doesn't even say it exists."""
    tour = get_object_or_404(_tours(), slug=slug)
    if not tour.can_view(user):
        raise Http404
    return tour


def _editable(slug, user):
    tour = get_object_or_404(Tour.objects.select_related("organiser"), slug=slug)
    if not tour.can_edit(user):
        raise PermissionDenied
    return tour


def _results(request):
    """The tours of the index for the filters in the query string: tours with dates by
    when they start, then tour ideas, the freshest first (`show` keeps to some of them, rides among them).
    Page links point at the list partial, which the page swaps in."""
    filters = TourFilters(request.GET, request.user)
    tours = list(filters.apply(filters.base(_tours())))
    current = [tour for tour in tours if tour.is_current]
    ideas = sorted((tour for tour in current if tour.is_idea), key=lambda tour: -tour.updated_at.timestamp())
    dated = sorted((tour for tour in current if not tour.is_idea), key=lambda tour: tour.starts_on)
    # Archived ones (with the archived filter) last, the latest first
    past = sorted(
        (tour for tour in tours if not tour.is_current),
        key=lambda tour: tour.ends_on or timezone.localdate(tour.updated_at), reverse=True,
    )
    # Near a place: nearest first (dates and freshness keep their order among equals)
    page = paginate(request, filters.by_distance(dated) + filters.by_distance(ideas) + filters.by_distance(past))
    base = reverse("tours:api-list")

    def url(number):
        query = request.GET.copy()
        query.pop("bbox", None)
        query["page"] = number
        return f"{base}?{query.urlencode()}"

    page.previous_url = url(page.previous_page_number()) if page.has_previous() else None
    page.next_url = url(page.next_page_number()) if page.has_next() else None
    return {"tours": page.object_list, "page": page, "filters": filters}


def tour_list(request):
    """Tours on a map, the list in a modal, with a search and filters."""
    own = []
    if request.user.is_authenticated:
        # One's own drafts and personal tours are in no list: they are found here
        own = list(
            _tours().filter(organiser=request.user, archived_at=None)
            .filter(Q(published_at=None) | Q(listed=False))
        )
    filters = TourFilters(request.GET)
    return render(request, "tours/tour_list.html", {
        "filters": filters, "own": own, "mode_choices": Tour.MODE_CHOICES,
        "countries": _countries(filters.base(Tour.objects.all())),
    })


def _countries(tours):
    """The countries `tours` travel through, by name: (code, name)."""
    codes = set()
    for countries in tours.values_list("countries", flat=True):
        # Stored as "DE,NL,FR"
        codes.update(code for code in (countries or "").split(",") if code)
    return sorted(((code, all_countries.name(code)) for code in codes if all_countries.name(code)), key=lambda pair: pair[1])


def api_list(request):
    """The list beside the map, for htmx."""
    return render(request, "tours/_results.html", _results(request))


def api_routes(request):
    """GeoJSON of the routes and stops of the listed, current tours in the map's visible
    area (bbox), with the filters of the index. At most MAX_TOURS tours, nearest the
    present first. Places only as everyone sees them."""
    filters = TourFilters(request.GET, request.user)
    tours = filters.in_view(filters.apply(filters.base(_tours())))
    # Current ones first, so the archived ones don't crowd them out
    tours.sort(key=lambda tour: (not tour.is_current, tour.starts_on is None, tour.starts_on or timezone.localdate()))
    tours = tours[:MAX_TOURS]
    geojson = feature_collection(tours, request.user)
    # What travels along with each, shown while one hovers the tour
    by_tour = {}
    for delivery in _delivery_rows(Delivery.objects.filter(tour__in=tours)):
        if delivery.status != Delivery.STATUS_FELL_THROUGH:
            by_tour.setdefault(delivery.tour_id, []).append(delivery)
    for tour in tours:
        if tour.pk in by_tour:
            geojson["features"] += delivery_features(tour, by_tour[tour.pk])
    return JsonResponse(geojson)


def _join_state(tour, user):
    """What the join button says: "login", "on" (travels along; "organiser" if one),
    "asked" (an open request, with `match`), "invited" (an open invitation, with
    `match`), "full", "ask", or "" where the tour doesn't look for travellers."""
    # An organiser other than the one the matches go to may leave
    organiser = {"state": "organiser", "can_leave": user.is_authenticated and user.pk != tour.organiser_id}
    if not (tour.open_to_join and tour.is_published and tour.is_current):
        if user.is_authenticated and tour.is_organiser(user):
            return organiser
        return {"state": ""}
    if not user.is_authenticated:
        return {"state": "login"}
    if tour.is_organiser(user):
        return organiser
    own = _own_request(tour, user)
    if own is not None:
        if own.is_counted:
            return {"state": "on", "traveller": own}
        return {"state": "invited" if own.is_invitation else "asked", "traveller": own, "match": own.match}
    free = tour.free_places()
    if all(places is not None and places <= 0 for places in free):
        return {"state": "full"}
    return {"state": "ask"}


def _own_request(tour, user):
    """The user's traveller row on the tour that is still on: added, accepted or asked."""
    for traveller in tour.travellers.filter(user=user).select_related("match"):
        if traveller.match_id is None or not traveller.match.is_closed:
            return traveller
    return None


def _skills(people):
    """The skills the travellers bring along, each skill once with who has it, in one
    list: (listing, people), the listing being one of them to link to."""
    offers = (
        Listing.objects.open().filter(owner__in=people, community=None, type=Listing.TYPE_OFFER, kind=Listing.KIND_SKILL)
        .exclude(available=False).select_related("owner", "skill")
    )
    holders = {}
    for offer in offers:
        holders.setdefault(offer.skill_id, []).append(offer)
    skills = [(found[0], [offer.owner for offer in found]) for found in holders.values()]
    return sorted(skills, key=lambda pair: pair[0].display_title)


def tour_detail(request, slug):
    tour = _tour(slug, request.user)
    can_edit = tour.can_edit(request.user)
    if tour.archived_at and not can_edit:
        messages.info(request, _("This tour has been archived."))
    # Who travels, and what they can, only for people logged in (as a person's profile)
    counted = tour.counted_travellers()
    travellers = counted if request.user.is_authenticated else []
    stops = tour.ordered_stops()
    for traveller in travellers:
        traveller.stretch = "" if traveller.whole_route else _stretch_text(traveller)
    # The communities they belong to, shown with them; those they became a member of
    # after visiting them on this tour, if they want that shown
    prefetch_related_objects([traveller.user for traveller in travellers], with_member_communities())
    found_here = set(
        Membership.objects.counted().filter(shows_visit=True, visit__tour_stop__tour=tour)
        .values_list("user_id", "community_id")
    )
    for traveller in travellers:
        traveller.found_here = {community_id for user_id, community_id in found_here if user_id == traveller.user_id}
    team = tour.team_skill_ids()
    needs = [(need, matching.role(need, team)) for need in tour.needs()]
    # The way to each stop in a maps app, only for those who travel along
    on_tour = any(traveller.user_id == request.user.pk for traveller in travellers)
    # Only the one matches go to hands the tour over (staff too)
    can_hand_over = request.user.is_authenticated and (request.user.pk == tour.organiser_id or request.user.is_staff)
    # What travels along: who travels sees what didn't work out too, and what could
    travelling = request.user.is_authenticated and (can_edit or on_tour)
    gifts = [d for d in _deliveries_of(tour) if travelling or d.status != Delivery.STATUS_FELL_THROUGH]
    return render(request, "tours/tour_detail.html", {
        "wrap_up": _wrap_up(tour, request.user, stops, needs, gifts, counted) if tour.is_over and tour.is_published else None,
        "deliveries": gifts,
        "travelling": travelling,
        "could_travel": len(deliveries_module.delivery_suggestions(tour, stops)) if travelling else 0,
        "needs": needs,
        "vehicles": tour.vehicles.all(),
        "tour": tour,
        "can_edit": can_edit,
        "can_hand_over": can_hand_over,
        "travellers": travellers,
        # Logged out, one sees how many travel, not who
        "traveller_count": sum(t.people for t in counted),
        "stops": stops,
        "join": _join_state(tour, request.user),
        "skills": _skills([traveller.user for traveller in travellers]),
        "route": _with_timeline(_route(tour, viewer=request.user if on_tour else None), tour, stops, request.user),
        "geojson": _with_deliveries(feature_collection([tour], request.user), tour, gifts),
    })


def _wrap_up(tour, user, stops, needs, gifts, travellers):
    """How a tour that is over went: where it went (the hosts that agreed marked), what
    it found and what travelled along, and whom `user` can write references about. A
    traveller writes about the hosts and the others on the tour, a host about the group."""
    references = []
    if user.is_authenticated:
        agreed = [stop for stop in stops if stop.host_status == Stop.HOST_AGREED]
        if any(traveller.user_id == user.pk for traveller in travellers):
            hosts = {stop.community_id: stop.community for stop in agreed if stop.community_id}
            references += [
                (community.name, f"{community.get_absolute_url()}#references")
                for community in hosts.values() if community.ambassador_id != user.pk
            ]
            others = {t.user_id: t.user for t in travellers if t.user_id != user.pk}
            references += [(person.name or person.email, f"{person.get_absolute_url()}#references") for person in others.values()]
        elif any(stop.visit_match.recipient_id == user.pk for stop in agreed):
            references.append((tour.title, f"{tour.get_absolute_url()}#references"))
    return {
        "stops": stops,
        "found": [need for need, _role in needs if need.is_done],
        "delivered": [d for d in gifts if d.status == Delivery.STATUS_HANDED_OVER],
        "references": references,
    }


def _with_timeline(route, tour, stops, user):
    """Each stop with what happened there (timeline.timeline_by_stop)."""
    for item, entries in zip(route, timeline_by_stop(tour, stops, user)):
        item["timeline"] = entries
    return route


def _with_deliveries(geojson, tour, gifts):
    """The route map with arcs for what travels along (not what didn't work out)."""
    shown = [d for d in gifts if d.status != Delivery.STATUS_FELL_THROUGH]
    if geojson["features"] and shown:
        geojson["features"] += delivery_features(tour, shown)
    return geojson


def _route(tour, viewer=None):
    """The stops in order, each with the place everyone may see and the leg after it
    (with its free places, on a tour that looks for travellers and has a limit). With a
    `viewer` who travels along, each stop also has the links that open the way there in
    a maps app (_directions)."""
    from .visits import clashes

    stops = tour.ordered_stops()
    legs = tour.legs(stops)
    free = tour.free_places(stops=stops) if tour.open_to_join else [None] * len(legs)
    clashing = clashes(stops)
    route = []
    for index, stop in enumerate(stops):
        name, _point = stop.public_place()
        leg = legs[index] if index < len(legs) else None
        mode = stop.onward_mode or tour.travel_mode
        route.append({
            "stop": stop,
            "number": index + 1,
            "place": name,
            "leg": leg,
            "leg_mode": dict(Tour.MODE_CHOICES)[mode] if leg else None,
            "leg_icon": Tour.MODE_ICONS.get(mode) if leg else None,
            "free": max(free[index], 0) if leg and free[index] is not None else None,
            # Its days overlap the stop before (other days agreed with a host, say)
            "clash": index in clashing,
            "directions": _directions(stop, viewer, stops[index - 1].onward_mode if index else "") if viewer else None,
        })
    return route


# How the leg to a stop is travelled, as Apple Maps' dirflg (driving, walking, transit)
# and as OpenStreetMap's routing engine (car, bike, foot; it has no trains)
_APPLE_MODES = {
    Tour.MODE_VAN: "d", Tour.MODE_CAR: "d", Tour.MODE_HITCHHIKING: "d", Tour.MODE_FOOT: "w", Tour.MODE_TRAIN: "r",
}
_OSM_ENGINES = {Tour.MODE_BICYCLE: "fossgis_osrm_bike", Tour.MODE_FOOT: "fossgis_osrm_foot"}
_GOOGLE_MODES = {Tour.MODE_BICYCLE: "bicycling", Tour.MODE_FOOT: "walking", Tour.MODE_TRAIN: "transit"}


def _directions(stop, viewer, arriving_mode):
    """Links that open the way to a stop in a maps app or on a map website, from
    wherever one is: a geo: link (Android lets one choose any app; the page shows it
    only there, tour_detail.html), Apple Maps, Google Maps, OpenStreetMap's directions
    and OsmAnd. The pin is named after the community, also for one of its events, or the other place.
    The place as `viewer` may know it: a private community's only roughly until its host
    agreed to the group (`approximate`)."""
    from urllib.parse import quote

    _name, point = stop.place_for(viewer)
    if point is None:
        return None
    lat, lon = round(point.y, 6), round(point.x, 6)
    mode = arriving_mode or stop.tour.travel_mode
    flag = _APPLE_MODES.get(mode)
    name = stop.community.name if stop.community_id else stop.name
    engine = _OSM_ENGINES.get(mode, "fossgis_osrm_car")
    return {
        "osm": f"https://www.openstreetmap.org/directions?engine={engine}&route=%3B{lat}%2C{lon}",
        "geo": f"geo:{lat},{lon}?q={lat},{lon}({quote(name)})",
        "apple": f"https://maps.apple.com/?daddr={lat},{lon}" + (f"&dirflg={flag}" if flag else ""),
        "google": f"https://www.google.com/maps/dir/?api=1&destination={lat}%2C{lon}"
                  f"&travelmode={_GOOGLE_MODES.get(mode, 'driving')}",
        "osmand": f"https://osmand.net/map/?pin={lat},{lon}#16/{lat}/{lon}",
        "approximate": bool(stop.community_id and not stop.community.shows_place_to(viewer)),
    }


def _save_tour(request, tour, template, context, going_to=None):
    """`going_to`: (event, stay) for a new tour to an event one is coming to: named after
    it, and its first stop is there on the stay's days."""
    initial = {"title": going_to[0].get_match_display_name()} if going_to else None
    form = TourForm(request.POST or None, request.FILES or None, instance=tour, initial=initial)
    if request.method == "POST" and form.is_valid():
        is_new = tour.pk is None
        with transaction.atomic():
            tour = form.save(commit=False)
            if is_new:
                tour.organiser = request.user
            tour.touch(save=False)
            tour.save()
            form.save_learn_skills(tour)
            if is_new and going_to:
                host, stay = going_to
                first, last = matching.stay_days(stay)
                if host._meta.model_name == "event":
                    stop = Stop(tour=tour, event=host, arrive_on=first or host.starts_on, leave_on=last or host.ends_on)
                else:
                    stop = Stop(tour=tour, community=host, arrive_on=first, leave_on=last)
                    # An accepted stay there is the stop's visit: the host isn't asked again
                    if stay.status == Match.STATUS_ACCEPTED and not hasattr(stay, "tour_stop"):
                        stop.visit_match = stay
                append_stop(stop)
        if is_new:
            messages.success(request, _("Your tour is saved as a draft. Now add its stops."))
            return redirect(tour.url("plan"))
        messages.success(request, _("The tour has been saved."))
        return redirect(tour.get_absolute_url())
    return render(request, template, {**context, "form": form})


@login_required
def create(request):
    """A new tour. ?event= or ?stay=: "Go there together", a tour to an event or
    community one is coming to."""
    going_to = _going_to(request)
    return _save_tour(request, Tour(), "tours/tour_form.html", {"going_to": going_to}, going_to=going_to)


def _going_to(request):
    """(event or community, stay) for ?event= (an event the user is coming to) or ?stay=
    (one of their stays), else None."""
    stays = matching.stays_of(request.user)
    event, pk = request.GET.get("event", ""), request.GET.get("stay", "")
    if event.isdigit():
        stay = stays.filter(content_type__model="event", object_id=event).first()
    elif pk.isdigit():
        stay = stays.filter(pk=pk).first()
    else:
        return None
    return (stay.target, stay) if stay is not None and stay.target is not None else None


@login_required
def edit(request, slug):
    tour = _editable(slug, request.user)
    return _save_tour(request, tour, "tours/tour_form.html", {"tour": tour})


def _learnable(tour):
    """What one can learn at the tour's stops and doesn't want to learn yet: an event's
    skills to learn, a community's skill offers (as on its page, also its current
    events'). [(skill, [stop labels])], by name."""
    stops = list(tour.ordered_stops())
    events = {stop.event_id for stop in stops if stop.event_id}
    communities = {stop.community_id for stop in stops if stop.community_id and not stop.event_id}
    offers = (
        Listing.objects.current()
        .filter(type=Listing.TYPE_OFFER, kind=Listing.KIND_SKILL, skill__isnull=False)
        .filter(Q(event__in=events) | Q(community__in=communities))
        .exclude(skill__in=tour.learn_skills.all())
        .select_related("skill")
    )
    where = {}
    for offer in offers:
        for stop in stops:
            here = stop.event_id == offer.event_id if stop.event_id else (stop.community_id == offer.community_id)
            if here:
                labels = where.setdefault(offer.skill, [])
                if stop.label not in labels:
                    labels.append(stop.label)
    return sorted(where.items(), key=lambda pair: pair[0].get_name().lower())


@login_required
@require_POST
def learn_add(request, slug):
    """Add skills one can learn at the stops to what the tour wants to learn."""
    tour = _editable(slug, request.user)
    learnable = {skill.pk: skill for skill, _labels in _learnable(tour)}
    # One skill (its button), or all of them ("Add all")
    ids = request.POST.getlist("all") if request.GET.get("all") else request.POST.getlist("skill")
    chosen = [learnable[pk] for pk in map(int, filter(str.isdigit, ids)) if pk in learnable]
    if chosen:
        tour.learn_skills.add(*chosen)
        tour.touch()
        messages.success(request, _("Added to what you want to learn: %(skills)s") % {
            "skills": ", ".join(skill.get_name() for skill in chosen),
        })
    return redirect(tour.url("plan") + "#learn")


def _area_km(request):
    try:
        km = int(request.GET.get("km") or request.POST.get("km") or DEFAULT_AREA_KM)
    except ValueError:
        return DEFAULT_AREA_KM
    return km if km in AREA_CHOICES else DEFAULT_AREA_KM


def _planner(request, tour, show_order=False):
    """What the planner shows under its map: the route, an order with fewer km if
    asked for, the hints, and the communities and events recommended on the way."""
    tour = _tours().get(pk=tour.pk)
    stops = tour.ordered_stops()
    km = _area_km(request)
    recommendations = recommend_stops(tour, km)
    teaches = teaching(tour)
    context = {
        "teaches": teaches,
        "tour": tour, "route": _route(tour), "can_edit": True, "km": km, "area_choices": AREA_CHOICES,
        "recommendations": recommendations, "hints": hints(tour, stops),
        # Gifts that could travel along the route as it is now
        "pairs": _pairs(tour, request.user, stops), "next": tour.url("plan"),
        "geojson": feature_collection([tour], request.user),
        "recommended_geojson": recommendation_features(recommendations, km, teaches),
    }
    if show_order:
        order = suggest_order(stops)
        context["order_asked"] = True
        if order is not None and [s.pk for s in order] != [s.pk for s in stops]:
            context.update({"order": order, "order_km": km_of(order), "current_km": km_of(stops)})
    return context


def _render_plan(request, tour, form, show_order=False, editing=None):
    """The planner page, with the form for a new stop or for changing `editing`. htmx
    takes its #planner or #stop-form part out of it."""
    context = _planner(request, tour, show_order=show_order)
    return render(request, "tours/plan.html", {
        **context, "form": form, "editing": editing, "learnable": _learnable(context["tour"]),
        "candidates_geojson": candidate_features(context["tour"], context["teaches"]),
        # The map's filters
        "community_types": Community.COMMUNITY_TYPE_CHOICES, "learn_skills": context["tour"].learn_skills.all(),
    })


def _is_htmx(request):
    return request.headers.get("HX-Request") == "true"


@login_required
def plan(request, slug):
    """The route: the stops in order, moving them, adding one, and the communities and
    events recommended on the way. Its #planner part is swapped by htmx."""
    tour = _editable(slug, request.user)
    form = StopForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        stop = form.save(commit=False)
        stop.tour = tour
        position = form.cleaned_data.get("position")
        with transaction.atomic():
            if position is None:
                append_stop(stop)
            else:
                insert_stop(stop, position)
            tour.touch()
        messages.success(request, _("The stop has been added."))
        if form.cleaned_data.get("gift_circle"):
            if stop.can_host_gift_circle:
                return redirect("tours:stop_gift_circle", tour.slug, stop.pk)
            if stop.can_ask_host and not stop.joins_open_event and stop.host.get_match_owner() is not None:
                return redirect(f"{reverse('tours:ask_host', args=[tour.slug, stop.pk])}?gift_circle=1")
        return redirect(tour.url("plan"))
    return _render_plan(request, tour, form, show_order=bool(request.GET.get("order")))


@login_required
def stop_gift_circle(request, slug, pk):
    """The organisers organise a gift-circle at a stop: the tour hosts it, on the day it
    arrives. At another place the stop is at it from then on. At a community or one of its
    events, whose host agreed to the visit, it takes their place and its host is told."""
    tour = _editable(slug, request.user)
    stop = get_object_or_404(tour.stops.select_related("event", "community"), pk=pk)
    if not stop.can_host_gift_circle:
        raise Http404
    day = stop.arrive_on or stop.leave_on
    place = stop.gift_circle_place()
    event = Event(
        kind=event_kinds.GIFT_CIRCLE, host_tour=tour, starts_on=day, ends_on=day, location=place.location,
        location_name=stop.name if place is stop else place.location_name, country=place.country,
    )

    def at_stop(event):
        from .visits import tell_host_of_gift_circle

        if stop.community_id:
            stop.gift_circle = event
            stop.save(update_fields=["gift_circle"])
            url = request.build_absolute_uri(event.get_absolute_url())
            help_url = request.build_absolute_uri(reverse("help:gift_circles")) + "#what"
            transaction.on_commit(lambda: tell_host_of_gift_circle(stop, request.user, url, help_url))
        else:
            stop.event = event
            stop.save(update_fields=["event"])

    return save_event(request, event, tour.get_absolute_url(), on_saved=at_stop)


@login_required
@require_POST
def propose_gift_circle(request, slug, pk):
    """The organisers propose a gift-circle to a stop's host they asked to host them."""
    from .visits import propose_gift_circle as propose

    tour = _editable(slug, request.user)
    stop = get_object_or_404(tour.stops.select_related("visit_match__recipient"), pk=pk)
    if not stop.can_propose_gift_circle:
        raise Http404
    propose(stop)
    messages.success(request, _("Your proposal has been sent to %(community)s!") % {"community": stop.label})
    return redirect(stop.visit_match.get_absolute_url())


@login_required
@require_POST
def answer_gift_circle(request, slug, pk):
    """The host says yes or no to the gift-circle a tour proposed, apart from the stay."""
    from .visits import answer_gift_circle as answer

    stop = get_object_or_404(Stop.objects.select_related("tour", "visit_match"), tour__slug=slug, pk=pk)
    match = stop.visit_match
    if match is None or request.user != match.recipient:
        raise PermissionDenied
    if stop.gift_circle_answer != stop.GIFT_CIRCLE_PROPOSED:
        raise Http404
    answer(stop, agreed=request.POST.get("answer") == "yes")
    return redirect(match.get_absolute_url())


@login_required
@require_POST
def plan_add(request, slug):
    """Add a recommended community or event as a stop, where it adds the fewest km. A
    stop at an event with an end gets its days."""
    tour = _editable(slug, request.user)
    event = None
    if request.POST.get("event"):
        event = get_object_or_404(Event.objects.current().select_related("community"), pk=request.POST["event"])
        community = event.community
    else:
        community = get_object_or_404(Community.objects.exclude(ambassador=None), pk=request.POST.get("community") or 0)
    stop = Stop(tour=tour, event=event, community=community)
    if community is None:
        # A gift-circle that is not at a community: at its place as everyone sees it
        stop.name, stop.location = event.rough_place()
        stop.country = event.country
    if event and event.ends_on:
        stop.arrive_on, stop.leave_on = event.starts_on or event.ends_on, event.ends_on
    try:
        position = int(request.POST.get("position", ""))
    except ValueError:
        # Where it adds the fewest km
        points = [s.public_place()[1] for s in tour.ordered_stops()]
        point = stop.public_place()[1]
        position = best_position(points, point)[0] if point is not None else len(points)
    with transaction.atomic():
        insert_stop(stop, position)
        tour.touch()
    if _is_htmx(request):
        return _render_plan(request, tour, StopForm())
    messages.success(request, _("The stop has been added."))
    return redirect(f"{tour.url('plan')}?km={_area_km(request)}")


@login_required
@require_POST
def plan_order(request, slug):
    """Take the order the planner suggested (worked out again, so it fits the stops as
    they are now)."""
    tour = _editable(slug, request.user)
    order = suggest_order(tour.ordered_stops())
    if order is not None:
        set_order(tour, order)
        tour.touch()
        messages.success(request, _("The stops are in the new order."))
    return redirect(tour.url("plan"))


def _stop(tour, pk):
    return get_object_or_404(Stop.objects.select_related("tour", "event", "community"), tour=tour, pk=pk)


@login_required
def stop_edit(request, slug, pk):
    tour = _editable(slug, request.user)
    stop = _stop(tour, pk)
    form = StopForm(request.POST or None, instance=stop)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            form.save()
            tour.rebuild_route()
            tour.touch()
        messages.success(request, _("The stop has been saved."))
        return redirect(tour.url("plan"))
    # On the planner, in place of the form for a new stop
    return _render_plan(request, tour, form, editing=stop)


@login_required
@require_POST
def stop_move(request, slug, pk, direction):
    tour = _editable(slug, request.user)
    move_stop(_stop(tour, pk), -1 if direction == "up" else 1)
    tour.touch()
    if _is_htmx(request):
        return _render_plan(request, tour, StopForm())
    return redirect(tour.url("plan"))


@login_required
@require_POST
def stop_delete(request, slug, pk):
    tour = _editable(slug, request.user)
    remove_stop(_stop(tour, pk))
    tour.touch()
    if _is_htmx(request):
        return _render_plan(request, tour, StopForm())
    messages.success(request, _("The stop has been removed."))
    return redirect(tour.url("plan"))


@login_required
@require_POST
def stop_place(request, slug, pk):
    """Another place's stop dragged to a new point on the planner's map: there from now
    on, with the name and country found for it (the old name if none was found)."""
    tour = _editable(slug, request.user)
    stop = _stop(tour, pk)
    if stop.community_id or stop.event_id:
        raise Http404
    try:
        lon, lat = float(request.POST["lon"]), float(request.POST["lat"])
    except (KeyError, ValueError):
        return HttpResponseBadRequest()
    if not (-180 <= lon <= 180 and -90 <= lat <= 90):
        return HttpResponseBadRequest()
    stop.location = Point(lon, lat, srid=4326)
    stop.name = (request.POST.get("name") or "").strip()[:255] or stop.name
    stop.country = (request.POST.get("country") or "").strip().upper()[:2] or stop.country
    with transaction.atomic():
        stop.save(update_fields=["location", "name", "country"])
        tour.rebuild_route()
        tour.touch()
    return _render_plan(request, tour, StopForm())


@login_required
@require_POST
def publish(request, slug):
    tour = _editable(slug, request.user)
    if not tour.is_published:
        tour.published_at = timezone.now()
        tour.save(update_fields=["published_at"])
        tour.touch()
        if tour.listed:
            messages.success(request, _("Your tour is published. Others find it in the list of tours."))
        else:
            messages.success(request, _("Your tour is published. It is not in the list, as you chose."))
    return redirect(tour.get_absolute_url())


@login_required
@require_POST
def archive(request, slug):
    tour = _editable(slug, request.user)
    tour.archived_at = timezone.now()
    tour.save(update_fields=["archived_at"])
    messages.success(request, _("The tour has been archived."))
    return redirect("tours:list")


@login_required
@require_POST
def confirm(request, slug):
    """An organiser says the tour is still current (also brings back an archived one
    that isn't over)."""
    tour = _editable(slug, request.user)
    if tour.is_over:
        messages.error(request, _("This tour is over. Change the days of its stops to bring it back."))
        return redirect(tour.url("plan"))
    tour.touch()
    messages.success(request, _("Thanks, the tour is marked as current."))
    return redirect(tour.get_absolute_url())


def confirm_by_email(request, slug, token):
    """One click from the "Is this still current?" email, no login needed."""
    tour = get_object_or_404(Tour, slug=slug)
    try:
        pk = read_confirm_token(token)
    except signing.BadSignature:
        return HttpResponseBadRequest("Invalid or expired link.")
    if pk != tour.pk:
        return HttpResponseBadRequest("Invalid or expired link.")
    if tour.is_over:
        messages.error(request, _("This tour is over. Change the days of its stops to bring it back."))
    else:
        tour.touch()
        messages.success(request, _("Thanks, the tour is marked as current."))
    return redirect(tour.get_absolute_url())


@login_required
def api_hosts(request):
    """Communities whose name or place matches `q`, each with its current events, for
    choosing a stop. Places only as everyone sees them."""
    q = (request.GET.get("q") or "").strip()
    if len(q) < 2:
        return JsonResponse({"results": []})
    communities = list(Community.objects.filter(Q(name__icontains=q) | Q(location_name__icontains=q)).order_by("name")[:8])
    events = {}
    for event in Event.objects.filter(community__in=communities).current().order_by("starts_on", "title"):
        events.setdefault(event.community_id, []).append({
            "id": event.pk, "title": event.title, "kind": str(event.kind_label),
            # Plain text: it goes into an option of the event select
            "dates": strip_tags(render_to_string("events/_event_dates.html", {"event": event})).strip(),
        })
    results = []
    for community in communities:
        place, point = community.rough_place()
        results.append({
            "id": community.pk, "name": community.name, "place": place or "",
            "icon": community.get_type_icon(), "events": events.get(community.pk, []),
            # For the planner's map, to show where the new stop would be
            "point": [point.x, point.y] if point else None,
        })
    return JsonResponse({"results": results})


def api_suggest(request):
    """Suggestions for the search, from the listed current tours only: their titles, the
    skills they want to learn, and their stops (communities, events, other places)."""
    q = (request.GET.get("q") or "").strip()
    if len(q) < 2:
        return JsonResponse([], safe=False)
    tours = Tour.objects.listed().current()
    suggestions, seen = [], set()

    def add(value, kind):
        if value and value.lower() not in seen and len(suggestions) < 10:
            seen.add(value.lower())
            suggestions.append({"value": value, "type": kind})

    for title in tours.filter(title__icontains=q).values_list("title", flat=True)[:4]:
        add(title, "name")
    for skill in Skill.objects.filter(skill_name_q(q, ""), tours__in=tours).distinct()[:4]:
        add(skill.get_name(), "skill")
    stops = Stop.objects.filter(tour__in=tours)
    for title in stops.filter(event__title__icontains=q).values_list("event__title", flat=True).distinct()[:3]:
        add(title, "event")
    for name in stops.filter(community__name__icontains=q).values_list("community__name", flat=True).distinct()[:3]:
        add(name, "location")
    for name in stops.filter(name__icontains=q).values_list("name", flat=True).distinct()[:3]:
        add(name, "location")
    return JsonResponse(suggestions, safe=False)



# ── Joining ─────────────────────────────────────────────────────────

@login_required
def join(request, slug):
    """Ask to join a tour for the whole route or part of it: a match with the tour as
    target (answered by its organisers) and the traveller it would make. While it is
    open, the same page changes the stretch and the number of people."""
    tour = _tour(slug, request.user)
    if tour.is_organiser(request.user):
        return redirect(tour.get_absolute_url())
    own = _own_request(tour, request.user)
    if own is not None and own.is_counted:
        messages.info(request, _("You are on this tour already."))
        return redirect(tour.get_absolute_url())
    if own is not None and own.is_invitation:
        return redirect(own.match.get_absolute_url())
    if own is None and not (tour.open_to_join and tour.is_published and tour.is_current and tour.organiser):
        messages.error(request, _("This tour doesn't look for travellers."))
        return redirect(tour.get_absolute_url())

    # A suggestion opens the page with the stretch that fits (?from=, ?to=: stop pks) and
    # a message for why (?suggestion=)
    initial = {name: request.GET[key] for name, key in (("from_stop", "from"), ("to_stop", "to")) if request.GET.get(key)}
    suggestion = _suggestion(request, tour)
    if suggestion is not None:
        initial["message"] = suggestion.message
    form = JoinForm(
        tour, request.POST or None, instance=own or Traveller(tour=tour, user=request.user), with_message=own is None,
        preselected=request.GET.getlist("need"), initial=initial if own is None else None,
    )
    if request.method == "POST" and form.is_valid():
        if own is None:
            with transaction.atomic():
                # No meeting place to agree on: the stretch says where (_match_summary.html)
                match = Match(
                    from_user=request.user, recipient=tour.get_match_owner(), message=form.cleaned_data["message"],
                    location_type="",
                )
                match.target = tour
                match.save()
                traveller = form.save(commit=False)
                traveller.match = match
                traveller.save()
                _cover(match, form.chosen_needs())
            notify_match_created(match, http_request=request)
            messages.success(request, _("Your join request has been sent to the organisers."))
        else:
            with transaction.atomic():
                traveller = form.save()
                match = traveller.match
                _cover(match, form.chosen_needs())
            body = _("Changed the request: %(summary)s") % {"summary": tour.get_match_summary(match)}
            MatchMessage.objects.create(match=match, sender=request.user, body=body)
            notify_match_message(match, sender=request.user, message=body, http_request=request)
            messages.success(request, _("Your join request has been changed."))
        return redirect(match.get_absolute_url())

    free = tour.free_places()
    return render(request, "tours/join.html", {
        "tour": tour, "form": form, "own": own,
        "free": free if any(places is not None for places in free) else None,
        "stops": tour.ordered_stops(),
    })


def _suggestion(request, tour):
    """The viewer's suggestion of this tour named in ?suggestion=, if any."""
    from gift_economy.matches.models import Suggestion

    pk = request.GET.get("suggestion", "")
    if not pk.isdigit():
        return None
    return Suggestion.objects.filter(
        pk=pk, user=request.user, kind=Suggestion.KIND_TOURS, other_id=str(tour.pk),
    ).first()


def _cover(match, chosen):
    """The tour's needs a join request covers (Contribution), as chosen on the join page."""
    match.contributions.exclude(listing__in=[need for need, _quantity in chosen]).delete()
    for need, quantity in chosen:
        Contribution.objects.update_or_create(match=match, listing=need, defaults={"quantity": quantity})


def _stretch_text(traveller):
    start, end = traveller.ends()
    if traveller.whole_route or not (start and end):
        return str(_("the whole route"))
    return f"{start.label} → {end.label}"


@login_required
@require_POST
def leave(request, slug):
    """A traveller leaves the tour, with a few words to the organisers. The organiser
    the matches go to hands the tour over first, so it is never without one."""
    tour = _tour(slug, request.user)
    own = _own_request(tour, request.user)
    if own is None or not own.is_counted:
        return redirect(tour.get_absolute_url())
    if tour.organiser_id == request.user.pk:
        messages.error(request, _("Hand the tour over to another organiser before you leave."))
        return redirect(tour.get_absolute_url())
    body = request.POST.get("body", "").strip()
    if not body:
        messages.error(request, _("Please write a few words why, the others were counting on you."))
        return redirect(f"{tour.get_absolute_url()}#join")
    _end(own, request, Match.STATUS_WITHDRAWN, body)
    messages.success(request, _("You have left the tour."))
    return redirect(tour.get_absolute_url())


@login_required
@require_POST
def withdraw(request, slug):
    """Take back a join request that is still open; a few words to the organisers are
    welcome but not needed, nobody counts on them yet."""
    tour = _tour(slug, request.user)
    own = _own_request(tour, request.user)
    if own is None or own.is_counted or own.is_invitation:
        return redirect(tour.get_absolute_url())
    _end(own, request, Match.STATUS_WITHDRAWN, request.POST.get("body", "").strip())
    messages.success(request, _("Your join request has been withdrawn."))
    return redirect(tour.get_absolute_url())


@login_required
@require_POST
def remove(request, slug, pk):
    """An organiser takes someone off the tour, always with a few words to them."""
    tour = _editable(slug, request.user)
    traveller = get_object_or_404(tour.travellers.select_related("match", "user"), pk=pk)
    if traveller.user_id == tour.organiser_id or traveller.match_id is None:
        raise PermissionDenied
    body = request.POST.get("body", "").strip()
    if not body:
        messages.error(request, _("Please write a few words to them why."))
        return redirect(f"{tour.get_absolute_url()}#travellers")
    _end(traveller, request, Match.STATUS_DECLINED, body)
    messages.success(request, _("%(name)s is no longer on the tour.") % {"name": traveller.user.name or traveller.user.email})
    return redirect(f"{tour.get_absolute_url()}#travellers")


def _end(traveller, request, status, body):
    """Take a traveller off the tour: their join request is withdrawn (they left, or took
    back a request still open) or declined (an organiser took them off), with the words
    to the other side. Someone added without a request is just removed."""
    match = traveller.match
    if match is None:
        traveller.delete()
        return
    with transaction.atomic():
        if traveller.is_organiser:
            traveller.is_organiser = False
            traveller.save(update_fields=["is_organiser"])
        MatchMessage.objects.create(match=match, sender=request.user, body=body, status_to=status)
        match.status = status
        match.responded_at = timezone.now()
        match.save()
    notify_match_response(match, actor=request.user, http_request=request, message=body)


# ── Inviting, and sharing the organiser role ────────────────────────

@login_required
def invite(request, slug):
    """An organiser invites someone to travel along: a match from them to the one
    invited, with the tour as target, and the traveller it would make. They count once
    they accept."""
    tour = _editable(slug, request.user)
    form = InviteForm(
        tour, request.POST or None, instance=Traveller(tour=tour), initial={"user": request.GET.get("user", "")},
    )
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            match = Match(
                from_user=request.user, recipient=form.cleaned_data["user"], message=form.cleaned_data["message"],
                location_type="",
            )
            match.target = tour
            match.save()
            traveller = form.save(commit=False)
            traveller.match = match
            traveller.save()
        notify_match_created(match, http_request=request)
        messages.success(request, _("Your invitation has been sent to %(name)s.") % {"name": _name(traveller.user)})
        return redirect(f"{tour.get_absolute_url()}#travellers")
    return render(request, "tours/invite.html", {
        "tour": tour, "form": form, "chosen": form.chosen_user(), "stops": tour.ordered_stops(),
        "pioneer_map_url": map_link(request.path, tour.get_match_location()[2]),
    })


@login_required
def api_people(request):
    """People whose name matches `q`, to invite onto a tour (organisers only): their
    name, picture and town."""
    tour = _editable(request.GET.get("tour", ""), request.user)
    q = (request.GET.get("q") or "").strip()
    if len(q) < 2:
        return JsonResponse({"results": []})
    from users.places import town

    on = [t.user_id for t in tour.travellers.select_related("match") if t.match_id is None or not t.match.is_closed]
    people = get_user_model().objects.filter(is_active=True, name__icontains=q).exclude(pk__in=on).order_by("name")[:8]
    return JsonResponse({"results": [
        {"id": person.pk, "name": person.name, "image": person.image.url if person.image else "",
         "place": town(person.location_name) or ""}
        for person in people
    ]})


def _name(user):
    return user.name or user.email


def _tell(user, actor, text, link):
    """An in-app notification without a match, in the reader's language."""
    from django.conf import settings
    from django.utils import translation

    from notifications.models import Notification

    with translation.override(user.language or settings.LANGUAGE_CODE):
        verb = str(text())
    Notification.objects.create(recipient=user, actor=actor, verb=verb[:255], link=link)


@login_required
@require_POST
def make_organiser(request, slug, pk):
    """Share the organiser role with someone on the tour."""
    tour = _editable(slug, request.user)
    traveller = get_object_or_404(tour.travellers.select_related("match", "user"), pk=pk)
    if not traveller.is_counted or traveller.is_organiser:
        return redirect(f"{tour.get_absolute_url()}#travellers")
    tour.make_organiser(traveller)
    _tell(traveller.user, request.user, lambda: _("%(actor)s made you an organiser of %(title)s") % {
        "actor": _name(request.user), "title": tour.title,
    }, tour.get_absolute_url())
    messages.success(request, _("%(name)s is an organiser now.") % {"name": _name(traveller.user)})
    return redirect(f"{tour.get_absolute_url()}#travellers")


@login_required
@require_POST
def hand_over(request, slug, pk):
    """The organiser the matches go to hands the tour over to another organiser."""
    tour = _editable(slug, request.user)
    if not (request.user.pk == tour.organiser_id or request.user.is_staff):
        raise PermissionDenied
    traveller = get_object_or_404(tour.travellers.select_related("match", "user"), pk=pk)
    if not traveller.is_counted or traveller.user_id == tour.organiser_id:
        return redirect(f"{tour.get_absolute_url()}#travellers")
    tour.hand_over(traveller)
    _tell(traveller.user, request.user, lambda: _("%(actor)s handed the tour %(title)s over to you") % {
        "actor": _name(request.user), "title": tour.title,
    }, tour.get_absolute_url())
    messages.success(request, _("You handed the tour over to %(name)s.") % {"name": _name(traveller.user)})
    return redirect(f"{tour.get_absolute_url()}#travellers")


# ── Offering a ride ─────────────────────────────────────────────────

@login_required
def ride(request):
    """Offer a ride: a tour from one meeting point to another on one day, published at
    once. The seats and the room for things are a vehicle the one offering drives; on a
    way without one (a train, on foot) the seats are how many come along."""
    from users.places import town

    data = request.POST or None
    form = RideForm(data)
    start = PlaceForm(data, prefix="from", label=_("From"))
    end = PlaceForm(data, prefix="to", label=_("To"))
    if request.method == "POST" and all([form.is_valid(), start.is_valid(), end.is_valid()]):
        ride = form.cleaned_data
        a, b = start.cleaned_data, end.cleaned_data
        with transaction.atomic():
            tour = Tour(
                title=f"{_short(town(a['location_name']))} → {_short(town(b['location_name']))}",
                description=ride["description"], travel_mode=ride["travel_mode"], organiser=request.user,
                open_to_join=True, published_at=timezone.now(),
            )
            driven = ride["travel_mode"] in (Tour.MODE_CAR, Tour.MODE_VAN)
            if not driven:
                tour.max_people = ride["seats"] + 1
            tour.save()
            for place, extra in ((a, {"leave_on": ride["day"], "leave_at": ride["leave_at"]}), (b, {"arrive_on": ride["day"]})):
                append_stop(Stop(
                    tour=tour, name=place["location_name"], location=place["location"], country=place["country"] or None,
                    **extra,
                ))
            if driven:
                vehicle = Vehicle.objects.create(
                    tour=tour, label=tour.get_travel_mode_display(), seats=ride["seats"], note=ride["room"],
                )
                vehicle.drivers.add(request.user)
            elif ride["room"]:
                tour.good_to_know = ride["room"]
                tour.save(update_fields=["good_to_know"])
        messages.success(request, _("Your ride is published. Others find it in the list of tours."))
        return redirect(tour.get_absolute_url())
    return render(request, "tours/ride_form.html", {"form": form, "start": start, "end": end})


def _short(place):
    """The first part of a place's name: "Kassel" of "Kassel, Hessen, Deutschland"."""
    return (place or "").split(",")[0].strip() or "?"


@login_required
def mine(request):
    """The tours one organises or travels on, and one's open join requests."""
    rows = []
    seen = set()
    for traveller in (
        Traveller.objects.filter(user=request.user)
        .select_related("tour", "match", "from_stop", "to_stop")
        .prefetch_related("tour__stops__event__community", "tour__stops__community")
        .order_by("-tour__updated_at")
    ):
        if traveller.tour_id in seen or (traveller.match_id and traveller.match.is_closed):
            continue
        seen.add(traveller.tour_id)
        rows.append({"tour": traveller.tour, "traveller": traveller, "stretch": _stretch_text(traveller)})
    page = paginate(request, rows)
    # What each card offers: an organiser sees the join requests waiting on their tours
    organised = [row["tour"].pk for row in page.object_list if row["traveller"].is_organiser]
    waiting = Counter(
        Match.objects.filter(
            content_type=ContentType.objects.get_for_model(Tour), object_id__in=[str(pk) for pk in organised],
            status=Match.STATUS_PENDING, traveller__user=F("from_user"),
        ).values_list("object_id", flat=True)
    )
    for row in page.object_list:
        row["waiting"] = waiting.get(str(row["tour"].pk), 0)
    return render(request, "tours/mine.html", {"page": page})


@login_required
def ask_host(request, slug, pk):
    """"Ask to host us" on a stop with a host: the days and
    the group come from the tour, the organisers tick what they help with and write a few
    lines. At an event where people just come, the tour only says it is coming."""
    from .visits import ask_host as send

    tour = _editable(slug, request.user)
    stop = _stop(tour, pk)
    if not stop.community_id or not stop.can_ask_host or stop.host.get_match_owner() is None:
        messages.info(request, _("This stop can't be asked to host you."))
        return redirect(tour.get_absolute_url())
    group = stop.group()
    people = max(stop.group_people(group), 1)
    form = HostForm(
        stop, people, request.POST or None, open_event=stop.joins_open_event,
        initial={"gift_circle": True} if request.GET.get("gift_circle") else None,
    )
    if request.method == "POST" and form.is_valid():
        # Asked again after a no to the stay, a gift-circle they agreed to stays agreed
        if form.cleaned_data.get("gift_circle") and stop.gift_circle_answer != stop.GIFT_CIRCLE_AGREED:
            stop.gift_circle_answer = stop.GIFT_CIRCLE_PROPOSED
        match = send(
            stop, request.user, message=form.cleaned_data["message"],
            stay_from=form.cleaned_data["stay_from"], stay_to=form.cleaned_data["stay_to"],
            contributions=form.chosen_needs(), practice_skills=form.chosen_skills(), http_request=request,
        )
        if stop.joins_open_event:
            messages.success(request, _("The tour is on the event's list."))
            return redirect(tour.get_absolute_url())
        messages.success(request, _("Your request has been sent to %(community)s!") % {"community": stop.community.name})
        return redirect(match.get_absolute_url())
    return render(request, "tours/ask_host.html", {
        "tour": tour, "stop": stop, "form": form, "group": group, "people": people,
    })


# ── Vehicles and what the tour still looks for ──────────────────────

@login_required
def needs(request, slug):
    """The tour's vehicles and what it still looks for, and the skills the hosts on
    the route look for that nobody on the tour has, each a click to add."""
    tour = _editable(slug, request.user)
    vehicles = VehicleFormSet(request.POST or None, request.FILES or None, instance=tour, prefix="vehicles")
    need_rows = TourNeedFormSet(request.POST or None, instance=tour, prefix="needs")
    if request.method == "POST" and vehicles.is_valid() and need_rows.is_valid():
        with transaction.atomic():
            vehicles.save()
            need_rows.save(commit=False)
            for need in need_rows.deleted_objects:
                need.delete()
            # Keep the needs in the order they were entered
            kept = [f for f in need_rows.forms if f.has_changed() or f.instance.pk]
            for order, need_form in enumerate(f for f in kept if f not in need_rows.deleted_forms):
                need = need_form.save(commit=False)
                need.tour = tour
                need.order = order
                need.save()
                need_form.save_category(need)
            tour.touch()
        messages.success(request, _("Saved."))
        return redirect(tour.url("needs"))
    own_vehicles = Listing.objects.with_driver().current().filter(owner=request.user, community=None).exclude(
        pk__in=tour.vehicles.exclude(listing=None).values("listing"),
    )
    return render(request, "tours/needs.html", {
        "tour": tour, "vehicles": vehicles, "formset": need_rows, "gaps": matching.gaps(tour),
        "own_vehicles": own_vehicles,
    })


@login_required
@require_POST
def needs_vehicle(request, slug):
    """Add the vehicle one offers with oneself at the wheel, as it is on the offer."""
    tour = _editable(slug, request.user)
    listing = get_object_or_404(
        Listing.objects.with_driver(), pk=request.POST.get("listing"), owner=request.user, community=None,
    )
    if not tour.vehicles.filter(listing=listing).exists():
        Vehicle.from_offer(tour, listing)
        tour.touch()
        messages.success(request, _("Added: %(vehicle)s") % {"vehicle": listing.display_title})
    return redirect(tour.url("needs"))


@login_required
@require_POST
def needs_add(request, slug):
    """Add skills the hosts on the route look for to what the tour looks for."""
    tour = _editable(slug, request.user)
    gaps = {skill.pk: skill for skill, _labels in matching.gaps(tour)}
    ids = request.POST.getlist("all") if request.GET.get("all") else request.POST.getlist("skill")
    chosen = [gaps[pk] for pk in map(int, filter(str.isdigit, ids)) if pk in gaps]
    for skill in chosen:
        matching.add_need(tour, skill)
    if chosen:
        tour.touch()
        messages.success(request, _("Added to what you look for: %(skills)s") % {
            "skills": ", ".join(skill.get_name() for skill in chosen),
        })
    return redirect(tour.url("needs") + "#gaps")


# ── Gifts that travel along ─────────────────────────────────────────

def _on_tour(tour, user):
    """Whether `user` travels on the tour (or organises it): they see what could travel
    along, take it up and keep the packing list."""
    return tour.can_edit(user) or any(t.user_id == user.pk for t in tour.counted_travellers())


def _travelling(slug, user):
    tour = _tour(slug, user)
    if not _on_tour(tour, user):
        raise PermissionDenied
    return tour


def _deliveries_of(tour):
    return _delivery_rows(tour.deliveries.all())


def _pairs(tour, user, stops=None):
    """What could travel along, each with ready-made messages for `user` to change."""
    pairs = deliveries_module.delivery_suggestions(tour, stops)
    people = get_user_model().objects.in_bulk({pk for pair in pairs for pk in pair.bringers})
    for pair in pairs:
        pair.to_giver, pair.to_receiver = deliveries_module.default_messages(tour, pair)
        pair.ask_giver = pair.asks_giver(user)
        # Who else could take it, when `user` can't
        pair.others = [people[pk] for pk in pair.bringers if pk != user.pk and pk in people]
    return pairs


def _back(request, tour, anchor):
    """Back to the planner or the deliveries page, where it was asked from."""
    back = request.POST.get("next")
    if back not in (tour.url("plan"), tour.url("deliveries")):
        back = tour.url("deliveries")
    return redirect(back + anchor)


def _delivery_rows(deliveries):
    """Taken up (not set aside), with what their status, ends and links need."""
    return list(
        deliveries.active().select_related(
            "offer__owner", "offer__community__ambassador", "offer__event", "wish__owner", "wish__community__ambassador",
            "wish__event", "wish__tour", "pickup_stop__community", "pickup_stop__event", "dropoff_stop__community",
            "dropoff_stop__event", "bringer", "pickup_match", "handover_match",
        )
    )


@login_required
def deliveries(request, slug):
    """What could travel along with the tour, what waits for answers, and the packing
    list: what to pick up and hand over at each stop."""
    tour = _travelling(slug, request.user)
    stops = tour.ordered_stops()
    # Organisers find what could travel along in the planner
    can_plan = tour.can_edit(request.user)
    pairs = [] if can_plan else _pairs(tour, request.user, stops)
    rows = _deliveries_of(tour)
    for row in rows:
        row.mine = row.can_act(request.user)
    waiting = [d for d in rows if d.status in (Delivery.STATUS_ASKED, Delivery.STATUS_FELL_THROUGH)]
    return render(request, "tours/deliveries.html", {
        "tour": tour,
        "pairs": pairs,
        "can_plan": can_plan,
        "waiting": waiting,
        "packing": deliveries_module.packing_list(tour, rows, stops),
    })


@login_required
@require_POST
def delivery_take(request, slug):
    """"I'll take it": the matches with the giver and the receiver, with the messages
    and how much as the bringer set them."""
    tour = _travelling(slug, request.user)
    pair = deliveries_module.find(tour, request.POST.get("pair", ""))
    if pair is None or not pair.can_take(request.user):
        messages.error(request, _("This can't travel with you any more."))
        return _back(request, tour, "#could-travel")
    form = DeliveryForm(request.POST, pair=pair, ask_giver=pair.asks_giver(request.user))
    if not form.is_valid():
        messages.error(request, _("Please check how much you take along."))
        return _back(request, tour, f"#pair-{pair.key.replace(':', '-')}")
    deliveries_module.take(
        tour, pair, request.user, quantity=form.cleaned_data["quantity"],
        to_giver=form.cleaned_data["to_giver"], to_receiver=form.cleaned_data["to_receiver"], http_request=request,
    )
    messages.success(request, _("Asked. Once both sides agree, it is on your packing list."))
    return _back(request, tour, "#could-travel")


@login_required
@require_POST
def delivery_dismiss(request, slug):
    """"Not this": the pair isn't suggested on this tour again."""
    tour = _travelling(slug, request.user)
    pair = deliveries_module.find(tour, request.POST.get("pair", ""))
    if pair is not None:
        deliveries_module.dismiss(tour, pair, request.user)
    return _back(request, tour, "#could-travel")


def _delivery(tour, pk, user):
    delivery = get_object_or_404(tour.deliveries.active().select_related("offer", "wish", "bringer"), pk=pk)
    if not delivery.can_act(user):
        raise PermissionDenied
    return delivery


@login_required
@require_POST
def delivery_picked_up(request, slug, pk):
    tour = _travelling(slug, request.user)
    delivery = _delivery(tour, pk, request.user)
    if delivery.can_pick_up:
        deliveries_module.picked_up(delivery)
    return redirect(tour.url("deliveries") + "#packing")


@login_required
@require_POST
def delivery_handed_over(request, slug, pk):
    tour = _travelling(slug, request.user)
    delivery = _delivery(tour, pk, request.user)
    if delivery.can_hand_over:
        deliveries_module.handed_over(delivery)
        messages.success(request, _("Handed over. Thank you for bringing it!"))
    return redirect(tour.url("deliveries") + "#packing")


@login_required
@require_POST
def delivery_withdraw(request, slug, pk):
    """One side said no: the bringer takes their request to the other side back."""
    tour = _travelling(slug, request.user)
    delivery = _delivery(tour, pk, request.user)
    if deliveries_module.withdraw_other(delivery, request.user, http_request=request) is not None:
        messages.success(request, _("Your request has been withdrawn."))
    return redirect(tour.url("deliveries") + "#waiting")
