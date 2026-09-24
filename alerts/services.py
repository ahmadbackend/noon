"""Price-drop alert evaluation, called right after a new PriceSnapshot is
persisted during a listing crawl (see jobs/services.py::persist_hits)."""
from __future__ import annotations

import logging

from django.conf import settings
from django.core.mail import send_mail
from django.utils import timezone

from catalog.models import PriceSnapshot, Product

from .models import PriceAlert

log = logging.getLogger("alerts.services")


def evaluate_price_alerts(product: Product, snapshot: PriceSnapshot) -> None:
    current = snapshot.effective_price
    if current is None:
        return

    for alert in PriceAlert.objects.filter(product=product, is_active=True):
        if alert.baseline_price is None:
            # First observation since the alert was created: establish a
            # baseline, don't fire yet.
            alert.baseline_price = current
            alert.save(update_fields=["baseline_price"])
            continue

        if current >= alert.baseline_price:
            # Price didn't drop (or went back up) - refresh the baseline so
            # a later drop is measured from the current price, not a stale
            # high-water mark.
            if current > alert.baseline_price:
                alert.baseline_price = current
                alert.save(update_fields=["baseline_price"])
            continue

        drop = alert.baseline_price - current
        if alert.threshold_type == PriceAlert.THRESHOLD_PERCENT:
            hit = alert.baseline_price > 0 and (drop / alert.baseline_price * 100) >= float(alert.threshold_value)
        else:
            hit = drop >= float(alert.threshold_value)

        if hit:
            _send_alert_email(alert, product, alert.baseline_price, current)
            alert.baseline_price = current
            alert.last_triggered_at = timezone.now()
            alert.save(update_fields=["baseline_price", "last_triggered_at"])


def _send_alert_email(alert: PriceAlert, product: Product, old_price: float, new_price: float) -> None:
    drop_pct = round((old_price - new_price) / old_price * 100, 1) if old_price else 0
    subject = f"Price drop: {product.name or product.sku_config} (-{drop_pct}%)"
    body = (
        f"{product.name or product.sku_config}\n"
        f"Price: {old_price} -> {new_price} ({drop_pct}% off)\n"
        f"URL: {product.url or '(no URL)'}\n"
    )
    try:
        send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, [alert.notify_email], fail_silently=False)
    except Exception:  # noqa: BLE001 - never let a notification failure fail the crawl
        log.exception("failed to send price alert email for product %s", product.pk)
