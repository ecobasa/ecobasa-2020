from django.contrib import admin
from django.urls import path, include, re_path
from django.utils.translation import pgettext_lazy
from django.conf import settings
from django.conf.urls.static import static
from django.views import defaults as default_views
from django.views.generic import RedirectView

from help import views as help_views
from users import views as user_views


urlpatterns = [
    path("admin/", admin.site.urls),
    path("i18n/setlang/", user_views.set_language, name="set_language"),
    path("", include("homepage.urls")),
    path("gifts/", include("gift_economy.gifts.urls")),
    # Events live under their host: /communities/<community>/events/<event>/
    path("", include("events.urls", namespace="events")),
    # What only gift-circles have: /gift-circles/<event>/giftsheet/…
    path("", include("gift_economy.gift_circles.urls", namespace="gift_circles")),
    path("communities/", include("communities.urls")),
    # Addresses of the old ecobasa.org that live on elsewhere (its communities and pioneers
    # are at the same ones)
    path("community-tours/tours/", RedirectView.as_view(pattern_name="tours:list", permanent=True, query_string=True)),
    path("community-tours/tours/<slug:slug>/", RedirectView.as_view(pattern_name="tours:detail", permanent=True)),
    path("community-tours/buses/", RedirectView.as_view(url="/pioneers/?vehicle=1", permanent=True)),
    re_path(r"^accounts/login/$", RedirectView.as_view(pattern_name="users:login", permanent=True, query_string=True)),
    re_path(r"^accounts/register/", RedirectView.as_view(pattern_name="users:register", permanent=True)),
    # People's own pages (login, sign-up, settings) beside their profiles; users.urls first,
    # pioneer_urls ends with the profiles' <slug>/
    path("pioneers/", include("users.urls")),
    path("pioneers/", include("users.pioneer_urls", namespace="pioneers")),
    path("community-tours/", include("tours.urls", namespace="tours")),
    path("skills/", include("gift_economy.gifts.skills.urls")),
    path("notifications/", include("notifications.urls")),
    path("messages/", include(("postman_urls", "postman"), namespace="postman")),
    path("matches/", include("gift_economy.matches.urls", namespace="matches")),
    path("references/", include("gift_economy.references.urls", namespace="references")),
    path("support/", include("support.urls")),
    # /help/ in English, /hilfe/ in German; the other spelling leads to the page's own
    path(pgettext_lazy("url", "help/"), include("help.urls")),
    re_path(r"^(?:help|hilfe)/(?P<rest>.*)$", help_views.other_language),
]

if settings.DEBUG:
    # This allows the error pages to be debugged during development, just visit
    # these url in browser to see how these error pages look like.
    urlpatterns += [
        path(
            "400/",
            default_views.bad_request,
            kwargs={"exception": Exception("Bad Request!")},
        ),
        path(
            "403/",
            default_views.permission_denied,
            kwargs={"exception": Exception("Permission Denied")},
        ),
        path(
            "404/",
            default_views.page_not_found,
            kwargs={"exception": Exception("Page not Found")},
        ),
        path("500/", default_views.server_error),
    ] + static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
    if "debug_toolbar" in settings.INSTALLED_APPS:
        import debug_toolbar

        urlpatterns = [path("__debug__/", include(debug_toolbar.urls))] + urlpatterns
