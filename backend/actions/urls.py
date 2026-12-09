from django.urls import path

from . import views

app_name = "actions"

urlpatterns = [
    path("restart/", views.RestartContainerView.as_view(), name="restart"),
    path("deploy/", views.DeployView.as_view(), name="deploy"),
    path("nginx-reload/", views.NginxReloadView.as_view(), name="nginx-reload"),
    path("rollback/", views.RollbackView.as_view(), name="rollback"),
]
