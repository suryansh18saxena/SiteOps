from django.contrib import admin
from django.urls import include, path

from servers.views import agent_file

from .health import healthz

urlpatterns = [
    path("healthz", healthz),
    path("admin/", admin.site.urls),
    path("install.sh", agent_file, {"name": "install.sh"}),
    path("agent/<str:name>", agent_file),
    path("api/accounts/", include("accounts.urls")),
    path("api/servers/", include("servers.urls")),
    path("api/sites/", include("sitesapp.urls")),
    path("api/actions/", include("actions.urls")),
    path("api/audit/", include("audit.urls")),
    path("api/alerts/", include("alerts.urls")),
    path("api/logs/", include("logstream.urls")),
    path("api/terminal/", include("terminal.urls")),
    path("api/dashboards/", include("dashboards.urls")),
]
