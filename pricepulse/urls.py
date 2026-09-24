"""pricepulse URL configuration — admin only (see project plan: single admin
role, no separate customer-facing frontend for this demo)."""
from django.contrib import admin
from django.urls import path
from django.views.generic import RedirectView

urlpatterns = [
    path("", RedirectView.as_view(url="/admin/", permanent=False)),
    path("admin/", admin.site.urls),
]
