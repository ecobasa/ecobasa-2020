from django.urls import path

from . import views

app_name = "support"

urlpatterns = [
    path("", views.support, name="support"),
    path("donate/", views.join, name="donate"),
    path("confirm/<str:token>/", views.confirm, name="confirm"),
    path("welcome/<str:token>/", views.welcome, name="welcome"),
    path("cancel/", views.cancel_request, name="cancel_request"),
    path("cancel/<str:token>/", views.cancel, name="cancel"),
    path("receipts/<int:pk>.pdf", views.receipt_pdf, name="receipt_pdf"),
]
