from collections import Counter
from datetime import datetime as _dt

from django.contrib import messages as flash
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.contrib.contenttypes.models import ContentType
from django.db.models import Count, Q
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils import timezone
from django.utils.translation import gettext_lazy as _, pgettext_lazy

from django.views.decorators.http import require_POST

from dashboard_lists import Choice, paginate, query_url
from gift_economy.gifts.models import Listing

from .emails import notify_match_message, notify_match_response, read_action_token, read_suggestions_unsubscribe_token
from .forms import MatchMessageForm
from .models import Loan, Match, MatchMessage, Suggestion, joining_q, loan_span, stay_q, talked_over_elsewhere_q

# What the matches page can show, by its "type" query param: gifts (things) and skills
# (and knowledge and helping hands) together on one page (with suggestions first),
# volunteer visits on their own.
_TYPES = {
    "gift": {"kinds": Listing.THING_KINDS, "title": _("Gifts"), "icon": "fa fa-gift"},
    "skills": {"kinds": Listing.SKILL_KINDS, "title": _("Skills"), "icon": "fa fa-graduation-cap"},
}
_VOLUNTEER = {
    "title": _("Volunteer Visits"), "icon": "fa-solid fa-campground", "empty": _("No volunteer visits yet."),
}
# Asking to become a member of a community (the membership is the target)
_MEMBERS = {
    "title": _("Membership applications"), "icon": "fa-solid fa-door-open", "empty": _("No membership applications yet."),
}
# Asking to join a tour (the tours app is the target; matches doesn't import it)
TOUR_APP_LABEL = "tours"
_TOURS = {
    "title": _("Join requests"), "icon": "fa-solid fa-route", "empty": _("No join requests yet."),
}

_OPEN = (Match.STATUS_PENDING, Match.STATUS_COUNTER)
_STATUS_FILTERS = {
    "open":     (pgettext_lazy("match status", "Open"), _OPEN),
    "accepted": (_("Accepted"), (Match.STATUS_ACCEPTED,)),
    "declined": (_("Declined"), (Match.STATUS_DECLINED,)),
    "withdrawn": (_("Withdrawn"), (Match.STATUS_WITHDRAWN,)),
    "all":      (_("All"), None),
}


def _with_details(matches):
    return matches.select_related("content_type", "from_user", "recipient").prefetch_related("target")


def _listing_matches(kinds=None):
    """Matches about an offer or a wish, of these kinds (all without)."""
    matches = Match.objects.filter(content_type__app_label="gifts")
    if kinds:
        matches = matches.filter(object_id__in=Listing.objects.filter(kind__in=kinds).values("pk"))
    return _with_details(matches)


def _stays():
    return _with_details(Match.objects.filter(stay_q()).exclude(talked_over_elsewhere_q()).exclude(joining_q()))


# ── Matches page ───────────────────────────────────────────────────────────────

@login_required
def matches_list(request):
    """Gifts and skills on one page: first the suggestions (what fits their wishes, offers
    and skills; a match once someone asks), then the requests received and sent, all
    filtered by ?type=gift|skills. ?type=volunteer: the volunteer visits, on their own."""
    kind = request.GET.get("type", "")
    if kind == "volunteer":
        return _volunteer_visits(request)
    if kind == "members":
        return _membership_applications(request)
    if kind == "tours":
        return _join_requests(request)
    if kind not in _TYPES:
        kind = ""
    user = request.user
    kinds = _TYPES[kind]["kinds"] if kind else None

    suggestions = _suggestions_of(user)
    if kind:
        suggestions = suggestions.filter(kind=kind)
    boxes = {
        "received": _listing_matches(kinds).filter(recipient=user),
        "sent":     _listing_matches(kinds).filter(from_user=user),
    }
    counts = {"suggestions": suggestions.count(), **{key: matches.count() for key, matches in boxes.items()}}
    # New suggestions; requests to answer (the owner answers a request, the requester a
    # counter-proposal)
    waiting = {
        "suggestions": suggestions.filter(seen_at=None).count(),
        "received":    boxes["received"].filter(status=Match.STATUS_PENDING).count(),
        "sent":        boxes["sent"].filter(status=Match.STATUS_COUNTER).count(),
    }
    box = request.GET.get("box")
    if box not in counts:
        box = "suggestions"
    tabs = [
        Choice(label, query_url(request, box=key, status=None), key == box, counts[key], waiting[key])
        for key, label in (("suggestions", _("Suggestions")), ("received", _("Requests to you")), ("sent", _("Your requests")))
    ]
    types = [
        Choice(label, query_url(request, type=key or None, status=None), key == kind)
        for key, label in (("", _("All")), ("gift", _("Gifts")), ("skills", _("Skills")))
    ]
    context = {"request_type": kind, "types": types, "tabs": tabs, "box": box}

    if box == "suggestions":
        page = paginate(request, suggestions)
        shown = _shown(page.object_list)
        return render(request, "matches/matches_list.html", {
            **context, "page": page, "suggestions": shown, "new_ids": _mark_seen(user, shown),
        })
    return render(request, "matches/matches_list.html", {
        **context, **_requests(request, boxes[box]), "show_from": box == "received",
        "empty": _("No requests yet."),
    })


def _requests(request, matches):
    """A page of matches filtered by status, with the status filters."""
    by_status = dict(matches.order_by().values_list("status").annotate(n=Count("pk")))
    status = request.GET.get("status")
    if status not in _STATUS_FILTERS:
        status = "open" if any(by_status.get(s) for s in _OPEN) else "all"
    filters = [
        Choice(
            label, query_url(request, status=key), key == status,
            sum(by_status.values()) if statuses is None else sum(by_status.get(s, 0) for s in statuses),
        )
        for key, (label, statuses) in _STATUS_FILTERS.items()
    ]
    statuses = _STATUS_FILTERS[status][1]
    if statuses is not None:
        matches = matches.filter(status__in=statuses)
    return {"filters": filters if by_status else [], "page": paginate(request, matches)}


def _volunteer_visits(request):
    """Volunteer stays and help with events, received and sent."""
    return _received_and_sent(request, _stays(), "volunteer", _VOLUNTEER)


def _membership_applications(request):
    """Asking to become a member of a community, received (as its ambassador) and sent."""
    return _received_and_sent(request, _with_details(_applications()), "members", _MEMBERS)


def _applications():
    return Match.objects.filter(content_type__app_label="communities", content_type__model="membership")


def _received_and_sent(request, matches, request_type, kind):
    """Requests to a community, received and sent. Only ambassadors receive them, so the
    others (who never did) see just their own requests."""
    user = request.user
    boxes = {
        "received": matches.filter(recipient=user),
        "sent":     matches.filter(from_user=user),
    }
    if not user.ambassador_of.exists() and not boxes["received"].exists():
        del boxes["received"]
    # The owner answers a request, the requester a counter-proposal
    answers = {"received": Match.STATUS_PENDING, "sent": Match.STATUS_COUNTER}
    waiting = {key: matches.filter(status=answers[key]).count() for key, matches in boxes.items()}
    counts = {key: matches.count() for key, matches in boxes.items()}
    box = request.GET.get("box")
    if box not in boxes:
        # Open on the tab that needs you, otherwise on the one that has anything
        box = next((key for key in boxes if waiting[key]), None) \
            or next((key for key in boxes if counts[key]), next(iter(boxes)))
    tabs = [
        Choice(label, query_url(request, box=key, status=None), key == box, counts[key], waiting[key])
        for key, label in (("received", _("Requests to you")), ("sent", _("Your requests")))
        if key in boxes
    ]
    return render(request, "matches/matches_list.html", {
        "request_type": request_type, "kind": kind, "tabs": tabs, "box": box,
        **_requests(request, boxes[box]), "show_from": box == "received", "empty": kind["empty"],
    })


def _join_requests(request):
    """Requests to join a tour: received (as an organiser) and sent."""
    user = request.user
    tours = _with_details(Match.objects.filter(content_type__app_label=TOUR_APP_LABEL))
    boxes = {"received": tours.filter(_tours_received(user)).distinct(), "sent": tours.filter(from_user=user)}
    # Tours that fit them, first
    suggestions = _suggestions_of(user).filter(kind=Suggestion.KIND_TOURS)
    waiting = {
        "suggestions": suggestions.filter(seen_at=None).count(),
        "received": boxes["received"].filter(status=Match.STATUS_PENDING).count(), "sent": 0,
    }
    counts = {"suggestions": suggestions.count(), **{key: matches.count() for key, matches in boxes.items()}}
    box = request.GET.get("box")
    if box not in counts:
        if waiting["received"]:
            box = "received"
        elif waiting["suggestions"] or not (counts["received"] or counts["sent"]):
            box = "suggestions"
        else:
            box = "received" if counts["received"] and not counts["sent"] else "sent"
    tabs = [
        Choice(label, query_url(request, box=key, status=None), key == box, counts[key], waiting[key])
        for key, label in (("suggestions", _("Suggestions")), ("received", _("Requests to you")), ("sent", _("Your requests")))
    ]
    context = {"request_type": "tours", "kind": _TOURS, "tabs": tabs, "box": box}
    if box == "suggestions":
        page = paginate(request, suggestions)
        shown = _shown(page.object_list)
        return render(request, "matches/matches_list.html", {
            **context, "page": page, "suggestions": shown, "new_ids": _mark_seen(user, shown),
        })
    return render(request, "matches/matches_list.html", {
        **context, **_requests(request, boxes[box]), "show_from": box == "received", "empty": _TOURS["empty"],
    })


def _tours_received(user):
    """The join requests to `user`, also those they answer for the one they are addressed
    to (a tour's other organisers): a Q on Match."""
    received = Q(recipient=user)
    for content_type in ContentType.objects.filter(app_label=TOUR_APP_LABEL):
        answered_by = getattr(content_type.model_class(), "matches_answered_by", None)
        if answered_by is not None:
            received |= answered_by(user)
    return received


def waiting_counts(user):
    """What waits for `user` to answer, by page, as the pages count it in their tabs:
    requests to them still open, and counter-proposals to their own requests. The menus
    show them as badges."""
    def waiting(matches, received=None):
        received = Q(recipient=user) if received is None else received
        return matches.filter(
            Q(received, status=Match.STATUS_PENDING) | Q(from_user=user, status=Match.STATUS_COUNTER),
        ).distinct().count()

    counts = {
        "matches": waiting(Match.objects.filter(content_type__app_label="gifts")),
        "volunteer": waiting(Match.objects.filter(stay_q()).exclude(talked_over_elsewhere_q()).exclude(joining_q())),
        "events": waiting(Match.objects.filter(joining_q())),
        "members": waiting(_applications()),
        "tours": waiting(Match.objects.filter(content_type__app_label=TOUR_APP_LABEL), _tours_received(user)),
    }
    return {**counts, "any": any(counts.values())}


# ── Match detail ────────────────────────────────────────────────────────────────

def _parse_loan(data):
    """(start, end) of the days, or hours, a counter-proposal suggests for a loan; None if
    there is no first day, or it would come back before it is borrowed."""
    from datetime import date, time
    def parse(kind, raw):
        try:
            return kind.fromisoformat(raw) if raw else None
        except ValueError:
            return None
    first = parse(date, data.get("counter_stay_from", ""))
    if first is None:
        return None
    starts_at, ends_at = loan_span(
        first, parse(date, data.get("counter_stay_to", "")),
        parse(time, data.get("counter_from_time", "")), parse(time, data.get("counter_to_time", "")),
    )
    return (starts_at, ends_at) if ends_at > starts_at else None


def _parse_day(raw):
    """A day from a date input, as an aware datetime at its start; None if blank or invalid."""
    try:
        day = _dt.fromisoformat(raw) if raw else None
    except ValueError:
        return None
    return timezone.make_aware(day) if day and timezone.is_naive(day) else day


@login_required
def match_detail(request, pk):
    match = get_object_or_404(
        Match.objects.select_related("content_type", "from_user", "recipient"), pk=pk
    )
    target = match.target
    if target is None:
        raise Http404
    # A target may have it talked over elsewhere for now (a membership application's visit)
    elsewhere = getattr(target, "match_redirect", lambda match: "")(match)
    if elsewhere:
        return redirect(elsewhere)

    # Only the two sides act on a match; staff may open it too. A target may let others
    # answer for its owner (a tour's other organisers)
    answers_for_owner = request.user.is_authenticated and getattr(
        target, "can_answer_match", lambda user, match: False,
    )(request.user, match)
    is_party = request.user in (match.from_user, match.recipient) or answers_for_owner
    if not (is_party or request.user.is_staff):
        raise Http404
    if request.method == "POST" and not is_party:
        raise PermissionDenied

    is_requester = request.user == match.from_user
    is_owner     = request.user == match.recipient or (answers_for_owner and not is_requester)

    thread = list(match.thread.select_related("sender").all())
    latest_status_msg  = None
    latest_counter_msg = None
    for msg in reversed(thread):
        if msg.status_to and latest_status_msg is None:
            latest_status_msg = msg
        if msg.status_to == Match.STATUS_COUNTER and latest_counter_msg is None:
            latest_counter_msg = msg
        if latest_status_msg and latest_counter_msg:
            break

    # Whoever didn't make the latest proposal decides on it: the owner on a request (and
    # may change their mind later), the other side on a counter-proposal
    if match.status == Match.STATUS_WITHDRAWN:
        can_decide = False
    elif match.status == Match.STATUS_COUNTER and latest_status_msg is not None:
        can_decide = is_party and latest_status_msg.sender_id != request.user.pk
    else:
        can_decide = is_owner
    # Both sides may propose another time or place (for a stay: other dates), until it is
    # declined or withdrawn; also after it was accepted, which the other side then answers.
    # Who just comes to an open event changes nothing here: they take it back and come
    # again with other days.
    # Whether the viewer sees what the other side has to offer (match_person), and can
    # ask for some of it along with the match (match_extras). A target says so for
    # everyone (an attribute) or per viewer (a method taking the user and the match)
    def target_says(name):
        value = getattr(target, name, True)
        return value(request.user, match) if callable(value) else value

    shows_person = target_says("match_person")
    can_ask_extras = shows_person and is_party and target_says("match_extras")
    can_counter = getattr(target, "match_counter", True) and (
        (is_owner and match.status != Match.STATUS_WITHDRAWN)
        or (is_requester and not match.is_closed and not match.is_coming)
    )
    # The one who asked can take it back, also after it was accepted
    can_withdraw = is_requester and not match.is_closed

    if request.method == "POST":
        action = request.POST.get("action", "message")

        if action == "message":
            body = request.POST.get("body", "").strip()
            if body:
                MatchMessage.objects.create(match=match, sender=request.user, body=body)
                notify_match_message(match, sender=request.user, message=body, http_request=request)
            return redirect(match.get_absolute_url())

        if action == "extras" and can_ask_extras:
            # Ask for more of the other side's gifts and skills as part of this exchange
            other = match.recipient if is_requester else match.from_user
            options = {
                option.pk: option
                for option in (Listing.objects.of(other).filter(type=Listing.TYPE_OFFER).select_related("skill") if other else [])
            }
            options.pop(match.object_id, None)  # what the exchange is about stays part of it
            asked = [options[pk] for pk in request.POST.getlist("listing") if pk in options]
            had = set(match.listings.values_list("pk", flat=True))
            new = [option for option in asked if option.pk not in had]
            match.listings.remove(*[pk for pk in had if pk in options and options[pk] not in asked])
            match.listings.add(*asked)
            if new:
                body = _("Also asked for: %(things)s") % {"things": ", ".join(option.display_title for option in new)}
                MatchMessage.objects.create(match=match, sender=request.user, body=body)
                notify_match_message(match, sender=request.user, message=body, http_request=request)
            flash.success(request, _("Saved what is part of this exchange."))
            return redirect(f"{match.get_absolute_url()}#person")

        if action in ("accept", "decline") and can_decide:
            new_status = {"accept": Match.STATUS_ACCEPTED, "decline": Match.STATUS_DECLINED}[action]
            with transaction.atomic():
                if new_status == Match.STATUS_ACCEPTED:
                    # A target may refuse it now (a tour with no room left on the stretch)
                    error = getattr(target, "match_accept_error", lambda match: "")(match)
                    if error:
                        flash.error(request, error)
                        return redirect(match.get_absolute_url())
                if new_status == Match.STATUS_DECLINED:
                    # A target may want more said first (the part to fill in of a text)
                    error = getattr(target, "match_decline_error", lambda match, data: "")(match, request.POST)
                    if error:
                        flash.error(request, error)
                        return redirect(f"{match.get_absolute_url()}?decline=1#compose")
                if new_status == Match.STATUS_ACCEPTED and match.takes_loan_days and match.loan_period()[0]:
                    # The agreed time is the loan's from now on; a tool is lent once at a time
                    starts_at, ends_at = match.loan_period()
                    if target.lends_out and not target.is_free(starts_at, ends_at, exclude_match=match):
                        flash.error(request, _("It is already lent on some of these days. Propose other days instead."))
                        return redirect(match.get_absolute_url())
                    if match.is_loan:
                        match.loan.starts_at, match.loan.ends_at = starts_at, ends_at
                        match.loan.save()
                    else:
                        # Its days were left open: the loan starts with them
                        Loan.objects.create(match=match, starts_at=starts_at, ends_at=ends_at)
                body = request.POST.get("body", "").strip()
                answer = MatchMessage(match=match, sender=request.user, body=body, status_to=new_status)
                if new_status == Match.STATUS_ACCEPTED and match.is_community_stay:
                    # The agreed days stand with the acceptance, the latest word on them
                    answer.counter_stay_from, answer.counter_stay_to = match.stay_period()
                answer.save()
                match.status       = new_status
                match.responded_at = timezone.now()
                match.save()
                # A target may go on from here (a membership application: to the visit,
                # or straight to being a member, as the one accepting chose)
                if new_status == Match.STATUS_ACCEPTED and hasattr(target, "match_accepted"):
                    target.match_accepted(match, request.POST)
                if new_status == Match.STATUS_DECLINED and hasattr(target, "match_declined"):
                    target.match_declined(match, request.POST)
            notify_match_response(match, actor=request.user, http_request=request, message=body)
            flash.success(request, _("Response sent."))
            return redirect(match.get_absolute_url())

        if action == "withdraw" and can_withdraw:
            body = request.POST.get("body", "").strip()
            if match.status == Match.STATUS_ACCEPTED and not body:
                # They were expected: a few words, so the other side isn't left guessing
                flash.error(request, _("Please write a few words why, they were counting on you."))
                return redirect(f"{match.get_absolute_url()}#compose")
            MatchMessage.objects.create(match=match, sender=request.user, body=body, status_to=Match.STATUS_WITHDRAWN)
            match.status       = Match.STATUS_WITHDRAWN
            match.responded_at = timezone.now()
            match.save()
            notify_match_response(match, actor=request.user, http_request=request, message=body)
            flash.success(request, _("Your request has been withdrawn."))
            return redirect(match.get_absolute_url())

        if action == "counter" and can_counter:
            msg = MatchMessage(
                match=match, sender=request.user,
                body=request.POST.get("body", "").strip(),
                status_to=Match.STATUS_COUNTER,
            )
            if match.is_community_stay:
                # The stay is at the community, so only the dates can change.
                msg.counter_stay_from = _parse_day(request.POST.get("counter_stay_from", ""))
                msg.counter_stay_to   = _parse_day(request.POST.get("counter_stay_to", ""))
                if not (msg.counter_stay_from or msg.counter_stay_to):
                    flash.error(request, _("Please suggest when the stay could start or end."))
                    return redirect(match.get_absolute_url())
                if msg.counter_stay_from and msg.counter_stay_to and msg.counter_stay_to < msg.counter_stay_from:
                    flash.error(request, _("The stay can't end before it starts."))
                    return redirect(match.get_absolute_url())
            else:
                if match.takes_loan_days:
                    # Other days or hours to borrow it, and maybe another place to pick it up
                    span = _parse_loan(request.POST)
                    if span is None:
                        flash.error(request, _("It can't come back before it is borrowed."))
                        return redirect(match.get_absolute_url())
                    msg.counter_stay_from, msg.counter_stay_to = span
                msg.counter_location_type = request.POST.get("counter_location_type", "")
                msg.counter_location      = request.POST.get("counter_location", "")
                if msg.counter_location_type == Match.LOC_ONLINE:
                    # Online is no place
                    msg.counter_location = ""
                try:
                    msg.counter_lat = float(request.POST.get("counter_lat") or "")
                except (ValueError, TypeError):
                    msg.counter_lat = None
                try:
                    msg.counter_lon = float(request.POST.get("counter_lon") or "")
                except (ValueError, TypeError):
                    msg.counter_lon = None
                if msg.counter_location_type == Match.LOC_ONLINE:
                    msg.counter_lat = msg.counter_lon = None
                raw_dt = request.POST.get("counter_date", "")
                try:
                    msg.counter_date = _dt.fromisoformat(raw_dt) if raw_dt else None
                except ValueError:
                    msg.counter_date = None
            msg.save()
            match.status       = Match.STATUS_COUNTER
            match.responded_at = timezone.now()
            match.save()
            notify_match_response(match, actor=request.user, http_request=request, message=msg.body, counter=msg)
            flash.success(request, _("Counter-proposal sent."))
            return redirect(match.get_absolute_url())

    attached_verb = match.attached_verb
    # A skill or knowledge both share from afar: they agree on a time here and start an
    # online skill-sharing from the suggestion between them
    skill_sharing = None
    other_party = match.recipient if is_requester else match.from_user
    if is_party and other_party is not None and isinstance(target, Listing) and target.from_afar:
        skill_sharing = next((
            suggestion for suggestion in request.user.suggestions.filter(other_user=other_party, dismissed_at=None)
            if suggestion.starts_skill_sharing
        ), None)
    return render(request, "matches/match_detail.html", {
        "skill_sharing":        skill_sharing,
        "match":                match,
        # Volunteer visits, join requests and asking to join an event have their own place
        # in the sidebar and breadcrumb (an event says which)
        "request_type":         (
            (getattr(target, "match_request_type", "") or "volunteer") if match.is_community_stay
            else "tours" if match.content_type.app_label == TOUR_APP_LABEL else ""
        ),
        # What the target shows about the match itself (a tour: the stretch and people)
        "summary_template":     getattr(target, "get_match_summary_template", lambda: "")(),
        "target":               target,
        "is_owner":             is_owner,
        "is_requester":         is_requester,
        "is_party":             is_party,
        "thread":               thread,
        "latest_status_msg":    latest_status_msg,
        "latest_counter_msg":   latest_counter_msg,
        # Said to the one who asked, it isn't "your offer"
        "match_verb":           (
            _("is coming to") if match.is_coming
            # What is attached to the match (a tour visit) may say it better
            else attached_verb if attached_verb
            else target.get_match_verb(own=False) if is_requester and isinstance(target, Listing)
            else target.get_match_verb()
        ),
        "can_decide":           can_decide,
        # More than one way to accept it (a membership application: invite to visit, or make member)
        "accept_choices":       getattr(target, "match_accept_choices", lambda: [])() if can_decide else [],
        # What comes with declining (a membership application: texts to start from)
        "decline_fields":       getattr(target, "match_decline_fields", lambda: "")() if can_decide else "",
        "declining":            request.GET.get("decline") == "1",
        # And what its no is called in the thread, instead of a red "Declined"
        "decline_label":        getattr(target, "match_declined_label", lambda: None)(),
        # What the target adds to a message in the thread (a membership application: the visit)
        "answer_template":      getattr(target, "match_answer_template", ""),
        # Buttons the target adds to the answer form's (a membership application: "Make member" while visiting)
        "actions_template":     getattr(target, "match_actions_template", ""),
        "can_counter":          can_counter,
        "can_withdraw":         can_withdraw,
        "proposed_place":       _proposed_place(match, request.user, latest_counter_msg) if can_counter else None,
        # The time proposed last, to start a counter-proposal from
        "proposed_loan":        Loan(starts_at=match.loan_period()[0], ends_at=match.loan_period()[1]) if match.loan_period()[0] else None,
        # The other side's only roughly until accepted (Match.place_of)
        "my_place":             match.place_of(request.user, viewer=request.user),
        "your_place":           match.place_of(match.recipient if is_requester else match.from_user),
        "message_form":         MatchMessageForm(),
        # Online only for a skill or knowledge, or where it was proposed so
        "loc_choices":          [
            choice for choice in Match.LOC_CHOICES if choice[0] != Match.LOC_ONLINE or match.can_be_online
        ],
        "person":               _person(match.recipient if is_requester else match.from_user) if shows_person else None,
        "can_ask_extras":       can_ask_extras,
        "asked_listing_ids":    {listing.pk for listing in match.listings.all()},
    })


def _proposed_place(match, viewer, latest_counter):
    """The place a counter-proposal starts from: the one proposed last (by a
    counter-proposal, else by the request), as the viewer sees it ("my place" of the other
    side is "your place"): {"type", "lat", "lon", "name"}."""
    if latest_counter is not None and latest_counter.counter_location_type:
        proposer, loc_type, name = latest_counter.sender, latest_counter.counter_location_type, latest_counter.counter_location
        lat, lon = latest_counter.counter_location_coords()
    else:
        proposer, loc_type, name = match.from_user, match.location_type, match.proposed_location
        lat, lon = match.location_coords()
    if proposer != viewer and loc_type in (Match.LOC_MY_PLACE, Match.LOC_YOUR_PLACE):
        loc_type = Match.LOC_YOUR_PLACE if loc_type == Match.LOC_MY_PLACE else Match.LOC_MY_PLACE
    return {"type": loc_type or Match.LOC_MY_PLACE, "lat": lat, "lon": lon, "name": name}


def _person(user):
    """What the other side brings: their skills (with level and how many references), the
    gifts they offer (they might bring them along) and the communities they look after."""
    if user is None:
        return None
    from django.contrib.contenttypes.models import ContentType
    from gift_economy.references.models import Reference

    offers = Listing.objects.of(user).filter(type=Listing.TYPE_OFFER).select_related("skill")
    skills = sorted(offers.filter(kind=Listing.KIND_SKILL), key=lambda listing: listing.display_title)
    references = Counter(Reference.objects.filter(
        content_type=ContentType.objects.get_for_model(Listing),
        object_id__in=[str(skill.pk) for skill in skills],
    ).values_list("object_id", flat=True))
    for skill in skills:
        skill.reference_count = references[str(skill.pk)]
    return {
        "user": user,
        "skills": skills,
        "offers": list(offers.exclude(kind=Listing.KIND_SKILL).order_by("-updated_at")),
        "communities": user.member_communities(),
    }


# ── Email token action (no login required) ────────────────────────────────────

def email_action(request, token):
    """Accept or decline any match via signed link in email — no login required."""
    try:
        payload = read_action_token(token)
    except signing.BadSignature:
        return HttpResponseBadRequest("Invalid or expired link.")

    match  = get_object_or_404(Match, pk=payload["id"])
    action = payload["action"]

    if match.status != Match.STATUS_PENDING:
        flash.info(request, _("This interest has already been responded to."))
        return redirect(match.get_absolute_url())

    target = match.target
    if action == "decline" and getattr(target, "match_decline_fields", lambda: "")():
        # Saying no to it takes a few words first: the match page, with its texts
        return redirect(f"{match.get_absolute_url()}?decline=1#compose")
    if action == "accept" and getattr(target, "match_accept_choices", lambda: [])():
        # Saying yes is a choice between several ways, made on the match page
        return redirect(f"{match.get_absolute_url()}#compose")
    if action == "accept" and match.is_loan and target is not None and target.lends_out and not target.is_free(
        match.loan.starts_at, match.loan.ends_at, exclude_match=match,
    ):
        flash.error(request, _("It is already lent on some of these days. Propose other days instead."))
        return redirect(match.get_absolute_url())

    actor = match.recipient
    with transaction.atomic():
        # A target may refuse it now (a tour with no room left on the stretch)
        error = getattr(target, "match_accept_error", lambda match: "")(match) if action == "accept" else ""
        if error:
            flash.error(request, error)
            return redirect(match.get_absolute_url())
        match.status       = Match.STATUS_ACCEPTED if action == "accept" else Match.STATUS_DECLINED
        match.responded_at = timezone.now()
        match.save(update_fields=["status", "responded_at"])
        answer = MatchMessage(match=match, sender=actor, body="", status_to=match.status)
        if match.status == Match.STATUS_ACCEPTED and match.is_community_stay:
            answer.counter_stay_from, answer.counter_stay_to = match.stay_period()
        answer.save()
        if action == "accept" and hasattr(target, "match_accepted"):
            target.match_accepted(match)
    notify_match_response(match, actor=actor, http_request=request)

    return render(request, "matches/email_action_done.html", {
        "action": action,
        "match": match,
        "actor": actor,
        "title": match.target.get_match_display_name() if match.target else "",
        "detail_url": match.get_absolute_url(),
    })


# ── Suggestions ────────────────────────────────────────────────────────────────

def _suggestions_of(user):
    return (
        Suggestion.objects.shown_to(user)
        .select_related("own_type", "other_type", "other_user")
        .prefetch_related("own", "other")
    )


def _shown(suggestions):
    # Things deleted since are left out (their suggestions go with them, this is a safety net)
    return [s for s in suggestions if s.other is not None and s.own is not None]


def _mark_seen(user, shown):
    """Mark the shown suggestions as seen; returns the ids of those that were new."""
    new_ids = {s.pk for s in shown if s.seen_at is None}
    user.suggestions.filter(pk__in=new_ids).update(seen_at=timezone.now())
    return new_ids


@login_required
@require_POST
def dismiss_suggestion(request, pk):
    suggestion = get_object_or_404(Suggestion, pk=pk, user=request.user)
    suggestion.dismissed_at = timezone.now()
    suggestion.save(update_fields=["dismissed_at"])
    next_url = request.POST.get("next", "")
    if url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}) and next_url.startswith(reverse("matches:list")):
        return redirect(next_url)
    return redirect("matches:list")


def suggestions_unsubscribe(request, token):
    """One click from the weekly email turns it off, no login needed."""
    try:
        pk = read_suggestions_unsubscribe_token(token)
    except signing.BadSignature:
        return HttpResponseBadRequest("Invalid link.")
    get_user_model().objects.filter(pk=pk).update(match_emails=False)
    flash.success(request, _(
        "You won't get emails about suggestions any more. You can turn them on again in your profile."
    ))
    return redirect("homepage:homepage")


def pause_tour_suggestions(request, token):
    """From the weekly email, no login needed: pause tour suggestions for a while, or
    turn them off until they turn them on again in their profile."""
    try:
        pk = read_suggestions_unsubscribe_token(token)
    except signing.BadSignature:
        return HttpResponseBadRequest("Invalid link.")
    user = get_object_or_404(get_user_model(), pk=pk)
    choices = [(key, label) for key, label in user.TOUR_PAUSE_CHOICES if key != "on"]
    if request.method == "POST" and request.POST.get("pause") in dict(choices):
        user.pause_tours(request.POST["pause"])
        user.save(update_fields=["tours_paused_until"])
        flash.success(request, _("Tour suggestions are paused. You can turn them on again in your profile."))
        return redirect("homepage:homepage")
    return render(request, "matches/pause_tours.html", {"choices": choices})
