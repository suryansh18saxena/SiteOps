from django.urls import path

from . import views

app_name = "servers"

urlpatterns = [
    # GET  /api/servers/  -> list servers
    # POST /api/servers/  -> add a server, returns the one-time install command
    path("", views.ServerListCreateView.as_view(), name="server-list"),
    # GET  /api/servers/metrics/?metric=&range=&server=  -> downsampled metric history
    path("metrics/", views.ServerMetricsView.as_view(), name="server-metrics"),
    # GET /api/servers/<id>/  DELETE -> remove server (admin + fresh re-auth)
    path("<uuid:server_id>/", views.ServerDetailView.as_view(), name="server-detail"),
    # POST -> revoke the agent's credentials and drop its connection (history kept)
    path("<uuid:server_id>/disconnect/", views.ServerDisconnectView.as_view(), name="server-disconnect"),
    # POST -> fresh one-time install command (reconnect / reinstall)
    path("<uuid:server_id>/enroll/", views.ServerEnrollView.as_view(), name="server-enroll"),
]
