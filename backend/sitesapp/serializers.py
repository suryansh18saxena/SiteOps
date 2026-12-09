from rest_framework import serializers

from .models import Site


class SiteSerializer(serializers.ModelSerializer):
    server_id = serializers.UUIDField(read_only=True)
    server_name = serializers.CharField(source="server.name", read_only=True)

    class Meta:
        model = Site
        fields = [
            "id",
            "server_id",
            "server_name",
            "container_name",
            "compose_project",
            "display_name",
            "domain",
            "status",
            "last_seen_at",
            "created_at",
            "last_metrics",
            "health",
            "restart_count",
        ]


class SiteUpdateSerializer(serializers.Serializer):
    display_name = serializers.CharField(max_length=255, required=False)
    domain = serializers.CharField(max_length=253, required=False, allow_blank=True)

    def validate_display_name(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("This field may not be blank.")
        return value

    def validate_domain(self, value):
        from .services import clean_domain

        if not value.strip():
            return ""
        domain = clean_domain(value)
        if not domain:
            raise serializers.ValidationError("Enter a hostname such as app.example.com (no https:// or path).")
        return domain


class ServerDashboardSerializer(serializers.Serializer):
    """One row of GET /api/sites/dashboard/: a server plus its sites.

    `server.last_metrics` is owned by the `servers` app build (a JSON field
    with cpu_pct/mem_pct/disk_pct). Read defensively via getattr so this
    endpoint still works if that field lands after this one does.
    """

    id = serializers.UUIDField()
    name = serializers.CharField()
    hostname = serializers.CharField()
    status = serializers.CharField()
    last_seen_at = serializers.DateTimeField(allow_null=True)
    last_metrics = serializers.SerializerMethodField()
    sites = serializers.SerializerMethodField()

    def get_last_metrics(self, server):
        return getattr(server, "last_metrics", None)

    def get_sites(self, server):
        sites = server.sites.all()
        return SiteSerializer(sites, many=True).data
