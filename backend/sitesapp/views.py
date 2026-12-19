from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from servers.metrics import SITE_METRICS, Window, metrics_response, parse_query
from servers.models import Server

from .models import Site, SiteMetricSample
from accounts.permissions import IsAdminOrReadOnly
from accounts.tenancy import scoped_or_404
from audit.services import log_action

from .serializers import ServerDashboardSerializer, SiteSerializer, SiteUpdateSerializer


class DashboardView(APIView):
    """GET /api/sites/dashboard/

    Every server of the caller's workspace with its status/last_seen_at/last_metrics
    and its sites, in one response shaped for the fleet dashboard.
    """

    def get(self, request):
        servers = Server.objects.for_user(request.user).prefetch_related("sites").order_by("name")
        data = ServerDashboardSerializer(servers, many=True).data
        return Response({"servers": data})


class SiteDetailView(APIView):
    """GET /api/sites/<id>/ — one site. PATCH {display_name?, domain?} and DELETE: admins.

    DELETE forgets a site (and its metric history) that no longer exists on the server;
    a container that is still running is simply discovered again.
    """

    permission_classes = [IsAdminOrReadOnly]

    def _site(self, site_id):
        # Another workspace's site is a 404, exactly like an id that doesn't exist.
        return scoped_or_404(Site.objects.select_related("server"), self.request.user, pk=site_id)

    def get(self, request, site_id):
        return Response(SiteSerializer(self._site(site_id)).data)

    def patch(self, request, site_id):
        site = self._site(site_id)
        serializer = SiteUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        changed = [f for f, v in serializer.validated_data.items() if getattr(site, f) != v]
        for field in changed:
            setattr(site, field, serializer.validated_data[field])
        if changed:
            site.save(update_fields=changed)
            log_action(
                request.user,
                "site_update",
                site=site,
                detail=", ".join(f"{f}={getattr(site, f)}" for f in changed),
            )
        return Response(SiteSerializer(site).data)

    def delete(self, request, site_id):
        site = self._site(site_id)
        log_action(request.user, "site_remove", site=site, detail=f"Removed site {site}")
        site.delete()
        return Response(status=204)


class SiteMetricsView(APIView):
    """GET /api/sites/metrics/?metric=<m>&range=<r>[&site=<id>]...

    Downsampled history of one container metric for the given sites (all ACTIVE
    sites of the caller's workspace if no `site` param; other workspaces' ids are
    simply absent). See CONTRACTS.md "Metrics history & dashboards".
    """

    permission_classes = [IsAuthenticated]

    def get(self, request):
        metric, range_key = parse_query(request, SITE_METRICS)
        ids = []
        for raw in request.query_params.getlist("site"):
            if not raw.isdigit() or len(raw) > 18:
                raise ValidationError({"site": f"Invalid site id: {raw!r}."})
            ids.append(int(raw))

        sites = Site.objects.for_user(request.user)
        sites = sites.filter(pk__in=ids) if ids else sites.filter(status=Site.Status.ACTIVE)
        owners = [
            (site_id, display_name or container_name)
            for site_id, display_name, container_name in sites.values_list("id", "display_name", "container_name")
        ]

        window = Window(range_key)
        rows = (
            SiteMetricSample.objects.filter(site_id__in=[owner_id for owner_id, _ in owners], **window.sample_filter())
            .exclude(**{f"{metric}__isnull": True})
            .order_by("ts")
            .values_list("site_id", "ts", metric)
        )
        return Response(metrics_response(metric, window, owners, rows.iterator() if owners else []))
