"""Deleting one's own account, with everything that is only theirs: offers and wishes,
messages, matches, references they wrote and the files they uploaded. What others
rely on has to be handed over first; communities they ran alone stay, without a
contact person, so someone from there can take them over."""

from django.db import transaction
from django.db.models import FileField
from django.db.models.deletion import Collector


def blockers(user):
    """What others rely on: (communities, tours, events) to hand over or cancel first."""
    from communities.models import Community
    from events.models import Event
    from tours.models import Tour

    communities = [
        community for community in Community.objects.filter(ambassador=user)
        if community.memberships.counted().exclude(user=user).exists()
    ]
    tours = [
        tour for tour in Tour.objects.current().filter(organiser=user)
        if tour.travellers.counted().exclude(user=user).exists()
    ]
    events = [event for event in Event.objects.current().filter(host_user=user) if event.people_coming()]
    return communities, tours, events


def _files(user):
    """The uploaded files of the user and of everything deleted with them."""
    collector = Collector(using="default")
    collector.collect([user])
    instances = [obj for objs in collector.data.values() for obj in objs]
    for qs in collector.fast_deletes:
        if any(isinstance(f, FileField) for f in qs.model._meta.fields):
            instances.extend(qs)
    files = []
    for obj in instances:
        for field in obj._meta.fields:
            if isinstance(field, FileField):
                file = getattr(obj, field.name)
                if file:
                    files.append((file.storage, file.name))
    return files


def delete_account(user):
    """Delete the account; its tours that aren't over go with it (no one else is on
    them, see blockers), past ones stay as what happened, without an organiser."""
    from tours.models import Tour

    with transaction.atomic():
        Tour.objects.current().filter(organiser=user).delete()
        files = _files(user)
        user.delete()
        transaction.on_commit(lambda: [storage.delete(name) for storage, name in files])
