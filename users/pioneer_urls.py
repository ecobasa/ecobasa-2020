from django.urls import path

from . import pioneers, views

app_name = "pioneers"

urlpatterns = [
    path("", pioneers.pioneer_list, name="list"),
    path("list/", pioneers.api_list, name="api-list"),
    path("markers/", pioneers.api_markers, name="api-markers"),
    path("suggest/", pioneers.api_suggest, name="api-suggest"),
    # A profile, at the same address as on the old ecobasa.org
    path("<slug>/", views.DetailView.as_view(), name="detail"),
]
