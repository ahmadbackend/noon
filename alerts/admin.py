from __future__ import annotations

from django.contrib import admin

from .models import PriceAlert


@admin.register(PriceAlert)
class PriceAlertAdmin(admin.ModelAdmin):
    list_display = ["product", "threshold_type", "threshold_value", "notify_email",
                     "baseline_price", "is_active", "last_triggered_at"]
    list_filter = ["threshold_type", "is_active"]
    search_fields = ["product__sku_config", "product__name", "notify_email"]
    autocomplete_fields = ["product"]
    readonly_fields = ["baseline_price", "last_triggered_at", "created_at"]
