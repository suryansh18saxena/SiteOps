from django.urls import path

from .views import DashboardDetailView, DashboardListCreateView

app_name = "dashboards"

urlpatterns = [
    path("", DashboardListCreateView.as_view(), name="dashboard-list"),
    path("<int:pk>/", DashboardDetailView.as_view(), name="dashboard-detail"),
]
