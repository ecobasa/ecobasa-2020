from django.urls import path
from django.views.generic import TemplateView
from . import views

app_name = "homepage"

urlpatterns = [
    path("", views.homepage, name="homepage"),
    path("find/", views.search, name="search"),
    path("contact/", views.contact, name="contact"),
    path("privacy/", views.privacy, name="privacy"),
    path("imprint/", views.imprint, name="imprint"),
    path("robots.txt", TemplateView.as_view(template_name="homepage/robots.txt", content_type="text/plain")),
]
