from django.conf import settings
from django.db import models


class Dashboard(models.Model):
    """A user's saved, customizable monitoring dashboard.

    `widgets` and `layouts` are opaque-ish JSON owned by the frontend (validated for
    shape and size in DashboardSerializer):
      widgets: [{"id": str, "type": str, "config"?: {...}}, ...]
      layouts: {"<breakpoint>": [{"i": str, "x": int, "y": int, "w": int, "h": int, ...}]}
    """

    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="dashboards")
    name = models.CharField(max_length=100)
    is_default = models.BooleanField(default=False)
    widgets = models.JSONField(default=list, blank=True)
    layouts = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-is_default", "name", "id"]
        constraints = [
            # At most one default per user (the API clears the others before setting one).
            models.UniqueConstraint(
                fields=["owner"], condition=models.Q(is_default=True), name="one_default_dashboard_per_owner"
            ),
        ]

    def __str__(self) -> str:
        return self.name
