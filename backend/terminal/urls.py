from django.urls import path

from . import views

app_name = "terminal"

urlpatterns: list = [
    path("preflight/", views.PreflightView.as_view(), name="preflight"),
    path("sessions/", views.SessionListView.as_view(), name="session-list"),
    path("sessions/<int:pk>/", views.SessionDetailView.as_view(), name="session-detail"),
]
