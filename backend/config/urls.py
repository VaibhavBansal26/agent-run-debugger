from django.contrib import admin
from django.urls import include, path

from traces.otel import intake
from traces.proxy import proxy

urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/", include("traces.urls")),
    path("proxy/<path:rest>", proxy),
    # OTLP/HTTP: an exporter given the endpoint .../otel posts to .../otel/v1/traces.
    path("otel/v1/<str:signal>", intake),
    path("otel/<str:key>/v1/<str:signal>", intake),
]
