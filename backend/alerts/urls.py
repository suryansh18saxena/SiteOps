from django.urls import path

from . import views

app_name = "alerts"

urlpatterns = [
    path("", views.AlertListView.as_view(), name="alert-list"),
    path("<int:alert_id>/ack/", views.AlertAcknowledgeView.as_view(), name="alert-ack"),
    path("vapid-public-key/", views.VapidPublicKeyView.as_view(), name="vapid-public-key"),
    path("subscribe/", views.SubscribeView.as_view(), name="subscribe"),
    path("unsubscribe/", views.UnsubscribeView.as_view(), name="unsubscribe"),
    path("test/", views.TestPushView.as_view(), name="test"),
]
