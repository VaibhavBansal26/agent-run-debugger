from django.contrib import admin
from django.urls import include, path

from traces.proxy import proxy

urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/", include("traces.urls")),
    path("proxy/<path:rest>", proxy),
]
