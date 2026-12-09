from django.urls import path

from .views import DashboardView, SiteDetailView, SiteMetricsView

app_name = "sitesapp"

urlpatterns = [
    path("dashboard/", DashboardView.as_view(), name="dashboard"),
    # Keep above <int:site_id>/ (that int route can't match "metrics", but be explicit).
    path("metrics/", SiteMetricsView.as_view(), name="site-metrics"),
    path("<int:site_id>/", SiteDetailView.as_view(), name="site-detail"),
]
