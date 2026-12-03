import pytest
from django.contrib.gis.geos import Point
from django.core.files.base import ContentFile
from django.urls import reverse

from communities.models import Community, Membership
from gift_economy.gifts.models import Listing
from support.models import Supporter
from users.models import User

pytestmark = pytest.mark.django_db


@pytest.fixture
def ana(client):
    user = User.objects.create_user(email="ana@example.com", password="pw", name="Ana Lindqvist")
    client.force_login(user)
    return user


def community(ambassador):
    return Community.objects.create(name="Lindenhof", ambassador=ambassador, location=Point(13.0, 52.4), country="DE")


def test_ambassador_with_members_hands_over_first(client, ana):
    farm = community(ana)
    Membership.objects.create(community=farm, user=User.objects.create_user(email="ben@example.com", password="pw"))

    client.post(reverse("users:delete"), {"password": "pw"})

    assert User.objects.filter(pk=ana.pk).exists()


def test_deletes_what_is_only_theirs_and_keeps_the_rest(client, ana, settings, tmp_path, django_capture_on_commit_callbacks):
    settings.MEDIA_ROOT = tmp_path
    farm = community(ana)
    listing = Listing.objects.create(owner=ana, title="Spade", kind=Listing.KIND_TOOL)
    listing.image.save("spade.jpg", ContentFile(b"jpg"))
    supporter = Supporter.objects.create(name="Ana Lindqvist", email="ana@example.com", user=ana)

    client.post(reverse("users:delete"), {"password": "wrong"})
    assert User.objects.filter(pk=ana.pk).exists()

    with django_capture_on_commit_callbacks(execute=True):
        client.post(reverse("users:delete"), {"password": "pw"})

    assert not User.objects.filter(pk=ana.pk).exists()
    assert not Listing.objects.filter(pk=listing.pk).exists()
    assert not (tmp_path / listing.image.name).exists()
    farm.refresh_from_db()
    assert farm.ambassador is None
    supporter.refresh_from_db()
    assert supporter.user is None
