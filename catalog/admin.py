from __future__ import annotations

from django.contrib import admin
from django.utils.html import format_html

from .models import Category, ChildProduct, PriceSnapshot, Product, ProductCategory, Store


@admin.register(Store)
class StoreAdmin(admin.ModelAdmin):
    list_display = ["name", "slug", "crawler_slug", "is_active", "created_at"]
    search_fields = ["name", "slug"]
    prepopulated_fields = {"slug": ("name",)}
    actions = ["launch_full_crawl"]

    @admin.action(description="Launch full crawl (discover → listing → PDP)")
    def launch_full_crawl(self, request, queryset):
        from jobs.services import launch_full_crawl_chain

        for store in queryset:
            launch_full_crawl_chain(store)
        self.message_user(
            request,
            f"Queued full crawl chain for {queryset.count()} store(s). "
            "Track progress under Jobs → Crawl jobs.",
        )


class ProductCategoryInline(admin.TabularInline):
    model = ProductCategory
    extra = 0
    autocomplete_fields = ["category"]


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    list_display = [
        "code", "store", "name", "status", "is_monitored",
        "total_products", "last_scraped_page", "total_pages", "pdp_done",
    ]
    list_editable = ["is_monitored"]
    list_filter = ["store", "status", "is_monitored", "pdp_done"]
    search_fields = ["code", "name", "external_id"]
    autocomplete_fields = ["store"]
    actions = ["mark_monitored", "unmark_monitored"]

    @admin.action(description="Mark selected categories as monitored")
    def mark_monitored(self, request, queryset):
        updated = queryset.update(is_monitored=True)
        self.message_user(request, f"{updated} categor(y/ies) marked as monitored.")

    @admin.action(description="Unmark selected categories as monitored")
    def unmark_monitored(self, request, queryset):
        updated = queryset.update(is_monitored=False)
        self.message_user(request, f"{updated} categor(y/ies) unmarked.")


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    list_display = [
        "sku_config", "short_name", "store", "brand", "latest_price", "rating_value", "last_seen_at",
    ]
    list_filter = ["store", "brand"]
    search_fields = ["sku_config", "sku", "name"]
    autocomplete_fields = ["store"]
    inlines = [ProductCategoryInline]
    actions = ["create_price_alert"]
    readonly_fields = ["first_seen_at", "last_seen_at"]

    @admin.display(description="Name")
    def short_name(self, obj):
        return (obj.name or "")[:60]

    @admin.display(description="Latest price")
    def latest_price(self, obj):
        snap = obj.latest_snapshot
        if not snap:
            return "-"
        if snap.sale_price and snap.sale_price != snap.price:
            return format_html("<s>{}</s> <b>{}</b>", snap.price, snap.sale_price)
        return snap.price

    @admin.action(description="Create a price alert (5%% drop, notify admin) for selected products")
    def create_price_alert(self, request, queryset):
        from alerts.models import PriceAlert

        created = 0
        for product in queryset:
            _, was_created = PriceAlert.objects.get_or_create(
                product=product,
                defaults={
                    "threshold_type": PriceAlert.THRESHOLD_PERCENT,
                    "threshold_value": 5,
                    "notify_email": request.user.email or "admin@example.com",
                },
            )
            created += int(was_created)
        self.message_user(request, f"Created {created} new price alert(s) (edit them under Alerts).")


@admin.register(PriceSnapshot)
class PriceSnapshotAdmin(admin.ModelAdmin):
    list_display = ["product", "price", "sale_price", "discount_pct", "is_buyable", "scraped_at"]
    list_filter = ["is_buyable", "scraped_at"]
    search_fields = ["product__sku_config", "product__name"]
    autocomplete_fields = ["product"]
    date_hierarchy = "scraped_at"


@admin.register(ChildProduct)
class ChildProductAdmin(admin.ModelAdmin):
    list_display = ["sku", "product", "price", "sale_price", "is_buyable", "updated_at"]
    search_fields = ["sku", "product__sku_config"]
    autocomplete_fields = ["product"]
