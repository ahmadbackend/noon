from __future__ import annotations

from django.db import models

from catalog.models import Product


class PriceAlert(models.Model):
    THRESHOLD_PERCENT = "percent"
    THRESHOLD_ABSOLUTE = "absolute"
    THRESHOLD_CHOICES = [
        (THRESHOLD_PERCENT, "Percent drop"),
        (THRESHOLD_ABSOLUTE, "Absolute drop (currency)"),
    ]

    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="price_alerts")
    threshold_type = models.CharField(max_length=16, choices=THRESHOLD_CHOICES, default=THRESHOLD_PERCENT)
    threshold_value = models.DecimalField(
        max_digits=10, decimal_places=2,
        help_text="Percent (e.g. 10 = 10%) or currency amount, depending on threshold type.",
    )
    notify_email = models.EmailField()
    is_active = models.BooleanField(default=True)

    # Baseline price the drop is measured against. Reset to the current
    # price every time the alert fires, so it doesn't re-fire on every
    # subsequent snapshot at the same lower price.
    baseline_price = models.FloatField(null=True, blank=True)
    last_triggered_at = models.DateTimeField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return f"{self.product.sku_config} drops {self.threshold_value}{'%' if self.threshold_type == self.THRESHOLD_PERCENT else ''}"
